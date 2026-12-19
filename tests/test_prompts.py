from __future__ import annotations

import contextlib
import io
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest

import prompts
import prompts_commons as pc


def _make_vscode_workspace(
    home: Path,
    app_name: str,
    ws_hash: str,
    folder_path: str,
    generations: list[dict] | None = None,
    ai_prompts: list[dict] | None = None,
    chat_sessions: list[dict] | None = None,
) -> Path:
    ws_dir = pc._user_config_base(home) / app_name / "User" / "workspaceStorage" / ws_hash
    ws_dir.mkdir(parents=True, exist_ok=True)
    ws_json = ws_dir / "workspace.json"
    ws_json.write_text(json.dumps({"folder": f"file://{folder_path}"}), encoding="utf-8")

    db_path = ws_dir / "state.vscdb"
    con = sqlite3.connect(str(db_path))
    con.execute("CREATE TABLE ItemTable (key TEXT UNIQUE ON CONFLICT REPLACE, value BLOB)")
    if generations is not None:
        con.execute(
            "INSERT INTO ItemTable (key, value) VALUES (?, ?)",
            ("aiService.generations", json.dumps(generations)),
        )
    if ai_prompts is not None:
        con.execute(
            "INSERT INTO ItemTable (key, value) VALUES (?, ?)",
            ("aiService.prompts", json.dumps(ai_prompts)),
        )
    con.commit()
    con.close()

    if chat_sessions:
        sess_dir = ws_dir / "chatSessions"
        sess_dir.mkdir(parents=True, exist_ok=True)
        for idx, sess in enumerate(chat_sessions):
            (sess_dir / f"sess-{idx}.json").write_text(json.dumps(sess), encoding="utf-8")

    return db_path


def _make_codex_cache(home: Path, cwd: str, first_msg: str, history_msg: str | None = None) -> Path:
    codex_dir = home / ".codex"
    codex_dir.mkdir(parents=True, exist_ok=True)
    db_path = codex_dir / "state_5.sqlite"
    con = sqlite3.connect(str(db_path))
    con.execute(
        """
        CREATE TABLE threads (
            id TEXT PRIMARY KEY,
            rollout_path TEXT NOT NULL,
            created_at INTEGER NOT NULL,
            cwd TEXT NOT NULL,
            first_user_message TEXT NOT NULL
        )
        """
    )
    con.execute(
        "INSERT INTO threads (id, rollout_path, created_at, cwd, first_user_message) VALUES (?, ?, ?, ?, ?)",
        ("thread-1", "", 1700000010, cwd, first_msg),
    )
    con.commit()
    con.close()

    if history_msg:
        hist = codex_dir / "history.jsonl"
        hist.write_text(
            json.dumps({"session_id": "s1", "ts": 1700000015, "cwd": cwd, "text": history_msg}) + "\n",
            encoding="utf-8",
        )
    return codex_dir


class PromptsTests(unittest.TestCase):
    def test_parse_workspace_uri(self) -> None:
        self.assertEqual(pc.parse_workspace_uri("file:///home/user/my%20proj"), "/home/user/my proj")
        self.assertEqual(pc.parse_workspace_uri("file:///C:/Users/dev/app"), "C:/Users/dev/app")

    def test_markdown_format_and_parse_roundtrip(self) -> None:
        multiline_text = (
            "first line of prompt\n"
            "second line\n"
            "\n"
            "> quoted line inside prompt\n"
            "final line"
        )
        rec1 = pc.PromptRecord(
            text=multiline_text,
            unix_ms=1700000001000,
            generation_uuid="uuid-1",
            prompt_type="composer",
            command_type=4,
            workspace_path="/tmp/demo",
            workspace_hash="abc123",
            tool="cursor",
            response="assistant reply line 1\nassistant reply line 2",
            done=True,
        )
        rec2 = pc.PromptRecord(
            text="pending follow-up",
            unix_ms=1700000060000,
            generation_uuid="uuid-2",
            prompt_type="composer",
            command_type=4,
            workspace_path="/tmp/demo",
            workspace_hash="abc123",
            tool="cursor",
            done=False,
        )
        doc = pc.SessionDocument(
            title="Design discussion",
            metadata={
                "tool": "cursor",
                "workspace": "/tmp/demo",
                "workspace_hash": "abc123",
                "session": "2023-11-14_22-13-21",
            },
            records=[rec1, rec2],
        )

        md = pc.format_session_markdown(doc)
        self.assertIn("## Design discussion", md)
        self.assertIn("- [x] first line of prompt { at ", md)
        self.assertIn("    > assistant reply line 1", md)
        self.assertIn("- [ ] pending follow-up { at ", md)

        parsed = pc.parse_session_markdown(md)
        self.assertEqual(parsed.title, "Design discussion")
        self.assertEqual(parsed.metadata["tool"], "cursor")
        self.assertEqual(len(parsed.records), 2)
        self.assertEqual(parsed.records[0].text, multiline_text)
        self.assertEqual(parsed.records[0].generation_uuid, "uuid-1")
        self.assertEqual(parsed.records[0].command_type, 4)
        self.assertEqual(parsed.records[0].response, "assistant reply line 1\nassistant reply line 2")
        self.assertTrue(parsed.records[0].done)
        self.assertEqual(parsed.records[1].text, "pending follow-up")
        self.assertFalse(parsed.records[1].done)

    def test_parse_blockquote_task_items(self) -> None:
        raw = (
            "## Manual notes\n\n"
            "tool: cursor\n\n"
            "> [x] blockquote style prompt { at 2026-12-19 19:20:00 }\n"
            "    extra detail\n"
        )
        parsed = pc.parse_session_markdown(raw)
        self.assertEqual(len(parsed.records), 1)
        self.assertEqual(parsed.records[0].text, "blockquote style prompt\nextra detail")
        self.assertIsNotNone(parsed.records[0].unix_ms)

    def test_auto_detect_all_four_tools(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "home"
            proj = str(Path(tmp) / "proj")
            os.makedirs(proj, exist_ok=True)

            _make_vscode_workspace(
                home,
                "Cursor",
                "h-cursor",
                proj,
                generations=[
                    {
                        "unixMs": 1700000001000,
                        "generationUUID": "u-cursor",
                        "type": "composer",
                        "textDescription": "cursor prompt",
                    }
                ],
                ai_prompts=[{"text": "cursor prompt", "commandType": 4}],
            )
            _make_vscode_workspace(
                home,
                "Windsurf",
                "h-windsurf",
                proj,
                chat_sessions=[
                    {
                        "creationDate": 1700000002000,
                        "requests": [{"requestId": "r-ws", "message": {"text": "windsurf prompt"}}],
                    }
                ],
            )
            _make_vscode_workspace(
                home,
                "Antigravity",
                "h-ag",
                proj,
                ai_prompts=[{"text": "antigravity prompt", "commandType": 4}],
            )
            _make_codex_cache(home, proj, "chatgpt codex prompt", "chatgpt history prompt")

            detected = pc.detect_tools_for_workspace(workspace_path=proj, home=home)
            self.assertEqual(detected, ["cursor", "windsurf", "antigravity", "chatgpt"])

            records = pc.collect_prompts(workspace_path=proj, home=home)
            texts_by_tool = {(r.tool, r.text) for r in records}
            self.assertIn(("cursor", "cursor prompt"), texts_by_tool)
            self.assertIn(("windsurf", "windsurf prompt"), texts_by_tool)
            self.assertIn(("antigravity", "antigravity prompt"), texts_by_tool)
            self.assertIn(("chatgpt", "chatgpt codex prompt"), texts_by_tool)
            self.assertIn(("chatgpt", "chatgpt history prompt"), texts_by_tool)

    def test_export_and_import_markdown_roundtrip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "home"
            old_proj = str(Path(tmp) / "old_proj")
            new_proj = str(Path(tmp) / "new_proj")
            os.makedirs(old_proj, exist_ok=True)
            os.makedirs(new_proj, exist_ok=True)

            _make_vscode_workspace(
                home,
                "Cursor",
                "oldhash",
                old_proj,
                generations=[
                    {
                        "unixMs": 1700000001000,
                        "generationUUID": "uuid-a",
                        "type": "composer",
                        "textDescription": "design the markdown format\nkeep it vcs friendly",
                    },
                    {
                        "unixMs": 1700010000000,  # >2h later => new session file
                        "generationUUID": "uuid-b",
                        "type": "composer",
                        "textDescription": "second session prompt",
                    },
                ],
                ai_prompts=[
                    {"text": "design the markdown format\nkeep it vcs friendly", "commandType": 4},
                    {"text": "second session prompt", "commandType": 4},
                ],
            )
            _make_vscode_workspace(home, "Devin", "newhash", new_proj, generations=[], ai_prompts=[])

            vibe_dir = Path(new_proj) / ".vibe"
            records = pc.collect_prompts(workspace_path=old_proj, home=home)
            inserted, skipped, written = pc.export_prompts_to_markdown(records, vibe_dir)
            self.assertEqual((inserted, skipped), (2, 0))
            self.assertEqual(len(written), 2)
            md_files = sorted(vibe_dir.glob("*.md"))
            self.assertEqual(len(md_files), 2)

            # Re-exporting is idempotent
            inserted2, skipped2, written2 = pc.export_prompts_to_markdown(records, vibe_dir)
            self.assertEqual((inserted2, skipped2, len(written2)), (0, 2, 0))

            # Import into new workspace (Devin auto-detected)
            loaded = pc.read_prompts_from_markdown(vibe_dir)
            self.assertEqual(len(loaded), 2)
            self.assertEqual(loaded[0].tool, "cursor")

            new_ws = pc.detect_workspaces(workspace_path=new_proj, home=home)[0]
            self.assertEqual(new_ws.tool, "windsurf")
            added_p, added_g = pc.import_prompts_to_workspace(loaded, new_ws)
            self.assertEqual((added_p, added_g), (2, 2))

            restored = pc.collect_prompts(workspace_path=new_proj, home=home)
            self.assertEqual(len(restored), 2)
            self.assertEqual(restored[0].text, "design the markdown format\nkeep it vcs friendly")

            # Re-importing is idempotent
            added_p2, added_g2 = pc.import_prompts_to_workspace(loaded, new_ws)
            self.assertEqual((added_p2, added_g2), (0, 0))

    def test_cli_options_and_commands(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "home"
            proj = str(Path(tmp) / "proj")
            os.makedirs(proj, exist_ok=True)
            _make_vscode_workspace(
                home,
                "Grok Build",
                "h1",
                proj,
                generations=[
                    {
                        "unixMs": 1700000005000,
                        "generationUUID": "u-1",
                        "type": "composer",
                        "textDescription": "implement markdown export",
                    }
                ],
                ai_prompts=[{"text": "implement markdown export", "commandType": 4}],
            )

            # -c / --cache-dir was removed
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                rc = prompts.main(["prompts", "-c", "/tmp", "list"], home=home)
            self.assertEqual(rc, 1)

            # -d for --workspace
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = prompts.main(["prompts", "-d", proj, "list", "--json"], home=home)
            self.assertEqual(rc, 0)
            data = json.loads(buf.getvalue())
            self.assertEqual(len(data), 1)
            self.assertEqual(data[0]["tool"], "cursor")
            self.assertEqual(data[0]["text"], "implement markdown export")

            # find across all workspaces
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = prompts.main(["prompts", "find", "MARKDOWN"], home=home)
            self.assertEqual(rc, 0)
            self.assertIn("implement markdown export", buf.getvalue())

            # export to .vibe directory
            vibe_dir = Path(tmp) / ".vibe"
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = prompts.main(["prompts", "-d", proj, "export", str(vibe_dir)], home=home)
            self.assertEqual(rc, 0)
            self.assertEqual(len(list(vibe_dir.glob("*.md"))), 1)


if __name__ == "__main__":
    unittest.main()
