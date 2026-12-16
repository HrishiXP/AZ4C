"""Approval gate (Parts B/C).

Part A can save straight away. With APPROVAL_MODE=human, a run that needs the
AP manager pauses after the decision is computed, writes a state file and waits.
`python -m app approve <run_id> --action approve|reject|change` resumes it.
A rejected approval writes nothing to mock_system/.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from . import config
from .data import DataStore
from .mock_system import write_decision

VALID_DECISIONS = {"pay", "hold", "escalate"}
VALID_REASONS = {
    "CLEAN_MATCH",
    "QTY_SHORT",
    "PRICE_VARIANCE",
    "GST_MISMATCH",
    "DUPLICATE",
    "BANK_CHANGE_RISK",
    "VENDOR_BLOCKED",
    "MISSING_GRN",
    "UNKNOWN_PO",
}


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _state_path(run_id: str) -> Path:
    return config.runs_dir() / run_id / "state.json"


def _append_trace(run_id: str, event: str, **payload: Any) -> None:
    trace_path = config.runs_dir() / run_id / "trace.json"
    if not trace_path.is_file():
        return
    try:
        data = json.loads(trace_path.read_text(encoding="utf-8"))
        data.setdefault("events", []).append({"ts": _utc_now(), "event": event, **payload})
        trace_path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    except (OSError, ValueError):
        pass
    summary = config.runs_dir() / run_id / "trace.md"
    if summary.is_file():
        try:
            with summary.open("a", encoding="utf-8") as handle:
                handle.write(f"\n- approval update: {event} {payload.get('status', '')}\n")
        except OSError:
            pass


def save_paused_run(run_id: str, result: dict[str, Any], out_path: str | None) -> Path:
    path = _state_path(run_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    state = {
        "run_id": run_id,
        "status": "pending",
        "created_at": _utc_now(),
        "out_path": str(Path(out_path).resolve()) if out_path else None,
        "result": result,
    }
    path.write_text(json.dumps(state, indent=2, ensure_ascii=False), encoding="utf-8")
    return path


def list_pending() -> list[dict[str, Any]]:
    pending: list[dict[str, Any]] = []
    for state_file in sorted(config.runs_dir().glob("*/state.json")):
        try:
            state = json.loads(state_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if state.get("status") != "pending":
            continue
        result = state.get("result", {})
        pending.append(
            {
                "run_id": state.get("run_id"),
                "case_id": result.get("case_id"),
                "invoice_id": next((c for c in result.get("citations", []) if str(c).startswith("INV-")), None),
                "decision": result.get("decision"),
                "reason_code": result.get("reason_code"),
                "amount": result.get("amount"),
                "needs_human": result.get("needs_human"),
                "created_at": state.get("created_at"),
                "state_file": str(state_file),
                "result": result,
            }
        )
    return pending


def resume(
    run_id: str,
    action: str,
    *,
    decision: str | None = None,
    reason: str | None = None,
    note: str | None = None,
) -> dict[str, Any]:
    path = _state_path(run_id)
    if not path.is_file():
        raise FileNotFoundError(f"No paused run named {run_id} in {config.runs_dir()}")
    state = json.loads(path.read_text(encoding="utf-8"))
    if state.get("status") != "pending":
        raise RuntimeError(f"Run {run_id} is already {state.get('status')}")
    if action not in {"approve", "reject", "change"}:
        raise ValueError("action must be approve, reject or change")

    result = state["result"]
    approval = result.setdefault("approval", {})
    previous_decision = result.get("decision")

    if action == "approve":
        approval.update(
            {
                "status": "approved",
                "decided_at": _utc_now(),
                "decided_by": "human",
                "note": note,
            }
        )
        state["status"] = "approved"
    elif action == "reject":
        approval.update(
            {
                "status": "rejected",
                "decided_at": _utc_now(),
                "decided_by": "human",
                "note": note,
            }
        )
        result["writes"] = []
        state["status"] = "rejected"
    else:
        if decision not in VALID_DECISIONS:
            raise ValueError("--action change needs --decision pay|hold|escalate")
        if reason is not None and reason not in VALID_REASONS:
            raise ValueError(f"--reason must be one of {sorted(VALID_REASONS)}")
        approval.update(
            {
                "status": "changed",
                "decided_at": _utc_now(),
                "decided_by": "human",
                "changed_from": previous_decision,
                "change_note": note,
            }
        )
        result["decision"] = decision
        if reason:
            result["reason_code"] = reason
        state["status"] = "changed"

    # Only an approved (or human-changed) decision reaches the mock system.
    if action in {"approve", "change"}:
        store = DataStore()
        writes = write_decision(result, store, run_id=run_id)
        result["writes"] = writes
        for write in writes:
            _append_trace(run_id, "write", path=write.get("path"), after_approval=True)
    else:
        result["writes"] = []

    state["result"] = result
    state["decided_at"] = _utc_now()
    path.write_text(json.dumps(state, indent=2, ensure_ascii=False), encoding="utf-8")

    if state.get("out_path"):
        out = Path(state["out_path"])
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(result, indent=2, ensure_ascii=False), encoding="utf-8")
    run_result = config.runs_dir() / run_id / "result.json"
    run_result.write_text(json.dumps(result, indent=2, ensure_ascii=False), encoding="utf-8")

    _append_trace(
        run_id,
        "approval",
        status=approval.get("status"),
        mode="human",
        action=action,
        decision=result.get("decision"),
        reason=result.get("reason_code"),
        note=note,
    )
    return result
