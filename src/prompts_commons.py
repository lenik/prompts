#!/usr/bin/env python3
# Copyright (C) 2026 Lenik <prompts@bodz.net>
# SPDX-License-Identifier: AGPL-3.0-or-later

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime
import gettext
import locale
import os
from pathlib import Path
import sys
from typing import Any, Sequence
from urllib.parse import unquote, urlparse

TEXT_DOMAIN = "prompts"
DEFAULT_STORE_DIR = ".vibe"
SESSION_GAP_MS = 2 * 60 * 60 * 1000  # 2 hours

ARCHIVE_DIR_NAMES = frozenset({"archive", "archived"})

SUPPORTED_TOOLS = (
    "cursor",
    "windsurf",
    "antigravity",
    "chatgpt",
    "codebuddy",
    "qoder",
    "trae",
    "kiro",
    "vscode",
    "claude",
)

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
    "codebuddy": "codebuddy",
    "codebuddy-ide": "codebuddy",
    "tencent-codebuddy": "codebuddy",
    "qoder": "qoder",
    "qoder-ide": "qoder",
    "trae": "trae",
    "trae-cn": "trae",
    "marscode": "trae",
    "kiro": "kiro",
    "vscode": "vscode",
    "code": "vscode",
    "copilot": "vscode",
    "vscodium": "vscode",
    "claude": "claude",
    "claude-code": "claude",
}

VSCODE_TOOL_APP_DIRS: dict[str, tuple[str, ...]] = {
    "cursor": ("Cursor", "Grok Build", "Grok Bot"),
    "windsurf": ("Windsurf", "Devin"),
    "antigravity": ("Antigravity",),
    "codebuddy": ("CodeBuddy", "CodeBuddy IDE", "CodeBuddy CN"),
    "qoder": ("Qoder", "Qoder IDE"),
    "trae": ("Trae", "Trae CN", "Trae International"),
    "kiro": ("Kiro",),
    "vscode": ("Code", "Code - Insiders", "VSCodium"),
}


_trans: gettext.NullTranslations = gettext.translation(
    TEXT_DOMAIN,
    localedir=os.environ.get("PROMPTS_LOCALEDIR"),
    fallback=True,
)


def _(message: str) -> str:
    return _trans.gettext(message)


def init_i18n(argv0: str) -> gettext.NullTranslations:
    global _trans
    try:
        locale.setlocale(locale.LC_ALL, "")
    except locale.Error:
        pass

    localedir = os.environ.get("PROMPTS_LOCALEDIR")
    if not localedir and "/" in argv0:
        build_po = Path(argv0).resolve().parent / "po"
        if build_po.is_dir():
            localedir = str(build_po)

    _trans = gettext.translation(TEXT_DOMAIN, localedir=localedir, fallback=True)
    return _trans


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


def expand_archive_variants(path: str) -> list[str]:
    """Return unarchived path variants if *path* contains /archive/ or /archived/."""
    variants: list[str] = []
    seen: set[str] = set()
    for base in (os.path.normpath(os.path.abspath(path)), os.path.normpath(os.path.realpath(path))):
        parts = list(Path(base).parts)
        archive_indices = [
            idx for idx, part in enumerate(parts)
            if idx > 0 and part.lower() in ARCHIVE_DIR_NAMES
        ]
        if not archive_indices:
            continue
        stripped_all = [p for idx, p in enumerate(parts) if idx not in archive_indices]
        if stripped_all:
            cand = os.path.normpath(str(Path(*stripped_all)))
            if cand != base and cand not in seen:
                seen.add(cand)
                variants.append(cand)
        if len(archive_indices) > 1:
            for remove_idx in archive_indices:
                stripped_one = [p for idx, p in enumerate(parts) if idx != remove_idx]
                cand = os.path.normpath(str(Path(*stripped_one)))
                if cand != base and cand not in seen:
                    seen.add(cand)
                    variants.append(cand)
    return variants


def resolve_workspace_dirs(workspace_dirs: Sequence[str] | None) -> tuple[str, list[str]]:
    """Resolve primary workspace dir and full deduplicated lookup dir list.

    The first directory is primary (default destination for saving `.vibe/`).
    If the primary (or any listed) directory contains `/archive/` or `/archived/`
    in its path, its unarchived variant is automatically added to the lookup list.
    """
    raw = list(workspace_dirs) if workspace_dirs else [os.getcwd()]
    primary = os.path.normpath(os.path.abspath(raw[0]))
    lookup: list[str] = []
    seen: set[str] = set()

    def _add(p: str) -> None:
        norm = os.path.normpath(os.path.abspath(p))
        if norm not in seen:
            seen.add(norm)
            lookup.append(norm)

    _add(primary)
    for v in expand_archive_variants(primary):
        _add(v)
    for extra in raw[1:]:
        _add(extra)
        for v in expand_archive_variants(extra):
            _add(v)
    return primary, lookup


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


from prompts_cache import (  # noqa: E402, F401
    collect_prompts,
    detect_tools_for_workspace,
    detect_workspaces,
    import_prompts_to_workspace,
    read_workspace_prompts,
    search_prompts,
)
from prompts_markdown import (  # noqa: E402, F401
    export_prompts_to_markdown,
    format_session_markdown,
    parse_session_markdown,
    read_prompts_from_markdown,
)
