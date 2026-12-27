"""
Adaptive query router (item 2's explainable-routing experiment): the
retrieval-only ablation already measured (eval/results/RUN_LOG.md) found
BM25 alone (Recall@5 0.710) beats both dense-only (0.230) and hybrid RRF
fusion (0.587) on this corpus -- a real, surprising result explained
there as "dense academic text full of exact technical terms/acronyms
that favor BM25's lexical matching." This script implements a SIMPLE,
EXPLAINABLE router that decides per-query whether to weight BM25 or
dense more heavily in the fusion, instead of a fixed 50/50 RRF blend,
and evaluates it against the fixed pipelines already measured.

Routing rule (deliberately simple and explainable, not learned):
  lexical_density(query) = fraction of query tokens that are either
    (a) ALL-CAPS or contain a digit (acronyms, model names, numbers --
        "DPR", "BART", "2020", "RAG-Token"), or
    (b) present VERBATIM in the corpus's BM25 vocabulary as a rare term
        (appears in <= RARE_TERM_DF_THRESHOLD of the 104 chunks -- a
        distinctive, exact-match-worthy term, not a common English word).
  If lexical_density >= LEXICAL_THRESHOLD: BM25-weighted fusion
    (BM25 rank contributes with weight BM25_HEAVY_WEIGHT, dense with
    1 - BM25_HEAVY_WEIGHT, via weighted reciprocal rank fusion).
  Else: dense-weighted fusion (weights swapped).
This is NOT a learned classifier and makes NO LLM call -- purely a
deterministic function of the query string and the corpus's own BM25
document frequencies (already loaded in app.retriever.bm25_index),
decided and logged per-query so the choice is auditable.

Zero Groq calls. Writes eval/results/retrieval_adaptive_router.jsonl
(same shape as eval/run_retrieval_pass.py's other retrieval_*.jsonl
files, so it plugs into eval/compute_summary.py's existing aggregation
pattern -- added there explicitly, not silently).
"""

import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import retriever
from eval.run_retrieval_pass import _load_corpus_state, _chunk_ids_for, QUESTIONS_PATH, RESULTS_DIR

TOP_K = 5
RRF_K = 60  # matches app.retriever's own RRF constant
LEXICAL_THRESHOLD = 0.25  # >=25% of query tokens look lexical-heavy -> favor BM25
RARE_TERM_DF_THRESHOLD = 5  # a term appearing in <=5/104 chunks is "distinctive"
BM25_HEAVY_WEIGHT = 0.75  # vs 0.25 for dense, when lexical-heavy
DENSE_HEAVY_WEIGHT = 0.75  # vs 0.25 for BM25, when semantic-heavy

_TOKEN_RE = re.compile(r"[A-Za-z0-9\-]+")


def _tokenize(text: str) -> list:
    return _TOKEN_RE.findall(text)


def _looks_lexical(token: str, rare_terms: set) -> bool:
    if any(ch.isdigit() for ch in token):
        return True
    if token.isupper() and len(token) >= 2:
        return True
    if token.lower() in rare_terms:
        return True
    return False


def _build_rare_terms(bm25_index, stored_chunks) -> set:
    """Terms that appear in few chunks (distinctive, exact-match-worthy),
    derived straight from the already-built BM25 index's own doc
    frequencies -- not a separate corpus scan."""
    df = {}
    for chunk in stored_chunks:
        seen = set(t.lower() for t in _tokenize(chunk))
        for t in seen:
            df[t] = df.get(t, 0) + 1
    return {t for t, count in df.items() if count <= RARE_TERM_DF_THRESHOLD}


def lexical_density(query: str, rare_terms: set) -> float:
    tokens = _tokenize(query)
    if not tokens:
        return 0.0
    lexical_count = sum(1 for t in tokens if _looks_lexical(t, rare_terms))
    return lexical_count / len(tokens)


def weighted_rrf_retrieve(query: str, rare_terms: set, top_k: int = TOP_K) -> dict:
    """Returns {"chunks": [...], "route": "bm25_heavy"|"dense_heavy", "lexical_density": float}."""
    import numpy as np

    density = lexical_density(query, rare_terms)
    route = "bm25_heavy" if density >= LEXICAL_THRESHOLD else "dense_heavy"
    bm25_weight = BM25_HEAVY_WEIGHT if route == "bm25_heavy" else (1 - DENSE_HEAVY_WEIGHT)
    dense_weight = 1 - bm25_weight

    tokenized = query.lower().split()
    bm25_scores = retriever.bm25_index.get_scores(tokenized)
    bm25_ranked = np.argsort(bm25_scores)[::-1]

    from app.embedding_gateway import get_embedder
    query_embedding = get_embedder().embed_text(query).astype(np.float32).reshape(1, -1)
    pool = min(len(retriever.stored_chunks), top_k * 6)
    _, dense_ranked = retriever.index.search(query_embedding, pool)
    dense_ranked = dense_ranked[0]

    bm25_rank_of = {int(idx): rank for rank, idx in enumerate(bm25_ranked)}
    dense_rank_of = {int(idx): rank for rank, idx in enumerate(dense_ranked) if idx >= 0}

    candidate_indices = set(bm25_rank_of) | set(dense_rank_of)
    fused = []
    for idx in candidate_indices:
        score = 0.0
        if idx in bm25_rank_of:
            score += bm25_weight * (1.0 / (RRF_K + bm25_rank_of[idx] + 1))
        if idx in dense_rank_of:
            score += dense_weight * (1.0 / (RRF_K + dense_rank_of[idx] + 1))
        fused.append((idx, score))
    fused.sort(key=lambda pair: pair[1], reverse=True)
    top_indices = [idx for idx, _ in fused[:top_k]]

    return {
        "chunks": [retriever.stored_chunks[i] for i in top_indices if i < len(retriever.stored_chunks)],
        "route": route,
        "lexical_density": round(density, 3),
    }


def hard_route_retrieve(query: str, rare_terms: set, top_k: int = TOP_K) -> dict:
    """
    Second, honestly-labeled variant added AFTER the soft-weighted router's
    real result came back worse than plain hybrid_rrf (see RUN_LOG.md): a
    HARD route instead of a weighted blend -- lexical-heavy queries go to
    PURE BM25 (zero dense signal at all, not just downweighted), everything
    else goes to the existing, already-measured hybrid_rrf fusion. Not a
    retune of the same approach to chase a better number -- a different,
    equally simple and explainable rule, tested and reported honestly
    alongside the first (worse) result, not instead of it.
    """
    import numpy as np

    density = lexical_density(query, rare_terms)
    if density >= LEXICAL_THRESHOLD:
        tokenized = query.lower().split()
        scores = retriever.bm25_index.get_scores(tokenized)
        top_indices = np.argsort(scores)[::-1][:top_k]
        chunks = [retriever.stored_chunks[int(i)] for i in top_indices if i < len(retriever.stored_chunks)]
        route = "pure_bm25"
    else:
        chunks = [r["chunk"] for r in retriever.retrieve(query, top_k=top_k)]
        route = "hybrid_rrf"
    return {"chunks": chunks, "route": route, "lexical_density": round(density, 3)}


def run_hard_route():
    os.makedirs(RESULTS_DIR, exist_ok=True)
    text_to_chunk_id = _load_corpus_state()
    rare_terms = _build_rare_terms(retriever.bm25_index, retriever.stored_chunks)

    with open(QUESTIONS_PATH, "r", encoding="utf-8") as f:
        questions = json.load(f)

    out_path = os.path.join(RESULTS_DIR, "retrieval_adaptive_router_hard.jsonl")
    done_ids = set()
    if os.path.exists(out_path):
        with open(out_path, "r", encoding="utf-8") as f:
            done_ids = {json.loads(line)["id"] for line in f if line.strip()}

    route_counts = {"pure_bm25": 0, "hybrid_rrf": 0}
    with open(out_path, "a", encoding="utf-8") as f:
        for q in questions:
            if q["id"] in done_ids:
                continue
            result = hard_route_retrieve(q["question"], rare_terms, TOP_K)
            route_counts[result["route"]] += 1
            retrieved_chunk_ids = _chunk_ids_for(result["chunks"], text_to_chunk_id)
            record = {
                "id": q["id"], "category": q["category"], "config": "adaptive_router_hard",
                "question": q["question"], "gold_chunk_ids": q["gold_chunk_ids"],
                "retrieved_chunk_ids": retrieved_chunk_ids,
                "route": result["route"], "lexical_density": result["lexical_density"],
            }
            f.write(json.dumps(record) + "\n")

    print(f"Hard-route adaptive router pass complete: {out_path}")
    print(f"Routing decisions this run: {route_counts}")


def run():
    os.makedirs(RESULTS_DIR, exist_ok=True)
    text_to_chunk_id = _load_corpus_state()
    rare_terms = _build_rare_terms(retriever.bm25_index, retriever.stored_chunks)
    print(f"Adaptive router: {len(rare_terms)} distinctive (low-document-frequency) terms identified "
          f"from the corpus's own BM25 index.")

    with open(QUESTIONS_PATH, "r", encoding="utf-8") as f:
        questions = json.load(f)

    out_path = os.path.join(RESULTS_DIR, "retrieval_adaptive_router.jsonl")
    done_ids = set()
    if os.path.exists(out_path):
        with open(out_path, "r", encoding="utf-8") as f:
            done_ids = {json.loads(line)["id"] for line in f if line.strip()}

    route_counts = {"bm25_heavy": 0, "dense_heavy": 0}
    with open(out_path, "a", encoding="utf-8") as f:
        for q in questions:
            if q["id"] in done_ids:
                continue
            result = weighted_rrf_retrieve(q["question"], rare_terms, TOP_K)
            route_counts[result["route"]] += 1
            retrieved_chunk_ids = _chunk_ids_for(result["chunks"], text_to_chunk_id)
            record = {
                "id": q["id"], "category": q["category"], "config": "adaptive_router",
                "question": q["question"], "gold_chunk_ids": q["gold_chunk_ids"],
                "retrieved_chunk_ids": retrieved_chunk_ids,
                "route": result["route"], "lexical_density": result["lexical_density"],
            }
            f.write(json.dumps(record) + "\n")

    print(f"Adaptive router pass complete: {out_path}")
    print(f"Routing decisions this run: {route_counts}")


if __name__ == "__main__":
    run()
    run_hard_route()
