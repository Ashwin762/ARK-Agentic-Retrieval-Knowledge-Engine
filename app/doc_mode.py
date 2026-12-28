import re
# pyrefly: ignore [missing-import]
from pypdf import PdfReader
from langchain_core.messages import HumanMessage, SystemMessage
from app.retriever import build_vector_store, retrieve, rerank
from app.evaluator import evaluate_answer
from app.knowledge_graph import build_graph, expand_query_with_graph, build_citation_graph, merge_citation_graph
from app.model_gateway import get_llm, invoke_llm
from app.graph_store import save_graph
from app.embedder_config import LOW_MEMORY_MODE, LOW_MEMORY_MAX_CHUNKS, SKIP_KNOWLEDGE_GRAPH
from dotenv import load_dotenv
import os
import json

REFLECTION_CONFIDENCE_THRESHOLD = 0.5

# Bounded retry for _generate_answer(): Groq's gpt-oss models (the
# "answer_generation" STRONG tier) occasionally return an empty content
# string -- confirmed real, reproduced live via the Agent API on
# 2026-11-24 (see RUN_LOG / demo report) -- most likely the model's
# reasoning channel consuming the available output before any visible
# answer text is emitted. Previously this empty string propagated all the
# way to evaluate_answer()/the final response with no error at all (silent
# bad answer) OR, intermittently, triggered a bare, unmessaged
# AssertionError somewhere downstream in the call chain that surfaced to
# the user as the literal text "AssertionError" with no explanation.
# Neither is acceptable. Retrying with an explicit, generous max_tokens
# fixes the common case (truncation before the visible answer); if it's
# still empty after retrying, ask_document() must raise a clear,
# human-readable error instead of returning/propagating something opaque.
ANSWER_GENERATION_MAX_RETRIES = 2
ANSWER_GENERATION_MAX_TOKENS = 2048


class EmptyLLMResponseError(RuntimeError):
    """Raised when the answer-generation model returns empty content after
    every retry. Always has a clear, non-empty, human-readable message --
    this is the one and only thing allowed to replace the previous silent/
    cryptic failure modes."""

# Adaptive retrieval routing: how much breadth each query type gets instead
# of one fixed top_k for everything. candidate_pool = raw retrieve() top_k
# per query; final_k = per-query rerank cutoff AND the final merged context size.
QUERY_TYPE_ROUTING = {
    "factual":     {"candidate_pool": 8,  "final_k": 3},  # narrow, precise
    "comparative": {"candidate_pool": 20, "final_k": 8},  # needs more context to compare
    "multi_hop":   {"candidate_pool": 20, "final_k": 8},  # needs more context to connect
    "exploratory": {"candidate_pool": 15, "final_k": 6},  # broad/open-ended
}
DEFAULT_ROUTING = {"type": "factual", "candidate_pool": 15, "final_k": 5}  # today's prior fixed defaults

# Knowledge graph for the currently processed document (same module-level
# caching pattern as the vector store / BM25 index in retriever.py)
document_graph = None

load_dotenv()

def load_pdf(file_path: str) -> str:
    """Extract all text from a PDF file"""
    reader = PdfReader(file_path)
    full_text = ""
    for page_num, page in enumerate(reader.pages):
        text = page.extract_text()
        if text:
            full_text += f"\n[Page {page_num + 1}]\n{text}"
    return full_text

def chunk_text(text: str, chunk_size: int = 500, overlap: int = 50) -> list:
    """
    Split text into overlapping chunks.
    Overlap ensures we don't lose context at chunk boundaries.
    """
    words = text.split()
    chunks = []
    
    for i in range(0, len(words), chunk_size - overlap):
        chunk = " ".join(words[i:i + chunk_size])
        if chunk:
            chunks.append(chunk)
    
    return chunks

_graph_generation = 0

_WORD = re.compile(r"[a-z0-9]{3,}")
_STOP = frozenset("the and for are was were with that this from have has had not but you your our its they them "
                  "their what when which who will would can could should into than then there here about page".split())


def cited_snippet(chunk: str, answer: str, limit: int = 200) -> str:
    """The first `limit` characters of the cited page's text (the whole chunk's
    start when it has no page markers or nothing matches)."""
    pages = answer_pages(chunk, answer)
    parts = re.split(r"(\[Page \d+\])", chunk or "")
    if len(pages) == 1:
        for i, part in enumerate(parts):
            if part == f"[Page {pages[0]}]" and i + 1 < len(parts):
                text = (part + parts[i + 1]).strip()
                return text[:limit] + ("..." if len(text) > limit else "")
    return (chunk or "")[:limit] + "..."


def answer_pages(chunk: str, answer: str) -> list:
    """The page(s) of `chunk` the answer's words come from. A chunk can span
    several "[Page N]" sections; each is scored by how many of the answer's
    content words it contains, and the best-scoring page(s) are named. Falls
    back to every page in the chunk when nothing matches (never guesses)."""
    parts = re.split(r"\[Page (\d+)\]", chunk or "")
    pages = {}
    for i in range(1, len(parts) - 1, 2):
        pages.setdefault(int(parts[i]), "")
        pages[int(parts[i])] += " " + parts[i + 1]
    if not pages:
        return []
    if len(pages) == 1:
        return sorted(pages)
    want = {w for w in _WORD.findall((answer or "").lower()) if w not in _STOP}
    cited = {int(n) for n in re.findall(r"\[?Page (\d+)\]?", answer or "", flags=re.I)} & set(pages)
    if cited:
        return sorted(cited)
    scores = {p: len(want & set(_WORD.findall(text.lower()))) for p, text in pages.items()}
    best = max(scores.values())
    if best == 0:
        return sorted(pages)
    return sorted(p for p, sc in scores.items() if sc == best)


def _build_graphs(chunks):
    """The knowledge graph merged with the citation graph for `chunks`
    (best-effort: None or a partial graph on failure, never raises)."""
    graph = None
    try:
        graph = build_graph(chunks)
        print(f"Knowledge graph built — {graph.number_of_nodes()} nodes, "
              f"{graph.number_of_edges()} edges")
    except Exception as e:
        print(f"[knowledge_graph] Failed to build graph, continuing without it: {e}")
        graph = None
    try:
        citation_graph = build_citation_graph(chunks)
        graph = merge_citation_graph(graph, citation_graph)
        print(f"Citation graph merged — {citation_graph.number_of_nodes()} citation nodes, "
              f"{citation_graph.number_of_edges()} citation edges")
    except Exception as e:
        print(f"[knowledge_graph] Failed to build citation graph, continuing without it: {e}")
    return graph


def _keep_graph(graph) -> None:
    global document_graph
    document_graph = graph
    try:
        save_graph(document_graph)
    except Exception as e:
        print(f"[knowledge_graph] Failed to persist graph, continuing without it: {e}")


def process_document(file_path: str, graph_in_background: bool = False) -> dict:
    """
    Full pipeline: Load PDF → Chunk → Embed → Store

    graph_in_background (demo review: the interactive window path): the
    knowledge graph -- only an optional query-expansion aid, never part of
    the evidence check -- is built on a background thread, so the first
    answer doesn't wait for its two model calls. Until it's ready the
    document simply has no graph (exactly as with ARK_SKIP_KNOWLEDGE_GRAPH).
    """
    global document_graph, _graph_generation

    print(f"Processing document: {file_path}")

    # Extract text
    text = load_pdf(file_path)
    if not text:
        return {"success": False, "message": "Could not extract text from PDF"}

    # Chunk the text
    chunks = chunk_text(text)
    print(f"Created {len(chunks)} chunks")

    # ARK_LOW_MEMORY_MODE document-size safety cap: real, measured evidence
    # (see app/embedder.py's LOW_MEMORY_MAX_CHUNKS and DEPLOYMENT.md) shows
    # memory does NOT reset between separate document-processing calls in
    # the same long-running low-memory-mode process -- a second document
    # pushes RSS well past what the first one alone suggested was safe.
    # Reject clearly rather than silently truncate the document (which
    # would quietly answer questions from an incomplete document) or let
    # it proceed into the range that risks a real OOM kill.
    if LOW_MEMORY_MODE and len(chunks) > LOW_MEMORY_MAX_CHUNKS:
        return {
            "success": False,
            "message": (
                f"This document has {len(chunks)} chunks, which exceeds the "
                f"{LOW_MEMORY_MAX_CHUNKS}-chunk limit for this deployment's "
                f"low-memory mode (ARK_LOW_MEMORY_MODE). This limit exists to "
                f"keep real memory usage safely under this deployment's RAM "
                f"limit -- processing a larger document risks the server "
                f"running out of memory. Try a shorter document or an excerpt, "
                f"or use a deployment without ARK_LOW_MEMORY_MODE set."
            ),
        }

    # Build vector store
    build_vector_store(chunks)

    _graph_generation += 1
    if SKIP_KNOWLEDGE_GRAPH:
        print("[knowledge_graph] ARK_SKIP_KNOWLEDGE_GRAPH is set -- skipping graph construction "
              "entirely (zero graph LLM calls). Document Q&A, retrieval, reranking, and "
              "verification are unaffected; only graph-based query expansion and the provenance "
              "view are absent for this document.")
        _keep_graph(None)
    elif graph_in_background:
        import threading
        document_graph = None          # never the previous document's graph meanwhile
        generation = _graph_generation

        def _later():
            graph = _build_graphs(chunks)
            if generation == _graph_generation:     # still the current document
                _keep_graph(graph)
        threading.Thread(target=_later, daemon=True, name="ark-graph").start()
    else:
        _keep_graph(_build_graphs(chunks))

    return {
        "success": True,
        "message": f"Document processed successfully — {len(chunks)} chunks indexed",
        "chunks": len(chunks),
        "characters": len(text)
    }


def get_document_graph():
    """Returns the knowledge graph built for the current document, or None."""
    return document_graph

def _notify(on_progress, stage: str, detail: str = "") -> None:
    """Fires the optional progress callback; a broken callback must never break the pipeline."""
    if on_progress is None:
        return
    try:
        on_progress(stage, detail)
    except Exception as e:
        print(f"[progress] on_progress callback failed for stage '{stage}': {e}")


def _classify_query_type(question: str) -> dict:
    """
    Routing step: one LLM call classifying the question so retrieval
    breadth can adapt to it instead of using a fixed top_k for everything.

    Returns {"type": ..., "candidate_pool": N, "final_k": N}. Falls back
    to DEFAULT_ROUTING (today's prior fixed behavior) on any parse/call
    failure or an unrecognized type.
    """
    classify_prompt = f"""Classify this question into exactly one type:
- "factual": a single direct lookup (one specific fact)
- "comparative": compares two or more things
- "multi_hop": requires connecting multiple pieces of information
- "exploratory": broad or open-ended, with no single specific answer

Question: {question}

Respond with ONLY valid JSON, no other text, in exactly this format:
{{"type": "factual"}}"""

    try:
        response = get_llm("query_classification", text_length=len(question)).invoke(
            [HumanMessage(content=classify_prompt)])
        raw = response.content.strip()
        if raw.startswith("```"):
            raw = raw.strip("`")
            if raw.lower().startswith("json"):
                raw = raw[4:]
        parsed = json.loads(raw)
        query_type = str(parsed.get("type", "")).strip().lower()
        if query_type not in QUERY_TYPE_ROUTING:
            return dict(DEFAULT_ROUTING)
        routing = QUERY_TYPE_ROUTING[query_type]
        return {"type": query_type, "candidate_pool": routing["candidate_pool"], "final_k": routing["final_k"]}
    except Exception as e:
        print(f"[routing] Failed to classify query type, using default routing: {e}")
        return dict(DEFAULT_ROUTING)


def _plan_sub_questions(question: str) -> list:
    """
    Planner step: one LLM call that decides whether the question is a
    simple direct lookup or complex enough to split into sub-questions.
    Falls back to the original question on any parse/call failure.
    """
    planner_prompt = f"""Classify this question as simple (a single direct lookup)
or complex (requires info from multiple parts of the document).
If complex, break it into 2-3 focused sub-questions.
If simple, return the question unchanged as the only item.

Question: {question}

Respond with ONLY valid JSON, no other text, in exactly this format:
{{"sub_questions": ["...", "..."]}}"""

    try:
        response = get_llm("planning", text_length=len(question)).invoke(
            [HumanMessage(content=planner_prompt)])
        raw = response.content.strip()
        if raw.startswith("```"):
            raw = raw.strip("`")
            if raw.lower().startswith("json"):
                raw = raw[4:]
        parsed = json.loads(raw)
        sub_questions = parsed.get("sub_questions", [])
        if not isinstance(sub_questions, list) or not sub_questions:
            return [question]
        return [str(q).strip() for q in sub_questions[:3] if str(q).strip()] or [question]
    except Exception as e:
        print(f"[planner] Failed to plan sub-questions, using original question: {e}")
        return [question]


def _retrieve_context(queries: list, candidate_pool: int = 15, final_k: int = 8, on_progress=None) -> tuple:
    """
    Runs retrieve() + rerank() per query, merges the results across
    queries deduping by chunk text (keeping the highest rerank score),
    and builds the context string for the answer LLM call.

    candidate_pool controls how many raw candidates retrieve() pulls per
    query; final_k controls both the per-query rerank cutoff and the
    final merged context size. Both are set by the query-type routing in
    ask_document() (_classify_query_type), so retrieval breadth actually
    varies by query type instead of one fixed top_k for everything.
    """
    per_query = []
    total_candidates = 0
    for q in queries:
        candidates = retrieve(q, top_k=candidate_pool)
        per_query.append((q, candidates))
        total_candidates += len(candidates)

    _notify(on_progress, "Retrieval", f"{total_candidates} candidates from {len(queries)} queries")

    merged = {}
    for q, candidates in per_query:
        if not candidates:
            continue
        for r in rerank(q, candidates, top_k=final_k):
            existing = merged.get(r["chunk"])
            if existing is None or r["rerank_score"] > existing["rerank_score"]:
                merged[r["chunk"]] = r

    results = sorted(merged.values(), key=lambda r: r["rerank_score"], reverse=True)[:final_k]
    context = "\n\n".join([f"[Chunk {i + 1}]: {r['chunk']}"
                            for i, r in enumerate(results)])

    _notify(on_progress, "Reranking", f"top {len(results)} selected")

    return results, context


def _generate_answer(question: str, context: str, on_token=None):
    """
    Single LLM call that answers the question from the given context.

    Bounded retry (ANSWER_GENERATION_MAX_RETRIES attempts total) if the
    model returns empty/whitespace-only content -- a confirmed real Groq
    gpt-oss quirk, not a code bug (see ANSWER_GENERATION_MAX_RETRIES'
    module-level docstring). Each retry passes an explicit, generous
    max_tokens so a tight default budget being exhausted by reasoning
    before any visible answer text is emitted is the first thing ruled
    out. Raises EmptyLLMResponseError, never returns an empty response
    silently, if every attempt comes back empty.

    `on_token` (optional, see app.model_gateway.invoke_llm) streams every
    attempt's deltas AS THEY'RE GENERATED -- including an eventually-
    discarded empty/whitespace-only attempt. In practice this is harmless:
    an attempt heading for empty-content produces no (or only whitespace)
    deltas to stream in the first place, so there is nothing visible to
    "un-render" when it's retried.
    """
    system_prompt = """You are ARK — a precise document analysis assistant.
Answer the question ONLY based on the provided document context.
If the context doesn't contain enough information to answer,
say 'The document does not contain sufficient information on this topic.'
Always be specific and cite which part of the document you used."""

    user_prompt = f"""Document Context:
{context}

Question: {question}

Answer based strictly on the document context above:"""

    messages = [
        SystemMessage(content=system_prompt),
        HumanMessage(content=user_prompt)
    ]

    last_response = None
    for attempt in range(ANSWER_GENERATION_MAX_RETRIES):
        llm = get_llm(
            "answer_generation",
            text_length=len(context) + len(question),
            temperature=0.3,
            max_tokens=ANSWER_GENERATION_MAX_TOKENS,
        )
        last_response = invoke_llm(llm, messages, on_token=on_token)
        content = last_response.content if isinstance(last_response.content, str) else ""
        if content.strip():
            return last_response
        print(f"[answer_generation] Attempt {attempt + 1}/{ANSWER_GENERATION_MAX_RETRIES} "
              f"returned empty content, {'retrying' if attempt + 1 < ANSWER_GENERATION_MAX_RETRIES else 'giving up'}.")

    raise EmptyLLMResponseError(
        "ARK's answer-generation model returned an empty response "
        f"after {ANSWER_GENERATION_MAX_RETRIES} attempts. This can happen when the "
        "model's reasoning uses up the available output before writing a visible "
        "answer. Please try asking again."
    )


def _score_confidence(eval_result: dict) -> float:
    scores = eval_result.get("scores", {})
    faithfulness = scores.get("faithfulness", 0.5)
    relevance    = scores.get("relevance", 0.5)
    completeness = scores.get("completeness", 0.5)
    return round((faithfulness + relevance + completeness) / 3, 2)


def _rewrite_query(question: str) -> str:
    """
    Reflection step: one LLM call asking for a better search query after
    a low-confidence first pass. Falls back to the original question.
    """
    prompt = f"""The previous answer had low confidence. Suggest a better,
more specific search query to retrieve relevant document chunks for: {question}

Respond with ONLY the rewritten query, no explanation or quotes."""

    try:
        response = get_llm("query_rewrite", text_length=len(question)).invoke(
            [HumanMessage(content=prompt)])
        rewritten = response.content.strip().strip('"')
        return rewritten or question
    except Exception as e:
        print(f"[reflection] Failed to rewrite query, using original question: {e}")
        return question


def ask_document(question: str, on_progress=None, on_token=None) -> dict:
    """
    Answer a question using the uploaded document.

    Adds a minimal agentic layer on top of RRF retrieval + reranking:
    - Routing: classifies the query type and adapts retrieval breadth
      (candidate_pool/final_k) instead of one fixed top_k for everything
    - Planner: splits complex questions into sub-questions before retrieval
    - Reflection: on low-confidence answers, rewrites the query once and
      retries retrieval + generation + evaluation (capped at one retry)

    If `on_progress` is given, it's called as on_progress(stage: str,
    detail: str) at each real stage transition, reporting on data that's
    already being computed — no extra LLM calls are added for this.
    Passing None (the default) behaves exactly as before.

    If `on_token` is given, it streams ONLY the first generation
    attempt's text deltas (see app.model_gateway.invoke_llm) -- the
    reflection retry (triggered on low confidence, at most once) is
    deliberately never streamed, so a corrected retry answer always
    replaces the UI's content in one shot rather than streaming a second
    time over whatever the first attempt already showed.
    """
    routing = _classify_query_type(question)
    query_type     = routing["type"]
    candidate_pool = routing["candidate_pool"]
    final_k        = routing["final_k"]
    breadth_note = "narrow retrieval" if query_type == "factual" else "wider retrieval"
    _notify(on_progress, "Routing", f"{query_type} → {breadth_note}")

    sub_questions = _plan_sub_questions(question)
    _notify(on_progress, "Planning", "; ".join(sub_questions))

    # Graph expansion: pull in graph-adjacent entities as one extra retrieval
    # query on top of the planner's sub-questions. Best-effort — retrieval
    # must behave identically if the graph is missing or expansion fails.
    graph_expanded_entities = []
    retrieval_queries = list(sub_questions)
    try:
        graph_expanded_entities = expand_query_with_graph(question, document_graph)
        if graph_expanded_entities:
            retrieval_queries.append("chunks mentioning: " + ", ".join(graph_expanded_entities))
    except Exception as e:
        print(f"[knowledge_graph] Query expansion failed, continuing without it: {e}")
        graph_expanded_entities = []
    _notify(on_progress, "Graph Expansion",
            ", ".join(graph_expanded_entities) if graph_expanded_entities else "no matches")

    results, context = _retrieve_context(retrieval_queries, candidate_pool, final_k, on_progress)

    if not results:
        _notify(on_progress, "Done", "0%")
        return {
            "answer": "No document has been uploaded yet. Please upload a PDF first.",
            "sources": [],
            "confidence": 0.0,
            "sub_questions": sub_questions,
            "reflection_triggered": False,
            "graph_expanded_entities": graph_expanded_entities,
            "query_type": query_type
        }

    _notify(on_progress, "Generating Answer", "")
    response = _generate_answer(question, context, on_token=on_token)

    eval_result = evaluate_answer(question, response.content, context)
    confidence  = _score_confidence(eval_result)
    _notify(on_progress, "Verifying", f"{confidence:.0%}")

    # ── Reflection: at most one retry when confidence is low ────────────
    reflection_triggered = False
    if confidence < REFLECTION_CONFIDENCE_THRESHOLD:
        reflection_triggered = True
        rewritten_query = _rewrite_query(question)
        _notify(on_progress, "Reflecting", rewritten_query)

        retry_results, retry_context = _retrieve_context([rewritten_query], candidate_pool, final_k, on_progress)
        if retry_results:
            results, context = retry_results, retry_context
            _notify(on_progress, "Generating Answer", "")
            response   = _generate_answer(question, context)
            eval_result = evaluate_answer(question, response.content, context)
            confidence  = _score_confidence(eval_result)
            _notify(on_progress, "Verifying", f"{confidence:.0%}")

    # Check for knowledge gap
    knowledge_gap = False
    gap_message = ""
    if "does not contain" in response.content.lower() or \
       "not enough information" in response.content.lower() or \
       confidence < 0.3:
        knowledge_gap = True
        gap_message = "⚠️ Knowledge Gap Detected: Your document has limited information on this topic. Consider adding more relevant documents."

    _notify(on_progress, "Done", f"{confidence:.0%}")

    return {
        "answer": response.content,
        "sources": [cited_snippet(r['chunk'], response.content) for r in results[:3]],
        # the page(s) of each cited chunk that the answer comes from (its snippet is cut at 200 characters)
        "source_pages": [answer_pages(r['chunk'], response.content) for r in results[:3]],
        "confidence": confidence,
        "knowledge_gap": knowledge_gap,
        "gap_message": gap_message,
        "sub_questions": sub_questions,
        "reflection_triggered": reflection_triggered,
        "graph_expanded_entities": graph_expanded_entities,
        "query_type": query_type
    }


# =============================================================================
# Multi-document retrieval (additive -- see app/multi_doc_store.py)
#
# Everything above this point (process_document, ask_document,
# _retrieve_context, and the module-level document_graph) is the
# existing single-document path and is untouched by what follows.
# ask_across_documents() is a new, separate entry point for callers that
# already hold multiple real doc_ids (from
# app.multi_doc_store.process_document_indexed); it never reads or
# writes app.retriever's global index/stored_chunks/bm25_index, or this
# module's own global document_graph.
# =============================================================================

def _retrieve_context_across_documents(queries: list, doc_ids: list, candidate_pool: int = 15,
                                        final_k: int = 8, on_progress=None) -> tuple:
    """
    Same shape as _retrieve_context(), fanned out one level further: for
    each query, retrieves from EACH document's own namespaced index
    (app.multi_doc_store.retrieve_from_document) instead of the single
    global index, tags every candidate with which document it came from,
    then reranks and merges exactly as _retrieve_context() already does
    across sub-questions -- here across (query, document) pairs instead.
    """
    from app.multi_doc_store import retrieve_from_document, list_processed_documents

    doc_meta = {d["doc_id"]: d for d in list_processed_documents()}

    per_query = []
    total_candidates = 0
    for q in queries:
        candidates = []
        for doc_id in doc_ids:
            doc_candidates = retrieve_from_document(doc_id, q, top_k=candidate_pool)
            filename = doc_meta.get(doc_id, {}).get("filename", doc_id)
            for c in doc_candidates:
                c["source_filename"] = filename
            candidates.extend(doc_candidates)
        per_query.append((q, candidates))
        total_candidates += len(candidates)

    _notify(on_progress, "Retrieval",
            f"{total_candidates} candidates from {len(queries)} queries across {len(doc_ids)} documents")

    merged = {}
    for q, candidates in per_query:
        if not candidates:
            continue
        for r in rerank(q, candidates, top_k=final_k):
            existing = merged.get(r["chunk"])
            if existing is None or r["rerank_score"] > existing["rerank_score"]:
                merged[r["chunk"]] = r

    results = sorted(merged.values(), key=lambda r: r["rerank_score"], reverse=True)[:final_k]
    context = "\n\n".join([f"[Chunk {i + 1} -- from {r.get('source_filename', '?')}]: {r['chunk']}"
                            for i, r in enumerate(results)])

    _notify(on_progress, "Reranking", f"top {len(results)} selected across {len(doc_ids)} documents")

    return results, context


def ask_across_documents(question: str, doc_ids: list, on_progress=None) -> dict:
    """
    Answers a question using MULTIPLE already-processed documents (real
    doc_ids from app.multi_doc_store.process_document_indexed), reasoning
    across all of them rather than just the single most relevant one.

    Same routing + planner + single-retry-reflection shape as
    ask_document() -- reuses _classify_query_type/_plan_sub_questions/
    _generate_answer/_rewrite_query unchanged -- the only difference is
    retrieval fans out across doc_ids via
    _retrieve_context_across_documents() instead of the single global
    index. No cross-document knowledge-graph expansion in this version
    (each document's graph stays in its own folder, un-merged -- see
    app/multi_doc_store.py's design notes).

    Every source in the answer is tagged with which document it came
    from (source_filename per result, source_documents in the return
    value) so multi-document answers stay honestly attributable.
    """
    if not doc_ids:
        return {
            "answer": "No documents were specified to answer from.",
            "sources": [], "source_documents": [], "confidence": 0.0,
            "sub_questions": [question], "reflection_triggered": False,
            "query_type": "factual", "doc_ids": [],
        }

    routing = _classify_query_type(question)
    query_type     = routing["type"]
    candidate_pool = routing["candidate_pool"]
    final_k        = routing["final_k"]
    breadth_note = "narrow retrieval" if query_type == "factual" else "wider retrieval"
    _notify(on_progress, "Routing", f"{query_type} → {breadth_note}")

    sub_questions = _plan_sub_questions(question)
    _notify(on_progress, "Planning", "; ".join(sub_questions))

    results, context = _retrieve_context_across_documents(
        sub_questions, doc_ids, candidate_pool, final_k, on_progress)

    if not results:
        _notify(on_progress, "Done", "0%")
        return {
            "answer": "None of the selected documents contain information relevant to this question.",
            "sources": [], "source_documents": [], "confidence": 0.0,
            "sub_questions": sub_questions, "reflection_triggered": False,
            "query_type": query_type, "doc_ids": doc_ids,
        }

    _notify(on_progress, "Generating Answer", "")
    response = _generate_answer(question, context)

    eval_result = evaluate_answer(question, response.content, context)
    confidence  = _score_confidence(eval_result)
    _notify(on_progress, "Verifying", f"{confidence:.0%}")

    reflection_triggered = False
    if confidence < REFLECTION_CONFIDENCE_THRESHOLD:
        reflection_triggered = True
        rewritten_query = _rewrite_query(question)
        _notify(on_progress, "Reflecting", rewritten_query)

        retry_results, retry_context = _retrieve_context_across_documents(
            [rewritten_query], doc_ids, candidate_pool, final_k, on_progress)
        if retry_results:
            results, context = retry_results, retry_context
            _notify(on_progress, "Generating Answer", "")
            response    = _generate_answer(question, context)
            eval_result = evaluate_answer(question, response.content, context)
            confidence  = _score_confidence(eval_result)
            _notify(on_progress, "Verifying", f"{confidence:.0%}")

    _notify(on_progress, "Done", f"{confidence:.0%}")

    source_documents = sorted({r.get("source_filename", "?") for r in results})

    return {
        "answer": response.content,
        "sources": [f"[{r.get('source_filename', '?')}] {r['chunk'][:200]}..." for r in results[:5]],
        "source_documents": source_documents,
        "confidence": confidence,
        "sub_questions": sub_questions,
        "reflection_triggered": reflection_triggered,
        "query_type": query_type,
        "doc_ids": doc_ids,
    }