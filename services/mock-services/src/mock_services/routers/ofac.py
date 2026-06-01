"""
Mock OFAC sanctions screening endpoint.

CRITICAL: OFAC failure is a terminal workflow condition (see CLAUDE.md §LangGraph).
This mock supports three states:
  1. Clean:   applicant is not on any sanctions list (default)
  2. Match:   applicant_id starts with "OFAC-" OR name contains "SANCTIONED"
  3. Error:   applicant_id starts with "OFAC-ERROR-" → returns HTTP 503
              Used to test the terminal failure path in the agent workflow.
"""

from datetime import datetime, timezone
from typing import Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

router = APIRouter(prefix="/ofac", tags=["OFAC Screening"])


class OFACScreenRequest(BaseModel):
    applicant_id: str
    name: str
    dob: Optional[str] = None
    address: Optional[str] = None


class SDNMatchDetail(BaseModel):
    list_name: str       # "SDN", "OFAC-consolidated", etc.
    match_score: float   # 0.0–1.0
    matched_name: str
    reason: str


class OFACScreenResponse(BaseModel):
    screened: bool
    match_found: bool
    match_details: Optional[SDNMatchDetail] = None
    screen_id: str
    screened_at: str
    list_version: str


def _make_screen_id(applicant_id: str) -> str:
    ts = datetime.now(timezone.utc).strftime("%Y%m%d")
    return f"SCR-{ts}-{applicant_id[:8].upper().replace('-', '')}"


@router.post("/screen", response_model=OFACScreenResponse)
async def screen_applicant(request: OFACScreenRequest) -> OFACScreenResponse:
    aid = request.applicant_id.upper()

    # Simulate service unavailability — used to test terminal failure path
    if aid.startswith("OFAC-ERROR-"):
        raise HTTPException(
            status_code=503,
            detail={
                "error": "ofac_service_unavailable",
                "message": "OFAC screening service is temporarily unavailable.",
            },
        )

    # Determine match
    name_hit = "SANCTIONED" in request.name.upper()
    id_hit = aid.startswith("OFAC-") and not aid.startswith("OFAC-ERROR-")
    match_found = name_hit or id_hit

    match_details = None
    if match_found:
        matched_name = request.name if name_hit else f"MOCK SDN ENTITY {request.applicant_id}"
        match_details = SDNMatchDetail(
            list_name="SDN",
            match_score=0.97 if id_hit else 0.85,
            matched_name=matched_name,
            reason="Name and identifier match on Specially Designated Nationals list",
        )

    return OFACScreenResponse(
        screened=True,
        match_found=match_found,
        match_details=match_details,
        screen_id=_make_screen_id(request.applicant_id),
        screened_at=datetime.now(timezone.utc).isoformat(),
        list_version="SDN-2024-Q1",
    )
