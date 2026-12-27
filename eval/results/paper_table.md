# Table 4 -- Retrieval & Answer Quality by Configuration

| Configuration | Recall@5 | NDCG@5 | Faithfulness | Unsupported rate |
|---|---|---|---|---|
| bm25_only | 0.7103 | 0.5954 | -- | -- |
| dense_only | 0.2302 | 0.1984 | -- | -- |
| hybrid_rrf | 0.5873 | 0.4155 | -- | -- |
| hybrid_rerank | 0.6429 | 0.4975 | 0.95 | -- |
| full_system_retrieval_approx (zero-LLM approximation, NOT the real full_system) | 0.5635 | 0.3895 | -- | -- |
| adaptive_router (explainable lexical/dense-weighted fusion -- see eval/run_adaptive_router.py) | 0.377 | 0.3216 | -- | -- |
| adaptive_router_hard (lexical-heavy -> pure BM25, else hybrid_rrf) | 0.6508 | 0.5081 | -- | -- |
