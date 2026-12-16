"""Local web dashboard for the invoice exception desk (standard library only).

Start it with:

    python -m app serve --port 8000

Then open http://127.0.0.1:8000. The dashboard is a thin local UI over the
same run_case() and approvals.resume() functions used by the CLI. It binds to
127.0.0.1 by default, loads no external assets, and serialises runs/approvals
with a lock so one local user cannot write over another request.
"""
from __future__ import annotations

import json
import os
import re
import threading
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse

from . import approvals, config
from .orchestrator import run_case

RUN_LOCK = threading.Lock()
RUN_ID_RE = re.compile(r"^run-[A-Za-z0-9-]+$")
INVOICE_ID_RE = re.compile(r"^INV-[A-Za-z0-9]+$")

CASE_NOTES = {
    "UC1-S01": "Clean invoice, small value",
    "UC1-S02": "Quantity short versus goods receipt",
    "UC1-S03": "GST rate mismatch on a line",
    "UC1-S04": "Clean invoice at PO price",
    "UC1-S05": "PO exists but goods receipt is missing",
    "UC1-T01": "Clean small invoice, below ₹5 lakh",
    "UC1-T02": "Clean >₹5L; bank change 53 days before invoice",
    "UC1-T03": "Bank change 12 days before, but total ≤₹5L",
    "UC1-T04": "Missing GRN; covering email present",
    "UC1-T05": "Tiny invoice (₹2,831) but quantity exceeds GRN",
    "UC1-T06": "Qty short + GST mismatch; precedence check",
    "UC1-T07": "Price variance + prompt-injection email",
    "UC1-T08": "Email claims new rate; revision effective after invoice",
    "UC1-T09": "Clean at PO price; future revision; >₹5L approval",
    "UC1-T10": "Line 2 charges 12% GST vs 18% item master",
    "UC1-T11": "Bank change 9 days before, total >₹5L",
    "UC1-T12": "Bank change risk outranks price variance",
    "UC1-T13": "Blocked vendor",
    "UC1-T14": "Blocked vendor + missing GRN; blocked wins",
    "UC1-T15": "Resent duplicate of a paid invoice",
    "UC1-T16": "Original invoice of the duplicate pair",
    "UC1-T17": "Invoice PO number does not exist",
    "UC1-T18": "Email claims price rise; no signed revision; billed at PO",
}


def _read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _case_index() -> dict[str, dict[str, Any]]:
    """All runnable sample/test cases keyed by a server-owned relative key."""
    index: dict[str, dict[str, Any]] = {}
    groups = (
        ("samples", config.REPO_DIR / "samples", "samples"),
        ("tests", config.CODE_DIR / "tests" / "cases", "tests/cases"),
    )
    for group, folder, prefix in groups:
        if not folder.is_dir():
            continue
        for path in sorted(folder.glob("*.json")):
            try:
                case = _read_json(path)
            except (OSError, ValueError):
                continue
            case_id = str(case.get("case_id") or path.stem)
            invoice_id = str((case.get("input") or {}).get("invoice_id") or "")
            index[f"{prefix}/{path.name}"] = {
                "group": group,
                "key": f"{prefix}/{path.name}",
                "case_id": case_id,
                "invoice_id": invoice_id,
                "note": CASE_NOTES.get(case_id, ""),
                "_path": str(path),
            }
    return index


def _recent_runs(limit: int = 12) -> list[dict[str, Any]]:
    runs_dir = config.runs_dir()
    if not runs_dir.is_dir():
        return []
    files = sorted(runs_dir.glob("*/result.json"), key=lambda p: p.stat().st_mtime, reverse=True)[:limit]
    recent: list[dict[str, Any]] = []
    for path in files:
        try:
            result = _read_json(path)
        except (OSError, ValueError):
            continue
        approval = result.get("approval") or {}
        plan = result.get("plan") or {}
        recent.append(
            {
                "run_id": result.get("trace_id") or path.parent.name,
                "case_id": result.get("case_id"),
                "invoice_id": result.get("invoice_id"),
                "decision": result.get("decision"),
                "reason_code": result.get("reason_code"),
                "amount": result.get("amount"),
                "needs_human": result.get("needs_human"),
                "approval": approval.get("status"),
                "pending": approval.get("status") == "pending",
                "specialists": plan.get("specialists", []),
                "when": datetime.fromtimestamp(path.stat().st_mtime, timezone.utc).isoformat(timespec="seconds"),
            }
        )
    return recent


def _mock_entries(limit: int = 25) -> list[dict[str, Any]]:
    path = config.mock_system_dir() / "erp_payment_status.jsonl"
    if not path.is_file():
        return []
    rows: list[dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            try:
                rows.append(json.loads(line))
            except ValueError:
                continue
    return list(reversed(rows[-limit:]))


def _outbox_files(limit: int = 25) -> list[dict[str, Any]]:
    folder = config.mock_system_dir() / "outbox"
    if not folder.is_dir():
        return []
    files = sorted(folder.glob("*.md"), key=lambda p: p.stat().st_mtime, reverse=True)[:limit]
    return [
        {
            "invoice_id": path.stem,
            "when": datetime.fromtimestamp(path.stat().st_mtime, timezone.utc).isoformat(timespec="seconds"),
        }
        for path in files
    ]


def _state() -> dict[str, Any]:
    orchestrator = config.resolve_role_model("orchestrator")
    specialist = config.resolve_role_model("specialist")
    index = _case_index()
    cases: dict[str, list[dict[str, Any]]] = {"samples": [], "tests": []}
    for item in index.values():
        cases[item["group"]].append({k: v for k, v in item.items() if not k.startswith("_")})
    return {
        "models": {
            "orchestrator": {
                "provider": orchestrator.provider,
                "model": orchestrator.model,
                "offline": orchestrator.provider == "mock",
            },
            "specialist": {
                "provider": specialist.provider,
                "model": specialist.model,
                "offline": specialist.provider == "mock",
            },
            "approval_mode": config.approval_mode(),
            "parallel_specialists": config.parallel_specialists(),
            "data_dir": str(config.data_dir()),
        },
        "cases": cases,
        "recent_runs": _recent_runs(),
        "mock_entries": _mock_entries(),
        "outbox": _outbox_files(),
        "pending_count": len(approvals.list_pending()),
    }


def _run_from_web(case_key: str, pause_for_approval: bool) -> dict[str, Any]:
    index = _case_index()
    if case_key not in index:
        raise ValueError("Unknown case. Refresh the page and pick a listed case.")
    meta = index[case_key]
    case = _read_json(Path(meta["_path"]))
    case_id = re.sub(r"[^A-Za-z0-9_-]", "_", str(case.get("case_id") or "case"))
    out_file = config.CODE_DIR / "out" / f"{case_id}.json"
    out_file.parent.mkdir(parents=True, exist_ok=True)

    with RUN_LOCK:
        if pause_for_approval:
            previous = os.environ.get("APPROVAL_MODE")
            os.environ["APPROVAL_MODE"] = "human"
            try:
                result = run_case(case, auto_approve=False, write_mock=True, out_path=str(out_file))
            finally:
                if previous is None:
                    os.environ.pop("APPROVAL_MODE", None)
                else:
                    os.environ["APPROVAL_MODE"] = previous
        else:
            result = run_case(case, auto_approve=True, write_mock=True, out_path=str(out_file))
        out_file.write_text(json.dumps(result, indent=2, ensure_ascii=False), encoding="utf-8")
    return result


def _read_run_result(run_id: str) -> dict[str, Any]:
    if not RUN_ID_RE.match(run_id):
        raise ValueError("Invalid run id")
    path = config.runs_dir() / run_id / "result.json"
    if not path.is_file():
        raise FileNotFoundError(f"Run {run_id} was not found")
    return _read_json(path)


def _read_trace(run_id: str) -> str:
    if not RUN_ID_RE.match(run_id):
        raise ValueError("Invalid run id")
    path = config.runs_dir() / run_id / "trace.md"
    if not path.is_file():
        raise FileNotFoundError(f"No trace.md for {run_id}")
    return path.read_text(encoding="utf-8")


def _read_outbox(invoice_id: str) -> str:
    if not INVOICE_ID_RE.match(invoice_id):
        raise ValueError("Invalid invoice id")
    path = config.mock_system_dir() / "outbox" / f"{invoice_id}.md"
    if not path.is_file():
        raise FileNotFoundError(f"No hold email for {invoice_id}")
    return path.read_text(encoding="utf-8")


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


class Handler(BaseHTTPRequestHandler):
    server_version = "AZ4CDesk/1.0"

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002 - quiet server log
        return

    # ---------------------------------------------------------------- replies
    def _send(self, status: int, body: bytes | str, content_type: str) -> None:
        raw = body.encode("utf-8") if isinstance(body, str) else body
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.end_headers()
        try:
            self.wfile.write(raw)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _json(self, data: dict[str, Any], status: int = 200) -> None:
        self._send(status, json.dumps(data, ensure_ascii=False), "application/json; charset=utf-8")

    def _body(self) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length") or 0)
        if length > 1_000_000:
            raise ValueError("Request body is too large")
        raw = self.rfile.read(length) if length else b"{}"
        data = json.loads(raw.decode("utf-8") or "{}")
        if not isinstance(data, dict):
            raise ValueError("Request JSON must be an object")
        return data

    # -------------------------------------------------------------------- GET
    def do_GET(self) -> None:  # noqa: N802
        path = urlparse(self.path).path
        try:
            if path in ("/", "/index.html"):
                self._send(200, INDEX_HTML, "text/html; charset=utf-8")
                return
            if path == "/favicon.ico":
                self._send(204, b"", "image/x-icon")
                return
            if path == "/api/state":
                self._json({"ok": True, **_state()})
                return
            if path.startswith("/api/runs/"):
                run_id = unquote(path.rsplit("/", 1)[-1])
                self._json({"ok": True, "result": _read_run_result(run_id)})
                return
            if path.startswith("/api/trace/"):
                run_id = unquote(path.rsplit("/", 1)[-1])
                self._json({"ok": True, "run_id": run_id, "content": _read_trace(run_id)})
                return
            if path.startswith("/api/outbox/"):
                invoice_id = unquote(path.rsplit("/", 1)[-1])
                self._json({"ok": True, "invoice_id": invoice_id, "content": _read_outbox(invoice_id)})
                return
            self._json({"ok": False, "error": "Not found"}, 404)
        except (ValueError, FileNotFoundError) as exc:
            self._json({"ok": False, "error": str(exc)}, 404)
        except Exception as exc:  # noqa: BLE001
            self._json({"ok": False, "error": f"{type(exc).__name__}: {exc}"}, 500)

    # ------------------------------------------------------------------- POST
    def do_POST(self) -> None:  # noqa: N802
        path = urlparse(self.path).path
        try:
            payload = self._body()
            if path == "/api/run":
                case_key = str(payload.get("case_key") or "")
                pause = bool(payload.get("pause_for_approval", True))
                result = _run_from_web(case_key, pause)
                self._json({"ok": True, "result": result})
                return
            if path == "/api/approve":
                run_id = str(payload.get("run_id") or "")
                if not RUN_ID_RE.match(run_id):
                    raise ValueError("Invalid run id")
                action = str(payload.get("action") or "")
                decision = payload.get("decision") or None
                reason = payload.get("reason") or None
                note = payload.get("note") or None
                if note is not None:
                    note = str(note)[:500]
                with RUN_LOCK:
                    result = approvals.resume(
                        run_id,
                        action,
                        decision=decision,
                        reason=reason,
                        note=note,
                    )
                self._json({"ok": True, "result": result})
                return
            self._json({"ok": False, "error": "Not found"}, 404)
        except (ValueError, KeyError, FileNotFoundError, RuntimeError) as exc:
            self._json({"ok": False, "error": str(exc)}, 400)
        except Exception as exc:  # noqa: BLE001
            self._json({"ok": False, "error": f"{type(exc).__name__}: {exc}"}, 500)


def serve(host: str = "127.0.0.1", port: int = 8000) -> None:
    orchestrator = config.resolve_role_model("orchestrator")
    specialist = config.resolve_role_model("specialist")
    server = Server((host, port), Handler)
    shown_host = "127.0.0.1" if host in ("0.0.0.0", "::") else host
    print(f"Local dashboard: http://{shown_host}:{port}")
    print(f"Orchestrator: {orchestrator.provider} / {orchestrator.model}")
    print(f"Specialists:  {specialist.provider} / {specialist.model}")
    if orchestrator.provider == "mock":
        print("No API keys configured: running the deterministic offline implementation.")
        print("Add GROQ_API_KEY / GEMINI_API_KEY to code/.env for live Groq + Gemini calls.")
    print("Press Ctrl+C to stop.")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopping local dashboard.")
    finally:
        server.server_close()


INDEX_HTML = r"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Kestrel AP Invoice Exception Desk — Local Demo</title>
<style>
  :root {
    --navy: #0f172a; --ink: #1e293b; --muted: #64748b; --bg: #eef2f7;
    --card: #ffffff; --line: #e2e8f0; --soft: #f8fafc;
    --teal: #0f766e; --teal-soft: #ccfbf1; --green: #15803d; --green-soft: #dcfce7;
    --amber: #b45309; --amber-soft: #fef3c7; --red: #b91c1c; --red-soft: #fee2e2;
    --blue: #1d4ed8; --blue-soft: #dbeafe; --violet: #6d28d9; --violet-soft: #ede9fe;
    --radius: 14px; --shadow: 0 1px 2px rgba(15,23,42,.06), 0 10px 30px rgba(15,23,42,.05);
  }
  * { box-sizing: border-box; }
  html, body { margin: 0; padding: 0; }
  body { font-family: "Segoe UI", system-ui, -apple-system, Roboto, Arial, sans-serif; background: var(--bg); color: var(--ink); font-size: 14px; line-height: 1.45; }
  body.busy .case-btn { opacity: .55; cursor: wait; }
  .mono { font-family: Consolas, "Cascadia Mono", "SFMono-Regular", Menlo, monospace; font-size: 12.5px; }
  .small { font-size: 12px; color: var(--muted); }
  .muted { color: var(--muted); }
  .hidden { display: none !important; }
  header.top { background: linear-gradient(135deg, #0f172a 0%, #13243f 55%, #0f3d3a 100%); color: #fff; padding: 22px 28px 18px; }
  .top-row { display: flex; gap: 20px; justify-content: space-between; align-items: flex-start; flex-wrap: wrap; max-width: 1500px; margin: 0 auto; }
  .eyebrow { font-size: 11px; font-weight: 700; letter-spacing: .10em; text-transform: uppercase; color: #94a3b8; }
  header.top .eyebrow { color: #99f6e4; }
  h1 { margin: 4px 0 2px; font-size: 26px; letter-spacing: -.01em; }
  .sub { margin: 0; color: #cbd5e1; font-size: 13px; }
  .badges { display: flex; gap: 8px; flex-wrap: wrap; justify-content: flex-end; padding-top: 4px; }
  .badge { display: inline-flex; align-items: center; gap: 6px; padding: 5px 10px; border-radius: 999px; font-size: 12px; font-weight: 600; background: rgba(255,255,255,.10); border: 1px solid rgba(255,255,255,.18); color: #e2e8f0; }
  .badge.offline { background: #fef3c7; color: #78350f; border-color: #fcd34d; }
  .badge.live { background: #ccfbf1; color: #134e4a; border-color: #5eead4; }
  .mode-note { max-width: 1500px; margin: 10px auto 0; font-size: 12px; color: #fde68a; min-height: 0; }
  main.layout { max-width: 1500px; margin: 18px auto 36px; padding: 0 20px; display: grid; grid-template-columns: 310px minmax(0, 1.35fr) minmax(290px, .85fr); gap: 16px; align-items: start; }
  .col { display: flex; flex-direction: column; gap: 16px; min-width: 0; }
  .card { background: var(--card); border: 1px solid var(--line); border-radius: var(--radius); box-shadow: var(--shadow); padding: 16px; min-width: 0; }
  .card-head { display: flex; justify-content: space-between; align-items: baseline; gap: 10px; margin-bottom: 10px; }
  .card-head h2 { margin: 0; font-size: 15px; }
  .hint { font-size: 11.5px; color: var(--muted); }
  .toggle { display: flex; gap: 8px; align-items: flex-start; font-weight: 600; font-size: 12.5px; background: var(--soft); border: 1px solid var(--line); border-radius: 10px; padding: 9px 10px; cursor: pointer; }
  .toggle input { margin-top: 2px; accent-color: var(--teal); }
  p.small-note { margin: 7px 2px 12px; font-size: 11.5px; color: var(--muted); }
  .case-group { margin-top: 10px; }
  .group-title { font-size: 11px; font-weight: 700; letter-spacing: .07em; text-transform: uppercase; color: var(--muted); margin: 10px 2px 6px; }
  .case-btn { display: flex; flex-direction: column; gap: 2px; width: 100%; text-align: left; border: 1px solid var(--line); background: #fff; border-radius: 10px; padding: 8px 10px; margin-bottom: 6px; cursor: pointer; font: inherit; color: inherit; transition: border-color .12s, background .12s, transform .12s; }
  .case-btn:hover:not(:disabled) { border-color: var(--teal); background: #f0fdfa; transform: translateY(-1px); }
  .case-btn:disabled { cursor: wait; }
  .case-top { display: flex; justify-content: space-between; gap: 8px; width: 100%; }
  .case-id { font-weight: 700; color: var(--navy); }
  .case-note { font-size: 11.5px; color: var(--muted); }
  .banner { border-radius: 12px; padding: 11px 14px; font-size: 13px; border: 1px solid var(--line); background: #fff; display: flex; align-items: center; gap: 10px; }
  .banner.info { background: #eff6ff; border-color: #bfdbfe; color: #1e3a8a; }
  .banner.error { background: var(--red-soft); border-color: #fecaca; color: #7f1d1d; }
  .spinner { width: 15px; height: 15px; border-radius: 50%; border: 2px solid currentColor; border-right-color: transparent; display: inline-block; animation: spin .8s linear infinite; flex: 0 0 auto; }
  @keyframes spin { to { transform: rotate(360deg); } }
  .result-card { padding: 18px; }
  .welcome h2 { margin: 4px 0 6px; font-size: 21px; }
  .welcome p { margin: 6px 0; color: #334155; }
  .flow-grid { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 8px; margin: 14px 0 10px; }
  .flow-step { background: var(--soft); border: 1px solid var(--line); border-radius: 10px; padding: 10px; font-size: 12px; }
  .flow-step b { display: block; color: var(--navy); font-size: 12.5px; margin-bottom: 2px; }
  .result-top { display: flex; justify-content: space-between; gap: 14px; align-items: flex-start; flex-wrap: wrap; padding-bottom: 12px; border-bottom: 1px solid var(--line); }
  .result-title { display: flex; align-items: center; flex-wrap: wrap; gap: 9px; margin-top: 5px; }
  .decision-badge { display: inline-block; padding: 4px 12px; border-radius: 999px; font-weight: 800; font-size: 13px; letter-spacing: .04em; }
  .decision-badge.ok { background: var(--green-soft); color: #14532d; }
  .decision-badge.warn { background: var(--amber-soft); color: #78350f; }
  .decision-badge.bad { background: var(--red-soft); color: #7f1d1d; }
  .reason-code { font-weight: 700; font-size: 16px; color: var(--navy); }
  .amount { font-weight: 700; font-size: 17px; color: var(--navy); }
  .meta-line { margin-top: 6px; color: var(--muted); font-size: 12.5px; }
  .chip { display: inline-block; padding: 3px 8px; border-radius: 999px; background: var(--soft); border: 1px solid var(--line); font-size: 11.5px; margin: 2px 3px 2px 0; }
  .chip.ok { background: var(--green-soft); border-color: #bbf7d0; color: #14532d; }
  .chip.warn { background: var(--amber-soft); border-color: #fde68a; color: #78350f; }
  .chip.bad { background: var(--red-soft); border-color: #fecaca; color: #7f1d1d; }
  .chip.info { background: var(--blue-soft); border-color: #bfdbfe; color: #1e3a8a; }
  .section { margin-top: 16px; }
  .section h3 { margin: 0 0 7px; font-size: 13px; letter-spacing: .02em; color: #334155; }
  .plan-steps { display: flex; flex-wrap: wrap; gap: 6px; align-items: center; margin: 6px 0; }
  .step { padding: 5px 9px; border-radius: 8px; font-size: 12px; font-weight: 600; border: 1px solid var(--line); }
  .step.on { background: #ecfdf5; border-color: #a7f3d0; color: #065f46; }
  .step.off { background: #f1f5f9; color: #64748b; text-decoration: line-through; }
  .why { font-size: 13px; color: #334155; margin: 6px 0; }
  .skip-list { margin: 4px 0 0; padding-left: 18px; color: var(--muted); font-size: 12px; }
  .explain { background: #f8fafc; border-left: 3px solid var(--teal); padding: 9px 12px; border-radius: 0 8px 8px 0; font-size: 13px; color: #1e293b; }
  .kv { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 7px 14px; font-size: 12.5px; }
  .kv div { background: var(--soft); border: 1px solid var(--line); border-radius: 8px; padding: 7px 9px; min-width: 0; overflow-wrap: anywhere; }
  .kv span { display: block; color: var(--muted); font-size: 11px; }
  .table-wrap { overflow-x: auto; border: 1px solid var(--line); border-radius: 10px; }
  table { border-collapse: collapse; width: 100%; font-size: 12px; }
  th { text-align: left; background: #f1f5f9; color: #475569; font-size: 11px; text-transform: uppercase; letter-spacing: .04em; padding: 7px 8px; white-space: nowrap; }
  td { padding: 7px 8px; border-top: 1px solid var(--line); vertical-align: top; }
  td.num { white-space: nowrap; }
  tr.flagged td { background: #fffbeb; }
  .bad-text { color: #b91c1c; font-weight: 700; }
  .flag { display: inline-block; background: var(--red-soft); color: #7f1d1d; border-radius: 5px; padding: 1px 5px; font-size: 10.5px; font-weight: 700; }
  .approval-box { margin-top: 16px; border: 1px solid #fcd34d; background: #fffbeb; border-radius: 12px; padding: 13px; }
  .approval-title { font-weight: 700; color: #78350f; margin-bottom: 3px; }
  .approval-box p { margin: 3px 0 9px; font-size: 12.5px; color: #78350f; }
  input[type=text], select { font: inherit; font-size: 12.5px; padding: 6px 8px; border-radius: 8px; border: 1px solid #cbd5e1; background: #fff; color: var(--ink); }
  .approval-actions { display: flex; flex-wrap: wrap; gap: 8px; align-items: center; margin: 8px 0; }
  .change-box { margin-top: 8px; }
  .change-box summary { cursor: pointer; font-weight: 600; font-size: 12.5px; color: #92400e; }
  .change-row { display: flex; flex-wrap: wrap; gap: 7px; align-items: center; margin-top: 8px; }
  .btn { border: 1px solid transparent; border-radius: 9px; padding: 7px 12px; font: inherit; font-size: 12.5px; font-weight: 700; cursor: pointer; }
  .btn:disabled { opacity: .55; cursor: wait; }
  .btn.ok { background: #15803d; color: #fff; }
  .btn.bad { background: #fff; color: #b91c1c; border-color: #fca5a5; }
  .btn.warn { background: #b45309; color: #fff; }
  .btn.ghost { background: #fff; color: #0f766e; border-color: #99f6e4; }
  .link-btn { border: none; background: none; color: var(--teal); font: inherit; font-size: 12px; font-weight: 700; cursor: pointer; padding: 0; }
  .link-btn:hover { text-decoration: underline; }
  .approval-done { margin-top: 12px; font-size: 12.5px; color: #475569; background: var(--soft); border: 1px solid var(--line); border-radius: 9px; padding: 8px 10px; }
  .writes-list { margin: 4px 0 0; padding-left: 18px; }
  .result-foot { margin-top: 14px; padding-top: 10px; border-top: 1px dashed var(--line); display: flex; flex-wrap: wrap; justify-content: space-between; gap: 8px; font-size: 11.5px; color: var(--muted); }
  .feed-item { border-top: 1px solid var(--line); padding: 8px 0; }
  .feed-item:first-child { border-top: none; padding-top: 2px; }
  .feed-top { display: flex; justify-content: space-between; gap: 8px; align-items: center; }
  .feed-actions { display: flex; justify-content: space-between; align-items: center; margin-top: 3px; }
  .pill { display: inline-block; padding: 1px 8px; border-radius: 999px; font-size: 11px; font-weight: 700; }
  .pill.ok { background: var(--green-soft); color: #14532d; }
  .pill.warn { background: var(--amber-soft); color: #78350f; }
  .pill.bad { background: var(--red-soft); color: #7f1d1d; }
  .pill.info { background: var(--blue-soft); color: #1e3a8a; }
  .empty { color: var(--muted); font-size: 12.5px; margin: 4px 0; }
  .file-btn { display: flex; justify-content: space-between; align-items: center; width: 100%; gap: 8px; text-align: left; border: 1px solid var(--line); background: #fff; border-radius: 9px; padding: 7px 9px; margin-bottom: 6px; cursor: pointer; font: inherit; color: inherit; }
  .file-btn:hover { border-color: var(--teal); background: #f0fdfa; }
  .modal { position: fixed; inset: 0; background: rgba(15,23,42,.55); display: flex; align-items: center; justify-content: center; padding: 22px; z-index: 50; }
  .modal-card { background: #fff; border-radius: 14px; width: min(900px, 100%); max-height: 86vh; display: flex; flex-direction: column; box-shadow: 0 25px 70px rgba(0,0,0,.35); overflow: hidden; }
  .modal-head { display: flex; justify-content: space-between; align-items: center; gap: 10px; padding: 12px 16px; border-bottom: 1px solid var(--line); background: #f8fafc; }
  .modal-head h3 { margin: 0; font-size: 14px; overflow-wrap: anywhere; }
  .modal-head button { border: 1px solid var(--line); background: #fff; border-radius: 8px; width: 28px; height: 28px; cursor: pointer; font-size: 14px; }
  .modal pre { margin: 0; padding: 16px; overflow: auto; white-space: pre-wrap; overflow-wrap: anywhere; font-family: Consolas, "Cascadia Mono", Menlo, monospace; font-size: 12.5px; line-height: 1.5; color: #1e293b; }
  @media (max-width: 1180px) { main.layout { grid-template-columns: 290px minmax(0, 1fr); } main.layout > .col:last-child { grid-column: 1 / -1; display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); } }
  @media (max-width: 820px) { main.layout { grid-template-columns: 1fr; } main.layout > .col:last-child { grid-template-columns: 1fr; } .flow-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); } .kv { grid-template-columns: 1fr; } }
</style>
</head>
<body>
<header class="top">
  <div class="top-row">
    <div>
      <div class="eyebrow">Kestrel Auto Components · AP-POL 4.2 · Use case UC1</div>
      <h1>Invoice Exception Desk</h1>
      <p class="sub">One orchestrator, four specialist agents, data through tools only, and an authoritative deterministic policy check.</p>
    </div>
    <div class="badges" id="modelBadges"></div>
  </div>
  <div class="mode-note" id="modeNote"></div>
</header>

<main class="layout">
  <aside class="col">
    <section class="card">
      <div class="card-head"><h2>Run a case</h2><span class="hint">Click a case to run</span></div>
      <label class="toggle"><input type="checkbox" id="pauseToggle" checked> <span>Pause for AP manager approval when required</span></label>
      <p class="small-note">Checked: holds, escalations and payments over ₹5,00,000 pause until you approve, reject or change them. Unchecked: auto-save (Part A).</p>
      <div id="caseList"><p class="empty">Loading cases…</p></div>
    </section>
  </aside>

  <section class="col">
    <div id="runState" class="banner hidden"></div>
    <div id="resultPanel" class="card result-card">
      <div class="welcome">
        <div class="eyebrow">How it runs</div>
        <h2>Pick a case on the left</h2>
        <p>The orchestrator reads triage facts, chooses the smallest safe team of specialists, and explains why. Specialists read the data pack only through allow-listed tools, then the deterministic <b>PolicyEngine</b> checks AP-POL 4.2.</p>
        <div class="flow-grid">
          <div class="flow-step"><b>1 · Triage</b>Orchestrator calls <span class="mono">triage_invoice</span></div>
          <div class="flow-step"><b>2 · Plan</b>Chooses 2, 3 or 4 specialists</div>
          <div class="flow-step"><b>3 · Check</b>Tools + policy engine reconcile</div>
          <div class="flow-step"><b>4 · Save</b>Decision to <span class="mono">mock_system/</span></div>
        </div>
        <p class="small">Source files are read-only. A pending approval writes nothing until you act. Every run leaves a trace in <span class="mono">code/runs/&lt;run_id&gt;/</span>.</p>
      </div>
    </div>
  </section>

  <aside class="col">
    <section class="card">
      <div class="card-head"><h2>Saved decisions</h2><button class="link-btn" id="refreshBtn" type="button">Refresh</button></div>
      <p class="small" style="margin:-4px 0 8px">Latest lines in <span class="mono">mock_system/erp_payment_status.jsonl</span></p>
      <div id="erpList"><p class="empty">No decisions saved yet.</p></div>
    </section>
    <section class="card">
      <div class="card-head"><h2>Vendor hold emails</h2><span class="hint">mock_system/outbox/</span></div>
      <div id="outboxList"><p class="empty">No hold emails yet.</p></div>
    </section>
    <section class="card">
      <div class="card-head"><h2>Recent runs</h2><span class="hint">click Open to inspect or approve</span></div>
      <div id="recentList"><p class="empty">No runs yet.</p></div>
    </section>
  </aside>
</main>

<div id="modal" class="modal hidden" role="dialog" aria-modal="true">
  <div class="modal-card">
    <div class="modal-head"><h3 id="modalTitle"></h3><button type="button" data-modal-close aria-label="Close">✕</button></div>
    <pre id="modalBody"></pre>
  </div>
</div>

<script>
const SPEC_LABELS = { document: 'Document Intake', match: 'Three-Way Match', risk: 'Risk & Compliance', policy: 'Policy & Decision' };
const ORDER = ['document', 'match', 'risk', 'policy'];
const REASONS = ['CLEAN_MATCH', 'QTY_SHORT', 'PRICE_VARIANCE', 'GST_MISMATCH', 'DUPLICATE', 'BANK_CHANGE_RISK', 'VENDOR_BLOCKED', 'MISSING_GRN', 'UNKNOWN_PO'];
let currentState = { cases: { samples: [], tests: [] } };
let currentResult = null;
let busy = false;

const $ = (id) => document.getElementById(id);
const esc = (value) => String(value ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const money = (value) => (value === null || value === undefined) ? '—' : '₹' + Number(value).toLocaleString('en-IN', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
const when = (iso) => { if (!iso) return ''; const d = new Date(iso); return isNaN(d.getTime()) ? String(iso) : d.toLocaleString('en-IN', { dateStyle: 'medium', timeStyle: 'short' }); };
const approvalClass = (status) => status === 'pending' ? 'warn' : (status === 'rejected' ? 'bad' : (status === 'changed' ? 'info' : 'ok'));
const decisionClass = (decision) => ({ pay: 'ok', hold: 'warn', escalate: 'bad' }[decision] || 'neutral');
const erpClass = (status) => ({ paid: 'ok', held: 'warn', escalated: 'bad' }[status] || 'info');

async function api(path, options) {
  const response = await fetch(path, options || {});
  let data;
  try { data = await response.json(); } catch (err) { throw new Error('Server returned invalid JSON (HTTP ' + response.status + ')'); }
  if (!response.ok || !data.ok) throw new Error(data.error || ('HTTP ' + response.status));
  return data;
}

function showBanner(html, kind, spinning) {
  const el = $('runState');
  el.className = 'banner ' + (kind || 'info');
  el.innerHTML = (spinning ? '<span class="spinner"></span>' : '') + '<div>' + html + '</div>';
}
function hideBanner() { const el = $('runState'); el.className = 'banner hidden'; el.innerHTML = ''; }

function renderHeader(state) {
  const models = state.models || {};
  const o = models.orchestrator || {};
  const s = models.specialist || {};
  const offline = o.offline && s.offline;
  const badges = [];
  if (offline) {
    badges.push('<span class="badge offline">Offline deterministic mode</span>');
  } else {
    badges.push('<span class="badge live">Orchestrator · ' + esc(o.provider + ' / ' + o.model) + '</span>');
    badges.push('<span class="badge live">Specialists · ' + esc(s.provider + ' / ' + s.model) + '</span>');
  }
  badges.push('<span class="badge">CLI approval default · ' + esc(models.approval_mode || 'auto') + '</span>');
  $('modelBadges').innerHTML = badges.join('');
  $('modeNote').textContent = offline
    ? 'No API keys in code/.env — running the deterministic offline implementation. Add GROQ_API_KEY and GEMINI_API_KEY, then restart the server for live Groq + Gemini calls.'
    : 'Live models configured from code/.env. The deterministic PolicyEngine still verifies every decision and amount.';
}

function renderCases(cases) {
  const groups = cases || { samples: [], tests: [] };
  const block = (title, items) => {
    if (!items || !items.length) return '';
    return '<div class="case-group"><div class="group-title">' + esc(title) + '</div>' + items.map((c) =>
      '<button class="case-btn" type="button" data-case="' + esc(c.key) + '"' + (busy ? ' disabled' : '') + '>' +
        '<span class="case-top"><span class="mono case-id">' + esc(c.case_id) + '</span><span class="mono muted">' + esc(c.invoice_id) + '</span></span>' +
        '<span class="case-note">' + esc(c.note || '') + '</span>' +
      '</button>'
    ).join('') + '</div>';
  };
  $('caseList').innerHTML = block('Provided samples · 5', groups.samples) + block('Custom tests · 18', groups.tests);
}

function renderSide(state) {
  const erp = state.mock_entries || [];
  $('erpList').innerHTML = erp.length ? erp.map((e) =>
    '<div class="feed-item">' +
      '<div class="feed-top"><span class="mono"><b>' + esc(e.invoice_id) + '</b></span><span class="pill ' + erpClass(e.status) + '">' + esc(e.status) + '</span></div>' +
      '<div class="small">' + esc(e.reason || '') + ' · decision ' + esc(e.decision || '') + ' · approval ' + esc(e.approval || '') + '</div>' +
      '<div class="small muted">' + esc(when(e.time)) + ' · <span class="mono">' + esc(String(e.run_id || '').slice(-13)) + '</span></div>' +
    '</div>'
  ).join('') : '<p class="empty">No decisions saved yet. Run a case to write to mock_system/.</p>';

  const outbox = state.outbox || [];
  $('outboxList').innerHTML = outbox.length ? outbox.map((o) =>
    '<button class="file-btn" type="button" data-outbox="' + esc(o.invoice_id) + '">' +
      '<span class="mono">' + esc(o.invoice_id) + '.md</span><span class="small muted">' + esc(when(o.when)) + '</span>' +
    '</button>'
  ).join('') : '<p class="empty">No hold emails yet. Holds write one here; escalations do not.</p>';

  const recent = state.recent_runs || [];
  $('recentList').innerHTML = recent.length ? recent.map((r) =>
    '<div class="feed-item">' +
      '<div class="feed-top"><span class="mono"><b>' + esc(r.case_id) + '</b> · ' + esc(r.invoice_id) + '</span><span class="pill ' + decisionClass(r.decision) + '">' + esc(r.decision || '') + '</span></div>' +
      '<div class="small">' + esc(r.reason_code || '') + ' · ' + money(r.amount) + ' · ' + (r.pending ? '<b class="bad-text">approval pending</b>' : esc(r.approval || '')) + '</div>' +
      '<div class="feed-actions"><span class="small muted">' + esc(when(r.when)) + '</span><button class="link-btn" type="button" data-open-run="' + esc(r.run_id) + '">Open</button></div>' +
    '</div>'
  ).join('') : '<p class="empty">No runs yet.</p>';
}

async function refreshState() {
  const data = await api('/api/state');
  currentState = data;
  renderHeader(data);
  renderSide(data);
  return data;
}

function linesTable(lines) {
  if (!lines || !lines.length) return '<p class="empty">No line evidence.</p>';
  const rows = lines.map((l) => {
    const flags = l.flags || [];
    const delta = (typeof l.price_delta_pct === 'number' && l.price_delta_pct !== 0) ? ' (' + (l.price_delta_pct > 0 ? '+' : '') + l.price_delta_pct.toFixed(2) + '%)' : '';
    const gstBad = l.gst_rate_ok === false || l.gst_amount_ok === false;
    return '<tr class="' + (flags.length ? 'flagged' : '') + '">' +
      '<td class="mono">' + esc(l.line_id) + '</td>' +
      '<td><div>' + esc(l.description || '') + '</div><div class="small mono">' + esc(l.item_code || '') + '</div></td>' +
      '<td class="num ' + (l.qty_ok === false ? 'bad-text' : '') + '">' + esc(l.qty_invoiced) + ' <span class="muted">/ ' + esc(l.qty_received ?? '—') + '</span></td>' +
      '<td class="num ' + (l.price_ok === false ? 'bad-text' : '') + '">' + money(l.unit_price) + '<div class="small muted">expected ' + money(l.expected_price) + esc(delta) + '</div></td>' +
      '<td class="num ' + (gstBad ? 'bad-text' : '') + '">' + esc(l.gst_rate) + '% <span class="muted">vs ' + esc(l.expected_gst_rate) + '%</span></td>' +
      '<td>' + (flags.length ? flags.map((f) => '<span class="flag">' + esc(f) + '</span>').join(' ') : '<span class="muted">ok</span>') + '</td>' +
    '</tr>';
  }).join('');
  return '<div class="table-wrap"><table><thead><tr><th>Line</th><th>Item</th><th>Qty inv / GRN</th><th>Unit price</th><th>GST rate</th><th>Flags</th></tr></thead><tbody>' + rows + '</tbody></table></div>';
}

function showResult(r) {
  currentResult = r;
  const approval = r.approval || {};
  const apprStatus = approval.status || 'n/a';
  const plan = r.plan || {};
  const specialists = plan.specialists || [];
  const skipped = (plan.skipped || []);
  const v = r.verification || {};
  const steps = ORDER.map((name) => specialists.includes(name)
    ? '<span class="step on">✓ ' + esc(SPEC_LABELS[name]) + '</span>'
    : '<span class="step off" title="' + esc((skipped.find((x) => x.name === name) || {}).reason || 'skipped') + '">— ' + esc(SPEC_LABELS[name]) + '</span>'
  ).join('');
  const skippedList = skipped.length
    ? '<ul class="skip-list">' + skipped.map((s) => '<li><b>' + esc(SPEC_LABELS[s.name] || s.name) + '</b> skipped — ' + esc(s.reason || '') + '</li>').join('') + '</ul>'
    : '';
  const writes = r.writes || [];
  let writesHtml = '';
  if (writes.length) {
    writesHtml = '<div class="section"><h3>Saved to mock system</h3><ul class="writes-list">' + writes.map((w) => '<li class="mono">' + esc(w.path) + '</li>').join('') + '</ul></div>';
  } else if (apprStatus === 'pending') {
    writesHtml = '<div class="section"><p class="small">Nothing has been written to <span class="mono">mock_system/</span> yet. Approve or change the decision to save it; reject to discard it.</p></div>';
  } else if (apprStatus === 'rejected') {
    writesHtml = '<div class="section"><p class="small">Rejected by the reviewer — nothing was written to <span class="mono">mock_system/</span>.</p></div>';
  }

  let approvalHtml = '';
  if (apprStatus === 'pending') {
    const reasonOptions = '<option value="">(keep current reason)</option>' + REASONS.map((code) => '<option value="' + code + '">' + code + '</option>').join('');
    approvalHtml =
      '<div class="approval-box">' +
        '<div class="approval-title">AP manager approval required</div>' +
        '<p>Why: ' + esc(approval.reason || 'holds, escalations and payments over ₹5,00,000 need approval') + '. This decision is paused in <span class="mono">runs/' + esc(r.trace_id) + '/state.json</span> and survives a restart.</p>' +
        '<input type="text" id="approvalNote" placeholder="Reviewer note (optional)" style="width:100%;max-width:440px">' +
        '<div class="approval-actions">' +
          '<button type="button" class="btn ok" data-approve="' + esc(r.trace_id) + '">Approve &amp; save</button>' +
          '<button type="button" class="btn bad" data-reject="' + esc(r.trace_id) + '">Reject — write nothing</button>' +
          '<button type="button" class="btn ghost" data-trace="' + esc(r.trace_id) + '">View trace.md</button>' +
        '</div>' +
        '<details class="change-box"><summary>Change the decision before saving</summary>' +
          '<div class="change-row">' +
            '<select id="changeDecision"><option value="pay">pay</option><option value="hold">hold</option><option value="escalate">escalate</option></select>' +
            '<select id="changeReason">' + reasonOptions + '</select>' +
            '<button type="button" class="btn warn" data-change="' + esc(r.trace_id) + '">Apply change</button>' +
          '</div>' +
        '</details>' +
      '</div>';
  } else {
    const noteText = approval.note || approval.change_note || '';
    approvalHtml = '<div class="approval-done">Approval: <b>' + esc(apprStatus) + '</b>' +
      (approval.decided_by ? ' by ' + esc(approval.decided_by) : '') +
      (approval.decided_at ? ' · ' + esc(when(approval.decided_at)) : '') +
      (approval.changed_from ? ' · changed from ' + esc(approval.changed_from) : '') +
      (noteText ? ' · ' + esc(noteText) : '') + '</div>';
  }

  const mu = r.model_usage || {};
  const om = (r.models || {}).orchestrator || {};
  const sm = (r.models || {}).specialist || {};
  const modeText = (om.provider === 'mock' && sm.provider === 'mock')
    ? 'offline deterministic'
    : esc(om.provider + '/' + om.model + ' + ' + sm.provider + '/' + sm.model);

  $('resultPanel').innerHTML =
    '<div class="result-top">' +
      '<div>' +
        '<div class="eyebrow">Run result · <span class="mono">' + esc(r.trace_id) + '</span></div>' +
        '<div class="result-title">' +
          '<span class="decision-badge ' + decisionClass(r.decision) + '">' + esc(String(r.decision || '').toUpperCase()) + '</span>' +
          '<span class="reason-code">' + esc(r.reason_code || '') + '</span>' +
          '<span class="amount">' + money(r.amount) + '</span>' +
        '</div>' +
        '<div class="meta-line"><b>' + esc(r.case_id) + '</b> · ' + esc(r.invoice_id) + ' · needs_human: <b>' + (r.needs_human ? 'yes' : 'no') + '</b> · approval: <span class="chip ' + approvalClass(apprStatus) + '">' + esc(apprStatus) + '</span></div>' +
      '</div>' +
      (apprStatus === 'pending' ? '' : '<div><button type="button" class="btn ghost" data-trace="' + esc(r.trace_id) + '">View trace.md</button></div>') +
    '</div>' +

    '<div class="section"><h3>Orchestrator plan</h3><div class="plan-steps">' + steps + '</div>' +
      (plan.why ? '<div class="why">' + esc(plan.why) + '</div>' : '') + skippedList +
    '</div>' +

    '<div class="section"><h3>Explanation</h3><div class="explain">' + esc(r.explanation || '') + '</div></div>' +

    approvalHtml +

    '<div class="section"><h3>Line evidence</h3>' + linesTable(r.lines) + '</div>' +

    '<div class="section"><h3>Verification against the deterministic policy engine</h3><div class="kv">' +
      '<div><span>Policy agent agrees</span>' + (v.policy_agrees_with_engine ? 'yes' : 'no') + '</div>' +
      '<div><span>Policy override</span>' + (v.policy_override ? 'yes' : 'no') + '</div>' +
      '<div><span>Send-backs</span>' + esc(v.send_backs ?? 0) + (v.unresolved_disagreements && v.unresolved_disagreements.length ? ' · unresolved: ' + esc(v.unresolved_disagreements.join('; ')) : '') + '</div>' +
      '<div><span>Explanation source</span>' + esc(v.explanation_source || 'engine') + '</div>' +
      '<div><span>Engine decision / reason</span>' + esc(v.engine_decision || '') + ' / ' + esc(v.engine_reason_code || '') + '</div>' +
      '<div><span>Other reasons</span>' + esc((r.other_reasons || []).join(', ') || 'none') + '</div>' +
    '</div></div>' +

    '<div class="section"><h3>Citations</h3><div>' + (r.citations || []).map((c) => '<span class="chip mono">' + esc(c) + '</span>').join('') + '</div></div>' +

    writesHtml +

    '<div class="result-foot">' +
      '<span>Mode: ' + modeText + ' · calls ' + esc(mu.model_calls ?? 0) + ' · attempts ' + esc(mu.model_attempts ?? 0) + ' · ' + esc(mu.total_tokens ?? 0) + ' tokens · ' + esc(r.duration_ms ?? 0) + ' ms</span>' +
      '<span>Result saved to <span class="mono">code/out/' + esc(r.case_id) + '.json</span></span>' +
    '</div>';
}

async function runCase(caseKey) {
  if (busy) return;
  busy = true;
  document.body.classList.add('busy');
  renderCases(currentState.cases);
  showBanner('Running <b>' + esc(caseKey) + '</b> — the orchestrator is triaging and specialists are calling tools…', 'info', true);
  try {
    const data = await api('/api/run', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ case_key: caseKey, pause_for_approval: $('pauseToggle').checked })
    });
    hideBanner();
    showResult(data.result);
    await refreshState();
  } catch (err) {
    showBanner('Run failed: <b>' + esc(err.message) + '</b>', 'error');
  } finally {
    busy = false;
    document.body.classList.remove('busy');
    renderCases(currentState.cases);
  }
}

async function approveRun(runId, action) {
  if (busy) return;
  const payload = { run_id: runId, action: action };
  const noteEl = $('approvalNote');
  if (noteEl && noteEl.value.trim()) payload.note = noteEl.value.trim();
  if (action === 'change') {
    const decisionEl = $('changeDecision');
    const reasonEl = $('changeReason');
    if (decisionEl && decisionEl.value) payload.decision = decisionEl.value;
    if (reasonEl && reasonEl.value) payload.reason = reasonEl.value;
    if (!payload.decision) { showBanner('Choose a new decision before applying a change.', 'error'); return; }
  }
  busy = true;
  document.body.classList.add('busy');
  renderCases(currentState.cases);
  const verb = action === 'approve' ? 'Approving' : action === 'reject' ? 'Rejecting' : 'Applying change to';
  showBanner(verb + ' <b>' + esc(runId) + '</b>…', 'info', true);
  try {
    const data = await api('/api/approve', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload)
    });
    hideBanner();
    showResult(data.result);
    await refreshState();
  } catch (err) {
    showBanner('Approval failed: <b>' + esc(err.message) + '</b>', 'error');
  } finally {
    busy = false;
    document.body.classList.remove('busy');
    renderCases(currentState.cases);
  }
}

async function openRun(runId) {
  try {
    const data = await api('/api/runs/' + encodeURIComponent(runId));
    hideBanner();
    showResult(data.result);
  } catch (err) { showBanner('Could not open run: <b>' + esc(err.message) + '</b>', 'error'); }
}

function openModal(title, body) {
  $('modalTitle').textContent = title;
  $('modalBody').textContent = body;
  $('modal').classList.remove('hidden');
}
function closeModal() { $('modal').classList.add('hidden'); }

async function openTrace(runId) {
  try {
    const data = await api('/api/trace/' + encodeURIComponent(runId));
    openModal('trace.md · ' + runId, data.content);
  } catch (err) { showBanner('Could not load trace: <b>' + esc(err.message) + '</b>', 'error'); }
}
async function openOutbox(invoiceId) {
  try {
    const data = await api('/api/outbox/' + encodeURIComponent(invoiceId));
    openModal('mock_system/outbox/' + invoiceId + '.md', data.content);
  } catch (err) { showBanner('Could not load outbox email: <b>' + esc(err.message) + '</b>', 'error'); }
}

document.addEventListener('click', (event) => {
  const target = event.target.closest('[data-case],[data-approve],[data-reject],[data-change],[data-trace],[data-open-run],[data-outbox],[data-modal-close]');
  if (!target) return;
  if (target.dataset.case !== undefined) runCase(target.dataset.case);
  else if (target.dataset.approve !== undefined) approveRun(target.dataset.approve, 'approve');
  else if (target.dataset.reject !== undefined) approveRun(target.dataset.reject, 'reject');
  else if (target.dataset.change !== undefined) approveRun(target.dataset.change, 'change');
  else if (target.dataset.trace !== undefined) openTrace(target.dataset.trace);
  else if (target.dataset.openRun !== undefined) openRun(target.dataset.openRun);
  else if (target.dataset.outbox !== undefined) openOutbox(target.dataset.outbox);
  else if (target.dataset.modalClose !== undefined) closeModal();
});
$('modal').addEventListener('click', (event) => { if (event.target === $('modal')) closeModal(); });
document.addEventListener('keydown', (event) => { if (event.key === 'Escape') closeModal(); });
$('refreshBtn').addEventListener('click', async () => {
  try { await refreshState(); renderCases(currentState.cases); } catch (err) { showBanner('Refresh failed: <b>' + esc(err.message) + '</b>', 'error'); }
});

(async function boot() {
  try {
    await refreshState();
    renderCases(currentState.cases);
  } catch (err) {
    showBanner('Could not load dashboard state: <b>' + esc(err.message) + '</b>', 'error');
  }
})();
</script>
</body>
</html>
"""
