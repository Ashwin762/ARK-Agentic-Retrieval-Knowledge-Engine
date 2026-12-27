"""
Builds the HELD-OUT evaluation corpus for the frozen router (see
docs/CORE_RESEARCH.md section 2b and the router-frozen-v1 git tag): 3
new arXiv papers, never used anywhere in the original 104-chunk corpus
(eval/corpus/), chunked with the SAME real pipeline the live app uses
for every document a user uploads -- app.doc_mode.load_pdf() +
app.doc_mode.chunk_text(), unmodified, called directly -- so this
corpus is built "the same way" as the original, not a bespoke
eval-only chunker.

Why these 3 papers: all are real, well-known, retrieval-adjacent arXiv
papers, structurally similar to the original 4 (DPR and REALM are
RAG-architecture papers one step removed from the original corpus --
DPR is the retriever Lewis et al. 2020's RAG itself uses, but DPR's own
paper was never included; "Lost in the Middle" is a different kind of
retrieval paper -- about how LLMs use long contexts -- deliberately
picked to NOT be another "how to build a RAG pipeline" paper, so the
held-out question set isn't just more of the same four papers' themes).

Writes:
  eval/heldout_corpus/corpus_manifest.json  -- same schema as
    eval/corpus/corpus_manifest.json (doc_id/filename/title/authors/
    arxiv_id/source_url/venue/sha256/bytes).
  eval/heldout_corpus/chunks_manifest.json  -- same schema as
    eval/corpus/chunks_manifest.json (chunk_id/doc_id/text), chunk_id
    formatted f"{doc_id}#{index}" exactly like the original.

Run: python eval/build_heldout_corpus.py
(The 3 PDFs must already be downloaded into eval/heldout_corpus/ --
see that directory's own files for how they were fetched and verified.)

Per the core-research task's explicit instruction: this script ONLY
builds the corpus. It does not write questions, does not run the
router or any retrieval config against this corpus, and nothing here
touches eval/run_adaptive_router.py (frozen as of git tag
router-frozen-v1). See eval/build_heldout_questions.py for the
candidate questions and eval/build_heldout_review_html.py for the
human review sheet -- both separate, later steps.
"""

import hashlib
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.doc_mode import load_pdf, chunk_text

HELDOUT_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "heldout_corpus")
CORPUS_MANIFEST_PATH = os.path.join(HELDOUT_DIR, "corpus_manifest.json")
CHUNKS_MANIFEST_PATH = os.path.join(HELDOUT_DIR, "chunks_manifest.json")

# Real, publicly verifiable arXiv papers -- none of these (or their
# arxiv_id) appear in eval/corpus/corpus_manifest.json.
DOCUMENTS = [
    {
        "doc_id": "dpr_karpukhin_2020",
        "filename": "dpr_karpukhin_2020.pdf",
        "title": "Dense Passage Retrieval for Open-Domain Question Answering",
        "authors": "Karpukhin et al.",
        "arxiv_id": "2004.04906",
        "source_url": "https://arxiv.org/pdf/2004.04906",
        "venue": "EMNLP 2020",
    },
    {
        "doc_id": "realm_guu_2020",
        "filename": "realm_guu_2020.pdf",
        "title": "REALM: Retrieval-Augmented Language Model Pre-Training",
        "authors": "Guu et al.",
        "arxiv_id": "2002.08909",
        "source_url": "https://arxiv.org/pdf/2002.08909",
        "venue": "ICML 2020",
    },
    {
        "doc_id": "lost_in_middle_liu_2023",
        "filename": "lost_in_middle_liu_2023.pdf",
        "title": "Lost in the Middle: How Language Models Use Long Contexts",
        "authors": "Liu et al.",
        "arxiv_id": "2307.03172",
        "source_url": "https://arxiv.org/pdf/2307.03172",
        "venue": "TACL 2024",
    },
]


def build_corpus_manifest() -> list:
    manifest = []
    for doc in DOCUMENTS:
        path = os.path.join(HELDOUT_DIR, doc["filename"])
        if not os.path.exists(path):
            raise RuntimeError(f"Missing PDF: {path} -- download it first (see this script's module docstring).")
        with open(path, "rb") as f:
            data = f.read()
        entry = dict(doc)
        entry["sha256"] = hashlib.sha256(data).hexdigest()
        entry["bytes"] = len(data)
        manifest.append(entry)
    return manifest


def build_chunks_manifest() -> list:
    chunks_out = []
    for doc in DOCUMENTS:
        path = os.path.join(HELDOUT_DIR, doc["filename"])
        text = load_pdf(path)
        if not text:
            raise RuntimeError(f"app.doc_mode.load_pdf extracted no text from {path}")
        chunks = chunk_text(text)
        for i, chunk in enumerate(chunks):
            chunks_out.append({"chunk_id": f"{doc['doc_id']}#{i}", "doc_id": doc["doc_id"], "text": chunk})
        print(f"{doc['doc_id']}: {len(chunks)} chunks")
    return chunks_out


def main():
    corpus_manifest = {
        "description": (
            "HELD-OUT corpus for the frozen router (router-frozen-v1). 3 arXiv "
            "papers never used in the original eval/corpus/ 104-chunk corpus. "
            "Do not modify these files after question writing starts -- "
            "re-downloading or editing any file here invalidates every gold "
            "label computed against it (same rule as eval/corpus/corpus_manifest.json)."
        ),
        "license_note": "All three are arXiv preprints distributed under the arXiv.org perpetual, non-exclusive license.",
        "documents": build_corpus_manifest(),
    }
    with open(CORPUS_MANIFEST_PATH, "w", encoding="utf-8") as f:
        json.dump(corpus_manifest, f, indent=2)
    print(f"Wrote {CORPUS_MANIFEST_PATH}")

    chunks_manifest = build_chunks_manifest()
    with open(CHUNKS_MANIFEST_PATH, "w", encoding="utf-8") as f:
        json.dump(chunks_manifest, f, indent=2)
    print(f"Wrote {CHUNKS_MANIFEST_PATH} ({len(chunks_manifest)} chunks total)")


if __name__ == "__main__":
    main()
