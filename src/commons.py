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

SUPPORTED_TOOLS = ("cursor", "windsurf", "antigravity", "chatgpt")

TOOL_ALIASES: dict[str, str] = {
    "cursor": "cursor",
    "grok": "cursor",
    "grok-build": "cursor",
    "grokbuild": "cursor",
    "grok build": "cursor",
    "windsurf": "windsurf",
    "devin": "windsurf",
    "antigravity": "antigravity",
    "gemini": "antigravity",
    "chatgpt": "chatgpt",
    "codex": "chatgpt",
    "openai": "chatgpt",
}

VSCODE_TOOL_APP_DIRS: dict[str, tuple[str, ...]] = {
    "cursor": ("Cursor", "Grok Build", "Grok Bot"),
    "windsurf": ("Windsurf", "Devin"),
    "antigravity": ("Antigravity",),
}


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


def normalize_tool_name(name: str) -> str:
    key = name.strip().lower()
    if key in TOOL_ALIASES:
        return TOOL_ALIASES[key]
    raise ValueError(f"unsupported tool: {name}")


def _user_config_base(home: Path | None = None) -> Path:
    base_home = home if home is not None else Path.home()
    if sys.platform == "win32":
        appdata = os.environ.get("APPDATA")
        if appdata and home is None:
            return Path(appdata)
        return base_home / "AppData" / "Roaming"
    if sys.platform == "darwin":
        return base_home / "Library" / "Application Support"
    xdg_config = os.environ.get("XDG_CONFIG_HOME")
    if xdg_config and home is None:
        return Path(xdg_config)
    return base_home / ".config"


@dataclass
class WorkspaceInfo:
    tool: str
    workspace_hash: str
    storage_dir: Path
    db_path: Path
    workspace_path: str | None = None
    app_name: str = ""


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
    tool: str = "cursor"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def formatted_time(self) -> str:
        if self.unix_ms is None:
            return "---- -- -- --:--:--"
        dt = datetime.fromtimestamp(self.unix_ms / 1000.0)
        return dt.strftime("%Y-%m-%d %H:%M:%S")


def parse_workspace_uri(uri: str) -> str:
    if not uri:
        return ""
    parsed = urlparse(uri)
    if parsed.scheme == "file":
        path = unquote(parsed.path)
        if len(path) >= 3 and path[0] == "/" and path[2] == ":":
            path = path[1:]
        return os.path.normpath(path)
    return os.path.normpath(uri) if os.path.isabs(uri) else uri


def _path_variants(path: str) -> set[str]:
    norm = os.path.normpath(os.path.abspath(path))
    real = os.path.normpath(os.path.realpath(path))
    return {norm, real}


def _paths_match(a: str | None, b: str | None) -> bool:
    if not a or not b:
        return False
    return bool(_path_variants(a) & _path_variants(b))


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


def _codex_home(home: Path | None = None) -> Path:
    if home is None:
        env = os.environ.get("CODEX_HOME")
        if env:
            return Path(env).expanduser()
        return Path.home() / ".codex"
    return home / ".codex"


def _chatgpt_config_dirs(home: Path | None = None) -> list[Path]:
    cfg = _user_config_base(home)
    dirs = [cfg / "ChatGPT", cfg / "com.openai.chat"]
    return [d for d in dirs if d.is_dir()]


def detect_workspaces(
    workspace_path: str | None = None,
    all_workspaces: bool = False,
    tools: Iterable[str] | None = None,
    home: Path | None = None,
) -> list[WorkspaceInfo]:
    allowed = {normalize_tool_name(t) for t in tools} if tools else set(SUPPORTED_TOOLS)
    target = workspace_path or os.getcwd()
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
                if all_workspaces or _paths_match(ws.workspace_path, target):
                    found.append(ws)

    if "chatgpt" in allowed:
        codex_dir = _codex_home(home)
        if codex_dir.is_dir():
            has_match = all_workspaces or _codex_has_workspace(codex_dir, target)
            if has_match:
                found.append(
                    WorkspaceInfo(
                        tool="chatgpt",
                        workspace_hash="codex",
                        storage_dir=codex_dir,
                        db_path=codex_dir / "history.jsonl",
                        workspace_path=None if all_workspaces else os.path.normpath(os.path.abspath(target)),
                        app_name="Codex",
                    )
                )
        for cg_dir in _chatgpt_config_dirs(home):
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

    return found


def detect_tools_for_workspace(
    workspace_path: str | None = None,
    all_workspaces: bool = False,
    home: Path | None = None,
) -> list[str]:
    workspaces = detect_workspaces(
        workspace_path=workspace_path,
        all_workspaces=all_workspaces,
        home=home,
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


def _parse_timestamp_ms(val: Any) -> int | None:
    if isinstance(val, (int, float)):
        if val > 10_000_000_000:
            return int(val)
        if val > 0:
            return int(val * 1000)
        return None
    if isinstance(val, str) and val:
        try:
            iso = val.replace("Z", "+00:00")
            return int(datetime.fromisoformat(iso).timestamp() * 1000)
        except ValueError:
            return None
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
                )
            )
    return records


def _read_vscode_workspace_prompts(ws: WorkspaceInfo) -> list[PromptRecord]:
    uri = f"file:{ws.db_path}?mode=ro"
    generations = None
    prompts = None
    try:
        con = sqlite3.connect(uri, uri=True, timeout=5.0)
        try:
            generations = _read_item_json(con, "aiService.generations")
            prompts = _read_item_json(con, "aiService.prompts")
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

    for rec in _read_vscode_chat_sessions(ws):
        if rec.text not in seen_texts:
            seen_texts.add(rec.text)
            records.append(rec)

    records.sort(key=lambda r: (r.unix_ms is None, r.unix_ms or 0))
    return records


def _iter_codex_state_dbs(codex_dir: Path) -> list[Path]:
    return sorted(codex_dir.glob("state_*.sqlite"))


def _codex_has_workspace(codex_dir: Path, target_path: str) -> bool:
    for db_path in _iter_codex_state_dbs(codex_dir):
        try:
            con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=5.0)
            try:
                rows = con.execute("SELECT DISTINCT cwd FROM threads WHERE cwd IS NOT NULL").fetchall()
                for (cwd,) in rows:
                    if _paths_match(cwd, target_path):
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
) -> list[PromptRecord]:
    if not rollout_path.is_file():
        return []
    records: list[PromptRecord] = []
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
                payload = obj.get("payload")
                if not isinstance(payload, dict):
                    continue
                text: str | None = None
                if obj.get("type") == "event_msg" and payload.get("type") == "user_message":
                    msg = payload.get("message")
                    if isinstance(msg, str) and msg.strip():
                        text = msg
                elif obj.get("type") == "response_item" and payload.get("role") == "user":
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
                    records.append(
                        PromptRecord(
                            text=text,
                            unix_ms=ts,
                            generation_uuid=thread_id,
                            prompt_type="codex",
                            command_type=None,
                            workspace_path=workspace_path,
                            workspace_hash="codex",
                            source="codex-rollout",
                            tool="chatgpt",
                        )
                    )
    except OSError:
        pass
    return records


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
                )
            )
    return records


def _read_chatgpt_prompts(ws: WorkspaceInfo) -> list[PromptRecord]:
    if ws.workspace_hash == "chatgpt-desktop":
        return _read_chatgpt_conversations(ws.db_path)

    codex_dir = ws.storage_dir
    target = ws.workspace_path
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
            if target is not None and not _paths_match(cwd, target):
                continue
            rollout_records = (
                _read_codex_rollout_prompts(Path(rollout_path), cwd, tid)
                if isinstance(rollout_path, str) and rollout_path
                else []
            )
            if rollout_records:
                for rec in rollout_records:
                    key = (rec.workspace_path, rec.text)
                    if key not in seen:
                        seen.add(key)
                        records.append(rec)
            elif isinstance(first_msg, str) and first_msg.strip():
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
                    if target is not None and not _paths_match(cwd, target):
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
                        )
                    )
        except OSError:
            pass

    records.sort(key=lambda r: (r.unix_ms is None, r.unix_ms or 0))
    return records


def read_workspace_prompts(ws: WorkspaceInfo) -> list[PromptRecord]:
    if ws.tool == "chatgpt":
        return _read_chatgpt_prompts(ws)
    return _read_vscode_workspace_prompts(ws)


def collect_prompts(
    workspace_path: str | None = None,
    all_workspaces: bool = False,
    tools: Iterable[str] | None = None,
    home: Path | None = None,
) -> list[PromptRecord]:
    workspaces = detect_workspaces(
        workspace_path=workspace_path,
        all_workspaces=all_workspaces,
        tools=tools,
        home=home,
    )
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
            tool TEXT,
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
    cols = {row[1] for row in con.execute("PRAGMA table_info(prompts)").fetchall()}
    if "tool" not in cols:
        con.execute("ALTER TABLE prompts ADD COLUMN tool TEXT")
    con.execute("CREATE INDEX IF NOT EXISTS idx_prompts_unix_ms ON prompts(unix_ms)")
    con.execute("CREATE INDEX IF NOT EXISTS idx_prompts_workspace ON prompts(workspace_path)")
    con.execute("CREATE INDEX IF NOT EXISTS idx_prompts_uuid ON prompts(generation_uuid)")
    con.execute("CREATE INDEX IF NOT EXISTS idx_prompts_tool ON prompts(tool)")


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
                    "SELECT 1 FROM prompts WHERE generation_uuid = ? AND COALESCE(tool, '') = ?",
                    (rec.generation_uuid, rec.tool or ""),
                ).fetchone()
            else:
                exists = con.execute(
                    """
                    SELECT 1 FROM prompts
                    WHERE generation_uuid IS NULL
                      AND COALESCE(tool, '') = ?
                      AND COALESCE(workspace_path, '') = ?
                      AND text = ?
                    """,
                    (rec.tool or "", rec.workspace_path or "", rec.text),
                ).fetchone()

            if exists:
                skipped += 1
                continue

            con.execute(
                """
                INSERT INTO prompts (
                    tool, generation_uuid, unix_ms, prompt_type, command_type,
                    text, workspace_path, workspace_hash, source, exported_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    rec.tool,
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
        cols = {row[1] for row in con.execute("PRAGMA table_info(prompts)").fetchall()}
        tool_expr = "tool" if "tool" in cols else "'cursor'"
        rows = con.execute(
            f"""
            SELECT text, unix_ms, generation_uuid, prompt_type, command_type,
                   workspace_path, workspace_hash, source, {tool_expr}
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
            tool=row[8] or "cursor",
        )
        for row in rows
    ]


def _import_prompts_to_codex(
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


def import_prompts_to_workspace(
    records: Iterable[PromptRecord],
    ws: WorkspaceInfo,
) -> tuple[int, int]:
    if ws.tool == "chatgpt":
        if ws.workspace_hash == "codex":
            return _import_prompts_to_codex(records, ws)
        return 0, 0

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
