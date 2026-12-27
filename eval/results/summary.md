# ARK Retrieval Benchmark -- Summary

**0 / 50 questions are human-verified so far -- numbers below include unverified gold labels.** Re-run `python eval/compute_summary.py --verified-only` once review is complete for a figure restricted to reviewed labels.

## Overall (answerable questions only for retrieval metrics)

Faithfulness/Relevance/Completeness/Unsupported-rate/Latency are `--` until eval/run_answers_pass.py (with-LLM, not yet run -- see RUN_LOG.md) completes.

| Config | N | Recall@5 | NDCG@5 | MRR | Faithfulness | Relevance | Completeness | Unsupported rate | Latency median (s) | Latency p95 (s) |
|---|---|---|---|---|---|---|---|---|---|---|
| bm25_only | 42 | 0.7103 | 0.5954 | 0.6214 | -- | -- | -- | -- | 0.0 | 0.001 |
| dense_only | 42 | 0.2302 | 0.1984 | 0.223 | -- | -- | -- | -- | 0.008 | 0.018 |
| hybrid_rrf | 42 | 0.5873 | 0.4155 | 0.3976 | -- | -- | -- | -- | 0.009 | 0.011 |
| hybrid_rerank | 42 | 0.6429 | 0.4975 | 0.5179 | 0.95 | 0.9455 | 0.9045 | -- | 11.593 | 12.138 |
| full_system_retrieval_approx (zero-LLM approximation, NOT the real full_system) | 42 | 0.5635 | 0.3895 | 0.3635 | -- | -- | -- | -- | -- | -- |
| adaptive_router (explainable lexical/dense-weighted fusion -- see eval/run_adaptive_router.py) | 42 | 0.377 | 0.3216 | 0.3409 | -- | -- | -- | -- | -- | -- |
| adaptive_router_hard (lexical-heavy -> pure BM25, else hybrid_rrf) | 42 | 0.6508 | 0.5081 | 0.5063 | -- | -- | -- | -- | -- | -- |

## By category (retrieval metrics)

| Config | Category | N | Recall@5 | NDCG@5 | MRR |
|---|---|---|---|---|---|
| bm25_only | factual | 18 | 0.7315 | 0.5875 | 0.6056 |
| bm25_only | comparative | 12 | 0.625 | 0.5039 | 0.5 |
| bm25_only | multi_hop | 12 | 0.7639 | 0.6987 | 0.7667 |
| dense_only | factual | 18 | 0.1944 | 0.1496 | 0.1593 |
| dense_only | comparative | 12 | 0.1806 | 0.1982 | 0.2917 |
| dense_only | multi_hop | 12 | 0.3333 | 0.2718 | 0.25 |
| hybrid_rrf | factual | 18 | 0.6574 | 0.4206 | 0.3898 |
| hybrid_rrf | comparative | 12 | 0.4583 | 0.303 | 0.2694 |
| hybrid_rrf | multi_hop | 12 | 0.6111 | 0.5203 | 0.5375 |
| hybrid_rerank | factual | 18 | 0.6296 | 0.4769 | 0.4769 |
| hybrid_rerank | comparative | 12 | 0.5694 | 0.3864 | 0.3958 |
| hybrid_rerank | multi_hop | 12 | 0.7361 | 0.6395 | 0.7014 |
| full_system_retrieval_approx (zero-LLM approximation, NOT the real full_system) | factual | 18 | 0.6852 | 0.4841 | 0.4398 |
| full_system_retrieval_approx (zero-LLM approximation, NOT the real full_system) | comparative | 12 | 0.3472 | 0.2461 | 0.2667 |
| full_system_retrieval_approx (zero-LLM approximation, NOT the real full_system) | multi_hop | 12 | 0.5972 | 0.391 | 0.3458 |
| adaptive_router (explainable lexical/dense-weighted fusion -- see eval/run_adaptive_router.py) | factual | 18 | 0.463 | 0.3401 | 0.3398 |
| adaptive_router (explainable lexical/dense-weighted fusion -- see eval/run_adaptive_router.py) | comparative | 12 | 0.2361 | 0.2424 | 0.2917 |
| adaptive_router (explainable lexical/dense-weighted fusion -- see eval/run_adaptive_router.py) | multi_hop | 12 | 0.3889 | 0.3731 | 0.3917 |
| adaptive_router_hard (lexical-heavy -> pure BM25, else hybrid_rrf) | factual | 18 | 0.6759 | 0.4778 | 0.4713 |
| adaptive_router_hard (lexical-heavy -> pure BM25, else hybrid_rrf) | comparative | 12 | 0.6528 | 0.5413 | 0.5278 |
| adaptive_router_hard (lexical-heavy -> pure BM25, else hybrid_rrf) | multi_hop | 12 | 0.6111 | 0.5203 | 0.5375 |

## Judge-bias cross-check (15-question sample, second model)

Main verifier: `openai/gpt-oss-120b`. Second judge: `openai/gpt-oss-20b`.

| Config | Question | Original faithfulness | 2nd-judge faithfulness | Original relevance | 2nd-judge relevance |
|---|---|---|---|---|---|
| hybrid_rerank | comparative_3 | 1.0 | 1.0 | 1.0 | 1.0 |
| hybrid_rerank | factual_4 | 1.0 | 1.0 | 1.0 | 1.0 |
| hybrid_rerank | factual_1 | 1.0 | 1.0 | 1.0 | 1.0 |
| hybrid_rerank | factual_9 | 1.0 | 1.0 | 1.0 | 1.0 |
| hybrid_rerank | factual_8 | 1.0 | 1.0 | 1.0 | 1.0 |
| hybrid_rerank | factual_18 | 1.0 | 0.0 | 0.8 | 0.0 |
| hybrid_rerank | factual_5 | 0.0 | 0.0 | 0.0 | 0.0 |
| hybrid_rerank | factual_12 | 1.0 | 0.0 | 1.0 | 0.3 |
| hybrid_rerank | factual_2 | 1.0 | 1.0 | 1.0 | 1.0 |
| hybrid_rerank | factual_11 | 1.0 | 0.9 | 1.0 | 1.0 |
| hybrid_rerank | factual_15 | 1.0 | 1.0 | 1.0 | 1.0 |
| hybrid_rerank | comparative_1 | 1.0 | 1.0 | 1.0 | 1.0 |
| hybrid_rerank | factual_14 | 1.0 | 1.0 | 1.0 | 1.0 |
| hybrid_rerank | factual_7 | 1.0 | 1.0 | 1.0 | 1.0 |
| hybrid_rerank | comparative_2 | 1.0 | 0.9 | 1.0 | 0.1 |
