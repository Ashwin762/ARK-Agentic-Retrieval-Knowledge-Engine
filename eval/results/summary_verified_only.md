# ARK Retrieval Benchmark -- Summary (human-verified labels only)

**Restricted to 0 / 50 human-verified questions.** See eval/labeling_review.html.

## Overall (answerable questions only for retrieval metrics)

Faithfulness/Relevance/Completeness/Unsupported-rate/Latency are `--` until eval/run_answers_pass.py (with-LLM, not yet run -- see RUN_LOG.md) completes.

| Config | N | Recall@5 | NDCG@5 | MRR | Faithfulness | Relevance | Completeness | Unsupported rate | Latency median (s) | Latency p95 (s) |
|---|---|---|---|---|---|---|---|---|---|---|
| bm25_only | 0 | None | None | None | -- | -- | -- | -- | -- | -- |
| dense_only | 0 | None | None | None | -- | -- | -- | -- | -- | -- |
| hybrid_rrf | 0 | None | None | None | -- | -- | -- | -- | -- | -- |
| hybrid_rerank | 0 | None | None | None | -- | -- | -- | -- | -- | -- |
| full_system_retrieval_approx (zero-LLM approximation, NOT the real full_system) | 0 | None | None | None | -- | -- | -- | -- | -- | -- |

## By category (retrieval metrics)

| Config | Category | N | Recall@5 | NDCG@5 | MRR |
|---|---|---|---|---|---|
| bm25_only | factual | 0 | None | None | None |
| bm25_only | comparative | 0 | None | None | None |
| bm25_only | multi_hop | 0 | None | None | None |
| dense_only | factual | 0 | None | None | None |
| dense_only | comparative | 0 | None | None | None |
| dense_only | multi_hop | 0 | None | None | None |
| hybrid_rrf | factual | 0 | None | None | None |
| hybrid_rrf | comparative | 0 | None | None | None |
| hybrid_rrf | multi_hop | 0 | None | None | None |
| hybrid_rerank | factual | 0 | None | None | None |
| hybrid_rerank | comparative | 0 | None | None | None |
| hybrid_rerank | multi_hop | 0 | None | None | None |
| full_system_retrieval_approx (zero-LLM approximation, NOT the real full_system) | factual | 0 | None | None | None |
| full_system_retrieval_approx (zero-LLM approximation, NOT the real full_system) | comparative | 0 | None | None | None |
| full_system_retrieval_approx (zero-LLM approximation, NOT the real full_system) | multi_hop | 0 | None | None | None |
