"""
Mock underwriting rules validation endpoint — life insurance edition.

Evaluates life-insurance-specific eligibility and risk rules against the application.

Trigger patterns:
  DECLINE- applicant → RULE-LIFE-001 (age) or RULE-LIFE-005 (hazardous) fails as blocker
  TABLE-   applicant → RULE-LIFE-002 (build) warning; standard rules pass
  TOBACCO- applicant → RULE-LIFE-004 fires (smoker rate class — info only, not a blocker)
  HIGH-    applicant → RULE-LIFE-007 warning; RULE-LIFE-003 warning
"""

import hashlib
import random
from datetime import date, datetime, timezone
from typing import Literal, Optional

from fastapi import APIRouter
from pydantic import BaseModel

router = APIRouter(tags=["Underwriting Rules"])


class CoverageRequestPayload(BaseModel):
    line_of_business: str
    face_amount: float
    benefit_period_years: Optional[int] = None
    effective_date: Optional[str] = None
    riders: list[str] = []


class ApplicantPayload(BaseModel):
    applicant_id: str
    dob: Optional[str] = None
    height_inches: Optional[int] = None
    weight_lbs: Optional[int] = None
    nicotine_status: Optional[str] = None
    annual_income: Optional[float] = None
    hazardous_activities: list[str] = []
    medical_conditions: list[str] = []


class RulesValidationRequest(BaseModel):
    applicant: ApplicantPayload
    coverage_request: CoverageRequestPayload


class RuleResultItem(BaseModel):
    rule_id: str
    rule_name: str
    passed: bool
    severity: Literal["blocker", "warning", "info"]
    message: str
    cited_section: Optional[str] = None


class RulesValidationResponse(BaseModel):
    applicant_id: str
    line_of_business: str
    rules_evaluated: int
    passed: int
    failed: int
    blocker_failed: bool
    results: list[RuleResultItem]
    evaluated_at: str


def _seed(applicant_id: str) -> random.Random:
    seed = int(hashlib.sha256(applicant_id.encode()).hexdigest()[:8], 16)
    return random.Random(seed)


def _age_from_dob(dob: Optional[str]) -> int:
    if not dob:
        return 42
    try:
        birth = date.fromisoformat(dob)
        today = date.today()
        return today.year - birth.year - ((today.month, today.day) < (birth.month, birth.day))
    except ValueError:
        return 42


def _bmi(height_inches: Optional[int], weight_lbs: Optional[int]) -> Optional[float]:
    if height_inches and weight_lbs and height_inches > 0:
        return round((weight_lbs / (height_inches ** 2)) * 703, 1)
    return None


def _evaluate_rules(
    applicant: ApplicantPayload,
    coverage: CoverageRequestPayload,
    rng: random.Random,
) -> list[RuleResultItem]:
    results = []
    lob = coverage.line_of_business
    aid = applicant.applicant_id.upper()

    is_decline = aid.startswith("DECLINE-")
    is_table = aid.startswith("TABLE-")
    is_tobacco = aid.startswith("TOBACCO-")
    is_high = aid.startswith("HIGH-")

    age = _age_from_dob(applicant.dob)

    # ── RULE-LIFE-001: Issue age eligibility ──────────────────────────────────
    max_issue_age = 70 if lob in ("ul", "iul", "gul", "vul") else 75
    if is_decline:
        age = rng.choice([77, 80])
    age_passes = 18 <= age <= max_issue_age
    results.append(RuleResultItem(
        rule_id="RULE-LIFE-001",
        rule_name="Issue Age Eligibility",
        passed=age_passes,
        severity="blocker",
        message=(
            f"Applicant age {age} is outside the eligible issue age range "
            f"(18–{max_issue_age}) for {lob}."
            if not age_passes else
            f"Applicant age {age} is within eligible issue age range for {lob}."
        ),
        cited_section="§2.1 – Eligibility Requirements",
    ))

    # ── RULE-LIFE-002: Build chart (BMI) ─────────────────────────────────────
    height = applicant.height_inches or rng.randint(62, 74)
    weight = applicant.weight_lbs or rng.randint(130, 200)
    if is_table:
        weight = rng.randint(240, 300)
    elif is_decline and age_passes:
        weight = rng.randint(330, 400)
    bmi = _bmi(height, weight)
    bmi_val = bmi or 25.0

    if bmi_val >= 45.0:
        build_severity: Literal["blocker", "warning", "info"] = "blocker"
        build_passes = False
    elif bmi_val >= 35.0:
        build_severity = "warning"
        build_passes = True   # insurable — table rating likely required
    else:
        build_severity = "info"
        build_passes = True

    results.append(RuleResultItem(
        rule_id="RULE-LIFE-002",
        rule_name="Build Chart Eligibility (BMI)",
        passed=build_passes,
        severity=build_severity,
        message=(
            f"BMI {bmi_val} exceeds maximum insurable build threshold. Decline required."
            if not build_passes else
            f"BMI {bmi_val} — "
            + ("elevated; table rating likely required." if bmi_val >= 35 else "within acceptable range.")
        ),
        cited_section="§3.2 – Build Chart and Mortality Tables",
    ))

    # ── RULE-LIFE-003: Financial justification (face amount ≤ 25× income) ────
    income = applicant.annual_income or rng.uniform(60_000, 250_000)
    max_multiplier = 15 if is_high else 25
    max_face = income * max_multiplier
    face_justified = coverage.face_amount <= max_face
    results.append(RuleResultItem(
        rule_id="RULE-LIFE-003",
        rule_name="Financial Justification (Income Multiple)",
        passed=face_justified,
        severity="blocker",
        message=(
            f"Requested face amount ${coverage.face_amount:,.0f} exceeds {max_multiplier}× "
            f"annual income (${income:,.0f}). Maximum justifiable: ${max_face:,.0f}."
            if not face_justified else
            f"Face amount ${coverage.face_amount:,.0f} is within the allowable income multiple."
        ),
        cited_section="§4.1 – Financial Underwriting Guidelines",
    ))

    # ── RULE-LIFE-004: Nicotine / tobacco use classification ─────────────────
    nicotine = applicant.nicotine_status or ("current" if is_tobacco else "never")
    results.append(RuleResultItem(
        rule_id="RULE-LIFE-004",
        rule_name="Tobacco / Nicotine Use Classification",
        passed=True,   # affects rate class only — not a blocker
        severity="info",
        message=(
            f"Nicotine status: '{nicotine}'. "
            + ("Smoker rate class applies — non-smoker rates not available."
               if nicotine == "current" else
               "Non-smoker rate class confirmed.")
        ),
        cited_section="§3.5 – Tobacco Use Classification",
    ))

    # ── RULE-LIFE-005: Hazardous activities ──────────────────────────────────
    hazardous = list(applicant.hazardous_activities)
    if is_decline and age_passes and face_justified and build_passes:
        hazardous = rng.sample(
            ["base_jumping", "solo_high_altitude_mountaineering", "cave_diving"],
            k=rng.randint(1, 2),
        )

    excluded_activities = {"base_jumping", "solo_high_altitude_mountaineering", "cave_diving"}
    blocked_found = [a for a in hazardous if a in excluded_activities]
    haz_passes = len(blocked_found) == 0

    results.append(RuleResultItem(
        rule_id="RULE-LIFE-005",
        rule_name="Hazardous Activity Exclusion / Flat Extra",
        passed=haz_passes,
        severity="blocker" if blocked_found else ("warning" if hazardous else "info"),
        message=(
            f"Excluded hazardous activities on file: {blocked_found}. Decline required."
            if not haz_passes else
            (f"Hazardous activities noted: {hazardous}. Flat extra or exclusion rider may apply."
             if hazardous else "No hazardous activities reported.")
        ),
        cited_section="§5.3 – Hazardous Occupation and Activity Guidelines",
    ))

    # ── RULE-LIFE-006: Minimum face amount ────────────────────────────────────
    min_face = 25_000.0
    min_passes = coverage.face_amount >= min_face
    results.append(RuleResultItem(
        rule_id="RULE-LIFE-006",
        rule_name="Minimum Face Amount",
        passed=min_passes,
        severity="blocker",
        message=(
            f"Requested face amount ${coverage.face_amount:,.0f} is below the "
            f"minimum ${min_face:,.0f} required to issue a policy."
            if not min_passes else
            f"Face amount ${coverage.face_amount:,.0f} meets the minimum requirement."
        ),
        cited_section="§2.3 – Coverage Amount Limits",
    ))

    # ── RULE-LIFE-007: Large face amount — senior underwriter review ──────────
    senior_threshold = 2_000_000.0 if is_high else 5_000_000.0
    needs_senior_review = coverage.face_amount > senior_threshold
    results.append(RuleResultItem(
        rule_id="RULE-LIFE-007",
        rule_name="Large Face Amount — Senior Underwriter Review",
        passed=not needs_senior_review,
        severity="warning",
        message=(
            f"Face amount ${coverage.face_amount:,.0f} exceeds ${senior_threshold:,.0f}. "
            "Senior underwriter review and financial documentation required before binding."
            if needs_senior_review else
            f"Face amount ${coverage.face_amount:,.0f} is within standard review limits."
        ),
        cited_section="§4.3 – Jumbo and Super-Jumbo Limits",
    ))

    # ── RULE-LIFE-008: Term period age-at-expiry ──────────────────────────────
    if lob == "term_life" and coverage.benefit_period_years:
        age_at_expiry = age + coverage.benefit_period_years
        expiry_passes = age_at_expiry <= 80
        results.append(RuleResultItem(
            rule_id="RULE-LIFE-008",
            rule_name="Term Period Age-at-Expiry Limit",
            passed=expiry_passes,
            severity="blocker",
            message=(
                f"Term would expire at age {age_at_expiry}, exceeding the maximum expiry "
                "age of 80. Reduce the term period or consider a permanent product."
                if not expiry_passes else
                f"Term expires at age {age_at_expiry}, within the maximum expiry age of 80."
            ),
            cited_section="§2.4 – Term Period Eligibility",
        ))

    return results


@router.post("/rules/validate", response_model=RulesValidationResponse)
async def validate_rules(request: RulesValidationRequest) -> RulesValidationResponse:
    rng = _seed(request.applicant.applicant_id)
    results = _evaluate_rules(request.applicant, request.coverage_request, rng)

    passed = sum(1 for r in results if r.passed)
    failed = len(results) - passed
    blocker_failed = any(not r.passed and r.severity == "blocker" for r in results)

    return RulesValidationResponse(
        applicant_id=request.applicant.applicant_id,
        line_of_business=request.coverage_request.line_of_business,
        rules_evaluated=len(results),
        passed=passed,
        failed=failed,
        blocker_failed=blocker_failed,
        results=results,
        evaluated_at=datetime.now(timezone.utc).isoformat(),
    )
