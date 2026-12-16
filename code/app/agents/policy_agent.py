"""Policy specialist: applies AP-POL ordering and writes the decision."""
from __future__ import annotations

from typing import Any

from .base import BaseAgent
from .schemas import POLICY_SCHEMA

SECTION_FOR_REASON = {
    "CLEAN_MATCH": "3.1",
    "QTY_SHORT": "3.2",
    "PRICE_VARIANCE": "3.3",
    "GST_MISMATCH": "3.5",
    "DUPLICATE": "4.1",
    "BANK_CHANGE_RISK": "5.1",
    "VENDOR_BLOCKED": "5.2",
    "MISSING_GRN": "6.1",
    "UNKNOWN_PO": "6.2",
}


class PolicyAgent(BaseAgent):
    name = "policy"
    title = "the AP policy and decision specialist"
    allowed_tools = [
        "run_policy_checks",
        "read_policy",
        "read_policy_section",
        "get_invoice",
    ]
    output_schema = POLICY_SCHEMA
    max_steps = 4

    def mock_finding(self, task: str, shared: dict[str, Any]) -> dict[str, Any]:
        invoice_id = self.context.invoice_id
        checks = self.tools.execute(
            "run_policy_checks",
            {"invoice_id": invoice_id},
            agent=self.name,
            trace=self.trace,
            allowed=set(self.allowed_tools),
        )
        if not checks.get("ok"):
            return {
                "decision": "escalate",
                "reason_code": "UNKNOWN_PO",
                "other_reasons": [],
                "amount": None,
                "needs_human": True,
                "citations": [invoice_id],
                "explanation": f"Could not run the policy checks for {invoice_id}: {checks.get('error')}.",
                "lines": [],
                "confidence": 0.5,
            }
        reason = checks.get("reason_code", "CLEAN_MATCH")
        self.tools.execute(
            "read_policy_section",
            {"section": SECTION_FOR_REASON.get(reason, "7.1")},
            agent=self.name,
            trace=self.trace,
            allowed=set(self.allowed_tools),
        )
        return {
            "decision": checks["decision"],
            "reason_code": reason,
            "other_reasons": checks.get("other_reasons", []),
            "amount": checks.get("amount"),
            "needs_human": checks["needs_human"],
            "citations": checks.get("citations", [invoice_id]),
            "explanation": checks.get("explanation", ""),
            "lines": checks.get("lines", []),
            "confidence": 0.96,
        }
