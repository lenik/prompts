#!/usr/bin/env python3
# Copyright (C) 2026 Lenik <prompts@bodz.net>
# SPDX-License-Identifier: AGPL-3.0-or-later

from __future__ import annotations

import json
import os
from pathlib import Path
import sqlite3
import time
from typing import Iterable
import uuid

from prompts_commons import (
    PromptRecord,
    WorkspaceInfo,
    _parse_timestamp_ms,
    _paths_match,
    _user_config_base,
)


def codex_home(home: Path | None = None) -> Path:
    if home is None:
        env = os.environ.get("CODEX_HOME")
        if env:
            return Path(env).expanduser()
        return Path.home() / ".codex"
    return home / ".codex"


def chatgpt_config_dirs(home: Path | None = None) -> list[Path]:
    cfg = _user_config_base(home)
    dirs = [cfg / "ChatGPT", cfg / "com.openai.chat"]
    return [d for d in dirs if d.is_dir()]


def _iter_codex_state_dbs(codex_dir: Path) -> list[Path]:
    return sorted(codex_dir.glob("state_*.sqlite"))


def codex_has_workspace(codex_dir: Path, target_path: str) -> bool:
    for db_path in _iter_codex_state_dbs(codex_dir):
        try:
            con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=5.0)
            try:
                rows = con.execute(
                    "SELECT cwd, rollout_path FROM threads WHERE cwd IS NOT NULL"
                ).fetchall()
                for cwd, rollout_path in rows:
                    if not _paths_match(cwd, target_path):
                        continue
                    if isinstance(rollout_path, str) and rollout_path:
                        recs, saw_ext = _read_codex_rollout_prompts(Path(rollout_path), cwd, None)
                        if not recs and saw_ext:
                            continue
                    return True
            finally:
                con.close()
        except sqlite3.Error:
            pass

    hist = codex_dir / "history.jsonl"
    if hist.is_file():
        try:
            with hist.open("r", encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        obj = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if isinstance(obj, dict) and _paths_match(obj.get("cwd"), target_path):
                        return True
        except OSError:
            pass

    return False


def _read_codex_rollout_prompts(
    rollout_path: Path,
    workspace_path: str | None,
    thread_id: str | None,
) -> tuple[list[PromptRecord], bool]:
    if not rollout_path.is_file():
        return [], False
    records: list[PromptRecord] = []
    active_rec: PromptRecord | None = None
    active_end_ms: int | None = None
    current_model: str | None = None
    in_external_import = False
    saw_external_import = False

    def _finalize_turn() -> None:
        nonlocal active_rec, active_end_ms
        if active_rec is not None and active_rec.unix_ms is not None and active_end_ms is not None:
            if active_end_ms > active_rec.unix_ms and active_rec.spend_ms is None:
                active_rec.spend_ms = active_end_ms - active_rec.unix_ms
        active_rec = None
        active_end_ms = None

    try:
        with rollout_path.open("r", encoding="utf-8", errors="replace") as fh:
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
                ts = _parse_timestamp_ms(obj.get("timestamp"))
                ev_type = obj.get("type")
                payload = obj.get("payload")
                if not isinstance(payload, dict):
                    continue

                if ev_type == "event_msg" and payload.get("type") == "task_started":
                    turn_id = payload.get("turn_id")
                    if isinstance(turn_id, str) and turn_id.startswith("external-import-"):
                        _finalize_turn()
                        in_external_import = True
                        saw_external_import = True
                    else:
                        in_external_import = False
                    continue

                if ev_type == "event_msg" and payload.get("type") == "task_complete":
                    if not in_external_import:
                        cand_ms = _parse_timestamp_ms(payload.get("completed_at_ms")) or ts
                        if cand_ms is not None and (active_end_ms is None or cand_ms > active_end_ms):
                            active_end_ms = cand_ms
                        _finalize_turn()
                    in_external_import = False
                    continue

                if in_external_import:
                    continue

                if ev_type == "turn_context":
                    mdl = payload.get("model")
                    if isinstance(mdl, str) and mdl.strip():
                        current_model = mdl.strip()
                        if active_rec is not None and active_rec.model is None:
                            active_rec.model = current_model
                    continue

                text: str | None = None
                if ev_type == "event_msg" and payload.get("type") == "user_message":
                    msg = payload.get("message")
                    if isinstance(msg, str) and msg.strip():
                        text = msg
                elif ev_type == "response_item" and payload.get("role") == "user":
                    content = payload.get("content")
                    if isinstance(content, list):
                        parts = [
                            c.get("text", "")
                            for c in content
                            if isinstance(c, dict) and isinstance(c.get("text"), str)
                        ]
                        joined = "\n".join(p for p in parts if p.strip())
                        if joined.strip():
                            text = joined

                if text:
                    _finalize_turn()
                    rec = PromptRecord(
                        text=text,
                        unix_ms=ts,
                        generation_uuid=thread_id,
                        prompt_type="codex",
                        command_type=None,
                        workspace_path=workspace_path,
                        workspace_hash="codex",
                        source="codex-rollout",
                        tool="chatgpt",
                        session_id=thread_id,
                        model=current_model,
                    )
                    records.append(rec)
                    active_rec = rec
                    active_end_ms = ts
                elif active_rec is not None:
                    cand_ms = _parse_timestamp_ms(payload.get("completed_at_ms")) or ts
                    if cand_ms is not None and (active_end_ms is None or cand_ms > active_end_ms):
                        active_end_ms = cand_ms
        _finalize_turn()
    except OSError:
        pass
    return records, saw_external_import


def _read_chatgpt_conversations(conv_path: Path) -> list[PromptRecord]:
    try:
        data = json.loads(conv_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    if not isinstance(data, list):
        return []
    records: list[PromptRecord] = []
    for conv in data:
        if not isinstance(conv, dict):
            continue
        conv_id = conv.get("id") if isinstance(conv.get("id"), str) else None
        conv_title = conv.get("title").strip() if isinstance(conv.get("title"), str) and conv.get("title").strip() else None
        mapping = conv.get("mapping")
        if not isinstance(mapping, dict):
            continue
        for node_id, node in mapping.items():
            if not isinstance(node, dict):
                continue
            msg = node.get("message")
            if not isinstance(msg, dict):
                continue
            author = msg.get("author")
            if not isinstance(author, dict) or author.get("role") != "user":
                continue
            content = msg.get("content")
            if not isinstance(content, dict):
                continue
            parts = content.get("parts")
            if not isinstance(parts, list):
                continue
            text = "\n".join(p for p in parts if isinstance(p, str) and p.strip())
            if not text.strip():
                continue
            ts = _parse_timestamp_ms(msg.get("create_time"))
            spend_ms: int | None = None
            model_name: str | None = None
            children = node.get("children")
            if isinstance(children, list):
                for cid in children:
                    cnode = mapping.get(cid)
                    if not isinstance(cnode, dict):
                        continue
                    cmsg = cnode.get("message")
                    if not isinstance(cmsg, dict):
                        continue
                    cauth = cmsg.get("author")
                    if isinstance(cauth, dict) and cauth.get("role") == "assistant":
                        cts = _parse_timestamp_ms(cmsg.get("update_time") or cmsg.get("create_time"))
                        if ts is not None and cts is not None and cts > ts:
                            spend_ms = cts - ts
                        cmeta = cmsg.get("metadata")
                        if isinstance(cmeta, dict) and isinstance(cmeta.get("model_slug"), str):
                            model_name = cmeta["model_slug"]
                        break
            records.append(
                PromptRecord(
                    text=text,
                    unix_ms=ts,
                    generation_uuid=str(msg.get("id") or node_id),
                    prompt_type="chatgpt",
                    command_type=None,
                    workspace_path=None,
                    workspace_hash="chatgpt-desktop",
                    source="chatgpt-conversations",
                    tool="chatgpt",
                    session_id=conv_id,
                    session_title=conv_title,
                    spend_ms=spend_ms,
                    model=model_name,
                )
            )
    return records


def read_chatgpt_prompts(
    ws: WorkspaceInfo,
    target_paths: list[str] | None = None,
) -> list[PromptRecord]:
    if ws.workspace_hash == "chatgpt-desktop":
        return _read_chatgpt_conversations(ws.db_path)

    codex_dir = ws.storage_dir
    targets = target_paths if target_paths is not None else ([ws.workspace_path] if ws.workspace_path else None)
    records: list[PromptRecord] = []
    seen: set[tuple[str | None, str]] = set()

    for db_path in _iter_codex_state_dbs(codex_dir):
        try:
            con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=5.0)
            try:
                rows = con.execute(
                    "SELECT id, rollout_path, created_at, cwd, first_user_message FROM threads"
                ).fetchall()
            finally:
                con.close()
        except sqlite3.Error:
            continue

        for tid, rollout_path, created_at, cwd, first_msg in rows:
            if targets is not None and not any(_paths_match(cwd, t) for t in targets):
                continue
            rollout_records, saw_ext_import = (
                _read_codex_rollout_prompts(Path(rollout_path), cwd, tid)
                if isinstance(rollout_path, str) and rollout_path
                else ([], False)
            )
            if rollout_records:
                for rec in rollout_records:
                    key = (rec.workspace_path, rec.text)
                    if key not in seen:
                        seen.add(key)
                        records.append(rec)
            elif not saw_ext_import and isinstance(first_msg, str) and first_msg.strip():
                key = (cwd, first_msg)
                if key not in seen:
                    seen.add(key)
                    records.append(
                        PromptRecord(
                            text=first_msg,
                            unix_ms=_parse_timestamp_ms(created_at),
                            generation_uuid=tid,
                            prompt_type="codex",
                            command_type=None,
                            workspace_path=cwd,
                            workspace_hash="codex",
                            source="codex-state",
                            tool="chatgpt",
                            session_id=tid,
                        )
                    )

    hist = codex_dir / "history.jsonl"
    if hist.is_file():
        try:
            with hist.open("r", encoding="utf-8", errors="replace") as fh:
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
                    cwd = obj.get("cwd") if isinstance(obj.get("cwd"), str) else None
                    if targets is not None and not any(_paths_match(cwd, t) for t in targets):
                        continue
                    text = obj.get("text") or obj.get("prompt")
                    if not isinstance(text, str) or not text.strip():
                        continue
                    key = (cwd, text)
                    if key in seen:
                        continue
                    seen.add(key)
                    ts = _parse_timestamp_ms(obj.get("ts") or obj.get("timestamp"))
                    sid = obj.get("session_id") if isinstance(obj.get("session_id"), str) else None
                    records.append(
                        PromptRecord(
                            text=text,
                            unix_ms=ts,
                            generation_uuid=sid,
                            prompt_type="codex",
                            command_type=None,
                            workspace_path=cwd,
                            workspace_hash="codex",
                            source="codex-history",
                            tool="chatgpt",
                            session_id=sid,
                        )
                    )
        except OSError:
            pass

    records.sort(key=lambda r: (r.unix_ms is None, r.unix_ms or 0))
    return records


def import_prompts_to_codex(
    records: Iterable[PromptRecord],
    ws: WorkspaceInfo,
) -> tuple[int, int]:
    hist = ws.storage_dir / "history.jsonl"
    existing_texts: set[tuple[str | None, str]] = set()
    if hist.is_file():
        try:
            with hist.open("r", encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        obj = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if isinstance(obj, dict):
                        txt = obj.get("text") or obj.get("prompt")
                        cwd = obj.get("cwd") if isinstance(obj.get("cwd"), str) else None
                        if isinstance(txt, str):
                            existing_texts.add((cwd, txt))
        except OSError:
            pass

    added = 0
    now_s = int(time.time())
    with hist.open("a", encoding="utf-8") as fh:
        for rec in records:
            if not rec.text.strip():
                continue
            cwd = ws.workspace_path or rec.workspace_path
            if (cwd, rec.text) in existing_texts:
                continue
            entry = {
                "session_id": rec.generation_uuid or str(uuid.uuid4()),
                "ts": int(rec.unix_ms / 1000) if rec.unix_ms else now_s,
                "cwd": cwd,
                "text": rec.text,
            }
            fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
            existing_texts.add((cwd, rec.text))
            added += 1
    return added, added
