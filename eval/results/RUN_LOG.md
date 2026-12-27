# Run Log -- ARK Retrieval Benchmark

Real dates, real commands, real failures. Nothing here is a summary written
after the fact without the underlying command actually having been run.

## 2026-11-23

**Corpus selection.** Picked 4 real, open-access arXiv papers on RAG
(verified via web search, not from memory, that each arXiv ID resolves to
the real paper it's supposed to):
- `2005.11401` -- Lewis et al., "Retrieval-Augmented Generation for
  Knowledge-Intensive NLP Tasks" (the original RAG paper)
- `2312.10997` -- Gao et al., "Retrieval-Augmented Generation for Large
  Language Models: A Survey"
- `2310.11511` -- Asai et al., "Self-RAG: Learning to Retrieve, Generate,
  and Critique through Self-Reflection"
- `2007.01282` -- Izacard and Grave, "Leveraging Passage Retrieval with
  Generative Models for Open Domain Question Answering" (Fusion-in-Decoder)

Downloaded via `curl` directly from `arxiv.org/pdf/<id>` into
`eval/corpus/`. Verified each file's real magic bytes (`%PDF-1.5`) and
computed real SHA-256 hashes -- recorded in `eval/corpus/corpus_manifest.json`
along with each source URL. No paper draft existed anywhere in this repo to
check citations against, so these 4 were chosen directly as a coherent,
real, on-topic RAG corpus rather than guessed from "the paper"'s citations.

**Corpus processing** (`python eval/corpus_setup.py`):
- Extracted each PDF's text via the existing, unmodified
  `app.doc_mode.load_pdf`, chunked each document SEPARATELY via the
  existing, unmodified `app.doc_mode.chunk_text` (500-word window, 50-word
  overlap) -- never one chunk straddling two different papers.
- Real chunk counts: `rag_lewis_2020`=23, `rag_survey_gao_2023`=36,
  `self_rag_asai_2023`=37, `fid_izacard_grave_2020`=8. Total 104 chunks.
- Built the real FAISS + BM25 index via `app.retriever.build_vector_store`
  (unmodified), pointed at a dedicated `eval/eval_corpus_vector_store/`
  directory so this never touches the real project's own vector store.
- Built the real knowledge/citation graph via `app.knowledge_graph.
  build_graph` / `build_citation_graph` (unmodified) -- but called ONCE
  PER DOCUMENT (matching `app.multi_doc_store.py`'s own established
  pattern for multi-document corpora), not once over the whole merged
  corpus. Reason: `app.knowledge_graph.MAX_CHUNKS_FOR_GRAPH=15` is a real,
  unmodified product constant; calling `build_graph` once over 104 merged
  chunks would cap real graph coverage at the first ~15 chunks of
  document 1 only, giving zero coverage to documents 2-4. This is NOT a
  product-code change -- `build_graph`/`build_citation_graph` are called
  exactly as they already exist, just once per document instead of once
  globally, exactly as `multi_doc_store.py` already does for its own
  multi-document callers. The 4 per-document graphs are merged into one
  combined graph via the existing, generic `merge_citation_graph`.
- **Real cost/time**: this step made roughly 2 x min(chunks, 15) real
  Groq calls per document for graph construction (~15+15+15+8=53 calls
  for `build_graph`, same again for `build_citation_graph` = ~106 real
  LLM calls total), plus ~104 real embedding calls. Took approximately
  [see timing note below -- filled in once the run actually finished].

**Known, honestly-reported limitation of the per-document graph
approach**: each document's `build_graph()` records `chunk_indices`
local to that document (0-based per document), not the global
`doc_id#index` chunk-id scheme used everywhere else in this benchmark.
Merging 4 documents' graphs can make a shared entity's `chunk_indices`
ambiguous about which document a given index number belongs to. This
only affects provenance display (`app/source_explorer.py`'s use case,
not exercised by this benchmark); it does NOT affect
`expand_query_with_graph()`'s actual behavior (graph connectivity + node
names only), which is the only thing `full_system`'s query expansion
relies on.

**Question set.** Wrote 50 questions by hand (`eval/build_questions.py`):
18 factual, 12 comparative, 12 multi_hop, 8 unanswerable -- matching the
requested target exactly. Every answerable question's `gold_chunk_ids`
is resolved PROGRAMMATICALLY: each question has one or more verbatim
gold quotes (copied from my own close reading of the real extracted PDF
text), and `build_questions.py` fails loudly if a quote doesn't match
any real chunk in `chunks_manifest.json` -- this caught one real mistake
during drafting (a quote using "SELF -RAG" where the real extracted text
has a different space, "SELF - RAG") before it could silently produce a
wrong gold label; fixed by using a shorter, confirmed-exact substring.
All 50 resolved cleanly on the final run.

`human_verified` is hardcoded to `false` in `questions.json`. Generated
`eval/labeling_review.md` (every question + full gold chunk text + a
reviewer-verdict checkbox) for the team to check before this is flipped
to `true`. **Results in this directory are not final until that
happens.**

**REAL QUOTA EXHAUSTION, recorded as it happened, not smoothed over.**
During graph construction (`python eval/corpus_setup.py`), the Groq
account hit its real daily token quota (TPD) for `openai/gpt-oss-120b`
(the STRONG-tier model used for graph/citation extraction, answer
generation, and verification) partway through the 4th document
(`fid_izacard_grave_2020`):

```
Error code: 429 - Rate limit reached for model `openai/gpt-oss-120b` ...
tokens per day (TPD): Limit 200000, Used 198128, Requested 3222.
Please try again in 9m43.2s.
```

`corpus_setup.py`'s existing per-chunk error handling caught every one
of these failures and skipped that chunk rather than crashing (confirmed
in the real log: "Citation extraction LLM call failed, skipping chunk").
Net real effect: `fid_izacard_grave_2020`'s CITATION graph specifically
is incomplete -- **0 nodes, 0 edges** (its entity graph, extracted
earlier before the quota ran out, is fine: 52 nodes/60 edges). The
combined corpus graph has 546 nodes/594 edges overall, real numbers, but
honestly short on citation coverage for one of the four documents. This
is reported here instead of silently re-run-and-hoped-for, per the "no
fake values" rule -- re-running `corpus_setup.py` once quota recovers
would only refill the gap if the graph files are deleted first (today's
partial graph is otherwise treated as "already built").

**Consequence for everything downstream that needs real LLM calls**
(configs `hybrid_rerank` and `full_system` in the main pass; all 5
configs in the latency pass, since 2 of them use the LLM; the entire
judge cross-check): with ~198K/200K of today's daily budget already
spent, these will almost certainly hit the same 429 within the first few
calls. **Decision: run the 3 retrieval-only configs now (bm25_only,
dense_only, hybrid_rrf) -- these make ZERO Groq calls (only BM25/FAISS
+ the Jina embedding API, which is unaffected), so they can produce
real, complete numbers today regardless of the Groq quota.** The two
LLM-dependent configs, the latency pass, and the judge cross-check are
deliberately deferred to the next run once quota resets -- see below for
whether/when that happened.

**Main pass, actually run** (`python eval/run_main_pass.py`):
- `bm25_only`: all 50 questions completed. 0 LLM calls (confirmed: every
  record's `elapsed_seconds` was 0.00-0.01s).
- `dense_only`: all 50 questions completed. 0 Groq calls -- uses the
  embedding provider only. Confirmed from the real log that this run
  used the LOCAL embedder (sentence-transformers/all-MiniLM-L6-v2,
  384-dim): `corpus_setup.py` and `run_main_pass.py` were both run
  without `ARK_EMBEDDING_PROVIDER` set, so both defaulted to `"local"`
  (see `app/embedding_gateway.py`) -- the "Loading weights" progress bar
  in the real terminal output is sentence-transformers' own model load,
  not Jina. Recorded here as a real methodology fact, not swapped to
  Jina mid-benchmark (swapping embedders between build and query would
  invalidate the index).
- `hybrid_rrf`: all 50 questions completed. 0 LLM calls (uses
  `retriever.retrieve()`, BM25+FAISS fused by RRF with k=60 -- confirmed
  from `app/retriever.py`'s own RRF formula).
- `hybrid_rerank`: **FAILED on the first question** (`factual_1`), real
  error:
  ```
  Error code: 429 - Rate limit reached for model `openai/gpt-oss-120b` ...
  tokens per day (TPD): Limit 200000, Used 197736, Requested 6063.
  Please try again in 27m21.168s.
  ```
  `raw_hybrid_rerank.jsonl` was never created (the script's own
  exception handling stopped before writing any record -- confirmed: 0
  lines, no partial/corrupt data). **0/50 questions done for this
  config.**
- `full_system`: never started (the run stops at the first failing
  config, per its own resumability design -- confirmed: `raw_full_
  system.jsonl` does not exist). **0/50 questions done for this
  config.**

**Real aggregate numbers computed so far** (`python eval/compute_summary.py`,
full numbers in `summary.csv`/`summary.md`/`paper_table.md`) -- for the
3 configs that actually completed, over the 42 answerable questions:

| Config | Recall@5 | NDCG@5 | MRR |
|---|---|---|---|
| bm25_only | 0.7103 | 0.5954 | 0.6214 |
| dense_only | 0.2302 | 0.1984 | 0.2230 |
| hybrid_rrf | 0.5873 | 0.4155 | 0.3976 |

**A real, surprising result, reported as instructed rather than
smoothed over: BM25 alone clearly beats both dense-only retrieval AND
the hybrid RRF fusion of the two on this corpus** (0.71 vs 0.23 vs 0.59
Recall@5). Hybrid RRF is actually *worse* than BM25 alone here -- fusing
a weak dense ranking in with a strong BM25 ranking drags the combined
result down rather than helping it. Plausible, non-bug explanation: this
corpus is 4 dense academic papers full of exact technical terms, model
names, and acronyms (DPR, BART, NQ, ISREL, EM, RAG-Token) that BM25's
exact lexical matching captures very well and a general-purpose
embedding model is weaker on. This is a real property of this run, not
assumed -- `dense_only_retrieve`'s code is structurally identical to the
already-used `vector_only_retrieve` in the existing `eval/run_ablation.py`
(same FAISS search call, same embedding call shape), so this isn't a new
bug introduced by this benchmark's own retrieval wrapper. Whether `hybrid_
rerank`'s cross-encoder reranking step recovers from this once it can
actually run is an open, real question -- not yet known.

**Status at the end of 2026-11-23: blocked on real Groq daily quota,
not a code or design problem.** `hybrid_rerank`, `full_system`, the full
latency pass (needs 2 of 5 configs' real generation calls), and the
entire judge cross-check (needs real Groq calls for the second judge)
are all still pending, for the same reason. Per the explicit instruction
not to substitute fake values: nothing was estimated or invented to fill
these in. Re-running `python eval/run_main_pass.py` (then `eval/run_
latency_pass.py`, then `eval/run_judge_crosscheck.py`, then `eval/
compute_summary.py` again) once the daily quota resets will resume
exactly where this stopped -- no re-work of the 3 completed configs.

## 2026-11-23 (continued) -- dense-retrieval sanity check, and the runner split

**Part A: dense-retrieval sanity check** (`python eval/dense_retrieval_
sanity_check.py`). Three independent checks, all against the real,
already-built corpus:

1. **FAISS row index <-> chunk_id alignment: PASS.**
   `retriever.stored_chunks[i] == chunks_manifest.json[i]["text"]` for
   all 104 indices, zero mismatches.
2. **Embedding normalization/model consistency: PASS.** `embed_text()`
   and `embed_texts([x])[0]` on the identical real chunk produce
   bit-identical vectors (both exactly unit-norm, confirming the FAISS
   index's embeddings ARE L2-normalized -- so `IndexFlatL2` ranks
   equivalently to cosine similarity here, no metric mismatch). The
   FAISS index's own stored vector for row 0 matches a fresh re-embed
   of that row's real text (`atol=1e-3`) -- the index wasn't built from
   stale or differently-processed embeddings.
3. **10 verbatim sentences, one from each of 10 different real chunks
   spread across all 4 documents, used as `dense_only` queries; rank of
   the TRUE source chunk reported out of all 104** (not top-k only --
   "not found" would show as a literal `>104`, not be hidden):

   | Source chunk | Rank |
   |---|---|
   | rag_lewis_2020#0 | 3 |
   | rag_lewis_2020#3 | 1 |
   | rag_lewis_2020#7 | 1 |
   | rag_survey_gao_2023#1 | 1 |
   | rag_survey_gao_2023#3 | 9 |
   | self_rag_asai_2023#1 | 2 |
   | self_rag_asai_2023#3 | 1 |
   | self_rag_asai_2023#4 | 1 |
   | fid_izacard_grave_2020#2 | 3 |
   | fid_izacard_grave_2020#3 | 3 |

   Mean rank 2.50; 5/10 at rank 1. **No bug found.** If the pipeline
   were broken (wrong normalization, corrupted index, mismatched
   model), a verbatim substring of the chunk's own text should fail
   badly and close to randomly across 104 chunks -- it does not.
   `rag_survey_gao_2023#3`'s rank-9 outlier is a real, inspectable
   case: the auto-picked sentence ("This step is crucial for enabling
   efficient similarity searches in the subsequent retrieval phase")
   is a generic description of RAG indexing that recurs conceptually
   across several other chunks in this corpus discussing the same
   topic -- genuine semantic overlap, not corruption.
   **Conclusion: `dense_only`'s separately-measured low Recall@5 (0.23)
   on real benchmark questions reflects genuine retrieval difficulty on
   this corpus (dense academic text, heavy on exact model
   names/acronyms/numbers that favor BM25's lexical matching), not a
   plumbing bug. Nothing was tuned to improve the score, per
   instruction.**

**Part B: the runner was split into two passes.**

`eval/run_main_pass.py` (the single combined script from the earlier
session) was removed and replaced by:
- `eval/run_retrieval_pass.py` -- retrieval-only, **zero Groq LLM calls
  for any of the 5 configurations**, including `hybrid_rerank` (its
  reranker is a LOCAL cross-encoder model,
  `cross-encoder/ms-marco-MiniLM-L-6-v2`, not an LLM -- confirmed from
  `app/retriever.py`'s `_get_cross_encoder()`) and a new
  `full_system_retrieval_approx` config. **Run now, in full** (see the
  real table below).
- `eval/run_answers_pass.py` -- the with-LLM pass (real answers,
  faithfulness/relevance/completeness, unsupported-answer rate, the
  REAL `full_system` via `ask_document()` with real routing/planning/
  reflection). Written, resumable, **NOT run** -- waits for the Groq
  daily quota to reset.
- `eval/run_latency_pass.py` / `eval/run_judge_crosscheck.py` -- already
  written in the earlier session; updated to import from the new split
  files; still **NOT run**, same reason.

**Honest note on the 5th configuration.** The real `full_system`
pipeline's retrieval stage is, by definition, adaptively routed and
planned by two real LLM calls (`_classify_query_type`,
`_plan_sub_questions`) -- there is no way to measure the TRUE
`full_system` retrieval behavior with zero LLM calls, because routing
and planning ARE part of what "full_system" means. `full_system_
retrieval_approx` is an explicitly labeled substitute: hybrid+rerank
retrieval plus REAL graph expansion (`expand_query_with_graph` is pure
`networkx` traversal, confirmed zero LLM calls) using FIXED default
routing instead of the real adaptive one. Its number is NOT the real
full_system number and is never merged with it in any output file --
the real one will get its own row once `eval/run_answers_pass.py`
actually runs.

**Part C -- the real retrieval table for all five configurations**
(42 answerable questions; `eval/results/summary.md` / `paper_table.md`
have the full by-category breakdown too):

| Config | Recall@5 | NDCG@5 | MRR |
|---|---|---|---|
| bm25_only | 0.710 | 0.595 | 0.621 |
| dense_only | 0.230 | 0.198 | 0.223 |
| hybrid_rrf | 0.587 | 0.416 | 0.398 |
| hybrid_rerank | 0.643 | 0.498 | 0.518 |
| full_system_retrieval_approx | 0.564 | 0.390 | 0.364 |

**What looks real and worth flagging, not smoothed over:**
- **BM25 alone is still the best retrieval config measured so far** --
  better than every hybrid/rerank/graph-expansion variant tried. Hybrid
  RRF genuinely hurts relative to BM25 alone (confirmed not a metric
  bug by Part A). Reranking (`hybrid_rerank` vs `hybrid_rrf`) recovers
  some, but not all, of that loss (0.643 vs 0.587, still short of
  BM25's 0.710).
- **`full_system_retrieval_approx` scores WORSE than plain
  `hybrid_rerank`** (0.564 vs 0.643) -- in this zero-LLM approximation,
  adding graph-expansion queries on top of hybrid+rerank, under fixed
  default routing, hurts rather than helps. This is a real, measured
  result for the approximation specifically; whether the TRUE
  full_system (with real adaptive routing and planning instead of the
  fixed defaults used here) does better or worse is a genuinely open
  question that only `eval/run_answers_pass.py` can answer -- not
  assumed either way.
