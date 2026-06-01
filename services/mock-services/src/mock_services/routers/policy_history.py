"""Mock life insurance history endpoint — prior policies, lapses, and MIB history flags."""

import hashlib
import random
from datetime import date, timedelta
from typing import Optional

from fastapi import APIRouter
from pydantic import BaseModel

router = APIRouter(tags=["Policy History"])


class PriorLifePolicy(BaseModel):
    policy_number: str
    carrier: str
    line_of_business: str
    face_amount: float
    effective_date: str
    expiry_date: Optional[str]
    status: str                  # active | lapsed | surrendered | expired | replaced
    lapse_reason: Optional[str]


class LifePolicyHistoryResponse(BaseModel):
    applicant_id: str
    prior_policies: list[PriorLifePolicy]
    total_in_force_face_amount: float
    lapse_count: int
    replacement_flag: bool
    mib_history_flags: list[str]   # conditions disclosed on prior applications


def _seed(applicant_id: str) -> random.Random:
    seed = int(hashlib.sha256(applicant_id.encode()).hexdigest()[:8], 16)
    return random.Random(seed)


@router.get("/life-history/{applicant_id}", response_model=LifePolicyHistoryResponse)
async def get_life_history(applicant_id: str) -> LifePolicyHistoryResponse:
    rng = _seed(applicant_id)
    aid = applicant_id.upper()

    is_high = aid.startswith("HIGH-")
    is_decline = aid.startswith("DECLINE-")
    is_table = aid.startswith("TABLE-")

    carriers = [
        "Northwestern Mutual", "New York Life", "MassMutual",
        "Prudential", "Pacific Life", "Lincoln Financial",
    ]
    lob_options = ["term_life", "whole_life", "ul"]

    num_policies = rng.randint(1, 3) if (is_high or is_decline) else rng.randint(0, 2)
    policies = []
    lapse_count = 0
    total_in_force = 0.0
    base_date = date(2015, 1, 1)

    for i in range(num_policies):
        eff = base_date + timedelta(days=rng.randint(0, 730) + i * 730)
        face = float(rng.choice([250_000, 500_000, 750_000, 1_000_000, 1_500_000]))
        lob = rng.choice(lob_options)

        if is_decline:
            status = rng.choice(["lapsed", "surrendered"])
            lapse_reason: Optional[str] = rng.choice(["non_payment", "health_deterioration"])
        elif is_high:
            status = rng.choice(["lapsed", "active", "replaced"])
            lapse_reason = "non_payment" if status == "lapsed" else None
        else:
            status = rng.choice(["active", "active", "expired"])
            lapse_reason = None

        if status == "lapsed":
            lapse_count += 1

        if status == "active":
            total_in_force += face
            expiry: Optional[str] = None
        else:
            expiry = (eff + timedelta(days=rng.randint(365, 3650))).isoformat()

        policies.append(PriorLifePolicy(
            policy_number=f"LP-{eff.year}-{rng.randint(100000, 999999)}",
            carrier=rng.choice(carriers),
            line_of_business=lob,
            face_amount=face,
            effective_date=eff.isoformat(),
            expiry_date=expiry,
            status=status,
            lapse_reason=lapse_reason,
        ))

    mib_history: list[str] = []
    if is_decline:
        mib_history = rng.sample(
            ["prior_cancer_disclosed", "cardiac_event_disclosed", "major_organ_disease_disclosed"],
            k=rng.randint(1, 2),
        )
    elif is_table:
        mib_history = rng.sample(
            ["diabetes_type2_disclosed", "hypertension_disclosed"],
            k=1,
        )

    replacement_flag = any(p.status == "replaced" for p in policies)

    return LifePolicyHistoryResponse(
        applicant_id=applicant_id,
        prior_policies=policies,
        total_in_force_face_amount=total_in_force,
        lapse_count=lapse_count,
        replacement_flag=replacement_flag,
        mib_history_flags=mib_history,
    )
