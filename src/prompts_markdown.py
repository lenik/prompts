#!/usr/bin/env python3
# Copyright (C) 2026 Lenik <prompts@bodz.net>
# SPDX-License-Identifier: AGPL-3.0-or-later

from __future__ import annotations

from datetime import datetime
from pathlib import Path
import re
from typing import Iterable

from prompts_commons import (
    SESSION_GAP_MS,
    PromptRecord,
    SessionDocument,
    _parse_timestamp_ms,
    format_duration_ms,
    parse_duration_ms,
)

_TASK_ITEM_RE = re.compile(r"^(?:[-*]|>)\s+\[([ xX])\](?:[ \t](.*))?$")
_META_COMMENT_RE = re.compile(r"\s*<!--\s*(.*?)\s*-->\s*$")
_TRAILING_BLOCK_ID_RE = re.compile(r"(?:^|\s+)\^([A-Za-z0-9_-]+)\s*$")
_TRAILING_INLINE_FIELD_RE = re.compile(
    r"[\s,]*\[\s*([A-Za-z_][A-Za-z0-9_-]*)\s*::\s*([^\[\]]*?)\s*\]\s*$"
)
_TRAILING_BRACE_RE = re.compile(r"\s*\{\s*([A-Za-z_][A-Za-z0-9_-]*)\s+([^{}]+?)\s*\}\s*$")
_BRACE_TOKEN_RE = re.compile(r"\{\s*([A-Za-z_][A-Za-z0-9_-]*)\s+([^{}]+?)\s*\}")
_META_LINE_RE = re.compile(
    r"^(?:\{\s*[A-Za-z_][A-Za-z0-9_-]*\s+[^{}]+?\s*\}(?:\s+|$))+$"
)
_BLOCK_ID_VALID_RE = re.compile(r"^[A-Za-z0-9_-]+$")
_KV_LINE_RE = re.compile(r"^(?:-\s+)?([A-Za-z_][A-Za-z0-9_-]*):\s*(.*)$")

_KNOWN_META_KEYS = frozenset({
    "id",
    "at",
    "spent",
    "spend",
    "type",
    "cmd",
    "model",
    "tool",
    "session",
    "think",
    "tokens",
    "cost",
})
_CORE_META_KEYS = frozenset({"id", "at", "spent", "spend", "type", "cmd", "model", "tool"})


def _trim_prompt_text(text: str) -> str:
    """Trim leading/trailing whitespace from the prompt (first and last lines only)."""
    trimmed = text.strip()
    if not trimmed:
        return ""
    lines = trimmed.splitlines()
    lines[0] = lines[0].strip()
    lines[-1] = lines[-1].rstrip()
    return "\n".join(lines)


def _session_stamp(unix_ms: int | None) -> str:
    if unix_ms is None:
        return "undated"
    dt = datetime.fromtimestamp(unix_ms / 1000.0)
    return dt.strftime("%Y-%m-%d_%H-%M-%S")


def _derive_session_title(records: list[PromptRecord]) -> str | None:
    for rec in records:
        if rec.session_title and rec.session_title.strip():
            return rec.session_title.strip()
    for rec in records:
        trimmed = _trim_prompt_text(rec.text)
        first = trimmed.splitlines()[0].strip() if trimmed else ""
        if first:
            return first[:72] + ("..." if len(first) > 72 else "")
    return None


def _format_prompt_attrs(rec: PromptRecord, doc_tool: str | None = None) -> str:
    tokens: list[str] = []
    if rec.unix_ms is not None:
        tokens.append(f"[at:: {rec.formatted_time()}]")
    if rec.spend_ms is not None and rec.spend_ms >= 0:
        tokens.append(f"[spent:: {format_duration_ms(rec.spend_ms)}]")
    if rec.prompt_type:
        tokens.append(f"[type:: {rec.prompt_type}]")
    if rec.command_type is not None:
        tokens.append(f"[cmd:: {rec.command_type}]")
    if rec.model:
        tokens.append(f"[model:: {rec.model}]")
    if rec.tool and doc_tool and rec.tool != doc_tool:
        tokens.append(f"[tool:: {rec.tool}]")
    if rec.extras:
        for k, v in sorted(rec.extras.items()):
            if k not in _CORE_META_KEYS and v:
                tokens.append(f"[{k}:: {v}]")
    if rec.generation_uuid:
        if _BLOCK_ID_VALID_RE.match(rec.generation_uuid):
            tokens.append(f"^{rec.generation_uuid}")
        else:
            tokens.append(f"[id:: {rec.generation_uuid}]")
    return " ".join(tokens)


def _parse_prompt_meta_comment(comment_body: str) -> dict[str, str]:
    meta: dict[str, str] = {}
    for token in comment_body.strip().split():
        if ":" in token:
            k, v = token.split(":", 1)
            meta[k.strip().lower()] = v.strip()
    return meta


def _parse_meta_trailer_line(line: str) -> dict[str, str] | None:
    """Parse legacy indented metadata trailer line such as `{ id ... } { at ... } { spend ... }`."""
    s = line.strip()
    if not s:
        return None
    meta: dict[str, str] = {}
    cm = _META_COMMENT_RE.search(s)
    if cm:
        meta.update(_parse_prompt_meta_comment(cm.group(1)))
        s = s[: cm.start()].strip()
    if s:
        if not _META_LINE_RE.match(s):
            return None
        for m in _BRACE_TOKEN_RE.finditer(s):
            meta[m.group(1).lower()] = m.group(2).strip()
    if not meta or not any(k in _KNOWN_META_KEYS for k in meta):
        return None
    return meta


def format_session_markdown(doc: SessionDocument) -> str:
    lines: list[str] = []
    if doc.title:
        lines.append(f"## {doc.title}")
        lines.append("")

    if doc.metadata:
        for k, v in doc.metadata.items():
            if v:
                lines.append(f"{k}: {v}")
        lines.append("")

    doc_tool = doc.metadata.get("tool") or None

    for idx, rec in enumerate(doc.records):
        if idx > 0:
            lines.append("")
        mark = "x" if rec.done else " "
        trimmed = _trim_prompt_text(rec.text)
        prompt_lines = trimmed.splitlines() or [""]
        first_line = prompt_lines[0]
        attrs = _format_prompt_attrs(rec, doc_tool=doc_tool)
        if first_line and attrs:
            lines.append(f"- [{mark}] {first_line} {attrs}")
        elif first_line:
            lines.append(f"- [{mark}] {first_line}")
        elif attrs:
            lines.append(f"- [{mark}] {attrs}")
        else:
            lines.append(f"- [{mark}]")

        for cont in prompt_lines[1:]:
            if cont == "":
                lines.append("")
            elif cont.startswith(">"):
                lines.append(f"    \\{cont}")
            else:
                lines.append(f"    {cont}")

        if rec.response:
            lines.append("")
            for rline in rec.response.splitlines():
                if rline:
                    lines.append(f"    > {rline}")
                else:
                    lines.append("    >")

    return "\n".join(lines).rstrip() + "\n"


def parse_session_markdown(content: str) -> SessionDocument:
    raw_lines = content.splitlines()
    title: str | None = None
    metadata: dict[str, str] = {}
    records: list[PromptRecord] = []

    i = 0
    while i < len(raw_lines):
        line = raw_lines[i]
        stripped = line.strip()
        if not stripped:
            i += 1
            continue
        if _TASK_ITEM_RE.match(line):
            break
        if stripped.startswith("## "):
            if title is None:
                title = stripped[3:].strip()
            i += 1
            continue
        if stripped == "---":
            i += 1
            continue
        kv = _KV_LINE_RE.match(stripped)
        if kv:
            metadata[kv.group(1).lower()] = kv.group(2).strip()
            i += 1
            continue
        i += 1

    default_tool = metadata.get("tool", "cursor")
    default_ws = metadata.get("workspace") or None
    default_hash = metadata.get("workspace_hash") or None
    default_session = metadata.get("session") or None

    while i < len(raw_lines):
        line = raw_lines[i]
        m = _TASK_ITEM_RE.match(line)
        if not m:
            i += 1
            continue

        done = m.group(1).lower() == "x"
        header_rest = m.group(2) if m.group(2) is not None else ""

        item_meta: dict[str, str] = {}
        # Backward compatibility: legacy header-line `<!-- ... -->`
        cm = _META_COMMENT_RE.search(header_rest)
        if cm:
            item_meta.update(_parse_prompt_meta_comment(cm.group(1)))
            header_rest = header_rest[: cm.start()]

        # Standard form: trailing `^id` block ID on first line
        if "id" not in item_meta:
            idm = _TRAILING_BLOCK_ID_RE.search(header_rest)
            if idm:
                item_meta["id"] = idm.group(1)
                header_rest = header_rest[: idm.start()]

        # Standard form: trailing `[key:: value]` inline fields (and legacy `{ key value }`)
        while True:
            fm = _TRAILING_INLINE_FIELD_RE.search(header_rest)
            if fm:
                fkey = fm.group(1).lower()
                fval = fm.group(2).strip()
                if fval:
                    item_meta.setdefault(fkey, fval)
                header_rest = header_rest[: fm.start()]
                continue
            bm = _TRAILING_BRACE_RE.search(header_rest)
            if bm:
                bkey = bm.group(1).lower()
                if bkey in _KNOWN_META_KEYS:
                    item_meta.setdefault(bkey, bm.group(2).strip())
                    header_rest = header_rest[: bm.start()]
                    continue
            break

        header_rest = header_rest.strip()

        collected: list[tuple[str, str, list[str]]] = []
        pending_blanks: list[str] = []

        i += 1
        while i < len(raw_lines):
            nxt = raw_lines[i]
            if _TASK_ITEM_RE.match(nxt):
                break
            if nxt.strip() == "":
                pending_blanks.append("")
                i += 1
                continue
            if nxt.startswith("    ") or nxt.startswith("\t"):
                body = nxt[4:] if nxt.startswith("    ") else nxt[1:]
                if body.startswith(">"):
                    rtext = body[2:] if body.startswith("> ") else body[1:]
                    collected.append(("response", rtext, list(pending_blanks)))
                else:
                    collected.append(("body", body, list(pending_blanks)))
                pending_blanks.clear()
                i += 1
                continue
            break

        # Backward compatibility: legacy indented `{ id ... } { at ... } { spend ... }` trailer line
        if collected and collected[-1][0] == "body":
            trailer_meta = _parse_meta_trailer_line(collected[-1][1])
            if trailer_meta:
                item_meta.update(trailer_meta)
                collected.pop()

        prompt_lines = [header_rest] if header_rest else []
        response_lines: list[str] = []
        in_response = False
        for kind, text_part, blanks in collected:
            if kind == "response":
                if in_response:
                    response_lines.extend(blanks)
                in_response = True
                response_lines.append(text_part)
            else:
                if in_response:
                    response_lines.extend(blanks)
                    response_lines.append(text_part)
                else:
                    if prompt_lines:
                        prompt_lines.extend(blanks)
                    if text_part.startswith("\\>"):
                        text_part = text_part[1:]
                    prompt_lines.append(text_part)

        unix_ms = _parse_timestamp_ms(item_meta.get("at")) if "at" in item_meta else None
        raw_spent = item_meta.get("spent") or item_meta.get("spend")
        spend_ms = parse_duration_ms(raw_spent) if raw_spent else None

        cmd_type: int | None = None
        if "cmd" in item_meta:
            try:
                cmd_type = int(item_meta["cmd"])
            except ValueError:
                cmd_type = None

        extras = {
            k: v
            for k, v in item_meta.items()
            if k not in _CORE_META_KEYS and v
        }

        records.append(
            PromptRecord(
                text=_trim_prompt_text("\n".join(prompt_lines)),
                unix_ms=unix_ms,
                generation_uuid=item_meta.get("id") or None,
                prompt_type=item_meta.get("type") or None,
                command_type=cmd_type,
                workspace_path=default_ws,
                workspace_hash=default_hash,
                source="markdown",
                tool=item_meta.get("tool") or default_tool,
                session_id=default_session,
                session_title=title,
                response="\n".join(response_lines) if response_lines else None,
                done=done,
                spend_ms=spend_ms,
                model=item_meta.get("model") or None,
                extras=extras,
            )
        )

    return SessionDocument(title=title, metadata=metadata, records=records)


def _group_records_into_sessions(
    records: Iterable[PromptRecord],
    *,
    include_undated: bool = False,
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
                if cur_ms - prev_ms > SESSION_GAP_MS:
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


def _record_identity_keys(rec: PromptRecord) -> tuple[str | None, tuple[str, str]]:
    uuid_key = f"{rec.tool}:{rec.generation_uuid}" if rec.generation_uuid else None
    text_key = (rec.tool or "cursor", _trim_prompt_text(rec.text))
    return uuid_key, text_key


def export_prompts_to_markdown(
    records: Iterable[PromptRecord],
    target: Path,
    *,
    include_undated: bool = False,
) -> tuple[int, int, list[Path]]:
    rec_list = [r for r in records if include_undated or r.unix_ms is not None]
    single_file = target.suffix.lower() == ".md" or (target.exists() and target.is_file())

    if single_file:
        if target.parent and str(target.parent) not in ("", "."):
            target.parent.mkdir(parents=True, exist_ok=True)
        existing_doc = (
            parse_session_markdown(target.read_text(encoding="utf-8"))
            if target.is_file()
            else SessionDocument(title=None, metadata={}, records=[])
        )
        seen_uuids: set[str] = set()
        seen_texts: set[tuple[str, str]] = set()
        for ex in existing_doc.records:
            uk, tk = _record_identity_keys(ex)
            if uk:
                seen_uuids.add(uk)
            seen_texts.add(tk)

        inserted = 0
        skipped = 0
        for rec in rec_list:
            uk, tk = _record_identity_keys(rec)
            if (uk and uk in seen_uuids) or tk in seen_texts:
                skipped += 1
                continue
            existing_doc.records.append(rec)
            if uk:
                seen_uuids.add(uk)
            seen_texts.add(tk)
            inserted += 1

        if inserted > 0 or not target.exists():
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
            target.write_text(format_session_markdown(existing_doc), encoding="utf-8")
        return inserted, skipped, [target] if inserted > 0 else []

    target.mkdir(parents=True, exist_ok=True)

    existing_docs: dict[Path, SessionDocument] = {}
    seen_uuids = set()
    seen_texts = set()
    for md_file in sorted(target.glob("*.md")):
        try:
            doc = parse_session_markdown(md_file.read_text(encoding="utf-8"))
        except OSError:
            continue
        existing_docs[md_file] = doc
        for ex in doc.records:
            uk, tk = _record_identity_keys(ex)
            if uk:
                seen_uuids.add(uk)
            seen_texts.add(tk)

    sessions = _group_records_into_sessions(rec_list, include_undated=include_undated)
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

        sess_added = 0
        for rec in sess:
            uk, tk = _record_identity_keys(rec)
            if (uk and uk in seen_uuids) or tk in seen_texts:
                skipped += 1
                continue
            doc.records.append(rec)
            if uk:
                seen_uuids.add(uk)
            seen_texts.add(tk)
            inserted += 1
            sess_added += 1

        if sess_added > 0:
            if not doc.title:
                doc.title = _derive_session_title(doc.records)
            candidate.write_text(format_session_markdown(doc), encoding="utf-8")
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
