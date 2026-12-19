#!/usr/bin/env python3
# Copyright (C) 2026 Lenik <prompts@bodz.net>
# SPDX-License-Identifier: AGPL-3.0-or-later

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime
import gettext
import json
import locale
import os
from pathlib import Path
import re
import sqlite3
import sys
import time
from typing import Any, Iterable, Iterator
from urllib.parse import unquote, urlparse
import uuid

TEXT_DOMAIN = "prompts"
DEFAULT_DB_PATH = ".vibe/prompts.db"


def init_i18n(argv0: str) -> gettext.NullTranslations:
    try:
        locale.setlocale(locale.LC_ALL, "")
    except locale.Error:
        pass

    localedir = os.environ.get("PROMPTS_LOCALEDIR")
    if not localedir and "/" in argv0:
        build_po = Path(argv0).resolve().parent / "po"
        if build_po.is_dir():
            localedir = str(build_po)

    trans = gettext.translation(TEXT_DOMAIN, localedir=localedir, fallback=True)
    trans.install()
    return trans


@dataclass
class WorkspaceInfo:
    workspace_hash: str
    storage_dir: Path
    db_path: Path
    workspace_path: str | None = None


@dataclass
class PromptRecord:
    text: str
    unix_ms: int | None = None
    generation_uuid: str | None = None
    prompt_type: str | None = None
    command_type: int | None = None
    workspace_path: str | None = None
    workspace_hash: str | None = None
    source: str = "cursor"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def formatted_time(self) -> str:
        if self.unix_ms is None:
            return "---- -- -- --:--:--"
        dt = datetime.fromtimestamp(self.unix_ms / 1000.0)
        return dt.strftime("%Y-%m-%d %H:%M:%S")


def default_cursor_cache_dir() -> Path:
    env_dir = os.environ.get("CURSOR_CACHE_DIR")
    if env_dir:
        return Path(env_dir).expanduser()

    if sys.platform == "win32":
        appdata = os.environ.get("APPDATA")
        if appdata:
            return Path(appdata) / "Cursor" / "User" / "workspaceStorage"
        return Path.home() / "AppData" / "Roaming" / "Cursor" / "User" / "workspaceStorage"

    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "Cursor" / "User" / "workspaceStorage"

    xdg_config = os.environ.get("XDG_CONFIG_HOME")
    base = Path(xdg_config) if xdg_config else (Path.home() / ".config")
    return base / "Cursor" / "User" / "workspaceStorage"


def parse_workspace_uri(uri: str) -> str:
    if not uri:
        return ""
    parsed = urlparse(uri)
    if parsed.scheme == "file":
        path = unquote(parsed.path)
        if len(path) >= 3 and path[0] == "/" and path[2] == ":":
            path = path[1:]
        return os.path.normpath(path)
    return uri


def _path_variants(path: str) -> set[str]:
    norm = os.path.normpath(os.path.abspath(path))
    real = os.path.normpath(os.path.realpath(path))
    return {norm, real}


def iter_workspaces(cache_dir: Path) -> Iterator[WorkspaceInfo]:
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
            workspace_hash=entry.name,
            storage_dir=entry,
            db_path=db_path,
            workspace_path=ws_path,
        )


def find_workspaces_for_path(cache_dir: Path, target_path: str) -> list[WorkspaceInfo]:
    targets = _path_variants(target_path)
    matches: list[WorkspaceInfo] = []
    for ws in iter_workspaces(cache_dir):
        if not ws.workspace_path:
            continue
        if _path_variants(ws.workspace_path) & targets:
            matches.append(ws)
    return matches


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


def read_workspace_prompts(ws: WorkspaceInfo) -> list[PromptRecord]:
    uri = f"file:{ws.db_path}?mode=ro"
    try:
        con = sqlite3.connect(uri, uri=True, timeout=5.0)
    except sqlite3.Error:
        return []

    try:
        generations = _read_item_json(con, "aiService.generations")
        prompts = _read_item_json(con, "aiService.prompts")
    except sqlite3.Error:
        return []
    finally:
        con.close()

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
            )
        )

    records.sort(key=lambda r: (r.unix_ms is None, r.unix_ms or 0))
    return records


def collect_prompts(
    cache_dir: Path,
    workspace_path: str | None = None,
    all_workspaces: bool = False,
) -> list[PromptRecord]:
    if all_workspaces:
        workspaces = list(iter_workspaces(cache_dir))
    else:
        target = workspace_path or os.getcwd()
        workspaces = find_workspaces_for_path(cache_dir, target)

    records: list[PromptRecord] = []
    for ws in workspaces:
        records.extend(read_workspace_prompts(ws))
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


def init_prompts_db(con: sqlite3.Connection) -> None:
    con.execute(
        """
        CREATE TABLE IF NOT EXISTS prompts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            generation_uuid TEXT,
            unix_ms INTEGER,
            prompt_type TEXT,
            command_type INTEGER,
            text TEXT NOT NULL,
            workspace_path TEXT,
            workspace_hash TEXT,
            source TEXT,
            exported_at INTEGER NOT NULL
        )
        """
    )
    con.execute("CREATE INDEX IF NOT EXISTS idx_prompts_unix_ms ON prompts(unix_ms)")
    con.execute("CREATE INDEX IF NOT EXISTS idx_prompts_workspace ON prompts(workspace_path)")
    con.execute("CREATE INDEX IF NOT EXISTS idx_prompts_uuid ON prompts(generation_uuid)")


def export_prompts_to_db(records: Iterable[PromptRecord], db_path: Path) -> tuple[int, int]:
    if db_path.parent and str(db_path.parent) not in ("", "."):
        db_path.parent.mkdir(parents=True, exist_ok=True)

    con = sqlite3.connect(str(db_path))
    inserted = 0
    skipped = 0
    now_ms = int(time.time() * 1000)
    try:
        init_prompts_db(con)
        for rec in records:
            if rec.generation_uuid:
                exists = con.execute(
                    "SELECT 1 FROM prompts WHERE generation_uuid = ?",
                    (rec.generation_uuid,),
                ).fetchone()
            else:
                exists = con.execute(
                    """
                    SELECT 1 FROM prompts
                    WHERE generation_uuid IS NULL
                      AND COALESCE(workspace_path, '') = ?
                      AND text = ?
                    """,
                    (rec.workspace_path or "", rec.text),
                ).fetchone()

            if exists:
                skipped += 1
                continue

            con.execute(
                """
                INSERT INTO prompts (
                    generation_uuid, unix_ms, prompt_type, command_type,
                    text, workspace_path, workspace_hash, source, exported_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    rec.generation_uuid,
                    rec.unix_ms,
                    rec.prompt_type,
                    rec.command_type,
                    rec.text,
                    rec.workspace_path,
                    rec.workspace_hash,
                    rec.source,
                    now_ms,
                ),
            )
            inserted += 1
        con.commit()
    finally:
        con.close()
    return inserted, skipped


def read_prompts_from_db(db_path: Path) -> list[PromptRecord]:
    if not db_path.is_file():
        raise FileNotFoundError(str(db_path))
    con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        rows = con.execute(
            """
            SELECT text, unix_ms, generation_uuid, prompt_type, command_type,
                   workspace_path, workspace_hash, source
            FROM prompts
            ORDER BY unix_ms IS NULL, unix_ms ASC, id ASC
            """
        ).fetchall()
    finally:
        con.close()

    return [
        PromptRecord(
            text=row[0],
            unix_ms=row[1],
            generation_uuid=row[2],
            prompt_type=row[3],
            command_type=row[4],
            workspace_path=row[5],
            workspace_hash=row[6],
            source=row[7] or "db",
        )
        for row in rows
    ]


def import_prompts_to_workspace(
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
