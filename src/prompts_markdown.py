#!/usr/bin/env python3
# Copyright (C) 2026 Lenik <prompts@bodz.net>
# SPDX-License-Identifier: AGPL-3.0-or-later

from __future__ import annotations

import re

from prompts_commons import (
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


def _format_task_item(rec: PromptRecord, doc_tool: str | None = None) -> str:
    lines: list[str] = []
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

    return "\n".join(lines)


def format_session_markdown(doc: SessionDocument, *, yaml_frontmatter: bool = False) -> str:
    lines: list[str] = []
    if yaml_frontmatter and doc.metadata:
        lines.append("---")
        for k, v in doc.metadata.items():
            if v:
                lines.append(f"{k}: {v}")
        lines.append("---")
        lines.append("")
        if doc.title:
            lines.append(f"## {doc.title}")
            lines.append("")
    else:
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
        lines.append(_format_task_item(rec, doc_tool=doc_tool))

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
