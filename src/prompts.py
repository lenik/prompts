#!/usr/bin/env python3
# Copyright (C) 2026 Lenik <prompts@bodz.net>
# SPDX-License-Identifier: AGPL-3.0-or-later

from __future__ import annotations

import json
import os
from pathlib import Path
import sys
from typing import TextIO

# Ensure helper modules installed under pkgdatadir (<prefix>/share/prompts) are importable
# while keeping only the executable in bindir.
_self_dir = Path(__file__).resolve().parent
for _cand in (
    os.environ.get("PROMPTS_LIBDIR"),
    str(_self_dir),
    str(_self_dir.parent / "share" / "prompts"),
):
    if _cand and os.path.isdir(_cand) and _cand not in sys.path:
        sys.path.append(_cand)

from prompts_commons import (
    DEFAULT_STORE_DIR,
    SUPPORTED_TOOLS,
    PromptRecord,
    _,
    collect_prompts,
    compute_stats,
    default_session_gap_ms,
    detect_tools_for_workspace,
    detect_workspaces,
    export_prompts_to_markdown,
    format_stats,
    import_prompts_to_workspace,
    init_i18n,
    install_git_hook,
    normalize_tool_name,
    read_prompts_from_markdown,
    reformat_markdown_path,
    resolve_workspace_dirs,
    search_prompts,
)


def usage(out: TextIO) -> None:
    out.write(
        _("Usage: prompts [OPTION]... [COMMAND] [ARG]...\n"
          "Read and write AI tool caches for user prompts.\n"
          "Supported tools: {tools}.\n").format(tools=", ".join(SUPPORTED_TOOLS))
    )
    out.write("\n")
    out.write(_("Commands:\n"))
    out.write("  list               ")
    out.write(_("list prompts from detected tool caches\n"))
    out.write("  find PATTERN       ")
    out.write(_("search prompts across detected tool caches\n"))
    out.write("  import [PATH]      ")
    out.write(_("import from Markdown file/dir (default: {path})\n").format(path=DEFAULT_STORE_DIR))
    out.write("  export [PATH]      ")
    out.write(_("export to Markdown session files (default command; default: {path})\n").format(path=DEFAULT_STORE_DIR))
    out.write("  sync [PATH]        ")
    out.write(_("bidirectional sync between Markdown store and tool caches\n"))
    out.write("  stats              ")
    out.write(_("summarize prompt counts, date range, and spent time\n"))
    out.write("  install [PATH]     ")
    out.write(_("configure git pre-commit hook to auto-export prompts\n"))
    out.write("  reformat [PATH]    ")
    out.write(_("normalize Markdown session files (alias: compact)\n"))
    out.write("\n")
    out.write(_("Options:\n"))
    out.write("  -a, --all          ")
    out.write(_("include all workspaces in detected tool caches\n"))
    out.write("  -d, --workspace D  ")
    out.write(_("workspace directory (repeatable; first is primary, others are history refs)\n"))
    out.write("  -t, --tool TOOL    ")
    out.write(_("filter by tool ({tools}); default: auto-detect\n").format(tools=", ".join(SUPPORTED_TOOLS)))
    out.write("      --gap MIN      ")
    out.write(_("session split gap in minutes (default: 120)\n"))
    out.write("      --archive-dir  ")
    out.write(_("additional archive directory name for auto-lookup (repeatable)\n"))
    out.write("      --yaml         ")
    out.write(_("use YAML frontmatter in exported/reformatted Markdown files\n"))
    out.write("      --with-responses ")
    out.write(_("include assistant responses from transcripts when available\n"))
    out.write("      --uninstall    ")
    out.write(_("remove git pre-commit hook (for install)\n"))
    out.write("      --json         ")
    out.write(_("output results as JSON (for list/find/stats)\n"))
    out.write("  -s, --case-sensitive ")
    out.write(_("case-sensitive matching for find\n"))
    out.write("  -v, --verbose      ")
    out.write(_("repeat for more verbose loggings\n"))
    out.write("  -q, --quiet        ")
    out.write(_("show less logging messages\n"))
    out.write("  -h, --help         ")
    out.write(_("display this help and exit\n"))
    out.write("      --version      ")
    out.write(_("output version information and exit\n"))
    out.write("\n")
    out.write(_("Report bugs to: <{email}>\n").format(email="prompts@bodz.net"))


def version(out: TextIO) -> None:
    out.write("prompts dev\n")
    out.write(_("Copyright (C) {year} {author}\n").format(year=2026, author="Lenik"))
    out.write(_("License AGPL-3.0-or-later: <https://www.gnu.org/licenses/agpl-3.0.html>\n"))
    out.write(_("This is free software: you are free to change and redistribute it.\n"))
    out.write(_("This project opposes AI exploitation and AI hegemony.\n"))
    out.write(
        _(
            "This project rejects mindless MIT-style licensing and politically naive "
            "BSD-style licensing.\n"
        )
    )
    out.write(_("There is NO WARRANTY, to the extent permitted by law.\n"))


def _print_records(records: list[PromptRecord], as_json: bool, show_workspace: bool) -> None:
    if as_json:
        print(json.dumps([r.to_dict() for r in records], ensure_ascii=False, indent=2))
        return

    for idx, rec in enumerate(records, start=1):
        ts = rec.formatted_time()
        header = f"[{idx}] {ts} [{rec.tool}]"
        spend = rec.formatted_spend()
        if spend:
            header += f" ({spend})"
        if show_workspace and rec.workspace_path:
            header += f" ({rec.workspace_path})"
        print(header)
        for line in rec.text.splitlines():
            print(f"    {line}")


def main(argv: list[str], *, home: Path | None = None) -> int:
    init_i18n(argv[0])

    args = argv[1:]
    verbose = 0
    all_workspaces = False
    workspace_dirs: list[str] = []
    selected_tools: list[str] = []
    archive_dirs: list[str] = []
    session_gap_ms = default_session_gap_ms()
    yaml_frontmatter = False
    with_responses = False
    uninstall_hook = False
    as_json = False
    case_sensitive = False
    positional: list[str] = []

    i = 0
    while i < len(args):
        a = args[i]
        if a == "--":
            positional.extend(args[i + 1 :])
            break
        if a in ("-h", "--help"):
            usage(sys.stdout)
            return 0
        if a == "--version":
            version(sys.stdout)
            return 0
        if a in ("-v", "--verbose"):
            verbose += 1
            i += 1
            continue
        if a in ("-q", "--quiet"):
            verbose = -1
            i += 1
            continue
        if a in ("-a", "--all"):
            all_workspaces = True
            i += 1
            continue
        if a == "--json":
            as_json = True
            i += 1
            continue
        if a == "--yaml":
            yaml_frontmatter = True
            i += 1
            continue
        if a == "--with-responses":
            with_responses = True
            i += 1
            continue
        if a == "--uninstall":
            uninstall_hook = True
            i += 1
            continue
        if a in ("-s", "--case-sensitive"):
            case_sensitive = True
            i += 1
            continue
        if a in ("-i", "--ignore-case"):
            case_sensitive = False
            i += 1
            continue
        if a in ("-d", "--workspace"):
            if i + 1 >= len(args):
                print(_("{prog}: option '{opt}' requires an argument").format(prog=argv[0], opt=a), file=sys.stderr)
                return 1
            workspace_dirs.append(args[i + 1])
            i += 2
            continue
        if a.startswith("--workspace="):
            workspace_dirs.append(a.split("=", 1)[1])
            i += 1
            continue
        if a == "--archive-dir":
            if i + 1 >= len(args):
                print(_("{prog}: option '{opt}' requires an argument").format(prog=argv[0], opt=a), file=sys.stderr)
                return 1
            archive_dirs.extend(p.strip() for p in args[i + 1].split(",") if p.strip())
            i += 2
            continue
        if a.startswith("--archive-dir="):
            archive_dirs.extend(p.strip() for p in a.split("=", 1)[1].split(",") if p.strip())
            i += 1
            continue
        if a == "--gap":
            if i + 1 >= len(args):
                print(_("{prog}: option '{opt}' requires an argument").format(prog=argv[0], opt=a), file=sys.stderr)
                return 1
            try:
                mins = float(args[i + 1])
                if mins <= 0:
                    raise ValueError
                session_gap_ms = int(round(mins * 60_000))
            except ValueError:
                print(f"{argv[0]}: invalid --gap value: {args[i + 1]}", file=sys.stderr)
                return 1
            i += 2
            continue
        if a.startswith("--gap="):
            val = a.split("=", 1)[1]
            try:
                mins = float(val)
                if mins <= 0:
                    raise ValueError
                session_gap_ms = int(round(mins * 60_000))
            except ValueError:
                print(f"{argv[0]}: invalid --gap value: {val}", file=sys.stderr)
                return 1
            i += 1
            continue
        if a in ("-t", "--tool"):
            if i + 1 >= len(args):
                print(_("{prog}: option '{opt}' requires an argument").format(prog=argv[0], opt=a), file=sys.stderr)
                return 1
            for part in args[i + 1].split(","):
                if part.strip():
                    try:
                        selected_tools.append(normalize_tool_name(part))
                    except ValueError as e:
                        print(f"{argv[0]}: {e}", file=sys.stderr)
                        return 1
            i += 2
            continue
        if a.startswith("--tool="):
            for part in a.split("=", 1)[1].split(","):
                if part.strip():
                    try:
                        selected_tools.append(normalize_tool_name(part))
                    except ValueError as e:
                        print(f"{argv[0]}: {e}", file=sys.stderr)
                        return 1
            i += 1
            continue
        if a.startswith("-") and a != "-":
            print(_("{prog}: unrecognized option '{opt}'").format(prog=argv[0], opt=a), file=sys.stderr)
            return 1
        positional.append(a)
        i += 1

    tools_filter: list[str] | None = selected_tools if selected_tools else None
    arch_filter: list[str] | None = archive_dirs if archive_dirs else None
    has_explicit_ws = bool(workspace_dirs)
    primary_ws, lookup_dirs = resolve_workspace_dirs(
        workspace_dirs if has_explicit_ws else None,
        archive_names=arch_filter,
    )
    default_store = (Path(primary_ws) / DEFAULT_STORE_DIR) if has_explicit_ws else Path(DEFAULT_STORE_DIR)

    cmd = positional[0] if positional else "export"
    cmd_args = positional[1:] if positional else []

    if verbose > 0:
        detected = detect_tools_for_workspace(
            workspace_paths=lookup_dirs,
            all_workspaces=all_workspaces or (cmd == "find" and not has_explicit_ws),
            home=home,
            archive_names=arch_filter,
        )
        print(f"{argv[0]}: primary={primary_ws} lookup_dirs={lookup_dirs}", file=sys.stderr)
        print(f"{argv[0]}: detected tools={detected}", file=sys.stderr)

    if cmd == "list":
        if cmd_args:
            print(_("{prog}: unexpected argument for list: {arg}").format(prog=argv[0], arg=cmd_args[0]), file=sys.stderr)
            return 1
        records = collect_prompts(
            workspace_paths=lookup_dirs,
            all_workspaces=all_workspaces,
            tools=tools_filter,
            home=home,
            archive_names=arch_filter,
            with_responses=with_responses,
        )
        _print_records(records, as_json=as_json, show_workspace=all_workspaces or len(lookup_dirs) > 1)
        return 0

    if cmd == "find":
        if not cmd_args:
            print(_("{prog}: find requires a PATTERN argument").format(prog=argv[0], opt="", arg=""), file=sys.stderr)
            return 1
        pattern = cmd_args[0]
        search_all = all_workspaces or (not has_explicit_ws)
        records = collect_prompts(
            workspace_paths=lookup_dirs,
            all_workspaces=search_all,
            tools=tools_filter,
            home=home,
            archive_names=arch_filter,
            with_responses=with_responses,
        )
        matched = search_prompts(records, pattern, ignore_case=not case_sensitive)
        _print_records(matched, as_json=as_json, show_workspace=search_all or len(lookup_dirs) > 1)
        return 0

    if cmd == "stats":
        records = collect_prompts(
            workspace_paths=lookup_dirs,
            all_workspaces=all_workspaces,
            tools=tools_filter,
            home=home,
            archive_names=arch_filter,
        )
        st = compute_stats(records)
        if as_json:
            print(json.dumps(st, ensure_ascii=False, indent=2))
        else:
            sys.stdout.write(format_stats(st))
        return 0

    if cmd == "install":
        store_arg = cmd_args[0] if cmd_args else None
        try:
            hook_path, status = install_git_hook(primary_ws, store_arg, uninstall=uninstall_hook)
        except RuntimeError as e:
            print(f"{argv[0]}: {e}", file=sys.stderr)
            return 1
        if verbose >= 0:
            print(f"{status}: {hook_path}")
        return 0

    if cmd in ("reformat", "compact"):
        target = Path(cmd_args[0]) if cmd_args else default_store
        try:
            updated = reformat_markdown_path(target, yaml_frontmatter=yaml_frontmatter)
        except FileNotFoundError:
            print(_("{prog}: path not found: {path}").format(prog=argv[0], path=target), file=sys.stderr)
            return 1
        if verbose >= 0:
            print(f"Reformatted {len(updated)} file(s) in {target}")
        return 0

    if cmd == "export":
        target = Path(cmd_args[0]) if cmd_args else default_store
        records = collect_prompts(
            workspace_paths=lookup_dirs,
            all_workspaces=all_workspaces,
            tools=tools_filter,
            home=home,
            archive_names=arch_filter,
            with_responses=with_responses,
        )
        inserted, skipped, written = export_prompts_to_markdown(
            records,
            target,
            session_gap_ms=session_gap_ms,
            yaml_frontmatter=yaml_frontmatter,
        )
        if verbose >= 0:
            print(
                _("Exported {inserted} prompt(s) to {path} ({files} file(s) updated, {skipped} already present)").format(
                    inserted=inserted, path=target, files=len(written), skipped=skipped
                )
            )
        return 0

    if cmd == "import":
        source = Path(cmd_args[0]) if cmd_args else default_store
        try:
            records = read_prompts_from_markdown(source)
        except FileNotFoundError:
            print(_("{prog}: path not found: {path}").format(prog=argv[0], path=source), file=sys.stderr)
            return 1
        except Exception as e:
            print(_("{prog}: failed to read {path}: {err}").format(prog=argv[0], path=source, err=e), file=sys.stderr)
            return 1

        workspaces = detect_workspaces(
            workspace_paths=[primary_ws],
            all_workspaces=False,
            tools=tools_filter,
            home=home,
            expand_archive=False,
        )
        if not workspaces:
            print(
                _("{prog}: no tool workspace cache found for {path}").format(
                    prog=argv[0], path=primary_ws
                ),
                file=sys.stderr,
            )
            return 1

        total_prompts = 0
        total_gens = 0
        for ws in workspaces:
            added_p, added_g = import_prompts_to_workspace(records, ws)
            total_prompts += added_p
            total_gens += added_g

        if verbose >= 0:
            tools_used = ", ".join(dict.fromkeys(ws.tool for ws in workspaces))
            print(
                _("Imported {prompts} prompt(s) and {gens} generation(s) from {path} into {ws} ({tools})").format(
                    prompts=total_prompts,
                    gens=total_gens,
                    path=source,
                    ws=primary_ws,
                    tools=tools_used,
                )
            )
        return 0

    if cmd == "sync":
        store = Path(cmd_args[0]) if cmd_args else default_store
        records = collect_prompts(
            workspace_paths=lookup_dirs,
            all_workspaces=all_workspaces,
            tools=tools_filter,
            home=home,
            archive_names=arch_filter,
            with_responses=with_responses,
        )
        inserted, skipped, written = export_prompts_to_markdown(
            records,
            store,
            session_gap_ms=session_gap_ms,
            yaml_frontmatter=yaml_frontmatter,
        )
        total_prompts = 0
        total_gens = 0
        if store.exists():
            md_records = read_prompts_from_markdown(store)
            workspaces = detect_workspaces(
                workspace_paths=[primary_ws],
                all_workspaces=False,
                tools=tools_filter,
                home=home,
                expand_archive=False,
            )
            for ws in workspaces:
                added_p, added_g = import_prompts_to_workspace(md_records, ws)
                total_prompts += added_p
                total_gens += added_g
        if verbose >= 0:
            print(
                _("Synced {path}: exported {inserted} ({files} file(s), {skipped} skipped), imported {prompts} prompt(s) / {gens} generation(s)").format(
                    path=store,
                    inserted=inserted,
                    files=len(written),
                    skipped=skipped,
                    prompts=total_prompts,
                    gens=total_gens,
                )
            )
        return 0

    print(_("{prog}: unknown command '{cmd}'").format(prog=argv[0], cmd=cmd), file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
