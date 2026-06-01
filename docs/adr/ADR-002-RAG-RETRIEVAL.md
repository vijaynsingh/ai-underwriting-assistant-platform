# ADR-002 — RAG Retrieval: Hybrid Search with RRF over Pure Vector Search

**Status:** Accepted  
**Date:** 2024-01  
**Deciders:** Platform Architecture

---

## Context

Insurance policy documents require retrieval that works for two distinct query types:
1. **Semantic:** "What are the exclusions for pre-existing cardiovascular conditions?"
2. **Lexical:** "§4.2 Table Rating Schedule" (exact section reference)

Pure vector search handles semantic queries well but misses exact terminology and section codes.
Pure keyword search handles exact terms but fails on paraphrase queries.

---

## Decision

Use **hybrid search with Reciprocal Rank Fusion (RRF)**:
- **Semantic leg:** pgvector cosine similarity ANN — top-20 results
- **Keyword leg:** PostgreSQL `tsvector` / `ts_rank_cd` full-text search — top-20 results
- **Fusion:** RRF with k=60 applied in Python over merged lists
- **Final:** Top-8 chunks passed to LLM synthesis

Pre-filter applied before both legs: `line_of_business = :lob AND is_active = TRUE`.

---

## Alternatives Considered

| Option | Description | Why Rejected |
|---|---|---|
| Pure pgvector ANN | Cosine similarity only | Misses exact policy section codes; ~18% precision gap on benchmark |
| Pure tsvector FTS | Keyword matching only | Misses paraphrase queries; ~31% precision gap on benchmark |
| Score normalization fusion | Normalize and sum similarity scores | Scores from cosine distance and `ts_rank_cd` are on incompatible scales; normalization requires knowing score distribution at query time |
| Semantic chunker | Variable-length chunks | Unpredictable token counts; harder to budget LLM context window |

---

## Consequences

**Positive:**
- +18% precision@8 improvement over pure vector search on internal benchmark
- RRF is rank-based — robust to scale differences between similarity metrics
- pgvector HNSW index with pre-filter keeps ANN latency under 50ms at 200K chunks

**Negative:**
- Two database queries per retrieval instead of one
- RRF fusion adds a Python round-trip between the two query results
- HNSW index requires periodic maintenance as corpus grows
