"""
Deterministic (zero-LLM) tests of app.fast_path_extractors -- including
the EXACT example_phrases already registered on each tool's
ToolDefinition in app.tool_registry (so these tests catch a real
extractor regression against phrasing ARK's own tool descriptions
promise should work), plus ambiguous cases that must return None so the
caller falls back further (structured-extraction LLM call, then the
full planner).
"""

from datetime import datetime, timezone

import app.fast_path_extractors as fpe


# ---------------------------------------------------------------------------
# set_system_volume -- real example_phrases from build_set_system_volume_tool
# ---------------------------------------------------------------------------
def test_volume_to_30():
    assert fpe.extract_set_system_volume("volume to 30") == {"percent": 30}


def test_set_volume_to_50_percent():
    assert fpe.extract_set_system_volume("set volume to 50 percent") == {"percent": 50}


def test_volume_without_a_number_is_ambiguous():
    assert fpe.extract_set_system_volume("turn the volume up") is None
    assert fpe.extract_set_system_volume("lower the volume") is None


def test_volume_out_of_range_is_rejected():
    assert fpe.extract_set_system_volume("set volume to 150") is None


def test_mute_phrase_is_not_claimed_by_volume_extractor():
    assert fpe.extract_set_system_volume("mute the volume") is None


def test_no_volume_keyword_returns_none():
    assert fpe.extract_set_system_volume("open notepad") is None


# ---------------------------------------------------------------------------
# set_volume_mute
# ---------------------------------------------------------------------------
def test_mute():
    assert fpe.extract_set_volume_mute("mute the volume") == {"muted": True}


def test_unmute():
    assert fpe.extract_set_volume_mute("unmute") == {"muted": False}


def test_no_mute_keyword_returns_none():
    assert fpe.extract_set_volume_mute("volume to 30") is None


# ---------------------------------------------------------------------------
# create_note
# ---------------------------------------------------------------------------
def test_add_a_note_saying():
    assert fpe.extract_create_note("add a note saying buy milk") == {"text": "buy milk"}


def test_create_note_colon():
    assert fpe.extract_create_note("create a note: call the dentist") == {"text": "call the dentist"}


def test_write_a_todo():
    assert fpe.extract_create_note("write a to-do to pack for the trip") == {"text": "pack for the trip"}


def test_unrecognized_note_phrasing_returns_none():
    assert fpe.extract_create_note("add milk to my list") is None


# ---------------------------------------------------------------------------
# create_reminder -- real example_phrases from build_create_reminder_tool
# ---------------------------------------------------------------------------
_FIXED_NOW = datetime(2026, 1, 1, 12, 0, 0, tzinfo=timezone.utc)


def test_set_a_timer_for_10_minutes():
    result = fpe.extract_create_reminder("set a timer for 10 minutes", now=_FIXED_NOW)
    assert result is not None
    assert result["fire_at"] == "2026-01-01T12:10:00+00:00"
    assert result["text"] == "Timer"


def test_remind_me_in_2_minutes_to_drink_water():
    result = fpe.extract_create_reminder("remind me in 2 minutes to drink water", now=_FIXED_NOW)
    assert result == {"text": "drink water", "fire_at": "2026-01-01T12:02:00+00:00"}


def test_set_a_5_minute_timer():
    result = fpe.extract_create_reminder("set a 5 minute timer", now=_FIXED_NOW)
    assert result["fire_at"] == "2026-01-01T12:05:00+00:00"


def test_remind_me_in_an_hour_to_check_the_oven():
    result = fpe.extract_create_reminder("remind me in an hour to check the oven", now=_FIXED_NOW)
    assert result == {"text": "check the oven", "fire_at": "2026-01-01T13:00:00+00:00"}


def test_absolute_time_phrasing_is_ambiguous_and_returns_none():
    """'remind me to call mom at 5' and 'set a reminder for tomorrow
    morning' are real example_phrases on this tool, but have no
    reliably-parseable ABSOLUTE time without real date reasoning (which
    5? AM or PM? tomorrow relative to what boundary?) -- correctly left
    for the structured-extraction LLM call / full planner, not guessed."""
    assert fpe.extract_create_reminder("remind me to call mom at 5", now=_FIXED_NOW) is None
    assert fpe.extract_create_reminder("set a reminder for tomorrow morning", now=_FIXED_NOW) is None


# ---------------------------------------------------------------------------
# list_reminders
# ---------------------------------------------------------------------------
def test_list_reminders_always_returns_empty_args():
    assert fpe.extract_list_reminders("what are my reminders") == {}
    assert fpe.extract_list_reminders("anything at all") == {}


# ---------------------------------------------------------------------------
# open_url
# ---------------------------------------------------------------------------
def test_open_bare_domain_upgrades_to_https():
    assert fpe.extract_open_url("open youtube.com") == {"url": "https://youtube.com"}


def test_open_explicit_https_url():
    assert fpe.extract_open_url("open https://example.com/page") == {"url": "https://example.com/page"}


def test_open_explicit_http_url_is_left_ambiguous():
    assert fpe.extract_open_url("open http://example.com") is None


def test_no_url_in_goal_returns_none():
    assert fpe.extract_open_url("open notepad") is None


def test_trailing_punctuation_is_stripped():
    assert fpe.extract_open_url("please open youtube.com.") == {"url": "https://youtube.com"}


# ---------------------------------------------------------------------------
# try_rule_based_extraction -- the dispatch table
# ---------------------------------------------------------------------------
def test_dispatch_routes_to_the_right_extractor():
    assert fpe.try_rule_based_extraction("set_system_volume", "volume to 30") == {"percent": 30}


def test_dispatch_unknown_tool_returns_none():
    assert fpe.try_rule_based_extraction("search_web", "volume to 30") is None


def test_dispatch_never_raises_on_extractor_exception(monkeypatch):
    def _broken(goal):
        raise RuntimeError("boom")
    monkeypatch.setitem(fpe.RULE_BASED_EXTRACTORS, "set_system_volume", _broken)
    assert fpe.try_rule_based_extraction("set_system_volume", "volume to 30") is None
