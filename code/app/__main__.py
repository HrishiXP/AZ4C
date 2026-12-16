"""Entry point for the invoice exception desk.

Run these from the code/ folder:

    python -m app run --case ../samples/UC1-S01.json --out out/UC1-S01.json
    python -m app run --case <case.json> --out <result.json> --auto-approve
    python -m app approve <run_id> --action approve|reject|change
    python -m app eval --cases tests/cases
    python -m app serve --port 8000          (local web dashboard)
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

CODE_DIR = Path(__file__).resolve().parent.parent
REPO_DIR = CODE_DIR.parent


def load_env_file(path: Path) -> None:
    """Load KEY=value lines from code/.env. Variables already set take priority."""
    if not path.is_file():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        if line.lower().startswith("export "):
            line = line[7:].strip()
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in {'"', "'"}:
            value = value[1:-1]
        if key:
            os.environ.setdefault(key, value)


load_env_file(CODE_DIR / ".env")

from . import approvals, config  # noqa: E402
from .orchestrator import run_case  # noqa: E402
from .scoring import score_case as _score_case  # noqa: E402


def score_case(result: dict, expected: dict) -> float:
    return _score_case(result, expected)


def cmd_run(args) -> None:
    case = json.loads(Path(args.case).read_text(encoding="utf-8"))
    out = Path(args.out)
    result = run_case(
        case,
        auto_approve=bool(args.auto_approve),
        write_mock=True,
        out_path=str(out.resolve()),
    )
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(result, indent=2, ensure_ascii=False), encoding="utf-8")

    plan = result.get("plan", {})
    print(f"Run {result['trace_id']}")
    print(f"Plan: {', '.join(plan.get('specialists', [])) or '(none)'}")
    for skipped in plan.get("skipped", []):
        print(f"  skipped {skipped.get('name')}: {skipped.get('reason')}")
    print(
        f"Decision: {result['decision']} | {result['reason_code']} | "
        f"amount={result['amount']} | needs_human={result['needs_human']}"
    )
    print(f"Approval: {result['approval'].get('status')} ({result['approval'].get('mode')})")
    for write in result.get("writes", []):
        print(f"Saved: {write.get('path')}")
    if result["approval"].get("status") == "pending":
        print(f"Paused. Resume with: python -m app approve {result['trace_id']} --action approve")
    print(f"Trace: {(config.runs_dir() / result['trace_id'] / 'trace.md')}")
    print(f"Result: {out}")


def cmd_eval(args) -> None:
    cases_dir = Path(args.cases).resolve()
    expected_dir = cases_dir / "expected"
    if not expected_dir.is_dir():
        expected_dir = cases_dir.parent / "expected"
    per_case = []
    for case_file in sorted(cases_dir.glob("*.json")):
        case = json.loads(case_file.read_text(encoding="utf-8"))
        expected = json.loads((expected_dir / case_file.name).read_text(encoding="utf-8"))
        try:
            result = run_case(case, auto_approve=True, write_mock=False)
            out = CODE_DIR / "out" / case_file.name
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text(json.dumps(result, indent=2, ensure_ascii=False), encoding="utf-8")
            score = score_case(result, expected)
            detail = (
                f"{result['decision']}/{result['reason_code']} "
                f"expected={expected.get('decision')}/{expected.get('reason_code')}"
            )
        except Exception as exc:  # noqa: BLE001
            print(f"{case['case_id']}: {type(exc).__name__}: {exc}", file=sys.stderr)
            score = 0.0
            detail = "error"
        per_case.append({"case_id": case["case_id"], "score": score})
        print(f"{case['case_id']}  {score:.2f}  {detail}")
    total = round(100 * sum(c["score"] for c in per_case) / len(per_case), 1) if per_case else 0.0
    print(f"Score: {total}% over {len(per_case)} cases")
    if cases_dir.is_relative_to(CODE_DIR / "tests"):
        report = {"cases": len(per_case), "score": total, "per_case": per_case}
        (CODE_DIR / "tests" / "score.json").write_text(json.dumps(report, indent=2), encoding="utf-8")


def cmd_approve(args) -> None:
    result = approvals.resume(
        args.run_id,
        args.action,
        decision=args.decision,
        reason=args.reason,
        note=args.note,
    )
    approval = result.get("approval", {})
    print(f"Run {args.run_id}: {approval.get('status')}")
    print(f"Decision: {result.get('decision')} | {result.get('reason_code')} | amount={result.get('amount')}")
    for write in result.get("writes", []):
        print(f"Saved: {write.get('path')}")
    if approval.get("status") == "rejected":
        print("Rejected: nothing was written to mock_system/.")


def cmd_serve(args) -> None:
    from .web import serve

    serve(host=args.host, port=args.port)


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m app", description="UC1: Invoice exception desk")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("run", help="run one case end to end and write the result")
    p.add_argument("--case", required=True, help="case JSON file")
    p.add_argument("--out", required=True, help="where to write the result JSON")
    p.add_argument("--auto-approve", action="store_true", help="approve at the approval step without waiting")
    p.set_defaults(func=cmd_run)

    p = sub.add_parser("eval", help="run every case in a folder and print the score")
    p.add_argument("--cases", required=True, help="folder of case JSON files")
    p.set_defaults(func=cmd_eval)

    p = sub.add_parser("approve", help="resume a paused run")
    p.add_argument("run_id")
    p.add_argument("--action", required=True, choices=["approve", "reject", "change"])
    p.add_argument("--decision", choices=["pay", "hold", "escalate"], help="new decision when --action change")
    p.add_argument("--reason", help="optional new reason_code when --action change")
    p.add_argument("--note", help="optional reviewer note")
    p.set_defaults(func=cmd_approve)

    p = sub.add_parser("serve", help="start the local web dashboard (CLI commands above stay unchanged)")
    p.add_argument("--host", default="127.0.0.1", help="bind address (default: 127.0.0.1)")
    p.add_argument("--port", type=int, default=8000, help="port (default: 8000)")
    p.set_defaults(func=cmd_serve)

    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
