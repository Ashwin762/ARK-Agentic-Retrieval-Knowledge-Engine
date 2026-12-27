"""
Real, deterministic tests of app.intent_router.decide_route() -- no real
LLM call, no real tool registry. Uses a fake tool registry (just needs
.list_tools()) and a mocked app.model_gateway.get_llm() (monkeypatched
at the module level intent_router.py imports it from, lazily, at call
time -- so patching app.model_gateway.get_llm before calling decide_route
is picked up correctly).

Proves the router is genuinely built from whatever tool registry it's
given -- not a hardcoded list -- and fails safe (falls back to "chat")
on any LLM error or unparseable output, without ever raising.
"""

import app.model_gateway as model_gateway
from app.intent_router import decide_route, AGENT_ROUTE, CHAT_ROUTE, _format_tools_for_router_prompt


class _FakeRegistry:
    def __init__(self, tools):
        self._tools = tools

    def list_tools(self):
        return self._tools


class _FakeResponse:
    def __init__(self, content):
        self.content = content


class _FakeLLM:
    def __init__(self, content, capture=None):
        self._content = content
        self._capture = capture

    def invoke(self, messages):
        if self._capture is not None:
            self._capture.append(messages)
        return _FakeResponse(self._content)


def _tool(name, description):
    return {"name": name, "description": description, "capability": "x", "risk_level": "low", "input_schema": {}}


def test_router_prompt_contains_every_registered_tool_name():
    registry = _FakeRegistry([
        _tool("ask_document", "Answers a question about the loaded document."),
        _tool("launch_application", "Launches one specific, pre-approved application."),
        _tool("list_open_applications", "Lists currently open windows."),
    ])
    prompt = _format_tools_for_router_prompt(registry)
    for name in ("ask_document", "launch_application", "list_open_applications"):
        assert name in prompt


def test_registering_an_additional_tool_changes_the_prompt_with_no_code_change():
    before = _FakeRegistry([_tool("ask_document", "Answers a question about the loaded document.")])
    after = _FakeRegistry([
        _tool("ask_document", "Answers a question about the loaded document."),
        _tool("brand_new_tool_nobody_has_seen", "Does something genuinely new."),
    ])
    prompt_before = _format_tools_for_router_prompt(before)
    prompt_after = _format_tools_for_router_prompt(after)
    assert "brand_new_tool_nobody_has_seen" not in prompt_before
    assert "brand_new_tool_nobody_has_seen" in prompt_after


def test_decide_route_returns_agent_for_a_real_agent_style_response(monkeypatch):
    registry = _FakeRegistry([_tool("launch_application", "Launches one specific, pre-approved application.")])
    captured = []
    monkeypatch.setattr(model_gateway, "get_llm", lambda *a, **k: _FakeLLM('{"route": "agent"}', captured))

    route = decide_route("Open Notepad.", has_attachment=False, tool_registry=registry)

    assert route == AGENT_ROUTE
    assert captured, "expected the router to actually call the (mocked) LLM"
    # The real prompt sent to the LLM genuinely includes the live tool's name.
    sent_text = " ".join(m.content for m in captured[0])
    assert "launch_application" in sent_text
    assert "Open Notepad." in sent_text


def test_decide_route_returns_chat_for_a_real_chat_style_response(monkeypatch):
    registry = _FakeRegistry([_tool("launch_application", "Launches one specific, pre-approved application.")])
    monkeypatch.setattr(model_gateway, "get_llm", lambda *a, **k: _FakeLLM('{"route": "chat"}'))

    route = decide_route("What's the capital of France?", has_attachment=False, tool_registry=registry)
    assert route == CHAT_ROUTE


def test_decide_route_unparseable_output_falls_back_to_chat(monkeypatch):
    registry = _FakeRegistry([_tool("launch_application", "Launches one specific, pre-approved application.")])
    monkeypatch.setattr(model_gateway, "get_llm", lambda *a, **k: _FakeLLM("not json at all, sorry"))

    route = decide_route("Open Notepad.", has_attachment=False, tool_registry=registry)
    assert route == CHAT_ROUTE


def test_decide_route_unexpected_route_value_falls_back_to_chat(monkeypatch):
    registry = _FakeRegistry([_tool("launch_application", "Launches one specific, pre-approved application.")])
    monkeypatch.setattr(model_gateway, "get_llm", lambda *a, **k: _FakeLLM('{"route": "launch_it_now_please"}'))

    route = decide_route("Open Notepad.", has_attachment=False, tool_registry=registry)
    assert route == CHAT_ROUTE


def test_decide_route_llm_exception_falls_back_to_chat(monkeypatch):
    registry = _FakeRegistry([_tool("launch_application", "Launches one specific, pre-approved application.")])

    def _raise(*a, **k):
        raise RuntimeError("real simulated Groq failure")

    monkeypatch.setattr(model_gateway, "get_llm", _raise)

    route = decide_route("Open Notepad.", has_attachment=False, tool_registry=registry)
    assert route == CHAT_ROUTE


def test_decide_route_with_attachment_always_returns_chat_without_calling_the_llm(monkeypatch):
    registry = _FakeRegistry([_tool("launch_application", "Launches one specific, pre-approved application.")])
    calls = []
    monkeypatch.setattr(model_gateway, "get_llm", lambda *a, **k: calls.append(1) or _FakeLLM('{"route": "agent"}'))

    route = decide_route("Open Notepad.", has_attachment=True, tool_registry=registry)

    assert route == CHAT_ROUTE
    assert not calls, "attachment present must short-circuit to chat without any LLM call"


def test_decide_route_empty_message_returns_chat_without_calling_the_llm(monkeypatch):
    registry = _FakeRegistry([_tool("launch_application", "Launches one specific, pre-approved application.")])
    calls = []
    monkeypatch.setattr(model_gateway, "get_llm", lambda *a, **k: calls.append(1) or _FakeLLM('{"route": "agent"}'))

    route = decide_route("   ", has_attachment=False, tool_registry=registry)

    assert route == CHAT_ROUTE
    assert not calls


# ── Prompt-scaling fix: the router's own tool list is shortlisted too ──
#
# Real registered tools: 25+, full name+description prompt measured at
# ~6,650 chars -- already past model_gateway.py's LONG_INPUT_THRESHOLD
# (2,000) on its own, meaning "intent_routing" (nominally FAST tier) was
# silently escalating to STRONG on EVERY message, not just agent-routed
# ones. _format_tools_for_router_prompt(registry, message=...) now
# shortlists (same app.tool_shortlist BM25 ranking the planner's own
# prompt uses) and truncates descriptions, exactly like AgentRuntime's
# compact prompt mode.

def test_format_tools_for_router_prompt_without_message_lists_everything_unchanged():
    """Backward compatible: no message given -> every tool, exactly as before this fix existed."""
    registry = _FakeRegistry([_tool(f"tool_{i}", f"Description number {i}.") for i in range(10)])
    prompt = _format_tools_for_router_prompt(registry)
    for i in range(10):
        assert f"tool_{i}" in prompt


def test_format_tools_for_router_prompt_with_message_shortlists_from_a_large_registry():
    from app.tool_registry import ToolRegistry, register_default_tools

    real_registry = ToolRegistry()
    register_default_tools(real_registry)
    full_prompt = _format_tools_for_router_prompt(real_registry)
    shortlisted_prompt = _format_tools_for_router_prompt(real_registry, message="add milk to my notes")

    assert len(shortlisted_prompt) < len(full_prompt)
    assert "create_note" in shortlisted_prompt


def test_format_tools_for_router_prompt_stays_under_the_long_input_threshold():
    """The real, measured regression this fix addresses: the router's own prompt, not just the planner's, must stay well under model_gateway.py's LONG_INPUT_THRESHOLD (2,000 chars)."""
    from app.tool_registry import ToolRegistry, register_default_tools
    from app.model_gateway import LONG_INPUT_THRESHOLD

    registry = ToolRegistry()
    register_default_tools(registry)
    for message in ("add milk to my notes", "volume to 30", "what's on my screen", "hello, how are you today"):
        prompt = _format_tools_for_router_prompt(registry, message=message)
        user_content = f"User message: {message}\n\nRegistered tools:\n{prompt}"
        assert len(user_content) < LONG_INPUT_THRESHOLD, f"{message!r} produced {len(user_content)} chars"
