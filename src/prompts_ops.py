#!/usr/bin/env python3
# Copyright (C) 2026 Lenik <prompts@bodz.net>
# SPDX-License-Identifier: AGPL-3.0-or-later

from __future__ import annotations

from datetime import datetime
from pathlib import Path
import shlex
import subprocess
from typing import Any, Iterable

from prompts_commons import (
    DEFAULT_STORE_DIR,
    PromptRecord,
    format_duration_ms,
)

HOOK_START = "# >>> prompts pre-commit hook >>>"
HOOK_END = "# <<< prompts pre-commit hook <<<"


def _build_hook_block(store_rel: str) -> str:
    quoted = shlex.quote(store_rel)
    if Path(store_rel).is_absolute():
        store_expr = quoted
    else:
        store_expr = f'"$_prompts_root"/{quoted}'
    return "\n".join(
        [
            HOOK_START,
            "if command -v prompts >/dev/null 2>&1; then",
            '    _prompts_root=$(git rev-parse --show-toplevel 2>/dev/null || pwd)',
            f'    _prompts_store={store_expr}',
            '    if prompts -q -d "$_prompts_root" export "$_prompts_store" 2>/dev/null; then',
            '        if [ -e "$_prompts_store" ]; then',
            '            git -C "$_prompts_root" add -- "$_prompts_store" 2>/dev/null || true',
            "        fi",
            "    fi",
            "fi",
            HOOK_END,
        ]
    )


def _strip_hook_block(content: str) -> tuple[str, bool]:
    lines = content.splitlines()
    out: list[str] = []
    inside = False
    removed = False
    for line in lines:
        if line.strip() == HOOK_START:
            inside = True
            removed = True
            continue
        if inside:
            if line.strip() == HOOK_END:
                inside = False
            continue
        out.append(line)
    return "\n".join(out).rstrip() + ("\n" if out else ""), removed


def install_git_hook(
    workspace_dir: str,
    store_path: str | None = None,
    *,
    uninstall: bool = False,
) -> tuple[Path, str]:
    """Install or uninstall a git pre-commit hook to auto-export prompts."""
    root_res = subprocess.run(
        ["git", "-C", workspace_dir, "rev-parse", "--show-toplevel"],
        capture_output=True,
        text=True,
        check=False,
    )
    if root_res.returncode != 0 or not root_res.stdout.strip():
        raise RuntimeError(f"not a git repository: {workspace_dir}")
    repo_root = Path(root_res.stdout.strip())

    hook_res = subprocess.run(
        ["git", "-C", str(repo_root), "rev-parse", "--git-path", "hooks/pre-commit"],
        capture_output=True,
        text=True,
        check=False,
    )
    if hook_res.returncode != 0 or not hook_res.stdout.strip():
        raise RuntimeError("failed to resolve git pre-commit hook path")
    raw_hook = Path(hook_res.stdout.strip())
    hook_path = raw_hook if raw_hook.is_absolute() else (repo_root / raw_hook)

    if uninstall:
        if not hook_path.is_file():
            return hook_path, "not-installed"
        cleaned, removed = _strip_hook_block(hook_path.read_text(encoding="utf-8", errors="replace"))
        if not removed:
            return hook_path, "not-installed"
        meaningful = [
            ln for ln in cleaned.splitlines()
            if ln.strip() and not ln.strip().startswith("#!") and ln.strip() != "set -e"
        ]
        if not meaningful:
            hook_path.unlink()
        else:
            hook_path.write_text(cleaned, encoding="utf-8")
        return hook_path, "uninstalled"

    store_rel = store_path or DEFAULT_STORE_DIR
    if Path(store_rel).is_absolute():
        try:
            store_rel = str(Path(store_rel).resolve().relative_to(repo_root.resolve()))
        except ValueError:
            pass

    block = _build_hook_block(store_rel)
    hook_path.parent.mkdir(parents=True, exist_ok=True)
    if hook_path.is_file():
        existing = hook_path.read_text(encoding="utf-8", errors="replace")
        cleaned, had_block = _strip_hook_block(existing)
        body = cleaned.rstrip("\n")
        new_content = (body + "\n\n" + block + "\n") if body else ("#!/bin/sh\nset -e\n\n" + block + "\n")
        status = "updated" if had_block else "installed"
    else:
        new_content = "#!/bin/sh\nset -e\n\n" + block + "\n"
        status = "installed"

    hook_path.write_text(new_content, encoding="utf-8")
    hook_path.chmod(0o755)
    return hook_path, status


def compute_stats(records: Iterable[PromptRecord]) -> dict[str, Any]:
    rec_list = list(records)
    by_tool: dict[str, dict[str, int]] = {}
    by_workspace: dict[str, dict[str, int]] = {}
    total_spend_ms = 0
    dated_ms: list[int] = []

    for rec in rec_list:
        t_entry = by_tool.setdefault(rec.tool or "unknown", {"count": 0, "spend_ms": 0})
        t_entry["count"] += 1
        if rec.spend_ms is not None and rec.spend_ms > 0:
            t_entry["spend_ms"] += rec.spend_ms
            total_spend_ms += rec.spend_ms

        ws_key = rec.workspace_path or "(unspecified)"
        w_entry = by_workspace.setdefault(ws_key, {"count": 0, "spend_ms": 0})
        w_entry["count"] += 1
        if rec.spend_ms is not None and rec.spend_ms > 0:
            w_entry["spend_ms"] += rec.spend_ms

        if rec.unix_ms is not None:
            dated_ms.append(rec.unix_ms)

    first_at = datetime.fromtimestamp(min(dated_ms) / 1000.0).strftime("%Y-%m-%d %H:%M:%S") if dated_ms else None
    last_at = datetime.fromtimestamp(max(dated_ms) / 1000.0).strftime("%Y-%m-%d %H:%M:%S") if dated_ms else None

    return {
        "total_prompts": len(rec_list),
        "total_spend_ms": total_spend_ms,
        "first_at": first_at,
        "last_at": last_at,
        "by_tool": by_tool,
        "by_workspace": by_workspace,
    }


def format_stats(stats: dict[str, Any]) -> str:
    lines: list[str] = []
    spend_str = format_duration_ms(stats["total_spend_ms"]) if stats["total_spend_ms"] > 0 else "0s"
    lines.append(f"Total prompts: {stats['total_prompts']} (spent: {spend_str})")
    if stats["first_at"] and stats["last_at"]:
        lines.append(f"Date range:    {stats['first_at']} .. {stats['last_at']}")

    if stats["by_tool"]:
        lines.append("")
        lines.append("By tool:")
        for tool, info in sorted(stats["by_tool"].items(), key=lambda kv: (-kv[1]["count"], kv[0])):
            sp = f", spent {format_duration_ms(info['spend_ms'])}" if info["spend_ms"] > 0 else ""
            lines.append(f"  {tool:14s} {info['count']:5d}{sp}")

    if stats["by_workspace"]:
        lines.append("")
        lines.append("By workspace:")
        for ws, info in sorted(stats["by_workspace"].items(), key=lambda kv: (-kv[1]["count"], kv[0])):
            sp = f", spent {format_duration_ms(info['spend_ms'])}" if info["spend_ms"] > 0 else ""
            lines.append(f"  {info['count']:5d}  {ws}{sp}")

    return "\n".join(lines) + "\n"
