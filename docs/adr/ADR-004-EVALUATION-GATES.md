# ADR-004 — Evaluation Gates: Offline CI Gate + Online Production Monitoring

**Status:** Accepted  
**Date:** 2024-02  
**Deciders:** Platform Architecture

---

## Context

AI recommendation quality must be measurable and continuously monitored. The failure mode is
subtle: the model doesn't crash — it produces wrong recommendations confidently. Traditional
test suites don't catch this. We need both pre-merge gates and production monitoring.

---

## Decision

**Two-layer evaluation strategy:**

**Offline (CI gate — blocks merge):**
- Runs full LangGraph workflow against `evals/datasets/golden_cases.json` (50+ cases)
- Uses real pgvector test DB with seeded policy chunks; mocked external APIs
- Evaluators: `recommendation_accuracy ≥ 90%`, `rule_coverage = 100%` block merge
- Evaluators: `citation_precision ≥ 0.75`, `p95_latency ≤ 45s` are warnings only
- Results published to LangSmith project `ci-underwriting-evals`

**Online (production monitoring — continuous):**
- LangSmith monitors `prod-underwriting-agent` traces
- Alert if rolling 1-hour `recommendation_accuracy` (sampled) drops below 85%
- **Human override rate** as proxy accuracy metric: if underwriters override >20% of AI
  recommendations in a day, page the ML team
- Override rate is more reliable than golden dataset accuracy for detecting distribution drift

---

## Alternatives Considered

| Option | Description | Why Rejected |
|---|---|---|
| Offline only | Golden dataset CI gate, no production monitoring | Golden dataset drifts from real production distribution; misses silent model degradation |
| Online only | Monitor production, no CI gate | Ships regressions before they're caught; too slow for dev feedback |
| Shadow mode | Run new model in shadow, compare to production | Doubles LLM cost; adds latency; doesn't reduce the need for an offline gate |

---

## Consequences

**Positive:**
- Offline gate catches regressions before they reach production
- Human override rate is a direct signal from subject-matter experts
- LangSmith traces for every production run enable root-cause analysis on failures

**Negative:**
- Golden dataset requires ongoing curation to stay representative
- LLM-as-judge evaluators (`faithfulness`) introduce evaluation cost (~$0.50 per CI run)
- Human override rate is a lagging indicator — requires at least 1 day of data to be meaningful
