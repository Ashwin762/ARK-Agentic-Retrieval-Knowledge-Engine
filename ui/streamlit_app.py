import streamlit as st
import sys, os, asyncio, shutil, time
sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.chat      import chat, clear_history
from app.doc_mode  import process_document, ask_document, get_document_graph
from app.web_mode  import ask_web
from app.analytics import log_query, get_analytics, reset_analytics
from app.knowledge_graph import get_graph_stats, render_graph_png, get_citation_stats, MAX_CHUNKS_FOR_GRAPH
from app.mcp_client import run_filesystem_demo, SANDBOX_DIR
from app.code_analysis import run_codebase_analysis
from app.image_mode import describe_image
from app.audio_mode import transcribe_audio, ask_about_audio
from app.supervisor import run_supervisor_task, SUPERVISOR_WORKDIR
from app.orchestrator import route_and_execute, HISTORY_MESSAGE_CAP
from app.memory_store import (
    save_session_history, load_session_history,
    extract_semantic_facts, save_semantic_facts,
    load_semantic_facts, clear_semantic_facts,
)
from app.trace_store import save_trace, list_traces, load_trace, new_trace_id
from app.source_explorer import get_document_chunks, get_chunk_full_text, get_entities_for_chunk

MAX_FACTS_IN_ROUTING_CONTEXT = 3  # leaves room for real recent turns within orchestrator's HISTORY_MESSAGE_CAP

# ── Page config ──────────────────────────────────────────────────────
st.set_page_config(
    page_title="ARK — Agentic Retrieval & Knowledge Engine",
    page_icon="🧠",
    layout="wide"
)

# ── CSS ──────────────────────────────────────────────────────────────
st.markdown("""
<style>
[data-testid="stAppViewContainer"] { background:#0D1B2A; }
[data-testid="stSidebar"]          { background:#0A1628; }

.ark-header {
    background:linear-gradient(135deg,#0D1B2A,#1B4F72);
    padding:24px; border-radius:12px;
    border:1px solid #2E86C1;
    text-align:center; margin-bottom:20px;
}
.ark-header h1 { color:#2E86C1; font-size:2.8em; margin:0; letter-spacing:8px; }
.ark-header p  { color:#9BB8D4; margin:4px 0 0; font-size:1.05em; }

.metric-card {
    background:#112233; border:1px solid #2E86C1;
    border-radius:10px; padding:18px;
    text-align:center;
}
.metric-card h2 { color:#2E86C1; font-size:2.2em; margin:0; }
.metric-card p  { color:#9BB8D4; margin:4px 0 0; font-size:0.9em; }

.answer-box {
    background:#112233; border-left:4px solid #2E86C1;
    border-radius:0 8px 8px 0; padding:16px; margin:12px 0;
}
.source-box {
    background:#0A1628; border-left:3px solid #148F77;
    padding:10px; margin:6px 0;
    border-radius:0 6px 6px 0; font-size:0.85em; color:#9BB8D4;
}
.gap-warning {
    background:#2D1500; border:1px solid #F39C12;
    border-radius:8px; padding:12px; margin:10px 0;
}
.conf-high { color:#27AE60; font-weight:700; font-size:1.1em; }
.conf-med  { color:#F39C12; font-weight:700; font-size:1.1em; }
.conf-low  { color:#E74C3C; font-weight:700; font-size:1.1em; }
.mode-active {
    background:#1B4F72; border:2px solid #2E86C1;
    border-radius:8px; padding:8px 16px;
    color:white; font-weight:700;
}
.history-item {
    background:#112233; border-radius:6px;
    padding:8px 12px; margin:4px 0;
    font-size:0.82em; color:#9BB8D4;
}
</style>
""", unsafe_allow_html=True)

# ── Session state defaults ───────────────────────────────────────────
for key, val in [
    ("messages",      []),
    ("doc_processed", False),
    ("doc_name",      ""),
    ("chat_history",  load_session_history()),
    ("supervisor_last_run_dir", None),
]:
    if key not in st.session_state:
        st.session_state[key] = val


# ── Header ───────────────────────────────────────────────────────────
st.markdown("""
<div class="ark-header">
  <h1>🧠 ARK</h1>
  <p>Agentic Retrieval &amp; Knowledge Engine</p>
  <p style="font-size:.85em;color:#6C7A89;margin-top:6px;">
    One input, ARK routes internally — document Q&amp;A, web search, image
    analysis, codebase analysis, data tasks, and general chat, all through
    a single conversation.
  </p>
</div>
""", unsafe_allow_html=True)

# ════════════════════════════════════════════════════════════════════
# ANALYTICS — collapsed, out of the way (not a task mode)
# ════════════════════════════════════════════════════════════════════
with st.expander("📊 View Analytics", expanded=False):
    st.markdown("### 📊 ARK Analytics Dashboard")
    st.caption("Live system performance metrics — powered by ARK's self-evaluation engine")

    data = get_analytics()

    # ── Top metrics row ──────────────────────────────────────────────
    m1, m2, m3, m4 = st.columns(4)
    metrics = [
        (m1, data["total_queries"],  "Total Queries"),
        (m2, f"{data['avg_confidence']:.0%}", "Avg Confidence"),
        (m3, data["knowledge_gaps"], "Knowledge Gaps Found"),
        (m4, data["total_queries"] - data["knowledge_gaps"], "Clean Answers"),
    ]
    for col, val, label in metrics:
        with col:
            st.markdown(f"""
            <div class='metric-card'>
                <h2>{val}</h2>
                <p>{label}</p>
            </div>""", unsafe_allow_html=True)

    st.divider()

    # ── Mode usage breakdown ─────────────────────────────────────────
    st.markdown("#### Mode Usage Breakdown")
    b1, b2, b3 = st.columns(3)
    for col, mode, icon in [
        (b1, "chat", "💬"),
        (b2, "doc",  "📄"),
        (b3, "web",  "🌐"),
    ]:
        with col:
            count = data.get(f"{mode}_queries", 0)
            total = max(data["total_queries"], 1)
            pct   = count / total * 100
            st.markdown(f"""
            <div class='metric-card'>
                <h2>{icon} {count}</h2>
                <p>{mode.title()} Mode ({pct:.0f}%)</p>
            </div>""", unsafe_allow_html=True)

    st.divider()

    # ── Recent query history ─────────────────────────────────────────
    st.markdown("#### Recent Query History")
    history = data.get("query_history", [])

    if history:
        for item in reversed(history[-15:]):
            gap_badge = " 🔴 Gap" if item.get("knowledge_gap") else ""
            mode_icon = {"chat":"💬","doc":"📄","web":"🌐"}.get(item["mode"],"🧠")
            conf_pct  = f"{item['confidence']:.0%}"
            st.markdown(f"""
            <div class='history-item'>
                <strong>{mode_icon} [{item['time']}]</strong>
                {item['query']}{gap_badge}
                <span style='float:right;color:#2E86C1;'>
                    Confidence: {conf_pct}
                </span>
            </div>""", unsafe_allow_html=True)
    else:
        st.info("No queries yet — start using ARK to see analytics here")

    st.divider()

    # ── System status ────────────────────────────────────────────────
    st.markdown("#### System Status")
    s1, s2 = st.columns(2)
    with s1:
        st.markdown("**Active Modules:**")
        for m in ["✅ Chat Mode (LLaMA 3.3 via Groq)",
                  "✅ Document Mode (PDF → Hybrid Search)",
                  "✅ Web Search Mode (Serper API)",
                  "✅ Hybrid Retrieval (BM25 + Semantic + RRF)"]:
            st.markdown(m)
    with s2:
        st.markdown("**Intelligence Features:**")
        for m in ["✅ Knowledge Gap Detection",
                  "✅ Confidence Scoring",
                  "✅ Source Attribution",
                  "✅ Conversation Memory",
                  "✅ Analytics Tracking"]:
            st.markdown(m)

    if st.button("🗑️ Reset Analytics"):
        reset_analytics()
        st.success("Analytics reset!")
        st.rerun()

# ════════════════════════════════════════════════════════════════════
# TRACE VIEWER — every on_progress event from a unified-mode run,
# captured permanently instead of discarded when the live st.status
# view closes. Browse and replay past runs stage-by-stage.
# ════════════════════════════════════════════════════════════════════
with st.expander("📊 Trace Viewer", expanded=False):
    st.markdown("### 📊 Trace Viewer")
    st.caption(
        "Every pipeline run below fires on_progress stages into a live status "
        "view — this captures those permanently. Pick a past run to replay it "
        "stage by stage, exactly as it looked live."
    )

    traces = list_traces(limit=50)
    if not traces:
        st.info("No traces recorded yet — they're captured automatically as you use ARK's chat below.")
    else:
        options = {
            f"[{t['timestamp']}] {t['category'].replace('_', ' ').title()} — {t['query_preview']}": t["trace_id"]
            for t in traces
        }
        selected_label = st.selectbox("Select a run to replay", list(options.keys()), key="trace_selector")
        trace = load_trace(options[selected_label])

        if trace is None:
            st.error("This trace could not be loaded — it may have just been deleted (traces are capped at 200).")
        else:
            st.caption(
                f"Trace `{trace['trace_id']}` · {trace['timestamp']} · "
                f"routed to **{trace['category'].replace('_', ' ').title()}**"
            )
            st.markdown(f"**Query:** {trace['query']}")

            st.markdown("#### Replay")
            for event in trace.get("events", []):
                stage = event.get("stage", "")
                detail = event.get("detail", "")
                elapsed = event.get("elapsed")
                elapsed_label = f" `+{elapsed:.2f}s`" if isinstance(elapsed, (int, float)) else ""
                st.write(f"**{stage}**{elapsed_label} — {detail}" if detail else f"**{stage}**{elapsed_label}")

            st.markdown("#### Final Result")
            final_result = trace.get("final_result") or {}
            if isinstance(final_result, dict) and final_result.get("answer") is not None:
                st.markdown(f"""
                <div class='answer-box'>{final_result['answer']}</div>
                """, unsafe_allow_html=True)
                conf = final_result.get("confidence")
                if conf is not None:
                    cls  = "conf-high" if conf >= 0.7 else "conf-med" if conf >= 0.4 else "conf-low"
                    icon = "✅" if conf >= 0.7 else "⚠️" if conf >= 0.4 else "❌"
                    st.markdown(f"<p class='{cls}'>{icon} Confidence Score: {conf:.0%}</p>", unsafe_allow_html=True)
            else:
                st.json(final_result)

# ════════════════════════════════════════════════════════════════════
# SOURCE EXPLORER — browse a processed document's chunks and, where
# tracked, which knowledge-graph entities came from each one.
# ════════════════════════════════════════════════════════════════════
with st.expander("🔍 Source Explorer", expanded=False):
    st.markdown("### 🔍 Source Explorer")
    st.caption(
        "Read-only view into the currently processed document's internals — "
        "its chunks, and (where tracked) which knowledge-graph entities came "
        "from each one."
    )

    explorer_chunks = get_document_chunks()
    if not explorer_chunks:
        st.info(
            "No document chunks loaded yet — process a document first "
            "(upload one in the chat below, or in the Documents tab under Advanced)."
        )
    else:
        st.caption(f"{len(explorer_chunks)} chunk(s) loaded")
        st.dataframe(
            [{"Index": c["index"], "Chars": c["char_count"], "Preview": c["preview"]} for c in explorer_chunks],
            use_container_width=True,
            height=min(300, 40 + 35 * len(explorer_chunks)),
            hide_index=True,
        )

        selected_index = st.number_input(
            "Chunk index to inspect",
            min_value=0, max_value=len(explorer_chunks) - 1, value=0, step=1,
            key="source_explorer_chunk_index",
        )

        st.markdown("#### Full Text")
        st.markdown(f"""
        <div class='source-box'>{get_chunk_full_text(selected_index)}</div>
        """, unsafe_allow_html=True)

        st.markdown("#### Entities From This Chunk")
        entity_info = get_entities_for_chunk(selected_index)
        if not entity_info["tracked"]:
            st.warning(f"⚠️ {entity_info['reason']}")
        elif entity_info["entities"]:
            st.markdown(" ".join(f"`{e}`" for e in entity_info["entities"]))
        else:
            note = ""
            if selected_index >= MAX_CHUNKS_FOR_GRAPH:
                note = (f" (this chunk is beyond the first {MAX_CHUNKS_FOR_GRAPH} chunks the "
                        f"knowledge graph is built from, so this is expected)")
            st.caption(f"No graph entities were extracted from this chunk.{note}")

# ════════════════════════════════════════════════════════════════════
# ARK — the unified entry point. This is the whole app: one chat,
# ARK classifies each message and routes it to the right capability.
# ════════════════════════════════════════════════════════════════════
st.markdown("### 🧭 ARK — Unified Entry Point")
st.caption(
    "A real chat — ARK classifies each message and routes it to the right "
    "existing capability (document Q&A, web search, image analysis, codebase "
    "analysis, a data task, or general chat). Conversation history is actually "
    "used as context, so follow-ups like \"what about the second one?\" work."
)

col_upload, col_clear = st.columns([4, 1])
with col_upload:
    ark_uploaded = st.file_uploader(
        "Optional — attach a file for your next message (PDF, image, or data file)",
        type=["pdf", "png", "jpg", "jpeg", "csv", "txt", "json", "tsv"],
        key="ark_file_uploader"
    )
with col_clear:
    st.write("")  # vertical alignment spacer
    if st.button("🗑️ Clear conversation", use_container_width=True):
        st.session_state.chat_history = []
        save_session_history([])
        st.rerun()

with st.expander("🧠 Memory"):
    st.caption(
        "Durable facts ARK has picked up from past conversations (separate from "
        "the visible chat above) — automatically extracted, used as long-term "
        "context alongside recent turns."
    )
    remembered_facts = load_semantic_facts()
    if remembered_facts:
        for fact in reversed(remembered_facts):
            st.markdown(f"- {fact}")
        if st.button("🗑️ Clear remembered facts", use_container_width=True):
            clear_semantic_facts()
            st.rerun()
    else:
        st.caption("Nothing remembered yet.")

# ── Render existing conversation ────────────────────────────────
for turn in st.session_state.chat_history:
    with st.chat_message(turn["role"]):
        st.markdown(turn["content"])
        if turn["role"] == "assistant" and turn.get("category"):
            st.caption(f"routed: {turn['category'].replace('_', ' ')}")

# ── New message ──────────────────────────────────────────────────
if ark_prompt := st.chat_input("What do you need?"):
    ark_file_path = None
    if ark_uploaded:
        os.makedirs("uploads", exist_ok=True)
        ark_file_path = f"uploads/{ark_uploaded.name}"
        with open(ark_file_path, "wb") as f:
            f.write(ark_uploaded.getbuffer())

    with st.chat_message("user"):
        st.markdown(ark_prompt)

    with st.chat_message("assistant"):
        trace_id = new_trace_id()
        trace_events = []
        trace_start = time.time()

        with st.status("Routing your request...", expanded=True) as status:
            def _on_progress(stage, detail):
                if stage == "Done":
                    status.update(label=f"✅ Done — routed to {detail}", state="complete")
                else:
                    status.update(label=f"{stage}...")
                st.write(f"**{stage}** — {detail}" if detail else f"**{stage}**")
                trace_events.append({
                    "stage": stage,
                    "detail": detail,
                    "elapsed": round(time.time() - trace_start, 2),
                })

            # Long-term semantic facts are prepended into the routing context,
            # sized to leave room for real recent turns within orchestrator's
            # own HISTORY_MESSAGE_CAP (orchestrator.py itself is untouched --
            # this just sizes what we pass it so facts aren't sliced away).
            remembered = load_semantic_facts()[-MAX_FACTS_IN_ROUTING_CONTEXT:]
            fact_turns = [{"role": "assistant", "content": f"[Remembered fact] {fact}"}
                          for fact in remembered]
            recent_budget = max(HISTORY_MESSAGE_CAP - len(fact_turns), 0)
            recent_turns = st.session_state.chat_history[-recent_budget:] if recent_budget else []

            routed = route_and_execute(
                ark_prompt,
                uploaded_file_path=ark_file_path,
                on_progress=_on_progress,
                conversation_history=fact_turns + recent_turns
            )

        category = routed["category"]
        result   = routed["result"]
        answer_for_history = ""

        st.info(f"🧭 Routed to: **{category.replace('_', ' ').title()}** — {routed['routing_reason']}")

        # ── document_qa / web_search share the same {"answer","sources","confidence",...} shape ──
        if category in ("document_qa", "web_search"):
            st.markdown(f"""
            <div class='answer-box'>{result['answer']}</div>
            """, unsafe_allow_html=True)

            conf = result.get("confidence", 0.0)
            cls  = "conf-high" if conf >= 0.7 else "conf-med" if conf >= 0.4 else "conf-low"
            icon = "✅" if conf >= 0.7 else "⚠️" if conf >= 0.4 else "❌"
            st.markdown(f"<p class='{cls}'>{icon} Confidence Score: {conf:.0%}</p>", unsafe_allow_html=True)

            if result.get("knowledge_gap"):
                st.markdown(f"""
                <div class='gap-warning'>
                    ⚠️ <strong>Knowledge Gap Detected</strong><br>
                    {result['gap_message']}
                </div>""", unsafe_allow_html=True)

            if result.get("sources"):
                with st.expander("📚 Sources"):
                    for i, src in enumerate(result["sources"]):
                        if isinstance(src, dict) and "title" in src:
                            st.markdown(f"**{src['title']}** — [{src.get('url', '')}]({src.get('url', '')})")
                            st.caption(src.get("snippet", ""))
                        else:
                            st.markdown(f"""
                            <div class='source-box'><strong>Chunk {i + 1}:</strong> {src}</div>
                            """, unsafe_allow_html=True)

            answer_for_history = result["answer"]
            log_query(category, ark_prompt, confidence=conf, knowledge_gap=result.get("knowledge_gap", False))

        elif category == "image_analysis":
            if isinstance(result, str) and result.startswith("Error:"):
                st.error(f"❌ {result}")
            else:
                st.markdown(f"""
                <div class='answer-box'>{result}</div>
                """, unsafe_allow_html=True)
            answer_for_history = result
            log_query(category, ark_prompt)

        elif category == "code_analysis":
            if isinstance(result, dict) and result.get("success"):
                st.markdown(result["analysis"])
                answer_for_history = result["analysis"]
            else:
                error = result.get("error") if isinstance(result, dict) else str(result)
                st.error(f"❌ Codebase analysis failed: {error}")
                answer_for_history = f"Codebase analysis failed: {error}"
            log_query(category, ark_prompt)

        elif category == "data_task":
            if isinstance(result, dict) and result.get("success"):
                st.success(f"✅ Done in {result['attempts']} attempt(s)")
                run_dir = result.get("run_dir") or SUPERVISOR_WORKDIR
                generated = result.get("generated_files", [])
                for filename in generated:
                    gen_path = os.path.join(run_dir, filename)
                    ext = os.path.splitext(filename)[1].lower()
                    if ext == ".png":
                        st.image(gen_path, caption=filename, use_container_width=True)
                    elif ext in (".md", ".txt"):
                        st.markdown(f"#### 📄 {filename}")
                        with open(gen_path, "r", encoding="utf-8") as f:
                            st.markdown(f.read())
                st.caption(f"📁 Saved to: `{run_dir}`")
                with st.expander("🧑‍💻 Final working code"):
                    st.code(result.get("final_code", ""), language="python")
                answer_for_history = (
                    f"Data task completed in {result['attempts']} attempt(s). "
                    f"Generated: {', '.join(generated) if generated else '(no files)'}"
                )
            else:
                error = result.get("error") if isinstance(result, dict) else str(result)
                st.error(f"❌ Data task failed: {error}")
                if isinstance(result, dict) and result.get("final_code"):
                    with st.expander("🧑‍💻 Last attempted code"):
                        st.code(result["final_code"], language="python")
                answer_for_history = f"Data task failed: {error}"
            log_query(category, ark_prompt)

        elif category == "audio_qa":
            if not isinstance(result, dict) or not result.get("success"):
                error = result.get("error") if isinstance(result, dict) else str(result)
                st.error(f"❌ {error}")
                answer_for_history = f"Audio request failed: {error}"
            else:
                st.markdown("#### 📝 Transcript")
                st.markdown(f"""
                <div class='answer-box'>{result['transcript']}</div>
                """, unsafe_allow_html=True)
                meta_bits = []
                if result.get("language"):
                    meta_bits.append(f"Language: {result['language']}")
                if result.get("duration") is not None:
                    meta_bits.append(f"Duration: {result['duration']:.1f}s")
                if meta_bits:
                    st.caption(" · ".join(meta_bits))

                st.markdown("#### 🧠 Answer")
                st.markdown(f"""
                <div class='answer-box'>{result['answer']}</div>
                """, unsafe_allow_html=True)
                answer_for_history = result["answer"]
            log_query(category, ark_prompt)

        else:  # general_chat
            st.markdown(f"""
            <div class='answer-box'>{result}</div>
            """, unsafe_allow_html=True)
            answer_for_history = result
            log_query(category, ark_prompt, confidence=0.8)

    # ── Persist this turn into session-scoped conversation memory ──
    st.session_state.chat_history.append({"role": "user", "content": ark_prompt, "category": category})
    st.session_state.chat_history.append({"role": "assistant", "content": answer_for_history, "category": category})
    save_session_history(st.session_state.chat_history)

    # Best-effort long-term fact extraction -- must never block the response above.
    try:
        new_facts = extract_semantic_facts({"user": ark_prompt, "assistant": answer_for_history})
        if new_facts:
            save_semantic_facts(new_facts)
    except Exception as e:
        print(f"[memory] Failed to extract/save semantic facts: {e}")

    # Best-effort trace capture -- must never block the response above.
    # Every category fires at least a "Routing" + "Done" event via
    # orchestrator.py's own _notify() calls, so trace_events is never
    # actually empty in practice -- the fallback below is a defensive
    # backstop, not the common path.
    try:
        save_trace(
            trace_id, category, ark_prompt,
            trace_events or [{"stage": "Completed", "detail": category, "elapsed": round(time.time() - trace_start, 2)}],
            result,
        )
    except Exception as e:
        print(f"[trace] Failed to save trace: {e}")
elif not st.session_state.chat_history:
    st.info("👆 Type a message below — optionally attach a file — to get started")


# ════════════════════════════════════════════════════════════════════
# ADVANCED — direct access to each individual tool, collapsed by
# default. Everything below is unchanged from before, just relocated.
# ════════════════════════════════════════════════════════════════════
with st.expander("⚙️ Advanced: Direct Mode Access", expanded=False):
    tab_chat, tab_doc, tab_web, tab_mcp, tab_image, tab_audio, tab_supervisor = st.tabs(
        ["💬 Chat", "📄 Documents", "🌐 Web Search", "🔌 MCP Tools", "🖼️ Image Analysis",
         "🎙️ Audio", "🤖 Supervisor Agent"]
    )

    with tab_chat:
        st.markdown("### 💬 Chat with ARK")
        st.caption("Casual AI conversation — ARK remembers your full session history")

        for msg in st.session_state.messages:
            with st.chat_message(msg["role"]):
                st.write(msg["content"])

        if prompt := st.chat_input("Ask ARK anything..."):
            with st.chat_message("user"):
                st.write(prompt)
            st.session_state.messages.append({"role":"user","content":prompt})

            with st.chat_message("assistant"):
                with st.spinner("ARK is thinking..."):
                    reply = chat(prompt)
                st.write(reply)
            st.session_state.messages.append({"role":"assistant","content":reply})
            log_query("chat", prompt, confidence=0.8)

        if st.button("🗑️ Clear Chat"):
            st.session_state.messages = []
            clear_history()
            st.rerun()


    with tab_doc:
        st.markdown("### 📄 Document Q&A Mode")
        st.caption("Upload any PDF — ARK answers using Hybrid BM25 + Semantic Search")

        uploaded = st.file_uploader("Upload PDF", type=["pdf"])

        if uploaded:
            os.makedirs("uploads", exist_ok=True)
            path = f"uploads/{uploaded.name}"
            with open(path, "wb") as f:
                f.write(uploaded.getbuffer())

            if st.button("⚙️ Process Document", use_container_width=True):
                with st.spinner("Extracting · Chunking · Building Hybrid Index..."):
                    result = process_document(path)
                if result["success"]:
                    st.success(f"✅ {result['message']}")
                    st.session_state.doc_processed = True
                    st.session_state.doc_name = uploaded.name
                else:
                    st.error(result["message"])

        if st.session_state.doc_processed:
            st.success(f"📄 Active: **{st.session_state.doc_name}**")

            # Retrieval method badge
            st.markdown("""
            <div style='background:#112233;border:1px solid #148F77;
                 border-radius:8px;padding:10px;margin:8px 0;'>
                <span style='color:#148F77;font-weight:700;'>
                ⚡ Hybrid Retrieval Active:
                </span>
                <span style='color:#9BB8D4;'>
                BM25 (keyword) + Semantic (meaning) →
                Reciprocal Rank Fusion → Top results
                </span>
            </div>
            """, unsafe_allow_html=True)

            # Knowledge graph (built once, during document processing)
            doc_graph = get_document_graph()
            if doc_graph is not None and doc_graph.number_of_nodes() > 0:
                with st.expander("🕸️ Knowledge Graph"):
                    stats = get_graph_stats(doc_graph)
                    st.caption(f"{stats['node_count']} entities · {stats['edge_count']} relations")
                    st.caption("Top entities: " + ", ".join(
                        f"{n['name']} ({n['degree']})" for n in stats["top_nodes"]
                    ))

                    citation_stats = get_citation_stats(doc_graph)
                    if citation_stats["total_citation_edges"] > 0:
                        counts = citation_stats["relation_counts"]
                        st.caption(
                            f"🔗 {citation_stats['total_citation_edges']} citation relations "
                            f"(cites: {counts['cites']}, authored-by: {counts['authored-by']}, "
                            f"derived-from: {counts['derived-from']})"
                        )
                        if citation_stats["top_cited"]:
                            st.caption("Most cited: " + ", ".join(
                                f"{c['name']} ({c['citations']})" for c in citation_stats["top_cited"]
                            ))
                        if citation_stats["top_authors"]:
                            st.caption("Top authors: " + ", ".join(
                                f"{a['name']} ({a['works']})" for a in citation_stats["top_authors"]
                            ))

                    png_path = render_graph_png(doc_graph)
                    if png_path:
                        st.image(png_path, use_container_width=True)

            question = st.text_input(
                "Ask about your document",
                placeholder="e.g. What is the main conclusion of this paper?"
            )

            if st.button("🔍 Get Answer", use_container_width=True) and question:
                with st.status("Running ARK pipeline...", expanded=True) as status:
                    def _on_progress(stage, detail):
                        if stage == "Done":
                            status.update(label=f"✅ Done — confidence {detail}", state="complete")
                        else:
                            status.update(label=f"{stage}...")
                        st.write(f"**{stage}** — {detail}" if detail else f"**{stage}**")

                    result = ask_document(question, on_progress=_on_progress)

                st.markdown("#### 🧠 ARK's Answer")
                st.markdown(f"""
                <div class='answer-box'>{result['answer']}</div>
                """, unsafe_allow_html=True)

                # Confidence badge
                conf = result["confidence"]
                cls  = "conf-high" if conf >= 0.7 else "conf-med" if conf >= 0.4 else "conf-low"
                icon = "✅" if conf >= 0.7 else "⚠️" if conf >= 0.4 else "❌"
                st.markdown(f"<p class='{cls}'>{icon} Confidence Score: {conf:.0%}</p>",
                            unsafe_allow_html=True)

                # Knowledge gap
                if result.get("knowledge_gap"):
                    st.markdown(f"""
                    <div class='gap-warning'>
                        ⚠️ <strong>Knowledge Gap Detected</strong><br>
                        {result['gap_message']}
                    </div>""", unsafe_allow_html=True)

                # Agent trace (planner sub-questions + reflection status)
                sub_questions = result.get("sub_questions", [])
                if len(sub_questions) > 1 or result.get("reflection_triggered"):
                    with st.expander("🧭 Agent Trace"):
                        if len(sub_questions) > 1:
                            st.caption("Planner split this into sub-questions:")
                            for i, sq in enumerate(sub_questions):
                                st.caption(f"{i+1}. {sq}")
                        if result.get("reflection_triggered"):
                            st.caption("🔁 Reflection triggered — low confidence on the first pass, query was rewritten and re-retrieved.")

                # Sources
                if result["sources"]:
                    with st.expander("📚 Source Chunks Used (Hybrid Retrieved)"):
                        for i, src in enumerate(result["sources"]):
                            st.markdown(f"""
                            <div class='source-box'>
                                <strong>Chunk {i+1}:</strong> {src}
                            </div>""", unsafe_allow_html=True)

                log_query("doc", question,
                          confidence=conf,
                          knowledge_gap=result.get("knowledge_gap", False))
        else:
            st.info("👆 Upload a PDF and click Process Document to begin")


    with tab_web:
        st.markdown("### 🌐 Web Search Mode")
        st.caption("ARK searches the live web and gives cited, accurate answers")

        question = st.text_input(
            "What do you want to know?",
            placeholder="e.g. Latest developments in RAG systems 2025"
        )

        if st.button("🔍 Search & Answer", use_container_width=True) and question:
            with st.spinner("🌐 Searching the web..."):
                result = ask_web(question)

            st.markdown("#### 🧠 ARK's Answer")
            st.markdown(f"""
            <div class='answer-box'>{result['answer']}</div>
            """, unsafe_allow_html=True)

            conf = result["confidence"]
            st.markdown(f"<p class='conf-high'>✅ Confidence: {conf:.0%}</p>",
                        unsafe_allow_html=True)

            if result["sources"]:
                st.markdown("#### 🔗 Sources")
                for src in result["sources"]:
                    with st.expander(f"📰 {src['title']}"):
                        st.write(src["snippet"])
                        st.markdown(f"[🔗 Open article]({src['url']})")

            log_query("web", question, confidence=conf)


    with tab_mcp:
        st.markdown("### 🔌 MCP Tools")
        st.caption(
            "ARK acting as a real MCP client — launches the official "
            "@modelcontextprotocol/server-filesystem server via npx and talks "
            "to it over stdio using the MCP protocol. No mocking."
        )
        st.markdown("The server can see nothing outside whatever folder is set below.")

        mcp_allowed_dir = st.text_input(
            "Allowed directory",
            value=SANDBOX_DIR,
            help="Defaults to ARK's built-in sandbox folder. Change it to point the MCP "
                 "filesystem server at a different local folder instead.",
            key="mcp_allowed_dir_input"
        )
        st.warning(
            "⚠️ Only point this at folders you're comfortable with an AI agent "
            "reading/listing — it can access any file within the folder you specify."
        )

        if st.button("🔗 Connect & List Files", use_container_width=True):
            with st.spinner("Launching filesystem MCP server (npx) and connecting..."):
                result = asyncio.run(run_filesystem_demo(mcp_allowed_dir))

            if result["success"]:
                st.success(f"✅ Connected to the filesystem MCP server — sandboxed to `{result['allowed_dir']}`")

                st.markdown("#### 🛠️ Tools exposed by the server")
                for tool in result["tools"]:
                    st.markdown(f"- **{tool['name']}** — {tool['description']}")

                st.markdown("#### 📁 Sandbox contents (via a real `list_directory` tool call)")
                st.code(result["listing"] or "(empty)")
            else:
                st.error(f"❌ MCP connection failed: {result['error']}")
                st.caption(
                    "This requires Node.js/npx to be installed and reachable on PATH. "
                    "The rest of ARK is unaffected either way."
                )

        st.divider()
        st.markdown("#### 🧠 Codebase Analysis")
        st.caption(
            "Same real MCP connection, same underlying LLM — now pointed at code "
            "instead of a document. Reads .py files from the directory above via "
            "the filesystem server and analyzes them directly (not wired into the "
            "Document mode planner/evaluator/reflection pipeline)."
        )

        focus_input = st.text_input(
            "Analysis focus",
            value="Identify potential security risks and code quality issues",
            key="codebase_focus_input"
        )

        if st.button("🔍 Analyze Codebase", use_container_width=True):
            with st.spinner("Connecting, reading .py files via MCP, and analyzing with the LLM..."):
                analysis_result = asyncio.run(run_codebase_analysis(mcp_allowed_dir, focus_input))

            if analysis_result["success"]:
                st.markdown("##### 📋 Analysis")
                st.markdown(analysis_result["analysis"])
            else:
                st.error(f"❌ Codebase analysis failed: {analysis_result['error']}")


    with tab_image:
        st.markdown("### 🖼️ Image Analysis")
        st.caption(
            "Real multimodal image understanding via Groq's vision model "
            "(qwen/qwen3.6-27b) — not wired into document retrieval. "
            "Standalone image-in, description-out."
        )

        uploaded_image = st.file_uploader("Upload an image", type=["png", "jpg", "jpeg"])

        if uploaded_image:
            os.makedirs("uploads", exist_ok=True)
            image_path = f"uploads/{uploaded_image.name}"
            with open(image_path, "wb") as f:
                f.write(uploaded_image.getbuffer())

            st.image(image_path, caption=uploaded_image.name, use_container_width=True)

            image_question = st.text_input(
                "Optional — ask a specific question about the image",
                placeholder="e.g. What does the chart on the right show?",
                key="image_question_input"
            )

            if st.button("🔍 Analyze Image", use_container_width=True):
                with st.spinner("Sending image to the vision model..."):
                    description = describe_image(image_path, question=image_question or None)

                if description.startswith("Error:"):
                    st.error(f"❌ {description}")
                else:
                    st.markdown("#### 🧠 Vision Model Output")
                    st.markdown(f"""
                    <div class='answer-box'>{description}</div>
                    """, unsafe_allow_html=True)
        else:
            st.info("👆 Upload a PNG or JPG to analyze")


    with tab_audio:
        st.markdown("### 🎙️ Audio")
        st.caption(
            "Real audio transcription via Groq's Whisper API "
            "(whisper-large-v3-turbo) — not wired into document retrieval. "
            "Standalone audio-in, transcript-out, with optional Q&A grounded "
            "in the transcript."
        )

        uploaded_audio = st.file_uploader(
            "Upload an audio file",
            type=["mp3", "wav", "m4a", "flac", "ogg", "webm", "mp4", "mpeg", "mpga"]
        )

        if uploaded_audio:
            os.makedirs("uploads", exist_ok=True)
            audio_path = f"uploads/{uploaded_audio.name}"
            with open(audio_path, "wb") as f:
                f.write(uploaded_audio.getbuffer())

            st.audio(audio_path)

            if st.button("🎙️ Transcribe", use_container_width=True):
                with st.spinner("Sending audio to Whisper..."):
                    st.session_state.audio_transcription = transcribe_audio(audio_path)

            transcription = st.session_state.get("audio_transcription")
            if transcription:
                if not transcription.get("success"):
                    st.error(f"❌ {transcription.get('error')}")
                else:
                    st.markdown("#### 📝 Transcript")
                    st.markdown(f"""
                    <div class='answer-box'>{transcription['text']}</div>
                    """, unsafe_allow_html=True)

                    meta_bits = []
                    if transcription.get("language"):
                        meta_bits.append(f"Language: {transcription['language']}")
                    if transcription.get("duration") is not None:
                        meta_bits.append(f"Duration: {transcription['duration']:.1f}s")
                    if meta_bits:
                        st.caption(" · ".join(meta_bits))

                    audio_question = st.text_input(
                        "Optional — ask a specific question about the audio",
                        placeholder="e.g. What was the main point being made?",
                        key="audio_question_input"
                    )
                    if st.button("💬 Ask", use_container_width=True) and audio_question:
                        with st.spinner("Thinking..."):
                            qa = ask_about_audio(audio_question, transcription["text"])
                        st.markdown("#### 🧠 Answer")
                        st.markdown(f"""
                        <div class='answer-box'>{qa['answer']}</div>
                        """, unsafe_allow_html=True)
        else:
            st.info("👆 Upload an audio file to transcribe")


    with tab_supervisor:
        st.markdown("### 🤖 Supervisor Agent")
        st.caption(
            "An LLM writes Python code to accomplish a goal against your data, "
            "actually runs it locally, and self-corrects on real errors — "
            "producing a real artifact (a chart, a report), not just retrieved text."
        )
        st.warning(
            "⚠️ This executes LLM-generated code as a real local subprocess with "
            "the same permissions as this app — same filesystem/network access, "
            "no container sandbox, only a wall-clock timeout is enforced. Only use "
            "it with data/goals you're comfortable running arbitrary Python for "
            "on this machine."
        )

        col_upload, col_clean = st.columns([4, 1])
        with col_upload:
            uploaded_data = st.file_uploader("Upload a data file", type=["csv", "txt", "json", "tsv"])
        with col_clean:
            st.write("")  # vertical alignment spacer
            if st.button("🧹 Clear old runs", use_container_width=True):
                keep = st.session_state.supervisor_last_run_dir
                removed = 0
                if os.path.isdir(SUPERVISOR_WORKDIR):
                    for name in os.listdir(SUPERVISOR_WORKDIR):
                        path = os.path.join(SUPERVISOR_WORKDIR, name)
                        if os.path.isdir(path) and path != keep:
                            shutil.rmtree(path, ignore_errors=True)
                            removed += 1
                st.success(f"Removed {removed} old run folder(s).")

        goal_input = st.text_input(
            "Goal",
            value="Analyze this data and create a summary report with at least one chart",
            key="supervisor_goal_input"
        )

        if uploaded_data:
            os.makedirs("uploads", exist_ok=True)
            data_path = f"uploads/{uploaded_data.name}"
            with open(data_path, "wb") as f:
                f.write(uploaded_data.getbuffer())

            if st.button("🚀 Run Supervisor", use_container_width=True):
                with st.status("Running Supervisor Agent...", expanded=True) as status:
                    def _on_progress(stage, detail):
                        if stage == "Code":
                            status.update(label="Writing code...")
                            st.markdown("**📝 Code for this attempt:**")
                            st.code(detail, language="python")
                        elif stage == "Console Output":
                            status.update(label="Captured console output...")
                            st.markdown("**🖥️ Console output:**")
                            st.code(detail, language="text")
                        else:
                            if stage == "Success":
                                status.update(label=f"✅ Success — {detail}", state="complete")
                            elif stage == "Failed":
                                status.update(label="❌ Failed", state="error")
                            else:
                                status.update(label=f"{stage}...")
                            st.write(f"**{stage}** — {detail}" if detail else f"**{stage}**")

                    result = run_supervisor_task(goal_input, data_path, on_progress=_on_progress)

                run_dir = result.get("run_dir") or SUPERVISOR_WORKDIR
                st.session_state.supervisor_last_run_dir = run_dir

                if result["success"]:
                    st.success(f"✅ Done in {result['attempts']} attempt(s)")

                    st.markdown("#### 📝 Code")
                    st.code(result["final_code"], language="python")

                    st.markdown("#### 🖥️ Console Output")
                    st.code(result["output"] or "(no output)", language="text")

                    st.markdown("#### 📊 Output Files")
                    if result["generated_files"]:
                        for filename in result["generated_files"]:
                            file_path = os.path.join(run_dir, filename)
                            ext = os.path.splitext(filename)[1].lower()
                            if ext == ".png":
                                st.image(file_path, caption=filename, use_container_width=True)
                            elif ext in (".md", ".txt"):
                                st.markdown(f"**{filename}**")
                                with open(file_path, "r", encoding="utf-8") as f:
                                    st.markdown(f.read())
                            else:
                                st.caption(f"Generated: {filename}")
                    else:
                        st.caption("No output files were generated.")

                    st.caption(f"📁 Saved to: `{run_dir}`")
                else:
                    st.error(f"❌ Supervisor failed after {result['attempts']} attempt(s)")
                    st.markdown("#### 🖥️ Last Error")
                    st.code(result["error"], language="text")
                    if result["final_code"]:
                        with st.expander("🧑‍💻 Last attempted code"):
                            st.code(result["final_code"], language="python")
                    st.caption(f"📁 Run folder: `{run_dir}`")
        else:
            st.info("👆 Upload a data file to begin")



# ── Sidebar ──────────────────────────────────────────────────────────
with st.sidebar:
    st.markdown("## 🧠 ARK")
    st.markdown("**Agentic Retrieval & Knowledge Engine**")
    st.divider()

    data = get_analytics()
    st.markdown("### Live Stats")
    st.metric("Total Queries",    data["total_queries"])
    st.metric("Avg Confidence",   f"{data['avg_confidence']:.0%}")
    st.metric("Knowledge Gaps",   data["knowledge_gaps"])
    st.divider()

    st.markdown("### Active Modules")
    for m in ["✅ Chat Mode",
              "✅ Document Mode",
              "✅ Web Search",
              "✅ Hybrid BM25+Semantic",
              "✅ Knowledge Gap Detection",
              "✅ Confidence Scoring",
              "✅ Analytics Dashboard"]:
        st.markdown(m)

    st.divider()
    st.caption("AMC Engineering College\nCSE (AI & ML) | 2026\nTeam 40")