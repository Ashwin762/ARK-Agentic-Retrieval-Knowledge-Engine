"""
Generates eval/labeling_review.html -- an interactive, clickable version
of eval/labeling_review.md (same content: every question + reference
answer + full gold chunk text), so a human reviewer can tick each
question's verdict in a browser instead of hand-editing markdown.

Self-contained, no server, no network, no build step: questions.json and
chunks_manifest.json's relevant content is embedded directly as a JSON
blob in the page. Verdicts are kept in the browser's localStorage (so
closing and reopening the file keeps progress) AND can be exported to a
small JSON file via the "Export verified labels" button -- that export
is what eval/apply_labeling_review.py reads to actually flip
questions.json's human_verified flags. localStorage alone is NOT the
source of truth (it lives only in one browser profile, per
artifact/browser-storage conventions elsewhere in this repo) -- the
exported JSON file is the real, durable artifact.

Run after build_questions.py (or any time questions.json changes):
    python eval/build_labeling_review_html.py
"""

import html
import json
import os

CORPUS_DIR = os.path.join(os.path.dirname(__file__), "corpus")
QUESTIONS_PATH = os.path.join(os.path.dirname(__file__), "questions.json")
OUT_PATH = os.path.join(os.path.dirname(__file__), "labeling_review.html")

CATEGORY_ORDER = ("factual", "comparative", "multi_hop", "unanswerable")


def _esc(s: str) -> str:
    return html.escape(s or "", quote=True)


def build_review_html(questions_path: str, chunks_manifest_path: str, out_path: str,
                       title: str, storage_key: str) -> None:
    """
    The actual page builder, parameterized so eval/build_heldout_review_html.py
    can reuse it unchanged for the held-out question set instead of
    duplicating this HTML/JS -- same page, different title/storage_key
    (a distinct localStorage key per question set, so reviewing the
    held-out set never collides with or overwrites progress on the
    original eval/questions.json review).
    """
    with open(questions_path, "r", encoding="utf-8") as f:
        questions = json.load(f)
    with open(chunks_manifest_path, "r", encoding="utf-8") as f:
        chunks = {c["chunk_id"]: c["text"] for c in json.load(f)}

    # Embed exactly what the page needs, nothing more (no full corpus dump).
    review_data = []
    for q in questions:
        review_data.append({
            "id": q["id"],
            "category": q["category"],
            "question": q["question"],
            "reference_answer": q["reference_answer"],
            "notes": q["notes"],
            "gold_chunk_ids": q["gold_chunk_ids"],
            "gold_chunks": [{"id": cid, "text": chunks.get(cid, "(MISSING)")} for cid in q["gold_chunk_ids"]],
            "human_verified": q["human_verified"],
        })

    by_category = {}
    for q in review_data:
        by_category.setdefault(q["category"], []).append(q)

    sections = []
    for category in CATEGORY_ORDER:
        items = by_category.get(category, [])
        if not items:
            continue
        sections.append(f'<h2>{_esc(category)} ({len(items)})</h2>')
        for q in items:
            ref = q["reference_answer"] or "(none -- unanswerable from this corpus)"
            notes = q["notes"] or "(none)"
            chunks_html = ""
            if q["gold_chunks"]:
                for c in q["gold_chunks"]:
                    chunks_html += (
                        f'<div class="chunk"><div class="chunk-id">{_esc(c["id"])}</div>'
                        f'<div class="chunk-text">{_esc(c["text"])}</div></div>'
                    )
            else:
                chunks_html = '<div class="chunk-none">No gold chunks (unanswerable from this corpus by design).</div>'

            sections.append(f"""
<div class="card" data-qid="{_esc(q['id'])}">
  <div class="card-header">
    <span class="qid">{_esc(q['id'])}</span>
    <span class="verified-badge" data-badge></span>
  </div>
  <div class="question">{_esc(q['question'])}</div>
  <div class="field"><span class="label">Reference answer:</span> {_esc(ref)}</div>
  <div class="field"><span class="label">Notes:</span> {_esc(notes)}</div>
  {chunks_html}
  <div class="verdict-row">
    <label><input type="radio" name="verdict-{_esc(q['id'])}" value="correct"> Correct</label>
    <label><input type="radio" name="verdict-{_esc(q['id'])}" value="needs_fix"> Needs fix</label>
    <input type="text" class="fix-note" placeholder="what's wrong (only if 'needs fix')">
  </div>
</div>
""")

    page = f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>ARK Benchmark -- Labeling Review</title>
<style>
  :root {{
    --navy: #0d1426; --navy2: #141d36; --cyan: #56e3ff; --text: #e8edf7; --muted: #9aa7c7;
    --green: #4ade80; --amber: #fbbf24; --border: #28335a;
  }}
  body {{ margin:0; background:var(--navy); color:var(--text); font-family: Segoe UI, -apple-system, sans-serif; }}
  header {{ position: sticky; top:0; background:var(--navy); border-bottom:1px solid var(--border); padding:16px 24px; z-index:10; }}
  h1 {{ margin:0 0 4px 0; font-size:20px; color:var(--cyan); }}
  .sub {{ color:var(--muted); font-size:13px; }}
  .toolbar {{ margin-top:10px; display:flex; gap:10px; align-items:center; flex-wrap:wrap; }}
  button {{ background:var(--navy2); color:var(--text); border:1px solid var(--border); border-radius:6px; padding:7px 14px; cursor:pointer; font-size:13px; }}
  button:hover {{ border-color:var(--cyan); }}
  button.primary {{ background:var(--cyan); color:#05101f; border-color:var(--cyan); font-weight:600; }}
  #progress {{ font-size:13px; color:var(--muted); }}
  main {{ max-width: 900px; margin: 0 auto; padding: 16px 24px 80px; }}
  h2 {{ color:var(--cyan); font-size:15px; text-transform:capitalize; margin-top:32px; }}
  .card {{ background:var(--navy2); border:1px solid var(--border); border-radius:10px; padding:16px; margin-bottom:14px; }}
  .card.verified-correct {{ border-color: var(--green); }}
  .card.verified-needs_fix {{ border-color: var(--amber); }}
  .card-header {{ display:flex; justify-content:space-between; align-items:center; margin-bottom:8px; }}
  .qid {{ font-family: Consolas, monospace; font-size:12px; color:var(--muted); }}
  .verified-badge {{ font-size:11px; padding:2px 8px; border-radius:10px; }}
  .question {{ font-size:15px; font-weight:600; margin-bottom:8px; }}
  .field {{ font-size:13px; margin-bottom:6px; color:var(--text); }}
  .label {{ color:var(--muted); }}
  .chunk {{ background:#0a0f20; border:1px solid var(--border); border-radius:6px; padding:8px 10px; margin:8px 0; font-size:12px; }}
  .chunk-id {{ color:var(--cyan); font-family: Consolas, monospace; margin-bottom:4px; }}
  .chunk-text {{ color:var(--muted); white-space:pre-wrap; max-height:140px; overflow-y:auto; }}
  .chunk-none {{ color:var(--muted); font-size:12px; font-style:italic; margin:8px 0; }}
  .verdict-row {{ display:flex; gap:16px; align-items:center; margin-top:10px; padding-top:10px; border-top:1px solid var(--border); font-size:13px; flex-wrap:wrap; }}
  .fix-note {{ flex:1; min-width:200px; background:#0a0f20; border:1px solid var(--border); color:var(--text); border-radius:5px; padding:5px 8px; font-size:12px; }}
  input[type=radio] {{ accent-color: var(--cyan); }}
</style>
</head>
<body>
<header>
  <h1>{_esc(title)}</h1>
  <div class="sub">Tick each question's verdict, then click "Export verified labels" and feed that file to
    <code>eval/apply_labeling_review.py</code> to flip the question file's <code>human_verified</code> flags.
    Progress is saved in this browser (localStorage) as you go -- export when you're done, or at any checkpoint.</div>
  <div class="toolbar">
    <button class="primary" id="exportBtn">Export verified labels</button>
    <button id="clearBtn">Clear all ticks</button>
    <span id="progress"></span>
  </div>
</header>
<main>
{"".join(sections)}
</main>
<script>
const STORAGE_KEY = {json.dumps(storage_key)};

function loadState() {{
  try {{
    return JSON.parse(localStorage.getItem(STORAGE_KEY) || "{{}}");
  }} catch (e) {{ return {{}}; }}
}}
function saveState(state) {{
  try {{ localStorage.setItem(STORAGE_KEY, JSON.stringify(state)); }} catch (e) {{}}
}}

let state = loadState();

function updateProgress() {{
  const total = document.querySelectorAll(".card").length;
  const done = Object.keys(state).length;
  document.getElementById("progress").textContent = done + " / " + total + " reviewed";
}}

function applyCardVisual(card, qid) {{
  const entry = state[qid];
  card.classList.remove("verified-correct", "verified-needs_fix");
  const badge = card.querySelector("[data-badge]");
  if (entry && entry.verdict === "correct") {{
    card.classList.add("verified-correct");
    badge.textContent = "correct";
    badge.style.color = "#4ade80";
  }} else if (entry && entry.verdict === "needs_fix") {{
    card.classList.add("verified-needs_fix");
    badge.textContent = "needs fix";
    badge.style.color = "#fbbf24";
  }} else {{
    badge.textContent = "";
  }}
}}

document.querySelectorAll(".card").forEach((card) => {{
  const qid = card.dataset.qid;
  const entry = state[qid];
  const noteInput = card.querySelector(".fix-note");
  if (entry) {{
    const radio = card.querySelector(`input[value="${{entry.verdict}}"]`);
    if (radio) radio.checked = true;
    if (entry.note) noteInput.value = entry.note;
  }}
  applyCardVisual(card, qid);

  card.querySelectorAll('input[type=radio]').forEach((radio) => {{
    radio.addEventListener("change", () => {{
      state[qid] = {{ verdict: radio.value, note: noteInput.value }};
      saveState(state);
      applyCardVisual(card, qid);
      updateProgress();
    }});
  }});
  noteInput.addEventListener("input", () => {{
    if (state[qid]) {{
      state[qid].note = noteInput.value;
      saveState(state);
    }}
  }});
}});

updateProgress();

document.getElementById("clearBtn").addEventListener("click", () => {{
  if (!confirm("Clear all ticks in this browser? (Does not affect any already-exported file.)")) return;
  state = {{}};
  saveState(state);
  location.reload();
}});

document.getElementById("exportBtn").addEventListener("click", () => {{
  const out = {{ generated_at: new Date().toISOString(), verdicts: state }};
  const blob = new Blob([JSON.stringify(out, null, 2)], {{ type: "application/json" }});
  const a = document.createElement("a");
  a.href = URL.createObjectURL(blob);
  a.download = "labeling_review_export.json";
  a.click();
}});
</script>
</body>
</html>
"""

    with open(out_path, "w", encoding="utf-8") as f:
        f.write(page)
    print(f"Wrote {out_path} ({len(questions)} questions)")


def main():
    build_review_html(
        questions_path=QUESTIONS_PATH,
        chunks_manifest_path=os.path.join(CORPUS_DIR, "chunks_manifest.json"),
        out_path=OUT_PATH,
        title="ARK Retrieval Benchmark -- Labeling Review",
        storage_key="ark_labeling_review_v1",
    )


if __name__ == "__main__":
    main()
