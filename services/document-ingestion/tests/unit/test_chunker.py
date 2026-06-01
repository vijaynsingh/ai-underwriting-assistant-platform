"""
Unit tests for the document chunker.

Validates that:
  - Output chunks are within the token budget
  - Section headings and page numbers are propagated correctly
  - Small fragments below MIN_CHUNK_TOKENS are discarded
  - chunk_index is monotonically increasing
  - Re-running on the same document produces identical output
"""

from __future__ import annotations

import pytest

from document_ingestion.chunker import (
    CHUNK_SIZE_TOKENS,
    MIN_CHUNK_TOKENS,
    PolicyChunk,
    chunk_document,
    count_tokens,
)
from document_ingestion.parsers.base import ParsedDocument, TextBlock
from document_ingestion.parsers.text import parse_text


def _make_doc(blocks: list[tuple]) -> ParsedDocument:
    """Helper: build a ParsedDocument from (text, heading, page) tuples."""
    return ParsedDocument(
        source_path="test.txt",
        title="Test Policy",
        content_type="txt",
        blocks=[
            TextBlock(text=t, section_heading=h, page_number=p)
            for t, h, p in blocks
        ],
    )


class TestChunkDocument:
    def test_empty_document_returns_no_chunks(self) -> None:
        doc = _make_doc([])
        assert chunk_document(doc) == []

    def test_whitespace_only_blocks_skipped(self) -> None:
        doc = _make_doc([("   \n  ", "§ 1", 1)])
        assert chunk_document(doc) == []

    def test_section_heading_propagated_to_all_chunks(self) -> None:
        long_text = "Coverage applies to all vehicles listed. " * 50  # >400 tokens
        doc = _make_doc([(long_text, "§ 3.2 Liability Limits", 12)])
        chunks = chunk_document(doc)
        assert len(chunks) >= 2  # must split
        for c in chunks:
            assert c.section_heading == "§ 3.2 Liability Limits"

    def test_page_number_propagated_to_all_chunks(self) -> None:
        long_text = "Policy language repeated for testing purposes. " * 50
        doc = _make_doc([(long_text, "§ 4", 7)])
        chunks = chunk_document(doc)
        for c in chunks:
            assert c.page_number == 7

    def test_chunk_indices_are_sequential(self) -> None:
        text1 = "First block content. " * 30
        text2 = "Second block content. " * 30
        doc = _make_doc([(text1, "§ 1", 1), (text2, "§ 2", 2)])
        chunks = chunk_document(doc)
        indices = [c.chunk_index for c in chunks]
        assert indices == list(range(len(chunks)))

    def test_chunk_indices_continue_across_blocks(self) -> None:
        text = "Sentence. " * 30
        doc = _make_doc([(text, "§ A", 1), (text, "§ B", 2)])
        chunks = chunk_document(doc)
        first_block_max = max(c.chunk_index for c in chunks if c.section_heading == "§ A")
        second_block_min = min(c.chunk_index for c in chunks if c.section_heading == "§ B")
        assert second_block_min > first_block_max

    def test_minimum_chunk_size_filter(self) -> None:
        tiny = "Short."
        doc = _make_doc([(tiny, "§ 1", 1)])
        chunks = chunk_document(doc)
        # "Short." is well below 50 tokens, should be filtered out
        assert len(chunks) == 0

    def test_chunk_token_count_within_budget(self) -> None:
        long_text = (
            "The insured shall be entitled to coverage under this policy "
            "for any covered loss that occurs during the policy period. " * 20
        )
        doc = _make_doc([(long_text, "§ 5", 3)])
        chunks = chunk_document(doc)
        assert len(chunks) > 0
        for c in chunks:
            assert c.token_count >= MIN_CHUNK_TOKENS
            # Allow small overshoot from the splitter (max ~10%)
            assert c.token_count <= CHUNK_SIZE_TOKENS + 50

    def test_deterministic_output(self, sample_policy_path: str) -> None:
        from document_ingestion.parsers.text import parse_text
        doc = parse_text(sample_policy_path)
        chunks1 = chunk_document(doc)
        chunks2 = chunk_document(doc)
        assert len(chunks1) == len(chunks2)
        for c1, c2 in zip(chunks1, chunks2):
            assert c1.content == c2.content
            assert c1.section_heading == c2.section_heading

    def test_none_heading_preserved(self) -> None:
        text = "Paragraph without a heading. " * 30
        doc = _make_doc([(text, None, None)])
        chunks = chunk_document(doc)
        if chunks:
            assert chunks[0].section_heading is None
            assert chunks[0].page_number is None

    def test_real_fixture_produces_multiple_chunks(self, sample_policy_path: str) -> None:
        from document_ingestion.parsers.text import parse_text
        doc = parse_text(sample_policy_path)
        chunks = chunk_document(doc)
        assert len(chunks) >= 3, f"Expected ≥3 chunks, got {len(chunks)}"


class TestCountTokens:
    def test_empty_string(self) -> None:
        assert count_tokens("") == 0

    def test_short_sentence(self) -> None:
        n = count_tokens("The quick brown fox jumps over the lazy dog.")
        assert 8 <= n <= 12

    def test_longer_text(self) -> None:
        text = "Coverage applies to all vehicles. " * 100
        n = count_tokens(text)
        assert n > 400
