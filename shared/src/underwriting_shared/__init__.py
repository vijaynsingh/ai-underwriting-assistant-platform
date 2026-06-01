"""underwriting_shared — shared types, models, logging, and metrics."""

from underwriting_shared.models import (
    ActorType,
    ApplicantProfile,
    AssessmentStatusResponse,
    AuditEntry,
    CoverageRequest,
    HealthResponse,
    LineOfBusiness,
    RecommendationType,
    RetrievedChunk,
    RuleSeverity,
    RuleResult,
    RiskScore,
    SubmitApplicationRequest,
    WorkflowStatus,
)
from underwriting_shared.state import (
    UnderwritingState,
    create_initial_state,
    make_audit_entry,
)
from underwriting_shared.logging import configure_logging, get_logger
from underwriting_shared import metrics

__all__ = [
    # models
    "ApplicantProfile",
    "CoverageRequest",
    "RetrievedChunk",
    "RiskScore",
    "RuleResult",
    "AuditEntry",
    "SubmitApplicationRequest",
    "AssessmentStatusResponse",
    "HealthResponse",
    # literal types
    "LineOfBusiness",
    "RuleSeverity",
    "ActorType",
    "RecommendationType",
    "WorkflowStatus",
    # state
    "UnderwritingState",
    "create_initial_state",
    "make_audit_entry",
    # logging
    "configure_logging",
    "get_logger",
    # metrics
    "metrics",
]
