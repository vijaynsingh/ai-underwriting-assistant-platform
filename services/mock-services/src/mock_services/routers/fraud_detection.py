"""
Mock financial justification and STOLI risk check — life insurance edition.

STOLI (Stranger-Originated Life Insurance) detection replaces generic fraud scoring:
a third party paying premiums with no insurable interest is the primary fraud vector
in life insurance.

Trigger patterns:
  DECLINE- applicant → high STOLI risk score + income multiple flags
  HIGH-    applicant → medium STOLI risk + income multiple elevated
"""

import hashlib
import random
from datetime import datetime, timezone
from typing import Optional

from fastapi import APIRouter
from pydantic import BaseModel

router = APIRouter(tags=["Financial Review"])


class FinancialReviewRequest(BaseModel):
    application_id: str
    applicant_id: str
    face_amount: float
    annual_income: Optional[float] = None
    line_of_business: Optional[str] = None


class FinancialReviewResponse(BaseModel):
    application_id: str
    applicant_id: str
    stoli_risk_score: float      # 0.0–1.0; Stranger-Originated Life Insurance risk
    stoli_risk_level: str        # "low" | "medium" | "high"
    income_multiple: Optional[float]    # face_amount / annual_income
    income_multiple_flag: bool   # True when > 25× income or face > $5M
    flags: list[str]
    model_version: str
    evaluated_at: str


def _seed(applicant_id: str) -> random.Random:
    seed = int(hashlib.sha256(applicant_id.encode()).hexdigest()[:8], 16)
    return random.Random(seed)


@router.post("/financial-review", response_model=FinancialReviewResponse)
async def financial_review(request: FinancialReviewRequest) -> FinancialReviewResponse:
    rng = _seed(request.applicant_id)
    aid = request.applicant_id.upper()

    is_decline = aid.startswith("DECLINE-")
    is_high = aid.startswith("HIGH-")

    if is_decline:
        stoli_score = round(rng.uniform(0.70, 0.92), 3)
        stoli_level = "high"
        flags = rng.sample(
            [
                "third_party_premium_financing",
                "beneficiary_not_insurable_interest",
                "multiple_applications_12_months",
                "income_to_face_ratio_extreme",
                "recent_large_policy_lapse",
            ],
            k=rng.randint(2, 4),
        )
    elif is_high:
        stoli_score = round(rng.uniform(0.25, 0.50), 3)
        stoli_level = "medium"
        flags = rng.sample(
            ["multiple_applications_12_months", "income_to_face_ratio_elevated"],
            k=1,
        )
    else:
        stoli_score = round(rng.uniform(0.01, 0.10), 3)
        stoli_level = "low"
        flags = []

    income = request.annual_income or rng.uniform(50_000, 300_000)
    multiple: Optional[float] = round(request.face_amount / income, 1) if income > 0 else None
    income_flag = (multiple is not None and multiple > 25.0) or request.face_amount > 5_000_000

    if income_flag and "income_to_face_ratio_extreme" not in flags:
        flags.append("income_to_face_ratio_elevated")
        stoli_score = max(stoli_score, 0.20)
        stoli_level = "medium" if stoli_level == "low" else stoli_level

    return FinancialReviewResponse(
        application_id=request.application_id,
        applicant_id=request.applicant_id,
        stoli_risk_score=stoli_score,
        stoli_risk_level=stoli_level,
        income_multiple=multiple,
        income_multiple_flag=income_flag,
        flags=flags,
        model_version="stoli-detection-v1.3",
        evaluated_at=datetime.now(timezone.utc).isoformat(),
    )
