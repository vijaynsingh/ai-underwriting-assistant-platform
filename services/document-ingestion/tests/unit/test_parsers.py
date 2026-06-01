"""
Unit tests for document parsers.

These tests exercise the parsing logic against static fixture files and
programmatically created in-memory documents. No database required.
"""

from __future__ import annotations

import os
import tempfile

import pytest

from document_ingestion.parsers.base import ParsedDocument, TextBlock
from document_ingestion.parsers.factory import get_parser
from document_ingestion.parsers.text import parse_text


# ── Text parser ───────────────────────────────────────────────────────────────


class TestTextParser:
    def test_parses_fixture_file(self, sample_policy_path: str) -> None:
        doc = parse_text(sample_policy_path)
        assert isinstance(doc, ParsedDocument)
        assert doc.content_type == "txt"
        assert len(doc.blocks) > 0
        assert doc.file_size_bytes > 0
        assert len(doc.checksum) == 64  # SHA-256 hex

    def test_extracts_section_headings(self, sample_policy_path: str) -> None:
        doc = parse_text(sample_policy_path)
        headings = [b.section_heading for b in doc.blocks if b.section_heading]
        assert len(headings) > 0, "Expected at least one section heading"
        # The fixture has § 1., § 2., § 3. headings
        heading_texts = " ".join(headings)
        assert "§" in heading_texts or "Definitions" in heading_texts

    def test_full_text_concatenation(self, sample_policy_path: str) -> None:
        doc = parse_text(sample_policy_path)
        full = doc.full_text
        assert "Death Benefit" in full
        assert "Face Amount" in full

    def test_title_inferred_from_first_heading(self, sample_policy_path: str) -> None:
        doc = parse_text(sample_policy_path)
        assert doc.title  # must not be empty string

    def test_checksum_is_deterministic(self, sample_policy_path: str) -> None:
        doc1 = parse_text(sample_policy_path)
        doc2 = parse_text(sample_policy_path)
        assert doc1.checksum == doc2.checksum

    def test_plain_text_no_headings(self, tmp_path) -> None:
        p = tmp_path / "plain.txt"
        p.write_text("This is a plain text document without any headings.\nSecond line.")
        doc = parse_text(str(p))
        assert len(doc.blocks) == 1
        assert "plain text" in doc.blocks[0].text

    def test_markdown_headings(self, tmp_path) -> None:
        content = "## Coverage Section\n\nThis covers liability.\n\n## Exclusions\n\nNot covered."
        p = tmp_path / "policy.md"
        p.write_text(content)
        doc = parse_text(str(p))
        headings = [b.section_heading for b in doc.blocks if b.section_heading]
        assert "Coverage Section" in headings
        assert "Exclusions" in headings

    def test_section_symbol_headings(self, tmp_path) -> None:
        content = "§ 1. Definitions\n\nDefined terms here.\n\n§ 2. Coverage\n\nCoverage terms."
        p = tmp_path / "policy.txt"
        p.write_text(content)
        doc = parse_text(str(p))
        headings = [b.section_heading for b in doc.blocks if b.section_heading]
        assert any("1" in h or "Definitions" in h for h in headings)


# ── Factory ───────────────────────────────────────────────────────────────────


class TestParserFactory:
    def test_returns_text_parser_for_txt(self, tmp_path) -> None:
        p = tmp_path / "doc.txt"
        p.write_text("content")
        parser = get_parser(str(p))
        result = parser.parse(str(p))
        assert result.content_type == "txt"

    def test_returns_text_parser_for_md(self, tmp_path) -> None:
        p = tmp_path / "doc.md"
        p.write_text("## Heading\n\nContent")
        parser = get_parser(str(p))
        result = parser.parse(str(p))
        assert result.content_type == "txt"

    def test_raises_for_unsupported_extension(self) -> None:
        with pytest.raises(ValueError, match="Unsupported document type"):
            get_parser("some_file.xyz")

    def test_raises_for_excel(self) -> None:
        with pytest.raises(ValueError):
            get_parser("data.xlsx")

    def test_pdf_extension_routes_to_pdf_parser(self) -> None:
        # We just verify it doesn't raise ValueError for .pdf extension
        # (actual parse would require a real PDF file)
        parser = get_parser("some_file.pdf")
        assert parser is not None

    def test_docx_extension_routes_to_docx_parser(self) -> None:
        parser = get_parser("some_file.docx")
        assert parser is not None


# ── ParsedDocument ────────────────────────────────────────────────────────────


class TestParsedDocument:
    def test_full_text_skips_empty_blocks(self) -> None:
        doc = ParsedDocument(
            source_path="test.txt",
            title="Test",
            content_type="txt",
            blocks=[
                TextBlock(text="First block"),
                TextBlock(text="   "),
                TextBlock(text="Third block"),
            ],
        )
        full = doc.full_text
        assert "First block" in full
        assert "Third block" in full
        assert full.count("\n\n") == 1  # only one separator (between non-empty blocks)

    def test_full_text_empty_document(self) -> None:
        doc = ParsedDocument(source_path="x.txt", title="X", content_type="txt")
        assert doc.full_text == ""
