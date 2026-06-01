"""
Life insurance policy history tool client.

Returns prior life policies, lapse history, replacement flags, and MIB history codes.
Failure is degradable — workflow continues with partial data and flags in narrative.
"""

from __future__ import annotations

from underwriting_agent.tools.base import BaseToolClient, ToolResult


class LifePolicyHistoryClient(BaseToolClient):
    _api_name = "life_history"

    async def get_history(self, applicant_id: str) -> ToolResult:
        return await self._get(f"/life-history/{applicant_id}")
