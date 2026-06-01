"""
LangGraph workflow state definition.

Design notes:
- Uses TypedDict (not Pydantic) because LangGraph's Redis checkpoint serializer
  requires plain dict-serializable types. Pydantic models are stored as
  .model_dump() dicts and reconstructed at node boundaries.
- errors and audit_trail use Annotated[list, operator.add] so LangGraph merges
  node-returned partial dicts by appending, not replacing. Every node returns
  only the fields it mutates; LangGraph handles the merge.
- Optional fields are typed Optional[X] and initialized to None in
  create_initial_state(). TypedDict requires total=True (default), so all
  fields must be present in any state dict — None is the correct null sentinel.
"""

import operator
import uuid
from datetime import datetime, timezone
from typing import Annotated, Optional, TypedDict

from underwriting_shared.models import ApplicantProfile, CoverageRequest


class UnderwritingState(TypedDict):
    # ── Immutable input context ───────────────────────────────────────────────
    run_id: str
    application_id: str
    requesting_user_id: str
    requesting_user_role: str
    applicant: dict           # ApplicantProfile.model_dump()
    coverage_request: dict    # CoverageRequest.model_dump()
    submitted_documents: list[str]

    # ── Workflow control ──────────────────────────────────────────────────────
    current_node: str
    iteration_count: int
    errors: Annotated[list[str], operator.add]   # nodes append; LangGraph merges by concatenation
    retrieval_degraded: bool   # True when document_retriever failed; forces human review

    # ── RAG outputs ───────────────────────────────────────────────────────────
    retrieval_query: str
    retrieved_chunks: list[dict]   # list[RetrievedChunk.model_dump()]
    policy_context_summary: str

    # ── Risk scoring ──────────────────────────────────────────────────────────
    risk_scores: list[dict]        # list[RiskScore.model_dump()]
    composite_risk_score: float
    risk_flags: list[str]

    # ── Rule validation ───────────────────────────────────────────────────────
    rule_results: list[dict]       # list[RuleResult.model_dump()]
    blocker_rules_failed: bool
    warning_count: int

    # ── LLM synthesis ─────────────────────────────────────────────────────────
    synthesis_prompt_tokens: int
    recommendation: str            # RecommendationType value
    confidence_score: float
    reasoning_narrative: str
    cited_chunk_ids: list[str]
    # Life insurance underwriting output fields
    underwriting_class: Optional[str]       # UnderwritingClass value (e.g. "preferred_plus")
    table_rating: Optional[str]             # TableRating value if substandard (e.g. "C")
    flat_extra_per_thousand: Optional[float]  # Additional premium per $1,000 face amount/year
    suggested_conditions: list[str]

    # ── Human review gate ─────────────────────────────────────────────────────
    human_review_required: bool
    human_review_reason: str
    reviewer_id: Optional[str]
    reviewer_decision: Optional[str]   # RecommendationType value
    reviewer_notes: Optional[str]
    review_completed_at: Optional[str]  # ISO datetime string

    # ── Failure tracking ──────────────────────────────────────────────────────
    # Classified error categories (not raw exceptions — see CLAUDE.md §Security)
    failure_node: Optional[str]
    failure_reason: Optional[str]

    # ── Audit trail (append-only — enforced at DB level, not here) ────────────
    audit_trail: Annotated[list[dict], operator.add]  # nodes append; LangGraph merges by concatenation


def create_initial_state(
    application_id: str,
    requesting_user_id: str,
    requesting_user_role: str,
    applicant: ApplicantProfile,
    coverage_request: CoverageRequest,
    submitted_documents: list[str] | None = None,
    run_id: str | None = None,
) -> UnderwritingState:
    """
    Factory that constructs a fully-initialized UnderwritingState.

    All list fields start empty, all numeric fields start at zero,
    and all optional fields start as None. Nodes update specific fields
    and return a partial dict; LangGraph merges it into the running state.
    """
    return UnderwritingState(
        run_id=run_id or str(uuid.uuid4()),
        application_id=application_id,
        requesting_user_id=requesting_user_id,
        requesting_user_role=requesting_user_role,
        applicant=applicant.model_dump(),
        coverage_request=coverage_request.model_dump(),
        submitted_documents=submitted_documents or [],
        # Workflow control
        current_node="",
        iteration_count=0,
        errors=[],
        retrieval_degraded=False,
        # RAG
        retrieval_query="",
        retrieved_chunks=[],
        policy_context_summary="",
        # Risk
        risk_scores=[],
        composite_risk_score=0.0,
        risk_flags=[],
        # Rules
        rule_results=[],
        blocker_rules_failed=False,
        warning_count=0,
        # Synthesis
        synthesis_prompt_tokens=0,
        recommendation="",
        confidence_score=0.0,
        reasoning_narrative="",
        cited_chunk_ids=[],
        underwriting_class=None,
        table_rating=None,
        flat_extra_per_thousand=None,
        suggested_conditions=[],
        # Human review
        human_review_required=False,
        human_review_reason="",
        reviewer_id=None,
        reviewer_decision=None,
        reviewer_notes=None,
        review_completed_at=None,
        # Failure tracking
        failure_node=None,
        failure_reason=None,
        # Audit
        audit_trail=[],
    )


def make_audit_entry(
    node: str,
    actor: str,
    action: str,
    metadata: dict | None = None,
) -> dict:
    """Helper to construct an AuditEntry dict for appending to audit_trail."""
    return {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "node": node,
        "actor": actor,
        "action": action,
        "metadata": metadata or {},
    }
