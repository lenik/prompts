# prompts

`prompts` reads and writes local AI coding tool caches to list, search, export,
and import user prompt history as VCS-friendly Markdown session files.

Supported tools (auto-detected per workspace):

- **Cursor / Grok Build** (`cursor`)
- **Windsurf / Devin** (`windsurf`)
- **Antigravity** (`antigravity`)
- **ChatGPT / Codex** (`chatgpt`)
- **CodeBuddy** (`codebuddy`)
- **Qoder** (`qoder`)
- **Trae** (`trae`)
- **Kiro** (`kiro`)
- **VS Code / Copilot / VSCodium** (`vscode`)
- **Claude Code** (`claude`)
- **Cline** (`cline`) / **Roo Code** (`roocode`)
- **Continue** (`continue`) / **Tongyi Lingma** (`lingma`)
- **Aider** (`aider`) / **Zed** (`zed`) / **OpenCode** (`opencode`) / **Gemini CLI** (`gemini`)

## Repository layout

- `src/` - Python sources (`prompts.py` CLI and `prompts_commons.py` core helpers)
- `tests/` - Python unit tests (`unittest`)
- `debian/` - Debian packaging metadata
- `po/` - gettext message catalogs
- `man/` - AsciiDoc man page sources (`man/prompts.adoc`)
- `meson.build` - install rules, tests, and helper targets

## Usage

```bash
prompts [OPTION]... [COMMAND] [ARG]...
```

Commands:

- `list` — list prompts from detected tool caches
- `find PATTERN` — search prompts across detected tool caches
- `import [PATH]` — import prompts from Markdown file or directory (default: `.vibe`)
- `export [PATH]` — export prompts to Markdown session files (default command; default: `.vibe`, writing `.vibe/<session-timestamp>.md`; append-only on existing files to preserve manual edits)
- `sync [PATH]` — bidirectional sync between `.vibe` and active workspace tool caches
- `stats` — summarize prompt counts, date range, and spent time by tool and workspace
- `install [PATH]` — configure git `pre-commit` hook to auto-export prompts before commits (`--uninstall` to remove)
- `reformat [PATH]` (alias `compact`) — normalize hand-edited Markdown session files

Options:

- `-a`, `--all` — include all workspaces in detected tool caches
- `-d`, `--workspace DIR` — workspace directory (repeatable; first is primary where `.vibe/` is saved, others are history references; `/archive/` and `/archived/` path variants are auto-added)
- `-t`, `--tool TOOL` — filter by tool (default: auto-detect)
- `--gap MIN` — session split gap in minutes (default: `120`)
- `--archive-dir NAME` — additional archive directory name for auto-lookup (repeatable)
- `--yaml` — use YAML frontmatter (`---`) in exported/reformatted Markdown files
- `--with-responses` — include assistant responses from transcripts when available
- `--uninstall` — remove git `pre-commit` hook (for `install`)
- `--json` — output results as JSON (for `list`/`find`/`stats`)
- `-s`, `--case-sensitive` — case-sensitive matching for `find`
- `-v`, `--verbose` — repeat for more verbose logging
- `-q`, `--quiet` — suppress non-error output
- `-h`, `--help` — display help and exit
- `--version` — output version information and exit

## Markdown format (`.vibe/<session-timestamp>.md`)

```markdown
## optional session title

tool: cursor
workspace: /path/to/project
session: 2026-12-19_19-02-50

- [x] prompt firstline [at:: 2026-12-19 19:02:50] [spent:: 3m4s] [type:: composer] [cmd:: 4] ^87a5d15f-6287-4cde-9e8a-fed5b37bb6f1
    other lines
    indented

    > response
    > (optional)
```

## Build and test

```bash
sudo apt install meson ninja-build python3 gettext asciidoctor
meson setup build
ninja -C build
meson test -C build
```

## Install / Debian package

```bash
meson install -C build
dpkg-buildpackage -us -uc
```

## License

Copyright (C) 2026 Lenik <prompts@bodz.net>

Licensed under **AGPL-3.0-or-later**.
This project explicitly opposes AI exploitation and AI hegemony, and rejects
mindless MIT-style licensing and politically naive BSD-style licensing.
See `LICENSE` for the full text and supplemental project terms.
