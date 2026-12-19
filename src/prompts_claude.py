#!/usr/bin/env python3
# Copyright (C) 2026 Lenik <prompts@bodz.net>
# SPDX-License-Identifier: AGPL-3.0-or-later

from __future__ import annotations

import json
import os
from pathlib import Path
import time
from typing import Iterable
import uuid

from prompts_commons import (
    PromptRecord,
    WorkspaceInfo,
    _parse_timestamp_ms,
    _paths_match,
)


def claude_home(home: Path | None = None) -> Path:
    if home is None:
        env = os.environ.get("CLAUDE_CONFIG_DIR")
        if env:
            return Path(env).expanduser()
        return Path.home() / ".claude"
    return home / ".claude"


def _iter_claude_session_files(claude_dir: Path) -> list[Path]:
    projects_dir = claude_dir / "projects"
    if not projects_dir.is_dir():
        return []
    return sorted(projects_dir.glob("*/*.jsonl"))


def _extract_claude_user_text(message: object) -> str:
    if isinstance(message, str):
        return message
    if not isinstance(message, dict):
        return ""
    content = message.get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, str) and item.strip():
                parts.append(item)
            elif isinstance(item, dict) and item.get("type") == "text":
                txt = item.get("text")
                if isinstance(txt, str) and txt.strip():
                    parts.append(txt)
        return "\n".join(parts)
    return ""


def claude_has_workspace(claude_dir: Path, target_paths: list[str]) -> bool:
    for jf in _iter_claude_session_files(claude_dir):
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
                    if isinstance(obj, dict):
                        cwd = obj.get("cwd")
                        if isinstance(cwd, str) and any(_paths_match(cwd, t) for t in target_paths):
                            return True
        except OSError:
            pass

    hist = claude_dir / "history.jsonl"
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
                        proj = obj.get("project") or obj.get("cwd")
                        if isinstance(proj, str) and any(_paths_match(proj, t) for t in target_paths):
                            return True
        except OSError:
            pass

    return False


def read_claude_prompts(ws: WorkspaceInfo, target_paths: list[str] | None = None) -> list[PromptRecord]:
    claude_dir = ws.storage_dir
    targets = target_paths if target_paths is not None else ([ws.workspace_path] if ws.workspace_path else None)
    records: list[PromptRecord] = []
    seen: set[tuple[str | None, str]] = set()

    for jf in _iter_claude_session_files(claude_dir):
        active_rec: PromptRecord | None = None
        active_end_ms: int | None = None

        def _finalize_claude_turn() -> None:
            nonlocal active_rec, active_end_ms
            if (
                active_rec is not None
                and active_rec.spend_ms is None
                and active_rec.unix_ms is not None
                and active_end_ms is not None
                and active_end_ms > active_rec.unix_ms
            ):
                active_rec.spend_ms = active_end_ms - active_rec.unix_ms
            active_rec = None
            active_end_ms = None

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
                    ev_type = obj.get("type")
                    if ev_type == "user":
                        if obj.get("isMeta"):
                            continue
                        cwd = obj.get("cwd") if isinstance(obj.get("cwd"), str) else None
                        if targets is not None and not any(_paths_match(cwd, t) for t in targets):
                            _finalize_claude_turn()
                            continue
                        text = _extract_claude_user_text(obj.get("message"))
                        if not text.strip():
                            continue
                        _finalize_claude_turn()
                        key = (cwd, text)
                        if key in seen:
                            continue
                        seen.add(key)
                        ts = _parse_timestamp_ms(obj.get("timestamp"))
                        sid = obj.get("sessionId") if isinstance(obj.get("sessionId"), str) else jf.stem
                        uid = obj.get("uuid") if isinstance(obj.get("uuid"), str) else None
                        rec = PromptRecord(
                            text=text,
                            unix_ms=ts,
                            generation_uuid=uid,
                            prompt_type="claude",
                            command_type=None,
                            workspace_path=cwd,
                            workspace_hash="claude",
                            source="claude-session",
                            tool="claude",
                            session_id=sid,
                        )
                        records.append(rec)
                        active_rec = rec
                        active_end_ms = ts
                    elif active_rec is not None:
                        if ev_type == "system" and obj.get("subtype") == "turn_duration":
                            dur = obj.get("durationMs")
                            if isinstance(dur, (int, float)) and dur >= 0:
                                active_rec.spend_ms = int(round(dur))
                            _finalize_claude_turn()
                        elif ev_type == "assistant":
                            ts = _parse_timestamp_ms(obj.get("timestamp"))
                            if ts is not None and (active_end_ms is None or ts > active_end_ms):
                                active_end_ms = ts
                            msg = obj.get("message")
                            if isinstance(msg, dict) and isinstance(msg.get("model"), str) and active_rec.model is None:
                                active_rec.model = msg["model"]
            _finalize_claude_turn()
        except OSError:
            continue

    hist = claude_dir / "history.jsonl"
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
                    proj = obj.get("project") or obj.get("cwd")
                    cwd = proj if isinstance(proj, str) else None
                    if targets is not None and not any(_paths_match(cwd, t) for t in targets):
                        continue
                    text = obj.get("display") or obj.get("text") or obj.get("prompt")
                    if not isinstance(text, str) or not text.strip():
                        continue
                    key = (cwd, text)
                    if key in seen:
                        continue
                    seen.add(key)
                    ts = _parse_timestamp_ms(obj.get("timestamp") or obj.get("ts"))
                    sid = obj.get("sessionId") if isinstance(obj.get("sessionId"), str) else None
                    records.append(
                        PromptRecord(
                            text=text,
                            unix_ms=ts,
                            generation_uuid=sid,
                            prompt_type="claude",
                            command_type=None,
                            workspace_path=cwd,
                            workspace_hash="claude",
                            source="claude-history",
                            tool="claude",
                            session_id=sid,
                        )
                    )
        except OSError:
            pass

    records.sort(key=lambda r: (r.unix_ms is None, r.unix_ms or 0))
    return records


def import_prompts_to_claude(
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
                        txt = obj.get("display") or obj.get("text")
                        proj = obj.get("project") or obj.get("cwd")
                        if isinstance(txt, str):
                            existing_texts.add((proj if isinstance(proj, str) else None, txt))
        except OSError:
            pass

    added = 0
    now_ms = int(time.time() * 1000)
    with hist.open("a", encoding="utf-8") as fh:
        for rec in records:
            if not rec.text.strip():
                continue
            proj = ws.workspace_path or rec.workspace_path
            if (proj, rec.text) in existing_texts:
                continue
            entry = {
                "display": rec.text,
                "timestamp": rec.unix_ms if rec.unix_ms is not None else now_ms,
                "project": proj,
                "sessionId": rec.session_id or rec.generation_uuid or str(uuid.uuid4()),
            }
            fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
            existing_texts.add((proj, rec.text))
            added += 1
    return added, added
