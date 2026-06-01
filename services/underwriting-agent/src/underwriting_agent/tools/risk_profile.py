"""
Life insurance risk profiling tool clients — MIB, Rx Check, and Health Profile.

Non-OFAC tool failures are degradable: the workflow continues with the remaining
scores, marks the unavailable tool in risk_flags, and flags in the narrative.
"""

from __future__ import annotations

from underwriting_agent.tools.base import BaseToolClient, ToolResult


class MIBClient(BaseToolClient):
    """MIB (Medical Information Bureau) report — prior medical condition disclosures."""
    _api_name = "mib"

    async def get_mib_report(self, applicant_id: str) -> ToolResult:
        return await self._get(f"/mib/report/{applicant_id}")


class RxCheckClient(BaseToolClient):
    """Rx Check — prescription drug history from pharmacy benefit managers."""
    _api_name = "rx_check"

    async def get_rx_history(self, applicant_id: str) -> ToolResult:
        return await self._get(f"/rx/history/{applicant_id}")


class HealthProfileClient(BaseToolClient):
    """Composite health profile — BMI, nicotine confirmation, condition flags."""
    _api_name = "health_profile"

    async def get_health_profile(self, applicant_id: str) -> ToolResult:
        return await self._get(f"/health-profile/{applicant_id}")
