"""
Parser factory: selects the correct parser based on file extension.
"""

from __future__ import annotations

from pathlib import Path

from document_ingestion.parsers.base import DocumentParser, ParsedDocument


def get_parser(path: str) -> DocumentParser:
    """Returns a callable parser for the given file path."""
    suffix = Path(path).suffix.lower()
    if suffix == ".pdf":
        from document_ingestion.parsers.pdf import parse_pdf
        return _wrap(parse_pdf)
    if suffix in (".docx",):
        from document_ingestion.parsers.docx import parse_docx
        return _wrap(parse_docx)
    if suffix in (".txt", ".md", ".text", ".markdown", ""):
        from document_ingestion.parsers.text import parse_text
        return _wrap(parse_text)
    raise ValueError(f"Unsupported document type: {suffix!r}")


class _wrap:
    """Thin wrapper so a plain function satisfies the DocumentParser Protocol."""

    def __init__(self, fn):  # type: ignore[no-untyped-def]
        self._fn = fn

    def parse(self, path: str) -> ParsedDocument:
        return self._fn(path)
