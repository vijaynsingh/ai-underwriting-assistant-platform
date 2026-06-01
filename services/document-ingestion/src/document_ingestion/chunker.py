"""
Insurance-policy-aware document chunker.

Chunking strategy (per CLAUDE.md):
  - RecursiveCharacterTextSplitter with insurance-document separators
  - 400-token chunks, 50-token overlap, measured with tiktoken cl100k_base
  - Minimum chunk: 50 tokens (fragments below this are discarded)
  - Section headings and page numbers from the source TextBlock are
    propagated to every chunk derived from that block

Why RecursiveCharacterTextSplitter over semantic chunking:
  Semantic chunkers produce variable-length chunks that are hard to budget
  in the LLM context window. Fixed-size chunks with heading-aware separators
  give predictable sizes (~400 tokens × 8 chunks = ~3 200 tokens retrieved)
  while still preserving section structure at low cost.

Why 400 tokens:
  Insurance clauses reference each other densely. At 512+ tokens you embed
  too much context per chunk, reducing ANN precision. At 256 tokens you
  fragment individual clauses. 400 is the empirically validated sweet spot
  for legal/regulatory prose.
"""

from __future__ import annotations

from dataclasses import dataclass

import tiktoken
from langchain_text_splitters import RecursiveCharacterTextSplitter

from document_ingestion.parsers.base import ParsedDocument, TextBlock

# ── Constants (matches CLAUDE.md) ────────────────────────────────────────────

INSURANCE_SEPARATORS = ["\n## ", "\n### ", "\n§", "\n\n", "\n", ". ", " "]
CHUNK_SIZE_TOKENS = 400
CHUNK_OVERLAP_TOKENS = 50
MIN_CHUNK_TOKENS = 50
TIKTOKEN_ENCODING = "cl100k_base"

_tokenizer = tiktoken.get_encoding(TIKTOKEN_ENCODING)


@dataclass
class PolicyChunk:
    content: str
    chunk_index: int
    section_heading: str | None
    page_number: int | None
    token_count: int


def chunk_document(parsed: ParsedDocument) -> list[PolicyChunk]:
    """
    Split a ParsedDocument into PolicyChunks.

    Each block in the ParsedDocument is split independently so that
    section_heading and page_number metadata from the block are preserved
    on every chunk derived from it.
    """
    splitter = RecursiveCharacterTextSplitter.from_tiktoken_encoder(
        encoding_name=TIKTOKEN_ENCODING,
        separators=INSURANCE_SEPARATORS,
        chunk_size=CHUNK_SIZE_TOKENS,
        chunk_overlap=CHUNK_OVERLAP_TOKENS,
    )

    all_chunks: list[PolicyChunk] = []
    chunk_index = 0

    for block in parsed.blocks:
        if not block.text.strip():
            continue
        for raw_text in splitter.split_text(block.text):
            token_count = len(_tokenizer.encode(raw_text))
            if token_count < MIN_CHUNK_TOKENS:
                continue
            all_chunks.append(
                PolicyChunk(
                    content=raw_text,
                    chunk_index=chunk_index,
                    section_heading=block.section_heading,
                    page_number=block.page_number,
                    token_count=token_count,
                )
            )
            chunk_index += 1

    return all_chunks


def count_tokens(text: str) -> int:
    """Public helper used by tests and the pipeline for token accounting."""
    return len(_tokenizer.encode(text))
