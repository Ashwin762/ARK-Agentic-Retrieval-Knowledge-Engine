"""
Voice reply mode (M13): a spoken-style version of an answer, for clients
that will read it aloud (the Windows assistant sends response_style="voice").

  - Already short and plain (<= 2 sentences, <= 40 words, no markdown,
    tables, URLs or code): returned unchanged, no LLM call.
  - Otherwise: ONE small fast-tier LLM call rewrites it as at most two
    plain spoken sentences (~40 words). The full answer is never replaced;
    callers return this alongside it (spoken_answer / spoken_message).
  - Any failure returns None; the assistant's own sanitiser then shortens
    the full answer itself.

Only ever runs when a request explicitly asks for it, so the web UI's
answers are unchanged.
"""

import re
from typing import Callable, Optional

VOICE = "voice"
MAX_WORDS = 40
MAX_SENTENCES = 2
MAX_INPUT_CHARS = 6000

_MARKUP = re.compile(r"```|`|^\s*[#>|*-]|\*\*|__|\[[^\]]+\]\([^)]+\)|https?://|www\.|【", re.MULTILINE)
_SENTENCE = re.compile(r"[.!?](?:\s|$)")

SYSTEM_PROMPT = (
    "Rewrite the assistant answer below so it can be read aloud by a voice assistant. "
    "Rules: at most two short sentences and at most 40 words; plain spoken English; no markdown, "
    "lists, tables, URLs, code, citations or source names; keep the single most important fact "
    "(numbers, names, times exactly as given); do not add information that isn't in the answer; "
    "if the answer says to look something up or lists links, say briefly that the details are on screen. "
    "Output only the rewritten text."
)


def is_speakable(text: str) -> bool:
    if not isinstance(text, str) or not text.strip():
        return False
    if _MARKUP.search(text) or "\n\n" in text.strip():
        return False
    if len(text.split()) > MAX_WORDS:
        return False
    return len(_SENTENCE.findall(text.strip())) <= MAX_SENTENCES


def make_spoken(text: Optional[str], llm_factory: Optional[Callable[[], object]] = None) -> Optional[str]:
    """Returns a short spoken version of `text`, or None if it couldn't make one."""
    if not isinstance(text, str) or not text.strip():
        return None
    if is_speakable(text):
        return text.strip()
    try:
        from langchain_core.messages import HumanMessage, SystemMessage

        if llm_factory is None:
            from app.model_gateway import get_llm

            def llm_factory():
                return get_llm("fact_extraction", text_length=min(len(text), MAX_INPUT_CHARS), temperature=0.0)

        llm = llm_factory()
        response = llm.invoke([SystemMessage(content=SYSTEM_PROMPT),
                               HumanMessage(content=text[:MAX_INPUT_CHARS])])
        spoken = (response.content if hasattr(response, "content") else str(response)).strip()
    except Exception as e:
        print(f"[voice_style] spoken rewrite failed ({type(e).__name__}); the client will shorten the full answer.")
        return None
    return spoken or None


def apply_to_task(task_dict: dict, response_style: Optional[str],
                  llm_factory: Optional[Callable[[], object]] = None) -> dict:
    """Adds 'spoken_answer' to a serialized LocalAgentTask when voice style
    was requested and the task finished with an answer. Never raises."""
    if response_style != VOICE or not isinstance(task_dict, dict):
        return task_dict
    final = ((task_dict.get("result") or {}).get("final_answer")) if task_dict.get("status") == "completed" else None
    if final:
        task_dict["spoken_answer"] = make_spoken(final, llm_factory)
    return task_dict
