import faiss
import numpy as np
import pickle
import os
from rank_bm25 import BM25Okapi
from app.embedder_config import LOW_MEMORY_MODE
from app.embedding_gateway import get_embedder

# embed_text/embed_texts are kept as plain MODULE-LEVEL names (not inlined
# at their call sites below) so this file's own provider choice stays
# swappable via ARK_EMBEDDING_PROVIDER (app.embedding_gateway.get_embedder()
# reads it fresh on every call) while tests/test_retriever_math.py's
# `monkeypatch.setattr(retriever, "embed_text", ...)` keeps working exactly
# as before -- same shape, same name, just now gateway-backed instead of a
# direct `from app.embedder import embed_text` alias.
def embed_text(text):
    return get_embedder().embed_text(text)


def embed_texts(texts):
    return get_embedder().embed_texts(texts)

# CrossEncoder (sentence-transformers/torch) is intentionally NOT imported
# at module level: in ARK_LOW_MEMORY_MODE, rerank() below skips the cross-
# encoder entirely and degrades to RRF-only ranking, so importing it here
# unconditionally would drag the full torch/sentence-transformers stack
# back into the low-memory process regardless of the mode flag -- exactly
# the ~420MB embedder.py's own low-memory path is trying to avoid. Only
# imported inside _get_cross_encoder(), which only non-low-memory rerank()
# calls.

VECTOR_STORE_PATH = "vector_store/index.faiss"
CHUNKS_PATH       = "vector_store/chunks.pkl"
BM25_PATH         = "vector_store/bm25.pkl"

index          = None
stored_chunks  = []
bm25_index     = None

# Load the cross-encoder once — same lazy module-level caching pattern as embedder.py
cross_encoder = None

def _get_cross_encoder():
    global cross_encoder
    if cross_encoder is None:
        import os
        # P2.5: ONNX Runtime by default (app.onnx_models; same pinned model,
        # official ONNX export, scores match to 6.7e-6). torch only for dev:
        # ARK_EMBEDDING_ENGINE=torch with requirements-dev.txt installed.
        if (os.getenv("ARK_EMBEDDING_ENGINE") or "onnx").strip().lower() == "torch":
            from sentence_transformers import CrossEncoder
            cross_encoder = CrossEncoder(os.getenv("ARK_CROSS_ENCODER_MODEL") or 'cross-encoder/ms-marco-MiniLM-L-6-v2')
        else:
            from app.onnx_models import get_cross_encoder
            cross_encoder = get_cross_encoder()
    return cross_encoder

def build_vector_store(chunks: list):
    global index, stored_chunks, bm25_index

    print(f"Building hybrid vector store with {len(chunks)} chunks...")

    # ── Semantic index (FAISS) ──────────────────────────────────────
    embeddings = embed_texts(chunks)
    dimension  = embeddings.shape[1]
    index      = faiss.IndexFlatL2(dimension)
    index.add(embeddings.astype(np.float32))

    # ── Keyword index (BM25) ────────────────────────────────────────
    tokenized = [chunk.lower().split() for chunk in chunks]
    bm25_index = BM25Okapi(tokenized)

    stored_chunks = chunks

    # ── Save everything ─────────────────────────────────────────────
    os.makedirs("vector_store", exist_ok=True)
    faiss.write_index(index, VECTOR_STORE_PATH)
    with open(CHUNKS_PATH, "wb") as f:
        pickle.dump(stored_chunks, f)
    with open(BM25_PATH, "wb") as f:
        pickle.dump(bm25_index, f)

    print("Hybrid vector store built successfully!")
    return True

def load_vector_store():
    global index, stored_chunks, bm25_index

    if os.path.exists(VECTOR_STORE_PATH) and os.path.exists(CHUNKS_PATH):
        index = faiss.read_index(VECTOR_STORE_PATH)
        with open(CHUNKS_PATH, "rb") as f:
            stored_chunks = pickle.load(f)
        if os.path.exists(BM25_PATH):
            with open(BM25_PATH, "rb") as f:
                bm25_index = pickle.load(f)
        print(f"Hybrid store loaded — {len(stored_chunks)} chunks ready")
        return True
    return False

def has_document_loaded() -> bool:
    """
    Real, current signal for whether a document is genuinely available to
    ask_document() right now -- used by the Agent Runtime's planner (see
    agent_runtime.py's _create_plan) to decide between ask_document
    (something's already loaded) and discover_and_answer (nothing loaded
    yet, needs to search watched directories first instead). Mirrors
    retrieve()'s own lazy-load check exactly (index is None -> try
    load_vector_store()), so this never diverges from what ask_document()
    will actually see if invoked right after -- no separate/stale
    "loaded" flag to fall out of sync with reality.
    """
    global index, stored_chunks
    if index is None:
        load_vector_store()
    return index is not None and len(stored_chunks) > 0

def _hybrid_rrf_search(query: str, index, stored_chunks: list, bm25_index, top_k: int = 5) -> list:
    """
    Core hybrid BM25 + semantic search fused via Reciprocal Rank Fusion (RRF).

    Pure extraction from retrieve()'s prior body -- parameterized over an
    explicit index/stored_chunks/bm25_index triple instead of this module's
    globals, so retrieve() (the single-document/global-state path, using
    this module's own globals) and per-document retrieval (see
    app/multi_doc_store.py, using one document's own loaded index) share
    the exact same fusion math instead of two copies of it. No behavior
    change from the pre-extraction retrieve() -- same steps, same order,
    same formula.
    """
    # ── Step 1: Semantic Search ─────────────────────────────────────
    query_embedding = embed_text(query).astype(np.float32).reshape(1, -1)
    distances, sem_indices = index.search(query_embedding, top_k * 2)

    semantic_ranks = {}
    for rank, idx in enumerate(sem_indices[0]):
        if idx < len(stored_chunks):
            semantic_ranks[idx] = rank + 1  # rank starts at 1

    # ── Step 2: BM25 Keyword Search ─────────────────────────────────
    bm25_scores = []
    if bm25_index:
        tokenized_query = query.lower().split()
        bm25_scores     = bm25_index.get_scores(tokenized_query)
        bm25_ranked     = np.argsort(bm25_scores)[::-1][:top_k * 2]
    else:
        bm25_ranked = sem_indices[0]

    bm25_ranks = {}
    for rank, idx in enumerate(bm25_ranked):
        bm25_ranks[int(idx)] = rank + 1

    # ── Step 3: Reciprocal Rank Fusion (RRF) ────────────────────────
    # RRF formula: score = 1/(k + rank)  where k=60 is standard
    k = 60
    all_indices = set(semantic_ranks.keys()) | set(bm25_ranks.keys())

    rrf_scores = {}
    for idx in all_indices:
        sem_score = 1 / (k + semantic_ranks.get(idx, 1000))
        bm25_score = 1 / (k + bm25_ranks.get(idx, 1000))
        rrf_scores[idx] = sem_score + bm25_score

    # Sort by RRF score
    sorted_indices = sorted(rrf_scores.keys(),
                             key=lambda x: rrf_scores[x],
                             reverse=True)[:top_k]

    results = []
    for rank, idx in enumerate(sorted_indices):
        if idx < len(stored_chunks):
            results.append({
                "chunk":     stored_chunks[idx],
                "score":     rrf_scores[idx],
                "rank":      rank + 1,
                "sem_rank":  semantic_ranks.get(idx, "—"),
                "bm25_rank": bm25_ranks.get(idx, "—"),
            })

    return results

def retrieve(query: str, top_k: int = 5) -> list:
    """
    Hybrid retrieval — combines BM25 + semantic search
    using Reciprocal Rank Fusion (RRF)
    """
    global index, stored_chunks, bm25_index

    if index is None:
        if not load_vector_store():
            return []

    return _hybrid_rrf_search(query, index, stored_chunks, bm25_index, top_k)

def rerank(query: str, candidates: list, top_k: int = 5) -> list:
    """
    Re-scores RRF-fused candidates with a cross-encoder for relevance
    to the query, and returns the top_k sorted by that score (descending).

    In ARK_LOW_MEMORY_MODE, skips the cross-encoder entirely (it's never
    loaded -- see _get_cross_encoder) and degrades to RRF-only ranking:
    candidates are already sorted by RRF score coming out of retrieve(),
    so this just carries that score into "rerank_score" (callers -- see
    doc_mode.py's multi-query merge -- depend on that key existing either
    way) and takes the top_k. Real cost/benefit basis: the cross-encoder's
    own measured RSS impact is small (~11-50MB, see DEPLOYMENT.md) next to
    the embedder's ~280MB, but skipping it is free (no new dependency, no
    risk) and every bit of headroom under Render's 512MB matters.
    """
    if not candidates:
        return []

    if LOW_MEMORY_MODE:
        for candidate in candidates:
            candidate["rerank_score"] = candidate["score"]
        reranked = sorted(candidates, key=lambda c: c["rerank_score"], reverse=True)
        return reranked[:top_k]

    encoder = _get_cross_encoder()
    pairs   = [[query, c["chunk"]] for c in candidates]
    scores  = encoder.predict(pairs)

    for candidate, score in zip(candidates, scores):
        candidate["rerank_score"] = float(score)

    reranked = sorted(candidates, key=lambda c: c["rerank_score"], reverse=True)
    return reranked[:top_k]