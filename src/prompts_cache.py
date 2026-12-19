#!/usr/bin/env python3
# Copyright (C) 2026 Lenik <prompts@bodz.net>
# SPDX-License-Identifier: AGPL-3.0-or-later

from __future__ import annotations

import os
from pathlib import Path
import re
from typing import Iterable, Sequence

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
    _paths_match,
    _user_config_base,
    normalize_tool_name,
    resolve_workspace_dirs,
)
from prompts_vscode import (
    import_prompts_to_vscode,
    iter_vscode_workspaces,
    read_vscode_workspace_prompts,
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
            for ws in iter_vscode_workspaces(tool, app_name, ws_root):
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


def read_workspace_prompts(
    ws: WorkspaceInfo,
    target_paths: list[str] | None = None,
) -> list[PromptRecord]:
    if ws.tool == "chatgpt":
        return read_chatgpt_prompts(ws, target_paths=target_paths)
    if ws.tool == "claude":
        return read_claude_prompts(ws, target_paths=target_paths)
    return read_vscode_workspace_prompts(ws)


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
    return import_prompts_to_vscode(records, ws)
