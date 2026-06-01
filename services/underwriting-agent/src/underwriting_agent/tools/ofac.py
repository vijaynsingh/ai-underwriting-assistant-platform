"""
OFAC sanctions screening tool client.

CRITICAL: OFAC failure is always terminal. We cannot proceed with an underwriting
decision without confirming the applicant is not on a sanctions list. This is a
regulatory requirement in the insurance industry.

Failure modes:
  - match_found=True  → terminal (ofac_hit)
  - HTTP 503 or exhausted retries → terminal (external_api_unavailable)
  - Other 4xx/5xx → terminal (external_api_unavailable)
"""

from __future__ import annotations

from dataclasses import dataclass

from underwriting_agent.tools.base import BaseToolClient, ToolResult


@dataclass
class OFACScreeningResult:
    match_found: bool
    match_score: float
    matched_list: str
    match_details: str
    screened_at: str


class OFACClient(BaseToolClient):
    _api_name = "ofac"

    async def screen(self, applicant_id: str, name: str, date_of_birth: str = "") -> ToolResult:
        return await self._post("/screen", {
            "applicant_id": applicant_id,
            "name": name,
            "date_of_birth": date_of_birth,
        })
