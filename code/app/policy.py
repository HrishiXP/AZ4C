"""Deterministic application of AP-POL 4.2 to one invoice.

This module is deliberately boring: it is the authoritative calculator that
the agents must agree with. The LLM agents plan the work, read documents and
explain the result, but no model is allowed to invent a quantity, price or tax
rate. Every number below comes from the pack.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from typing import Any

from .data import DataStore, normalize_invoice_no

REASON_ORDER = [
    "DUPLICATE",
    "VENDOR_BLOCKED",
    "BANK_CHANGE_RISK",
    "UNKNOWN_PO",
    "MISSING_GRN",
    "QTY_SHORT",
    "PRICE_VARIANCE",
    "GST_MISMATCH",
]

REASON_DECISION = {
    "CLEAN_MATCH": "pay",
    "QTY_SHORT": "hold",
    "PRICE_VARIANCE": "hold",
    "GST_MISMATCH": "hold",
    "MISSING_GRN": "hold",
    "DUPLICATE": "escalate",
    "VENDOR_BLOCKED": "escalate",
    "BANK_CHANGE_RISK": "escalate",
    "UNKNOWN_PO": "escalate",
}

POLICY_SECTIONS = {
    "CLEAN_MATCH": ["3.1"],
    "QTY_SHORT": ["3.2", "7.1"],
    "PRICE_VARIANCE": ["3.3", "3.4", "7.1"],
    "GST_MISMATCH": ["3.5", "7.1"],
    "DUPLICATE": ["4.1", "7.1"],
    "BANK_CHANGE_RISK": ["5.1", "7.1"],
    "VENDOR_BLOCKED": ["5.2", "7.1"],
    "MISSING_GRN": ["6.1", "7.1"],
    "UNKNOWN_PO": ["6.2", "7.1"],
}

APPROVAL_THRESHOLD = 500_000.0
PRICE_BAND_PCT = 2.0
BANK_CHANGE_DAYS = 30
DUPLICATE_DATE_DAYS = 7


def inr(value: float | int | None) -> str:
    """Format a number as Indian rupees with Indian digit grouping."""
    if value is None:
        return "n/a"
    negative = value < 0
    value = abs(float(value))
    whole, _, paise = f"{value:.2f}".partition(".")
    if len(whole) > 3:
        last3, rest = whole[-3:], whole[:-3]
        groups: list[str] = []
        while len(rest) > 2:
            groups.insert(0, rest[-2:])
            rest = rest[:-2]
        if rest:
            groups.insert(0, rest)
        whole = ",".join(groups) + "," + last3
    return f"{'-' if negative else ''}₹{whole}.{paise}"


def pct(value: float | None) -> str:
    if value is None:
        return "n/a"
    return f"{value:+.2f}%"


@dataclass
class PolicyResult:
    invoice_id: str
    decision: str
    reason_code: str
    other_reasons: list[str]
    amount: float | None
    citations: list[str]
    needs_human: bool
    lines: list[dict[str, Any]]
    checks: dict[str, Any]
    explanation: str
    warnings: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {
            "invoice_id": self.invoice_id,
            "decision": self.decision,
            "reason_code": self.reason_code,
            "other_reasons": self.other_reasons,
            "amount": self.amount,
            "citations": self.citations,
            "needs_human": self.needs_human,
            "lines": self.lines,
            "checks": self.checks,
            "explanation": self.explanation,
            "warnings": self.warnings,
        }


class PolicyEngine:
    def __init__(self, store: DataStore) -> None:
        self.store = store

    def evaluate(self, invoice_id: str) -> PolicyResult:
        inv = self.store.get_invoice(invoice_id)
        if not inv:
            return PolicyResult(
                invoice_id=invoice_id,
                decision="escalate",
                reason_code="UNKNOWN_PO",
                other_reasons=[],
                amount=None,
                citations=[invoice_id, "AP-POL#6.2"],
                needs_human=True,
                lines=[],
                checks={"invoice": {"found": False}},
                explanation=f"Invoice {invoice_id} was not found in the invoice register, so no payment can be checked.",
                warnings=["invoice_not_found"],
            )

        vendor = self.store.get_vendor(inv["vendor_id"]) or {}
        po = self.store.get_purchase_order(inv["po_id"])
        po_lines = self.store.get_po_lines(inv["po_id"]) if po else []
        po_by_line = {line["line_no"]: line for line in po_lines}
        receipts = self.store.get_goods_receipts(inv["po_id"]) if po else []
        invoice_lines = self.store.get_invoice_lines(invoice_id)
        items = self.store.get_items(line["item_code"] for line in invoice_lines)
        warnings: list[str] = []

        checks: dict[str, Any] = {
            "invoice": {"found": True, "invoice_id": invoice_id, "total": inv["total"]},
            "vendor": {
                "vendor_id": inv["vendor_id"],
                "name": vendor.get("name"),
                "status": vendor.get("status"),
            },
            "po": {"found": bool(po), "po_id": inv["po_id"]},
            "grn": {"found": bool(receipts), "grn_ids": [r["grn_id"] for r in receipts]},
        }

        # ---------------------------------------------------------- duplicate
        duplicate = self._check_duplicate(inv, vendor)
        checks["duplicate"] = duplicate

        # ------------------------------------------------------ vendor status
        vendor_blocked = bool(vendor.get("status") == "blocked")
        checks["vendor_blocked"] = {
            "failed": vendor_blocked,
            "status": vendor.get("status"),
            "vendor_id": inv["vendor_id"],
        }
        if not vendor:
            warnings.append("vendor_not_found")

        # --------------------------------------------------------- bank change
        bank_change = self._check_bank_change(inv, vendor)
        checks["bank_change"] = bank_change

        # ---------------------------------------------------------- PO / GRN
        checks["po"]["vendor_matches"] = bool(po and po.get("vendor_id") == inv["vendor_id"])
        if po and po.get("vendor_id") != inv["vendor_id"]:
            warnings.append("po_vendor_mismatch")
        if po and po.get("po_date") and inv["invoice_date"] < po["po_date"]:
            warnings.append("invoice_before_po")

        received_by_po_line: dict[int, int] = {}
        grn_items_by_po_line: dict[int, set[str]] = {}
        for receipt in receipts:
            for grn_line in receipt["lines"]:
                line_no = grn_line["po_line_no"]
                received_by_po_line[line_no] = received_by_po_line.get(line_no, 0) + int(
                    grn_line["qty_received"]
                )
                grn_items_by_po_line.setdefault(line_no, set()).add(grn_line["item_code"])
        checks["grn"]["received_by_po_line"] = received_by_po_line
        checks["grn"]["received_date"] = receipts[0]["received_date"] if receipts else None
        if receipts and inv["invoice_date"] < receipts[0]["received_date"]:
            warnings.append("invoice_before_grn")

        # ---------------------------------------------------------- line checks
        line_results: list[dict[str, Any]] = []
        short_lines: list[dict[str, Any]] = []
        price_variances: list[dict[str, Any]] = []
        gst_issues: list[dict[str, Any]] = []
        used_agreements: list[str] = []

        for line in invoice_lines:
            item = items.get(line["item_code"]) or {}
            po_line = po_by_line.get(line["po_line_no"])
            qty_received = received_by_po_line.get(line["po_line_no"]) if receipts else None
            qty_ok: bool | None = None
            if receipts:
                qty_ok = int(line["qty"]) <= int(qty_received or 0)
                if not qty_ok:
                    short_lines.append(
                        {
                            "line_id": line["line_id"],
                            "po_line_no": line["po_line_no"],
                            "item_code": line["item_code"],
                            "qty_invoiced": line["qty"],
                            "qty_received": int(qty_received or 0),
                            "shortfall": int(line["qty"]) - int(qty_received or 0),
                        }
                    )
                if line["item_code"] not in grn_items_by_po_line.get(line["po_line_no"], set()):
                    warnings.append(f"grn_item_mismatch:{line['line_id']}")

            agreement = self.store.effective_agreement(
                inv["vendor_id"], line["item_code"], inv["invoice_date"]
            )
            future_agreement = self.store.agreement_for_item(inv["vendor_id"], line["item_code"])
            if po is None:
                # No PO exists: AP-POL 6.2 already covers this. There is no
                # agreed price to compare against, so do not invent a variance.
                expected_price = None
                price_source = "no_purchase_order"
            elif agreement:
                expected_price = float(agreement.revised_price)
                price_source = "signed_agreement"
                used_agreements.append(agreement.agreement_id)
            elif po_line:
                expected_price = float(po_line["unit_price"])
                price_source = "purchase_order"
                if future_agreement:
                    warnings.append(
                        f"agreement_not_yet_effective:{future_agreement.agreement_id}:{future_agreement.effective_from}"
                    )
            else:
                expected_price = None
                price_source = "missing_po_line"

            price_delta_pct: float | None = None
            price_ok: bool | None = None
            if expected_price and expected_price > 0:
                price_delta_pct = (float(line["unit_price"]) - expected_price) / expected_price * 100.0
                price_ok = abs(price_delta_pct) <= PRICE_BAND_PCT + 1e-9
            elif po is not None and po_line is None:
                price_ok = False

            if price_ok is False:
                price_variances.append(
                    {
                        "line_id": line["line_id"],
                        "po_line_no": line["po_line_no"],
                        "item_code": line["item_code"],
                        "unit_price": float(line["unit_price"]),
                        "expected_price": expected_price,
                        "delta_pct": round(price_delta_pct, 4) if price_delta_pct is not None else None,
                        "price_source": price_source,
                        "agreement_id": agreement.agreement_id if agreement else None,
                        "reason": "po_line_missing" if expected_price is None else "outside_2pct_band",
                    }
                )

            expected_gst_rate = item.get("gst_rate")
            gst_rate_ok: bool | None = None
            if expected_gst_rate is not None:
                gst_rate_ok = int(line["gst_rate"]) == int(expected_gst_rate)
                if not gst_rate_ok:
                    gst_issues.append(
                        {
                            "line_id": line["line_id"],
                            "issue": "rate",
                            "invoiced": line["gst_rate"],
                            "expected": expected_gst_rate,
                        }
                    )
            else:
                gst_issues.append(
                    {"line_id": line["line_id"], "issue": "item_not_found", "item_code": line["item_code"]}
                )

            expected_line_gst = round(float(line["line_amount"]) * float(line["gst_rate"]) / 100.0, 2)
            gst_amount_ok = abs(float(line["gst_amount"]) - expected_line_gst) <= 1.0
            if not gst_amount_ok:
                gst_issues.append(
                    {
                        "line_id": line["line_id"],
                        "issue": "line_gst_amount",
                        "invoiced": line["gst_amount"],
                        "expected": expected_line_gst,
                    }
                )

            calculated_line_amount = round(float(line["qty"]) * float(line["unit_price"]), 2)
            if abs(calculated_line_amount - float(line["line_amount"])) > 0.02:
                warnings.append(f"line_amount_math:{line['line_id']}")

            flags: list[str] = []
            if qty_ok is False:
                flags.append("QTY_SHORT")
            if price_ok is False:
                flags.append("PRICE_VARIANCE")
            if not gst_rate_ok or not gst_amount_ok:
                flags.append("GST_MISMATCH")

            line_results.append(
                {
                    "line_id": line["line_id"],
                    "line_no": line["line_no"],
                    "po_line_no": line["po_line_no"],
                    "item_code": line["item_code"],
                    "description": line["description"],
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
                    "gst_rate_ok": gst_rate_ok,
                    "gst_amount": float(line["gst_amount"]),
                    "expected_gst_amount": expected_line_gst,
                    "gst_amount_ok": gst_amount_ok,
                    "line_amount": float(line["line_amount"]),
                    "flags": flags,
                }
            )

        # Header GST and invoice arithmetic.
        line_gst_sum = round(sum(float(line["gst_amount"]) for line in invoice_lines), 2)
        header_gst_ok = abs(float(inv["gst_amount"]) - line_gst_sum) <= 1.0
        if not header_gst_ok:
            gst_issues.append(
                {
                    "line_id": "HEADER",
                    "issue": "header_gst_total",
                    "invoiced": inv["gst_amount"],
                    "expected": line_gst_sum,
                }
            )
        line_subtotal = round(sum(float(line["line_amount"]) for line in invoice_lines), 2)
        if abs(line_subtotal - float(inv["subtotal"])) > 0.02:
            warnings.append("subtotal_math")
        if abs(float(inv["subtotal"]) + float(inv["gst_amount"]) - float(inv["total"])) > 0.02:
            warnings.append("total_math")

        checks["quantity"] = {"failed": bool(short_lines), "short_lines": short_lines}
        checks["price"] = {"failed": bool(price_variances), "variances": price_variances}
        checks["gst"] = {
            "failed": bool(gst_issues),
            "issues": gst_issues,
            "header_gst_ok": header_gst_ok,
            "line_gst_sum": line_gst_sum,
        }
        checks["math"] = {"warnings": sorted(set(warnings))}

        # -------------------------------------------------------------- reasons
        flags_present: list[str] = []
        if duplicate["failed"]:
            flags_present.append("DUPLICATE")
        if vendor_blocked:
            flags_present.append("VENDOR_BLOCKED")
        if bank_change["failed"]:
            flags_present.append("BANK_CHANGE_RISK")
        if not po:
            flags_present.append("UNKNOWN_PO")
        if po and not receipts:
            flags_present.append("MISSING_GRN")
        if short_lines:
            flags_present.append("QTY_SHORT")
        if price_variances:
            flags_present.append("PRICE_VARIANCE")
        if gst_issues:
            flags_present.append("GST_MISMATCH")

        ordered = [reason for reason in REASON_ORDER if reason in flags_present]
        main_reason = ordered[0] if ordered else "CLEAN_MATCH"
        other_reasons = ordered[1:]
        decision = REASON_DECISION[main_reason]
        amount = round(float(inv["total"]), 2)
        needs_human = decision in {"hold", "escalate"} or amount > APPROVAL_THRESHOLD

        citations = self._citations(
            inv=inv,
            vendor=vendor,
            po=po,
            receipts=receipts,
            invoice_lines=invoice_lines,
            duplicate=duplicate,
            agreements=used_agreements,
            main_reason=main_reason,
            other_reasons=other_reasons,
        )

        explanation = self._explain(
            inv=inv,
            vendor=vendor,
            po=po,
            receipts=receipts,
            main_reason=main_reason,
            other_reasons=other_reasons,
            duplicate=duplicate,
            bank_change=bank_change,
            short_lines=short_lines,
            price_variances=price_variances,
            gst_issues=gst_issues,
            line_results=line_results,
        )

        return PolicyResult(
            invoice_id=invoice_id,
            decision=decision,
            reason_code=main_reason,
            other_reasons=other_reasons,
            amount=amount,
            citations=citations,
            needs_human=needs_human,
            lines=line_results,
            checks=checks,
            explanation=explanation,
            warnings=sorted(set(warnings)),
        )

    # ------------------------------------------------------------------ checks
    def _check_duplicate(self, inv: dict[str, Any], vendor: dict[str, Any]) -> dict[str, Any]:
        others = self.store.other_invoices_for_vendor(inv["vendor_id"], inv["invoice_id"])
        payments = self.store.get_vendor_payments(inv["vendor_id"])
        paid_on_by_invoice: dict[str, list[str]] = {}
        for payment in payments:
            paid_on_by_invoice.setdefault(payment["invoice_id"], []).append(payment["paid_on"])

        candidates: list[dict[str, Any]] = []
        for other in others:
            if abs(float(other["total"]) - float(inv["total"])) > 0.01:
                continue
            same_number = normalize_invoice_no(other["vendor_invoice_no"]) == normalize_invoice_no(
                inv["vendor_invoice_no"]
            )
            days_apart = abs(
                (date.fromisoformat(inv["invoice_date"]) - date.fromisoformat(other["invoice_date"])).days
            )
            if not (same_number or days_apart <= DUPLICATE_DATE_DAYS):
                continue
            # "already in our books": the other invoice was recorded on or
            # before this invoice's date, or was paid before it arrived.
            other_is_prior = other["invoice_date"] <= inv["invoice_date"]
            if not other_is_prior:
                other_is_prior = any(
                    paid_on <= inv["invoice_date"] for paid_on in paid_on_by_invoice.get(other["invoice_id"], [])
                )
            if not other_is_prior:
                continue
            candidates.append(
                {
                    "invoice_id": other["invoice_id"],
                    "vendor_invoice_no": other["vendor_invoice_no"],
                    "invoice_date": other["invoice_date"],
                    "total": float(other["total"]),
                    "same_normalized_number": same_number,
                    "days_apart": days_apart,
                    "paid_on": paid_on_by_invoice.get(other["invoice_id"], []),
                }
            )
        return {"failed": bool(candidates), "candidates": candidates}

    def _check_bank_change(self, inv: dict[str, Any], vendor: dict[str, Any]) -> dict[str, Any]:
        changed_on = vendor.get("bank_account_changed_on")
        days_before: int | None = None
        if changed_on:
            try:
                days_before = (date.fromisoformat(inv["invoice_date"]) - date.fromisoformat(changed_on)).days
            except ValueError:
                days_before = None
        failed = bool(
            days_before is not None
            and 0 <= days_before <= BANK_CHANGE_DAYS
            and float(inv["total"]) > APPROVAL_THRESHOLD
        )
        return {
            "failed": failed,
            "changed_on": changed_on,
            "days_before_invoice": days_before,
            "threshold": APPROVAL_THRESHOLD,
            "vendor_id": inv["vendor_id"],
        }

    # --------------------------------------------------------------- citations
    def _citations(
        self,
        *,
        inv: dict[str, Any],
        vendor: dict[str, Any],
        po: dict[str, Any] | None,
        receipts: list[dict[str, Any]],
        invoice_lines: list[dict[str, Any]],
        duplicate: dict[str, Any],
        agreements: list[str],
        main_reason: str,
        other_reasons: list[str],
    ) -> list[str]:
        values: list[str] = [inv["invoice_id"]]
        values.extend(line["line_id"] for line in invoice_lines)
        if po:
            values.append(po["po_id"])
        else:
            values.append(inv["po_id"])
        values.extend(receipt["grn_id"] for receipt in receipts)
        if vendor.get("vendor_id"):
            values.append(vendor["vendor_id"])
        values.extend(candidate["invoice_id"] for candidate in duplicate["candidates"])
        values.extend(agreements)
        if self.store.read_vendor_email(inv["invoice_id"]):
            values.append(f"EMAIL-{inv['invoice_id']}")
        for reason in [main_reason, *other_reasons]:
            for section in POLICY_SECTIONS.get(reason, []):
                values.append(f"AP-POL#{section}")
        # Preserve order, remove duplicates.
        return list(dict.fromkeys(str(value) for value in values if value))

    # ------------------------------------------------------------- explanation
    def _explain(
        self,
        *,
        inv: dict[str, Any],
        vendor: dict[str, Any],
        po: dict[str, Any] | None,
        receipts: list[dict[str, Any]],
        main_reason: str,
        other_reasons: list[str],
        duplicate: dict[str, Any],
        bank_change: dict[str, Any],
        short_lines: list[dict[str, Any]],
        price_variances: list[dict[str, Any]],
        gst_issues: list[dict[str, Any]],
        line_results: list[dict[str, Any]],
    ) -> str:
        total = inr(inv["total"])
        po_id = inv["po_id"]
        grn_ids = ", ".join(r["grn_id"] for r in receipts) if receipts else "none"
        extra = ""
        if other_reasons:
            extra = " Other issues found: " + ", ".join(other_reasons) + "."

        if main_reason == "CLEAN_MATCH":
            agreement_note = ""
            used = [line for line in line_results if line["price_source"] == "signed_agreement"]
            if used:
                agreement_note = (
                    f" The price on {', '.join(line['line_id'] for line in used)} follows the signed revision"
                    " on file."
                )
            return (
                f"Invoice {inv['invoice_id']} ({total}) is a clean three-way match against {po_id} and "
                f"{grn_ids}: every line is within the 2% price band, the received quantity covers the "
                f"invoiced quantity, and GST matches the item master.{agreement_note} Released for payment."
            )

        if main_reason == "DUPLICATE":
            cand = duplicate["candidates"][0]
            paid = f" and paid on {cand['paid_on'][0]}" if cand["paid_on"] else ""
            if cand["same_normalized_number"]:
                match_note = (
                    "the vendor invoice number is the same once spaces, dashes, slashes and capitals "
                    f"are ignored (the two invoice dates are {cand['days_apart']} days apart)"
                )
            else:
                match_note = f"the two invoice dates are {cand['days_apart']} days apart (within 7 days)"
            return (
                f"Invoice {inv['invoice_id']} ({total}) repeats vendor invoice {cand['vendor_invoice_no']} "
                f"from {cand['invoice_id']}, recorded on {cand['invoice_date']}{paid}. The totals match and "
                f"{match_note}. Policy 4.1 says never pay a suspected duplicate; escalated to the AP "
                f"manager.{extra}"
            )

        if main_reason == "VENDOR_BLOCKED":
            return (
                f"Vendor {inv['vendor_id']} ({vendor.get('name', 'unknown vendor')}) has status "
                f"'{vendor.get('status', 'unknown')}' in the vendor master. Policy 5.2 says invoices from a "
                f"blocked vendor are never paid by AP; escalated to the AP manager.{extra}"
            )

        if main_reason == "BANK_CHANGE_RISK":
            return (
                f"Vendor {inv['vendor_id']} changed its bank account on {bank_change['changed_on']}, "
                f"{bank_change['days_before_invoice']} days before this invoice, and the invoice total "
                f"{total} is above ₹5,00,000. Policy 5.1 requires the AP manager to confirm the change by "
                f"phone before anything is paid; escalated.{extra}"
            )

        if main_reason == "UNKNOWN_PO":
            return (
                f"The PO number on invoice {inv['invoice_id']} is {po_id}, which does not exist in the "
                f"purchase order master. Policy 6.2 requires escalation rather than assuming the PO exists.{extra}"
            )

        if main_reason == "MISSING_GRN":
            return (
                f"Stores have not recorded a goods receipt for {po_id}. Policy 6.1 says we cannot confirm "
                f"delivery without a GRN, so invoice {inv['invoice_id']} ({total}) is held until the GRN is "
                f"posted.{extra}"
            )

        if main_reason == "QTY_SHORT":
            details = "; ".join(
                f"{s['line_id']} invoices {s['qty_invoiced']} but GRN records {s['qty_received']} "
                f"(short by {s['shortfall']})"
                for s in short_lines
            )
            return (
                f"Quantity mismatch: {details}. Policy 3.2 allows no quantity tolerance, so invoice "
                f"{inv['invoice_id']} ({total}) is held for a credit note or corrected invoice.{extra}"
            )

        if main_reason == "PRICE_VARIANCE":
            details = []
            for variance in price_variances:
                source = (
                    f"signed agreement {variance['agreement_id']}"
                    if variance["agreement_id"]
                    else "the PO price"
                )
                expected = inr(variance["expected_price"]) if variance["expected_price"] is not None else "n/a"
                details.append(
                    f"{variance['line_id']} is billed at {inr(variance['unit_price'])} against {expected} "
                    f"from {source} ({pct(variance['delta_pct'])})"
                )
            return (
                f"Price mismatch: {'; '.join(details)}. Policy 3.3 allows a 2% band around the agreed "
                f"price; this is outside it, so invoice {inv['invoice_id']} ({total}) is held.{extra}"
            )

        if main_reason == "GST_MISMATCH":
            details = []
            for issue in gst_issues:
                if issue["issue"] == "rate":
                    details.append(
                        f"{issue['line_id']} charges {issue['invoiced']}% GST but the item master says "
                        f"{issue['expected']}%"
                    )
                elif issue["issue"] == "header_gst_total":
                    details.append(
                        f"the header GST {inr(issue['invoiced'])} does not equal the line GST total "
                        f"{inr(issue['expected'])}"
                    )
                elif issue["issue"] == "line_gst_amount":
                    details.append(
                        f"{issue['line_id']} GST amount {inr(issue['invoiced'])} does not match its taxable "
                        f"value ({inr(issue['expected'])})"
                    )
                else:
                    details.append(f"{issue['line_id']} has no item-master GST rate")
            return (
                f"GST mismatch: {'; '.join(details)}. Policy 3.5 requires the item-master rate and a GST "
                f"total within ₹1 of the line sum, so invoice {inv['invoice_id']} ({total}) is held for a "
                f"corrected invoice.{extra}"
            )

        return f"Invoice {inv['invoice_id']} ({total}) was reviewed. Decision: {REASON_DECISION.get(main_reason, 'escalate')}."
