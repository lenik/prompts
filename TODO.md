# TODO

Future plans and ideas for `prompts`.

## Tool Support

- [x] **Cursor agent transcripts**: extract assistant responses from `~/.cursor/projects/*/agent-transcripts/*.jsonl` into optional `> response` blocks (`--with-responses`).
- [ ] **Windsurf / Devin Cascade**: investigate reading decrypted Cascade trajectories when accessible via local metadata or extension export.
- [x] **VS Code AI extensions**: support extension-specific `globalStorage` / home histories for **Cline**, **Roo Code**, **Continue** (`~/.continue/sessions/`), and **Tongyi Lingma** (`~/.lingma/`).
- [x] **CLI / editor agents**: add adapters for **Aider** (`.aider.chat.history.md`), **Zed** AI assistant threads, **OpenCode**, and **Gemini CLI**.
- [ ] **Trae / CodeBuddy / Qoder**: verify and extend native non-`ItemTable` storage formats as these IDEs evolve.

## Workflow & CLI

- [x] Configurable session split gap (`--gap` / `PROMPTS_SESSION_GAP`) and custom archive directory names (`--archive-dir` / `PROMPTS_ARCHIVE_DIRS`).
- [x] `prompts stats` — summarize prompt counts by tool, workspace, date range, and spent time.
- [x] `prompts sync` — bidirectional sync between `.vibe/*.md` and active tool caches.
- [x] `prompts install` (`--uninstall`) — configure git `pre-commit` hook to auto-export prompts into `.vibe/` before commits.
- [ ] Interactive fuzzy finder (`fzf`-style) for browsing and copying historical prompts across moved/archived directories.

## Markdown Format & Metadata

- [x] Preserve hand-edited Markdown files on re-export (append-only, never overwrite existing edited text).
- [x] Optional YAML frontmatter mode (`--yaml`) alongside the compact `key: value` header.
- [x] Preserve attachments / referenced file paths (`[files:: ...]`) from Cursor bubbles when available.
- [x] `prompts reformat` / `prompts compact` to normalize hand-edited `.vibe/*.md` files.

## Packaging & i18n

- [ ] Expand manpage translations beyond L1 (Tier I) to L2/L3 locales.
- [ ] Keep `zfr` Python template aligned so only CLI binaries go to `bindir` and helper libraries live in `pkgdatadir` or Python site-packages under a package-scoped name.
