from __future__ import annotations

import contextlib
import io
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest

import commons
import prompts


def _make_workspace_cache(
    cache_root: Path,
    ws_hash: str,
    folder_path: str,
    generations: list[dict] | None = None,
    ai_prompts: list[dict] | None = None,
) -> Path:
    ws_dir = cache_root / ws_hash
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
    return db_path


class PromptsTests(unittest.TestCase):
    def test_parse_workspace_uri(self) -> None:
        self.assertEqual(commons.parse_workspace_uri("file:///home/user/my%20proj"), "/home/user/my proj")
        self.assertEqual(commons.parse_workspace_uri("file:///C:/Users/dev/app"), "C:/Users/dev/app")

    def test_read_and_merge_workspace_prompts(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp) / "cache"
            proj = str(Path(tmp) / "proj")
            _make_workspace_cache(
                cache,
                "hash1",
                proj,
                generations=[
                    {
                        "unixMs": 1700000002000,
                        "generationUUID": "uuid-2",
                        "type": "composer",
                        "textDescription": "second prompt",
                    },
                    {
                        "unixMs": 1700000001000,
                        "generationUUID": "uuid-1",
                        "type": "composer",
                        "textDescription": "first prompt",
                    },
                ],
                ai_prompts=[
                    {"text": "first prompt", "commandType": 4},
                    {"text": "legacy prompt", "commandType": 2},
                ],
            )

            records = commons.collect_prompts(cache, workspace_path=proj)
            self.assertEqual(len(records), 3)
            self.assertEqual(records[0].text, "first prompt")
            self.assertEqual(records[0].command_type, 4)
            self.assertEqual(records[0].source, "merged")
            self.assertEqual(records[1].text, "second prompt")
            self.assertEqual(records[1].source, "generations")
            self.assertEqual(records[2].text, "legacy prompt")
            self.assertIsNone(records[2].unix_ms)
            self.assertEqual(records[2].command_type, 2)

    def test_export_and_import_roundtrip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp) / "cache"
            old_proj = str(Path(tmp) / "old_proj")
            new_proj = str(Path(tmp) / "new_proj")
            os.makedirs(old_proj, exist_ok=True)
            os.makedirs(new_proj, exist_ok=True)

            _make_workspace_cache(
                cache,
                "oldhash",
                old_proj,
                generations=[
                    {
                        "unixMs": 1700000001000,
                        "generationUUID": "uuid-a",
                        "type": "composer",
                        "textDescription": "design the sqlite schema",
                    }
                ],
                ai_prompts=[{"text": "design the sqlite schema", "commandType": 4}],
            )
            _make_workspace_cache(cache, "newhash", new_proj, generations=[], ai_prompts=[])

            db_file = Path(new_proj) / ".vibe" / "prompts.db"
            records = commons.collect_prompts(cache, workspace_path=old_proj)
            inserted, skipped = commons.export_prompts_to_db(records, db_file)
            self.assertEqual((inserted, skipped), (1, 0))
            self.assertTrue(db_file.is_file())

            # Re-exporting is idempotent
            inserted2, skipped2 = commons.export_prompts_to_db(records, db_file)
            self.assertEqual((inserted2, skipped2), (0, 1))

            # Import into new workspace
            loaded = commons.read_prompts_from_db(db_file)
            self.assertEqual(len(loaded), 1)
            new_ws = commons.find_workspaces_for_path(cache, new_proj)[0]
            added_p, added_g = commons.import_prompts_to_workspace(loaded, new_ws)
            self.assertEqual((added_p, added_g), (1, 1))

            # Verify new workspace now has the prompt
            restored = commons.collect_prompts(cache, workspace_path=new_proj)
            self.assertEqual(len(restored), 1)
            self.assertEqual(restored[0].text, "design the sqlite schema")

            # Re-importing is idempotent
            added_p2, added_g2 = commons.import_prompts_to_workspace(loaded, new_ws)
            self.assertEqual((added_p2, added_g2), (0, 0))

    def test_cli_list_find_export_import(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp) / "cache"
            proj = str(Path(tmp) / "proj")
            os.makedirs(proj, exist_ok=True)
            _make_workspace_cache(
                cache,
                "h1",
                proj,
                generations=[
                    {
                        "unixMs": 1700000005000,
                        "generationUUID": "u-1",
                        "type": "composer",
                        "textDescription": "implement sqlite export",
                    }
                ],
                ai_prompts=[{"text": "implement sqlite export", "commandType": 4}],
            )

            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = prompts.main(["prompts", "-c", str(cache), "-w", proj, "list", "--json"])
            self.assertEqual(rc, 0)
            data = json.loads(buf.getvalue())
            self.assertEqual(len(data), 1)
            self.assertEqual(data[0]["text"], "implement sqlite export")

            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = prompts.main(["prompts", "-c", str(cache), "find", "SQLITE"])
            self.assertEqual(rc, 0)
            self.assertIn("implement sqlite export", buf.getvalue())

            db_path = Path(tmp) / "out.db"
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = prompts.main(["prompts", "-c", str(cache), "-w", proj, "export", str(db_path)])
            self.assertEqual(rc, 0)
            self.assertTrue(db_path.is_file())


if __name__ == "__main__":
    unittest.main()
