"""Writes to the mock system. Nothing here runs until a decision is final."""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from . import config
from .data import DataStore

STATUS = {"pay": "paid", "hold": "held", "escalate": "escalated"}

REASON_PHRASE = {
    "CLEAN_MATCH": "a clean match",
    "QTY_SHORT": "a quantity shortfall",
    "PRICE_VARIANCE": "a price variance outside the 2% band",
    "GST_MISMATCH": "a GST mismatch",
    "MISSING_GRN": "a missing goods receipt",
    "DUPLICATE": "a possible duplicate invoice",
    "VENDOR_BLOCKED": "the vendor's blocked status",
    "BANK_CHANGE_RISK": "a recent bank-account change",
    "UNKNOWN_PO": "an unknown purchase order",
}

WHAT_TO_SEND = {
    "QTY_SHORT": "a credit note for the short quantity, or proof of delivery for the missing units",
    "PRICE_VARIANCE": (
        "a corrected invoice at the agreed price, or a signed price revision effective on or before the "
        "invoice date"
    ),
    "GST_MISMATCH": "a corrected invoice showing the item-master GST rate and recalculated GST",
    "MISSING_GRN": "proof of delivery so that stores can post the goods receipt; we will release the invoice once the GRN is recorded",
}


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _inr(value: float | None) -> str:
    if value is None:
        return "n/a"
    return f"₹{value:,.2f}"


def _flags_for(line: dict[str, Any]) -> list[str]:
    if line.get("flags"):
        return list(line["flags"])
    flags = []
    if line.get("qty_ok") is False:
        flags.append("QTY_SHORT")
    if line.get("price_ok") is False:
        flags.append("PRICE_VARIANCE")
    if line.get("gst_ok") is False or line.get("gst_rate_ok") is False or line.get("gst_amount_ok") is False:
        flags.append("GST_MISMATCH")
    return flags


def _line_detail(line: dict[str, Any], flags: list[str]) -> str:
    bits = []
    if "QTY_SHORT" in flags:
        received = line.get("qty_received")
        short = (line.get("qty_invoiced") or 0) - (received or 0)
        bits.append(
            f"invoiced quantity {line.get('qty_invoiced')}, GRN records {received} (short by {short})"
        )
    if "PRICE_VARIANCE" in flags:
        delta = line.get("price_delta_pct")
        delta_text = f" ({delta:+.2f}%)" if isinstance(delta, (int, float)) else ""
        bits.append(
            f"unit price {_inr(line.get('unit_price'))}, expected {_inr(line.get('expected_price'))}{delta_text}"
        )
    if "GST_MISMATCH" in flags:
        bits.append(
            f"GST rate {line.get('gst_rate')}% vs item master {line.get('expected_gst_rate')}%, "
            f"GST {_inr(line.get('gst_amount'))} vs expected {_inr(line.get('expected_gst_amount'))}"
        )
    return "; ".join(bits)


def build_vendor_email(result: dict[str, Any], store: DataStore) -> str:
    invoice_id = result.get("invoice_id") or (result.get("citations") or [""])[0]
    invoice = store.get_invoice(invoice_id) or {}
    vendor = store.get_vendor(invoice.get("vendor_id", "")) or {}
    reason = result.get("reason_code", "")
    other = result.get("other_reasons", [])
    reasons = [reason] + [r for r in other if r in WHAT_TO_SEND]
    affected_flags = [r for r in reasons if r in {"QTY_SHORT", "PRICE_VARIANCE", "GST_MISMATCH"}]
    affected_lines = [
        line
        for line in result.get("lines", [])
        if any(flag in _flags_for(line) for flag in affected_flags)
    ]

    subject = (
        f"Invoice {invoice.get('vendor_invoice_no', invoice_id)} against {invoice.get('po_id', '')} "
        f"held for review ({reason})"
    )
    lines = [
        f"**To:** {vendor.get('name', invoice.get('vendor_id', 'Vendor'))} (Accounts Team)",
        "**From:** ap@kestrel-auto.example.com",
        f"**Date:** {datetime.now(timezone.utc).date().isoformat()}",
        f"**Subject:** {subject}",
        "",
        "Dear Accounts Team,",
        "",
        (
            f"We have reviewed invoice {invoice.get('vendor_invoice_no', invoice_id)} dated "
            f"{invoice.get('invoice_date', '')} (Kestrel reference {invoice_id}) against purchase order "
            f"{invoice.get('po_id', '')} for {_inr(invoice.get('total'))}. The invoice is on hold for "
            f"{REASON_PHRASE.get(reason, reason)}."
        ),
        "",
    ]
    if affected_lines:
        lines.append("Affected lines:")
        lines.append("")
        for line in affected_lines:
            flags = [flag for flag in _flags_for(line) if flag in affected_flags]
            detail = _line_detail(line, flags)
            lines.append(
                f"- {line.get('line_id', 'line')} ({line.get('item_code', '')}, "
                f"{line.get('description', '')}): {detail}"
            )
        lines.append("")
    what = []
    for item in reasons:
        if item in WHAT_TO_SEND and WHAT_TO_SEND[item] not in what:
            what.append(WHAT_TO_SEND[item])
    if what:
        lines.append("Please send " + "; or ".join(what) + ".")
    else:
        lines.append("Please send the missing document or correction so that we can release the invoice.")
    lines += [
        "",
        (
            "We will release the invoice once the goods receipt is posted and the three-way match is complete."
            if reason == "MISSING_GRN"
            else "We will release the invoice once the correction is received and the three-way match is complete."
        ),
        "",
        "Regards,",
        "Accounts Payable",
        "Kestrel Auto Components Pvt Ltd",
        "",
        "*This is a mock email written to mock_system/outbox; it was not sent.*",
        "",
    ]
    return "\n".join(lines)


def write_decision(result: dict[str, Any], store: DataStore, *, run_id: str | None = None) -> list[dict[str, Any]]:
    """Write the ERP status line and, for a hold, the vendor email."""
    mock_dir = config.mock_system_dir()
    mock_dir.mkdir(parents=True, exist_ok=True)
    writes: list[dict[str, Any]] = []

    invoice_id = None
    for candidate in result.get("citations", []):
        if str(candidate).startswith("INV-"):
            invoice_id = str(candidate)
            break
    invoice_id = result.get("invoice_id") or invoice_id
    if not invoice_id:
        raise ValueError("result has no invoice id to save")

    status = STATUS.get(result.get("decision", ""), result.get("decision", "unknown"))
    record = {
        "invoice_id": invoice_id,
        "status": status,
        "reason": result.get("reason_code"),
        "time": _utc_now(),
        "run_id": run_id or result.get("trace_id"),
        "decision": result.get("decision"),
        "other_reasons": result.get("other_reasons", []),
        "approval": (result.get("approval") or {}).get("status"),
    }
    erp_path = mock_dir / "erp_payment_status.jsonl"
    with erp_path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, ensure_ascii=False) + "\n")
    writes.append({"path": "mock_system/erp_payment_status.jsonl", "record": record})

    if result.get("decision") == "hold":
        outbox = mock_dir / "outbox"
        outbox.mkdir(parents=True, exist_ok=True)
        email_path = outbox / f"{invoice_id}.md"
        email_path.write_text(build_vendor_email(result, store), encoding="utf-8")
        writes.append({"path": f"mock_system/outbox/{invoice_id}.md", "bytes": email_path.stat().st_size})

    return writes
