"""
Shared data types for all document parsers.

ParsedDocument is the common output contract. Every parser converts its
format-specific representation into this structure before chunking begins.
"""

from __future__ import annotations

import hashlib
import os
from dataclasses import dataclass, field
from typing import Protocol


@dataclass
class TextBlock:
    """
    A contiguous block of text extracted from a single logical section.

    section_heading is propagated to all chunks derived from this block,
    enabling citation strings to reference the correct policy section.
    page_number is the 1-based PDF page or None for formats without pages.
    """

    text: str
    page_number: int | None = None
    section_heading: str | None = None


@dataclass
class ParsedDocument:
    """Normalised output of any document parser."""

    source_path: str
    title: str
    content_type: str      # 'pdf' | 'docx' | 'txt'
    blocks: list[TextBlock] = field(default_factory=list)
    file_size_bytes: int = 0
    checksum: str = ""     # SHA-256 hex of raw file bytes

    @property
    def full_text(self) -> str:
        """Concatenate all block texts for display or debugging."""
        return "\n\n".join(b.text for b in self.blocks if b.text.strip())


class DocumentParser(Protocol):
    """Interface every parser must satisfy."""

    def parse(self, path: str) -> ParsedDocument:
        ...


def file_checksum(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def file_size(path: str) -> int:
    return os.path.getsize(path)
