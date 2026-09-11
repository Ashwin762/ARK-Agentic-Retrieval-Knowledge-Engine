# pyrefly: ignore [missing-import]
from pypdf import PdfReader
from langchain_groq import ChatGroq
from langchain_core.messages import HumanMessage, SystemMessage
from app.retriever import build_vector_store, retrieve, rerank
from app.evaluator import evaluate_answer
from app.knowledge_graph import build_graph, expand_query_with_graph, build_citation_graph, merge_citation_graph
from app.model_gateway import get_llm
from app.graph_store import save_graph
from dotenv import load_dotenv
import os
import json

REFLECTION_CONFIDENCE_THRESHOLD = 0.5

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

llm = ChatGroq(
    api_key=os.getenv("GROQ_API_KEY"),
    model_name="openai/gpt-oss-120b",
    temperature=0.3  # Lower temperature for factual answers
)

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

def process_document(file_path: str) -> dict:
    """
    Full pipeline: Load PDF → Chunk → Embed → Store
    """
    global document_graph

    print(f"Processing document: {file_path}")

    # Extract text
    text = load_pdf(file_path)
    if not text:
        return {"success": False, "message": "Could not extract text from PDF"}

    # Chunk the text
    chunks = chunk_text(text)
    print(f"Created {len(chunks)} chunks")

    # Build vector store
    build_vector_store(chunks)

    # Build a lightweight knowledge graph (best-effort — never blocks processing)
    try:
        document_graph = build_graph(chunks)
        print(f"Knowledge graph built — {document_graph.number_of_nodes()} nodes, "
              f"{document_graph.number_of_edges()} edges")
    except Exception as e:
        print(f"[knowledge_graph] Failed to build graph, continuing without it: {e}")
        document_graph = None

    # Build a citation/authorship graph and merge it in (best-effort — never blocks processing)
    try:
        citation_graph = build_citation_graph(chunks)
        document_graph = merge_citation_graph(document_graph, citation_graph)
        print(f"Citation graph merged — {citation_graph.number_of_nodes()} citation nodes, "
              f"{citation_graph.number_of_edges()} citation edges")
    except Exception as e:
        print(f"[knowledge_graph] Failed to build citation graph, continuing without it: {e}")

    # Persist the graph to disk so a separate process (app/ark_mcp_server.py)
    # can read it too -- best-effort, never blocks processing.
    try:
        save_graph(document_graph)
    except Exception as e:
        print(f"[knowledge_graph] Failed to persist graph, continuing without it: {e}")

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


def _generate_answer(question: str, context: str):
    """Single LLM call that answers the question from the given context."""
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
    return llm.invoke(messages)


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


def ask_document(question: str, on_progress=None) -> dict:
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
    response = _generate_answer(question, context)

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
        "sources": [r['chunk'][:200] + "..." for r in results[:3]],
        "confidence": confidence,
        "knowledge_gap": knowledge_gap,
        "gap_message": gap_message,
        "sub_questions": sub_questions,
        "reflection_triggered": reflection_triggered,
        "graph_expanded_entities": graph_expanded_entities,
        "query_type": query_type
    }