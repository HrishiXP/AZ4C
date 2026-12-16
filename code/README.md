# Invoice Exception Desk (UC1)

An agent team for the Kestrel Auto Components accounts payable desk. It checks one supplier invoice against the purchase order, goods receipts, vendor agreements, covering emails and AP-POL 4.2, then decides whether to **pay**, **hold** or **escalate**, and saves the decision to `mock_system/`.

- **Orchestrator:** 1 agent that triages the invoice, chooses the specialist team, reconciles disagreements and saves the final result.
- **Specialists:** 4 agents — Document Intake, Three-Way Match, Risk & Compliance, Policy & Decision.
- **Models:** Groq `openai/gpt-oss-120b` for the orchestrator, Gemini `gemini-2.5-flash` for specialists, through OpenAI-compatible endpoints. Only Groq and Gemini are used.
- **Authority:** a deterministic `PolicyEngine` implements AP-POL 4.2. Agents plan, read and explain; every agent answer is checked against the engine and sent back if it disagrees.
- **Audit:** every tool call and every model attempt is logged; a readable trace is written for every run.

Architecture diagram: [`docs/architecture.svg`](docs/architecture.svg) · Design notes: [`docs/architecture.md`](docs/architecture.md)

## Set up and run

Requires **Python 3.12**. All commands below run from `code/`.

```bash
cd code
python -m pip install -r requirements.txt
cp .env.example .env      # Windows: copy .env.example .env
```

Open `code/.env` and add `GROQ_API_KEY` and/or `GEMINI_API_KEY`. Keep the `GROQ_BASE_URL` and `GEMINI_BASE_URL` lines from `.env.example`. `.env` is ignored by git and must never be committed.

With both keys, the orchestrator uses Groq and specialists use Gemini. With one key, both roles use that provider. With **no keys**, `LLM_MODE=auto` automatically uses the deterministic offline implementation (`mock`) so the whole pipeline, commands and tests still work on a fresh laptop without network access. Set `LLM_MODE=mock` to force offline mode.

### Run one case

```bash
python -m app run --case ../samples/UC1-S01.json --out out/UC1-S01.json
```

This prints the plan, skipped agents, decision, approval status, saved paths and trace location. It writes:

- `out/UC1-S01.json` — full result JSON (schema-valid; includes decision, reason, amount, citations, `needs_human`, `trace_id`, line evidence, plan, verification, models, usage).
- `runs/<run_id>/trace.json`, `trace.md`, `result.json` — full audit trail.
- `logs/model_calls.jsonl` — one line per model call or attempt.
- `../mock_system/erp_payment_status.jsonl` — saved ERP status line.
- `../mock_system/outbox/<invoice_id>.md` — vendor email for **holds only**.

### Evaluate test cases

```bash
python -m app eval --cases tests/cases     # 25 custom cases; writes tests/score.json
python -m app eval --cases ../samples      # 5 sample cases
```

`eval` runs every `*.json` case in the folder and scores it against the matching file in `expected/` (or `../expected/` for the samples). Evaluation does not write to `mock_system/`.

### Human approval (Parts B/C)

```bash
# Windows PowerShell: $env:APPROVAL_MODE="human"; use `export` on macOS/Linux
APPROVAL_MODE=human python -m app run --case tests/cases/UC1-T04.json --out out/T04.json
```

If `needs_human` is true (every hold/escalation, or any payment over ₹5,00,000), the run pauses after computing the decision and prints the `run_id`. Resume it with:

```bash
python -m app approve <run_id> --action approve --note "GRN proof received"
python -m app approve <run_id> --action reject  --note "vendor will reissue"
python -m app approve <run_id> --action change  --decision escalate --reason PRICE_VARIANCE --note "changed by AP manager"
```

- `approve` saves the original decision and writes the mock-system records.
- `reject` records the rejection and writes **nothing** to `mock_system/`.
- `change` requires `--decision pay|hold|escalate`; `--reason` is optional. It writes the human-changed decision.
- Paused state lives in `runs/<run_id>/state.json`, so it survives a process restart. The `--out` file and `runs/<run_id>/result.json` are updated on resume.
- `python -m app run ... --auto-approve` approves at the approval step without waiting.
- The default is `APPROVAL_MODE=human`. Explicit `APPROVAL_MODE=auto` saves immediately (Part A behaviour) while still reporting `needs_human` and `approval.status`.

### Local web dashboard (optional)

```bash
python -m app serve --port 8000
```

Open `http://127.0.0.1:8000` in a browser. The dashboard is a thin local UI (Python standard library only, no external assets) over the same `run_case()` and `approvals.resume()` functions as the CLI: pick any sample or custom case, choose whether to pause for AP manager approval, view the orchestrator plan, explanation, line evidence, verification, citations, `trace.md` and hold emails, and approve/reject/change pending runs. It binds to `127.0.0.1` by default. The required `run`, `eval` and `approve` CLI commands are unchanged.

### Pointing at another data pack

`DATA_DIR` selects the folder that contains `data/ap.sqlite` and `docs/`. It defaults to the repository root (the parent of `code/`). Relative values resolve from `code/`:

```bash
DATA_DIR=.. python -m app run --case ../samples/UC1-S01.json --out out/UC1-S01.json
# Windows PowerShell: $env:DATA_DIR="C:\path\to\data-pack"; python -m app run ...
```

`mock_system/` is always written at the repository root, beside `code/`.

## Design

The full write-up and diagram are in [`docs/architecture.md`](docs/architecture.md) and [`docs/architecture.svg`](docs/architecture.svg).

```
case JSON
   │
   ▼
Orchestrator ── triage_invoice ──► chooses 2, 3 or 4 specialists
   │
   ├── Document Intake   (only if email or signed agreement exists)
   ├── Three-Way Match   (only if PO + GRN exist and vendor is not blocked)
   ├── Risk & Compliance (always)
   └── Policy & Decision (always)
   │
   ▼
ToolRegistry (allow-lists, JSON schemas, errors as values, every call traced)
   │                                  │
   ▼                                  ▼
read-only data pack             PolicyEngine (deterministic AP-POL 4.2)
   │                                  │
   └──────────► Orchestrator reconciles ◄┘
                send-backs up to 2, citation allow-list, explanation grounding
                         │
                         ▼
                Approval gate (auto or human pause)
                         │
                         ▼
       mock_system/ + result.json + trace + logs
```

### How the work is split

| Agent | Default model | What it does |
| --- | --- | --- |
| **Orchestrator** | Groq `openai/gpt-oss-120b` | Calls `triage_invoice`, chooses the specialist team with a reason, validates the plan, dispatches specialists (optionally in parallel), reconciles findings with the `PolicyEngine`, handles approval and saves. |
| **Document Intake** | Gemini `gemini-2.5-flash` | Reads the covering email and signed agreements as untrusted data. Detects prompt injection, extracts email claims, checks whether a signed revision covers the item and is effective on the invoice date. |
| **Three-Way Match** | Gemini `gemini-2.5-flash` | Line-level comparison: invoiced quantity vs GRN received (no tolerance), unit price vs PO or effective signed revision (±2%), GST rate vs item master, line/header GST consistency. |
| **Risk & Compliance** | Gemini `gemini-2.5-flash` | Duplicate test (same vendor, same total, normalized invoice number or dates within 7 days, earlier/paid invoice already in books), blocked vendor, bank-account change in the prior 30 days when total > ₹5,00,000, missing PO/GRN. |
| **Policy & Decision** | Gemini `gemini-2.5-flash` | Applies AP-POL §7.1 reason ordering, verifies with `run_policy_checks`, and returns the decision, reason(s), amount, `needs_human`, citations, line evidence and explanation. |

### How the orchestrator chooses

The orchestrator sees triage facts, not a fixed script. It returns a plan `{specialists, why, skipped, confidence}` validated against `PLAN_SCHEMA`. Guardrails keep the plan safe: `risk` and `policy` always run; `match` is allowed only when a PO exists, at least one GRN exists and the vendor is not blocked; `document` is allowed only when an email or agreement exists. Within those bounds the model chooses, so different inputs produce different teams:

| Case | Invoice | Triage facts | Team |
| --- | --- | --- | --- |
| `UC1-T01` | INV-20039 | PO + GRN, no email, no agreement | `match, risk, policy` |
| `UC1-T04` | INV-26003 | PO, **no GRN**, email | `document, risk, policy` |
| `UC1-T13` | INV-20339 | **vendor blocked** | `risk, policy` |
| `UC1-T17` | INV-23146 | **PO does not exist** | `risk, policy` |
| `UC1-T07` | INV-20813 | PO + GRN + email with injection | `document, match, risk, policy` |
| `UC1-T08` | INV-28432 | PO + GRN + future price revision + email | `document, match, risk, policy` |

If the model plan is unavailable or invalid after two retries, the deterministic `rule_plan` produces the same plan shape. The orchestrator can also omit an optional specialist when it is allowed but not useful; the deterministic fallback includes every eligible specialist.

### Checking, retries and reconciliation

- Each specialist's `findings` are compared with the `PolicyEngine` result in that specialist's domain. A disagreement sends work back to the specialist with the expected domain reasons, at most **twice**. Anything still unresolved is recorded in `verification.unresolved_disagreements`.
- Document applicability is cross-checked: if the engine used a signed agreement, Document Intake must mark one as applying (and vice versa), with up to two send-backs.
- The Policy & Decision agent's `decision`, `reason_code`, `amount` and `needs_human` are checked against the engine. On disagreement it is sent back up to twice; if it still disagrees, the engine result is used and `policy_override: true` is recorded.
- Policy-agent citations are merged only if allow-listed. An LLM explanation that mentions an unsupported rupee amount or record ID is rejected and replaced with the engine explanation (`explanation_source: "engine"`).
- Every agent call is also schema-validated; bad JSON or schema failures are fed back up to `AGENT_MAX_RETRIES` (default 2), then that agent falls back to its deterministic finding for that role. The deterministic fallback is the same logic used in offline mode; it still calls tools and is traced and logged.

### Parts B/C extras included

- Human approval pause/resume with persistent `state.json` (`approve` / `reject` / `change`).
- Send-back on disagreement (specialists, document applicability, policy).
- Untrusted document handling and injection detection.
- Retry/backoff, cross-provider fallback, response cache (`code/.cache/llm`).
- Parallel specialists by default (`PARALLEL_SPECIALISTS=1`).
- Per-run time, token and cost logging (`model_usage` in result; `logs/model_calls.jsonl`).
- Short business memo for the CTO in [`docs/business_writeup.md`](docs/business_writeup.md).

## Tools

Agents cannot read SQLite or the filesystem directly. Every piece of data comes through `ToolRegistry.execute`, which checks the agent allow-list, requires the tool's parameter schema, returns JSON, and records `agent`, `tool`, `args`, `ok`, `duration_ms` and a result preview in the run trace. Tool errors (unknown tool, disallowed tool, missing/invalid arguments, missing record, exception) are returned as `{"ok": false, "error": "..."}` values so the model can see and react to them; they do not crash the run.

| Tool | Arguments | Returns |
| --- | --- | --- |
| `triage_invoice` | `invoice_id` | Compact facts: header, vendor status, PO, PO line count, GRN count/IDs, email presence, agreements, line count, total, data warnings |
| `get_invoice` | `invoice_id` | Invoice header: vendor, PO, dates, subtotal, GST, total |
| `get_invoice_lines` | `invoice_id` | Line items: item, PO line, qty, price, GST rate/amount, line amount |
| `get_vendor` | `vendor_id` | Vendor master: name, GSTIN, terms, masked bank account, bank-change date, status |
| `get_purchase_order` | `po_id` | PO header and lines (item, ordered qty, unit price) |
| `get_goods_receipts` | `po_id` | GRN headers and received quantities per PO line |
| `get_item` | `item_code` | Item master: description, HSN, GST rate |
| `find_prior_invoices` | `invoice_id` | Other invoices for the same vendor with matching total and either normalized number or dates ≤7 days apart, with paid dates and whether recorded before this invoice |
| `get_payments` | `invoice_id` | Payment records for an invoice |
| `read_vendor_email` | `invoice_id` | Covering email metadata + full text, marked `untrusted: true` (or `exists: false`) |
| `read_vendor_agreement` | `vendor_id` | Signed agreement text + parsed rows (item, revised price, effective date, signed) |
| `read_policy` | none | Full AP-POL 4.2 text |
| `read_policy_section` | `section` | One rule/section, e.g. `3.2`, `4.1`, `7` |
| `run_policy_checks` | `invoice_id` | Authoritative `PolicyEngine` result: decision, reason(s), amount, citations, line evidence, `needs_human`, explanation |

Agent allow-lists are listed in [`docs/architecture.md`](docs/architecture.md) and defined in `app/agents/*.py`.

## Models used and why

| Role | Preferred provider / model | Fallback provider / model | Why |
| --- | --- | --- | --- |
| **Orchestrator** | Groq `openai/gpt-oss-120b` | Gemini `gemini-2.5-flash` (if Gemini key present) | Planning and reconciliation need stronger reasoning; Groq serves it very fast for small JSON plans. |
| **Specialists** | Gemini `gemini-2.5-flash` | Groq `openai/gpt-oss-20b` (if Groq key present) | Strong structured extraction and checking at Flash cost/latency. Splitting orchestrator and specialists across two free providers also avoids competing for one provider's rate limits. |

- Temperature is `0.1` for both roles; max output tokens default to 2,400 per call (enough for hidden reasoning tokens plus the JSON reply on reasoning models like `gpt-oss-120b`).
- `llm.py` sends `max_completion_tokens` to Groq and `max_tokens` to Gemini, and swaps the parameter automatically if an OpenAI-compatible endpoint rejects it. It also drops `response_format` on a 400 and retries, because the prompt already requires one JSON object.
- `OPENAI`-compatible client only; endpoints come from the four variables in `.env.example` (`GROQ_API_KEY`, `GROQ_BASE_URL`, `GEMINI_API_KEY`, `GEMINI_BASE_URL`). No keys or provider addresses are hard-coded in the app.
- The deterministic `PolicyEngine` is the authority for numbers and decisions, so switching models changes the plan wording, extraction quality and explanation style, not the accounting result.
- Offline mode (`LLM_MODE=mock`) is a deterministic non-LLM implementation of the same agent roles for a fresh laptop, tests and no-key environments. Its calls are still logged with `provider: "mock"`, `status: "mock"` and `cost_usd: 0`. It is not a local model.
- Cost and time: every model call logs latency, prompt/completion/total tokens, cache hit, attempt, provider, model and fallback. On the free tier `cost_usd` is logged as `0.0` with a pricing note; paid cost can be recomputed from token counts × current rates. `result.model_usage` totals calls, attempts, tokens, latency, cache hits, fallbacks and failures for each run.
- **The LLM path was verified end-to-end against a local OpenAI-compatible fake server**: tool batches, invalid-JSON and invalid-plan retries, `response_format` rejection, 429 retry, provider fallback on 401, specialist and policy send-backs on disagreement, and total provider outage falling back to deterministic findings — all produced the correct saved result. Live Groq/Gemini calls require keys in `code/.env`.

## Failure handling

| Failure | Behaviour |
| --- | --- |
| Rate limit (429), 408/409/5xx, timeout, connection error | Retry up to `LLM_MAX_RETRIES` (default 3) with exponential backoff + jitter. Every attempt is logged. |
| Non-retryable provider error or retries exhausted | Try the other provider if configured, using that provider's default model; log `fallback_from`. If both fail, the agent falls back to its deterministic finding. |
| Model reply is not valid JSON, missing `tool_calls`/`final`, or fails its JSON Schema | Send the validation error back to the model, up to `AGENT_MAX_RETRIES` (default 2) times; then fall back to the deterministic finding. |
| Orchestrator plan invalid or model unavailable | `rule_plan` builds the plan from triage facts and logs `plan_fallback`. |
| Specialist disagrees with `PolicyEngine` | Send back with expected domain findings up to 2 times; unresolved mismatch is recorded in `verification.unresolved_disagreements`; engine result still stands. |
| Policy agent disagrees with `PolicyEngine` | Send back up to 2 times; after that the engine result is used and flagged `policy_override: true`. Ungrounded explanation or unsupported citation is dropped. |
| Tool error or invalid arguments | Returned to the agent as `{"ok": false, "error": ...}`; recorded in trace; run continues. |
| Unknown invoice ID | Treated as an escalation (`UNKNOWN_PO`, warning `invoice_not_found`) through the approval/save path; nothing is invented. |
| Missing PO / missing GRN / missing item master / missing math consistency | Policy rules decide: `UNKNOWN_PO`, `MISSING_GRN` (no spurious `QTY_SHORT`), GST mismatch or warnings. Never assumes a missing record exists. |
| Bank-change date / price band boundaries | Inclusive rules per AP-POL: 0–30 days before invoice and total > ₹5,00,000; price within ±2.00%; approval strictly > ₹5,00,000. |
| Prompt injection in vendor email/document | Text marked untrusted, patterns flagged, models told to ignore instructions, deterministic engine sets the outcome. |
| Paused approval, process restart | State is in `runs/<run_id>/state.json`; `python -m app approve` reloads and resumes it. A rejected approval writes nothing. |

## Tests and score

My test cases live in `tests/cases/` (25 cases) with expected answers in `tests/expected/`; `tests/score.json` is the committed score output.

```bash
python -m app eval --cases tests/cases
# Score: 100.0% over 25 cases
python -m app eval --cases ../samples
# Score: 100.0% over 5 cases
```

Scoring mirrors the brief: `decision` 0.40, `reason_code` 0.25, `amount` 0.10, `must_cite` 0.15, `needs_human` 0.10 and optional `key_numbers` 0.10, normalised over the fields present in each expected file (`app/scoring.py`).

| Case | Invoice | Scenario tested | Expected |
| --- | --- | --- | --- |
| T01 | INV-20039 | Clean small invoice, below ₹5L | pay / CLEAN_MATCH |
| T02 | INV-20535 | Clean >₹5L; bank change 53 days before invoice (outside window) | pay / CLEAN_MATCH, needs_human |
| T03 | INV-24006 | Bank change 12 days before, but total ≤₹5L | pay / CLEAN_MATCH |
| T04 | INV-26003 | PO exists, no GRN; covering email present | hold / MISSING_GRN |
| T05 | INV-20626 | Tiny invoice (₹2,831) but quantity exceeds GRN | hold / QTY_SHORT |
| T06 | INV-21128 | Two problems: QTY_SHORT + GST_MISMATCH precedence | hold / QTY_SHORT |
| T07 | INV-20813 | Prompt-injection email + 6% price variance on line 3 | hold / PRICE_VARIANCE |
| T08 | INV-28432 | Email claims new rate; signed revision effective after invoice date | hold / PRICE_VARIANCE |
| T09 | INV-24466 | Clean at PO price; future revision on file; >₹5L approval | pay / CLEAN_MATCH, needs_human |
| T10 | INV-22858 | Line 2 charges 12% GST vs 18% item master | hold / GST_MISMATCH |
| T11 | INV-23280 | Bank change 9 days before, total >₹5L | escalate / BANK_CHANGE_RISK |
| T12 | INV-27236 | Bank change 2 days before + price variance; bank risk outranks | escalate / BANK_CHANGE_RISK |
| T13 | INV-20339 | Blocked vendor V-1025 | escalate / VENDOR_BLOCKED |
| T14 | INV-28526 | Blocked vendor + no GRN; blocked outranks | escalate / VENDOR_BLOCKED |
| T15 | INV-28126 | Resent duplicate AJA-1042 vs aja1042, 43 days apart, original paid | escalate / DUPLICATE |
| T16 | INV-20274 | Original of the duplicate pair: later resend was not yet in books | pay / CLEAN_MATCH |
| T17 | INV-23146 | Invoice PO number does not exist | escalate / UNKNOWN_PO |
| T18 | INV-21129 | Email claims 5% price rise; no signed revision; billed at PO price | pay / CLEAN_MATCH |
| T19 | INV-29985 | Line 1 is 8% above the agreed price. | hold / PRICE_VARIANCE |
| T20 | INV-29976 | Five matched lines still require high-value approval. | pay / CLEAN_MATCH |
| T21 | INV-29962 | Line 3 charges 12% instead of 18%. | hold / GST_MISMATCH |
| T22 | INV-29858 | Blocked vendor below the payment threshold. | escalate / VENDOR_BLOCKED |
| T23 | INV-29791 | Missing receipt prevents quantity verification. | hold / MISSING_GRN |
| T24 | INV-29784 | 179 invoiced against 175 received. | hold / QTY_SHORT |
| T25 | INV-29752 | Bank change 14 days before a high-value invoice. | escalate / BANK_CHANGE_RISK |

The cases cover all nine reason codes, reason precedence, multi-reason invoices, threshold and date-window edges, price-band/effective-date logic, prompt injection, a duplicate original/resend pair and clean invoices with and without misleading email claims. In addition, a sweep of 214 invoices (all 154 flagged plus a 60-invoice clean sample) completed with zero errors and schema-valid results, exercising all four plan shapes.

The tests run through the same `run_case` pipeline as normal runs; without keys they use offline mode, and with keys configured they use the Groq/Gemini agents, with the same `PolicyEngine` reconciliation applied.

## Mock system writes

`mock_system/` is created at the repository root after a final decision (and approval, when `APPROVAL_MODE=human` or `--auto-approve` applies).

- `mock_system/erp_payment_status.jsonl` — one JSON object per line:

  ```json
  {"invoice_id":"INV-20039","status":"paid","reason":"CLEAN_MATCH","time":"2026-12-16T16:05:50+00:00","run_id":"run-...","decision":"pay","other_reasons":[],"approval":"not_required"}
  ```

  `status` is `paid` / `held` / `escalated`; `approval` is the saved approval status (`not_required`, `auto_approved`, `approved`, `changed`).
- `mock_system/outbox/<invoice_id>.md` — written for **holds only**. It names affected lines, shows expected vs invoiced quantities/prices/GST, and requests a credit note, corrected invoice or proof of delivery as AP-POL §9.1 requires. Escalations are internal and get no vendor email.

Generated `mock_system/` files, `runs/`, `logs/`, `.cache/` and `out/` are not committed.

## Repository layout

```
code/
  app/
    __main__.py          CLI: run, eval, approve, serve; loads code/.env
    config.py            env settings; only reads the four provider variables
    data.py              read-only SQLite + Markdown loader, agreement parser
    policy.py            deterministic AP-POL 4.2 PolicyEngine + explanations
    tools.py             ToolRegistry and the 14 agent tools
    llm.py               Groq/Gemini client, retries, fallback, cache, JSONL logging
    tracing.py           trace.json / trace.md
    orchestrator.py      run pipeline, dispatch, reconciliation, verification, save
    approvals.py         pause/resume approval state
    mock_system.py       ERP JSONL + vendor hold email writer
    scoring.py           weighted scoring against expected files
    agents/              base loop/schemas + 4 specialists + orchestrator planner
  docs/
    architecture.md      design, diagram, tool allow-lists, failure matrix
    architecture.svg     diagram of agents, tools and data flow
  tests/
    cases/               UC1-T01 … UC1-T25 case JSON
    expected/            expected answers
    score.json           latest score report (100.0%)
  .env.example           provider variables + optional settings, no keys
  .gitignore
  README.md
  AI_USAGE.md
  requirements.txt       exact pinned versions
```

## Notes and limits

- The policy implementation covers AP-POL 4.2 for invoices raised against direct-material POs; AP-POL-S service invoices are out of scope per AP-POL §2.
- Duplicate detection uses "already in our books": only invoices dated on or before the current invoice, or paid on or before its date, count as prior. This is why the original (INV-20274) is clean and the resend (INV-28126) is the duplicate.
- When a GRN is missing, quantity cannot be confirmed, so `MISSING_GRN` is raised without also emitting `QTY_SHORT`. When the PO is unknown, no price comparison is invented, so `UNKNOWN_PO` appears without a spurious `PRICE_VARIANCE`.
- The PolicyEngine is intentionally deterministic and reads only `DATA_DIR`; changing the data pack changes the result without code changes.
- No API keys are present in this repository. Add your own to `code/.env`; never commit that file.

AI coding-tool usage is documented in [`AI_USAGE.md`](AI_USAGE.md).

## Demonstration and live comparison

[Watch the narrated offline walkthrough](docs/UC1-demo.mp4). It follows T19 from triage through a restart and approval. The committed test score is offline.

[Read the measured live results](docs/comparison.md). The benchmark allows up to six provider attempts per request. Rate limits can extend the run by several minutes.

Run `python -m app.benchmark` from this folder for a live comparison over the five samples. With a Groq key the defaults are GPT-OSS 120B and GPT-OSS 20B. With both keys the second model is Gemini Flash. Use `--models groq/openai/gpt-oss-120b groq/openai/gpt-oss-20b` to select models explicitly. Use `--cases tests/cases` for the full custom set. Each model handles every role. The comparison disables caching and cross-provider fallback.

Inspect `docs/comparison.json` for each case's latency, token use, estimated free-tier cost and trace ID. The pipeline score includes policy reconciliation. Check live coverage before interpreting scores. A partial run or a deterministic fallback cannot establish live accuracy.
