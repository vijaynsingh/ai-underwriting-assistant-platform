"""Mock MIB report, Rx check, and health profile endpoints — life insurance edition."""

import hashlib
import random
from datetime import datetime, timezone
from typing import Optional

from fastapi import APIRouter
from pydantic import BaseModel

router = APIRouter(tags=["Risk Profile"])


class MIBReportResponse(BaseModel):
    applicant_id: str
    mib_code_count: int
    mib_codes: list[str]         # e.g. ["A04", "B14"] — condition codes on file
    risk_score: float            # 0–100; higher = riskier
    underwriting_class_hint: str # preferred_plus | preferred | standard | substandard | decline
    contributing_factors: list[str]
    retrieved_at: str


class RxCheckResponse(BaseModel):
    applicant_id: str
    prescription_count: int
    medications: list[str]
    high_risk_medications: list[str]   # e.g. insulin, warfarin, lithium
    risk_score: float
    retrieved_at: str


class HealthProfileResponse(BaseModel):
    applicant_id: str
    composite_score: float             # 0–100; higher = riskier
    underwriting_class_hint: str
    bmi: Optional[float]
    nicotine_confirmed: bool
    condition_flags: list[str]         # e.g. ["diabetes_type2", "hypertension"]
    retrieved_at: str


def _seed(applicant_id: str) -> random.Random:
    seed = int(hashlib.sha256(applicant_id.encode()).hexdigest()[:8], 16)
    return random.Random(seed)


def _class_from_score(score: float) -> str:
    if score < 20:
        return "preferred_plus"
    if score < 35:
        return "preferred"
    if score < 50:
        return "standard_plus"
    if score < 65:
        return "standard"
    if score < 85:
        return "substandard"
    return "decline"


@router.get("/mib/report/{applicant_id}", response_model=MIBReportResponse)
async def get_mib_report(applicant_id: str) -> MIBReportResponse:
    rng = _seed(applicant_id)
    aid = applicant_id.upper()

    is_decline = aid.startswith("DECLINE-")
    is_table = aid.startswith("TABLE-")
    is_tobacco = aid.startswith("TOBACCO-")
    is_high = aid.startswith("HIGH-")

    if is_decline:
        score = rng.uniform(88, 98)
        mib_codes = rng.sample(["A04", "B14", "C22", "D08", "E11"], k=rng.randint(2, 4))
        factors = rng.sample(
            [
                "malignant_neoplasm",
                "end_stage_renal_disease",
                "recent_cardiac_event",
                "uncontrolled_diabetes",
                "hiv_positive",
            ],
            k=rng.randint(2, 3),
        )
    elif is_table:
        score = rng.uniform(65, 87)
        mib_codes = rng.sample(["A04", "B14", "F05"], k=rng.randint(1, 2))
        factors = rng.sample(
            [
                "controlled_diabetes",
                "hypertension_with_medication",
                "prior_cancer_remission",
                "elevated_bmi",
                "atrial_fibrillation_controlled",
            ],
            k=rng.randint(1, 2),
        )
    elif is_tobacco:
        score = rng.uniform(40, 65)
        mib_codes = ["T01"]
        factors = ["confirmed_tobacco_use_12_months"]
    elif is_high:
        score = rng.uniform(65, 85)
        mib_codes = rng.sample(["B14", "F05"], k=1)
        factors = rng.sample(["multiple_chronic_conditions", "significant_family_history"], k=1)
    else:
        score = rng.uniform(5, 45)
        mib_codes = [] if score < 20 else rng.sample(["F05", "G02"], k=1)
        factors = []

    return MIBReportResponse(
        applicant_id=applicant_id,
        mib_code_count=len(mib_codes),
        mib_codes=mib_codes,
        risk_score=round(score, 1),
        underwriting_class_hint=_class_from_score(score),
        contributing_factors=factors,
        retrieved_at=datetime.now(timezone.utc).isoformat(),
    )


@router.get("/rx/history/{applicant_id}", response_model=RxCheckResponse)
async def get_rx_history(applicant_id: str) -> RxCheckResponse:
    rng = _seed(applicant_id + "-rx")
    aid = applicant_id.upper()

    is_decline = aid.startswith("DECLINE-")
    is_table = aid.startswith("TABLE-")
    is_tobacco = aid.startswith("TOBACCO-")
    is_high = aid.startswith("HIGH-")

    all_meds = [
        "metformin", "lisinopril", "atorvastatin", "levothyroxine",
        "amlodipine", "omeprazole", "sertraline", "albuterol",
    ]
    high_risk_pool = [
        "insulin_glargine", "warfarin", "lithium_carbonate",
        "methotrexate", "prednisone_chronic", "opioid_long_term",
    ]

    if is_decline:
        meds = rng.sample(high_risk_pool, k=rng.randint(2, 4))
        high_risk = list(meds)
        score = rng.uniform(80, 95)
    elif is_table:
        regular = rng.sample(all_meds, k=rng.randint(2, 3))
        high_risk = rng.sample(high_risk_pool, k=1)
        meds = regular + high_risk
        score = rng.uniform(50, 75)
    elif is_tobacco:
        meds = rng.sample(all_meds, k=rng.randint(0, 2))
        high_risk = []
        score = rng.uniform(30, 55)
    elif is_high:
        regular = rng.sample(all_meds, k=rng.randint(2, 4))
        high_risk = rng.sample(high_risk_pool, k=1)
        meds = regular + high_risk
        score = rng.uniform(55, 75)
    else:
        meds = rng.sample(all_meds, k=rng.randint(0, 3))
        high_risk = []
        score = rng.uniform(5, 40)

    return RxCheckResponse(
        applicant_id=applicant_id,
        prescription_count=len(meds),
        medications=meds,
        high_risk_medications=high_risk,
        risk_score=round(score, 1),
        retrieved_at=datetime.now(timezone.utc).isoformat(),
    )


@router.get("/health-profile/{applicant_id}", response_model=HealthProfileResponse)
async def get_health_profile(applicant_id: str) -> HealthProfileResponse:
    rng = _seed(applicant_id + "-hp")
    aid = applicant_id.upper()

    is_decline = aid.startswith("DECLINE-")
    is_table = aid.startswith("TABLE-")
    is_tobacco = aid.startswith("TOBACCO-")
    is_high = aid.startswith("HIGH-")

    if is_decline:
        score = rng.uniform(88, 99)
        bmi = rng.uniform(38, 50)
        nicotine = rng.choice([True, False])
        conditions = rng.sample(
            [
                "malignant_neoplasm_active",
                "end_stage_renal_disease",
                "severe_cardiomyopathy",
                "hiv_aids",
            ],
            k=rng.randint(1, 3),
        )
    elif is_table:
        score = rng.uniform(60, 85)
        bmi = rng.uniform(28, 37)
        nicotine = rng.choice([True, False])
        conditions = rng.sample(
            [
                "type_2_diabetes_controlled",
                "hypertension",
                "atrial_fibrillation",
                "prior_cancer_remission_5yr",
            ],
            k=rng.randint(1, 2),
        )
    elif is_tobacco:
        score = rng.uniform(35, 60)
        bmi = rng.uniform(22, 30)
        nicotine = True
        conditions = []
    elif is_high:
        score = rng.uniform(60, 82)
        bmi = rng.uniform(27, 35)
        nicotine = rng.choice([True, False])
        conditions = rng.sample(
            ["type_2_diabetes_controlled", "hypertension", "sleep_apnea"],
            k=rng.randint(1, 2),
        )
    else:
        score = rng.uniform(5, 45)
        bmi = rng.uniform(19, 27)
        nicotine = False
        conditions = []

    return HealthProfileResponse(
        applicant_id=applicant_id,
        composite_score=round(score, 1),
        underwriting_class_hint=_class_from_score(score),
        bmi=round(bmi, 1),
        nicotine_confirmed=nicotine,
        condition_flags=conditions,
        retrieved_at=datetime.now(timezone.utc).isoformat(),
    )
