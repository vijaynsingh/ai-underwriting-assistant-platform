"""
DOCX parser using python-docx.

Word heading styles (Heading 1–4) are used as natural section boundaries.
Each heading starts a new TextBlock; all body paragraphs until the next
heading are collected into that block.

python-docx is pure-Python and does not require LibreOffice or COM. It
handles the most common policy document format (Word .docx) without adding
a heavy system dependency to the container.
"""

from __future__ import annotations

from pathlib import Path

import docx

from document_ingestion.parsers.base import (
    ParsedDocument,
    TextBlock,
    file_checksum,
    file_size,
)

_HEADING_STYLES = {"Heading 1", "Heading 2", "Heading 3", "Heading 4", "Title"}


def parse_docx(path: str) -> ParsedDocument:
    doc = docx.Document(path)
    blocks: list[TextBlock] = []
    current_heading: str | None = None
    current_paragraphs: list[str] = []

    def _flush() -> None:
        text = "\n".join(p for p in current_paragraphs if p.strip()).strip()
        if text:
            blocks.append(TextBlock(text=text, section_heading=current_heading))
        current_paragraphs.clear()

    for para in doc.paragraphs:
        if para.style.name in _HEADING_STYLES or para.style.name.startswith("Heading"):
            _flush()
            current_heading = para.text.strip() or current_heading
        else:
            if para.text.strip():
                current_paragraphs.append(para.text)

    _flush()

    title = _infer_title(doc, path)

    return ParsedDocument(
        source_path=path,
        title=title,
        content_type="docx",
        blocks=blocks,
        file_size_bytes=file_size(path),
        checksum=file_checksum(path),
    )


def _infer_title(doc: docx.Document, path: str) -> str:  # type: ignore[name-defined]
    for para in doc.paragraphs:
        if para.style.name in ("Title", "Heading 1") and para.text.strip():
            return para.text.strip()
    return Path(path).stem.replace("_", " ").title()
