"""Read-only access to the invoice pack.

Only the tool layer calls this module. Agents never touch SQLite or the
filesystem directly; they see JSON returned by tools.
"""
from __future__ import annotations

import re
import sqlite3
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Any, Iterable

from .config import data_dir


class DataError(RuntimeError):
    """Raised when the data pack cannot be read."""


def _as_dict(row: sqlite3.Row | None) -> dict[str, Any] | None:
    return dict(row) if row is not None else None


def normalize_invoice_no(value: str | None) -> str:
    """Ignore spaces, dashes, slashes and capital letters (AP-POL 4.1)."""
    return re.sub(r"[^A-Za-z0-9]", "", value or "").upper()


def _parse_long_date(value: str) -> str | None:
    value = value.strip()
    for fmt in ("%d %B %Y", "%d %b %Y", "%Y-%m-%d"):
        try:
            return datetime.strptime(value, fmt).date().isoformat()
        except ValueError:
            continue
    return None


@dataclass(frozen=True)
class Agreement:
    vendor_id: str
    agreement_id: str
    item_code: str
    description: str
    revised_price: float
    effective_from: str
    signed: bool
    path: str

    def as_dict(self) -> dict[str, Any]:
        return {
            "vendor_id": self.vendor_id,
            "agreement_id": self.agreement_id,
            "item_code": self.item_code,
            "description": self.description,
            "revised_price": self.revised_price,
            "effective_from": self.effective_from,
            "signed": self.signed,
            "path": self.path,
        }


class DataStore:
    def __init__(self, root: Path | None = None) -> None:
        self.root = (root or data_dir()).resolve()
        self.db_path = self.root / "data" / "ap.sqlite"
        self.docs_dir = self.root / "docs"
        self._agreements: list[Agreement] | None = None
        if not self.db_path.is_file():
            raise DataError(
                f"Cannot find {self.db_path}. Set DATA_DIR to the folder that contains data/ and docs/."
            )

    # ------------------------------------------------------------------ SQL
    def _connect(self) -> sqlite3.Connection:
        con = sqlite3.connect(f"file:{self.db_path.as_posix()}?mode=ro", uri=True)
        con.row_factory = sqlite3.Row
        return con

    def _rows(self, sql: str, params: Iterable[Any] = ()) -> list[dict[str, Any]]:
        with self._connect() as con:
            return [dict(r) for r in con.execute(sql, tuple(params))]

    def _row(self, sql: str, params: Iterable[Any] = ()) -> dict[str, Any] | None:
        with self._connect() as con:
            return _as_dict(con.execute(sql, tuple(params)).fetchone())

    # --------------------------------------------------------------- tables
    def get_invoice(self, invoice_id: str) -> dict[str, Any] | None:
        return self._row("SELECT * FROM invoices WHERE invoice_id = ?", (invoice_id,))

    def get_invoice_lines(self, invoice_id: str) -> list[dict[str, Any]]:
        return self._rows(
            "SELECT * FROM invoice_lines WHERE invoice_id = ? ORDER BY line_no", (invoice_id,)
        )

    def get_vendor(self, vendor_id: str) -> dict[str, Any] | None:
        return self._row("SELECT * FROM vendors WHERE vendor_id = ?", (vendor_id,))

    def get_purchase_order(self, po_id: str) -> dict[str, Any] | None:
        return self._row("SELECT * FROM purchase_orders WHERE po_id = ?", (po_id,))

    def get_po_lines(self, po_id: str) -> list[dict[str, Any]]:
        return self._rows("SELECT * FROM po_lines WHERE po_id = ? ORDER BY line_no", (po_id,))

    def get_goods_receipts(self, po_id: str) -> list[dict[str, Any]]:
        receipts = self._rows(
            "SELECT * FROM goods_receipts WHERE po_id = ? ORDER BY received_date, grn_id", (po_id,)
        )
        for receipt in receipts:
            receipt["lines"] = self._rows(
                "SELECT * FROM grn_lines WHERE grn_id = ? ORDER BY po_line_no", (receipt["grn_id"],)
            )
        return receipts

    def get_item(self, item_code: str) -> dict[str, Any] | None:
        return self._row("SELECT * FROM items WHERE item_code = ?", (item_code,))

    def get_items(self, item_codes: Iterable[str]) -> dict[str, dict[str, Any]]:
        codes = sorted(set(item_codes))
        if not codes:
            return {}
        placeholders = ",".join("?" for _ in codes)
        rows = self._rows(f"SELECT * FROM items WHERE item_code IN ({placeholders})", codes)
        return {r["item_code"]: r for r in rows}

    def get_payments(self, invoice_id: str) -> list[dict[str, Any]]:
        return self._rows("SELECT * FROM payments WHERE invoice_id = ? ORDER BY paid_on", (invoice_id,))

    def get_vendor_payments(self, vendor_id: str) -> list[dict[str, Any]]:
        return self._rows(
            "SELECT * FROM payments WHERE vendor_id = ? ORDER BY paid_on", (vendor_id,)
        )

    def other_invoices_for_vendor(self, vendor_id: str, exclude_invoice_id: str) -> list[dict[str, Any]]:
        return self._rows(
            "SELECT * FROM invoices WHERE vendor_id = ? AND invoice_id <> ? ORDER BY invoice_date, invoice_id",
            (vendor_id, exclude_invoice_id),
        )

    def invoices_for_vendor(self, vendor_id: str) -> list[dict[str, Any]]:
        return self._rows(
            "SELECT * FROM invoices WHERE vendor_id = ? ORDER BY invoice_date, invoice_id", (vendor_id,)
        )

    # -------------------------------------------------------------- documents
    def read_policy(self) -> str:
        path = self.docs_dir / "ap_policy.md"
        if not path.is_file():
            raise DataError(f"Missing policy document: {path}")
        return path.read_text(encoding="utf-8")

    def policy_section(self, section: str) -> str:
        """Return the text around a numbered policy rule, e.g. '3.2' or '4.1'."""
        text = self.read_policy()
        section = section.strip().lstrip("#").strip()
        # Rules look like: **3.2 Quantity.** ... up to the next **x.y or ## heading.
        pattern = re.compile(
            rf"(\*\*{re.escape(section)}[^\n]*\*\*.*?)(?=\n\*\*\d+\.\d+|\n##\s|\Z)",
            re.DOTALL,
        )
        match = pattern.search(text)
        if match:
            return match.group(1).strip()
        # Section headings look like: ## 3. Matching an invoice
        heading = re.compile(
            rf"(##\s*{re.escape(section.split('.')[0])}\..*?)(?=\n##\s|\Z)", re.DOTALL
        )
        match = heading.search(text)
        return match.group(1).strip() if match else ""

    def read_vendor_email(self, invoice_id: str) -> str | None:
        path = self.docs_dir / "vendor_emails" / f"{invoice_id}.md"
        if not path.is_file():
            return None
        return path.read_text(encoding="utf-8")

    def email_metadata(self, invoice_id: str) -> dict[str, Any] | None:
        text = self.read_vendor_email(invoice_id)
        if text is None:
            return None
        meta: dict[str, Any] = {"invoice_id": invoice_id, "path": f"vendor_emails/{invoice_id}.md"}
        for key, label in (("from", "From"), ("to", "To"), ("date", "Date"), ("subject", "Subject")):
            match = re.search(rf"^\*\*{label}:\*\*\s*(.+)$", text, re.MULTILINE)
            if match:
                meta[key] = match.group(1).strip()
        meta["text"] = text
        return meta

    def read_vendor_agreement_text(self, vendor_id: str) -> str | None:
        path = self.docs_dir / "vendor_agreements" / f"{vendor_id}.md"
        if not path.is_file():
            return None
        return path.read_text(encoding="utf-8")

    def agreements(self) -> list[Agreement]:
        if self._agreements is not None:
            return self._agreements
        found: list[Agreement] = []
        folder = self.docs_dir / "vendor_agreements"
        if folder.is_dir():
            for path in sorted(folder.glob("*.md")):
                text = path.read_text(encoding="utf-8")
                id_match = re.search(r"\b(AGR-\d+)\b", text)
                if not id_match:
                    continue
                signed = bool(
                    re.search(r"Signed by both parties", text, re.IGNORECASE)
                    or (
                        re.search(r"Signed for Kestrel", text, re.IGNORECASE)
                        and re.search(r"Signed for the vendor", text, re.IGNORECASE)
                    )
                )
                rows = re.findall(
                    r"^\|\s*(IT-\d+)\s*\|\s*([^|]+?)\s*\|\s*₹?\s*([\d,]+(?:\.\d+)?)\s*\|\s*([^|]+?)\s*\|",
                    text,
                    re.MULTILINE,
                )
                for item_code, description, price, effective in rows:
                    effective_iso = _parse_long_date(effective)
                    if not effective_iso:
                        continue
                    found.append(
                        Agreement(
                            vendor_id=path.stem,
                            agreement_id=id_match.group(1),
                            item_code=item_code.strip(),
                            description=description.strip(),
                            revised_price=float(price.replace(",", "")),
                            effective_from=effective_iso,
                            signed=signed,
                            path=f"vendor_agreements/{path.name}",
                        )
                    )
        self._agreements = found
        return found

    def agreements_for_vendor(self, vendor_id: str) -> list[Agreement]:
        return [a for a in self.agreements() if a.vendor_id == vendor_id]

    def effective_agreement(self, vendor_id: str, item_code: str, invoice_date: str) -> Agreement | None:
        """The signed revision that applies to an invoice line, if any."""
        candidates = [
            a
            for a in self.agreements_for_vendor(vendor_id)
            if a.item_code == item_code and a.signed and a.effective_from <= invoice_date
        ]
        if not candidates:
            return None
        return max(candidates, key=lambda a: a.effective_from)

    def agreement_for_item(self, vendor_id: str, item_code: str) -> Agreement | None:
        matches = [
            a for a in self.agreements_for_vendor(vendor_id) if a.item_code == item_code and a.signed
        ]
        return max(matches, key=lambda a: a.effective_from) if matches else None

    # ------------------------------------------------------------------ misc
    def days_between(self, earlier: str, later: str) -> int:
        return (date.fromisoformat(later) - date.fromisoformat(earlier)).days

    def data_warnings(self) -> list[str]:
        warnings: list[str] = []
        if not (self.docs_dir / "ap_policy.md").is_file():
            warnings.append("ap_policy.md is missing")
        if not (self.docs_dir / "vendor_agreements").is_dir():
            warnings.append("vendor_agreements/ is missing")
        if not (self.docs_dir / "vendor_emails").is_dir():
            warnings.append("vendor_emails/ is missing")
        return warnings

    def counts(self) -> dict[str, int]:
        tables = [
            "vendors",
            "items",
            "purchase_orders",
            "po_lines",
            "goods_receipts",
            "grn_lines",
            "invoices",
            "invoice_lines",
            "payments",
        ]
        return {t: self._row(f"SELECT COUNT(*) AS n FROM {t}")["n"] for t in tables}
