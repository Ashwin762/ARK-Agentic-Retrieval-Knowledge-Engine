"""
Taint tracking (docs/proposal_system_control.md section 6.2, moved into S2).

A "turn" is one agent task (its task_id). Once any tool that brings
untrusted content into the model's context has run in a task, the task is
tainted for the rest of its life (approvals and resumes included). Untrusted
content is anything ARK and the user didn't write: web pages, search
results, screen text, UI element names, window titles, clipboard text,
document and audio contents, file names and contents, email, calendar
events, MCP tool output.

The Execution Boundary marks turns after such a tool runs and sets
context["tainted"] = True when evaluating every later tool in the same
task. app.user_policy then refuses user Allows and grants above LOW in a
tainted turn (they become Ask). A caller can't untaint a turn: a
context["tainted"] of False is overridden by what the tracker knows.

Conversations (S3): a task may carry context["conversation_id"]. Every
tainting tool output gets a reference ("<task_id>:<n>"). A conversation
stays tainted while any of its untrusted outputs is still in the history the
caller sends to the model: the caller lists what its history contains in
context["history_refs"]; if it doesn't say (no history_refs), ARK assumes
everything is still there (fail closed). The taint clears only with a new
conversation_id, or once no listed reference is one of the tainted ones.

State is in the backend's memory only, bounded in size and age.
"""

import contextvars
import threading
import time
from typing import Any, Dict, FrozenSet, Optional, Set

# Capabilities whose tools return untrusted content to the model.
TAINTING_CAPABILITIES: FrozenSet[str] = frozenset({
    "web.search",                    # search_web: result pages and snippets
    "browser.control",               # browser_read_page/discover/navigate/click/type: page content
    "desktop.screen_read",           # ask_about_screen: what's on screen
    "desktop.ui_query",              # list_window_controls: element names
    "desktop.read",                  # list_open_applications: window titles
    "desktop.input",                 # invoke_ui_element / set_ui_value / run_ui_sequence: element text
    "desktop.clipboard_read",        # read_clipboard
    "document.qa",                   # ask_document
    "document.discovery",            # discover_and_answer
    "audio.qa",                      # transcribe_and_answer_audio
    "audio.discovery",               # discover_and_answer_audio
    "filesystem.read",               # list_sandbox_files: file names
    "filesystem.read_unrestricted",  # read_unrestricted_file
    "filesystem.read_scoped",        # (S3)
    "filesystem.search",             # search_file_names: file names are attacker-chosen
    "filesystem.search_contents",    # search_file_contents / search_watched_folders: snippets
    "email.read",                    # gmail_unread_summary
    "calendar.read",                 # calendar_today / calendar_upcoming
    "code.analyze",                  # analyze_codebase: source files
    "mcp.invoke",                    # any MCP tool's output
    "python.execute",                # run_sandbox_python: output can echo sandbox file contents
    "knowledge_graph.read",          # built from documents
})

# Tool-level additions for capabilities that otherwise don't taint.
TAINTING_TOOLS: FrozenSet[str] = frozenset({
    "list_windows",                  # S2 (desktop.window): window titles
})

# Tools in a tainting capability whose output carries no untrusted text.
NON_TAINTING_TOOLS: FrozenSet[str] = frozenset({
    "take_screenshot",               # saves a PNG to a folder; returns only its path
})


def taints(tool_definition: Any) -> bool:
    name = getattr(tool_definition, "name", "")
    if name in NON_TAINTING_TOOLS:
        return False
    return name in TAINTING_TOOLS or getattr(tool_definition, "capability", "") in TAINTING_CAPABILITIES


class TurnTaint:
    def __init__(self, max_turns: int = 2000, max_age_seconds: float = 6 * 3600.0, clock=time.monotonic):
        self._turns: Dict[str, Dict[str, Any]] = {}
        self._lock = threading.Lock()
        self._max_turns = max_turns
        self._max_age = max_age_seconds
        self._clock = clock

    def mark(self, task_id: Optional[str], source: str, conversation_id: Optional[str] = None,
             tokens: Optional[Set[str]] = None) -> Optional[str]:
        """Marks the task (and its conversation) tainted. Returns the
        reference for this untrusted output, or None without a task."""
        if not task_id:
            return None
        now = self._clock()
        with self._lock:
            entry = self._turns.setdefault(str(task_id), {"since": now, "sources": set()})
            entry["sources"].add(source)
            entry["seen"] = now
            entry["count"] = entry.get("count", 0) + 1
            if tokens:   # R3 provenance: names/paths/sites seen in untrusted output
                entry.setdefault("tokens", set()).update(list(tokens)[:MAX_TOKENS])
            ref = f"{task_id}:{entry['count']}"
            if conversation_id:
                conv = self._turns.setdefault(f"conv::{conversation_id}", {"since": now, "sources": set(), "refs": set()})
                conv["sources"].add(source)
                conv.setdefault("refs", set()).add(ref)
                if tokens:
                    conv.setdefault("tokens", set()).update(list(tokens)[:MAX_TOKENS])
                conv["seen"] = now
            if len(self._turns) > self._max_turns:
                oldest = sorted(self._turns, key=lambda k: self._turns[k].get("seen", 0))
                for k in oldest[: len(self._turns) - self._max_turns]:
                    del self._turns[k]
            return ref

    def conversation_tainted(self, conversation_id: Optional[str], history_refs: Any = None) -> bool:
        if not conversation_id:
            return False
        key = f"conv::{conversation_id}"
        now = self._clock()
        with self._lock:
            conv = self._turns.get(key)
            if conv is None:
                return False
            if now - conv["since"] > self._max_age:
                del self._turns[key]
                return False
            refs = set(conv.get("refs") or ())
        if not refs:
            return False
        if not isinstance(history_refs, (list, tuple, set)):
            return True  # the caller didn't say what its history holds: assume all of it
        return bool(refs & {str(r) for r in history_refs})

    def tokens(self, task_id: Optional[str]) -> Set[str]:
        with self._lock:
            entry = self._turns.get(str(task_id)) if task_id else None
            return set(entry.get("tokens") or ()) if entry else set()

    def conversation_tokens(self, conversation_id: Optional[str]) -> Set[str]:
        with self._lock:
            conv = self._turns.get(f"conv::{conversation_id}") if conversation_id else None
            return set(conv.get("tokens") or ()) if conv else set()

    def conversation_refs(self, conversation_id: Optional[str]) -> Set[str]:
        with self._lock:
            conv = self._turns.get(f"conv::{conversation_id}") if conversation_id else None
            return set(conv.get("refs") or ()) if conv else set()

    def is_tainted(self, task_id: Optional[str]) -> bool:
        return bool(self.sources(task_id))

    def sources(self, task_id: Optional[str]) -> Set[str]:
        if not task_id:
            return set()
        now = self._clock()
        with self._lock:
            entry = self._turns.get(str(task_id))
            if entry is None:
                return set()
            if now - entry["since"] > self._max_age:
                del self._turns[str(task_id)]
                return set()
            return set(entry["sources"])

    def reset(self) -> None:
        with self._lock:
            self._turns.clear()


MAX_TOKENS = 500
_PATH_RE = __import__("re").compile(
    r"[A-Za-z]:\\(?:[^\\/:*?\"<>|\r\n]+\\)*[^\\/:*?\"<>|\r\n]*?\.[A-Za-z0-9]{1,6}(?![A-Za-z0-9])"  # file paths
    r"|[A-Za-z]:\\[^\s\"<>|*?:]+")                                                              # folders (no spaces)
_URL_RE = __import__("re").compile(r"https?://[^\s\"'<>]{1,300}")
_FILE_RE = __import__("re").compile(r"[\w\-.()]{1,120}\.[A-Za-z0-9]{1,6}(?![A-Za-z0-9])")


def extract_tokens(output: Any) -> Set[str]:
    """Paths, URLs (and their hosts) and file names that appear anywhere in a
    tool's output, lower-cased. Used to mark plan steps whose target came
    from untrusted content."""
    from urllib.parse import urlparse
    out: Set[str] = set()

    def visit(v, depth=0):
        if len(out) >= MAX_TOKENS or depth > 6:
            return
        if isinstance(v, str):
            text = v[:20000]
            for m in _PATH_RE.findall(text):
                p = m.strip().rstrip(".,;:)").lower()
                out.add(p)
                out.add(p.rstrip("\\").split("\\")[-1])
            for m in _URL_RE.findall(text):
                out.add(m.lower())
                host = urlparse(m).hostname
                if host:
                    out.add(host.lower())
            for m in _FILE_RE.findall(text):
                out.add(m.strip().lower())
        elif isinstance(v, dict):
            for x in v.values():
                visit(x, depth + 1)
        elif isinstance(v, (list, tuple)):
            for x in v:
                visit(x, depth + 1)
    visit(output)
    return {t for t in out if t}


_TRACKER = TurnTaint()

# The agent task currently running in this thread / async context, set by
# AgentRuntime.run()/run_async(). The Execution Boundary uses it when the
# caller's context has no task_id (a task's first run), so taint applies
# across all steps of a task from the start.
CURRENT_TASK_ID: "contextvars.ContextVar[Optional[str]]" = contextvars.ContextVar("ark_current_task_id", default=None)


def tracker() -> TurnTaint:
    return _TRACKER
