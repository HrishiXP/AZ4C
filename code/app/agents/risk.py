"""Risk and fraud specialist: duplicates, vendor status, bank changes, missing docs."""
from __future__ import annotations

from datetime import date
from typing import Any

from .base import BaseAgent
from .schemas import RISK_SCHEMA


class RiskAgent(BaseAgent):
    name = "risk"
    title = "the risk and fraud specialist"
    allowed_tools = [
        "triage_invoice",
        "get_invoice",
        "get_vendor",
        "find_prior_invoices",
        "get_purchase_order",
        "get_goods_receipts",
        "get_payments",
    ]
    output_schema = RISK_SCHEMA
    max_steps = 5

    def mock_finding(self, task: str, shared: dict[str, Any]) -> dict[str, Any]:
        invoice_id = self.context.invoice_id
        triage = self.tools.execute(
            "triage_invoice", {"invoice_id": invoice_id}, agent=self.name, trace=self.trace, allowed=set(self.allowed_tools)
        )
        invoice = triage.get("invoice") or {}
        self.invoice_total = invoice.get("total")
        vendor_id = invoice.get("vendor_id", "")
        vendor_result = self.tools.execute(
            "get_vendor",
            {"vendor_id": vendor_id},
            agent=self.name,
            trace=self.trace,
            allowed=set(self.allowed_tools),
        )
        vendor = vendor_result.get("vendor") if vendor_result.get("ok") else None
        prior = self.tools.execute(
            "find_prior_invoices",
            {"invoice_id": invoice_id},
            agent=self.name,
            trace=self.trace,
            allowed=set(self.allowed_tools),
        )
        candidates = []
        for candidate in prior.get("candidates", []):
            paid_before = any(day <= invoice.get("invoice_date", "") for day in candidate.get("paid_on", []))
            if candidate.get("recorded_before_this_invoice") or paid_before:
                candidates.append(candidate)

        po_found = bool(triage.get("po"))
        grn_found = int(triage.get("grn_count", 0)) > 0

        bank_changed_on = vendor.get("bank_account_changed_on") if vendor else None
        bank_change_days: int | None = None
        if bank_changed_on and invoice.get("invoice_date"):
            try:
                bank_change_days = (
                    date.fromisoformat(invoice["invoice_date"]) - date.fromisoformat(bank_changed_on)
                ).days
            except ValueError:
                bank_change_days = None

        findings: set[str] = set()
        if candidates:
            findings.add("DUPLICATE")
        if vendor and vendor.get("status") == "blocked":
            findings.add("VENDOR_BLOCKED")
        if (
            bank_change_days is not None
            and 0 <= bank_change_days <= 30
            and float(invoice.get("total", 0)) > 500_000
        ):
            findings.add("BANK_CHANGE_RISK")
        if not po_found:
            findings.add("UNKNOWN_PO")
        if po_found and not grn_found:
            findings.add("MISSING_GRN")

        order = ["DUPLICATE", "VENDOR_BLOCKED", "BANK_CHANGE_RISK", "UNKNOWN_PO", "MISSING_GRN"]
        ordered = [reason for reason in order if reason in findings]

        parts = []
        if candidates:
            first = candidates[0]
            parts.append(
                f"Possible duplicate of {first['invoice_id']} ({first['vendor_invoice_no']}, "
                f"{first['invoice_date']}, ₹{first['total']:,.2f})."
            )
        if vendor and vendor.get("status") == "blocked":
            parts.append(f"Vendor {vendor_id} is blocked.")
        if "BANK_CHANGE_RISK" in findings:
            parts.append(
                f"Bank account changed on {bank_changed_on}, {bank_change_days} days before the invoice, "
                f"and the total is above ₹5,00,000."
            )
        if not po_found:
            parts.append(f"{invoice.get('po_id')} does not exist.")
        if po_found and not grn_found:
            parts.append(f"No goods receipt is recorded for {invoice.get('po_id')}.")
        if not parts:
            parts.append("No duplicate, blocked-vendor, bank-change or missing-document risk found.")
        return {
            "vendor_status": vendor.get("status") if vendor else None,
            "bank_changed_on": bank_changed_on,
            "bank_change_days": bank_change_days,
            "po_found": po_found,
            "grn_found": grn_found,
            "duplicate_candidates": candidates,
            "findings": ordered,
            "summary": " ".join(parts),
            "confidence": 0.93,
        }
