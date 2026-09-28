"""
Real, deterministic tests of app.agent_runtime._derive_final_answer()
and _summarize_observation() -- pure functions of a real, hand-built
observations list, no LLM call, no tool execution, no AgentRuntime
instantiation needed.

This is the runtime-level backstop for the real bug found live: a plan
whose first step (a real tool call) succeeds, but whose second step is
a no-tool "communicate that it's not possible" narration step the
planner wrote in ADVANCE (before knowing step 1 would actually
succeed) -- the old code took `observations[-1].output` unconditionally,
so that pre-written failure notice overrode a real success. These tests
pin the fix: the LAST REAL TOOL observation wins, not the last
observation in the list.
"""

from app.agent_runtime import AgentObservation, _derive_final_answer, _summarize_observation


def _tool_obs(step_id, tool_name, success, output=None, error=None):
    return AgentObservation(step_id=step_id, tool_name=tool_name, success=success, output=output, error=error)


def _reasoning_obs(step_id, text, success=True):
    return AgentObservation(step_id=step_id, tool_name=None, success=success, output=text)


def test_real_success_is_not_overridden_by_a_trailing_no_tool_failure_notice():
    """The exact reported bug: launch_application succeeds, a pre-planned 'not possible' narration step runs after it."""
    obs = [
        _tool_obs("1", "launch_application", True, output={
            "success": True, "app_id": "notepad", "label": "Notepad",
            "path": "C:\\Windows\\System32\\notepad.exe", "pid": 13984,
            "still_running_immediately_after_launch": True, "message": "Opened Notepad.",
        }),
        _reasoning_obs("2", "Communicate to the user that launching Notepad is not possible at this time."),
    ]
    result = _derive_final_answer(obs)
    assert result == "Opened Notepad."
    assert "not possible" not in result
    assert "13984" not in result


def test_message_field_preferred_over_answer_field_over_raw_dict():
    obs_message = _tool_obs("1", "launch_application", True, output={"message": "Opened Calculator.", "answer": "irrelevant"})
    assert _summarize_observation(obs_message) == "Opened Calculator."

    obs_answer = _tool_obs("1", "ask_document", True, output={"answer": "The document says X."})
    assert _summarize_observation(obs_answer) == "The document says X."

    obs_bare_string = _tool_obs("1", "some_tool", True, output="A plain string result.")
    assert _summarize_observation(obs_bare_string) == "A plain string result."

    obs_no_nice_field = _tool_obs("1", "some_tool", True, output={"pid": 123, "path": "C:\\x"})
    result = _summarize_observation(obs_no_nice_field)
    assert "123" not in result
    assert "some_tool" in result


def test_real_tool_failure_is_reported_honestly_not_hidden():
    """A genuine failure in the LAST real tool call must still surface as a failure -- this fix must never paper over a real error."""
    obs = [
        _tool_obs("1", "launch_application", False, error={"message": "'notepad' is not a currently-approved launchable app.", "type": "ToolInvocationError"}),
    ]
    result = _derive_final_answer(obs)
    assert result == "'notepad' is not a currently-approved launchable app."


def test_no_tool_call_at_all_falls_back_to_the_last_reasoning_observation():
    """A pure-reasoning plan (no real tool involved anywhere) has no real tool result to prefer -- falls back to the true last observation, same as before this fix for this specific (different) case."""
    obs = [
        _reasoning_obs("1", "Thought about the request."),
        _reasoning_obs("2", "Concluded no tool was needed; here is the direct answer."),
    ]
    result = _derive_final_answer(obs)
    assert result == "Concluded no tool was needed; here is the direct answer."


def test_multiple_real_tool_observations_uses_the_last_one_ignoring_trailing_reasoning():
    """Mirrors the real shape seen live: a blocked-then-resumed observation pair for the same step, followed by a narration step."""
    obs = [
        _tool_obs("1", "launch_application", False, error={"message": "requires user approval", "type": "PermissionApprovalRequired"}),
        _tool_obs("1", "launch_application", True, output={"message": "Opened Notepad."}),
        _reasoning_obs("2", "This will definitely fail."),
    ]
    result = _derive_final_answer(obs)
    assert result == "Opened Notepad."


def test_empty_observations_returns_none():
    assert _derive_final_answer([]) is None
