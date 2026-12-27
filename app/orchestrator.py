"""
Orchestrator — a single unified entry point that classifies a user's
plain-English request (plus an optional uploaded file) and routes it to
the correct existing ARK capability, instead of requiring the user to
pick a mode manually.

Purely an orchestration layer: every dispatch target below is an
existing, unmodified function imported from its own module. Nothing
here reimplements retrieval, vision, code execution, or chat logic —
it only decides *which* of those to call and forwards the arguments.
"""

import asyncio
import json
import os

from langchain_core.messages import HumanMessage
from dotenv import load_dotenv

from app.chat import chat
from app.doc_mode import process_document, ask_document
from app.web_mode import ask_web
from app.image_mode import describe_image
from app.audio_mode import transcribe_audio, ask_about_audio
from app.code_analysis import run_codebase_analysis
from app.supervisor import run_supervisor_task
from app.mcp_client import SANDBOX_DIR
from app.model_gateway import get_llm

load_dotenv()

VALID_CATEGORIES = {
    "document_qa", "web_search", "image_analysis",
    "code_analysis", "data_task", "audio_qa", "general_chat",
}

HISTORY_MESSAGE_CAP = 6  # cap on recent conversation_history messages used, to control token cost

llm = None  # allows test patching if needed, defaults to Model Gateway


def _notify(on_progress, stage: str, detail: str = "") -> None:
    """Fires the optional progress callback; a broken callback must never break routing."""
    if on_progress is None:
        return
    try:
        on_progress(stage, detail)
    except Exception as e:
        print(f"[orchestrator] on_progress callback failed for stage '{stage}': {e}")


def _format_history_block(conversation_history: list) -> str:
    """
    Formats the (already-capped) recent conversation turns as a compact
    'Previous conversation' text block for prompt injection. Returns ""
    if there's no usable history.
    """
    if not conversation_history:
        return ""
    lines = []
    for turn in conversation_history:
        role = "User" if turn.get("role") == "user" else "Assistant"
        content = str(turn.get("content", "")).strip()
        if content:
            lines.append(f"{role}: {content}")
    return "\n".join(lines)


def _augment_with_history(user_input: str, history_block: str) -> str:
    """Prepends a 'Previous conversation:' block onto user_input, if there is one."""
    if not history_block:
        return user_input
    return f"""Previous conversation:
{history_block}

Current message: {user_input}"""


def _classify_request(user_input: str, uploaded_file_path: str = None, conversation_history: list = None) -> dict:
    """
    One LLM call classifying the request into exactly one category, using
    the request text, the uploaded file's extension (if any), and recent
    conversation category history as signals. Defensive JSON parsing;
    falls back to general_chat on any failure or an unrecognized category.
    """
    file_ext = os.path.splitext(uploaded_file_path)[1].lower() if uploaded_file_path else None
    file_hint = f'A file was uploaded with extension "{file_ext}".' if file_ext else "No file was uploaded."

    history_hint = ""
    if conversation_history:
        recent_categories = [t.get("category") for t in conversation_history
                              if t.get("role") == "assistant" and t.get("category")]
        if recent_categories:
            history_hint = (
                f"\nRecent conversation categories (oldest to newest): {', '.join(recent_categories)}. "
                "A short or ambiguous follow-up is more likely to continue in the most recent "
                "category unless it clearly signals a different topic.\n"
            )

    # The end-user text is wrapped in explicit delimiters and the prompt says so
    # outright — without this, the model tends to misread the instructions
    # themselves as "the request" and classify THAT instead of the real input.
    prompt = f"""You are a routing classifier for an AI assistant. Below is a message from
an end user, delimited by <end_user_message> tags. Determine which ONE category the
message inside those tags belongs to. Classify ONLY that text — do not classify these
instructions or anything else in this prompt.

Categories:
- "document_qa": a question about an uploaded document (PDF or text document)
- "web_search": needs live/current information from the web
- "image_analysis": about an uploaded image, or asks for an image to be described/analyzed
- "code_analysis": asks to analyze, review, or summarize a codebase or source code
- "data_task": asks to analyze a data file (CSV/spreadsheet), build a chart, or generate a report from data
- "audio_qa": about an uploaded audio file, or asks for an audio file to be transcribed/summarized
- "general_chat": casual conversation or general knowledge, not covered above

<end_user_message>
{user_input}
</end_user_message>
{history_hint}
File attached to this message: {file_hint}
(.pdf strongly suggests document_qa; .png/.jpg/.jpeg strongly suggests image_analysis;
.csv/.tsv strongly suggests data_task; .mp3/.wav/.m4a strongly suggests audio_qa)

Respond with ONLY valid JSON, no other text, in exactly this format:
{{"category": "general_chat", "reason": "one short sentence explaining why"}}"""

    try:
        active_llm = llm or get_llm("query_classification", text_length=len(prompt), temperature=0.0)
        response = active_llm.invoke([HumanMessage(content=prompt)])
        raw = response.content.strip()
        if raw.startswith("```"):
            raw = raw.strip("`")
            if raw.lower().startswith("json"):
                raw = raw[4:]
        parsed = json.loads(raw)
        category = str(parsed.get("category", "")).strip().lower()
        reason = str(parsed.get("reason", "")).strip() or "No reason given."
        if category not in VALID_CATEGORIES:
            return {"category": "general_chat",
                    "reason": f"Unrecognized category '{category}' from classifier, defaulting to chat."}
        return {"category": category, "reason": reason}
    except Exception as e:
        print(f"[orchestrator] Failed to classify request, defaulting to general_chat: {e}")
        return {"category": "general_chat",
                "reason": f"Classification failed ({type(e).__name__}), defaulting to chat."}


def route_and_execute(user_input: str, uploaded_file_path: str = None, on_progress=None,
                       conversation_history: list = None, on_token=None) -> dict:
    """
    Classifies user_input (+ uploaded_file_path + recent conversation
    history) and dispatches to the matching existing capability,
    forwarding on_progress to whichever underlying function supports it
    (document_qa, data_task).

    on_token (optional): forwarded to whichever category has a single,
    final, user-facing text-generation call worth streaming --
    general_chat, web_search, and document_qa's first generation attempt
    (see app.chat.chat / app.web_mode.ask_web / app.doc_mode.ask_document
    for the exact streaming scope and why). Silently unused for every
    other category (image/code/data/audio) -- none of those produce one
    streamable final-answer completion the same way.

    conversation_history is a list of {"role", "content", "category"}
    dicts (oldest first); only the last HISTORY_MESSAGE_CAP entries are
    used, to control token cost. It's passed to the classifier as a
    category-continuity signal for every request, and prepended as a
    "Previous conversation:" block into the prompt for document_qa and
    general_chat specifically, so follow-ups actually resolve using
    prior turns instead of being answered from scratch.

    Returns {"category": str, "routing_reason": str, "result": <whatever
    the underlying function returned, untouched>}.
    """
    conversation_history = (conversation_history or [])[-HISTORY_MESSAGE_CAP:]

    routing = _classify_request(user_input, uploaded_file_path, conversation_history)
    category = routing["category"]
    reason = routing["reason"]
    _notify(on_progress, "Routing", f"{category} — {reason}")

    history_block = _format_history_block(conversation_history)

    if category == "document_qa":
        if uploaded_file_path:
            _notify(on_progress, "Processing Document", os.path.basename(uploaded_file_path))
            # the optional knowledge graph is built in the background; the answer doesn't wait for it
            process_result = process_document(uploaded_file_path, graph_in_background=True)
            if not process_result.get("success"):
                result = {
                    "answer": process_result.get("message", "Failed to process the uploaded document."),
                    "sources": [], "confidence": 0.0
                }
                _notify(on_progress, "Done", category)
                return {"category": category, "routing_reason": reason, "result": result}
        question = _augment_with_history(user_input, history_block)
        result = ask_document(question, on_progress=on_progress, on_token=on_token)

    elif category == "web_search":
        _notify(on_progress, "Searching Web", "")
        result = ask_web(user_input, on_token=on_token)

    elif category == "image_analysis":
        if not uploaded_file_path:
            result = "Error: this looks like an image request, but no image was uploaded."
        else:
            _notify(on_progress, "Analyzing Image", "")
            result = describe_image(uploaded_file_path, question=user_input)

    elif category == "code_analysis":
        _notify(on_progress, "Analyzing Codebase", SANDBOX_DIR)
        result = asyncio.run(run_codebase_analysis(SANDBOX_DIR, user_input))

    elif category == "data_task":
        if not uploaded_file_path:
            result = {"success": False, "attempts": 0, "final_code": "", "output": "",
                      "generated_files": [], "error": "This looks like a data task, but no data file was uploaded."}
        else:
            result = run_supervisor_task(user_input, uploaded_file_path, on_progress=on_progress)

    elif category == "audio_qa":
        if not uploaded_file_path:
            result = {"success": False, "error": "This looks like an audio request, but no audio file was uploaded."}
        else:
            _notify(on_progress, "Transcribing Audio", "")
            transcription = transcribe_audio(uploaded_file_path)
            if not transcription.get("success"):
                result = transcription
            else:
                _notify(on_progress, "Answering", "")
                qa = ask_about_audio(user_input, transcription["text"])
                result = {
                    "success": True,
                    "transcript": transcription["text"],
                    "duration": transcription.get("duration"),
                    "language": transcription.get("language"),
                    "answer": qa["answer"],
                }

    else:  # general_chat
        _notify(on_progress, "Thinking", "")
        message = _augment_with_history(user_input, history_block)
        result = chat(message, on_token=on_token)

    _notify(on_progress, "Done", category)

    return {"category": category, "routing_reason": reason, "result": result}
