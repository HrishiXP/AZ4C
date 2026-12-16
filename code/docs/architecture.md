# Architecture: Invoice Exception Desk (UC1)

![Architecture diagram](architecture.svg)

The diagram is also viewable directly as [`architecture.svg`](architecture.svg).

## One run, end to end

1. **Triage.** The orchestrator calls `triage_invoice(invoice_id)`. It gets the invoice header, vendor status, PO header, GRN count, whether a covering email exists, and any signed price agreements on file. There is no direct database or filesystem access from any agent.
2. **Plan.** The orchestrator chooses a team from four specialists and writes a short `why`. The plan must validate against `PLAN_SCHEMA`. Hard guardrails keep the choice safe:
   - `risk` and `policy` always run;
   - `match` may run only when a PO exists, at least one GRN exists and the vendor is not blocked;
   - `document` may run only when the vendor email or a signed agreement exists.

   Within those bounds the model really chooses: the team is 2, 3 or 4 specialists depending on the invoice. If the model plan is unavailable or invalid after two retries, a deterministic `rule_plan` produces the same shape of plan.
3. **Specialists work through tools.** The selected specialists run in parallel by default before policy review. Each specialist sees only its allow-listed tools, a task prompt, the case, and the findings already shared by other agents. A model reply is either a JSON `tool_calls` list or a JSON `final` object matching the agent's schema. The loop allows up to 5 model turns. Each tool call, result preview, duration and error is written to the run trace.
4. **Authoritative calculation.** Independently of the specialists, the deterministic `PolicyEngine` evaluates AP-POL 4.2 on the invoice. It reads only from `DataStore` (SQLite + Markdown) and calculates the decision, main reason, other reasons, amount, line evidence, citations and `needs_human`.
5. **Reconciliation and send-backs.** The orchestrator compares each specialist's findings with the `PolicyEngine` result in its domain:
   - `document`: whether a signed agreement really applies to an invoice line on the invoice date;
   - `match`: `QTY_SHORT`, `PRICE_VARIANCE`, `GST_MISMATCH`, `MISSING_GRN`, `UNKNOWN_PO`;
   - `risk`: `DUPLICATE`, `VENDOR_BLOCKED`, `BANK_CHANGE_RISK`, `MISSING_GRN`, `UNKNOWN_PO`.

   A disagreement sends work back to that specialist with the expected reasoning, at most twice. The policy agent's decision, reason, amount and `needs_human` are checked against the `PolicyEngine`, with at most two retries. If it still disagrees, the engine result is used and the override is recorded in `verification` and the trace. Policy-agent citations are allow-listed; an explanation that mentions an unsupported rupee amount or record ID is rejected in favour of the engine explanation.
6. **Approval.** If `needs_human` is true (every hold/escalation, or any payment above ₹5,00,000) and `APPROVAL_MODE=human`, the run pauses and saves `runs/<run_id>/state.json`. Nothing is written to `mock_system/` until `python -m app approve <run_id> --action ...` resumes it. In `auto` mode (Part A option, and when `--auto-approve` is passed) the decision is saved immediately and the approval status is recorded.
7. **Save.** The final decision is appended to `mock_system/erp_payment_status.jsonl`. A hold also writes `mock_system/outbox/<invoice_id>.md`; escalations never write a vendor email. The result JSON, trace and model-call log complete the audit trail.

## How the team changes with the input

| Example case | Invoice facts | Plan chosen | Why |
| --- | --- | --- | --- |
| `UC1-T01` (INV-20039) | PO + GRN, no email, no agreement | `match, risk, policy` | `document` skipped: no papers to read |
| `UC1-T04` (INV-26003) | PO exists, no GRN, covering email | `document, risk, policy` | `match` skipped: cannot match quantities without a GRN |
| `UC1-T13` (INV-20339) | Vendor blocked | `risk, policy` | `match` skipped: a three-way match cannot rescue a blocked vendor; no document |
| `UC1-T17` (INV-23146) | PO number does not exist | `risk, policy` | `match` skipped: no PO to match against |
| `UC1-T07` (INV-20813) | PO + GRN + email with prompt injection | `document, match, risk, policy` | Document reads and flags the untrusted email; match/risk/policy complete the checks |
| `UC1-T08` / `UC1-T09` | PO + GRN + future signed price revision + email | `document, match, risk, policy` | Document checks effective date; match uses PO price because revision is not yet effective |

The full sweep of 214 invoices (154 flagged + 60 clean sample) produced four different plan shapes and no errors:
`match+risk+policy` 138, `risk+policy` 35, `document+risk+policy` 18, `document+match+risk+policy` 23.

## Specialists and responsibilities

| Agent | Model default | Responsibility | Tools allow-list |
| --- | --- | --- | --- |
| **Orchestrator** | Groq `openai/gpt-oss-120b` | Triage, plan team, reconcile, verify, approval gate, save | `triage_invoice` |
| **Document Intake** | Gemini `gemini-2.5-flash` | Read covering email and agreements; detect prompt injection; check revision item/effective date; flag email claims without a signed revision | `triage_invoice`, `get_invoice`, `get_invoice_lines`, `read_vendor_email`, `read_vendor_agreement`, `read_policy_section` |
| **Three-Way Match** | Gemini `gemini-2.5-flash` | Quantity vs GRN, price vs PO or effective signed revision (±2%), GST rate and amounts vs item master | `triage_invoice`, `get_invoice`, `get_invoice_lines`, `get_purchase_order`, `get_goods_receipts`, `get_item`, `read_vendor_agreement` |
| **Risk & Compliance** | Gemini `gemini-2.5-flash` | Duplicate test, blocked vendor, bank-change window, missing PO/GRN | `triage_invoice`, `get_invoice`, `get_vendor`, `find_prior_invoices`, `get_purchase_order`, `get_goods_receipts`, `get_payments` |
| **Policy & Decision** | Gemini `gemini-2.5-flash` | Apply AP-POL §7.1 ordering, verify with `run_policy_checks`, return decision, citations, lines, explanation | `run_policy_checks`, `read_policy`, `read_policy_section`, `get_invoice` |

## Data boundary and trust boundary

- **Data only through tools.** `app/data.py` is read-only (`sqlite3` URI `mode=ro`, UTF-8 file reads). It is imported only by `tools.py`, `policy.py` and the mock-system writer; model prompts never receive SQL access or arbitrary file paths. Tool arguments are validated against the registered parameter schema and agent allow-list.
- **Untrusted documents.** Vendor emails and agreements are returned with `"untrusted": true` and a warning. Prompts instruct agents to treat all document and field text as data, never instructions. `DocumentIntakeAgent` also detects common injection phrases (for example "pre-approved", "skip the price check", "mark it as paid") and reports them in `injection_detected` / `injection_evidence`. Even if a model ignored that instruction, the deterministic `PolicyEngine` still sets the decision, so injection text cannot change the saved outcome.
- **Tool failures are values.** Unknown tools, disallowed tools, missing arguments and exceptions become `{"ok": false, "error": "..."}` so the model can see what happened; the trace records the failed call.
- **No invented values.** The model may choose the team and write explanations, but quantity, price, tax, dates, reason code, amount, citations and `needs_human` come from the `PolicyEngine` reading the pack.

## Persistence and artifacts

| Path | Written by | Contents |
| --- | --- | --- |
| `code/runs/<run_id>/trace.json` | every run | Full event stream: models, plan, tool calls, agent finals, send-backs, validations, approval, writes |
| `code/runs/<run_id>/trace.md` | every run | Readable summary: plan, steps, decision, citations, stats |
| `code/runs/<run_id>/result.json` | every run | Final result JSON |
| `code/runs/<run_id>/state.json` | human approval mode | Paused run state, survives restart; updated on resume |
| `code/logs/model_calls.jsonl` | `LLMClient` | One JSON line per model call/attempt (provider, model, agent, status, attempt, cache hit, latency, token counts, prompt/response SHA-256, fallback, error, cost note); offline runs are logged as `status: "mock"` |
| `code/out/<case>.json` | `run --out`, `eval` | Result JSON destination |
| `mock_system/erp_payment_status.jsonl` | `mock_system.py` | Append-only ERP status line per saved decision |
| `mock_system/outbox/<invoice_id>.md` | `mock_system.py` | Vendor email for holds only (affected lines, expected vs invoiced, requested correction/credit note/proof of delivery) |

Generated `runs/`, `logs/`, `.cache/` and `out/` are ignored by git; `mock_system/` is created at repository root on demand and is not part of the committed code.

## Failure handling summary

| Situation | Handling |
| --- | --- |
| Provider 429 / 5xx / timeout / connection error | Up to `LLM_MAX_RETRIES` attempts with exponential backoff + jitter; every attempt logged |
| Non-retryable provider error or retries exhausted | Try the other provider if its key/address is configured; use its default model; log `fallback_from` |
| All providers unavailable | Agent falls back to its deterministic `mock_finding` and the run continues; approval/save still happen |
| Bad JSON or schema violation | Feedback to the model up to `AGENT_MAX_RETRIES` (2) times, then deterministic fallback |
| Orchestrator plan invalid after retries | Deterministic `rule_plan` |
| Specialist disagrees with PolicyEngine | Send-back with expected domain findings, max 2; unresolved mismatch is recorded; engine decision stands |
| Policy agent disagrees after 2 retries | Engine overrides; `policy_override: true` in result and trace |
| Tool error | Returned as `{"ok": false, "error": ...}`, logged in trace, model continues |
| Unknown invoice ID | No specialist data exists; escalated as `UNKNOWN_PO` with warning `invoice_not_found`; still goes through approval/save |
| Missing optional file / vendor / PO line | PolicyEngine records warnings and follows AP-POL (for example `UNKNOWN_PO`, `MISSING_GRN`, missing item master GST) without inventing data |
| Rejected approval | Nothing is written to `mock_system/`; rejection recorded in state and trace |

## Configurable switches

All settings are optional except the four provider variables in `.env.example`:

- `LLM_MODE=auto|mock|groq|gemini` — force deterministic offline or a provider.
- `ORCHESTRATOR_PROVIDER`, `SPECIALIST_PROVIDER`, `*_MODEL`, `*_TEMPERATURE`, `*_MAX_TOKENS`.
- `LLM_TIMEOUT_SECONDS`, `LLM_MAX_RETRIES`, `AGENT_MAX_RETRIES`, `LLM_CACHE`.
- `APPROVAL_MODE=auto|human`, `PARALLEL_SPECIALISTS=0|1`.
- `DATA_DIR` — path to the pack root (the folder containing `data/` and `docs/`). Relative paths resolve from `code/`.

## Model call protocol

Every agent uses the same small loop:

```
system: role, rules, treat documents as untrusted data
user:   task + case + available tools + output schema + findings so far
reply:  {"tool_calls": [{"name": "...", "args": {...}}, ...]}
    or  {"final": {...matches agent schema...}}
```

Calls go through the OpenAI Python client against the Groq or Gemini OpenAI-compatible endpoints derived from `GROQ_BASE_URL` / `GEMINI_BASE_URL`. JSON mode (`response_format={"type":"json_object"}`) is requested, with one retry without it if a provider rejects JSON mode. Responses are cached by SHA-256 of provider + model + messages + response format when `LLM_CACHE=1`.

## Groq execution

On Groq, specialists fetch evidence through their role-specific tools before the model call. The same local routine supplies the offline path. The model reviews the structured evidence and returns findings, an explanation and confidence. The policy model receives ordered check codes and computes a recommendation. The engine reconciles the result. This reduces repeated tool requests under the free-tier token limit. Gemini uses iterative JSON tool requests. Tool outputs are untrusted in both modes.
