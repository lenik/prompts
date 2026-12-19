# TODO

Future plans and ideas for `prompts`.

## Tool Support

- [ ] **Cursor agent transcripts**: extract assistant responses from `~/.cursor/projects/*/agent-transcripts/*.jsonl` into optional `> response` blocks in `.vibe/<session-timestamp>.md`.
- [ ] **Windsurf / Devin Cascade**: investigate reading decrypted Cascade trajectories when accessible via local metadata or extension export.
- [ ] **VS Code AI extensions**: support extension-specific `globalStorage` task histories for **Cline**, **Roo Code**, **Continue** (`~/.continue/sessions/`), and **Tongyi Lingma** (`~/.lingma/`).
- [ ] **CLI / editor agents**: add adapters for **Aider** (`.aider.chat.history.md`), **Zed** AI assistant threads, **OpenCode**, and **Gemini CLI**.
- [ ] **Trae / CodeBuddy / Qoder**: verify and extend native non-`ItemTable` storage formats as these IDEs evolve.

## Workflow & CLI

- [ ] Configurable session split gap (currently 2 hours) and custom archive directory names (beyond `/archive/` and `/archived/`).
- [ ] `prompts stats` — summarize prompt counts by tool, workspace, and date range.
- [ ] `prompts sync` — bidirectional sync between `.vibe/*.md` and active tool caches.
- [ ] Optional `git` hook / watch mode to automatically export prompts into `.vibe/` before commits.
- [ ] Interactive fuzzy finder (`fzf`-style) for browsing and copying historical prompts across moved/archived directories.

## Markdown Format & Metadata

- [ ] Optional YAML frontmatter mode alongside the compact `key: value` header.
- [ ] Preserve attachments / referenced file paths from prompts when available in tool caches.
- [ ] `prompts compact` / `prompts reformat` to normalize hand-edited `.vibe/*.md` files.

## Packaging & i18n

- [ ] Expand manpage translations beyond L1 (Tier I) to L2/L3 locales.
- [ ] Keep `zfr` Python template aligned so only CLI binaries go to `bindir` and helper libraries live in `pkgdatadir` or Python site-packages under a package-scoped name.
