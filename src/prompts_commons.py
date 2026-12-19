#!/usr/bin/env python3
# Copyright (C) 2026 Lenik <prompts@bodz.net>
# SPDX-License-Identifier: AGPL-3.0-or-later

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime
import gettext
import locale
import os
from pathlib import Path
import re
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
    "cline",
    "roocode",
    "continue",
    "lingma",
    "aider",
    "zed",
    "opencode",
    "gemini",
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
    "cline": "cline",
    "claude-dev": "cline",
    "roocode": "roocode",
    "roo": "roocode",
    "roo-code": "roocode",
    "continue": "continue",
    "continue.dev": "continue",
    "lingma": "lingma",
    "tongyi": "lingma",
    "tongyi-lingma": "lingma",
    "aider": "aider",
    "zed": "zed",
    "opencode": "opencode",
    "gemini": "gemini",
    "gemini-cli": "gemini",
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


def _locale_dir_candidates(argv0: str | None) -> list[str]:
    """Return directories that may contain prompts.mo, most specific first.

    The default gettext lookup uses the Python prefix (e.g. a venv), which
    never contains the installed catalogs, so the executable's own install
    prefix and the standard system locale directories must be searched too.
    """
    cands: list[str] = []
    env_dir = os.environ.get("PROMPTS_LOCALEDIR")
    if env_dir:
        cands.append(env_dir)

    exe = argv0 or ""
    if exe and "/" not in exe:
        import shutil

        exe = shutil.which(exe) or ""
    if exe and "/" in exe:
        exe_path = Path(exe).resolve()
        build_po = exe_path.parent / "po"
        if build_po.is_dir():
            cands.append(str(build_po))
        # <prefix>/bin/prompts -> <prefix>/share/locale
        cands.append(str(exe_path.parent.parent / "share" / "locale"))

    cands += [
        os.path.join(sys.base_prefix, "share", "locale"),
        "/usr/share/locale",
        "/usr/local/share/locale",
    ]
    seen: set[str] = set()
    result: list[str] = []
    for d in cands:
        if d not in seen:
            seen.add(d)
            result.append(d)
    return result


def _load_translation(argv0: str | None) -> gettext.NullTranslations:
    for d in _locale_dir_candidates(argv0):
        if gettext.find(TEXT_DOMAIN, localedir=d) is not None:
            return gettext.translation(TEXT_DOMAIN, localedir=d, fallback=True)
    return gettext.NullTranslations()


_trans: gettext.NullTranslations = _load_translation(sys.argv[0] if sys.argv else None)


def _(message: str) -> str:
    return _trans.gettext(message)


def init_i18n(argv0: str) -> gettext.NullTranslations:
    global _trans
    try:
        locale.setlocale(locale.LC_ALL, "")
    except locale.Error:
        pass

    _trans = _load_translation(argv0)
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
    session_title: str | None = None
    response: str | None = None
    done: bool = True
    spend_ms: int | None = None
    model: str | None = None
    extras: dict[str, str] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def formatted_time(self) -> str:
        if self.unix_ms is None:
            return "---- -- -- --:--:--"
        dt = datetime.fromtimestamp(self.unix_ms / 1000.0)
        return dt.strftime("%Y-%m-%d %H:%M:%S")

    def formatted_spend(self) -> str | None:
        if self.spend_ms is None or self.spend_ms < 0:
            return None
        return format_duration_ms(self.spend_ms)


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


def default_session_gap_ms() -> int:
    env = os.environ.get("PROMPTS_SESSION_GAP")
    if env:
        try:
            mins = float(env)
            if mins > 0:
                return int(round(mins * 60_000))
        except ValueError:
            pass
    return SESSION_GAP_MS


def effective_archive_names(extra: Sequence[str] | None = None) -> frozenset[str]:
    names = set(ARCHIVE_DIR_NAMES)
    env = os.environ.get("PROMPTS_ARCHIVE_DIRS", "")
    for part in env.split(","):
        if part.strip():
            names.add(part.strip().lower())
    if extra:
        for item in extra:
            if item.strip():
                names.add(item.strip().lower())
    return frozenset(names)


def expand_archive_variants(
    path: str,
    archive_names: Sequence[str] | None = None,
) -> list[str]:
    """Return unarchived path variants if *path* contains an archive segment."""
    arch_set = effective_archive_names(archive_names)
    variants: list[str] = []
    seen: set[str] = set()
    for base in (os.path.normpath(os.path.abspath(path)), os.path.normpath(os.path.realpath(path))):
        parts = list(Path(base).parts)
        archive_indices = [
            idx for idx, part in enumerate(parts)
            if idx > 0 and part.lower() in arch_set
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


def resolve_workspace_dirs(
    workspace_dirs: Sequence[str] | None,
    archive_names: Sequence[str] | None = None,
) -> tuple[str, list[str]]:
    """Resolve primary workspace dir and full deduplicated lookup dir list.

    The first directory is primary (default destination for saving `.vibe/`).
    If the primary (or any listed) directory contains `/archive/` or `/archived/`
    (or custom `--archive-dir` names) in its path, its unarchived variant is
    automatically added to the lookup list.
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
    for v in expand_archive_variants(primary, archive_names=archive_names):
        _add(v)
    for extra in raw[1:]:
        _add(extra)
        for v in expand_archive_variants(extra, archive_names=archive_names):
            _add(v)
    return primary, lookup


_DURATION_TOKEN_RE = re.compile(r"(\d+(?:\.\d+)?)\s*(ms|d|h|m|s)", re.IGNORECASE)
_DURATION_COLON_RE = re.compile(r"^(?:(\d+):)?(\d{1,2}):(\d{1,2}(?:\.\d+)?)$")
_DURATION_UNIT_MS: dict[str, float] = {
    "ms": 1.0,
    "s": 1000.0,
    "m": 60_000.0,
    "h": 3_600_000.0,
    "d": 86_400_000.0,
}


def format_duration_ms(ms: int) -> str:
    if ms <= 0:
        return "0s"
    if ms < 1000:
        return f"{ms}ms"
    if ms < 60_000:
        if ms % 1000 == 0:
            return f"{ms // 1000}s"
        val = f"{ms / 1000.0:.1f}".rstrip("0").rstrip(".")
        return f"{val}s"
    total_s = int(round(ms / 1000.0))
    days, rem = divmod(total_s, 86400)
    hours, rem = divmod(rem, 3600)
    minutes, seconds = divmod(rem, 60)
    parts: list[str] = []
    if days:
        parts.append(f"{days}d")
    if hours:
        parts.append(f"{hours}h")
    if minutes:
        parts.append(f"{minutes}m")
    if seconds or not parts:
        parts.append(f"{seconds}s")
    return "".join(parts)


def parse_duration_ms(val: Any) -> int | None:
    if isinstance(val, bool) or val is None:
        return None
    if isinstance(val, (int, float)):
        return int(round(val)) if val >= 0 else None
    if not isinstance(val, str):
        return None
    s = val.strip()
    if not s:
        return None
    cm = _DURATION_COLON_RE.match(s)
    if cm:
        hours = int(cm.group(1) or 0)
        minutes = int(cm.group(2))
        seconds = float(cm.group(3))
        return int(round((hours * 3600 + minutes * 60 + seconds) * 1000.0))
    tokens = list(_DURATION_TOKEN_RE.finditer(s))
    if tokens:
        # Ensure the entire string consists only of duration tokens and whitespace
        covered = "".join(m.group(0) for m in tokens)
        if re.sub(r"\s+", "", covered) == re.sub(r"\s+", "", s):
            total_ms = 0.0
            for m in tokens:
                amount = float(m.group(1))
                unit = m.group(2).lower()
                total_ms += amount * _DURATION_UNIT_MS[unit]
            return int(round(total_ms))
    try:
        num = float(s)
        if num >= 0:
            return int(round(num * 1000.0))
    except ValueError:
        pass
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


from prompts_cache import (  # noqa: E402, F401
    collect_prompts,
    detect_tools_for_workspace,
    detect_workspaces,
    import_prompts_to_workspace,
    read_workspace_prompts,
    search_prompts,
)
from prompts_markdown import (  # noqa: E402, F401
    format_session_markdown,
    parse_session_markdown,
)
from prompts_store import (  # noqa: E402, F401
    export_prompts_to_markdown,
    read_prompts_from_markdown,
    reformat_markdown_path,
)
from prompts_ops import (  # noqa: E402, F401
    compute_stats,
    format_stats,
    install_git_hook,
)
