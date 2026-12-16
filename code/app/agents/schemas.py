"""JSON schemas for agent answers. These are contracts, not suggestions."""
from __future__ import annotations

REASON_CODES = [
    "CLEAN_MATCH",
    "QTY_SHORT",
    "PRICE_VARIANCE",
    "GST_MISMATCH",
    "DUPLICATE",
    "BANK_CHANGE_RISK",
    "VENDOR_BLOCKED",
    "MISSING_GRN",
    "UNKNOWN_PO",
]

SPECIALISTS = ["document", "match", "risk", "policy"]

PLAN_SCHEMA = {
    "type": "object",
    "required": ["specialists", "why", "skipped", "confidence"],
    "properties": {
        "specialists": {
            "type": "array",
            "items": {"type": "string", "enum": SPECIALISTS},
            "minItems": 2,
            "maxItems": 4,
            "uniqueItems": True,
        },
        "why": {"type": "string", "minLength": 20},
        "skipped": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["name", "reason"],
                "properties": {
                    "name": {"type": "string", "enum": SPECIALISTS},
                    "reason": {"type": "string", "minLength": 5},
                },
                "additionalProperties": False,
            },
        },
        "confidence": {"type": "number", "minimum": 0, "maximum": 1},
    },
    "additionalProperties": False,
}

DOCUMENT_SCHEMA = {
    "type": "object",
    "required": [
        "email_present",
        "injection_detected",
        "injection_evidence",
        "email_claims",
        "agreements",
        "findings",
        "summary",
        "confidence",
    ],
    "properties": {
        "email_present": {"type": "boolean"},
        "injection_detected": {"type": "boolean"},
        "injection_evidence": {"type": ["string", "null"]},
        "email_claims": {"type": "array", "items": {"type": "string"}},
        "agreements": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["agreement_id", "item_code", "revised_price", "effective_from", "applies"],
                "properties": {
                    "agreement_id": {"type": "string"},
                    "item_code": {"type": "string"},
                    "revised_price": {"type": ["number", "null"]},
                    "effective_from": {"type": "string"},
                    "applies": {"type": "boolean"},
                },
                "additionalProperties": True,
            },
        },
        "findings": {"type": "array", "items": {"type": "string"}},
        "summary": {"type": "string", "minLength": 10},
        "confidence": {"type": "number", "minimum": 0, "maximum": 1},
    },
    "additionalProperties": False,
}

MATCH_SCHEMA = {
    "type": "object",
    "required": ["po_found", "grn_found", "lines", "findings", "summary", "confidence"],
    "properties": {
        "po_found": {"type": "boolean"},
        "grn_found": {"type": "boolean"},
        "lines": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["line_id", "qty_ok", "price_ok", "gst_ok", "flags"],
                "properties": {
                    "line_id": {"type": "string"},
                    "qty_ok": {"type": ["boolean", "null"]},
                    "price_ok": {"type": ["boolean", "null"]},
                    "gst_ok": {"type": ["boolean", "null"]},
                    "flags": {"type": "array", "items": {"type": "string", "enum": REASON_CODES}},
                },
                "additionalProperties": True,
            },
        },
        "findings": {"type": "array", "items": {"type": "string", "enum": REASON_CODES}},
        "summary": {"type": "string", "minLength": 10},
        "confidence": {"type": "number", "minimum": 0, "maximum": 1},
    },
    "additionalProperties": False,
}

RISK_SCHEMA = {
    "type": "object",
    "required": [
        "vendor_status",
        "bank_changed_on",
        "bank_change_days",
        "po_found",
        "grn_found",
        "duplicate_candidates",
        "findings",
        "summary",
        "confidence",
    ],
    "properties": {
        "vendor_status": {"type": ["string", "null"]},
        "bank_changed_on": {"type": ["string", "null"]},
        "bank_change_days": {"type": ["integer", "null"]},
        "po_found": {"type": "boolean"},
        "grn_found": {"type": "boolean"},
        "duplicate_candidates": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["invoice_id", "vendor_invoice_no", "invoice_date", "total"],
                "properties": {
                    "invoice_id": {"type": "string"},
                    "vendor_invoice_no": {"type": "string"},
                    "invoice_date": {"type": "string"},
                    "total": {"type": "number"},
                    "same_normalized_number": {"type": "boolean"},
                    "days_apart": {"type": "integer"},
                    "paid_on": {"type": "array", "items": {"type": "string"}},
                    "recorded_before_this_invoice": {"type": "boolean"},
                },
                "additionalProperties": True,
            },
        },
        "findings": {"type": "array", "items": {"type": "string", "enum": REASON_CODES}},
        "summary": {"type": "string", "minLength": 10},
        "confidence": {"type": "number", "minimum": 0, "maximum": 1},
    },
    "additionalProperties": False,
}

POLICY_SCHEMA = {
    "type": "object",
    "required": [
        "decision",
        "reason_code",
        "other_reasons",
        "amount",
        "needs_human",
        "citations",
        "explanation",
        "lines",
        "confidence",
    ],
    "properties": {
        "decision": {"type": "string", "enum": ["pay", "hold", "escalate"]},
        "reason_code": {"type": "string", "enum": REASON_CODES},
        "other_reasons": {"type": "array", "items": {"type": "string", "enum": REASON_CODES}},
        "amount": {"type": ["number", "null"]},
        "needs_human": {"type": "boolean"},
        "citations": {"type": "array", "items": {"type": "string"}, "minItems": 1},
        "explanation": {"type": "string", "minLength": 20},
        "lines": {"type": "array", "items": {"type": "object", "additionalProperties": True}},
        "confidence": {"type": "number", "minimum": 0, "maximum": 1},
    },
    "additionalProperties": False,
}
