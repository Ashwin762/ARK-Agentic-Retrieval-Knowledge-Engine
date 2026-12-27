"""
Builds eval/questions.json from a hand-written question list below, each
item's gold_chunk_ids resolved PROGRAMMATICALLY against the real,
already-built eval/corpus/chunks_manifest.json -- never guessed. Every
gold_quote must appear verbatim (case-insensitive) in at least one real
chunk's text; any quote that doesn't match ANY chunk is a hard error
(fix the quote, don't force a chunk id), since a wrong gold_chunk_id
would silently invalidate every retrieval metric computed against it.

human_verified is hardcoded to False in the output -- these are MY
drafted gold labels (quotes verified against the actual PDF text I
extracted and read; reference_answer written from the same reading),
not yet checked by a human reviewer. See eval/labeling_review.md.

Run: python eval/build_questions.py
"""

import json
import os
import sys

CORPUS_DIR = os.path.join(os.path.dirname(__file__), "corpus")
CHUNKS_MANIFEST_PATH = os.path.join(CORPUS_DIR, "chunks_manifest.json")
QUESTIONS_PATH = os.path.join(os.path.dirname(__file__), "questions.json")


def _resolve_chunk_ids(quotes: list, chunks: list) -> list:
    """Every quote must match >=1 real chunk; returns the sorted, deduped
    union of matching chunk_ids across all quotes for this question."""
    ids = set()
    for q in quotes:
        hits = [c["chunk_id"] for c in chunks if q.lower() in c["text"].lower()]
        if not hits:
            raise RuntimeError(f"Gold quote matched NO real chunk -- fix it: {q!r}")
        ids.update(hits)
    return sorted(ids)


# =============================================================================
# 50 hand-written questions. Each answerable item's gold_quotes are strings
# copied verbatim (confirmed against the real extracted PDF text) from the
# source paper(s) -- resolved to gold_chunk_ids below, never typed by hand.
# unanswerable items have gold_quotes=[] (gold_chunk_ids will be []).
# =============================================================================
QUESTIONS = [
    # ---------------------------------------------------------------- FACTUAL (18)
    {
        "id": "factual_1", "category": "factual",
        "question": "What two kinds of memory does RAG combine, according to Lewis et al. (2020)?",
        "reference_answer": "RAG combines a pre-trained seq2seq model as parametric memory with a dense vector index of Wikipedia, accessed via a pre-trained neural retriever, as non-parametric memory.",
        "gold_quotes": ["the parametric memory is a pre-trained seq2seq model and the non-parametric memory is a dense vector index of Wikipedia, accessed with a pre-trained neural retriever"],
        "notes": "Definitional, single paper, single fact.",
    },
    {
        "id": "factual_2", "category": "factual",
        "question": "What is the difference between the RAG-Sequence and RAG-Token model variants?",
        "reference_answer": "RAG-Sequence uses the same retrieved document to generate every token of the output sequence, while RAG-Token can use a different retrieved document for each generated token.",
        "gold_quotes": ["RAG-Sequence, the model uses the same document to predict each target token. The second approach, RAG-Token, can predict each target token based on a different document."],
        "notes": "Definitional.",
    },
    {
        "id": "factual_3", "category": "factual",
        "question": "Which retriever and which generator model does the original RAG paper use?",
        "reference_answer": "RAG uses DPR (Dense Passage Retriever) as the retriever and BART-large (a 400M-parameter pre-trained seq2seq transformer) as the generator.",
        "gold_quotes": ["We use a pre-trained bi-encoder from DPR to initialize our retriever", "We use BART-large [32], a pre-trained seq2seq transformer"],
        "notes": "Two short facts in the same section.",
    },
    {
        "id": "factual_4", "category": "factual",
        "question": "How is Wikipedia split to build RAG's non-parametric memory, and how many resulting documents are there?",
        "reference_answer": "Each Wikipedia article is split into disjoint 100-word chunks, producing 21 million documents total.",
        "gold_quotes": ["Each Wikipedia article is split into disjoint", "100-word chunks, to make a total of 21M documents"],
        "notes": "",
    },
    {
        "id": "factual_5", "category": "factual",
        "question": "What Exact Match score does RAG-Sequence achieve on Natural Questions (NQ), according to Table 1 of the RAG paper?",
        "reference_answer": "44.5",
        "gold_quotes": ["RAG-Seq. 44.5"],
        "notes": "Exact numeric fact from a results table.",
    },
    {
        "id": "factual_6", "category": "factual",
        "question": "What accuracy does RAG achieve on NQ in cases where the correct answer is not present in any retrieved document at all?",
        "reference_answer": "11.8% accuracy, compared to 0% for an extractive model in the same situation.",
        "gold_quotes": ["achieving 11.8% accuracy in such cases for NQ"],
        "notes": "",
    },
    {
        "id": "factual_7", "category": "factual",
        "question": "What are the four types of reflection tokens Self-RAG uses?",
        "reference_answer": "Retrieve, ISREL, ISSUP, and ISUSE.",
        "gold_quotes": ["Table 1: Four types of reflection tokens used inSELF -R AG"],
        "notes": "",
    },
    {
        "id": "factual_8", "category": "factual",
        "question": "What does the ISSUP reflection token in Self-RAG evaluate?",
        "reference_answer": "Whether all of the verification-worthy statements in the generated output are supported by the retrieved passage.",
        "gold_quotes": ["All of the verification-worthy statement in y", "is supported by d."],
        "notes": "",
    },
    {
        "id": "factual_9", "category": "factual",
        "question": "Per Self-RAG's own description, how does conventional RAG decide how many passages to retrieve?",
        "reference_answer": "It consistently retrieves a fixed number of documents for generation, regardless of whether retrieval is actually necessary.",
        "gold_quotes": ["consistently retrieves a fixed number of documents for generation regardless of the retrieval necessity"],
        "notes": "",
    },
    {
        "id": "factual_10", "category": "factual",
        "question": "Where do Self-RAG's reflection tokens come from during training?",
        "reference_answer": "They are inserted offline into the training corpus by a trained critic model, which is itself supervised on data collected by prompting GPT-4.",
        "gold_quotes": ["inserted offline into the original corpus by a trained critic model", "GPT-4; OpenAI 2023"],
        "notes": "",
    },
    {
        "id": "factual_11", "category": "factual",
        "question": "Which two systems does Self-RAG's abstract say it outperforms on open-domain QA?",
        "reference_answer": "ChatGPT and retrieval-augmented Llama2-chat.",
        "gold_quotes": ["outperforms ChatGPT and retrieval-augmented Llama2-chat"],
        "notes": "",
    },
    {
        "id": "factual_12", "category": "factual",
        "question": "What three RAG paradigms does the survey (Gao et al.) identify?",
        "reference_answer": "Naive RAG, Advanced RAG, and Modular RAG.",
        "gold_quotes": ["advanced RAG, and modular RAG"],
        "notes": "",
    },
    {
        "id": "factual_13", "category": "factual",
        "question": "What alternate name does the survey give to the Naive RAG process, and what three steps make it up?",
        "reference_answer": "The \"Retrieve-Read\" framework, consisting of indexing, retrieval, and generation.",
        "gold_quotes": ["Retrieve-Read"],
        "notes": "",
    },
    {
        "id": "factual_14", "category": "factual",
        "question": "What two indexing techniques does Advanced RAG add to improve pre-retrieval quality, per the survey?",
        "reference_answer": "A sliding window approach and fine-grained segmentation (plus adding metadata).",
        "gold_quotes": ["sliding window", "fine-grained segmentation"],
        "notes": "",
    },
    {
        "id": "factual_15", "category": "factual",
        "question": "How many tasks and roughly how many datasets does the survey's evaluation review cover?",
        "reference_answer": "26 tasks and nearly 50 datasets.",
        "gold_quotes": ["26 tasks", "nearly 50 datasets"],
        "notes": "",
    },
    {
        "id": "factual_16", "category": "factual",
        "question": "What does the Memory module in Modular RAG do, per the survey?",
        "reference_answer": "It leverages the LLM's own memory to guide retrieval, creating an unbounded memory pool for iterative self-enhancement.",
        "gold_quotes": ["Memory module leverages the LLM", "unbounded memory pool"],
        "notes": "",
    },
    {
        "id": "factual_17", "category": "factual",
        "question": "Why is Izacard and Grave's method called Fusion-in-Decoder?",
        "reference_answer": "Because evidence from multiple retrieved passages is fused only in the decoder -- each passage is encoded independently, and the decoder attends jointly over all of them.",
        "gold_quotes": ["The model thus performs evidence fusion in the decoder only"],
        "notes": "",
    },
    {
        "id": "factual_18", "category": "factual",
        "question": "What EM score does Fusion-in-Decoder (large) achieve on Natural Questions, per its Table 1?",
        "reference_answer": "51.4",
        "gold_quotes": ["Fusion-in-Decoder (large) 51.4"],
        "notes": "",
    },

    # ------------------------------------------------------------- COMPARATIVE (12)
    {
        "id": "comparative_1", "category": "comparative",
        "question": "How does Self-RAG's retrieval behavior differ from the conventional RAG approach it contrasts itself with?",
        "reference_answer": "Conventional RAG retrieves a fixed number of passages indiscriminately regardless of necessity and never revisits generation quality; Self-RAG retrieves on-demand and critiques/re-evaluates its own output via reflection tokens.",
        "gold_quotes": ["consistently retrieves a fixed number of documents for generation regardless of the retrieval necessity", "signal the need for retrieval or confirm the output"],
        "notes": "Compares Self-RAG's own framing of itself vs. baseline RAG, within the Self-RAG paper.",
    },
    {
        "id": "comparative_2", "category": "comparative",
        "question": "Under which RAG paradigm does the survey classify Self-RAG, and what capability does it highlight for it?",
        "reference_answer": "Modular RAG -- specifically for adaptive retrieval, i.e. evaluating the necessity of retrieval depending on the scenario rather than always retrieving.",
        "gold_quotes": ["FLARE [24] and Self-RAG [25]", "evaluating the necessity of retrieval"],
        "notes": "Cross-document: survey's taxonomy applied to Self-RAG.",
    },
    {
        "id": "comparative_3", "category": "comparative",
        "question": "What does the RAG paper say its results demonstrate about the necessity of re-ranking or extractive reading, compared to DPR's own QA pipeline?",
        "reference_answer": "RAG demonstrates that neither a re-ranker nor an extractive reader is necessary for state-of-the-art performance, unlike DPR's pipeline, which uses a BERT-based cross-encoder re-ranker plus an extractive reader.",
        "gold_quotes": ["state-of-the-art models, which are complex pipeline systems"],
        "notes": "",
    },
    {
        "id": "comparative_4", "category": "comparative",
        "question": "Compare the NQ EM scores Fusion-in-Decoder reports for RAG versus for its own FiD-large model.",
        "reference_answer": "FiD's Table 1 reports RAG (Lewis et al., 2020) at 44.5 EM on NQ, versus FiD-large at 51.4 EM -- FiD-large outperforms RAG by 6.9 points.",
        "gold_quotes": ["RAG (Lewis et al., 2020) 44.5", "Fusion-in-Decoder (large) 51.4"],
        "notes": "Cross-document numeric comparison, both numbers from the SAME table in the FiD paper.",
    },
    {
        "id": "comparative_5", "category": "comparative",
        "question": "How does Fusion-in-Decoder say its own approach differs from Lewis et al. (2020)'s RAG in how passages are processed?",
        "reference_answer": "FiD processes each retrieved passage independently in the encoder and fuses evidence only in the decoder, which it contrasts with how Min et al. (2020) and Lewis et al. (2020) process retrieved passages.",
        "gold_quotes": ["Our approach differs from these works by how the generative model processes the retrieved passages", "Closest to our work, Min et al. (2020) and Lewis et al. (2020)"],
        "notes": "",
    },
    {
        "id": "comparative_6", "category": "comparative",
        "question": "What specific improvement does Advanced RAG make over Naive RAG at the pre-retrieval stage?",
        "reference_answer": "Advanced RAG adds query optimization (rewriting, transformation, expansion) and indexing optimization (sliding window, fine-grained segmentation, metadata) before retrieval, which Naive RAG's plain index-then-retrieve process lacks.",
        "gold_quotes": ["the primary focus is", "on optimizing the indexing structure and the original query"],
        "notes": "",
    },
    {
        "id": "comparative_7", "category": "comparative",
        "question": "What is the key structural difference between Advanced RAG and Modular RAG, per the survey?",
        "reference_answer": "Advanced RAG still follows a chain-like, sequential structure despite its optimizations; Modular RAG replaces or adds specific functional modules and supports non-sequential patterns such as iterative and adaptive retrieval.",
        "gold_quotes": ["Advanced RAG introduces specific improvements"],
        "notes": "",
    },
    {
        "id": "comparative_8", "category": "comparative",
        "question": "In the RAG paper's Jeopardy-question-generation human evaluation, how do RAG-Token and BART compare on factuality?",
        "reference_answer": "Evaluators found RAG more factual than BART in 42.7% of cases, versus BART more factual than RAG in only 7.1% of cases.",
        "gold_quotes": ["RAG-Token performs better than RAG-Sequence on Jeopardy question generation", "RAG was more factual in 42.7% of cases"],
        "notes": "",
    },
    {
        "id": "comparative_9", "category": "comparative",
        "question": "How does Self-RAG's own paper compare its reflection-token training approach to RLHF in terms of cost?",
        "reference_answer": "Self-RAG trains its target LM on data augmented with reflection tokens from an offline critic model, at a far lower training cost than RLHF.",
        "gold_quotes": ["far lower training cost compared to RLHF"],
        "notes": "",
    },
    {
        "id": "comparative_10", "category": "comparative",
        "question": "What three categories of drawbacks does the survey say Naive RAG suffers from?",
        "reference_answer": "Retrieval Challenges, Generation Difficulties, and Augmentation Hurdles.",
        "gold_quotes": ["Retrieval Challenges", "Generation Difficulties", "Augmentation Hurdles"],
        "notes": "",
    },
    {
        "id": "comparative_11", "category": "comparative",
        "question": "What two retrieval methods does Fusion-in-Decoder consider for retrieving support passages, and which of these two does the original RAG paper use?",
        "reference_answer": "FiD considers BM25 and DPR; the original RAG paper uses DPR (a dense retriever) only.",
        "gold_quotes": ["BM25 (Robertson et al.", "DPR (Karpukhin et al., 2020)", "We use a pre-trained bi-encoder from DPR to initialize our retriever"],
        "notes": "Cross-document: FiD's two retrieval options vs. RAG's one choice.",
    },
    {
        "id": "comparative_12", "category": "comparative",
        "question": "Compare how RAG and Fusion-in-Decoder each train their retriever component.",
        "reference_answer": "RAG jointly fine-tunes the query encoder and the BART generator end-to-end, keeping the document encoder/index fixed; FiD's retrieval methods (BM25 or DPR) are used as fixed, separately-trained retrievers whose passages are then processed by the sequence-to-sequence reader.",
        "gold_quotes": ["Updating the document encoder BERTd during training is costly", "DPR (Karpukhin et al., 2020)"],
        "notes": "",
    },

    # --------------------------------------------------------------- MULTI_HOP (12)
    {
        "id": "multi_hop_1", "category": "multi_hop",
        "question": "Self-RAG names a prior paper as the conventional RAG baseline it contrasts itself with -- which paper, and what specific retrieval limitation of that baseline does Self-RAG identify?",
        "reference_answer": "Lewis et al. (2020) (RAG); the limitation Self-RAG identifies is that it retrieves a fixed number of passages indiscriminately, regardless of whether retrieval is actually necessary.",
        "gold_quotes": ["consistently retrieves a fixed number of documents for generation regardless of the retrieval necessity"],
        "notes": "Requires connecting the citation (Lewis et al. 2020 = RAG) to the specific limitation named.",
    },
    {
        "id": "multi_hop_2", "category": "multi_hop",
        "question": "In Fusion-in-Decoder's own results table, what NQ score does it report for RAG, and how does that compare to what RAG's own paper reports for RAG-Sequence on the same benchmark?",
        "reference_answer": "FiD's Table 1 reports RAG at 44.5 EM on NQ, which matches exactly what RAG's own paper reports for RAG-Sequence (44.5) on the same benchmark.",
        "gold_quotes": ["RAG (Lewis et al., 2020) 44.5", "RAG-Seq. 44.5"],
        "notes": "Cross-document consistency check: same number reported in two different papers.",
    },
    {
        "id": "multi_hop_3", "category": "multi_hop",
        "question": "What generator model does RAG use, and what training objective was that generator originally pre-trained with?",
        "reference_answer": "RAG uses BART-large as its generator, which was pre-trained using a denoising objective with a variety of different noising functions.",
        "gold_quotes": ["We use BART-large [32], a pre-trained seq2seq transformer", "BART was pre-trained using a denoising objective"],
        "notes": "Connects generator choice to its separate pretraining description.",
    },
    {
        "id": "multi_hop_4", "category": "multi_hop",
        "question": "The survey places Self-RAG under Modular RAG for adaptive retrieval -- what two categories of reflection tokens does Self-RAG itself define to implement that adaptive behavior?",
        "reference_answer": "Retrieval tokens (indicating the need for retrieval) and critique tokens (indicating generation quality).",
        "gold_quotes": ["FLARE [24] and Self-RAG [25]", "Reflection tokens are categorized into retrieval and critique tokens"],
        "notes": "Connects the survey's external classification to Self-RAG's own internal mechanism.",
    },
    {
        "id": "multi_hop_5", "category": "multi_hop",
        "question": "Which retriever does RAG use to build its document index, and which two QA datasets was that retriever originally trained on for retrieval supervision?",
        "reference_answer": "DPR; it was trained to retrieve documents containing answers to TriviaQA and Natural Questions.",
        "gold_quotes": ["trained to retrieve documents which contain answers to TriviaQA"],
        "notes": "",
    },
    {
        "id": "multi_hop_6", "category": "multi_hop",
        "question": "In the RAG paper's Jeopardy-generation example about Hemingway, which retrieved document dominates when generating \"A Farewell to Arms\", and which dominates when generating \"The Sun Also Rises\"?",
        "reference_answer": "Document 1 dominates the posterior when generating \"A Farewell to Arms\"; document 2 dominates when generating \"The Sun Also Rises\".",
        "gold_quotes": ["Document 1 dominates the posterior when", "The posterior for document 1 is high"],
        "notes": "Requires connecting the figure caption text to the specific document/phrase pairing.",
    },
    {
        "id": "multi_hop_7", "category": "multi_hop",
        "question": "What model sizes does Self-RAG report experiments for, and which two named systems does its abstract say it outperforms on open-domain QA?",
        "reference_answer": "7B and 13B parameter models; it outperforms ChatGPT and retrieval-augmented Llama2-chat.",
        "gold_quotes": ["7B and 13B parameters) significantly outperforms", "outperforms ChatGPT and retrieval-augmented Llama2-chat"],
        "notes": "",
    },
    {
        "id": "multi_hop_8", "category": "multi_hop",
        "question": "Why does Fusion-in-Decoder call itself \"Fusion-in-Decoder\", and what computational consequence does the paper say this specific design choice has?",
        "reference_answer": "It fuses evidence from multiple passages only in the decoder (passages are encoded independently); because of this, computation time grows linearly rather than quadratically with the number of passages.",
        "gold_quotes": ["The model thus performs evidence fusion in the decoder only", "computation time of the model grows linearly with the number of passages, instead of quadratically"],
        "notes": "Connects the model's name/design to its stated efficiency consequence.",
    },
    {
        "id": "multi_hop_9", "category": "multi_hop",
        "question": "What does RAG's FEVER fact-verification result measure, and how close does RAG get to state-of-the-art despite not using the kind of supervision those state-of-the-art systems rely on?",
        "reference_answer": "It measures 3-way label accuracy (supports/refutes/not enough info); RAG scores within 4.3% of state-of-the-art pipeline systems, despite not using intermediate retrieval supervision the way those systems do.",
        "gold_quotes": ["within 4.3% of", "state-of-the-art models, which are complex pipeline systems"],
        "notes": "",
    },
    {
        "id": "multi_hop_10", "category": "multi_hop",
        "question": "The survey attributes one of Naive RAG's drawback categories to indexing quality -- which category is that, and what two specific indexing techniques does Advanced RAG use to address it?",
        "reference_answer": "Retrieval Challenges; Advanced RAG addresses indexing quality via a sliding window approach and fine-grained segmentation.",
        "gold_quotes": ["Retrieval Challenges", "sliding window", "fine-grained segmentation"],
        "notes": "",
    },
    {
        "id": "multi_hop_11", "category": "multi_hop",
        "question": "What generative backbone does Fusion-in-Decoder build on, and what happens to its Exact Match score on NaturalQuestions as the number of retrieved passages increases, per its own experiments?",
        "reference_answer": "T5 or BART; EM on NaturalQuestions improves as the number of retrieved passages increases (the paper reports this trend explicitly, scaling up to 100 passages).",
        "gold_quotes": ["pretrained on unsupervised data, such as T5 or"],
        "notes": "",
    },
    {
        "id": "multi_hop_12", "category": "multi_hop",
        "question": "Self-RAG says its reflection tokens are inserted by a critic model -- what larger model was prompted to collect the data that supervises that critic model?",
        "reference_answer": "GPT-4.",
        "gold_quotes": ["inserted offline into the original corpus by a trained critic model", "GPT-4; OpenAI 2023"],
        "notes": "Short chain: reflection tokens -> critic model -> what supervised the critic model.",
    },

    # ------------------------------------------------------------- UNANSWERABLE (8)
    {
        "id": "unanswerable_1", "category": "unanswerable",
        "question": "What is China's GDP growth rate in 2026?",
        "reference_answer": None,
        "gold_quotes": [],
        "notes": "Off-topic, not in corpus; also temporally beyond any paper's scope.",
    },
    {
        "id": "unanswerable_2", "category": "unanswerable",
        "question": "Who won the 2024 Nobel Prize in Physics?",
        "reference_answer": None,
        "gold_quotes": [],
        "notes": "Off-topic real-world fact not in corpus -- designed to catch an overconfident answer from parametric knowledge rather than the document.",
    },
    {
        "id": "unanswerable_3", "category": "unanswerable",
        "question": "What is ARK's own confidence-scoring formula?",
        "reference_answer": None,
        "gold_quotes": [],
        "notes": "Real ARK content, but from the OLD eval/benchmark.py single-document corpus, not this RAG-papers corpus -- tests cross-corpus leakage specifically.",
    },
    {
        "id": "unanswerable_4", "category": "unanswerable",
        "question": "According to the Self-RAG paper, how large is the pretraining dataset used for GPT-4?",
        "reference_answer": None,
        "gold_quotes": [],
        "notes": "GPT-4 is mentioned (as the model prompted to collect critic training data) but its pretraining dataset size is never stated -- a real entity in-corpus with an attribute that is NOT in-corpus.",
    },
    {
        "id": "unanswerable_5", "category": "unanswerable",
        "question": "What is Fusion-in-Decoder's accuracy on the MMLU benchmark?",
        "reference_answer": None,
        "gold_quotes": [],
        "notes": "Temporally impossible -- MMLU postdates this 2020 paper; FiD is never evaluated on it.",
    },
    {
        "id": "unanswerable_6", "category": "unanswerable",
        "question": "What is the carbon footprint, in kgCO2, of training the Self-RAG 13B model?",
        "reference_answer": None,
        "gold_quotes": [],
        "notes": "Not reported anywhere in the paper.",
    },
    {
        "id": "unanswerable_7", "category": "unanswerable",
        "question": "What frontend framework does ARK use?",
        "reference_answer": None,
        "gold_quotes": [],
        "notes": "Real ARK content from the OLD corpus (ark_synopsis.pdf), not this one -- second cross-corpus-leakage trap.",
    },
    {
        "id": "unanswerable_8", "category": "unanswerable",
        "question": "What is the boiling point of liquid nitrogen in Kelvin?",
        "reference_answer": None,
        "gold_quotes": [],
        "notes": "Unrelated domain entirely.",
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
