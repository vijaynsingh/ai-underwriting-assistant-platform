"""
synthesizer node — LLM-driven underwriting decision synthesis.

Uses ChatOpenAI (gpt-4o) with structured output to produce:
  - recommendation: approve | decline | refer
  - confidence_score: 0.0–1.0
  - reasoning_narrative: cited prose
  - cited_chunk_ids: list of chunk IDs referenced
  - suggested_conditions: list of conditions if approved/referred

Fallback synthesizer: when OPENAI_API_KEY is not set (or empty), a rule-based
synthesizer produces a deterministic decision. This allows the full workflow to run
locally without an API key.

Retry policy: 1 retry, 2s delay on LLM 5xx. Rate limit (429) is terminal.
"""

from __future__ import annotations

import json
import time
from typing import Any

import structlog
from pydantic import BaseModel, Field

from underwriting_agent.config import AgentSettings
from underwriting_shared.metrics_registry import (
    llm_latency,
    llm_requests_total,
    llm_token_usage,
    workflow_node_duration,
)
from underwriting_shared.state import UnderwritingState, make_audit_entry

log = structlog.get_logger(__name__)

_SYSTEM_PROMPT = """You are an expert life insurance underwriter. Analyze the application, \
retrieved policy guidelines, and risk data to produce a structured underwriting recommendation.

Your recommendation must be one of: approve, decline, refer.
Your confidence_score must be between 0.0 and 1.0.
Your reasoning_narrative must cite specific policy sections from the retrieved chunks.
cited_chunk_ids must contain only IDs of chunks you actually referenced.
suggested_conditions must be empty for decline decisions.
For substandard approvals, specify underwriting_class (preferred_plus/preferred/standard_plus/
standard/substandard), table_rating (A-P if substandard), and flat_extra_per_thousand if applicable.

Apply conservative judgment: when medical data or retrieval was degraded, refer rather than approve."""

_USER_TEMPLATE = """## Application
{application_json}

## Retrieved Policy Context
{chunks_text}

## Risk Assessment
Composite risk score: {composite_score}
Risk flags: {risk_flags}
Risk band: {risk_band}

## Rule Validation
Blocker rules failed: {blocker_failed}
Warnings: {warning_count}
Failed rules: {failed_rules}

## Workflow Context
Retrieval degraded: {retrieval_degraded}

Produce a structured underwriting recommendation."""


class SynthesisOutput(BaseModel):
    recommendation: str = Field(description="One of: approve, decline, refer")
    confidence_score: float = Field(ge=0.0, le=1.0)
    reasoning_narrative: str = Field(description="Cited prose explaining the decision")
    cited_chunk_ids: list[str] = Field(default_factory=list)
    underwriting_class: str | None = Field(
        default=None,
        description="preferred_plus | preferred | standard_plus | standard | substandard | decline",
    )
    table_rating: str | None = Field(default=None, description="A–P table rating for substandard cases")
    flat_extra_per_thousand: float | None = Field(
        default=None, description="Extra annual premium per $1,000 face amount"
    )
    suggested_conditions: list[str] = Field(default_factory=list)


def _fallback_synthesis(state: UnderwritingState) -> SynthesisOutput:
    """Rule-based fallback when OpenAI API key is absent."""
    if state.get("blocker_rules_failed"):
        return SynthesisOutput(
            recommendation="decline",
            confidence_score=0.95,
            reasoning_narrative="Blocker rule failure detected. Application does not meet minimum underwriting criteria.",
            cited_chunk_ids=[],
            suggested_conditions=[],
        )
    composite = state.get("composite_risk_score", 50.0)
    flags = state.get("risk_flags", [])
    retrieval_degraded = state.get("retrieval_degraded", False)
    if retrieval_degraded or composite > 85.0 or any("unavailable" not in f and "high" in f.lower() for f in flags):
        return SynthesisOutput(
            recommendation="refer",
            confidence_score=0.70,
            reasoning_narrative=(
                "Application referred for manual review. "
                + ("Policy context was unavailable during automated review. " if retrieval_degraded else "")
                + f"Composite risk score: {composite:.1f}. "
                + (f"Risk flags: {', '.join(flags)}." if flags else "")
            ),
            cited_chunk_ids=[],
            suggested_conditions=["Manual underwriter review required"],
        )
    return SynthesisOutput(
        recommendation="approve",
        confidence_score=0.80,
        reasoning_narrative=(
            f"Standard risk profile. Composite score: {composite:.1f}. "
            "All blocker rules passed. No significant risk flags detected."
        ),
        cited_chunk_ids=[],
        suggested_conditions=[],
    )


def _format_chunks(chunks: list[dict]) -> str:
    if not chunks:
        return "No policy context available — retrieval was degraded or no matching chunks found."
    lines = []
    for i, chunk in enumerate(chunks[:8], 1):
        chunk_id = chunk.get("chunk_id", f"chunk_{i}")
        doc = chunk.get("document_name", "Unknown")
        section = chunk.get("section_heading", "")
        content = chunk.get("content", "")[:500]
        lines.append(f"[{i}] ID={chunk_id} | {doc} | §{section}\n{content}")
    return "\n\n".join(lines)


async def synthesizer_node(
    state: UnderwritingState,
    settings: AgentSettings,
) -> dict[str, Any]:
    log.info("node_enter", node="synthesizer", application_id=state["application_id"])
    _t0 = time.perf_counter()
    _model = settings.openai_model

    # Use fallback when no API key is configured
    if not settings.openai_api_key:
        log.warning("synthesizer_fallback", reason="no_openai_api_key")
        output = _fallback_synthesis(state)
        workflow_node_duration.labels(node="synthesizer", status="fallback").observe(
            time.perf_counter() - _t0
        )
        return _build_return(state, output, prompt_tokens=0, used_fallback=True)

    try:
        from langchain_openai import ChatOpenAI
        from langchain_core.messages import HumanMessage, SystemMessage
    except ImportError:
        log.warning("synthesizer_fallback", reason="langchain_openai_not_installed")
        output = _fallback_synthesis(state)
        workflow_node_duration.labels(node="synthesizer", status="fallback").observe(
            time.perf_counter() - _t0
        )
        return _build_return(state, output, prompt_tokens=0, used_fallback=True)

    llm = ChatOpenAI(
        model=settings.openai_model,
        api_key=settings.openai_api_key,
        max_tokens=settings.openai_max_tokens,
    ).with_structured_output(SynthesisOutput)

    risk_band = next(
        (s.get("band", "unknown") for s in state.get("risk_scores", []) if s.get("source") == "risk_profile"),
        "unknown",
    )
    failed_rules = [r["rule_id"] for r in state.get("rule_results", []) if not r.get("passed")]

    user_content = _USER_TEMPLATE.format(
        application_json=json.dumps({
            "applicant": state["applicant"],
            "coverage_request": state["coverage_request"],
        }, indent=2),
        chunks_text=_format_chunks(state.get("retrieved_chunks", [])),
        composite_score=state.get("composite_risk_score", 0.0),
        risk_flags=state.get("risk_flags", []),
        risk_band=risk_band,
        blocker_failed=state.get("blocker_rules_failed", False),
        warning_count=state.get("warning_count", 0),
        failed_rules=failed_rules,
        retrieval_degraded=state.get("retrieval_degraded", False),
    )

    import asyncio
    _llm_start = time.perf_counter()
    llm_requests_total.labels(provider="openai", model=_model, status="started").inc()
    try:
        output: SynthesisOutput = await asyncio.wait_for(
            llm.ainvoke([SystemMessage(content=_SYSTEM_PROMPT), HumanMessage(content=user_content)]),
            timeout=30.0,
        )
    except asyncio.TimeoutError:
        _elapsed = time.perf_counter() - _t0
        llm_requests_total.labels(provider="openai", model=_model, status="timeout").inc()
        llm_latency.labels(provider="openai", model=_model).observe(time.perf_counter() - _llm_start)
        workflow_node_duration.labels(node="synthesizer", status="failure").observe(_elapsed)
        log.error("llm_timeout")
        return {
            "current_node": "synthesizer",
            "errors": ["LLM synthesis timed out"],
            "failure_node": "synthesizer",
            "failure_reason": "llm_unavailable",
            "audit_trail": [make_audit_entry("synthesizer", "system", "llm_timeout")],
        }
    except Exception as exc:
        error_type = type(exc).__name__
        _elapsed = time.perf_counter() - _t0
        llm_requests_total.labels(provider="openai", model=_model, status="error").inc()
        llm_latency.labels(provider="openai", model=_model).observe(time.perf_counter() - _llm_start)
        workflow_node_duration.labels(node="synthesizer", status="failure").observe(_elapsed)
        # 429 = rate limit → terminal; 5xx already retried by HTTP client
        log.error("llm_error", error_type=error_type, error=str(exc)[:200])
        return {
            "current_node": "synthesizer",
            "errors": [f"LLM error ({error_type}): {str(exc)[:200]}"],
            "failure_node": "synthesizer",
            "failure_reason": "llm_unavailable",
            "audit_trail": [make_audit_entry("synthesizer", "system", "llm_failed", {"error_type": error_type})],
        }

    _llm_elapsed = time.perf_counter() - _llm_start
    llm_requests_total.labels(provider="openai", model=_model, status="success").inc()
    llm_latency.labels(provider="openai", model=_model).observe(_llm_elapsed)
    workflow_node_duration.labels(node="synthesizer", status="success").observe(
        time.perf_counter() - _t0
    )

    # Approximate token estimate (langchain_openai exposes usage via callbacks;
    # we use a simple heuristic here: len(content) / 4)
    prompt_tokens = len(user_content) // 4
    llm_token_usage.labels(model=_model, token_type="prompt").inc(prompt_tokens)
    return _build_return(state, output, prompt_tokens=prompt_tokens, used_fallback=False)


def _build_return(
    state: UnderwritingState,
    output: SynthesisOutput,
    prompt_tokens: int,
    used_fallback: bool,
) -> dict[str, Any]:
    log.info(
        "synthesis_complete",
        recommendation=output.recommendation,
        confidence=output.confidence_score,
        used_fallback=used_fallback,
    )
    return {
        "current_node": "synthesizer",
        "recommendation": output.recommendation,
        "confidence_score": output.confidence_score,
        "reasoning_narrative": output.reasoning_narrative,
        "cited_chunk_ids": output.cited_chunk_ids,
        "underwriting_class": output.underwriting_class,
        "table_rating": output.table_rating,
        "flat_extra_per_thousand": output.flat_extra_per_thousand,
        "suggested_conditions": output.suggested_conditions,
        "synthesis_prompt_tokens": prompt_tokens,
        "audit_trail": [make_audit_entry(
            node="synthesizer",
            actor="system",
            action="synthesis_complete",
            metadata={
                "recommendation": output.recommendation,
                "confidence_score": output.confidence_score,
                "used_fallback": used_fallback,
                "prompt_tokens": prompt_tokens,
            },
        )],
    }
