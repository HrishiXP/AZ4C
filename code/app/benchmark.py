"""Compare two live models in isolated subprocesses on identical inputs."""
import argparse
import json
import os
from pathlib import Path
import statistics
import subprocess
import sys

from app.__main__ import CODE_DIR, config, run_case, score_case


def read(path):
    return json.loads(path.read_text(encoding="utf8"))


def measure(path, provider, model):
    result = run_case(read(path), auto_approve=True, write_mock=False)
    trace = read(config.runs_dir() / result["trace_id"] / "trace.json")
    events = trace["events"]
    calls = [e for e in events if e["event"] == "llm_call"]
    successes = [e for e in calls if e["status"] == "ok"]
    live = bool(successes) and all(
        e["provider"] == provider and e["model"] == model and not e["cache_hit"]
        for e in successes
    ) and not any(e["event"] in {"agent_fallback", "plan_fallback", "llm_error"}
                  or str(e.get("mode", "")).startswith("deterministic") for e in events)
    expected = path.parent / "expected" / path.name
    if not expected.exists():
        expected = path.parent.parent / "expected" / path.name
    return dict(case=path.stem, model=model, provider=provider, live=live,
                score=score_case(result, read(expected)),
                duration_ms=result["duration_ms"], trace_id=result["trace_id"],
                usage=result["model_usage"])


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--cases", type=Path, default=Path("../samples"))
    parser.add_argument("--models", nargs=2, help="Two provider/model identifiers")
    parser.add_argument("--worker")
    args = parser.parse_args()
    paths = sorted(args.cases.glob("*.json"))
    if not paths:
        parser.error("No case files found")
    if args.worker:
        provider, model = args.worker.split("/", 1)
        os.environ.update(LLM_MODE=provider, LLM_CACHE="0", ORCHESTRATOR_MODEL=model,
                          SPECIALIST_MODEL=model)
        os.environ["GEMINI_API_KEY" if provider == "groq" else "GROQ_API_KEY"] = ""
        rows = []
        for path in paths:
            row = measure(path, provider, model)
            print(path.stem, model, row["live"], row["score"], flush=True)
            rows.append(row)
            if not row["usage"]["model_calls"]:
                sys.exit("No successful model calls. Check provider access and quotas.")
        Path(".cache").mkdir(exist_ok=True)
        Path(".cache/benchmark.json").write_text(json.dumps(rows))
        return
    os.environ["LLM_MAX_RETRIES"] = os.getenv("BENCHMARK_ATTEMPTS", "6")
    providers = {k for k, v in config.providers().items() if v.available}
    models = args.models or ["groq/openai/gpt-oss-120b",
                             "gemini/gemini-2.5-flash" if "gemini" in providers else
                             "groq/openai/gpt-oss-20b"]
    if len(set(models)) != 2 or any(m.partition("/")[0] not in providers for m in models):
        parser.error("Configure the selected providers in code/.env and select two distinct models.")
    report = {}
    for model in models:
        subprocess.run([sys.executable, "-m", "app.benchmark", "--worker", model,
                        "--cases", str(args.cases)], cwd=CODE_DIR, check=True)
        rows = read(Path(".cache/benchmark.json"))
        valid = [r for r in rows if r["live"]]
        report[model] = dict(live_cases=len(valid), cases=len(rows),
                             pipeline_score=statistics.mean(r["score"] for r in rows),
                             median_ms=statistics.median(r["duration_ms"] for r in rows),
                             tokens=sum(r["usage"]["total_tokens"] for r in rows),
                             estimated_cost_usd=0, rows=rows)
    out = Path("docs/comparison.json")
    out.write_text(json.dumps(report, indent=2))
    print(out)
    if any(v["live_cases"] != len(paths) for v in report.values()):
        sys.exit("Incomplete comparison. Review fallback cases before reporting results.")


if __name__ == "__main__":
    main()
