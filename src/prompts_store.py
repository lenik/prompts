#!/usr/bin/env python3
# Copyright (C) 2026 Lenik <prompts@bodz.net>
# SPDX-License-Identifier: AGPL-3.0-or-later

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Iterable

from prompts_commons import (
    SESSION_GAP_MS,
    PromptRecord,
    SessionDocument,
)
from prompts_markdown import (
    _derive_session_title,
    _format_task_item,
    _trim_prompt_text,
    format_session_markdown,
    parse_session_markdown,
)


def _session_stamp(unix_ms: int | None) -> str:
    if unix_ms is None:
        return "undated"
    dt = datetime.fromtimestamp(unix_ms / 1000.0)
    return dt.strftime("%Y-%m-%d_%H-%M-%S")


def _group_records_into_sessions(
    records: Iterable[PromptRecord],
    *,
    include_undated: bool = False,
    session_gap_ms: int = SESSION_GAP_MS,
) -> list[list[PromptRecord]]:
    by_bucket: dict[tuple[str, str], list[PromptRecord]] = {}
    for rec in records:
        if not include_undated and rec.unix_ms is None:
            continue
        key = (rec.tool or "cursor", rec.workspace_hash or "")
        by_bucket.setdefault(key, []).append(rec)

    sessions: list[list[PromptRecord]] = []
    for (_tool, _ws_hash), bucket in sorted(by_bucket.items()):
        explicit: dict[str, list[PromptRecord]] = {}
        unassigned: list[PromptRecord] = []
        for rec in bucket:
            if rec.session_id:
                explicit.setdefault(rec.session_id, []).append(rec)
            else:
                unassigned.append(rec)

        for recs in explicit.values():
            recs.sort(key=lambda r: (r.unix_ms is None, r.unix_ms or 0))
            sessions.append(recs)

        dated = [r for r in unassigned if r.unix_ms is not None]
        undated = [r for r in unassigned if r.unix_ms is None]
        dated.sort(key=lambda r: r.unix_ms or 0)

        current: list[PromptRecord] = []
        for rec in dated:
            if not current:
                current.append(rec)
            else:
                prev_ms = current[-1].unix_ms or 0
                cur_ms = rec.unix_ms or 0
                if cur_ms - prev_ms > session_gap_ms:
                    sessions.append(current)
                    current = [rec]
                else:
                    current.append(rec)
        if current:
            sessions.append(current)
        if include_undated and undated:
            sessions.append(undated)

    sessions.sort(key=lambda s: (s[0].unix_ms is None, s[0].unix_ms or 0))
    return sessions


def _record_identity_keys(
    rec: PromptRecord,
) -> tuple[str | None, tuple[str, int] | None, tuple[str, str]]:
    tool = rec.tool or "cursor"
    uuid_key = f"{tool}:{rec.generation_uuid}" if rec.generation_uuid else None
    time_key = (tool, int(rec.unix_ms // 1000)) if rec.unix_ms is not None else None
    text_key = (tool, _trim_prompt_text(rec.text))
    return uuid_key, time_key, text_key


def _append_items_to_existing_file(
    path: Path,
    new_records: list[PromptRecord],
    doc_tool: str | None,
) -> None:
    """Append newly exported task items without modifying existing user-edited text."""
    existing_raw = path.read_text(encoding="utf-8")
    blocks = [_format_task_item(r, doc_tool=doc_tool) for r in new_records]
    base = existing_raw.rstrip("\n")
    joined = "\n\n".join(blocks)
    out = (base + "\n\n" + joined + "\n") if base else (joined + "\n")
    path.write_text(out, encoding="utf-8")


def export_prompts_to_markdown(
    records: Iterable[PromptRecord],
    target: Path,
    *,
    include_undated: bool = False,
    session_gap_ms: int = SESSION_GAP_MS,
    yaml_frontmatter: bool = False,
) -> tuple[int, int, list[Path]]:
    rec_list = [r for r in records if include_undated or r.unix_ms is not None]
    single_file = target.suffix.lower() == ".md" or (target.exists() and target.is_file())

    if single_file:
        if target.parent and str(target.parent) not in ("", "."):
            target.parent.mkdir(parents=True, exist_ok=True)
        existed = target.is_file()
        existing_doc = (
            parse_session_markdown(target.read_text(encoding="utf-8"))
            if existed
            else SessionDocument(title=None, metadata={}, records=[])
        )
        seen_uuids: set[str] = set()
        seen_no_uuid_times: set[tuple[str, int]] = set()
        seen_texts: set[tuple[str, str]] = set()
        for ex in existing_doc.records:
            uk, tmk, tk = _record_identity_keys(ex)
            if uk:
                seen_uuids.add(uk)
            elif tmk:
                seen_no_uuid_times.add(tmk)
            seen_texts.add(tk)

        inserted = 0
        skipped = 0
        new_recs: list[PromptRecord] = []
        for rec in rec_list:
            uk, tmk, tk = _record_identity_keys(rec)
            if (
                (uk and uk in seen_uuids)
                or (tmk and tmk in seen_no_uuid_times)
                or tk in seen_texts
            ):
                skipped += 1
                continue
            new_recs.append(rec)
            existing_doc.records.append(rec)
            if uk:
                seen_uuids.add(uk)
            elif tmk:
                seen_no_uuid_times.add(tmk)
            seen_texts.add(tk)
            inserted += 1

        if existed:
            if new_recs:
                _append_items_to_existing_file(target, new_recs, existing_doc.metadata.get("tool"))
        elif inserted > 0 or not target.exists():
            if not existing_doc.title:
                existing_doc.title = _derive_session_title(existing_doc.records)
            if not existing_doc.metadata and existing_doc.records:
                first = existing_doc.records[0]
                meta: dict[str, str] = {"tool": first.tool}
                if first.workspace_path:
                    meta["workspace"] = first.workspace_path
                if first.workspace_hash:
                    meta["workspace_hash"] = first.workspace_hash
                existing_doc.metadata = meta
            target.write_text(
                format_session_markdown(existing_doc, yaml_frontmatter=yaml_frontmatter),
                encoding="utf-8",
            )
        return inserted, skipped, [target] if inserted > 0 else []

    target.mkdir(parents=True, exist_ok=True)

    existing_docs: dict[Path, SessionDocument] = {}
    preexisting_files: set[Path] = set()
    seen_uuids = set()
    seen_no_uuid_times = set()
    seen_texts = set()
    for md_file in sorted(target.glob("*.md")):
        try:
            doc = parse_session_markdown(md_file.read_text(encoding="utf-8"))
        except OSError:
            continue
        existing_docs[md_file] = doc
        preexisting_files.add(md_file)
        for ex in doc.records:
            uk, tmk, tk = _record_identity_keys(ex)
            if uk:
                seen_uuids.add(uk)
            elif tmk:
                seen_no_uuid_times.add(tmk)
            seen_texts.add(tk)

    sessions = _group_records_into_sessions(
        rec_list,
        include_undated=include_undated,
        session_gap_ms=session_gap_ms,
    )
    inserted = 0
    skipped = 0
    written_files: list[Path] = []

    for sess in sessions:
        first = sess[0]
        stamp = _session_stamp(first.unix_ms)
        sess_key = first.session_id or stamp
        candidate = target / f"{stamp}.md"

        if first.session_id:
            for existing_path, ex_doc in existing_docs.items():
                if ex_doc.metadata.get("session") == first.session_id:
                    candidate = existing_path
                    break

        if candidate in existing_docs:
            ex_meta = existing_docs[candidate].metadata
            ex_tool = ex_meta.get("tool")
            ex_hash = ex_meta.get("workspace_hash")
            ex_sess = ex_meta.get("session")
            different_sess = bool(first.session_id and ex_sess and ex_sess != first.session_id and ex_sess != stamp)
            if (
                (ex_tool and ex_tool != first.tool)
                or (ex_hash and first.workspace_hash and ex_hash != first.workspace_hash)
                or different_sess
            ):
                suffix = 2
                while True:
                    alt = target / f"{stamp}-{first.tool}-{suffix}.md"
                    if alt not in existing_docs:
                        candidate = alt
                        break
                    alt_meta = existing_docs[alt].metadata
                    if (
                        alt_meta.get("tool") == first.tool
                        and alt_meta.get("workspace_hash") == first.workspace_hash
                        and (not first.session_id or alt_meta.get("session") == first.session_id)
                    ):
                        candidate = alt
                        break
                    suffix += 1

        if candidate in existing_docs:
            doc = existing_docs[candidate]
        else:
            meta = {"tool": first.tool}
            if first.workspace_path:
                meta["workspace"] = first.workspace_path
            if first.workspace_hash:
                meta["workspace_hash"] = first.workspace_hash
            meta["session"] = sess_key
            doc = SessionDocument(
                title=_derive_session_title(sess),
                metadata=meta,
                records=[],
            )
            existing_docs[candidate] = doc

        sess_new: list[PromptRecord] = []
        for rec in sess:
            uk, tmk, tk = _record_identity_keys(rec)
            if (
                (uk and uk in seen_uuids)
                or (tmk and tmk in seen_no_uuid_times)
                or tk in seen_texts
            ):
                skipped += 1
                continue
            sess_new.append(rec)
            doc.records.append(rec)
            if uk:
                seen_uuids.add(uk)
            elif tmk:
                seen_no_uuid_times.add(tmk)
            seen_texts.add(tk)
            inserted += 1

        if sess_new:
            if candidate in preexisting_files:
                # Never overwrite hand-edited prompts in already-exported files; append only.
                _append_items_to_existing_file(candidate, sess_new, doc.metadata.get("tool"))
            else:
                if not doc.title:
                    doc.title = _derive_session_title(doc.records)
                candidate.write_text(
                    format_session_markdown(doc, yaml_frontmatter=yaml_frontmatter),
                    encoding="utf-8",
                )
                preexisting_files.add(candidate)
            if candidate not in written_files:
                written_files.append(candidate)

    return inserted, skipped, written_files


def read_prompts_from_markdown(path: Path) -> list[PromptRecord]:
    if not path.exists():
        raise FileNotFoundError(str(path))
    files: list[Path] = [path] if path.is_file() else sorted(path.glob("*.md"))
    records: list[PromptRecord] = []
    for md_file in files:
        doc = parse_session_markdown(md_file.read_text(encoding="utf-8"))
        records.extend(doc.records)
    records.sort(key=lambda r: (r.unix_ms is None, r.unix_ms or 0))
    return records


def reformat_markdown_path(path: Path, *, yaml_frontmatter: bool = False) -> list[Path]:
    """Normalize existing Markdown session file(s) into canonical format."""
    if not path.exists():
        raise FileNotFoundError(str(path))
    files: list[Path] = [path] if path.is_file() else sorted(path.glob("*.md"))
    updated: list[Path] = []
    for md_file in files:
        raw = md_file.read_text(encoding="utf-8")
        doc = parse_session_markdown(raw)
        formatted = format_session_markdown(doc, yaml_frontmatter=yaml_frontmatter)
        if formatted != raw:
            md_file.write_text(formatted, encoding="utf-8")
            updated.append(md_file)
    return updated
