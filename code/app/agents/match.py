"""Three-way match specialist: invoice lines against PO and goods receipt."""
from __future__ import annotations

from typing import Any

from .base import BaseAgent
from .schemas import MATCH_SCHEMA

PRICE_BAND = 2.0


class MatchAgent(BaseAgent):
    name = "match"
    title = "the three-way match specialist"
    allowed_tools = [
        "triage_invoice",
        "get_invoice",
        "get_invoice_lines",
        "get_purchase_order",
        "get_goods_receipts",
        "get_item",
        "read_vendor_agreement",
    ]
    output_schema = MATCH_SCHEMA
    max_steps = 5

    def mock_finding(self, task: str, shared: dict[str, Any]) -> dict[str, Any]:
        invoice_id = self.context.invoice_id
        triage = self.tools.execute(
            "triage_invoice", {"invoice_id": invoice_id}, agent=self.name, trace=self.trace, allowed=set(self.allowed_tools)
        )
        invoice = triage.get("invoice") or {}
        invoice_date = invoice.get("invoice_date", "")
        lines = self.tools.execute(
            "get_invoice_lines",
            {"invoice_id": invoice_id},
            agent=self.name,
            trace=self.trace,
            allowed=set(self.allowed_tools),
        ).get("lines", [])
        po_id = invoice.get("po_id", "")
        po_result = self.tools.execute(
            "get_purchase_order",
            {"po_id": po_id},
            agent=self.name,
            trace=self.trace,
            allowed=set(self.allowed_tools),
        )
        po = po_result.get("po") if po_result.get("ok") else None
        po_lines = {line["line_no"]: line for line in po_result.get("lines", [])} if po else {}
        grn_result = self.tools.execute(
            "get_goods_receipts",
            {"po_id": po_id},
            agent=self.name,
            trace=self.trace,
            allowed=set(self.allowed_tools),
        ) if po else {"ok": False, "receipts": []}
        receipts = grn_result.get("receipts", []) if grn_result.get("ok") else []

        received: dict[int, int] = {}
        for receipt in receipts:
            for grn_line in receipt.get("lines", []):
                received[grn_line["po_line_no"]] = received.get(grn_line["po_line_no"], 0) + int(
                    grn_line["qty_received"]
                )

        agreement_result = self.tools.execute(
            "read_vendor_agreement",
            {"vendor_id": invoice.get("vendor_id", "")},
            agent=self.name,
            trace=self.trace,
            allowed=set(self.allowed_tools),
        )
        agreements = agreement_result.get("agreements", [])

        line_results: list[dict[str, Any]] = []
        findings: set[str] = set()
        for line in lines:
            item_result = self.tools.execute(
                "get_item",
                {"item_code": line["item_code"]},
                agent=self.name,
                trace=self.trace,
                allowed=set(self.allowed_tools),
            )
            item = item_result.get("item") if item_result.get("ok") else None
            po_line = po_lines.get(line["po_line_no"])

            qty_received = received.get(line["po_line_no"]) if receipts else None
            qty_ok: bool | None = None
            if receipts:
                qty_ok = int(line["qty"]) <= int(qty_received or 0)
                if not qty_ok:
                    findings.add("QTY_SHORT")

            expected_price: float | None = None
            price_source = "no_purchase_order"
            if po:
                applicable = [
                    a
                    for a in agreements
                    if a.get("signed")
                    and a.get("item_code") == line["item_code"]
                    and a.get("effective_from", "") <= invoice_date
                ]
                if applicable:
                    agreement = max(applicable, key=lambda a: a["effective_from"])
                    expected_price = float(agreement["revised_price"])
                    price_source = f"signed_agreement:{agreement['agreement_id']}"
                elif po_line:
                    expected_price = float(po_line["unit_price"])
                    price_source = "purchase_order"

            price_ok: bool | None = None
            price_delta_pct: float | None = None
            if expected_price and expected_price > 0:
                price_delta_pct = (float(line["unit_price"]) - expected_price) / expected_price * 100.0
                price_ok = abs(price_delta_pct) <= PRICE_BAND + 1e-9
                if not price_ok:
                    findings.add("PRICE_VARIANCE")
            elif po and po_line is None:
                price_ok = False
                findings.add("PRICE_VARIANCE")

            expected_gst_rate = item.get("gst_rate") if item else None
            rate_ok = expected_gst_rate is not None and int(line["gst_rate"]) == int(expected_gst_rate)
            expected_line_gst = round(float(line["line_amount"]) * float(line["gst_rate"]) / 100.0, 2)
            amount_ok = abs(float(line["gst_amount"]) - expected_line_gst) <= 1.0
            gst_ok = rate_ok and amount_ok
            if not gst_ok:
                findings.add("GST_MISMATCH")

            flags = []
            if qty_ok is False:
                flags.append("QTY_SHORT")
            if price_ok is False:
                flags.append("PRICE_VARIANCE")
            if not gst_ok:
                flags.append("GST_MISMATCH")

            line_results.append(
                {
                    "line_id": line["line_id"],
                    "po_line_no": line["po_line_no"],
                    "item_code": line["item_code"],
                    "qty_invoiced": line["qty"],
                    "qty_received": qty_received,
                    "qty_ok": qty_ok,
                    "unit_price": float(line["unit_price"]),
                    "expected_price": expected_price,
                    "price_source": price_source,
                    "price_delta_pct": round(price_delta_pct, 4) if price_delta_pct is not None else None,
                    "price_ok": price_ok,
                    "gst_rate": line["gst_rate"],
                    "expected_gst_rate": expected_gst_rate,
                    "gst_ok": gst_ok,
                    "flags": flags,
                }
            )

        if not po:
            findings.add("UNKNOWN_PO")
        elif not receipts:
            findings.add("MISSING_GRN")

        order = ["UNKNOWN_PO", "MISSING_GRN", "QTY_SHORT", "PRICE_VARIANCE", "GST_MISMATCH"]
        ordered = [reason for reason in order if reason in findings]
        if not po:
            summary = f"{po_id} is not in the purchase order master, so no line can be matched."
        elif not receipts:
            summary = (
                f"{po_id} has no goods receipt, so quantity cannot be confirmed. "
                f"Price and GST were still checked on {len(line_results)} line(s)."
            )
        elif ordered:
            summary = (
                f"Matched {len(line_results)} line(s) against {po_id} and "
                f"{', '.join(r['grn_id'] for r in receipts)}. Issues: {', '.join(ordered)}."
            )
        else:
            summary = (
                f"All {len(line_results)} line(s) match {po_id} and "
                f"{', '.join(r['grn_id'] for r in receipts)} on quantity, price and GST."
            )
        return {
            "po_found": bool(po),
            "grn_found": bool(receipts),
            "lines": line_results,
            "findings": ordered,
            "summary": summary,
            "confidence": 0.94,
        }
