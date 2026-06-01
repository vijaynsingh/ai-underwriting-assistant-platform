"""
Plain-text and Markdown parser.

Section headings are detected from Markdown ATX headings (##, ###) and
from lines that look like policy section markers (§ 1., SECTION 1, etc.).
Blocks are split on heading boundaries so each block's section_heading
is accurate and can be propagated to all chunks derived from it.
"""

from __future__ import annotations

import re

from document_ingestion.parsers.base import (
    ParsedDocument,
    TextBlock,
    file_checksum,
    file_size,
)

# Heading patterns (tried in order of specificity)
_HEADING_PATTERNS = [
    re.compile(r"^#{1,4}\s+(.+)$"),                     # Markdown ## Heading
    re.compile(r"^(§\s*[\d.]+[^.\n]{0,60})$"),          # § 3.2 Liability Limits
    re.compile(r"^(SECTION\s+[\dIVX]+[^\n]{0,60})$", re.IGNORECASE),
    re.compile(r"^(ARTICLE\s+[\dIVX]+[^\n]{0,60})$", re.IGNORECASE),
    re.compile(r"^([A-Z][A-Z\s]{4,50})$"),              # ALL CAPS short lines
]


def _is_heading(line: str) -> str | None:
    """Returns the heading text if the line is a heading, else None."""
    stripped = line.strip()
    if not stripped or len(stripped) > 120:
        return None
    for pattern in _HEADING_PATTERNS:
        m = pattern.match(stripped)
        if m:
            return m.group(1).strip()
    return None


def parse_text(path: str) -> ParsedDocument:
    with open(path, encoding="utf-8", errors="replace") as f:
        raw = f.read()

    lines = raw.splitlines()
    blocks: list[TextBlock] = []
    current_heading: str | None = None
    current_lines: list[str] = []

    def _flush() -> None:
        text = "\n".join(current_lines).strip()
        if text:
            blocks.append(TextBlock(text=text, section_heading=current_heading))
        current_lines.clear()

    for line in lines:
        heading = _is_heading(line)
        if heading:
            _flush()
            current_heading = heading
        else:
            current_lines.append(line)

    _flush()

    title = _infer_title(raw, path)

    return ParsedDocument(
        source_path=path,
        title=title,
        content_type="txt",
        blocks=blocks,
        file_size_bytes=file_size(path),
        checksum=file_checksum(path),
    )


def _infer_title(raw: str, path: str) -> str:
    """Use the first non-empty heading line, or fall back to filename."""
    for line in raw.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        heading = _is_heading(stripped)
        if heading:
            return heading
    import os
    return os.path.splitext(os.path.basename(path))[0].replace("_", " ").title()
