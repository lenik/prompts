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
DEFAULT_STORE_DIR = ".vibe"
SESSION_GAP_MS = 2 * 60 * 60 * 1000  # 2 hours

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

_TASK_ITEM_RE = re.compile(r"^(?:[-*]|>)\s+\[([ xX])\]\s?(.*)$")
_META_COMMENT_RE = re.compile(r"\s*<!--\s*(.*?)\s*-->\s*$")
_AT_TIMESTAMP_RE = re.compile(
    r"\s*\{\s*at\s+(\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?)\s*\}\s*$"
)
_KV_LINE_RE = re.compile(r"^(?:-\s+)?([A-Za-z_][A-Za-z0-9_-]*):\s*(.*)$")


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
    session_id: str | None = None
    response: str | None = None
    done: bool = True

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def formatted_time(self) -> str:
        if self.unix_ms is None:
            return "---- -- -- --:--:--"
        dt = datetime.fromtimestamp(self.unix_ms / 1000.0)
        return dt.strftime("%Y-%m-%d %H:%M:%S")


@dataclass
class SessionDocument:
    title: str | None
    metadata: dict[str, str]
    records: list[PromptRecord]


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
        s = val.strip()
        try:
            iso = s.replace("Z", "+00:00")
            return int(datetime.fromisoformat(iso).timestamp() * 1000)
        except ValueError:
            pass
        for fmt in ("%Y-%m-%d %H:%M:%S.%f", "%Y-%m-%d %H:%M:%S"):
            try:
                return int(datetime.strptime(s, fmt).timestamp() * 1000)
            except ValueError:
                pass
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
                            session_id=thread_id,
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
        conv_id = conv.get("id") if isinstance(conv.get("id"), str) else None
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
                    session_id=conv_id,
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
                            session_id=sid,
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


# ---------------------------------------------------------------------------
# Markdown session serialization / parsing (.vibe/<session-timestamp>.md)
# ---------------------------------------------------------------------------


def _session_stamp(unix_ms: int | None) -> str:
    if unix_ms is None:
        return "undated"
    dt = datetime.fromtimestamp(unix_ms / 1000.0)
    return dt.strftime("%Y-%m-%d_%H-%M-%S")


def _derive_session_title(records: list[PromptRecord]) -> str | None:
    for rec in records:
        first = rec.text.splitlines()[0].strip() if rec.text else ""
        if first:
            return first[:72] + ("..." if len(first) > 72 else "")
    return None


def _format_prompt_meta_comment(rec: PromptRecord) -> str:
    parts: list[str] = []
    if rec.generation_uuid:
        parts.append(f"id:{rec.generation_uuid}")
    if rec.prompt_type:
        parts.append(f"type:{rec.prompt_type}")
    if rec.command_type is not None:
        parts.append(f"cmd:{rec.command_type}")
    if not parts:
        return ""
    return " <!-- " + " ".join(parts) + " -->"


def _parse_prompt_meta_comment(comment_body: str) -> dict[str, str]:
    meta: dict[str, str] = {}
    for token in comment_body.strip().split():
        if ":" in token:
            k, v = token.split(":", 1)
            meta[k.strip()] = v.strip()
    return meta


def format_session_markdown(doc: SessionDocument) -> str:
    lines: list[str] = []
    if doc.title:
        lines.append(f"## {doc.title}")
        lines.append("")

    if doc.metadata:
        for k, v in doc.metadata.items():
            if v:
                lines.append(f"{k}: {v}")
        lines.append("")

    for idx, rec in enumerate(doc.records):
        if idx > 0:
            lines.append("")
        mark = "x" if rec.done else " "
        prompt_lines = rec.text.splitlines() or [""]
        first_line = prompt_lines[0]
        ts_part = f" {{ at {rec.formatted_time()} }}" if rec.unix_ms is not None else ""
        meta_part = _format_prompt_meta_comment(rec)
        lines.append(f"- [{mark}] {first_line}{ts_part}{meta_part}")

        for cont in prompt_lines[1:]:
            if cont == "":
                lines.append("")
            elif cont.startswith(">"):
                lines.append(f"    \\{cont}")
            else:
                lines.append(f"    {cont}")

        if rec.response:
            lines.append("")
            for rline in rec.response.splitlines():
                if rline:
                    lines.append(f"    > {rline}")
                else:
                    lines.append("    >")

    return "\n".join(lines).rstrip() + "\n"


def parse_session_markdown(content: str) -> SessionDocument:
    raw_lines = content.splitlines()
    title: str | None = None
    metadata: dict[str, str] = {}
    records: list[PromptRecord] = []

    i = 0
    # Parse optional header (## title and metadata lines before first task item)
    while i < len(raw_lines):
        line = raw_lines[i]
        stripped = line.strip()
        if not stripped:
            i += 1
            continue
        if _TASK_ITEM_RE.match(line):
            break
        if stripped.startswith("## "):
            if title is None:
                title = stripped[3:].strip()
            i += 1
            continue
        if stripped == "---":
            i += 1
            continue
        kv = _KV_LINE_RE.match(stripped)
        if kv:
            metadata[kv.group(1).lower()] = kv.group(2).strip()
            i += 1
            continue
        i += 1

    default_tool = metadata.get("tool", "cursor")
    default_ws = metadata.get("workspace") or None
    default_hash = metadata.get("workspace_hash") or None
    default_session = metadata.get("session") or None

    # Parse task items
    while i < len(raw_lines):
        line = raw_lines[i]
        m = _TASK_ITEM_RE.match(line)
        if not m:
            i += 1
            continue

        done = m.group(1).lower() == "x"
        header_rest = m.group(2)

        item_meta: dict[str, str] = {}
        cm = _META_COMMENT_RE.search(header_rest)
        if cm:
            item_meta = _parse_prompt_meta_comment(cm.group(1))
            header_rest = header_rest[: cm.start()]

        unix_ms: int | None = None
        tm = _AT_TIMESTAMP_RE.search(header_rest)
        if tm:
            unix_ms = _parse_timestamp_ms(tm.group(1))
            header_rest = header_rest[: tm.start()]

        prompt_lines = [header_rest]
        response_lines: list[str] = []
        pending_blanks: list[str] = []
        in_response = False

        i += 1
        while i < len(raw_lines):
            nxt = raw_lines[i]
            if _TASK_ITEM_RE.match(nxt):
                break
            if nxt.strip() == "":
                pending_blanks.append("")
                i += 1
                continue
            if nxt.startswith("    ") or nxt.startswith("\t"):
                body = nxt[4:] if nxt.startswith("    ") else nxt[1:]
                if body.startswith(">"):
                    in_response = True
                    pending_blanks.clear()
                    rtext = body[2:] if body.startswith("> ") else body[1:]
                    response_lines.append(rtext)
                else:
                    if in_response:
                        # Shouldn't normally happen, keep appending to response
                        response_lines.extend(pending_blanks)
                        pending_blanks.clear()
                        response_lines.append(body)
                    else:
                        prompt_lines.extend(pending_blanks)
                        pending_blanks.clear()
                        if body.startswith("\\>"):
                            body = body[1:]
                        prompt_lines.append(body)
                i += 1
                continue
            # Non-indented non-task line ends this item
            break

        cmd_type: int | None = None
        if "cmd" in item_meta:
            try:
                cmd_type = int(item_meta["cmd"])
            except ValueError:
                cmd_type = None

        records.append(
            PromptRecord(
                text="\n".join(prompt_lines),
                unix_ms=unix_ms,
                generation_uuid=item_meta.get("id") or None,
                prompt_type=item_meta.get("type") or None,
                command_type=cmd_type,
                workspace_path=default_ws,
                workspace_hash=default_hash,
                source="markdown",
                tool=item_meta.get("tool") or default_tool,
                session_id=default_session,
                response="\n".join(response_lines) if response_lines else None,
                done=done,
            )
        )

    return SessionDocument(title=title, metadata=metadata, records=records)


def _group_records_into_sessions(records: Iterable[PromptRecord]) -> list[list[PromptRecord]]:
    by_bucket: dict[tuple[str, str], list[PromptRecord]] = {}
    for rec in records:
        key = (rec.tool or "cursor", rec.workspace_hash or "")
        by_bucket.setdefault(key, []).append(rec)

    sessions: list[list[PromptRecord]] = []
    for (_tool, _ws_hash), bucket in sorted(by_bucket.items()):
        explicit: dict[str, list[PromptRecord]] = {}
        unassigned: list[PromptRecord] = []
        for rec in bucket:
            if rec.session_id:
                explicit.setdefault(rec.session_id, []).append(rec)
            else:
                unassigned.append(rec)

        for recs in explicit.values():
            recs.sort(key=lambda r: (r.unix_ms is None, r.unix_ms or 0))
            sessions.append(recs)

        dated = [r for r in unassigned if r.unix_ms is not None]
        undated = [r for r in unassigned if r.unix_ms is None]
        dated.sort(key=lambda r: r.unix_ms or 0)

        current: list[PromptRecord] = []
        for rec in dated:
            if not current:
                current.append(rec)
            else:
                prev_ms = current[-1].unix_ms or 0
                cur_ms = rec.unix_ms or 0
                if cur_ms - prev_ms > SESSION_GAP_MS:
                    sessions.append(current)
                    current = [rec]
                else:
                    current.append(rec)
        if current:
            sessions.append(current)
        if undated:
            sessions.append(undated)

    sessions.sort(key=lambda s: (s[0].unix_ms is None, s[0].unix_ms or 0))
    return sessions


def _record_identity_keys(rec: PromptRecord) -> tuple[str | None, tuple[str, str]]:
    uuid_key = f"{rec.tool}:{rec.generation_uuid}" if rec.generation_uuid else None
    text_key = (rec.tool or "cursor", rec.text)
    return uuid_key, text_key


def export_prompts_to_markdown(
    records: Iterable[PromptRecord],
    target: Path,
) -> tuple[int, int, list[Path]]:
    rec_list = list(records)
    single_file = target.suffix.lower() == ".md" or (target.exists() and target.is_file())

    if single_file:
        if target.parent and str(target.parent) not in ("", "."):
            target.parent.mkdir(parents=True, exist_ok=True)
        existing_doc = (
            parse_session_markdown(target.read_text(encoding="utf-8"))
            if target.is_file()
            else SessionDocument(title=None, metadata={}, records=[])
        )
        seen_uuids: set[str] = set()
        seen_texts: set[tuple[str, str]] = set()
        for ex in existing_doc.records:
            uk, tk = _record_identity_keys(ex)
            if uk:
                seen_uuids.add(uk)
            seen_texts.add(tk)

        inserted = 0
        skipped = 0
        for rec in rec_list:
            uk, tk = _record_identity_keys(rec)
            if (uk and uk in seen_uuids) or tk in seen_texts:
                skipped += 1
                continue
            existing_doc.records.append(rec)
            if uk:
                seen_uuids.add(uk)
            seen_texts.add(tk)
            inserted += 1

        if inserted > 0 or not target.exists():
            if not existing_doc.title:
                existing_doc.title = _derive_session_title(existing_doc.records)
            if not existing_doc.metadata and existing_doc.records:
                first = existing_doc.records[0]
                meta: dict[str, str] = {"tool": first.tool}
                if first.workspace_path:
                    meta["workspace"] = first.workspace_path
                if first.workspace_hash:
                    meta["workspace_hash"] = first.workspace_hash
                existing_doc.metadata = meta
            target.write_text(format_session_markdown(existing_doc), encoding="utf-8")
        return inserted, skipped, [target] if inserted > 0 else []

    # Directory mode: .vibe/<session-timestamp>.md
    target.mkdir(parents=True, exist_ok=True)

    # Scan existing .md files to avoid duplicating prompts across files
    existing_docs: dict[Path, SessionDocument] = {}
    seen_uuids = set()
    seen_texts = set()
    for md_file in sorted(target.glob("*.md")):
        try:
            doc = parse_session_markdown(md_file.read_text(encoding="utf-8"))
        except OSError:
            continue
        existing_docs[md_file] = doc
        for ex in doc.records:
            uk, tk = _record_identity_keys(ex)
            if uk:
                seen_uuids.add(uk)
            seen_texts.add(tk)

    sessions = _group_records_into_sessions(rec_list)
    inserted = 0
    skipped = 0
    written_files: list[Path] = []

    for sess in sessions:
        first = sess[0]
        stamp = _session_stamp(first.unix_ms)
        candidate = target / f"{stamp}.md"

        # If candidate exists for a different tool/workspace_hash, disambiguate
        if candidate in existing_docs:
            ex_meta = existing_docs[candidate].metadata
            ex_tool = ex_meta.get("tool")
            ex_hash = ex_meta.get("workspace_hash")
            if (ex_tool and ex_tool != first.tool) or (
                ex_hash and first.workspace_hash and ex_hash != first.workspace_hash
            ):
                suffix = 2
                while True:
                    alt = target / f"{stamp}-{first.tool}-{suffix}.md"
                    if alt not in existing_docs:
                        candidate = alt
                        break
                    alt_meta = existing_docs[alt].metadata
                    if alt_meta.get("tool") == first.tool and alt_meta.get("workspace_hash") == first.workspace_hash:
                        candidate = alt
                        break
                    suffix += 1

        if candidate in existing_docs:
            doc = existing_docs[candidate]
        else:
            meta = {"tool": first.tool}
            if first.workspace_path:
                meta["workspace"] = first.workspace_path
            if first.workspace_hash:
                meta["workspace_hash"] = first.workspace_hash
            meta["session"] = stamp
            doc = SessionDocument(
                title=_derive_session_title(sess),
                metadata=meta,
                records=[],
            )
            existing_docs[candidate] = doc

        sess_added = 0
        for rec in sess:
            uk, tk = _record_identity_keys(rec)
            if (uk and uk in seen_uuids) or tk in seen_texts:
                skipped += 1
                continue
            doc.records.append(rec)
            if uk:
                seen_uuids.add(uk)
            seen_texts.add(tk)
            inserted += 1
            sess_added += 1

        if sess_added > 0:
            if not doc.title:
                doc.title = _derive_session_title(doc.records)
            candidate.write_text(format_session_markdown(doc), encoding="utf-8")
            written_files.append(candidate)

    return inserted, skipped, written_files


def read_prompts_from_markdown(path: Path) -> list[PromptRecord]:
    if not path.exists():
        raise FileNotFoundError(str(path))
    files: list[Path] = [path] if path.is_file() else sorted(path.glob("*.md"))
    records: list[PromptRecord] = []
    for md_file in files:
        doc = parse_session_markdown(md_file.read_text(encoding="utf-8"))
        records.extend(doc.records)
    records.sort(key=lambda r: (r.unix_ms is None, r.unix_ms or 0))
    return records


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
