#!/usr/bin/env python3
# Copyright (C) 2026 Lenik <prompts@bodz.net>
# SPDX-License-Identifier: AGPL-3.0-or-later

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import sqlite3
import time
from typing import Any, Iterable, Iterator, Sequence
import uuid

from prompts_chatgpt import (
    chatgpt_config_dirs,
    codex_has_workspace,
    codex_home,
    import_prompts_to_codex,
    read_chatgpt_prompts,
)
from prompts_claude import (
    claude_has_workspace,
    claude_home,
    import_prompts_to_claude,
    read_claude_prompts,
)
from prompts_commons import (
    SUPPORTED_TOOLS,
    VSCODE_TOOL_APP_DIRS,
    PromptRecord,
    WorkspaceInfo,
    _parse_timestamp_ms,
    _paths_match,
    _user_config_base,
    normalize_tool_name,
    parse_workspace_uri,
    resolve_workspace_dirs,
)


def _iter_vscode_workspaces(
    tool: str,
    app_name: str,
    cache_dir: Path,
) -> Iterator[WorkspaceInfo]:
    if not cache_dir.is_dir():
        return
    for entry in sorted(cache_dir.iterdir()):
        if not entry.is_dir():
            continue
        db_path = entry / "state.vscdb"
        if not db_path.is_file():
            continue
        ws_path: str | None = None
        ws_json = entry / "workspace.json"
        if ws_json.is_file():
            try:
                data = json.loads(ws_json.read_text(encoding="utf-8"))
                raw_uri = data.get("folder") or data.get("workspace") or ""
                if isinstance(raw_uri, str) and raw_uri:
                    ws_path = parse_workspace_uri(raw_uri)
            except (OSError, json.JSONDecodeError, ValueError):
                pass
        yield WorkspaceInfo(
            tool=tool,
            workspace_hash=entry.name,
            storage_dir=entry,
            db_path=db_path,
            workspace_path=ws_path,
            app_name=app_name,
        )


def _normalize_target_dirs(
    workspace_path: str | None,
    workspace_paths: Sequence[str] | None,
    expand_archive: bool = True,
) -> tuple[str, list[str]]:
    raw = list(workspace_paths) if workspace_paths else ([workspace_path] if workspace_path else None)
    if expand_archive:
        return resolve_workspace_dirs(raw)
    paths = [os.path.normpath(os.path.abspath(p)) for p in (raw or [os.getcwd()])]
    return paths[0], list(dict.fromkeys(paths))


def detect_workspaces(
    workspace_path: str | None = None,
    all_workspaces: bool = False,
    tools: Iterable[str] | None = None,
    home: Path | None = None,
    workspace_paths: Sequence[str] | None = None,
    expand_archive: bool = True,
) -> list[WorkspaceInfo]:
    allowed = {normalize_tool_name(t) for t in tools} if tools else set(SUPPORTED_TOOLS)
    primary, targets = _normalize_target_dirs(
        workspace_path,
        workspace_paths,
        expand_archive=expand_archive,
    )
    cfg_base = _user_config_base(home)
    found: list[WorkspaceInfo] = []

    for tool, app_names in VSCODE_TOOL_APP_DIRS.items():
        if tool not in allowed:
            continue
        for app_name in app_names:
            ws_root = cfg_base / app_name / "User" / "workspaceStorage"
            if not ws_root.is_dir():
                continue
            for ws in _iter_vscode_workspaces(tool, app_name, ws_root):
                if all_workspaces or any(_paths_match(ws.workspace_path, t) for t in targets):
                    found.append(ws)

    if "chatgpt" in allowed:
        cdir = codex_home(home)
        if cdir.is_dir():
            has_match = all_workspaces or any(codex_has_workspace(cdir, t) for t in targets)
            if has_match:
                found.append(
                    WorkspaceInfo(
                        tool="chatgpt",
                        workspace_hash="codex",
                        storage_dir=cdir,
                        db_path=cdir / "history.jsonl",
                        workspace_path=None if all_workspaces else primary,
                        app_name="Codex",
                    )
                )
        for cg_dir in chatgpt_config_dirs(home):
            conv = cg_dir / "conversations.json"
            if conv.is_file() and all_workspaces:
                found.append(
                    WorkspaceInfo(
                        tool="chatgpt",
                        workspace_hash="chatgpt-desktop",
                        storage_dir=cg_dir,
                        db_path=conv,
                        workspace_path=None,
                        app_name="ChatGPT",
                    )
                )

    if "claude" in allowed:
        cldir = claude_home(home)
        if cldir.is_dir():
            has_match = all_workspaces or claude_has_workspace(cldir, targets)
            if has_match:
                found.append(
                    WorkspaceInfo(
                        tool="claude",
                        workspace_hash="claude",
                        storage_dir=cldir,
                        db_path=cldir / "history.jsonl",
                        workspace_path=None if all_workspaces else primary,
                        app_name="Claude Code",
                    )
                )

    return found


def detect_tools_for_workspace(
    workspace_path: str | None = None,
    all_workspaces: bool = False,
    home: Path | None = None,
    workspace_paths: Sequence[str] | None = None,
) -> list[str]:
    workspaces = detect_workspaces(
        workspace_path=workspace_path,
        all_workspaces=all_workspaces,
        home=home,
        workspace_paths=workspace_paths,
    )
    seen: list[str] = []
    for ws in workspaces:
        if ws.tool not in seen:
            seen.append(ws.tool)
    return seen


def _read_item_json(con: sqlite3.Connection, key: str) -> Any:
    row = con.execute("SELECT value FROM ItemTable WHERE key = ?", (key,)).fetchone()
    if not row or row[0] is None:
        return None
    raw = row[0]
    if isinstance(raw, bytes):
        raw = raw.decode("utf-8", errors="replace")
    try:
        return json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        return None


def _read_vscode_chat_sessions(ws: WorkspaceInfo) -> list[PromptRecord]:
    sessions_dir = ws.storage_dir / "chatSessions"
    if not sessions_dir.is_dir():
        return []
    records: list[PromptRecord] = []
    for jf in sorted(sessions_dir.glob("*.json")):
        try:
            data = json.loads(jf.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if not isinstance(data, dict):
            continue
        requests = data.get("requests")
        if not isinstance(requests, list):
            continue
        base_ts = _parse_timestamp_ms(data.get("creationDate"))
        session_id = data.get("sessionId") if isinstance(data.get("sessionId"), str) else jf.stem
        for req in requests:
            if not isinstance(req, dict):
                continue
            msg = req.get("message")
            text = ""
            if isinstance(msg, dict):
                text = msg.get("text") or ""
            elif isinstance(msg, str):
                text = msg
            if not isinstance(text, str) or not text.strip():
                continue
            ts = _parse_timestamp_ms(req.get("timestamp")) or base_ts
            req_id = req.get("requestId") if isinstance(req.get("requestId"), str) else None
            records.append(
                PromptRecord(
                    text=text,
                    unix_ms=ts,
                    generation_uuid=req_id,
                    prompt_type="chat",
                    command_type=None,
                    workspace_path=ws.workspace_path,
                    workspace_hash=ws.workspace_hash,
                    source="chatSessions",
                    tool=ws.tool,
                    session_id=session_id,
                )
            )
    return records


def _extract_extra_itemtable_prompts(con: sqlite3.Connection, ws: WorkspaceInfo) -> list[PromptRecord]:
    """Read input histories stored by Trae, CodeBuddy, Qoder, Kiro, or VS Code Copilot."""
    records: list[PromptRecord] = []
    extra_keys = (
        "icube-ai-agent-storage-input-history",
        "memento/interactive-session",
        "interactive.sessions",
    )
    for key in extra_keys:
        data = _read_item_json(con, key)
        if data is None:
            continue
        items: list[Any] = []
        if isinstance(data, list):
            items = data
        elif isinstance(data, dict):
            for field in ("history", "inputHistory", "prompts", "sessions", "entries"):
                val = data.get(field)
                if isinstance(val, list):
                    items.extend(val)
        for entry in items:
            text = ""
            ts: int | None = None
            if isinstance(entry, str):
                text = entry
            elif isinstance(entry, dict):
                for tfield in ("inputText", "text", "prompt", "query", "message"):
                    v = entry.get(tfield)
                    if isinstance(v, str) and v.strip():
                        text = v
                        break
                ts = _parse_timestamp_ms(entry.get("timestamp") or entry.get("createdAt") or entry.get("time"))
            if text.strip():
                records.append(
                    PromptRecord(
                        text=text,
                        unix_ms=ts,
                        generation_uuid=None,
                        prompt_type="chat",
                        command_type=None,
                        workspace_path=ws.workspace_path,
                        workspace_hash=ws.workspace_hash,
                        source=key,
                        tool=ws.tool,
                    )
                )
    return records


def _read_vscode_workspace_prompts(ws: WorkspaceInfo) -> list[PromptRecord]:
    uri = f"file:{ws.db_path}?mode=ro"
    generations = None
    prompts = None
    extra_records: list[PromptRecord] = []
    try:
        con = sqlite3.connect(uri, uri=True, timeout=5.0)
        try:
            generations = _read_item_json(con, "aiService.generations")
            prompts = _read_item_json(con, "aiService.prompts")
            extra_records = _extract_extra_itemtable_prompts(con, ws)
        finally:
            con.close()
    except sqlite3.Error:
        pass

    prompt_cmd_map: dict[str, int | None] = {}
    ordered_prompts: list[tuple[str, int | None]] = []
    if isinstance(prompts, list):
        for item in prompts:
            if not isinstance(item, dict):
                continue
            text = item.get("text")
            if not isinstance(text, str) or not text.strip():
                continue
            cmd_type = item.get("commandType")
            if not isinstance(cmd_type, int):
                cmd_type = None
            prompt_cmd_map[text] = cmd_type
            ordered_prompts.append((text, cmd_type))

    records: list[PromptRecord] = []
    seen_texts: set[str] = set()

    if isinstance(generations, list):
        for item in generations:
            if not isinstance(item, dict):
                continue
            text = item.get("textDescription")
            if not isinstance(text, str) or not text.strip():
                continue
            unix_ms = item.get("unixMs")
            if not isinstance(unix_ms, int):
                unix_ms = None
            gen_uuid = item.get("generationUUID")
            if not isinstance(gen_uuid, str) or not gen_uuid:
                gen_uuid = None
            ptype = item.get("type")
            if not isinstance(ptype, str) or not ptype:
                ptype = None
            cmd_type = prompt_cmd_map.get(text)
            source = "merged" if text in prompt_cmd_map else "generations"
            seen_texts.add(text)
            records.append(
                PromptRecord(
                    text=text,
                    unix_ms=unix_ms,
                    generation_uuid=gen_uuid,
                    prompt_type=ptype,
                    command_type=cmd_type,
                    workspace_path=ws.workspace_path,
                    workspace_hash=ws.workspace_hash,
                    source=source,
                    tool=ws.tool,
                )
            )

    for text, cmd_type in ordered_prompts:
        if text in seen_texts:
            continue
        seen_texts.add(text)
        records.append(
            PromptRecord(
                text=text,
                unix_ms=None,
                generation_uuid=None,
                prompt_type=None,
                command_type=cmd_type,
                workspace_path=ws.workspace_path,
                workspace_hash=ws.workspace_hash,
                source="prompts",
                tool=ws.tool,
            )
        )

    for rec in _read_vscode_chat_sessions(ws) + extra_records:
        if rec.text not in seen_texts:
            seen_texts.add(rec.text)
            records.append(rec)

    records.sort(key=lambda r: (r.unix_ms is None, r.unix_ms or 0))
    return records


def read_workspace_prompts(
    ws: WorkspaceInfo,
    target_paths: list[str] | None = None,
) -> list[PromptRecord]:
    if ws.tool == "chatgpt":
        return read_chatgpt_prompts(ws, target_paths=target_paths)
    if ws.tool == "claude":
        return read_claude_prompts(ws, target_paths=target_paths)
    return _read_vscode_workspace_prompts(ws)


def collect_prompts(
    workspace_path: str | None = None,
    all_workspaces: bool = False,
    tools: Iterable[str] | None = None,
    home: Path | None = None,
    workspace_paths: Sequence[str] | None = None,
) -> list[PromptRecord]:
    _primary, targets = _normalize_target_dirs(workspace_path, workspace_paths)
    workspaces = detect_workspaces(
        workspace_path=workspace_path,
        all_workspaces=all_workspaces,
        tools=tools,
        home=home,
        workspace_paths=workspace_paths,
    )
    records: list[PromptRecord] = []
    target_filter = None if all_workspaces else targets
    for ws in workspaces:
        records.extend(read_workspace_prompts(ws, target_paths=target_filter))
    records.sort(key=lambda r: (r.unix_ms is None, r.unix_ms or 0))
    return records


def search_prompts(
    records: Iterable[PromptRecord],
    pattern: str,
    ignore_case: bool = True,
) -> list[PromptRecord]:
    flags = re.IGNORECASE if ignore_case else 0
    try:
        rx = re.compile(pattern, flags)
    except re.error:
        rx = re.compile(re.escape(pattern), flags)
    return [r for r in records if rx.search(r.text)]


def import_prompts_to_workspace(
    records: Iterable[PromptRecord],
    ws: WorkspaceInfo,
) -> tuple[int, int]:
    if ws.tool == "chatgpt":
        if ws.workspace_hash == "codex":
            return import_prompts_to_codex(records, ws)
        return 0, 0
    if ws.tool == "claude":
        return import_prompts_to_claude(records, ws)

    con = sqlite3.connect(str(ws.db_path), timeout=5.0)
    added_prompts = 0
    added_generations = 0
    try:
        existing_prompts = _read_item_json(con, "aiService.prompts")
        if not isinstance(existing_prompts, list):
            existing_prompts = []

        existing_generations = _read_item_json(con, "aiService.generations")
        if not isinstance(existing_generations, list):
            existing_generations = []

        prompt_texts: set[str] = {
            item["text"]
            for item in existing_prompts
            if isinstance(item, dict) and isinstance(item.get("text"), str)
        }
        gen_uuids: set[str] = {
            item["generationUUID"]
            for item in existing_generations
            if isinstance(item, dict) and isinstance(item.get("generationUUID"), str)
        }
        gen_keys: set[tuple[int | None, str]] = {
            (item.get("unixMs"), item["textDescription"])
            for item in existing_generations
            if isinstance(item, dict) and isinstance(item.get("textDescription"), str)
        }

        now_ms = int(time.time() * 1000)
        for rec in records:
            if not rec.text.strip():
                continue

            if rec.text not in prompt_texts:
                existing_prompts.append(
                    {
                        "text": rec.text,
                        "commandType": rec.command_type if rec.command_type is not None else 4,
                    }
                )
                prompt_texts.add(rec.text)
                added_prompts += 1

            gen_uuid = rec.generation_uuid or str(uuid.uuid4())
            unix_ms = rec.unix_ms if rec.unix_ms is not None else now_ms
            if gen_uuid not in gen_uuids and (unix_ms, rec.text) not in gen_keys:
                existing_generations.append(
                    {
                        "unixMs": unix_ms,
                        "generationUUID": gen_uuid,
                        "type": rec.prompt_type or "composer",
                        "textDescription": rec.text,
                    }
                )
                gen_uuids.add(gen_uuid)
                gen_keys.add((unix_ms, rec.text))
                added_generations += 1

        con.execute(
            "INSERT OR REPLACE INTO ItemTable (key, value) VALUES (?, ?)",
            ("aiService.prompts", json.dumps(existing_prompts, ensure_ascii=False)),
        )
        con.execute(
            "INSERT OR REPLACE INTO ItemTable (key, value) VALUES (?, ?)",
            ("aiService.generations", json.dumps(existing_generations, ensure_ascii=False)),
        )
        con.commit()
    finally:
        con.close()

    return added_prompts, added_generations
