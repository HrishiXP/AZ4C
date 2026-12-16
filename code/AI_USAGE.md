# How I used AI coding tools

## Tools used

- **OpenCode (DeepSeek V4.1 Flash 1214 Free)** — primary coding agent. I used it through the terminal to explore the UC1 data pack, agree the architecture, write and refactor the code in `code/`, design the 18 test cases and expected answers, and draft the documentation.
- **Repository recording hooks (`.az4c/`, `.claude/settings.json`, `.cursor/hooks.json`, `.github/hooks/az4c-activity.json`)** — left unchanged from the starter repository. `python check_setup.py` confirms the settings are valid and that editor activity is recorded when the project is opened in Claude Code, Cursor or VS Code with GitHub Copilot. The structured record of prompts, edits and commands from those editor sessions is what the hooks send; this file summarises how I used the tools.
- OpenAI Codex was also used for a final review of the brief and repository, to add regression fixtures T19 through T25, adjust approval and parallel execution defaults, prepare comparison tooling and demo materials, and run local checks. OpenCode was the primary coding agent; Codex use is disclosed in this file and in the submission. No external code generators were used, and no code was copied from another repository.

## What the AI helped with

1. **Reading the pack and rules.** Summarising the schema of `data/ap.sqlite`, the AP-POL 4.2 rules in `docs/ap_policy.md`, the 60 vendor emails and the 8 vendor agreements, and spotting edge cases (duplicate temporal ordering, bank-change window, price band boundaries, future-dated revisions, prompt injection in `INV-20813`).
2. **Architecture and implementation.** Drafting the orchestrator planner, the four specialist agents, the shared tool registry, the Groq/Gemini client with retry/fallback/cache/logging, the approval gate, the mock-system writer, the scoring code and the CLI.
3. **Test authoring.** Proposing test invoices that cover all nine reason codes, multi-reason priority ordering, threshold/date edges, duplicate original vs resend, unknown PO, clean invoices with misleading emails and prompt injection. I verified each invoice against the source tables and policy before accepting the expected answer.
4. **Documentation.** Drafting this file, `README.md`, the architecture notes/diagram and the CTO business write-up.

## What I checked or changed myself

- **Policy correctness:** compared the deterministic `PolicyEngine` result for every one of the 901 invoices against the rule definitions; reviewed all 9 reason codes, multi-reason cases, the duplicate pair, bank-change dates and the signed agreements. Fixed the duplicate rule so only invoices already in the books count, so the original `INV-20274` is clean and the resend `INV-28126` is the duplicate.
- **Edge-case fixes after review:** suppressed a secondary `QTY_SHORT` when a GRN is missing, suppressed `PRICE_VARIANCE` when the PO is unknown, removed duplicated "PO PO-…" wording in agent messages, and prevented duplicate or ungrounded citations/explanations from being saved.
- **Tests:** wrote and ran 18 custom cases in `tests/cases/` (with expected answers in `tests/expected/`) plus the 5 provided samples; confirmed **18/18 (100%)** and **5/5 (100%)**, and ran a 214-invoice end-to-end sweep with zero errors and schema-valid results.
- **Output contract:** validated results against `schema/result.schema.json`; checked that `mock_system/erp_payment_status.jsonl` and `mock_system/outbox/<invoice_id>.md` are written only after a final/approved decision, and that a rejected approval writes nothing.
- **Approval flow:** tested `APPROVAL_MODE=human` pause and resume with `approve`, `reject` and `change`, including restart-safe state in `runs/<run_id>/state.json`.
- **LLM path:** because no live API keys were available in the build environment, I exercised the real Groq/Gemini client code end-to-end against a local OpenAI-compatible fake server. That covered tool calling, invalid JSON and invalid plan retries, JSON-mode rejection, HTTP 429 retry, 401 provider fallback, specialist and policy send-backs on disagreement, and a total provider outage falling back to deterministic findings; every scenario produced the correct final decision and 2 mock-system writes. The live configuration uses Groq `openai/gpt-oss-120b` for the orchestrator and Gemini `gemini-2.5-flash` for specialists when keys are added to `code/.env`; live calls should be re-checked with personal keys before recording the demo.
- **Security and rules:** ensured only the four provider variables in `code/.env.example` are used for keys and addresses, no keys or `.env` file are committed, generated runs/logs/cache/mock-system files are ignored or excluded, and starter files outside `code/` and the recording hooks are untouched.
- **Activity recording:** the starter `.az4c/` hooks and the Claude/Cursor/Copilot settings are unchanged. `python check_setup.py` was run from `C:\AZ4C\AZ4C` and reported **ALL SET**, with the AZ4C endpoint reachable and activity recorded for this project folder. Most of the build conversation happened in OpenCode, which those repository hooks do not instrument; the activity log covers the recorded session(s) opened in the supported editor setup. This file discloses the OpenCode use as the brief asks.

## Prompts and working style

Prompts to the coding agent were concrete and scoped: quote the relevant AP-POL rules, name the invoice IDs to test, state the required JSON schema/CLI contract, and ask for verification after each change. I rejected or corrected output when it disagreed with AP-POL, the pack data or the required CLI behaviour, and re-ran the tests after every correction. The agent had no credential access and no network access except the public model APIs in the live path.

## What I can explain and change live

I can walk through the orchestrator plan choices, the tool allow-lists, the deterministic `PolicyEngine`, the reconciliation/send-back rules, the approval state machine, the mock-system output format and how to add a new specialist or test case.

## Submission review

OpenAI Codex reviewed the brief and repository, used the policy engine to identify seven more regression fixtures (T19 through T25), updated approval and parallel execution defaults, prepared comparison tooling and demo materials, and ran local checks. These regression fixtures are not independent evidence of model accuracy. Offline scores use deterministic logic.

Codex also configured a temporary Groq key in the excluded local environment, tested both GPT-OSS models, adjusted the Groq evidence format and retry behavior, and prepared the live results. The narrated demonstration uses synthetic speech and a reconstruction of the logged offline T19 run. The original activity checker confirmed that project recording was active. That check does not establish that every external assistant interaction was captured.
