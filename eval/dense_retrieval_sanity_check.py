"""
Dense-retrieval sanity check (real, reproducible, kept as a permanent
diagnostic -- re-run this any time dense_only's numbers look suspicious).

Picks 10 real chunks across all 4 documents, extracts a real sentence
from each chunk's OWN stored text (programmatically, not retyped by
hand -- zero risk of a transcription mismatch), queries dense_only with
that sentence, and reports the rank of the TRUE source chunk among ALL
104 chunks (not top-k only, so "not found" is impossible to hide).

Also checks, independently:
  1. FAISS row index <-> chunk_id alignment (retriever.stored_chunks[i]
     == chunks_manifest.json[i]["text"] for every i).
  2. Query and chunk embeddings use the same model and the same
     normalization (embed_text vs embed_texts on the same real chunk
     text produce identical vectors; the FAISS index's own stored
     vector for row 0 matches a fresh re-embed of that row's text).
  3. No duplicate chunk text (the text->chunk_id lookup used everywhere
     in the benchmark's metric code is unambiguous).

Real result from the last run (2026-11-23): all three checks PASS; mean
self-retrieval rank 2.50, 5/10 at rank 1 -- dense retrieval is working
correctly as a mechanism. The benchmark's separately-measured low
dense_only Recall@5 (0.23) on real questions is NOT a plumbing bug; it
reflects genuine semantic-retrieval difficulty on this corpus (dense,
jargon-heavy academic text where BM25's exact-term matching has a real
advantage). See eval/results/RUN_LOG.md for the full write-up.
"""
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import numpy as np

from app import retriever
from app.embedding_gateway import get_embedder

EVAL_DIR = os.path.dirname(os.path.abspath(__file__))
CORPUS_DIR = os.path.join(EVAL_DIR, "corpus")
VECTOR_STORE_DIR = os.path.join(EVAL_DIR, "eval_corpus_vector_store")

retriever.VECTOR_STORE_PATH = os.path.join(VECTOR_STORE_DIR, "index.faiss")
retriever.CHUNKS_PATH = os.path.join(VECTOR_STORE_DIR, "chunks.pkl")
retriever.BM25_PATH = os.path.join(VECTOR_STORE_DIR, "bm25.pkl")
assert retriever.load_vector_store(), "could not load the pre-built eval corpus vector store"

with open(os.path.join(CORPUS_DIR, "chunks_manifest.json"), "r", encoding="utf-8") as f:
    chunk_manifest = json.load(f)

print(f"stored_chunks: {len(retriever.stored_chunks)}, chunks_manifest: {len(chunk_manifest)}, "
      f"FAISS ntotal: {retriever.index.ntotal}")

# ---------------------------------------------------------------------------
# Check 1: FAISS row index <-> chunk_id alignment. retriever.stored_chunks[i]
# must be EXACTLY chunk_manifest[i]["text"] for every i -- this is the
# correspondence the whole chunk-id scheme depends on.
# ---------------------------------------------------------------------------
mismatches = [i for i in range(len(chunk_manifest))
              if retriever.stored_chunks[i] != chunk_manifest[i]["text"]]
print(f"\nCheck 1 -- stored_chunks[i] == chunks_manifest[i]['text'] for all i: "
      f"{'PASS' if not mismatches else 'FAIL at indices ' + str(mismatches[:10])}")

text_to_chunk_id = {c["text"]: c["chunk_id"] for c in chunk_manifest}
print(f"  text_to_chunk_id unique entries: {len(text_to_chunk_id)} (should equal {len(chunk_manifest)} -- no duplicate chunk text)")

# ---------------------------------------------------------------------------
# Check 2: embedding normalization consistency between a single query call
# and a batch call (same embedder, same provider, same call shape as the
# real build_vector_store / dense_only_retrieve code paths).
# ---------------------------------------------------------------------------
embedder = get_embedder()
sample_text = chunk_manifest[0]["text"]
emb_via_embed_text = embedder.embed_text(sample_text)
emb_via_embed_texts = embedder.embed_texts([sample_text])[0]
norm_single = float(np.linalg.norm(emb_via_embed_text))
norm_batch = float(np.linalg.norm(emb_via_embed_texts))
same_vector = np.allclose(emb_via_embed_text, emb_via_embed_texts, atol=1e-5)
print(f"\nCheck 2 -- embed_text vs embed_texts([same text])[0] on the SAME real chunk:")
print(f"  norm(embed_text)  = {norm_single:.6f}")
print(f"  norm(embed_texts) = {norm_batch:.6f}")
print(f"  vectors identical (atol=1e-5): {same_vector}")
print(f"  provider: {embedder.name}")

# What's actually stored in the FAISS index for row 0 -- compare against a
# FRESH embed_texts([sample_text]) call to confirm build-time and query-time
# embeddings are produced the same way (same model, same normalization).
stored_vec = retriever.index.reconstruct(0)
fresh_vec = embedder.embed_texts([sample_text])[0].astype(np.float32)
print(f"  FAISS row 0 norm: {float(np.linalg.norm(stored_vec)):.6f}, fresh re-embed norm: {float(np.linalg.norm(fresh_vec)):.6f}")
print(f"  FAISS row 0 matches a fresh re-embed of the same text (atol=1e-3): "
      f"{np.allclose(stored_vec, fresh_vec, atol=1e-3)}")

# ---------------------------------------------------------------------------
# Check 3 (the main ask): 10 verbatim sentences from 10 different chunks
# across all 4 documents, used as dense_only queries; report the rank of
# the TRUE source chunk.
# ---------------------------------------------------------------------------
def dense_only_retrieve_ranked(query: str, top_k: int):
    query_embedding = embedder.embed_text(query).astype(np.float32).reshape(1, -1)
    _, sem_indices = retriever.index.search(query_embedding, top_k)
    return [retriever.stored_chunks[idx] for idx in sem_indices[0] if 0 <= idx < len(retriever.stored_chunks)]


def extract_sentence(text: str, min_len=60, max_len=160):
    """First real, non-boilerplate sentence of reasonable length, skipping
    the chunk's first fragment (often a continuation from the previous chunk)."""
    sentences = re.split(r'(?<=[.!?])\s+', text)
    for s in sentences[1:]:
        s = s.strip()
        if min_len <= len(s) <= max_len and not re.match(r'^\[Page', s):
            return s
    for s in sentences:
        s = s.strip()
        if len(s) >= min_len:
            return s[:max_len]
    return text[:max_len]


TARGET_CHUNK_IDS = [
    "rag_lewis_2020#0", "rag_lewis_2020#3", "rag_lewis_2020#7",
    "rag_survey_gao_2023#1", "rag_survey_gao_2023#3",
    "self_rag_asai_2023#1", "self_rag_asai_2023#3", "self_rag_asai_2023#4",
    "fid_izacard_grave_2020#2", "fid_izacard_grave_2020#3",
]
by_id = {c["chunk_id"]: c for c in chunk_manifest}

print(f"\nCheck 3 -- verbatim-sentence self-retrieval rank (lower is better; rank 1 = perfect):")
RANK_CAP = len(retriever.stored_chunks)  # search the WHOLE corpus, so "not found" is impossible to fake
results = []
for cid in TARGET_CHUNK_IDS:
    chunk = by_id[cid]
    sentence = extract_sentence(chunk["text"])
    retrieved_texts = dense_only_retrieve_ranked(sentence, RANK_CAP)
    retrieved_ids = [text_to_chunk_id.get(t, "<UNMAPPED>") for t in retrieved_texts]
    try:
        rank = retrieved_ids.index(cid) + 1
    except ValueError:
        rank = f">{RANK_CAP} (NOT FOUND AT ALL)"
    results.append((cid, rank, sentence))
    print(f"  {cid:28} rank={rank!s:6}  query=\"{sentence[:90]}\"")

ranks_numeric = [r for _, r, _ in results if isinstance(r, int)]
print(f"\n  Mean rank: {sum(ranks_numeric)/len(ranks_numeric):.2f}  |  "
      f"Rank==1 count: {sum(1 for r in ranks_numeric if r == 1)}/{len(results)}")
