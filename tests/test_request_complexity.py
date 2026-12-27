"""
Deterministic (zero-LLM) tests of app.request_complexity.classify_complexity.
"""

import app.request_complexity as rc


def test_clear_single_tool_match_is_simple():
    ranked = [("set_system_volume", 5.0), ("set_volume_mute", 1.0), ("create_note", 0.2)]
    result = rc.classify_complexity("volume to 30", ranked)
    assert result.is_simple
    assert result.top_tool == "set_system_volume"
    assert result.reasons == []


def test_close_score_margin_is_complex():
    ranked = [("set_system_volume", 2.0), ("set_volume_mute", 1.9)]
    result = rc.classify_complexity("volume thing", ranked)
    assert not result.is_simple
    assert any("score margin" in r for r in result.reasons)


def test_zero_top_score_is_complex():
    ranked = [("set_system_volume", 0.0), ("create_note", 0.0)]
    result = rc.classify_complexity("asdf qwer zxcv", ranked)
    assert not result.is_simple
    assert any("zero" in r for r in result.reasons)


def test_content_synthesis_top_tool_is_always_complex_even_with_a_clean_margin():
    ranked = [("search_web", 10.0), ("create_note", 0.1)]
    result = rc.classify_complexity("what's the latest news on this", ranked)
    assert not result.is_simple
    assert any("content-synthesis" in r for r in result.reasons)


def test_multi_step_language_forces_complex_despite_clean_margin():
    ranked = [("set_system_volume", 10.0), ("create_note", 0.1)]
    result = rc.classify_complexity("set the volume to 30 and then open youtube.com", ranked)
    assert not result.is_simple
    assert any("multi-step" in r for r in result.reasons)


def test_long_goal_forces_complex():
    ranked = [("set_system_volume", 10.0), ("create_note", 0.1)]
    long_goal = "please " + ("set the volume " * 20)
    assert len(long_goal) > rc.MAX_SIMPLE_GOAL_CHARS
    result = rc.classify_complexity(long_goal, ranked)
    assert not result.is_simple
    assert any("exceeds" in r for r in result.reasons)


def test_empty_ranked_list_is_complex_with_no_top_tool():
    result = rc.classify_complexity("do something", [])
    assert not result.is_simple
    assert result.top_tool is None


def test_single_tool_only_no_runner_up_counts_as_infinite_margin():
    ranked = [("set_system_volume", 3.0)]
    result = rc.classify_complexity("volume to 50", ranked)
    assert result.is_simple
    assert result.margin_ratio == float("inf")


def test_margin_ratio_property_matches_manual_computation():
    result = rc.ComplexityResult(True, "x", top_score=4.0, runner_up_score=2.0)
    assert result.margin_ratio == 2.0
