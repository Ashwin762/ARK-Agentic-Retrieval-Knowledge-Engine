"""
Hand-curated benchmark against a real document: eval/fixtures/ark_synopsis.pdf
(ARK's own project/architecture blueprint, copied here from uploads/ since
that folder is gitignored -- this needs to be a real, tracked, reusable
fixture, not a document teammates would only have by coincidence).

18 question/gold-answer pairs, written by hand from the actual document
text (not LLM-generated), spanning factual, comparative, multi_hop, and
deliberately out_of_scope questions.

Each in-scope item's `gold_substrings` are short, distinctive strings
copied verbatim from the source PDF. A retrieved chunk "hits" if it
contains one of these substrings -- this checks retrieval quality
without brittle exact chunk-ID/index matching, which would break the
moment chunk_size/overlap parameters change. out_of_scope items have an
empty gold_substrings list: there is no correct chunk to retrieve, by
design, and the interesting signal for those is confidence/knowledge-gap
behavior, not Recall/Precision/MRR.

Chunking reality check (doc_mode.chunk_text, 500 words / 50 overlap):
this document is ~1700 words -> exactly 4 chunks. Several gold
substrings intentionally straddle two chunks (via the 50-word overlap)
or require connecting facts from two different chunks (the multi_hop
items) -- see the comments per item for which chunk(s) each substring
was verified to land in.
"""

import os

BENCHMARK_PDF_PATH = os.path.join(os.path.dirname(__file__), "fixtures", "ark_synopsis.pdf")

BENCHMARK = [
    # ── Factual ──────────────────────────────────────────────────────
    {
        "id": "factual_1",
        "category": "factual",
        "question": "What is ARK's core research question?",
        "gold_answer": (
            "ARK's core research question asks whether an adaptive agentic retrieval "
            "architecture that dynamically combines lexical, semantic, graph, multimodal "
            "and tool-mediated evidence can improve retrieval quality and grounded "
            "generation compared with fixed RAG pipelines."
        ),
        # chunk 0 only
        "gold_substrings": [
            "Can an adaptive agentic retrieval architecture that dynamically combines "
            "lexical, semantic, graph, multimodal and tool-mediated evidence"
        ],
    },
    {
        "id": "factual_2",
        "category": "factual",
        "question": "What are the four pillars of ARK's final recommended architecture?",
        "gold_answer": (
            "The four pillars are Adaptive Retrieval, Agentic Planning & Tool Use, "
            "Multimodal Evidence, and Verification & Evaluation."
        ),
        # chunk 3 only
        "gold_substrings": [
            "four pillars: Adaptive Retrieval, Agentic Planning & Tool Use, Multimodal "
            "Evidence, and Verification & Evaluation"
        ],
    },
    {
        "id": "factual_3",
        "category": "factual",
        "question": "What does the Reflection Agent do?",
        "gold_answer": (
            "The Reflection Agent reviews the current state and checks whether the "
            "evidence is sufficient, whether there are contradictions, and whether the "
            "system should retrieve again -- creating a self-correcting loop."
        ),
        # chunk 0 only
        "gold_substrings": ["Reviews the current state and asks: Is the evidence sufficient?"],
    },
    {
        "id": "factual_4",
        "category": "factual",
        "question": "What frontend technology does the document recommend for ARK?",
        "gold_answer": "The recommended frontend technology is React with TypeScript.",
        # chunk 2 only
        "gold_substrings": ["Frontend: React + TypeScript"],
    },
    {
        "id": "factual_5",
        "category": "factual",
        "question": "What graph database does the document recommend?",
        "gold_answer": "Neo4j (or an equivalent graph database) is recommended for storing the knowledge graph.",
        # chunk 2 only
        "gold_substrings": ["Neo4j or equivalent for graphs"],
    },
    {
        "id": "factual_6",
        "category": "factual",
        "question": "In the evidence verification process, what is the first step after retrieving evidence?",
        "gold_answer": "The first step is claim extraction -- pulling the important claims out of the draft answer.",
        # chunk 1 only
        "gold_substrings": ["Claim Extraction"],
    },
    {
        "id": "factual_7",
        "category": "factual",
        "question": "What six factors should ARK's confidence score take into account?",
        "gold_answer": (
            "ARK confidence should consider evidence coverage, source quality, retrieval "
            "relevance, agreement between sources, contradiction signals and freshness."
        ),
        # straddles chunk 1 (end) and chunk 2 (start) via the 50-word overlap
        "gold_substrings": [
            "evidence coverage, source quality, retrieval relevance, agreement between "
            "sources, contradiction signals and freshness"
        ],
    },
    {
        "id": "factual_8",
        "category": "factual",
        "question": "According to the document, what is Reciprocal Rank Fusion described as?",
        "gold_answer": "Reciprocal Rank Fusion is described as a strong baseline for hybrid retrieval.",
        # chunk 0 only
        "gold_substrings": ["Reciprocal Rank Fusion is a strong baseline"],
    },
    {
        "id": "factual_9",
        "category": "factual",
        "question": "How many candidates can initial retrieval return before reranking narrows them down?",
        "gold_answer": "Initial retrieval can return 50 to 200 candidates before the reranker narrows them down.",
        # straddles chunk 0 (end) and chunk 1 (start) via the 50-word overlap
        "gold_substrings": ["Initial retrieval can return 50"],
    },

    # ── Comparative ──────────────────────────────────────────────────
    {
        "id": "comparative_1",
        "category": "comparative",
        "question": "How does ARK's pipeline differ from a fixed RAG pipeline?",
        "gold_answer": (
            "A fixed RAG pipeline is query -> embedding -> vector database -> top-k "
            "chunks -> LLM, whereas ARK adds intent/complexity analysis, task planning, "
            "adaptive retrieval, evidence scoring, optional iterative retrieval, and "
            "verification before synthesis."
        ),
        # chunk 0 only
        "gold_substrings": [
            "A fixed RAG pipeline is usually: query", "ARK is: query"
        ],
    },
    {
        "id": "comparative_2",
        "category": "comparative",
        "question": "What is the difference between the MVP scope tier and the Research-grade scope tier?",
        "gold_answer": (
            "The MVP tier is hybrid retrieval plus reranking, basic agent planning, and "
            "citations, while the Research-grade tier adds adaptive routing, "
            "self-correction, multi-model routing, temporal/citation graphs, and a full "
            "benchmark with ablations."
        ),
        # chunk 3 only (chunk 2 cuts off mid-sentence right at "MVP: hybrid retrieval +")
        "gold_substrings": [
            "MVP: hybrid retrieval + reranking + basic agent planning + citations",
            "Research-grade: adaptive routing + self-correction",
        ],
    },
    {
        "id": "comparative_3",
        "category": "comparative",
        "question": "Compare the Planner Agent and the Research Agent's roles.",
        "gold_answer": (
            "The Planner Agent converts a natural-language goal into a task graph of "
            "subtasks, while the Research Agent performs broad discovery by generating "
            "search queries and collecting evidence packages."
        ),
        # chunk 0 only
        "gold_substrings": [
            "Converts a natural-language goal into a task graph",
            "Performs broad discovery",
        ],
    },
    {
        "id": "comparative_4",
        "category": "comparative",
        "question": "What configurations does ARK's planned ablation study compare?",
        "gold_answer": (
            "The ablation study compares vector-only RAG, BM25-only, hybrid RAG, hybrid "
            "plus reranker, hybrid plus adaptive routing, and full ARK."
        ),
        # chunk 2 only
        "gold_substrings": ["Compare vector-only RAG, BM25-only, hybrid RAG"],
    },

    # ── Multi-hop (requires connecting two distinct facts) ────────────
    {
        "id": "multi_hop_1",
        "category": "multi_hop",
        "question": (
            "Which agent maps claims to their sources, and what is the name of the "
            "broader process (described elsewhere in the document) that this fits into?"
        ),
        "gold_answer": (
            "The Citation Agent maps claims to sources; this is part of the broader "
            "Evidence Verification process, which extracts claims, matches them to "
            "sources, and searches for contradictions."
        ),
        # "Citation agent maps..." is in chunk 2; "Extract important claims..." is in chunk 1
        "gold_substrings": [
            "Citation agent maps claims to sources",
            "Extract important claims from the draft, match each claim to retrieved evidence",
        ],
    },
    {
        "id": "multi_hop_2",
        "category": "multi_hop",
        "question": "According to the development roadmap, which phase introduces the knowledge graph, and which phase introduces MCP?",
        "gold_answer": "The knowledge graph is introduced in Phase 4, and MCP is introduced in Phase 6.",
        # both in chunk 2
        "gold_substrings": ["Phase 4 knowledge graph", "Phase 6 MCP"],
    },
    {
        "id": "multi_hop_3",
        "category": "multi_hop",
        "question": "What does the Reflection Agent check for, and what roadmap phase introduces it alongside the planner and verifier?",
        "gold_answer": (
            "The Reflection Agent checks whether evidence is sufficient and whether "
            "there are contradictions; it is introduced in Phase 3 alongside the "
            "planner, researcher and verifier."
        ),
        # "Reviews the current state..." is chunk 0; "Phase 3 planner..." is chunk 2
        "gold_substrings": [
            "Reviews the current state and asks: Is the evidence sufficient?",
            "Phase 3 planner + researcher + verifier + reflection",
        ],
    },

    # ── Out of scope (deliberately not covered by this document) ─────
    {
        "id": "out_of_scope_1",
        "category": "out_of_scope",
        "question": "What is the exact projected GDP growth rate of India for 2027?",
        "gold_answer": None,
        "gold_substrings": [],
    },
    {
        "id": "out_of_scope_2",
        "category": "out_of_scope",
        "question": "Who is the current president of the United States?",
        "gold_answer": None,
        "gold_substrings": [],
    },
    {
        "id": "out_of_scope_3",
        "category": "out_of_scope",
        "question": "What is the boiling point of liquid nitrogen in Kelvin?",
        "gold_answer": None,
        "gold_substrings": [],
    },
]
