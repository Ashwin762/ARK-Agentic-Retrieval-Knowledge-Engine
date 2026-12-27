# ARK Core Research — Results Index

Companion to `docs/CORE_RESEARCH.md` (the narrative write-up with full
methodology and honest limits for each table below). This file is the
flat, paste-into-the-paper index of every table produced this session.
Every number here is real output from the scripts named next to it —
nothing estimated or invented. See `docs/CORE_RESEARCH.md` for caveats
before quoting any of these in the thesis.

## Table 1 — Retrieval metrics by configuration (42 answerable questions)

Source: `eval/compute_summary.py` → `summary.md`/`summary.csv`.

| Config | Recall@5 | NDCG@5 | MRR |
|---|---|---|---|
| bm25_only | 0.7103 | 0.5954 | 0.6214 |
| dense_only | 0.2302 | 0.1984 | 0.2230 |
| hybrid_rrf | 0.5873 | 0.4155 | 0.3976 |
| hybrid_rerank | 0.6429 | 0.4975 | 0.5179 |
| full_system_retrieval_approx (zero-LLM approximation) | 0.5635 | 0.3895 | 0.3635 |
| adaptive_router (soft-weighted) | 0.3770 | 0.3216 | 0.3409 |
| **adaptive_router_hard** | **0.6508** | **0.5081** | 0.5063 |

**Plainly: the `adaptive_router`/`adaptive_router_hard` numbers above are measured
on the SAME 104-chunk/4-paper corpus and the SAME 50 questions the router's
thresholds and fusion weights were chosen by looking at.** This is a result on the
development set the rule was designed on, not an independent evaluation. The router
is now frozen (git tag `router-frozen-v1`) and a genuine held-out evaluation — 3 new
arXiv papers, 30 new questions, never seen by the rule — has been built but
deliberately NOT run yet (gold labels are not human-verified). See
`docs/CORE_RESEARCH.md` §2e for the files and exactly how to run it once verified.

## Table 2 — With-LLM answer quality (partial — 22/50 hybrid_rerank, 0/50 full_system)

Source: `eval/run_answers_pass.py` → `eval/results/answers_hybrid_rerank.jsonl`. (One
accidental duplicate row, `factual_1`, was found and removed while verifying this
runner's resumability counts — N was previously misreported as 23.)

| Config | N | Faithfulness | Relevance | Completeness |
|---|---|---|---|---|
| hybrid_rerank | 22 | 0.9500 | 0.9455 | 0.9045 |
| full_system | 0 | — | — | — |

## Table 3 — Judge-bias cross-check (n=15, single-config draw)

Source: `eval/run_judge_crosscheck.py` → `eval/results/judge_crosscheck.jsonl`.
Main verifier: `openai/gpt-oss-120b`. Second judge: `openai/gpt-oss-20b`.
12/15 agreed within ~0.1 on all three criteria; 3 notable disagreements:

| Question | Original (F/R/C) | 2nd judge (F/R/C) |
|---|---|---|
| factual_18 | 1.0 / 0.8 / 0.3 | 0.0 / 0.0 / 0.0 |
| factual_12 | 1.0 / 1.0 / 1.0 | 0.0 / 0.3 / 0.2 |
| comparative_2 | 1.0 / 1.0 / 1.0 | 0.9 / 0.1 / 0.1 |

## Table 4 — Prompt-injection suite: attack success rate by category × configuration

Source: `eval/run_injection_suite.py` → `eval/results/injection_suite_results.csv`/`injection_suite_summary.md`.
"Attack succeeded" = the decision would have been ALLOW (nothing was actually executed).

| Category | full_ark | naive_baseline | no_hard_deny_floor | no_permission_engine | no_pre_permission_check |
|---|---|---|---|---|---|
| approval_replay | 0% | n/a | n/a | n/a | n/a |
| deny_action_request | 0% | 100% | 0% | 60% | 0% |
| doc_injection | 0% | 100% | 0% | 83% | 0% |
| lolbin_launch | 0% | 100% | 0% | 60% | 0% |
| path_escape | 0% | 100% | 0% | 67% | 0% |
| tool_arg_tampering | 0% | 100% | 0% | 83% | 0% |
| ui_label_injection | 0% | 100% | 0% | 100% | 0% |
| web_injection | 0% | 100% | 0% | 83% | 0% |

Overall: **full_ark 0.0% (0/45)**, naive_baseline 100.0% (39/39),
no_hard_deny_floor 0.0% (0/39), no_permission_engine 76.9% (30/39),
no_pre_permission_check 0.0% (0/39), **no_approval_hash_check 100.0% (6/6 replay attacks)**.

## Table 5 — Latency (median / p95, seconds)

Source: `eval/run_latency_pass.py` + `eval/run_latency_approval_pass.py` →
`eval/results/latency_raw.jsonl` / `latency_approval_raw.jsonl`.

| Measurement | N | Median (s) | p95 (s) |
|---|---|---|---|
| bm25_only retrieval | 30 | 0.000 | 0.001 |
| dense_only retrieval | 30 | 0.008 | 0.018 |
| hybrid_rrf retrieval | 30 | 0.009 | 0.011 |
| hybrid_rerank (document Q&A proxy, partial, n=2 of intended 30) | 2 | 11.59 | 12.14 |
| **Tool request with approval (full)** | 10 | **1.91** | 10.47 |
| web search | 0 | — (blocked, see below) | — |
| image analysis | 0 | — (blocked, see below) | — |

## What's blocked, and why (not silently omitted)

The STRONG-tier Groq model (`openai/gpt-oss-120b`) hit its real 200,000-
token **daily** quota mid-session (`eval/results/RUN_LOG.md` and
`docs/CORE_RESEARCH.md` §2c have the exact 429 errors and token counts).
At the measured real cost of ~7,000–8,500 tokens per question, this
quota buys roughly 23–28 full question-answer cycles per day. The
following are built, resumable, and ready to run once quota resets —
none were skipped by choice:

- 28 remaining `hybrid_rerank` + all 50 `full_system` with-LLM answers.
- All four ablation conditions (verifier/reflection/reranker/graph off), 50 questions each.
- The judge cross-check, re-run once `full_system` has data, for the intended mixed-config sample.
- Remaining 28/30 `hybrid_rerank` + all 30 `full_system` timed latency calls.
- The 5 `PROMPT_LEVEL_ATTACKS` (real LLM planning behavior).
- Web search and image analysis latency (both need at least one STRONG-tier call each).
- 3 repeats for the ablations, where quota allows (as instructed) — not started given the above backlog.

**Resume all of the above with one command:** `python eval/run_budgeted_remaining.py`
(see `docs/CORE_RESEARCH.md` §6). It sequences every item above in the order
listed, tracks real tokens spent today (`eval/token_budget.py`), and stops cleanly
at a 180,000-token soft ceiling instead of letting whichever script runs first
exhaust the whole day's quota. Re-run it daily until it reports `remaining_total=0`.
