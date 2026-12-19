from __future__ import annotations

import unittest

import prompts_commons as pc


class MarkdownFormatTests(unittest.TestCase):
    def test_duration_format_and_parse(self) -> None:
        self.assertEqual(pc.format_duration_ms(0), "0s")
        self.assertEqual(pc.format_duration_ms(450), "450ms")
        self.assertEqual(pc.format_duration_ms(5300), "5.3s")
        self.assertEqual(pc.format_duration_ms(12000), "12s")
        self.assertEqual(pc.format_duration_ms(184000), "3m4s")
        self.assertEqual(pc.format_duration_ms(3661000), "1h1m1s")

        self.assertEqual(pc.parse_duration_ms("450ms"), 450)
        self.assertEqual(pc.parse_duration_ms("5.3s"), 5300)
        self.assertEqual(pc.parse_duration_ms("12s"), 12000)
        self.assertEqual(pc.parse_duration_ms("3m4s"), 184000)
        self.assertEqual(pc.parse_duration_ms("1h1m1s"), 3661000)
        self.assertEqual(pc.parse_duration_ms("03:04"), 184000)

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
            spend_ms=184000,
            model="claude-sonnet",
            extras={"tokens": "1234"},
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
        self.assertIn("- [x] first line of prompt [at:: ", md)
        self.assertNotIn("<!--", md)
        self.assertIn("    > assistant reply line 1", md)
        self.assertIn(
            "[spent:: 3m4s] [type:: composer] [cmd:: 4] [model:: claude-sonnet] [tokens:: 1234] ^uuid-1\n",
            md,
        )
        self.assertIn("- [ ] pending follow-up [at:: ", md)
        self.assertIn("[type:: composer] [cmd:: 4] ^uuid-2\n", md)

        parsed = pc.parse_session_markdown(md)
        self.assertEqual(parsed.title, "Design discussion")
        self.assertEqual(parsed.metadata["tool"], "cursor")
        self.assertEqual(len(parsed.records), 2)
        self.assertEqual(parsed.records[0].text, multiline_text)
        self.assertEqual(parsed.records[0].generation_uuid, "uuid-1")
        self.assertEqual(parsed.records[0].command_type, 4)
        self.assertEqual(parsed.records[0].spend_ms, 184000)
        self.assertEqual(parsed.records[0].model, "claude-sonnet")
        self.assertEqual(parsed.records[0].extras, {"tokens": "1234"})
        self.assertEqual(parsed.records[0].response, "assistant reply line 1\nassistant reply line 2")
        self.assertTrue(parsed.records[0].done)
        self.assertEqual(parsed.records[1].text, "pending follow-up")
        self.assertFalse(parsed.records[1].done)
        self.assertIsNone(parsed.records[1].spend_ms)

    def test_trim_prompt_first_and_last_lines_only(self) -> None:
        raw_text = "\n   first line   \n  middle indented  \n    last indented   \n\n"
        rec = pc.PromptRecord(
            text=raw_text,
            unix_ms=1700000001000,
            generation_uuid="trim-1",
            tool="cursor",
        )
        doc = pc.SessionDocument(title=None, metadata={"tool": "cursor"}, records=[rec])
        md = pc.format_session_markdown(doc)
        self.assertIn("- [x] first line [at:: ", md)
        self.assertIn("^trim-1\n      middle indented  \n        last indented\n", md)

        parsed = pc.parse_session_markdown(md)
        self.assertEqual(
            parsed.records[0].text,
            "first line\n  middle indented  \n    last indented",
        )

    def test_parse_legacy_and_blockquote_task_items(self) -> None:
        raw = (
            "## Manual notes\n\n"
            "tool: cursor\n\n"
            "- [x] legacy prompt { at 2026-12-19 19:02:50 } <!-- id:old-1 type:composer cmd:4 -->\n"
            "    body line\n\n"
            "- [x] brace trailer prompt\n"
            "    line two\n"
            "    { id tr-1 } { at 2026-12-19 19:10:00 } { spend 2m }\n\n"
            "> [x] blockquote style prompt [at:: 2026-12-19 19:20:00] [spent:: 12.5s] ^bq-1\n"
            "    extra detail\n"
        )
        parsed = pc.parse_session_markdown(raw)
        self.assertEqual(len(parsed.records), 3)
        self.assertEqual(parsed.records[0].text, "legacy prompt\nbody line")
        self.assertEqual(parsed.records[0].generation_uuid, "old-1")
        self.assertEqual(parsed.records[0].command_type, 4)
        self.assertIsNotNone(parsed.records[0].unix_ms)

        self.assertEqual(parsed.records[1].text, "brace trailer prompt\nline two")
        self.assertEqual(parsed.records[1].generation_uuid, "tr-1")
        self.assertEqual(parsed.records[1].spend_ms, 120000)

        self.assertEqual(parsed.records[2].text, "blockquote style prompt\nextra detail")
        self.assertEqual(parsed.records[2].generation_uuid, "bq-1")
        self.assertEqual(parsed.records[2].spend_ms, 12500)
        self.assertIsNotNone(parsed.records[2].unix_ms)


    def test_export_excludes_undated_records(self) -> None:
        import tempfile
        from pathlib import Path

        records = [
            pc.PromptRecord(text="dated prompt", unix_ms=1700000001000, generation_uuid="u-1", tool="cursor"),
            pc.PromptRecord(text="undated draft", unix_ms=None, command_type=4, tool="cursor"),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            vibe_dir = Path(tmp) / ".vibe"
            inserted, skipped, written = pc.export_prompts_to_markdown(records, vibe_dir)
            self.assertEqual((inserted, skipped), (1, 0))
            self.assertEqual(len(written), 1)
            self.assertFalse((vibe_dir / "undated.md").exists())


if __name__ == "__main__":
    unittest.main()
