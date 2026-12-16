"""Run trace: the audit trail behind every saved decision."""
from __future__ import annotations

import json
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .config import runs_dir


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class TraceRecorder:
    def __init__(self, run_id: str, case: dict[str, Any], meta: dict[str, Any] | None = None) -> None:
        self.run_id = run_id
        self.case = case
        self.started = time.perf_counter()
        self.events: list[dict[str, Any]] = []
        self.meta = meta or {}
        self.dir = runs_dir() / run_id
        self.dir.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self.add("run_start", case_id=case.get("case_id"), input=case.get("input"), **self.meta)

    def add(self, event: str, **payload: Any) -> None:
        record = {"ts": utc_now(), "event": event, **payload}
        with self._lock:
            self.events.append(record)
            self._flush()

    def _flush(self) -> None:
        try:
            (self.dir / "trace.json").write_text(
                json.dumps(
                    {
                        "run_id": self.run_id,
                        "case": self.case,
                        "events": self.events,
                    },
                    indent=2,
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
        except OSError:
            pass

    def elapsed_ms(self) -> int:
        return int((time.perf_counter() - self.started) * 1000)

    def write_summary(self, result: dict[str, Any] | None = None, extra: dict[str, Any] | None = None) -> Path:
        lines = [
            f"# Run {self.run_id}",
            "",
            f"- Case: `{self.case.get('case_id')}`",
            f"- Input: `{json.dumps(self.case.get('input', {}), ensure_ascii=False)}`",
            f"- Started: {self.events[0]['ts'] if self.events else ''}",
            "",
        ]
        plan = next((e for e in self.events if e["event"] == "plan"), None)
        if plan:
            lines += ["## Orchestrator plan", "", f"_{plan.get('why', '')}_", ""]
            for name in plan.get("specialists", []):
                lines.append(f"- `{name}`")
            for skipped in plan.get("skipped", []):
                lines.append(f"- skipped `{skipped.get('name')}`: {skipped.get('reason', '')}")
            lines.append("")
        lines += ["## Steps", ""]
        for event in self.events:
            kind = event["event"]
            if kind == "tool_call":
                status = "ok" if event.get("ok") else "ERROR"
                lines.append(
                    f"- `{event.get('agent')}` called `{event.get('tool')}` ({status}, "
                    f"{event.get('duration_ms', 0)} ms)"
                )
            elif kind == "agent_final":
                output = event.get("output") or {}
                summary = output.get("summary") or output.get("explanation") or ""
                lines.append(f"- `{event.get('agent')}` finished: {summary[:300]}")
            elif kind == "send_back":
                lines.append(f"- sent `{event.get('agent')}` back: {event.get('reason')}")
            elif kind == "policy_validation":
                lines.append(
                    f"- policy check: agent=`{event.get('agent_decision')}` engine=`{event.get('engine_decision')}` "
                    f"agreement={event.get('agrees')}"
                )
            elif kind == "approval":
                lines.append(f"- approval: {event.get('status')} ({event.get('mode')})")
            elif kind == "write":
                lines.append(f"- wrote `{event.get('path')}`")
            elif kind == "error":
                lines.append(f"- ERROR: {event.get('message')}")
        if result:
            lines += [
                "",
                "## Decision",
                "",
                f"- Decision: **{result.get('decision')}**",
                f"- Reason: `{result.get('reason_code')}`",
                f"- Amount: {result.get('amount')}",
                f"- Needs human: {result.get('needs_human')}",
                f"- Citations: {', '.join(result.get('citations', []))}",
                "",
                result.get("explanation", ""),
            ]
        if extra:
            lines += ["", "## Run stats", ""]
            for key, value in extra.items():
                lines.append(f"- {key}: {value}")
        path = self.dir / "trace.md"
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return path
