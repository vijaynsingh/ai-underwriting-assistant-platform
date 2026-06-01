"""
Rules engine tool client.

Posts the full application context to the rules engine and gets back
individual rule results with pass/fail status and severity.

The rules engine is an internal service (backed by DB), so failure is a
retryable DB error. If unavailable after retries, this is a terminal condition
because we cannot determine if any blocker rules are violated.
"""

from __future__ import annotations

from underwriting_agent.tools.base import BaseToolClient, ToolResult


class RulesValidationClient(BaseToolClient):
    _api_name = "rules_engine"

    async def validate(
        self,
        applicant: dict,
        coverage_request: dict,
        risk_scores: list[dict],
        policy_history: dict | None = None,
    ) -> ToolResult:
        return await self._post("/rules/validate", {
            "applicant": applicant,
            "coverage_request": coverage_request,
            "risk_scores": risk_scores,
            "policy_history": policy_history or {},
        })
