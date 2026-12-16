# Invoice exception desk: business case and rollout

**For:** CTO, Kestrel Auto Components · **Use case:** UC1, AP invoice exceptions · **Prepared from:** candidate brief and synthetic data pack

## 1. The problem in numbers

Kestrel's accounts payable team receives about **200 supplier invoices a day**. Roughly **15% (30 invoices/day)** do not match the purchase order, delivery or company policy. A clerk spends about **25 minutes** investigating each exception, even before the AP manager reviews it.

- Manual exception effort: 30 × 25 min = **12.5 clerk-hours/day**, or about **62.5 hours/week** and **3,125 hours/year** at 250 working days.
- At an illustrative loaded cost of **₹400 per clerk-hour**, that is **₹5,000/day** and about **₹12.5 lakh/year** of repetitive checking, before counting duplicate payments, overpayments or delayed vendor payments.
- Exceptions are rule-heavy (nine reason codes and a strict precedence order), but they are spread across emails, agreements, GRNs and master data, so a clerk spends most of the time locating and reconciling evidence rather than exercising judgement.

## 2. Why an agent team, and why an orchestrator

A single large prompt over all the data would be hard to audit and risky for payments: it blurs evidence gathering, calculation and approval, and one hallucinated price or missed GRN becomes a payment error. The system instead uses **specialists with narrow jobs, limited tools and a common verifier**:

- **Orchestrator:** looks at triage facts and chooses the smallest safe team for that invoice — two, three or four specialists. A clean invoice with no email or agreement does not pay for document reading; an invoice with no GRN skips three-way matching because there is nothing to match; a blocked vendor needs only risk and policy. It then reconciles disagreements and saves the result.
- **Document Intake:** reads the vendor email and signed agreements, checks effective dates, and treats email instructions as untrusted data (including prompt-injection attempts).
- **Three-Way Match:** compares quantity to received goods, price to PO or effective agreement, and GST to the item master.
- **Risk & Compliance:** checks duplicates, blocked vendors, recent bank-account changes and missing records.
- **Policy & Decision:** applies AP-POL 4.2 ordering and explains the outcome.
- **Deterministic PolicyEngine:** the authoritative calculator. Model answers are checked against it and sent back up to twice; the engine result stands if disagreement remains. This keeps the LLM useful for planning, reading and explanation without letting it invent a quantity, price, tax rate or date.

Every run leaves an audit trail: plan, tool calls, model attempts, tokens, retries, final decision, citations and approval. That maps directly to AP's control environment: **separate evidence gathering from policy calculation, and require a human where policy demands it.**

Architecture diagram: [`architecture.svg`](architecture.svg). Design details: [`architecture.md`](architecture.md).

## 3. Models, cost, speed and data boundary

| Role | Primary model | Fallback | Reason |
| --- | --- | --- | --- |
| Orchestrator | Groq `openai/gpt-oss-120b` | Gemini `gemini-2.5-flash` | Planning and reconciliation need stronger reasoning; Groq returns small JSON plans quickly. |
| Specialists | Gemini `gemini-2.5-flash` | Groq `openai/gpt-oss-20b` | Fast, low-cost structured extraction and checking; splitting roles across two providers reduces rate-limit contention. |

- **Cost and speed** depend on the number of calls and the rate limits. The prototype assumes free-tier access. The pilot should track tokens per invoice and elapsed time including retries. Use the [live sample comparison](comparison.md) as an initial baseline before forecasting production spend.
- **Quality controls:** JSON schemas on every answer, at most two retries on bad output, deterministic fallback if a provider fails, cross-provider fallback, and engine reconciliation on every run.
- **Where data goes:** agents see only data returned by allow-listed tools, never the database or filesystem directly. Prompts contain only the invoice, its PO/GRN/vendor lines, the covering email or agreement when relevant, and policy text; vendor bank numbers are already masked in the vendor master. API keys stay in `code/.env` and are never logged. For production, use provider zero-retention/enterprise terms, restrict prompts to the minimum necessary fields, and log every call for audit.

## 4. Architecture in one view

![Architecture](architecture.svg)

Case JSON → orchestrator triage and plan → chosen specialists call tools → deterministic PolicyEngine → reconciliation and send-backs → approval gate → saved ERP status and (for holds only) vendor email. Every step is traced.

## 5. Expected savings (illustrative)

Assumptions: 200 invoices/day, 15% exceptions, 25 clerk-minutes per exception, ₹400 loaded cost per clerk-hour, 250 working days/year.

| Item | Before | With the desk (pilot assumption) |
| --- | --- | --- |
| Exception volume | 30/day | 30/day |
| Clerk time per exception | 25 min | ~4 min (reviewing citations, resolving send-backs and exceptions) |
| Clerk hours/day | 12.5 | ~2.0 |
| Annual clerk hours | 3,125 | ~500 |
| Annual checking cost at ₹400/hr | ~₹12.5 lakh | ~₹2.0 lakh |
| Illustrative annual saving | — | **~₹10.5 lakh (≈84%)** |

Plus risk reduction that is not in the table: consistent duplicate detection, enforced GST/price checks, mandatory human approval for holds, escalations and payments over ₹5 lakh, and an audit trail for every decision. The 4-minute review assumption needs validation in shadow mode; a conservative 8-minute assumption still implies about 8.75 clerk-hours/day saved.

## 6. What production needs and a 90-day rollout

**Production readiness:** read-only ERP/AP integration and controlled write-back; authentication and role-based access for the approval gate (Streamlit or web screen); secret management; monitoring and alerting on override rate, fallback rate, latency and provider errors; policy version control and regression tests whenever AP-POL changes; provider data-protection agreements; retention policy for traces and emails.

| Window | Focus | Exit criteria |
| --- | --- | --- |
| **Days 1–30: shadow mode** | Run the desk alongside clerks on historical and live invoices, read-only. Build a labelled evaluation set from AP's own outcomes and add it to `tests/`. | ≥95% agreement with clerk/manager decisions on the evaluation set; every disagreement explained; zero writes to ERP. |
| **Days 31–60: supervised pilot** | Enable the approval gate for all holds, escalations and payments over ₹5 lakh. Clerks review citations; AP manager approves via the approval screen. Start with one vendor/product category. | 100% of required approvals captured; median handling time measured; override reasons reviewed weekly; no unapproved write. |
| **Days 61–90: controlled expansion** | Extend to all direct-material invoices; add ERP write-back behind approval; automate low-risk clean payments below ₹5 lakh with sampling; introduce KPI dashboard and alerting. | Agreed accuracy and cycle-time targets met for two consecutive weeks; operations owner sign-off; rollback plan tested. |

**Decision requested:** approve the supervised pilot in the next 30 days. The prototype already runs the full policy checks, 25/25 custom cases and 5/5 sample cases in the offline test mode; the pilot would measure real clerk time saved and override rates before any production write access is granted.
