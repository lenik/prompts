#!/usr/bin/env python3
# Copyright (C) 2026 Lenik <prompts@bodz.net>
# SPDX-License-Identifier: AGPL-3.0-or-later

from __future__ import annotations

import json
import os
from pathlib import Path
import sys
from typing import TextIO

from commons import (
    DEFAULT_DB_PATH,
    PromptRecord,
    collect_prompts,
    default_cursor_cache_dir,
    export_prompts_to_db,
    find_workspaces_for_path,
    import_prompts_to_workspace,
    init_i18n,
    read_prompts_from_db,
    search_prompts,
)


def usage(out: TextIO) -> None:
    out.write(
        _("Usage: prompts [OPTION]... [COMMAND] [ARG]...\n"
          "Read and write Cursor cache for user prompts.\n")
    )
    out.write("\n")
    out.write(_("Commands:\n"))
    out.write("  list               ")
    out.write(_("list prompts from Cursor cache\n"))
    out.write("  find PATTERN       ")
    out.write(_("search prompts from Cursor cache\n"))
    out.write("  import [FILE]      ")
    out.write(_("import from SQLite file (default: {path})\n").format(path=DEFAULT_DB_PATH))
    out.write("  export [FILE]      ")
    out.write(_("export to SQLite file (default command; default: {path})\n").format(path=DEFAULT_DB_PATH))
    out.write("\n")
    out.write(_("Options:\n"))
    out.write("  -a, --all          ")
    out.write(_("include all workspaces in Cursor cache\n"))
    out.write("  -w, --workspace D  ")
    out.write(_("target workspace directory (default: current directory)\n"))
    out.write("  -c, --cache-dir D  ")
    out.write(_("override Cursor workspaceStorage directory\n"))
    out.write("      --json         ")
    out.write(_("output results as JSON (for list/find)\n"))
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
        header = f"[{idx}] {ts}"
        if show_workspace and rec.workspace_path:
            header += f" ({rec.workspace_path})"
        print(header)
        for line in rec.text.splitlines():
            print(f"    {line}")


def main(argv: list[str]) -> int:
    init_i18n(argv[0])

    args = argv[1:]
    verbose = 0
    all_workspaces = False
    workspace_dir: str | None = None
    cache_dir: Path | None = None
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
        if a in ("-s", "--case-sensitive"):
            case_sensitive = True
            i += 1
            continue
        if a in ("-i", "--ignore-case"):
            case_sensitive = False
            i += 1
            continue
        if a in ("-w", "--workspace"):
            if i + 1 >= len(args):
                print(_("{prog}: option '{opt}' requires an argument").format(prog=argv[0], opt=a), file=sys.stderr)
                return 1
            workspace_dir = args[i + 1]
            i += 2
            continue
        if a.startswith("--workspace="):
            workspace_dir = a.split("=", 1)[1]
            i += 1
            continue
        if a in ("-c", "--cache-dir"):
            if i + 1 >= len(args):
                print(_("{prog}: option '{opt}' requires an argument").format(prog=argv[0], opt=a), file=sys.stderr)
                return 1
            cache_dir = Path(args[i + 1]).expanduser()
            i += 2
            continue
        if a.startswith("--cache-dir="):
            cache_dir = Path(a.split("=", 1)[1]).expanduser()
            i += 1
            continue
        if a.startswith("-") and a != "-":
            print(_("{prog}: unrecognized option '{opt}'").format(prog=argv[0], opt=a), file=sys.stderr)
            return 1
        positional.append(a)
        i += 1

    resolved_cache = cache_dir if cache_dir is not None else default_cursor_cache_dir()
    if verbose > 0:
        print(f"{argv[0]}: cache_dir={resolved_cache}", file=sys.stderr)

    cmd = positional[0] if positional else "export"
    cmd_args = positional[1:] if positional else []

    if cmd == "list":
        if cmd_args:
            print(_("{prog}: unexpected argument for list: {arg}").format(prog=argv[0], arg=cmd_args[0]), file=sys.stderr)
            return 1
        records = collect_prompts(
            resolved_cache,
            workspace_path=workspace_dir,
            all_workspaces=all_workspaces,
        )
        _print_records(records, as_json=as_json, show_workspace=all_workspaces)
        return 0

    if cmd == "find":
        if not cmd_args:
            print(_("{prog}: find requires a PATTERN argument").format(prog=argv[0]), file=sys.stderr)
            return 1
        pattern = cmd_args[0]
        # Default to searching all workspaces unless -w/--workspace was explicitly given
        search_all = all_workspaces or (workspace_dir is None)
        records = collect_prompts(
            resolved_cache,
            workspace_path=workspace_dir,
            all_workspaces=search_all,
        )
        matched = search_prompts(records, pattern, ignore_case=not case_sensitive)
        _print_records(matched, as_json=as_json, show_workspace=search_all)
        return 0

    if cmd == "export":
        db_file = Path(cmd_args[0]) if cmd_args else Path(DEFAULT_DB_PATH)
        records = collect_prompts(
            resolved_cache,
            workspace_path=workspace_dir,
            all_workspaces=all_workspaces,
        )
        inserted, skipped = export_prompts_to_db(records, db_file)
        if verbose >= 0:
            print(
                _("Exported {inserted} prompt(s) to {path} ({skipped} already present)").format(
                    inserted=inserted, path=db_file, skipped=skipped
                )
            )
        return 0

    if cmd == "import":
        db_file = Path(cmd_args[0]) if cmd_args else Path(DEFAULT_DB_PATH)
        try:
            records = read_prompts_from_db(db_file)
        except FileNotFoundError:
            print(_("{prog}: file not found: {path}").format(prog=argv[0], path=db_file), file=sys.stderr)
            return 1
        except Exception as e:
            print(_("{prog}: failed to read {path}: {err}").format(prog=argv[0], path=db_file, err=e), file=sys.stderr)
            return 1

        target_ws = workspace_dir or os.getcwd()
        workspaces = find_workspaces_for_path(resolved_cache, target_ws)
        if not workspaces:
            print(
                _("{prog}: no Cursor workspace cache found for {path}").format(
                    prog=argv[0], path=target_ws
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
            print(
                _("Imported {prompts} prompt(s) and {gens} generation(s) from {path} into {ws}").format(
                    prompts=total_prompts,
                    gens=total_gens,
                    path=db_file,
                    ws=target_ws,
                )
            )
        return 0

    print(_("{prog}: unknown command '{cmd}'").format(prog=argv[0], cmd=cmd), file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
