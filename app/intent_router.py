"""
Decides which of ARK's two request-handling flows should handle a chat
message: the Agent Runtime's task/tool flow ("agent") or the existing
orchestrator chat flow ("chat"). Replaces the frontend's old hardcoded
AGENT_TOOL_TRIGGER_WORDS keyword list (App.tsx) -- built from the LIVE
tool registry instead, so a newly registered tool is routable with no
code change here or in the frontend.

STRUCTURAL BOUNDARY: this module ONLY picks which existing flow handles
a message. It never approves, executes, or bypasses anything -- the
Permission Engine (app.permission_engine) remains the only real gate for
actions, completely untouched by this module. A message routed to
"agent" still goes through the real planner, the real ExecutionBoundary,
and the real Permission Engine exactly as before; routing it there is
not itself a form of approval.

Attachment behavior is preserved EXACTLY as it was under the old
frontend gate: a message with a file attached always routes to "chat" --
the orchestrator chat's own upload endpoint (POST /api/v1/chat/upload)
is the real, tested path for images/audio; the Agent Runtime's task-
submission API (POST /api/v1/agent/tasks) takes only a goal string, no
file, today. This is a real, deterministic short-circuit, not an LLM
decision -- there is nothing to classify when a file is attached, so it
costs no LLM call and cannot be second-guessed by one.

Fails safe: any real error (LLM call failure, unparseable response) logs
the real cause and returns "chat" -- the pre-existing, lower-capability
path -- never "agent". A wrong "chat" routing means a real capability is
momentarily unreachable through plain English, which is the same
symptom this module was written to fix and is always recoverable by
naming the tool explicitly; a wrong "agent" routing would mean an
unrelated message reaches task planning for no reason. Erring toward
"chat" is the safer default of the two.
"""

import json
import logging
from typing import Any

logger = logging.getLogger("ark.intent_router")

AGENT_ROUTE = "agent"
CHAT_ROUTE = "chat"

_ROUTER_SYSTEM_PROMPT = (
    "You decide which of ARK's two request-handling paths should handle a user's message.\n"
    "- \"agent\": the message asks for a real action or task that one of the tools listed "
    "below performs -- e.g. launching a specific application, working with sandbox files, "
    "running code, searching watched documents or audio recordings, checking what's open on "
    "the desktop.\n"
    "- \"chat\": everything else -- general conversation, questions the tools below don't "
    "cover, or a request about a document/image already attached to this conversation.\n"
    "Respond with ONLY valid JSON in exactly this format, no other text:\n"
    '{"route": "agent"} or {"route": "chat"}'
)


def _format_tools_for_router_prompt(tool_registry: Any, message: str = "") -> str:
    """
    Real, current tool names + descriptions from the LIVE registry --
    the same tool_registry.list_tools() the planner's own prompt
    (AgentRuntime._format_available_tools_for_prompt) already uses, so
    registering a new tool changes this prompt automatically, with no
    edit to this function.

    Shortlisted via app.tool_shortlist (the SAME deterministic, no-LLM
    BM25 ranking the planner's own prompt uses) when `message` is given
    -- at 25+ registered tools, listing every one of them here was
    measured at ~6,650 characters, already past model_gateway.py's
    LONG_INPUT_THRESHOLD (2,000) on its own, meaning "intent_routing"
    (nominally FAST tier) was silently escalating to the STRONG tier on
    EVERY message sent to ARK, not just agent-routed ones -- the most
    frequently-triggered instance of the prompt-scaling problem
    documented in docs/SIRI_ROADMAP.md's Phase 2 report. Falls back to
    every tool (message="") only for a caller that doesn't have a
    message yet.
    """
    tools = tool_registry.list_tools()
    if not tools:
        return "No tools are currently registered."
    if message:
        try:
            from app.tool_shortlist import rank_tools
            shortlisted = set(rank_tools(message, tools))
            tools = [t for t in tools if t.get("name") in shortlisted]
        except Exception as e:
            logger.warning(f"[intent_router] Tool shortlist failed, offering every registered tool: {type(e).__name__}: {e}")

    # Same truncation this router has always needed, just never hit until
    # shortlisting made it worth tuning: the router only needs enough of
    # each description to judge "does ANY tool's purpose match this
    # message," not a full description (it never constructs arguments,
    # unlike the planner's own prompt).
    max_desc_chars = 90
    lines = []
    for t in tools:
        desc = t.get("description", "")
        if len(desc) > max_desc_chars:
            desc = desc[:max_desc_chars].rsplit(" ", 1)[0] + "..."
        lines.append(f"- {t.get('name', '')}: {desc}")
    return "\n".join(lines)


def decide_route(message: str, has_attachment: bool, tool_registry: Any) -> str:
    """
    Returns AGENT_ROUTE or CHAT_ROUTE. Never raises -- any failure is
    logged and treated as CHAT_ROUTE (see module docstring on why that's
    the safe default direction).
    """
    if has_attachment:
        return CHAT_ROUTE

    if not isinstance(message, str) or not message.strip():
        return CHAT_ROUTE

    # Demo Part 4: a stored setup's name goes to the agent without a model call
    # (matched in code). This only picks the endpoint; the agent re-checks that
    # the words are the user's own before it builds the setup's plan card.
    try:
        from app import setups
        if setups.match(message) is not None:
            return AGENT_ROUTE
        from app import quick_commands       # demo voice: quick commands, matched in code too
        if quick_commands.parse(message) is not None:
            return AGENT_ROUTE
        # Research with ARK: "research [this laptop|the demo folder] ...: <question>",
        # matched in code, only when the research tool is registered (full-disk opt-in on).
        from app.local_intents import is_research_request
        if is_research_request(message) and "research" in set(tool_registry.list_tool_names()):
            return AGENT_ROUTE
    except Exception:
        pass

    tools_desc = _format_tools_for_router_prompt(tool_registry, message=message)
    user_content = f"User message: {message}\n\nRegistered tools:\n{tools_desc}"

    try:
        from langchain_core.messages import HumanMessage, SystemMessage
        from app.model_gateway import get_llm

        llm = get_llm("intent_routing", text_length=len(user_content))
        response = llm.invoke([
            SystemMessage(content=_ROUTER_SYSTEM_PROMPT),
            HumanMessage(content=user_content),
        ])
        raw = response.content.strip()
        if raw.startswith("```"):
            raw = raw.strip("`")
            if raw.lower().startswith("json"):
                raw = raw[4:]
        parsed = json.loads(raw)
        route = parsed.get("route") if isinstance(parsed, dict) else None
        if route in (AGENT_ROUTE, CHAT_ROUTE):
            return route
        logger.warning(f"[intent_router] Unparseable/unexpected route value {route!r} for message {message!r}, falling back to '{CHAT_ROUTE}'.")
        return CHAT_ROUTE
    except Exception as e:
        logger.warning(f"[intent_router] Routing decision failed ({type(e).__name__}: {e}) for message {message!r}, falling back to '{CHAT_ROUTE}'.")
        return CHAT_ROUTE
