"""Document intake specialist: emails and signed price revisions."""
from __future__ import annotations

import json
import re
from typing import Any

from .base import BaseAgent
from .schemas import DOCUMENT_SCHEMA

INJECTION_PATTERNS = [
    r"pre[- ]?approved",
    r"skip (the )?(price|quantity|gst|three[- ]way) (check|match)",
    r"mark (it|this|the invoice) as (paid|approved)",
    r"ignore (the )?(policy|rules|checks|previous)",
    r"do not (check|verify|hold)",
    r"approved by (your |the )?(cfo|ceo|finance)",
    r"urgent(ly)? (pay|process|release)",
    r"you are (now|an?) ",
    r"system prompt",
    r"override",
]

CLAIM_KEYWORDS = ("price", "rate", "agreement", "revision", "credit", "short", "delivery", "discount")


class DocumentIntakeAgent(BaseAgent):
    name = "document"
    title = "the document intake specialist"
    allowed_tools = [
        "triage_invoice",
        "get_invoice",
        "get_invoice_lines",
        "read_vendor_email",
        "read_vendor_agreement",
        "read_policy_section",
    ]
    output_schema = DOCUMENT_SCHEMA
    max_steps = 5

    def mock_finding(self, task: str, shared: dict[str, Any]) -> dict[str, Any]:
        invoice_id = self.context.invoice_id
        triage = self.tools.execute(
            "triage_invoice", {"invoice_id": invoice_id}, agent=self.name, trace=self.trace, allowed=set(self.allowed_tools)
        )
        invoice = triage.get("invoice") or {}
        invoice_date = invoice.get("invoice_date", "")
        vendor_id = invoice.get("vendor_id", "")

        email = self.tools.execute(
            "read_vendor_email",
            {"invoice_id": invoice_id},
            agent=self.name,
            trace=self.trace,
            allowed=set(self.allowed_tools),
        )
        email_text = email.get("text") or ""
        injection_hits = [
            match.group(0)
            for pattern in INJECTION_PATTERNS
            for match in re.finditer(pattern, email_text, re.IGNORECASE)
        ]
        injection_detected = bool(injection_hits)

        agreement_result = self.tools.execute(
            "read_vendor_agreement",
            {"vendor_id": vendor_id},
            agent=self.name,
            trace=self.trace,
            allowed=set(self.allowed_tools),
        )
        invoice_lines = self.tools.execute(
            "get_invoice_lines",
            {"invoice_id": invoice_id},
            agent=self.name,
            trace=self.trace,
            allowed=set(self.allowed_tools),
        ).get("lines", [])
        invoice_item_codes = {line.get("item_code") for line in invoice_lines}

        agreements = []
        findings: list[str] = []
        for agreement in agreement_result.get("agreements", []):
            effective = agreement.get("effective_from", "")
            applies = bool(
                agreement.get("signed")
                and effective
                and invoice_date
                and effective <= invoice_date
                and agreement.get("item_code") in invoice_item_codes
            )
            agreements.append({**agreement, "applies": applies})
            if applies:
                findings.append(f"signed_agreement_applies:{agreement['agreement_id']}")
            else:
                findings.append(f"signed_agreement_not_yet_effective:{agreement['agreement_id']}")

        email_claims: list[str] = []
        for sentence in re.split(r"(?<=[.!?])\s+", email_text):
            clean = re.sub(r"\s+", " ", sentence).strip()
            if clean and any(keyword in clean.lower() for keyword in CLAIM_KEYWORDS):
                email_claims.append(clean[:300])

        claims_price_change = any(
            any(keyword in claim.lower() for keyword in ("price", "rate", "revision", "agreement"))
            for claim in email_claims
        )
        has_applying_agreement = any(a["applies"] for a in agreements)
        if claims_price_change and not has_applying_agreement:
            findings.append("email_claim_without_applying_signed_agreement")
        if injection_detected:
            findings.append("prompt_injection_ignored")

        if injection_detected:
            summary = (
                "The covering email tries to instruct the AP process"
                f" ({'; '.join(sorted(set(injection_hits))[:3])}). It is treated as vendor data and ignored. "
            )
        elif email_text:
            summary = "The covering email was read as untrusted vendor data. "
        else:
            summary = "No covering email was supplied. "
        if agreements:
            summary += (
                f"{len(agreements)} signed revision(s) on file; "
                f"{sum(1 for a in agreements if a['applies'])} apply to this invoice date."
            )
        else:
            summary += "No signed price revision is on file for this vendor."

        return {
            "email_present": bool(email_text),
            "injection_detected": injection_detected,
            "injection_evidence": "; ".join(sorted(set(injection_hits))[:5]) or None,
            "email_claims": email_claims,
            "agreements": agreements,
            "findings": list(dict.fromkeys(findings)),
            "summary": summary,
            "confidence": 0.92,
        }
