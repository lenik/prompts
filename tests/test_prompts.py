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
    extra_items: dict[str, object] | None = None,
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
    if extra_items:
        for k, v in extra_items.items():
            con.execute(
                "INSERT INTO ItemTable (key, value) VALUES (?, ?)",
                (k, json.dumps(v)),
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


def _make_claude_cache(home: Path, cwd: str, session_msg: str) -> Path:
    proj_dir = home / ".claude" / "projects" / "demo-proj"
    proj_dir.mkdir(parents=True, exist_ok=True)
    session_file = proj_dir / "sess-1.jsonl"
    session_file.write_text(
        json.dumps(
            {
                "type": "user",
                "cwd": cwd,
                "timestamp": "2026-12-19T19:00:00Z",
                "sessionId": "claude-s1",
                "uuid": "claude-u1",
                "message": {"role": "user", "content": session_msg},
            }
        )
        + "\n",
        encoding="utf-8",
    )
    return home / ".claude"


class PromptsTests(unittest.TestCase):
    def test_parse_workspace_uri(self) -> None:
        self.assertEqual(pc.parse_workspace_uri("file:///home/user/my%20proj"), "/home/user/my proj")
        self.assertEqual(pc.parse_workspace_uri("file:///C:/Users/dev/app"), "C:/Users/dev/app")

    def test_resolve_workspace_dirs_with_archive_variants(self) -> None:
        primary, lookup = pc.resolve_workspace_dirs(["/work/archive/project1", "/work/oldname1"])
        self.assertEqual(primary, "/work/archive/project1")
        self.assertEqual(lookup, ["/work/archive/project1", "/work/project1", "/work/oldname1"])

        primary2, lookup2 = pc.resolve_workspace_dirs(["/work/archived/project2"])
        self.assertEqual(primary2, "/work/archived/project2")
        self.assertEqual(lookup2, ["/work/archived/project2", "/work/project2"])

        # Equivalent to explicitly passing /work/project1
        _, lookup_explicit = pc.resolve_workspace_dirs(
            ["/work/archive/project1", "/work/project1", "/work/oldname1"]
        )
        self.assertEqual(lookup, lookup_explicit)

    def test_spend_extraction_from_cursor_and_claude(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "home"
            proj = str(Path(tmp) / "proj")
            os.makedirs(proj, exist_ok=True)

            _make_vscode_workspace(
                home,
                "Cursor",
                "h-cur",
                proj,
                generations=[
                    {
                        "unixMs": 1700000000000,
                        "generationUUID": "g-1",
                        "type": "composer",
                        "textDescription": "compute spend",
                    }
                ],
                extra_items={
                    "composer.composerData": {"selectedComposerIds": ["cid-1"]},
                },
            )
            global_dir = pc._user_config_base(home) / "Cursor" / "User" / "globalStorage"
            global_dir.mkdir(parents=True, exist_ok=True)
            gcon = sqlite3.connect(str(global_dir / "state.vscdb"))
            gcon.execute("CREATE TABLE cursorDiskKV (key TEXT PRIMARY KEY, value BLOB)")
            gcon.execute(
                "INSERT INTO cursorDiskKV (key, value) VALUES (?, ?)",
                (
                    "bubbleId:cid-1:b1",
                    json.dumps(
                        {
                            "type": 1,
                            "createdAt": "2023-11-14T22:13:20.000Z",
                            "text": "compute spend",
                            "modelInfo": {"modelName": "grok-code"},
                        }
                    ),
                ),
            )
            gcon.execute(
                "INSERT INTO cursorDiskKV (key, value) VALUES (?, ?)",
                (
                    "bubbleId:cid-1:b2",
                    json.dumps(
                        {
                            "type": 2,
                            "createdAt": "2023-11-14T22:14:05.000Z",
                            "text": "done",
                        }
                    ),
                ),
            )
            gcon.commit()
            gcon.close()

            # Claude session with turn_duration
            proj_dir = home / ".claude" / "projects" / "demo"
            proj_dir.mkdir(parents=True, exist_ok=True)
            (proj_dir / "s1.jsonl").write_text(
                "\n".join(
                    [
                        json.dumps(
                            {
                                "type": "user",
                                "cwd": proj,
                                "timestamp": "2026-12-19T19:00:00Z",
                                "sessionId": "cs-1",
                                "uuid": "cu-1",
                                "message": {"role": "user", "content": "claude prompt"},
                            }
                        ),
                        json.dumps(
                            {
                                "type": "assistant",
                                "timestamp": "2026-12-19T19:00:15Z",
                                "message": {"model": "claude-opus-4"},
                            }
                        ),
                        json.dumps(
                            {
                                "type": "system",
                                "subtype": "turn_duration",
                                "durationMs": 15200,
                            }
                        ),
                    ]
                )
                + "\n",
                encoding="utf-8",
            )

            records = pc.collect_prompts(workspace_path=proj, home=home)
            by_tool = {r.tool: r for r in records}
            self.assertEqual(by_tool["cursor"].spend_ms, 45000)
            self.assertEqual(by_tool["cursor"].model, "grok-code")
            self.assertEqual(by_tool["claude"].spend_ms, 15200)
            self.assertEqual(by_tool["claude"].model, "claude-opus-4")

    def test_cursor_composer_sessions_split_and_codex_external_import_ignored(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "home"
            proj = str(Path(tmp) / "proj")
            os.makedirs(proj, exist_ok=True)

            _make_vscode_workspace(
                home,
                "Cursor",
                "wshash-split",
                proj,
                generations=[
                    {
                        "unixMs": 1700000000000,
                        "generationUUID": "g-s1",
                        "type": "composer",
                        "textDescription": "session one prompt",
                    },
                    {
                        "unixMs": 1700000300000,
                        "generationUUID": "g-s2",
                        "type": "composer",
                        "textDescription": "session two prompt",
                    },
                ],
            )
            global_dir = pc._user_config_base(home) / "Cursor" / "User" / "globalStorage"
            global_dir.mkdir(parents=True, exist_ok=True)
            gcon = sqlite3.connect(str(global_dir / "state.vscdb"))
            gcon.execute(
                "CREATE TABLE composerHeaders (composerId TEXT PRIMARY KEY, workspaceId TEXT, isSubagent INTEGER, value TEXT)"
            )
            gcon.execute("CREATE TABLE cursorDiskKV (key TEXT PRIMARY KEY, value BLOB)")
            gcon.execute(
                "INSERT INTO composerHeaders VALUES (?, ?, 0, ?)",
                ("cid-s1", "wshash-split", json.dumps({"name": "Cursor prompt cache tool"})),
            )
            gcon.execute(
                "INSERT INTO composerHeaders VALUES (?, ?, 0, ?)",
                ("cid-s2", "wshash-split", json.dumps({"name": "Undefined underscore variable warning"})),
            )
            gcon.execute(
                "INSERT INTO cursorDiskKV VALUES (?, ?)",
                (
                    "bubbleId:cid-s1:b1",
                    json.dumps({"type": 1, "createdAt": "2023-11-14T22:13:20.000Z", "text": "session one prompt"}),
                ),
            )
            gcon.execute(
                "INSERT INTO cursorDiskKV VALUES (?, ?)",
                (
                    "bubbleId:cid-s2:b1",
                    json.dumps({"type": 1, "createdAt": "2023-11-14T22:18:20.000Z", "text": "session two prompt"}),
                ),
            )
            gcon.commit()
            gcon.close()

            # Codex thread containing ONLY external-import-turn-* should be ignored
            codex_dir = home / ".codex"
            codex_dir.mkdir(parents=True, exist_ok=True)
            rollout = codex_dir / "rollout-ext.jsonl"
            rollout.write_text(
                "\n".join(
                    [
                        json.dumps(
                            {
                                "timestamp": "2026-12-19T11:44:17.020Z",
                                "type": "event_msg",
                                "payload": {"type": "task_started", "turn_id": "external-import-turn-1"},
                            }
                        ),
                        json.dumps(
                            {
                                "timestamp": "2026-12-19T11:44:17.020Z",
                                "type": "event_msg",
                                "payload": {"type": "user_message", "message": "mirrored cursor prompt"},
                            }
                        ),
                        json.dumps(
                            {
                                "timestamp": "2026-12-19T11:44:17.020Z",
                                "type": "event_msg",
                                "payload": {"type": "task_complete", "turn_id": "external-import-turn-1"},
                            }
                        ),
                    ]
                )
                + "\n",
                encoding="utf-8",
            )
            ccon = sqlite3.connect(str(codex_dir / "state_5.sqlite"))
            ccon.execute(
                "CREATE TABLE threads (id TEXT PRIMARY KEY, rollout_path TEXT, created_at INTEGER, cwd TEXT, first_user_message TEXT)"
            )
            ccon.execute(
                "INSERT INTO threads VALUES (?, ?, ?, ?, ?)",
                ("t-ext", str(rollout), 1700000000, proj, "mirrored cursor prompt"),
            )
            ccon.commit()
            ccon.close()

            detected = pc.detect_tools_for_workspace(workspace_path=proj, home=home)
            self.assertEqual(detected, ["cursor"])

            records = pc.collect_prompts(workspace_path=proj, home=home)
            self.assertEqual(len(records), 2)
            vibe_dir = Path(tmp) / "vibe_out"
            inserted, _skipped, written = pc.export_prompts_to_markdown(records, vibe_dir)
            self.assertEqual(inserted, 2)
            self.assertEqual(len(written), 2)

            titles = sorted(
                pc.parse_session_markdown(p.read_text(encoding="utf-8")).title or ""
                for p in written
            )
            self.assertEqual(
                titles,
                ["Cursor prompt cache tool", "Undefined underscore variable warning"],
            )

    def test_auto_detect_multiple_tools(self) -> None:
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
            _make_vscode_workspace(
                home,
                "CodeBuddy",
                "h-cb",
                proj,
                chat_sessions=[
                    {
                        "creationDate": 1700000003000,
                        "requests": [{"requestId": "r-cb", "message": {"text": "codebuddy prompt"}}],
                    }
                ],
            )
            _make_vscode_workspace(
                home,
                "Qoder",
                "h-qoder",
                proj,
                ai_prompts=[{"text": "qoder prompt", "commandType": 4}],
            )
            _make_vscode_workspace(
                home,
                "Trae",
                "h-trae",
                proj,
                extra_items={
                    "icube-ai-agent-storage-input-history": [
                        {"inputText": "trae prompt", "timestamp": 1700000004000}
                    ]
                },
            )
            _make_codex_cache(home, proj, "chatgpt codex prompt", "chatgpt history prompt")
            _make_claude_cache(home, proj, "claude code prompt")

            detected = pc.detect_tools_for_workspace(workspace_path=proj, home=home)
            self.assertEqual(
                detected,
                ["cursor", "windsurf", "antigravity", "codebuddy", "qoder", "trae", "chatgpt", "claude"],
            )

            records = pc.collect_prompts(workspace_path=proj, home=home)
            texts_by_tool = {(r.tool, r.text) for r in records}
            self.assertIn(("cursor", "cursor prompt"), texts_by_tool)
            self.assertIn(("windsurf", "windsurf prompt"), texts_by_tool)
            self.assertIn(("antigravity", "antigravity prompt"), texts_by_tool)
            self.assertIn(("codebuddy", "codebuddy prompt"), texts_by_tool)
            self.assertIn(("qoder", "qoder prompt"), texts_by_tool)
            self.assertIn(("trae", "trae prompt"), texts_by_tool)
            self.assertIn(("chatgpt", "chatgpt codex prompt"), texts_by_tool)
            self.assertIn(("chatgpt", "chatgpt history prompt"), texts_by_tool)
            self.assertIn(("claude", "claude code prompt"), texts_by_tool)

    def test_repeatable_d_and_archive_auto_lookup(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "home"
            archived_proj = str(Path(tmp) / "archive" / "project1")
            active_proj = str(Path(tmp) / "project1")
            oldname_proj = str(Path(tmp) / "oldname1")
            os.makedirs(archived_proj, exist_ok=True)

            _make_vscode_workspace(
                home,
                "Cursor",
                "h-active",
                active_proj,
                generations=[
                    {
                        "unixMs": 1700000001000,
                        "generationUUID": "u-active",
                        "type": "composer",
                        "textDescription": "prompt before archiving",
                    }
                ],
            )
            _make_vscode_workspace(
                home,
                "Cursor",
                "h-old",
                oldname_proj,
                generations=[
                    {
                        "unixMs": 1700000002000,
                        "generationUUID": "u-old",
                        "type": "composer",
                        "textDescription": "prompt from oldname",
                    }
                ],
            )

            # Primary is archive/project1; project1 is auto-added; oldname1 is explicit ref
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = prompts.main(
                    ["prompts", "-d", archived_proj, "-d", oldname_proj, "export"],
                    home=home,
                )
            self.assertEqual(rc, 0)

            # Saved into primary dir's .vibe/
            vibe_dir = Path(archived_proj) / ".vibe"
            self.assertTrue(vibe_dir.is_dir())
            loaded = pc.read_prompts_from_markdown(vibe_dir)
            texts = [r.text for r in loaded]
            self.assertEqual(texts, ["prompt before archiving", "prompt from oldname"])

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
                        "unixMs": 1700010000000,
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

            inserted2, skipped2, written2 = pc.export_prompts_to_markdown(records, vibe_dir)
            self.assertEqual((inserted2, skipped2, len(written2)), (0, 2, 0))

            loaded = pc.read_prompts_from_markdown(vibe_dir)
            self.assertEqual(len(loaded), 2)
            new_ws = pc.detect_workspaces(workspace_path=new_proj, home=home)[0]
            self.assertEqual(new_ws.tool, "windsurf")
            added_p, added_g = pc.import_prompts_to_workspace(loaded, new_ws)
            self.assertEqual((added_p, added_g), (2, 2))

            restored = pc.collect_prompts(workspace_path=new_proj, home=home)
            self.assertEqual(len(restored), 2)
            self.assertEqual(restored[0].text, "design the markdown format\nkeep it vcs friendly")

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

            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                rc = prompts.main(["prompts", "-c", "/tmp", "list"], home=home)
            self.assertEqual(rc, 1)

            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = prompts.main(["prompts", "-d", proj, "list", "--json"], home=home)
            self.assertEqual(rc, 0)
            data = json.loads(buf.getvalue())
            self.assertEqual(len(data), 1)
            self.assertEqual(data[0]["tool"], "cursor")

            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = prompts.main(["prompts", "find", "MARKDOWN"], home=home)
            self.assertEqual(rc, 0)
            self.assertIn("implement markdown export", buf.getvalue())


if __name__ == "__main__":
    unittest.main()
