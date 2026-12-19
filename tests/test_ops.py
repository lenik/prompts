from __future__ import annotations

import contextlib
import io
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

import prompts
import prompts_commons as pc


class OpsAndAgentsTests(unittest.TestCase):
    def test_reexport_preserves_hand_edited_existing_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            vibe_dir = Path(tmp) / ".vibe"
            r1 = pc.PromptRecord(
                text="original prompt one",
                unix_ms=1700000001000,
                generation_uuid="u-1",
                prompt_type="composer",
                tool="cursor",
                session_id="sess-1",
                session_title="My Session",
            )
            r2 = pc.PromptRecord(
                text="second prompt added later",
                unix_ms=1700000060000,
                generation_uuid="u-2",
                prompt_type="composer",
                tool="cursor",
                session_id="sess-1",
                session_title="My Session",
            )
            inserted, skipped, written = pc.export_prompts_to_markdown([r1], vibe_dir)
            self.assertEqual((inserted, skipped, len(written)), (1, 0, 1))
            md_file = written[0]

            # User manually edits the exported prompt text and adds a custom note
            edited = md_file.read_text(encoding="utf-8").replace(
                "original prompt one",
                "hand-edited prompt one (custom wording)",
            ) + "\n<!-- custom user note -->\n"
            md_file.write_text(edited, encoding="utf-8")

            # Re-exporting r1 + r2 must NOT overwrite user's edited r1, and must append r2 only
            inserted2, skipped2, written2 = pc.export_prompts_to_markdown([r1, r2], vibe_dir)
            self.assertEqual((inserted2, skipped2, len(written2)), (1, 1, 1))
            final_text = md_file.read_text(encoding="utf-8")
            self.assertIn("hand-edited prompt one (custom wording)", final_text)
            self.assertIn("<!-- custom user note -->", final_text)
            self.assertNotIn("original prompt one", final_text)
            self.assertIn("second prompt added later", final_text)
            self.assertIn("^u-2", final_text)

    def test_yaml_frontmatter_and_reformat(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            vibe_dir = Path(tmp) / ".vibe"
            rec = pc.PromptRecord(
                text="yaml test prompt",
                unix_ms=1700000001000,
                generation_uuid="u-y1",
                tool="cursor",
                spend_ms=5000,
            )
            pc.export_prompts_to_markdown([rec], vibe_dir, yaml_frontmatter=True)
            md_file = next(vibe_dir.glob("*.md"))
            raw = md_file.read_text(encoding="utf-8")
            self.assertTrue(raw.startswith("---\n"))
            self.assertIn("tool: cursor\n", raw)

            parsed = pc.parse_session_markdown(raw)
            self.assertEqual(parsed.metadata["tool"], "cursor")
            self.assertEqual(parsed.records[0].text, "yaml test prompt")
            self.assertEqual(parsed.records[0].spend_ms, 5000)

            # Reformat back to compact header
            updated = pc.reformat_markdown_path(vibe_dir, yaml_frontmatter=False)
            self.assertEqual(len(updated), 1)
            self.assertFalse(md_file.read_text(encoding="utf-8").startswith("---\n"))

    def test_install_and_uninstall_git_hook(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            subprocess.run(["git", "init", "-q", tmp], check=True)

            hook_path, status = pc.install_git_hook(tmp)
            self.assertEqual(status, "installed")
            self.assertTrue(hook_path.is_file())
            self.assertTrue(os.access(hook_path, os.X_OK))
            body = hook_path.read_text(encoding="utf-8")
            self.assertIn("# >>> prompts pre-commit hook >>>", body)
            self.assertIn("prompts -q -d", body)

            # Idempotent update
            _, status2 = pc.install_git_hook(tmp)
            self.assertEqual(status2, "updated")

            # Preserve existing custom hook lines on uninstall
            hook_path.write_text("#!/bin/sh\necho custom\n\n" + body, encoding="utf-8")
            _, status3 = pc.install_git_hook(tmp, uninstall=True)
            self.assertEqual(status3, "uninstalled")
            remaining = hook_path.read_text(encoding="utf-8")
            self.assertIn("echo custom", remaining)
            self.assertNotIn("# >>> prompts pre-commit hook >>>", remaining)

    def test_continue_aider_gemini_and_stats_cli(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "home"
            proj = Path(tmp) / "old" / "proj"
            proj.mkdir(parents=True, exist_ok=True)

            # Custom archive dir expansion (--archive-dir old)
            primary, lookup = pc.resolve_workspace_dirs([str(proj)], archive_names=["old"])
            self.assertEqual(primary, str(proj))
            self.assertIn(str(Path(tmp) / "proj"), lookup)

            # Continue session
            cont_dir = home / ".continue" / "sessions"
            cont_dir.mkdir(parents=True, exist_ok=True)
            (cont_dir / "s1.json").write_text(
                json.dumps(
                    {
                        "sessionId": "cont-1",
                        "title": "Continue chat",
                        "workspaceDirectory": f"file://{proj}",
                        "chatModelTitle": "gpt-4o",
                        "history": [
                            {
                                "timestamp": 1700000001000,
                                "message": {"role": "user", "content": "continue prompt"},
                            }
                        ],
                    }
                ),
                encoding="utf-8",
            )

            # Aider history in workspace
            (proj / ".aider.chat.history.md").write_text(
                "# aider chat started at 2026-12-19 19:00:00\n\n#### aider prompt line\n\nAssistant reply\n",
                encoding="utf-8",
            )

            # Gemini CLI chat
            gem_dir = home / ".gemini" / "tmp" / "projhash" / "chats"
            gem_dir.mkdir(parents=True, exist_ok=True)
            (gem_dir / "session-1.json").write_text(
                json.dumps(
                    {
                        "sessionId": "gem-1",
                        "cwd": str(proj),
                        "startTime": "2026-12-19T19:05:00Z",
                        "messages": [{"type": "user", "content": "gemini cli prompt"}],
                    }
                ),
                encoding="utf-8",
            )

            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = prompts.main(["prompts", "-d", str(proj), "stats", "--json"], home=home)
            self.assertEqual(rc, 0)
            st = json.loads(buf.getvalue())
            self.assertEqual(st["total_prompts"], 3)
            self.assertEqual(sorted(st["by_tool"].keys()), ["aider", "continue", "gemini"])


if __name__ == "__main__":
    unittest.main()
