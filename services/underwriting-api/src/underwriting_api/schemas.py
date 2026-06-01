"""
API request/response Pydantic schemas for underwriting-api.

These are the external API contract types. They are intentionally separate from
the shared domain models (underwriting_shared.models) — the API schema may
evolve independently of the internal domain model, and API versioning (v1/v2)
requires the ability to add response fields without breaking existing clients.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Optional

from pydantic import BaseModel, Field


# ── Request schemas ───────────────────────────────────────────────────────────

class ApplicantInput(BaseModel):
    applicant_id: str = Field(description="External applicant reference (e.g., customer ID)")
    name: str
    dob: Optional[str] = Field(default=None, description="ISO date YYYY-MM-DD")
    address: Optional[str] = None
    gender: Optional[str] = Field(default=None, description="male | female | other")
    height_inches: Optional[int] = Field(default=None, gt=0)
    weight_lbs: Optional[int] = Field(default=None, gt=0)
    nicotine_status: Optional[str] = Field(
        default="never", description="never | former | current"
    )
    medical_conditions: list[str] = Field(default_factory=list)
    current_medications: list[str] = Field(default_factory=list)
    family_history: list[str] = Field(
        default_factory=list,
        description="Notable family medical history (e.g., heart_disease, cancer)",
    )
    occupation: Optional[str] = None
    hazardous_activities: list[str] = Field(default_factory=list)
    annual_income: Optional[float] = Field(default=None, gt=0)


class CoverageInput(BaseModel):
    line_of_business: str = Field(
        description="term_life | whole_life | ul | iul | gul | vul"
    )
    face_amount: float = Field(gt=0, description="Death benefit face amount in USD")
    benefit_period_years: Optional[int] = Field(
        default=None, description="Term length in years (required for term_life)"
    )
    requested_premium: Optional[float] = Field(default=None, gt=0)
    premium_mode: Optional[str] = Field(
        default="monthly", description="annual | semi_annual | quarterly | monthly"
    )
    effective_date: str = Field(description="ISO date YYYY-MM-DD")
    riders: list[str] = Field(default_factory=list)
    # IUL / indexed product fields
    index_strategy: Optional[str] = Field(
        default=None,
        description="IUL/IUL variant: sp500_point_to_point | blended | global_multi_index | fixed",
    )
    participation_rate: Optional[float] = Field(default=None, ge=0.0, le=2.0)
    cap_rate: Optional[float] = Field(default=None, ge=0.0)
    floor_rate: Optional[float] = Field(default=0.0, ge=0.0)


class SubmitApplicationRequest(BaseModel):
    applicant: ApplicantInput
    coverage_request: CoverageInput
    submitted_documents: list[str] = Field(
        default_factory=list,
        description="S3 keys of supporting documents",
    )
    external_ref: Optional[str] = Field(
        default=None,
        description="Client-supplied reference number for deduplication",
    )


# ── Response schemas ──────────────────────────────────────────────────────────

class ApplicationAcceptedResponse(BaseModel):
    """202 response for POST /v1/applications."""
    application_id: str
    run_id: str
    status: str = "queued"
    message: str = "Application accepted. Workflow dispatched."


class ApplicationResponse(BaseModel):
    """GET /v1/applications/{application_id}"""
    application_id: str
    applicant_id: str
    applicant_name: str
    applicant_dob: Optional[str]
    line_of_business: str
    face_amount: float
    effective_date: str
    status: str
    submitted_by: Optional[str]
    submitted_at: Optional[datetime]
    created_at: Optional[datetime]
    updated_at: Optional[datetime]


class PolicyCitation(BaseModel):
    """A single resolved policy chunk citation."""
    chunk_id: str
    document_name: str
    section_heading: Optional[str] = None
    effective_date: Optional[str] = None
    page_number: Optional[int] = None
    content: Optional[str] = None
    score: Optional[float] = None


class AssessmentResponse(BaseModel):
    """GET /v1/applications/{application_id}/assessment"""
    assessment_id: Optional[str]
    application_id: str
    run_id: Optional[str]

    # Run lifecycle
    run_status: str
    current_node: Optional[str]
    started_at: Optional[datetime]
    completed_at: Optional[datetime]

    # Assessment output
    assessment_status: Optional[str]
    recommendation: Optional[str]
    confidence_score: Optional[float]
    composite_risk_score: Optional[float]
    reasoning_narrative: Optional[str]
    suggested_conditions: list[str] = Field(default_factory=list)
    underwriting_class: Optional[str] = Field(
        default=None,
        description="preferred_plus | preferred | standard_plus | standard | substandard | decline",
    )
    table_rating: Optional[str] = Field(
        default=None, description="Table rating A–P for substandard cases"
    )
    flat_extra_per_thousand: Optional[float] = Field(
        default=None, description="Additional annual premium per $1,000 face amount"
    )

    # Review gate
    human_review_required: bool = False
    human_review_reason: Optional[str]

    # Risk metadata
    risk_flags: list[str] = Field(default_factory=list)
    blocker_rules_failed: bool = False

    # Failure info (null on success)
    failure_node: Optional[str]
    failure_reason: Optional[str]

    # Provenance
    workflow_version: Optional[str]

    # Human reviewer override (populated after submit_review)
    reviewer_decision: Optional[str] = Field(
        default=None, description="approve | decline | refer — overrides AI recommendation"
    )
    reviewer_notes: Optional[str] = None
    reviewed_at: Optional[datetime] = None

    # Policy citations — resolved from policy_chunks via retrieved_chunk_ids
    cited_chunk_ids: list[str] = Field(default_factory=list)
    cited_chunks: list[PolicyCitation] = Field(default_factory=list)


class ApplicationListItem(BaseModel):
    """One row in GET /v1/applications."""
    application_id: str
    applicant_name: str
    applicant_id: str
    line_of_business: str
    face_amount: float
    effective_date: str
    submitted_by: Optional[str]
    submitted_at: Optional[datetime]
    run_id: Optional[str]
    run_status: Optional[str]
    assessment_id: Optional[str]
    assessment_status: Optional[str]
    recommendation: Optional[str]
    reviewer_decision: Optional[str]
    confidence_score: Optional[float]
    composite_risk_score: Optional[float]
    human_review_required: bool = False
    blocker_rules_failed: bool = False


class ApplicationListResponse(BaseModel):
    """GET /v1/applications"""
    items: list[ApplicationListItem]
    total: int
    page: int
    page_size: int


class LobStat(BaseModel):
    line_of_business: str
    count: int
    approved: int
    declined: int
    referred: int
    avg_risk_score: Optional[float]


class DashboardStats(BaseModel):
    """GET /v1/stats"""
    total: int
    approved: int
    declined: int
    referred: int
    pending_review: int
    failed: int
    human_review_count: int
    avg_risk_score: Optional[float]
    avg_confidence: Optional[float]
    by_lob: list[LobStat]


class ReviewDecisionRequest(BaseModel):
    """POST /v1/applications/{application_id}/review"""
    decision: str = Field(description="approve | decline | refer")
    notes: Optional[str] = Field(default=None, description="Reviewer commentary")


class RunStatusResponse(BaseModel):
    """GET /v1/runs/{run_id}"""
    run_id: str
    application_id: str
    run_status: str
    current_node: Optional[str]
    started_at: Optional[datetime]
    completed_at: Optional[datetime]

    # Assessment summary (null when still processing)
    assessment_id: Optional[str]
    assessment_status: Optional[str]
    recommendation: Optional[str]
    confidence_score: Optional[float]
    composite_risk_score: Optional[float]
    human_review_required: Optional[bool]
    failure_node: Optional[str]
    failure_reason: Optional[str]


class HealthResponse(BaseModel):
    status: str
    service: str
    version: str
    environment: str
    database: Optional[dict[str, Any]] = None
    queue_depth: Optional[int] = None
