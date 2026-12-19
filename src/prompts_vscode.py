#!/usr/bin/env python3
# Copyright (C) 2026 Lenik <prompts@bodz.net>
# SPDX-License-Identifier: AGPL-3.0-or-later

from __future__ import annotations

import json
from pathlib import Path
import sqlite3
import time
from typing import Any, Iterable, Iterator
import uuid

from prompts_agents import extract_bubble_attached_files
from prompts_commons import (
    PromptRecord,
    WorkspaceInfo,
    _parse_timestamp_ms,
    parse_duration_ms,
    parse_workspace_uri,
)


def iter_vscode_workspaces(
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
        session_title = (
            data.get("customTitle")
            if isinstance(data.get("customTitle"), str) and data.get("customTitle").strip()
            else (data.get("title") if isinstance(data.get("title"), str) and data.get("title").strip() else None)
        )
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
            spend_ms: int | None = None
            res = req.get("result")
            if isinstance(res, dict):
                timings = res.get("timings")
                if isinstance(timings, dict):
                    spend_ms = parse_duration_ms(timings.get("totalElapsed"))
            if spend_ms is None and ts is not None:
                done_ts = _parse_timestamp_ms(
                    req.get("responseCompletedAt") or req.get("completedAt")
                )
                if done_ts is not None and done_ts >= ts:
                    spend_ms = done_ts - ts
            model_name = req.get("modelId") if isinstance(req.get("modelId"), str) and req.get("modelId") else None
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
                    session_title=session_title,
                    spend_ms=spend_ms,
                    model=model_name,
                )
            )
    return records


def _extract_composer_ids(composer_data: Any) -> list[str]:
    if not isinstance(composer_data, dict):
        return []
    ids: list[str] = []
    seen: set[str] = set()

    def _add(val: Any) -> None:
        if isinstance(val, str) and val and val not in seen:
            seen.add(val)
            ids.append(val)

    all_c = composer_data.get("allComposers")
    if isinstance(all_c, list):
        for entry in all_c:
            if isinstance(entry, dict):
                _add(entry.get("composerId"))
            elif isinstance(entry, str):
                _add(entry)
    for field in ("selectedComposerIds", "lastFocusedComposerIds"):
        lst = composer_data.get(field)
        if isinstance(lst, list):
            for cid in lst:
                _add(cid)
    return ids


def _read_cursor_global_turn_meta(
    ws: WorkspaceInfo,
    composer_ids: list[str],
) -> list[dict[str, Any]]:
    """Extract per-turn session_id, session_title, spend_ms, and model from Cursor's globalStorage."""
    global_db = ws.storage_dir.parent.parent / "globalStorage" / "state.vscdb"
    if not global_db.is_file():
        return []

    turns: list[dict[str, Any]] = []
    try:
        con = sqlite3.connect(f"file:{global_db}?mode=ro", uri=True, timeout=2.0)
        try:
            tables = {
                row[0]
                for row in con.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
            }
            if "cursorDiskKV" not in tables:
                return []

            composer_titles: dict[str, str | None] = {}
            ordered_cids: list[str] = []

            def _register_cid(cid: str, title: str | None = None) -> None:
                if not cid:
                    return
                if cid not in composer_titles:
                    ordered_cids.append(cid)
                    composer_titles[cid] = title
                elif title and not composer_titles[cid]:
                    composer_titles[cid] = title

            if "composerHeaders" in tables and ws.workspace_hash:
                hrows = con.execute(
                    "SELECT composerId, value FROM composerHeaders "
                    "WHERE workspaceId = ? AND (isSubagent IS NULL OR isSubagent = 0)",
                    (ws.workspace_hash,),
                ).fetchall()
                for cid, raw_val in hrows:
                    if not isinstance(cid, str) or not cid:
                        continue
                    title: str | None = None
                    if raw_val:
                        if isinstance(raw_val, bytes):
                            raw_val = raw_val.decode("utf-8", errors="replace")
                        try:
                            hd = json.loads(raw_val)
                            if isinstance(hd, dict) and isinstance(hd.get("name"), str) and hd["name"].strip():
                                title = hd["name"].strip()
                        except (json.JSONDecodeError, TypeError):
                            pass
                    _register_cid(cid, title)

            for cid in composer_ids:
                _register_cid(cid)

            if not ordered_cids:
                return []

            for cid in ordered_cids:
                title = composer_titles.get(cid)
                if not title:
                    crow = con.execute(
                        "SELECT value FROM cursorDiskKV WHERE key = ?",
                        (f"composerData:{cid}",),
                    ).fetchone()
                    if crow and crow[0] is not None:
                        craw = crow[0].decode("utf-8", errors="replace") if isinstance(crow[0], bytes) else crow[0]
                        try:
                            cdata = json.loads(craw)
                            if isinstance(cdata, dict) and isinstance(cdata.get("name"), str) and cdata["name"].strip():
                                title = cdata["name"].strip()
                        except (json.JSONDecodeError, TypeError):
                            pass

                # Primary-key prefix range avoids full-table scan on large global DBs
                rows = con.execute(
                    "SELECT value FROM cursorDiskKV WHERE key >= ? AND key < ?",
                    (f"bubbleId:{cid}:", f"bubbleId:{cid};"),
                ).fetchall()
                if not rows:
                    continue
                bubbles: list[tuple[int, dict[str, Any]]] = []
                for (raw,) in rows:
                    if raw is None:
                        continue
                    if isinstance(raw, bytes):
                        raw = raw.decode("utf-8", errors="replace")
                    try:
                        b = json.loads(raw)
                    except (json.JSONDecodeError, TypeError):
                        continue
                    if not isinstance(b, dict):
                        continue
                    ts = _parse_timestamp_ms(b.get("createdAt"))
                    if ts is None:
                        continue
                    bubbles.append((ts, b))
                bubbles.sort(key=lambda item: item[0])

                cur: dict[str, Any] | None = None
                for ts, b in bubbles:
                    btype = b.get("type")
                    if btype == 1:
                        text = b.get("text")
                        if isinstance(text, str) and text.strip():
                            model_name: str | None = None
                            mi = b.get("modelInfo")
                            if isinstance(mi, dict):
                                mn = mi.get("modelName")
                                if isinstance(mn, str) and mn and mn != "default":
                                    model_name = mn
                            cur = {
                                "text": text,
                                "start_ms": ts,
                                "end_ms": ts,
                                "model": model_name,
                                "session_id": cid,
                                "session_title": title,
                                "files": extract_bubble_attached_files(b),
                            }
                            turns.append(cur)
                        else:
                            cur = None
                    elif btype == 2 and cur is not None:
                        if ts > cur["end_ms"]:
                            cur["end_ms"] = ts
                        ti = b.get("timingInfo")
                        if isinstance(ti, dict):
                            end_t = _parse_timestamp_ms(ti.get("clientEndTime"))
                            if end_t is not None and end_t > cur["end_ms"]:
                                cur["end_ms"] = end_t
                        if cur["model"] is None:
                            mi = b.get("modelInfo")
                            if isinstance(mi, dict):
                                mn = mi.get("modelName")
                                if isinstance(mn, str) and mn and mn != "default":
                                    cur["model"] = mn
        finally:
            con.close()
    except sqlite3.Error:
        return []

    return turns


def _enrich_records_with_turn_meta(
    records: list[PromptRecord],
    turns: list[dict[str, Any]],
) -> None:
    if not turns:
        return
    by_text: dict[str, list[dict[str, Any]]] = {}
    for t in turns:
        by_text.setdefault(t["text"].strip(), []).append(t)

    for rec in records:
        candidates = by_text.get(rec.text.strip())
        if not candidates:
            continue
        if rec.unix_ms is not None:
            best = min(candidates, key=lambda c: abs(c["start_ms"] - rec.unix_ms))
        else:
            best = candidates[0]
        spend_ms = best["end_ms"] - best["start_ms"]
        if rec.spend_ms is None and spend_ms > 0:
            rec.spend_ms = spend_ms
        if rec.model is None and best.get("model"):
            rec.model = best["model"]
        if rec.session_id is None and best.get("session_id"):
            rec.session_id = best["session_id"]
        if rec.session_title is None and best.get("session_title"):
            rec.session_title = best["session_title"]
        if best.get("files") and "files" not in rec.extras:
            rec.extras["files"] = ", ".join(best["files"])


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
            spend_ms: int | None = None
            model_name: str | None = None
            if isinstance(entry, str):
                text = entry
            elif isinstance(entry, dict):
                for tfield in ("inputText", "text", "prompt", "query", "message"):
                    v = entry.get(tfield)
                    if isinstance(v, str) and v.strip():
                        text = v
                        break
                ts = _parse_timestamp_ms(entry.get("timestamp") or entry.get("createdAt") or entry.get("time"))
                for dfield in ("spendMs", "durationMs", "elapsedMs", "duration"):
                    if entry.get(dfield) is not None:
                        spend_ms = parse_duration_ms(entry.get(dfield))
                        if spend_ms is not None:
                            break
                mn = entry.get("model") or entry.get("modelId")
                if isinstance(mn, str) and mn.strip():
                    model_name = mn.strip()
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
                        spend_ms=spend_ms,
                        model=model_name,
                    )
                )
    return records


def read_vscode_workspace_prompts(
    ws: WorkspaceInfo,
    *,
    home: Path | None = None,
    with_responses: bool = False,
) -> list[PromptRecord]:
    uri = f"file:{ws.db_path}?mode=ro"
    generations = None
    prompts = None
    composer_data = None
    extra_records: list[PromptRecord] = []
    try:
        con = sqlite3.connect(uri, uri=True, timeout=5.0)
        try:
            generations = _read_item_json(con, "aiService.generations")
            prompts = _read_item_json(con, "aiService.prompts")
            composer_data = _read_item_json(con, "composer.composerData")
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

    if not records:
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

    composer_ids = _extract_composer_ids(composer_data)
    if records:
        _enrich_records_with_turn_meta(records, _read_cursor_global_turn_meta(ws, composer_ids))
        if with_responses and ws.tool == "cursor":
            from prompts_agents import read_cursor_transcript_responses
            replies = read_cursor_transcript_responses(ws, home=home)
            for rec in records:
                if rec.response is None:
                    rep = replies.get(rec.text.strip())
                    if rep:
                        rec.response = rep

    records.sort(key=lambda r: (r.unix_ms is None, r.unix_ms or 0))
    return records


def import_prompts_to_vscode(
    records: Iterable[PromptRecord],
    ws: WorkspaceInfo,
) -> tuple[int, int]:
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
