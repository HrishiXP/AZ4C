# Live Groq comparison

Five supplied cases per model. Each model handled the orchestrator and every selected specialist. The runs used the same data, disabled caching and cross-provider fallback, and allowed six provider attempts per call. The measured pipeline includes deterministic evidence collection and policy reconciliation. Scores measure final decisions against the supplied answer files. They do not measure unaided model accuracy.

| Model | Live cases | Pipeline score | Median seconds | Total tokens | Rate-limit responses | Schema or plan errors | Send-backs | Estimated cost |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| gpt-oss-120b | 5/5 | 100% | 32.16 | 21,354 | 18 | 1 | 2 | $0 |
| gpt-oss-20b | 5/5 | 100% | 37.02 | 21,501 | 29 | 2 | 1 | $0 |

Both configurations passed every supplied case. GPT-OSS 120B finished about five seconds faster at the median and saw fewer rate limits. Keep 120B for planning in the pilot. The small sample and different quota availability make the timing comparison provisional. On S03 and S05, 120B needed policy rechecks. Use the verifier and the approval gate even when a model scores well.

## Per-run evidence

| Model | Sample | Score | Seconds | Tokens | Failed attempts | Fully live |
|---|---|---:|---:|---:|---:|---|
| gpt-oss-120b | UC1-S01 | 100% | 4.10 | 3457 | 0 | True |
| gpt-oss-120b | UC1-S02 | 100% | 3.31 | 4917 | 0 | True |
| gpt-oss-120b | UC1-S03 | 100% | 32.16 | 4661 | 6 | True |
| gpt-oss-120b | UC1-S04 | 100% | 39.89 | 4509 | 8 | True |
| gpt-oss-120b | UC1-S05 | 100% | 32.36 | 3810 | 4 | True |
| gpt-oss-20b | UC1-S01 | 100% | 39.20 | 4814 | 6 | True |
| gpt-oss-20b | UC1-S02 | 100% | 29.82 | 3673 | 5 | True |
| gpt-oss-20b | UC1-S03 | 100% | 47.06 | 5922 | 7 | True |
| gpt-oss-20b | UC1-S04 | 100% | 37.02 | 4357 | 8 | True |
| gpt-oss-20b | UC1-S05 | 100% | 25.93 | 2735 | 3 | True |

Elapsed time includes throttling and retries. Zero cost assumes free-tier access. Tokens are provider-reported usage for successful calls. A fully live case requires model participation without a fallback to a local agent or planner. The deterministic verifier runs in every case. See [raw results](comparison.json) for trace identifiers and per-run usage.
