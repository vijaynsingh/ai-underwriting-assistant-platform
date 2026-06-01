"""
Financial justification and STOLI risk tool client — life insurance edition.

STOLI (Stranger-Originated Life Insurance) is the primary financial fraud vector
in life underwriting. A high STOLI score adds to risk_flags and may trigger
human review, but does not on its own constitute a terminal failure.
"""

from __future__ import annotations

from underwriting_agent.tools.base import BaseToolClient, ToolResult


class FinancialReviewClient(BaseToolClient):
    _api_name = "financial_review"

    async def assess(self, applicant_id: str, application_data: dict) -> ToolResult:  # type: ignore[type-arg]
        return await self._post("/financial-review", {
            "applicant_id": applicant_id,
            **{k: v for k, v in application_data.items()
               if k in ("application_id", "face_amount", "annual_income", "line_of_business")},
        })
