"""
PDF parser using pdfplumber.

Strategy:
  - Extract text page by page, preserving page numbers.
  - Detect section headings from lines matching heading patterns.
  - Group lines into TextBlocks on heading boundaries.

pdfplumber was chosen over PyMuPDF (more permissive license) and pypdf
(pdfplumber preserves layout better on dense policy documents with tables).
"""

from __future__ import annotations

import re
from pathlib import Path

import pdfplumber

from document_ingestion.parsers.base import (
    ParsedDocument,
    TextBlock,
    file_checksum,
    file_size,
)

_HEADING_RE = re.compile(
    r"^(?:§\s*[\d.]+|#{1,4}\s+|SECTION\s+[\dIVX]+|ARTICLE\s+[\dIVX]+)",
    re.IGNORECASE,
)
_SHORT_CAPS_RE = re.compile(r"^[A-Z][A-Z\s\-]{4,60}$")


def _is_heading_line(line: str) -> bool:
    stripped = line.strip()
    if not stripped or len(stripped) > 120:
        return False
    return bool(_HEADING_RE.match(stripped)) or bool(_SHORT_CAPS_RE.match(stripped))


def parse_pdf(path: str) -> ParsedDocument:
    blocks: list[TextBlock] = []
    current_heading: str | None = None
    current_lines: list[str] = []
    current_page: int | None = None

    def _flush(page: int | None) -> None:
        text = "\n".join(current_lines).strip()
        if text:
            blocks.append(
                TextBlock(text=text, page_number=page, section_heading=current_heading)
            )
        current_lines.clear()

    with pdfplumber.open(path) as pdf:
        for page_obj in pdf.pages:
            page_num = page_obj.page_number  # 1-based
            page_text = page_obj.extract_text() or ""

            for line in page_text.splitlines():
                if _is_heading_line(line):
                    _flush(current_page)
                    current_heading = line.strip()
                    current_page = page_num
                else:
                    if not current_lines:
                        current_page = page_num
                    current_lines.append(line)

    _flush(current_page)

    title = _infer_title_from_blocks(blocks, path)

    return ParsedDocument(
        source_path=path,
        title=title,
        content_type="pdf",
        blocks=blocks,
        file_size_bytes=file_size(path),
        checksum=file_checksum(path),
    )


def _infer_title_from_blocks(blocks: list[TextBlock], path: str) -> str:
    for block in blocks:
        if block.section_heading:
            return block.section_heading
    return Path(path).stem.replace("_", " ").title()
