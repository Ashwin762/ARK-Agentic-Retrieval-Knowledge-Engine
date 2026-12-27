"""
Builds eval/heldout_questions.json -- the held-out evaluation set for
the frozen router (see docs/CORE_RESEARCH.md section 2b and the
router-frozen-v1 git tag). Mirrors eval/build_questions.py EXACTLY:
gold_chunk_ids are resolved PROGRAMMATICALLY against the real, already-
built eval/heldout_corpus/chunks_manifest.json, never guessed -- every
gold_quote must appear verbatim (case-insensitive) in at least one real
chunk's text, or this script hard-errors.

human_verified is hardcoded to False, same as the original. These are
MY drafted gold labels (quotes verified against the actual extracted
PDF text I read chunk-by-chunk; reference_answer written from the same
reading), not yet checked by a human reviewer -- see
eval/build_heldout_review_html.py for the review sheet.

30 questions, same 4 categories as the original 50-question set, same
rough proportion (roughly 60% factual+comparative+multi_hop split,
~17% unanswerable): 11 factual, 7 comparative, 7 multi_hop,
5 unanswerable.

PER THE CORE-RESEARCH TASK'S EXPLICIT INSTRUCTION: do not run the
router, or any retrieval config, against this question set until the
gold labels have been human-verified via the review sheet. This script
only writes the question file.

Run: python eval/build_heldout_questions.py
"""

import json
import os

HELDOUT_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "heldout_corpus")
CHUNKS_MANIFEST_PATH = os.path.join(HELDOUT_DIR, "chunks_manifest.json")
QUESTIONS_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "heldout_questions.json")


def _resolve_chunk_ids(quotes: list, chunks: list) -> list:
    ids = set()
    for q in quotes:
        hits = [c["chunk_id"] for c in chunks if q.lower() in c["text"].lower()]
        if not hits:
            raise RuntimeError(f"Gold quote matched NO real chunk -- fix it: {q!r}")
        ids.update(hits)
    return sorted(ids)


# =============================================================================
# 30 hand-written questions over 3 held-out papers: Dense Passage Retrieval
# (Karpukhin et al. 2020, doc_id dpr_karpukhin_2020), REALM (Guu et al.
# 2020, doc_id realm_guu_2020), and Lost in the Middle (Liu et al. 2023,
# doc_id lost_in_middle_liu_2023). gold_quotes are copied verbatim from
# the real extracted chunk text (confirmed against eval/heldout_corpus/
# chunks_manifest.json while drafting these).
# =============================================================================
QUESTIONS = [
    # ---------------------------------------------------------------- FACTUAL (11)
    {
        "id": "ho_factual_1", "category": "factual",
        "question": "What two components make up DPR's dual-encoder framework?",
        "reference_answer": "A question encoder and a passage encoder (both BERT-based), which map the question and text passages to d-dimensional vectors.",
        "gold_quotes": ["Our dense passage retriever (DPR) uses a dense encoder"],
        "notes": "Definitional, DPR paper.",
    },
    {
        "id": "ho_factual_2", "category": "factual",
        "question": "By how much does DPR outperform BM25 in Top-5 accuracy on Natural Questions, per the DPR paper's introduction?",
        "reference_answer": "65.2% (DPR) vs. 42.9% (BM25).",
        "gold_quotes": ["65.2% vs. 42.9% in Top-5 accuracy"],
        "notes": "Exact numeric fact from the DPR paper.",
    },
    {
        "id": "ho_factual_3", "category": "factual",
        "question": "What three types of negative passages does DPR consider when training its retriever?",
        "reference_answer": "Random passages, BM25-retrieved passages that don't contain the answer, and gold passages paired with other questions in the training set.",
        "gold_quotes": ["(1) Random: any random passage from the corpus", "(3) Gold: positive passages paired with other questions"],
        "notes": "DPR paper, training section.",
    },
    {
        "id": "ho_factual_4", "category": "factual",
        "question": "How many Wikipedia passages does DPR's experiments index in total, and what is each passage's length?",
        "reference_answer": "21,015,324 passages, each a disjoint text block of 100 words.",
        "gold_quotes": ["split each article into multiple, disjoint text blocks of 100 words as passages", "21,015,324 passages in the end"],
        "notes": "",
    },
    {
        "id": "ho_factual_5", "category": "factual",
        "question": "What FAISS index type does DPR use for its passage retrieval, per its run-time efficiency section?",
        "reference_answer": "The HNSW index type, run on CPU.",
        "gold_quotes": ["we used HNSW index type on CPU"],
        "notes": "",
    },
    {
        "id": "ho_factual_6", "category": "factual",
        "question": "What learning signal does REALM use to train its knowledge retriever, and what does it say is the first time this has been shown?",
        "reference_answer": "Masked language modeling is used as the learning signal, backpropagating through a retrieval step over millions of documents -- REALM says it is the first to show how to pre-train such a knowledge retriever in an unsupervised manner this way.",
        "gold_quotes": ["using masked language model- ing as the learning signal and backpropagating through a retrieval step that considers millions of documents"],
        "notes": "REALM abstract.",
    },
    {
        "id": "ho_factual_7", "category": "factual",
        "question": "What computational technique does REALM use to find the top k candidate documents efficiently?",
        "reference_answer": "Maximum Inner Product Search (MIPS).",
        "gold_quotes": ["selection of the best documents can be formu- lated as Maximum Inner Product Search (MIPS)"],
        "notes": "",
    },
    {
        "id": "ho_factual_8", "category": "factual",
        "question": "What masking strategy does REALM use during pre-training to focus on examples that require world knowledge, and what two tools does it use to identify these spans?",
        "reference_answer": "Salient span masking -- a BERT-based tagger trained on CoNLL-2003 data to identify named entities, and a regular expression to identify dates.",
        "gold_quotes": ["we mask salient spans such as", "We use a BERT-based tagger trained on CoNLL-2003 data", "to identify named entities, and a regular expression to identify dates"],
        "notes": "",
    },
    {
        "id": "ho_factual_9", "category": "factual",
        "question": "By how much does REALM outperform previous Open-QA systems on its three benchmarks, per its abstract?",
        "reference_answer": "By a significant margin, 4-16% absolute accuracy.",
        "gold_quotes": ["we outperform all previous methods by a signiﬁcant margin (4-16% absolute accuracy)"],
        "notes": "",
    },
    {
        "id": "ho_factual_10", "category": "factual",
        "question": "In the multi-document QA task from \"Lost in the Middle,\" what two things do the model inputs consist of?",
        "reference_answer": "A question to answer and k documents (e.g., passages from Wikipedia), exactly one of which contains the answer while the other k-1 are distractor documents.",
        "gold_quotes": ["the model inputs are (i) a question to answer and (ii) k documents"],
        "notes": "",
    },
    {
        "id": "ho_factual_11", "category": "factual",
        "question": "Which retrieval system does \"Lost in the Middle\" use to collect distractor documents for its multi-document QA task?",
        "reference_answer": "Contriever, fine-tuned on MS-MARCO.",
        "gold_quotes": ["we use a retrieval system (Con- triever, fine-tuned on MS-MARCO; Izacard et al., 2021) to retrieve"],
        "notes": "",
    },

    # ------------------------------------------------------------- COMPARATIVE (7)
    {
        "id": "ho_comparative_1", "category": "comparative",
        "question": "How does DPR's paper say its own results compare to REALM's, on the Natural Questions and TriviaQA benchmarks?",
        "reference_answer": "DPR's paper says it manages to outperform both ORQA and the concurrently developed REALM on both NQ and TriviaQA, simply by focusing on learning a strong passage retrieval model using pairs of questions and answers, without REALM's additional pretraining tasks or expensive end-to-end training regime.",
        "gold_quotes": ["DPR manages to out- perform them on both NQ and TriviaQA, simply by focusing on learning a strong passage retrieval model"],
        "notes": "Cross-document: DPR's own framing of itself vs. REALM, within the DPR paper.",
    },
    {
        "id": "ho_comparative_2", "category": "comparative",
        "question": "Compare REALM's own reported NQ accuracy (Wikipedia pretraining variant) in its Table 1 to the NQ accuracy DPR's paper reports for REALM in DPR's Table 4.",
        "reference_answer": "Both papers report the same number for REALM (Wikipedia) on NQ: 39.2.",
        "gold_quotes": ["REALM Wiki (Guu et al., 2020) 39.2", "Ours (X = Wikipedia, Z = Wikipedia) Dense Retr. +Transformer REALM 39.2"],
        "notes": "Cross-document consistency check, same number in two papers' tables.",
    },
    {
        "id": "ho_comparative_3", "category": "comparative",
        "question": "How does REALM's own paper describe the key architectural difference between REALM and ORQA?",
        "reference_answer": "REALM adds a novel language model pre-training step and backpropagates into the MIPS index, whereas ORQA uses a fixed index.",
        "gold_quotes": ["REALM adds a novel language model pre-training step, and backpropagates into the MIPS index, rather than using a ﬁxed index"],
        "notes": "",
    },
    {
        "id": "ho_comparative_4", "category": "comparative",
        "question": "How does \"Lost in the Middle\"'s open-domain QA case study results compare retriever recall saturation to model performance saturation as more documents are retrieved?",
        "reference_answer": "Model performance saturates long before retriever recall saturates -- using 50 retrieved documents instead of 20 only marginally improves performance (~1.5% for GPT-3.5-Turbo and ~1% for claude-1.3), even though recall keeps improving.",
        "gold_quotes": ["model perfor- mance saturates long before retriever recall satu- rates", "using 50 documents instead of 20 retrieved documents only marginally improves performance"],
        "notes": "",
    },
    {
        "id": "ho_comparative_5", "category": "comparative",
        "question": "How does \"Lost in the Middle\" say GPT-3.5-Turbo's performance with relevant information in the middle of its context compares to its closed-book (no documents) performance?",
        "reference_answer": "When relevant information is in the middle of the context, GPT-3.5-Turbo's performance on multi-document QA is actually LOWER than its closed-book performance of 56.1%.",
        "gold_quotes": ["GPT-3.5-Turbo’s performance on the multi- document question task is lower than its perfor- mance when predictingwithout any documents", "56.1%"],
        "notes": "A within-paper comparison, striking enough to double as a comparative question.",
    },
    {
        "id": "ho_comparative_6", "category": "comparative",
        "question": "Both DPR and REALM report BM25 or sparse-retrieval baseline numbers on open-domain QA -- how does REALM's paper characterize approaches that use \"sparse retrieval\" compared to its own method?",
        "reference_answer": "REALM's Table 1 labels methods like the BERT-Baseline as using 'Sparse Retr.' (e.g., TF-IDF/BM25) plus a Transformer reader, and reports REALM's dense-retrieval approach as outperforming all of them, including sparse-retrieval baselines, by a significant margin.",
        "gold_quotes": ["Sparse retrieval denotes methods that use spa rse features such as TF-IDF and BM25", "REALM, outperforms all existi ng systems"],
        "notes": "",
    },
    {
        "id": "ho_comparative_7", "category": "comparative",
        "question": "Compare how DPR and REALM each handle updating their retriever's document encoder during training.",
        "reference_answer": "DPR jointly fine-tunes both the question and passage (document) encoders on question-passage pairs during training. REALM, for fine-tuning, builds the MIPS index once using the pre-trained encoder and does NOT update the document embedding function (Embeddoc) further -- only the query-side encoder (Embedinput) is fine-tuned.",
        "gold_quotes": ["For ﬁne-tuning, we just build the MIPS in- dex once (using the pre-trained θ) for simplicity and do not update Embeddoc"],
        "notes": "",
    },

    # --------------------------------------------------------------- MULTI_HOP (7)
    {
        "id": "ho_multi_hop_1", "category": "multi_hop",
        "question": "DPR names ORQA as a prior method with two specific weaknesses -- what are those two weaknesses, and what pretraining task did ORQA use that DPR's paper says has one of them?",
        "reference_answer": "ORQA's two weaknesses per DPR: (1) its ICT pretraining is computationally intensive and it's unclear regular sentences are good surrogates for questions, and (2) its context encoder is not fine-tuned using question-answer pairs, making its representations potentially suboptimal. The pretraining task is the Inverse Cloze Task (ICT), which DPR says has weakness (1).",
        "gold_quotes": ["it also suffers from two weaknesses", "ICT pretraining is computationally intensive"],
        "notes": "Requires connecting named weaknesses to the specific pretraining task they apply to.",
    },
    {
        "id": "ho_multi_hop_2", "category": "multi_hop",
        "question": "What similarity function does DPR use between question and passage vectors, and what alternative does REALM's retriever use for its relevance score f(x,z)?",
        "reference_answer": "Both use the same thing: the (dot/inner) product of the question and passage/document embedding vectors -- DPR defines sim(q,p) as the dot product, and REALM defines f(x,z) as the inner product of Embedinput(x) and Embeddoc(z).",
        "gold_quotes": ["sim(q,p ) = EQ(q)⊺EP (p)", "f (x, z) = Embedinput(x)⊤ Embeddoc(z)"],
        "notes": "Connects two papers' nearly-identical retrieval scoring functions.",
    },
    {
        "id": "ho_multi_hop_3", "category": "multi_hop",
        "question": "REALM's ablation table shows a \"30x stale MIPS\" condition -- what does REALM's paper say causes the MIPS index to go stale in the first place, and what is its fix?",
        "reference_answer": "The index goes stale because the document embedding function's parameters (theta) are updated by gradient descent after the index was built, making the precomputed Embeddoc(z) values inconsistent with the current model. The fix is to periodically 're-freshen' the index by asynchronously re-embedding and re-indexing all documents every several hundred training steps.",
        "gold_quotes": ["this data structure will no longer be consistent with p(z |x) if the parameters θ of Embeddoc are later updated", "the index by asynchronously re-embedding and re-indexing all documents"],
        "notes": "Connects the named ablation condition to its underlying mechanism.",
    },
    {
        "id": "ho_multi_hop_4", "category": "multi_hop",
        "question": "\"Lost in the Middle\" reports a U-shaped performance curve -- at which two positions in the input context is model performance highest, and what specific bias names does the paper give to each?",
        "reference_answer": "Performance is highest when relevant information occurs at the very beginning of the context (primacy bias) or at the end of the context (recency bias).",
        "gold_quotes": ["models are better at using relevant information that occurs at the very beginning (primacy bias) or end of its input context (recency bias)"],
        "notes": "",
    },
    {
        "id": "ho_multi_hop_5", "category": "multi_hop",
        "question": "What two model architecture types does \"Lost in the Middle\" compare for robustness to the position of relevant information, and which one is described as relatively robust, with what caveat?",
        "reference_answer": "Decoder-only vs. encoder-decoder models. Encoder-decoder models are relatively robust to changes in position, but only when evaluated on sequences within their training-time sequence length -- on longer sequences they also show the U-shaped curve.",
        "gold_quotes": ["the role of model archi- tecture (decoder-only vs. encoder-decoder)", "Encoder-decoder models are relatively robust to changes in the position of relevant informa- tion"],
        "notes": "",
    },
    {
        "id": "ho_multi_hop_6", "category": "multi_hop",
        "question": "DPR's paper reports a qualitative example about \"Thoros of Myr\" -- which retrieval method succeeds on this example, and what general strength of that method does the paper say explains it?",
        "reference_answer": "BM25 succeeds on this example (DPR fails); the paper explains that BM25-style term-matching methods are sensitive to highly selective keywords and phrases, like the salient phrase 'Thoros of Myr', which DPR's dense representations are unable to capture well.",
        "gold_quotes": ["The salient phrase “Thoros of Myr” is critical, and DPR is unable to capture it", "Methods like BM25 are sensitive to highly selective keywords and phrases"],
        "notes": "Connects a specific named example to the paper's general qualitative-analysis claim.",
    },
    {
        "id": "ho_multi_hop_7", "category": "multi_hop",
        "question": "What warm-start technique does REALM use to initialize its retriever's embedding functions, and which prior paper does REALM defer to for the details of that technique?",
        "reference_answer": "The Inverse Cloze Task (ICT), where the model is trained to retrieve the document a sentence came from; REALM defers to Lee et al. (2019) for details.",
        "gold_quotes": ["we warm-start Embedinput and Embeddoc using a simple training objective known as the Inverse Cloze Task (ICT)", "We defer to Lee et al. (2019) for de- tails"],
        "notes": "",
    },

    # ------------------------------------------------------------- UNANSWERABLE (5)
    {
        "id": "ho_unanswerable_1", "category": "unanswerable",
        "question": "What is the exact training cost in GPU-hours for REALM's pre-training run?",
        "reference_answer": None,
        "gold_quotes": [],
        "notes": "REALM reports TPU counts and steps (64 TPUs, 200k steps) but never converts this to GPU-hours -- an in-corpus entity (the pretraining run) with an attribute not stated in the paper.",
    },
    {
        "id": "ho_unanswerable_2", "category": "unanswerable",
        "question": "What accuracy does DPR achieve on the SQuAD v2.0 benchmark?",
        "reference_answer": None,
        "gold_quotes": [],
        "notes": "DPR's paper evaluates on SQuAD v1.1 only, never SQuAD v2.0 -- a real, named but subtly wrong benchmark variant.",
    },
    {
        "id": "ho_unanswerable_3", "category": "unanswerable",
        "question": "According to \"Lost in the Middle,\" how does LLaMA-2 perform on the key-value retrieval task?",
        "reference_answer": None,
        "gold_quotes": [],
        "notes": "The paper evaluates MPT-30B-Instruct, LongChat-13B, GPT-3.5-Turbo, and Claude-1.3 -- LLaMA-2 is never mentioned as one of the evaluated models.",
    },
    {
        "id": "ho_unanswerable_4", "category": "unanswerable",
        "question": "What is ARK's own confidence-scoring formula?",
        "reference_answer": None,
        "gold_quotes": [],
        "notes": "Real ARK content, from neither this held-out corpus nor the original 104-chunk corpus -- same cross-corpus-leakage trap as eval/questions.json's unanswerable_3, repeated here for the held-out set.",
    },
    {
        "id": "ho_unanswerable_5", "category": "unanswerable",
        "question": "What is the current population of Japan?",
        "reference_answer": None,
        "gold_quotes": [],
        "notes": "Unrelated real-world fact, entirely outside the corpus's domain.",
    },
]


def main():
    with open(CHUNKS_MANIFEST_PATH, "r", encoding="utf-8") as f:
        chunks = json.load(f)

    out = []
    for q in QUESTIONS:
        gold_chunk_ids = _resolve_chunk_ids(q["gold_quotes"], chunks) if q["gold_quotes"] else []
        out.append({
            "id": q["id"],
            "category": q["category"],
            "question": q["question"],
            "gold_chunk_ids": gold_chunk_ids,
            "reference_answer": q["reference_answer"],
            "notes": q["notes"],
            "human_verified": False,
        })

    counts = {}
    for q in out:
        counts[q["category"]] = counts.get(q["category"], 0) + 1
    print("Category counts:", counts)
    print("Total questions:", len(out))

    with open(QUESTIONS_PATH, "w", encoding="utf-8") as f:
        json.dump(out, f, indent=2)
    print(f"Wrote {QUESTIONS_PATH}")


if __name__ == "__main__":
    main()
