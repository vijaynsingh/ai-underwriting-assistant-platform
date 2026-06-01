# Research Decisions — AI Underwriting Assistant Platform

This document records the technical uncertainties explored, experiments performed, alternatives
evaluated, and decisions made while building this platform. It is intended to be read alongside
the Architecture Decision Records in `docs/adr/`.

---

## Project Goals

Build a production-grade AI platform that automates the retrieval, risk scoring, and rules
validation steps of individual life insurance underwriting — reducing average assessment time
from 45–90 minutes to under 10 minutes while maintaining decision consistency across
underwriters.

The system must be:

- **Auditable** — every decision must be explainable with citations to source policy documents
- **Safe** — OFAC screening and hard compliance rules must be non-degradable
- **Measurable** — model accuracy must be continuously evaluated against human decisions
- **Cloud-native** — deployable on both AWS EKS and Azure AKS without code changes

---

## Technical Uncertainties at Project Start

1. Can an LLM reliably synthesize underwriting decisions grounded in policy documents without hallucinating?
2. Which orchestration pattern (free-form agent vs deterministic graph) produces more consistent output in a regulated environment?
3. Can hybrid search (semantic + keyword fusion) outperform pure vector search on insurance policy retrieval?
4. How do we ensure LLM citations are accurate rather than hallucinated?
5. What is the right abstraction for human-in-the-loop review — blocking interrupt or out-of-band DB?
6. How do we measure AI recommendation quality continuously in production?

---

## Experiments Performed

### 1. Agent Orchestration: Free-Form vs Graph-Structured

**Uncertainty:** Would a ReAct-style free-form agent (LangChain AgentExecutor) work for this workflow?

**Experiment:** Prototyped both patterns on a 20-case sample.

**Findings:**
- Free-form agent was non-deterministic: same input produced different tool call sequences across runs
- Difficult to test in isolation — testing the risk_scorer step required running the entire agent
- No clear mechanism to enforce OFAC as a hard stop before any scoring
- LangGraph enforced ordering and made each node independently testable

**Decision:** LangGraph with typed state and explicit conditional edges.

---

### 2. RAG Chunk Size

**Uncertainty:** What chunk size produces the best retrieval precision on insurance policy documents?

**Experiment:** Evaluated chunk sizes 128, 256, 400, 512 tokens on 15 retrieval queries drawn
from real underwriting decisions. Used precision@8 as the metric (did the top 8 chunks contain
the relevant clause?).

**Findings:**
- 128 tokens fragmented individual clauses; frequently split a rule from its exception
- 256 tokens was acceptable but split multi-sentence coverage definitions
- 400 tokens preserved most clause boundaries while keeping individual chunks focused
- 512 tokens often embedded too much context (two adjacent clauses), reducing cosine distance
  separation between relevant and irrelevant chunks

**Decision:** 400 tokens with 50-token overlap and section-heading-aware separators.

---

### 3. Embedding Model Selection

**Uncertainty:** Which embedding model performs best on insurance regulatory text?

**Experiment:** Evaluated `text-embedding-3-small` (1536 dims), `text-embedding-3-large` (3072 dims),
and `Cohere embed-english-v3` on the same retrieval benchmark.

**Findings:**
- `text-embedding-3-large` showed ~4% improvement in precision@8 over `text-embedding-3-small`
- The improvement did not justify 2× storage cost and ~30% slower HNSW queries at 200K chunks
- Cohere was comparable to `3-small` in quality but introduced a second vendor dependency
  (additional DPA and API key rotation scope in a regulated environment)

**Decision:** `text-embedding-3-small` (1536 dims). Revisit `text-embedding-3-large` if
precision deficits appear in production eval.

---

### 4. Hybrid Search vs Pure Vector Search

**Uncertainty:** Does adding keyword search (BM25/tsvector) improve retrieval over pure cosine similarity?

**Experiment:** Compared three retrieval configurations on 25 underwriting queries:
1. Pure pgvector cosine ANN (top-8)
2. Pure PostgreSQL tsvector full-text (top-8)
3. Hybrid with RRF fusion (top-8 from 20+20)

**Findings:**
- Pure vector search missed queries with specific policy section codes (e.g., "§4.2 table rating schedule") — the exact terms weren't well-represented in embedding space
- Pure keyword search missed paraphrase queries (e.g., "elevated liver enzymes" when the policy said "hepatic function abnormality")
- Hybrid with RRF outperformed both single modes: +18% precision@8 over pure vector, +31% over pure keyword

**Decision:** Hybrid search with RRF (k=60). Pre-filter by `line_of_business` and `is_active`
applied before ANN search to reduce candidate space.

---

### 5. Citation Design: LLM-Generated vs Formatter-Resolved

**Uncertainty:** Should the LLM generate citation strings, or should citations be resolved from chunk IDs in post-processing?

**Experiment:** Tested both approaches on 30 cases.

**Findings:**
- LLM-generated citations had a ~23% hallucination rate: invented section numbers, wrong effective dates, blended two documents' metadata
- Chunk-ID resolution (LLM outputs chunk IDs; formatter queries DB for metadata) had 0% hallucination rate by construction
- The chunk-ID approach required careful prompt engineering to get the model to reliably output the correct IDs

**Decision:** LLM outputs chunk IDs; `output_formatter` node resolves them to full citation strings by querying `policy_chunks`. The LLM never generates citation strings.

---

### 6. Human Review Trigger Design

**Uncertainty:** Should human-in-the-loop use LangGraph's `interrupt()` mechanism or a DB-write + out-of-band approach?

**Experiment:** Prototyped both.

**Findings:**
- LangGraph interrupt/resume requires a persistent checkpoint store (AsyncRedisSaver); with MemorySaver, state is lost on pod restart
- Interrupt/resume creates a long-lived pending workflow execution that must be managed for scale
- DB-write pattern: workflow terminates immediately, status written to PostgreSQL, reviewer acts via a separate API endpoint — simpler, horizontally scalable, and survives pod restarts
- The DB-write pattern defers complexity: Phase 4 can add interrupt/resume with AsyncRedisSaver without changing the API contract

**Decision:** DB-write pattern (Phase 3). `human_review_wait` node writes `pending_human_review` to PostgreSQL and the graph terminates. Reviewer decisions accepted via `POST /v1/applications/{id}/review` out-of-band.

**Future:** Replace with `interrupt()` + `Command(resume=)` + `AsyncRedisSaver` in Phase 4.

---

### 7. Queue Architecture: Sync vs Async

**Uncertainty:** Should the underwriting API process applications synchronously (blocking) or via a task queue?

**Experiment:** Load tested a synchronous prototype.

**Findings:**
- LLM synthesis latency ranged from 8–45 seconds per application
- Under concurrent load (10 simultaneous requests), the sync API was blocked waiting for LLM
- A single LLM timeout (30s) blocked the entire thread pool
- Queue-based: API returns 202 immediately, agent worker processes asynchronously; client polls or subscribes for completion

**Decision:** Redis task queue (RPUSH/BLPOP). API returns 202 with `run_id`; client polls `GET /v1/runs/{run_id}` for status. Worker processes independently and updates PostgreSQL.

---

### 8. Evaluation Strategy: Offline vs Online

**Uncertainty:** How do we know if the AI is making good underwriting decisions in production?

**Experiment:** Evaluated two approaches:

1. **Pure offline**: Run golden dataset before every merge, block on accuracy gate
2. **Online only**: Monitor production traces for anomalies

**Findings:**
- Offline alone: catches regressions before they ship, but golden dataset can drift from production distribution
- Online alone: catches real failures but only after they affect real applications
- Combined: offline gate catches regressions; online monitoring catches distribution drift

**Decision:** Both layers. Offline eval (`recommendation_accuracy ≥ 90%`, `rule_coverage = 100%`) blocks merges. Online monitoring tracks human override rate as a proxy for accuracy.

---

## Key Lessons Learned

1. **Typed state makes LangGraph workflows dramatically easier to test.** Each node can be tested with a synthetic `UnderwritingState` dict — no mocking required.

2. **OFAC must be a hard stop, not a degraded mode.** In a regulated environment, the compliance team expects that a sanctions hit always produces a declined recommendation, never a partial score.

3. **Citation accuracy requires removing the LLM from the citation loop entirely.** Even capable models hallucinate metadata when generating formatted citation strings.

4. **Hybrid search earns its complexity.** The 18% precision improvement justified the added infrastructure. Insurance documents have both exact terminology and conceptual queries.

5. **Queue-based processing is not optional at LLM latencies.** Any synchronous implementation will fail under real load.

6. **Human override rate is a better accuracy signal than golden dataset accuracy alone.** Underwriters are the ground truth — when they consistently disagree with the AI, something has drifted.

---

## Future Improvements

- **Phase 4:** Replace `MemorySaver` with `AsyncRedisSaver`; implement LangGraph `interrupt()` in `human_review_wait` for true async resume
- **Document parser upgrade:** Add Unstructured.io for structured table extraction from PDFs (currently deferred — adds ops complexity without clear gain on prose-heavy policies)
- **Semantic chunker evaluation:** Re-evaluate `SemanticChunker` as corpus grows beyond 500K chunks
- **`text-embedding-3-large` upgrade path:** Document threshold at which quality gap justifies storage cost
- **Multi-modal ingestion:** Support scanned PDFs via OCR pipeline (Textract on AWS / Document Intelligence on Azure)
