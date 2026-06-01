"""
Domain models shared across all services — Life Insurance edition.

Pydantic v2 models are used for API validation and serialization.
TypedDict state (state.py) uses dict representations of these models
to remain serializable by LangGraph's Redis checkpoint backend.
"""

from datetime import datetime
from typing import Literal, Optional

from pydantic import BaseModel, Field

# ── Literal type aliases ──────────────────────────────────────────────────────

LineOfBusiness = Literal["term_life", "whole_life", "ul", "iul", "gul", "vul"]

# Mortality risk classification — maps to carrier rate tables
UnderwritingClass = Literal[
    "preferred_plus",   # best available rate; stringent health criteria
    "preferred",        # above-average health; minor build/history deviations allowed
    "standard_plus",    # average-to-good health
    "standard",         # average health; baseline rate
    "substandard",      # insurable with table rating or flat extra
    "decline",          # uninsurable under current guidelines
]

# Table rating scale (industry standard; Table B = 50% extra mortality)
TableRating = Literal["A", "B", "C", "D", "E", "F", "H", "J", "L", "P"]

RuleSeverity = Literal["blocker", "warning", "info"]
ActorType = Literal["system", "llm", "human"]
RecommendationType = Literal["approve", "decline", "refer", "pending_review", "failed"]
WorkflowStatus = Literal["queued", "processing", "pending_review", "complete", "failed"]
NicotineStatus = Literal["never", "former", "current"]
PremiumMode = Literal["monthly", "quarterly", "semi_annual", "annual"]


# ── Core domain models ────────────────────────────────────────────────────────


class ApplicantProfile(BaseModel):
    """Applicant identity and health snapshot at time of application."""

    applicant_id: str
    name: str
    dob: str                                    # required — age drives rate class and eligibility
    gender: Optional[Literal["male", "female"]] = None
    address: Optional[str] = None

    # Build (height/weight — evaluated against carrier build chart)
    height_inches: Optional[int] = None
    weight_lbs: Optional[int] = None

    # Nicotine / tobacco (last 12 months; drives smoker vs. non-smoker rates)
    nicotine_status: Optional[NicotineStatus] = None

    # Medical history (self-reported at intake; verified by MIB / APS)
    medical_conditions: list[str] = Field(
        default_factory=list,
        description="e.g. ['type_2_diabetes', 'hypertension', 'afib']",
    )
    current_medications: list[str] = Field(
        default_factory=list,
        description="e.g. ['metformin', 'lisinopril']",
    )
    family_history: list[str] = Field(
        default_factory=list,
        description="e.g. ['heart_disease_before_60', 'cancer']",
    )

    # Lifestyle and occupation
    occupation: Optional[str] = None
    hazardous_activities: list[str] = Field(
        default_factory=list,
        description="e.g. ['aviation_private_pilot', 'scuba_diving', 'rock_climbing']",
    )

    # Financial (used for income multiple / financial justification rule)
    annual_income: Optional[float] = None


class CoverageRequest(BaseModel):
    """What the applicant is requesting — life insurance specific."""

    line_of_business: LineOfBusiness
    face_amount: float = Field(gt=0, description="Death benefit in USD")
    benefit_period_years: Optional[int] = Field(
        default=None,
        description="For term_life: 10, 15, 20, or 30. Null for permanent products.",
    )
    premium_mode: PremiumMode = "annual"
    effective_date: str                         # ISO date string: YYYY-MM-DD
    riders: list[str] = Field(
        default_factory=list,
        description="e.g. ['waiver_of_premium', 'accidental_death', 'chronic_illness_rider']",
    )

    # IUL-specific fields
    index_strategy: Optional[str] = Field(
        default=None,
        description="e.g. 's&p_500_annual_point_to_point', 'blended_index'",
    )
    participation_rate: Optional[float] = Field(
        default=None,
        description="Index participation rate, e.g. 0.95 = 95%",
    )
    cap_rate: Optional[float] = Field(
        default=None,
        description="Maximum credited interest rate, e.g. 0.10 = 10%",
    )
    floor_rate: Optional[float] = Field(
        default=0.0,
        description="Minimum credited interest rate, e.g. 0.0 = 0% (no loss of principal)",
    )


class RetrievedChunk(BaseModel):
    """A policy document chunk returned from the vector store."""

    chunk_id: str
    document_name: str
    content: str
    relevance_score: float = Field(ge=0.0, le=1.0)
    policy_version: str
    effective_date: str
    line_of_business: str
    section_heading: Optional[str] = None
    page_number: Optional[int] = None


class RiskScore(BaseModel):
    """Risk score from a single external or internal scoring source."""

    source: str   # e.g. "mib", "rx_check", "health_profile", "internal_model"
    score: float = Field(ge=0.0, le=100.0)
    underwriting_class: UnderwritingClass
    contributing_factors: list[str] = Field(default_factory=list)
    retrieved_at: datetime
    available: bool = True


class RuleResult(BaseModel):
    """Result of evaluating a single underwriting rule."""

    rule_id: str
    rule_name: str
    passed: bool
    severity: RuleSeverity
    message: str
    cited_section: Optional[str] = None


class AuditEntry(BaseModel):
    """Immutable record of a single action in the workflow audit trail."""

    timestamp: datetime
    node: str
    actor: ActorType
    action: str
    metadata: dict = Field(default_factory=dict)


# ── API request / response models ────────────────────────────────────────────


class SubmitApplicationRequest(BaseModel):
    """Payload for POST /v1/applications."""

    applicant: ApplicantProfile
    coverage_request: CoverageRequest
    submitted_documents: list[str] = Field(
        default_factory=list,
        description="S3 keys of supporting documents (APS, paramedical exam results)",
    )
    external_ref: Optional[str] = Field(
        default=None,
        description="Agent or broker reference number",
    )


class AssessmentStatusResponse(BaseModel):
    """Response for GET /v1/assessments/{run_id}."""

    run_id: str
    application_id: str
    status: WorkflowStatus
    recommendation: Optional[RecommendationType] = None
    underwriting_class: Optional[UnderwritingClass] = None
    table_rating: Optional[TableRating] = None
    flat_extra_per_thousand: Optional[float] = None
    confidence_score: Optional[float] = None
    reasoning_narrative: Optional[str] = None
    suggested_conditions: list[str] = Field(default_factory=list)
    human_review_required: bool = False
    human_review_reason: Optional[str] = None
    created_at: datetime
    updated_at: datetime


class HealthResponse(BaseModel):
    """Standard health check response for all services."""

    status: Literal["ok", "degraded", "error"] = "ok"
    service: str
    version: str
    environment: str
