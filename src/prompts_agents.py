#!/usr/bin/env python3
# Copyright (C) 2026 Lenik <prompts@bodz.net>
# SPDX-License-Identifier: AGPL-3.0-or-later

from __future__ import annotations

import json
import os
from pathlib import Path
import re
from typing import Any

from prompts_commons import (
    VSCODE_TOOL_APP_DIRS,
    PromptRecord,
    WorkspaceInfo,
    _parse_timestamp_ms,
    _paths_match,
    _user_config_base,
    parse_workspace_uri,
)

_AIDER_SESSION_RE = re.compile(r"^#\s+aider chat started at\s+(\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2})")
_CLINE_EXT_IDS: dict[str, str] = {
    "cline": "saoudrizwan.claude-dev",
    "roocode": "rooveterinaryinc.roo-cline",
}


def _extract_text_content(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, str) and item.strip():
                parts.append(item)
            elif isinstance(item, dict):
                txt = item.get("text")
                if isinstance(txt, str) and txt.strip():
                    parts.append(txt)
        return "\n".join(parts)
    return ""


def _home_dir(home: Path | None) -> Path:
    return home if home is not None else Path.home()


# ---------------------------------------------------------------------------
# Continue (~/.continue/sessions)
# ---------------------------------------------------------------------------

def _continue_sessions_dir(home: Path | None = None) -> Path:
    return _home_dir(home) / ".continue" / "sessions"


def _load_continue_index(sess_dir: Path) -> dict[str, int | None]:
    idx_file = sess_dir / "sessions.json"
    out: dict[str, int | None] = {}
    if not idx_file.is_file():
        return out
    try:
        data = json.loads(idx_file.read_text(encoding="utf-8", errors="replace"))
    except (OSError, json.JSONDecodeError):
        return out
    if isinstance(data, list):
        for entry in data:
            if isinstance(entry, dict) and isinstance(entry.get("sessionId"), str):
                out[entry["sessionId"]] = _parse_timestamp_ms(entry.get("dateCreated"))
    return out


def detect_continue_workspaces(
    targets: list[str],
    all_workspaces: bool,
    home: Path | None = None,
) -> list[WorkspaceInfo]:
    sess_dir = _continue_sessions_dir(home)
    if not sess_dir.is_dir():
        return []
    matched = False
    for jf in sorted(sess_dir.glob("*.json")):
        if jf.name == "sessions.json":
            continue
        if all_workspaces:
            matched = True
            break
        try:
            data = json.loads(jf.read_text(encoding="utf-8", errors="replace"))
        except (OSError, json.JSONDecodeError):
            continue
        if not isinstance(data, dict):
            continue
        ws_uri = data.get("workspaceDirectory")
        ws_path = parse_workspace_uri(ws_uri) if isinstance(ws_uri, str) else ""
        if ws_path and any(_paths_match(ws_path, t) for t in targets):
            matched = True
            break
    if not matched:
        return []
    return [
        WorkspaceInfo(
            tool="continue",
            workspace_hash="continue",
            storage_dir=sess_dir,
            db_path=sess_dir / "sessions.json",
            workspace_path=None if all_workspaces else targets[0],
            app_name="Continue",
        )
    ]


def read_continue_prompts(ws: WorkspaceInfo, target_paths: list[str] | None = None) -> list[PromptRecord]:
    sess_dir = ws.storage_dir
    if not sess_dir.is_dir():
        return []
    index_ts = _load_continue_index(sess_dir)
    records: list[PromptRecord] = []
    for jf in sorted(sess_dir.glob("*.json")):
        if jf.name == "sessions.json":
            continue
        try:
            data = json.loads(jf.read_text(encoding="utf-8", errors="replace"))
        except (OSError, json.JSONDecodeError):
            continue
        if not isinstance(data, dict):
            continue
        ws_uri = data.get("workspaceDirectory")
        ws_path = parse_workspace_uri(ws_uri) if isinstance(ws_uri, str) and ws_uri else None
        if target_paths is not None and not any(_paths_match(ws_path, t) for t in target_paths):
            continue
        sid = data.get("sessionId") if isinstance(data.get("sessionId"), str) else jf.stem
        title = data.get("title").strip() if isinstance(data.get("title"), str) and data.get("title").strip() else None
        model = data.get("chatModelTitle") if isinstance(data.get("chatModelTitle"), str) else None
        base_ts = index_ts.get(sid)
        if base_ts is None:
            try:
                base_ts = int(jf.stat().st_mtime * 1000)
            except OSError:
                base_ts = None
        history = data.get("history")
        if not isinstance(history, list):
            continue
        for idx, item in enumerate(history):
            if not isinstance(item, dict):
                continue
            msg = item.get("message")
            if not isinstance(msg, dict) or msg.get("role") != "user":
                continue
            text = _extract_text_content(msg.get("content"))
            if not text.strip():
                continue
            ts = _parse_timestamp_ms(item.get("timestamp") or msg.get("timestamp")) or base_ts
            records.append(
                PromptRecord(
                    text=text,
                    unix_ms=ts,
                    generation_uuid=f"{sid}-{idx}",
                    prompt_type="continue",
                    workspace_path=ws_path,
                    workspace_hash="continue",
                    source="continue",
                    tool="continue",
                    session_id=sid,
                    session_title=title,
                    model=model,
                )
            )
    records.sort(key=lambda r: (r.unix_ms is None, r.unix_ms or 0))
    return records


# ---------------------------------------------------------------------------
# Cline & Roo Code (VS Code globalStorage/<ext-id>/tasks/*)
# ---------------------------------------------------------------------------

def _iter_cline_task_dirs(tool: str, home: Path | None = None) -> list[Path]:
    ext_id = _CLINE_EXT_IDS[tool]
    cfg_base = _user_config_base(home)
    task_dirs: list[Path] = []
    seen: set[Path] = set()
    for app_names in VSCODE_TOOL_APP_DIRS.values():
        for app_name in app_names:
            troot = cfg_base / app_name / "User" / "globalStorage" / ext_id / "tasks"
            if not troot.is_dir():
                continue
            for entry in sorted(troot.iterdir()):
                if entry.is_dir() and entry not in seen:
                    seen.add(entry)
                    task_dirs.append(entry)
    return task_dirs


def _cline_task_workspace(task_dir: Path) -> str | None:
    for fname in ("task_metadata.json", "ui_messages.json"):
        p = task_dir / fname
        if not p.is_file():
            continue
        try:
            data = json.loads(p.read_text(encoding="utf-8", errors="replace"))
        except (OSError, json.JSONDecodeError):
            continue
        if isinstance(data, dict):
            for key in ("cwd", "workspace", "workspacePath", "rootPath"):
                val = data.get(key)
                if isinstance(val, str) and val.strip():
                    return parse_workspace_uri(val)
    return None


def detect_cline_workspaces(
    tool: str,
    targets: list[str],
    all_workspaces: bool,
    home: Path | None = None,
) -> list[WorkspaceInfo]:
    task_dirs = _iter_cline_task_dirs(tool, home)
    if not task_dirs:
        return []
    matched = False
    for td in task_dirs:
        if all_workspaces:
            matched = True
            break
        ws_path = _cline_task_workspace(td)
        if ws_path and any(_paths_match(ws_path, t) for t in targets):
            matched = True
            break
    if not matched:
        return []
    return [
        WorkspaceInfo(
            tool=tool,
            workspace_hash=tool,
            storage_dir=task_dirs[0].parent,
            db_path=task_dirs[0].parent,
            workspace_path=None if all_workspaces else targets[0],
            app_name="Cline" if tool == "cline" else "Roo Code",
        )
    ]


def read_cline_prompts(
    ws: WorkspaceInfo,
    target_paths: list[str] | None = None,
    home: Path | None = None,
) -> list[PromptRecord]:
    task_dirs = _iter_cline_task_dirs(ws.tool, home)
    if not task_dirs and ws.storage_dir.is_dir():
        task_dirs = sorted(p for p in ws.storage_dir.iterdir() if p.is_dir())
    records: list[PromptRecord] = []
    for td in task_dirs:
        ws_path = _cline_task_workspace(td)
        if target_paths is not None and not any(_paths_match(ws_path, t) for t in target_paths):
            continue
        base_ts = _parse_timestamp_ms(int(td.name)) if td.name.isdigit() else None
        hist_file = td / "api_conversation_history.json"
        if not hist_file.is_file():
            continue
        try:
            msgs = json.loads(hist_file.read_text(encoding="utf-8", errors="replace"))
        except (OSError, json.JSONDecodeError):
            continue
        if not isinstance(msgs, list):
            continue
        for idx, msg in enumerate(msgs):
            if not isinstance(msg, dict) or msg.get("role") != "user":
                continue
            text = _extract_text_content(msg.get("content"))
            if not text.strip():
                continue
            ts = _parse_timestamp_ms(msg.get("ts") or msg.get("timestamp")) or base_ts
            records.append(
                PromptRecord(
                    text=text,
                    unix_ms=ts,
                    generation_uuid=f"{td.name}-{idx}",
                    prompt_type=ws.tool,
                    workspace_path=ws_path,
                    workspace_hash=ws.tool,
                    source=ws.tool,
                    tool=ws.tool,
                    session_id=td.name,
                )
            )
    records.sort(key=lambda r: (r.unix_ms is None, r.unix_ms or 0))
    return records


# ---------------------------------------------------------------------------
# Aider (<workspace>/.aider.chat.history.md)
# ---------------------------------------------------------------------------

def detect_aider_workspaces(targets: list[str]) -> list[WorkspaceInfo]:
    found: list[WorkspaceInfo] = []
    seen: set[str] = set()
    for t in targets:
        hist = Path(t) / ".aider.chat.history.md"
        if hist.is_file():
            norm = os.path.normpath(os.path.abspath(t))
            if norm not in seen:
                seen.add(norm)
                found.append(
                    WorkspaceInfo(
                        tool="aider",
                        workspace_hash="aider",
                        storage_dir=Path(norm),
                        db_path=hist,
                        workspace_path=norm,
                        app_name="Aider",
                    )
                )
    return found


def read_aider_prompts(ws: WorkspaceInfo) -> list[PromptRecord]:
    if not ws.db_path.is_file():
        return []
    try:
        lines = ws.db_path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    records: list[PromptRecord] = []
    cur_ts: int | None = None
    cur_sess: str | None = None
    in_user = False
    buf: list[str] = []

    def _flush() -> None:
        nonlocal buf
        text = "\n".join(buf).strip()
        buf = []
        if text:
            records.append(
                PromptRecord(
                    text=text,
                    unix_ms=cur_ts,
                    generation_uuid=None,
                    prompt_type="aider",
                    workspace_path=ws.workspace_path,
                    workspace_hash="aider",
                    source="aider",
                    tool="aider",
                    session_id=cur_sess,
                )
            )

    for line in lines:
        sm = _AIDER_SESSION_RE.match(line)
        if sm:
            if in_user:
                _flush()
                in_user = False
            cur_ts = _parse_timestamp_ms(sm.group(1))
            cur_sess = sm.group(1).replace(" ", "_")
            continue
        if line.startswith("#### "):
            if in_user:
                _flush()
            in_user = True
            buf = [line[5:]]
            continue
        if in_user:
            if line.startswith("> ") or line.startswith("#") or line.strip() == "":
                if line.strip() == "":
                    _flush()
                    in_user = False
                elif line.startswith("#"):
                    _flush()
                    in_user = False
                else:
                    buf.append(line)
            else:
                buf.append(line)
    if in_user:
        _flush()
    records.sort(key=lambda r: (r.unix_ms is None, r.unix_ms or 0))
    return records


# ---------------------------------------------------------------------------
# Gemini CLI, OpenCode, Zed, Tongyi Lingma
# ---------------------------------------------------------------------------

def _iter_generic_json_sessions(tool: str, home: Path | None = None) -> list[Path]:
    h = _home_dir(home)
    if tool == "gemini":
        root = h / ".gemini" / "tmp"
        return sorted(root.glob("*/chats/session-*.json")) if root.is_dir() else []
    if tool == "opencode":
        roots = [h / ".local" / "share" / "opencode" / "storage" / "session", h / ".opencode" / "sessions"]
        out: list[Path] = []
        for r in roots:
            if r.is_dir():
                out.extend(sorted(r.rglob("*.json")))
        return out
    if tool == "zed":
        roots = [h / ".local" / "share" / "zed" / "conversations", _user_config_base(home) / "zed" / "conversations"]
        out = []
        for r in roots:
            if r.is_dir():
                out.extend(sorted(r.glob("*.json")))
        return out
    if tool == "lingma":
        root = h / ".lingma"
        if not root.is_dir():
            return []
        out = []
        for sub in ("sessions", "history", "chats"):
            d = root / sub
            if d.is_dir():
                out.extend(sorted(d.rglob("*.json")))
        return out
    return []


def detect_generic_agent_workspaces(
    tool: str,
    targets: list[str],
    all_workspaces: bool,
    home: Path | None = None,
) -> list[WorkspaceInfo]:
    files = _iter_generic_json_sessions(tool, home)
    if not files:
        return []
    matched = all_workspaces
    if not matched:
        for jf in files:
            try:
                data = json.loads(jf.read_text(encoding="utf-8", errors="replace"))
            except (OSError, json.JSONDecodeError):
                continue
            if not isinstance(data, dict):
                continue
            ws_val = data.get("cwd") or data.get("workspace") or data.get("projectPath") or data.get("directory")
            ws_path = parse_workspace_uri(ws_val) if isinstance(ws_val, str) and ws_val else None
            if ws_path and any(_paths_match(ws_path, t) for t in targets):
                matched = True
                break
    if not matched:
        return []
    return [
        WorkspaceInfo(
            tool=tool,
            workspace_hash=tool,
            storage_dir=files[0].parent,
            db_path=files[0],
            workspace_path=None if all_workspaces else targets[0],
            app_name=tool.title(),
        )
    ]


def read_generic_agent_prompts(
    ws: WorkspaceInfo,
    target_paths: list[str] | None = None,
    home: Path | None = None,
) -> list[PromptRecord]:
    files = _iter_generic_json_sessions(ws.tool, home)
    if not files and ws.storage_dir.is_dir():
        files = sorted(ws.storage_dir.glob("*.json"))
    records: list[PromptRecord] = []
    for jf in files:
        try:
            data = json.loads(jf.read_text(encoding="utf-8", errors="replace"))
        except (OSError, json.JSONDecodeError):
            continue
        if not isinstance(data, dict):
            continue
        ws_val = data.get("cwd") or data.get("workspace") or data.get("projectPath") or data.get("directory")
        ws_path = parse_workspace_uri(ws_val) if isinstance(ws_val, str) and ws_val else None
        if target_paths is not None and ws_path is not None:
            if not any(_paths_match(ws_path, t) for t in target_paths):
                continue
        elif target_paths is not None and ws_path is None:
            continue
        sid = data.get("sessionId") or data.get("id") or jf.stem
        sid_str = str(sid)
        title = data.get("title").strip() if isinstance(data.get("title"), str) and data.get("title").strip() else None
        base_ts = _parse_timestamp_ms(data.get("startTime") or data.get("createdAt") or data.get("timestamp"))
        msgs = data.get("messages") or data.get("history") or []
        if not isinstance(msgs, list):
            continue
        for idx, msg in enumerate(msgs):
            if not isinstance(msg, dict):
                continue
            role = msg.get("role") or msg.get("type")
            if role != "user":
                continue
            text = _extract_text_content(msg.get("content") if "content" in msg else msg.get("text"))
            if not text.strip():
                continue
            ts = _parse_timestamp_ms(msg.get("timestamp") or msg.get("createdAt")) or base_ts
            mid = msg.get("id") if isinstance(msg.get("id"), str) else f"{sid_str}-{idx}"
            records.append(
                PromptRecord(
                    text=text,
                    unix_ms=ts,
                    generation_uuid=mid,
                    prompt_type=ws.tool,
                    workspace_path=ws_path,
                    workspace_hash=ws.tool,
                    source=ws.tool,
                    tool=ws.tool,
                    session_id=sid_str,
                    session_title=title,
                )
            )
    records.sort(key=lambda r: (r.unix_ms is None, r.unix_ms or 0))
    return records


def extract_bubble_attached_files(bubble: dict[str, Any]) -> list[str]:
    files: list[str] = []
    seen: set[str] = set()
    for key in ("attachedFileCodeChunksMetadataOnly", "attachedCodeChunks"):
        items = bubble.get(key)
        if isinstance(items, list):
            for it in items:
                if isinstance(it, dict):
                    p = it.get("relativeWorkspacePath") or it.get("fsPath") or it.get("path")
                    if isinstance(p, str) and p.strip():
                        name = Path(p.strip()).name or p.strip()
                        if name not in seen:
                            seen.add(name)
                            files.append(name)
    for f in (bubble.get("attachedFoldersNew") or bubble.get("attachedFolders") or []):
        p = f if isinstance(f, str) else (f.get("path") or f.get("fsPath") if isinstance(f, dict) else None)
        if isinstance(p, str) and p.strip():
            name = Path(p.strip()).name or p.strip()
            if name not in seen:
                seen.add(name)
                files.append(name)
    return files[:8]


def read_cursor_transcript_responses(
    ws: WorkspaceInfo,
    home: Path | None = None,
) -> dict[str, str]:
    """Read optional user-text -> assistant-response mapping from ~/.cursor/projects/*/agent-transcripts/*.jsonl."""
    if ws.tool != "cursor" or not ws.workspace_path:
        return {}
    slug = ws.workspace_path.strip("/").replace("/", "-")
    tdir = _home_dir(home) / ".cursor" / "projects" / slug / "agent-transcripts"
    if not tdir.is_dir():
        return {}

    responses: dict[str, str] = {}
    for jf in sorted(tdir.glob("*.jsonl")):
        last_user: str | None = None
        reply_parts: list[str] = []

        def _commit() -> None:
            if last_user and reply_parts:
                joined = "\n".join(reply_parts).strip()
                if joined:
                    responses[last_user.strip()] = joined

        try:
            with jf.open("r", encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        obj = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if not isinstance(obj, dict):
                        continue
                    role = obj.get("role")
                    msg = obj.get("message") if isinstance(obj.get("message"), dict) else obj
                    txt = _extract_text_content(msg.get("content") if isinstance(msg, dict) else None)
                    if role == "user":
                        _commit()
                        last_user = txt.strip() if txt.strip() else None
                        reply_parts = []
                    elif role == "assistant" and last_user and txt.strip():
                        reply_parts.append(txt.strip())
            _commit()
        except OSError:
            continue
    return responses
