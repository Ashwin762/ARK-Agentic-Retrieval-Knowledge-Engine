"""
Deterministic (no mic, no TTS, no network) tests of the load-bearing
voice safety rule: a spoken "yes"/"no" is accepted as consent ONLY for
LOW/MEDIUM risk approvals. CRITICAL and HIGH never accept a spoken
decision -- tested both as a pure policy function (app.voice_approval)
and as the actual branch app.voice_client._handle_pending_approval takes
(spying that the spoken-consent machinery is never even invoked for a
high-risk approval).
"""

import app.voice_approval as va
import app.voice_client as vc


# ---------------------------------------------------------------------------
# Pure policy function
# ---------------------------------------------------------------------------
import pytest


@pytest.mark.parametrize("level", ["low", "medium", "LOW", "Medium", " low "])
def test_low_medium_accept_spoken_consent(level):
    assert va.accepts_spoken_consent(level) is True


@pytest.mark.parametrize("level", ["high", "critical", "HIGH", "CRITICAL", "", None, "unknown", 42])
def test_high_critical_and_unknown_never_accept_spoken_consent(level):
    assert va.accepts_spoken_consent(level) is False


def test_risk_level_enum_value_attribute_is_respected():
    class FakeRisk:
        value = "low"
    assert va.accepts_spoken_consent(FakeRisk()) is True

    class FakeRiskHigh:
        value = "critical"
    assert va.accepts_spoken_consent(FakeRiskHigh()) is False


def test_spoken_prompt_for_critical_never_invites_a_spoken_answer():
    approval = {"risk_level": "critical", "tool_name": "run_ui_sequence"}
    prompt = va.build_spoken_approval_prompt(approval, planned_action="press buttons in Calculator")
    assert "card on screen" in prompt
    assert "yes" not in prompt.lower().split("i can't")[0] or "say yes" not in prompt.lower()
    assert "say yes" not in prompt.lower()


def test_spoken_prompt_for_medium_invites_a_spoken_answer():
    approval = {"risk_level": "medium", "tool_name": "search_web"}
    prompt = va.build_spoken_approval_prompt(approval, planned_action="search the web")
    assert "say yes" in prompt.lower()


@pytest.mark.parametrize("text,expected", [
    ("yes", True), ("Yes please", True), ("yeah go ahead", True), ("sure", True),
    ("no", False), ("nope", False), ("no don't", False),
    ("", None), ("banana", None), ("maybe", None),
])
def test_parse_spoken_yes_no(text, expected):
    assert va.parse_spoken_yes_no(text) is expected


# ---------------------------------------------------------------------------
# The actual dispatch branch: a CRITICAL/HIGH approval must never reach
# the spoken-consent machinery at all.
# ---------------------------------------------------------------------------
def _make_approval(risk_level):
    return {"approval_id": "a1", "risk_level": risk_level, "tool_name": "run_ui_sequence", "arguments": {}}


def test_critical_approval_never_calls_spoken_consent_machinery(monkeypatch):
    calls = {"record": 0, "parse": 0, "approve": 0, "deny": 0, "await_visual": 0}

    monkeypatch.setattr(vc, "get_approval", lambda base_url, aid: _make_approval("critical"))
    monkeypatch.setattr(vc.voice_capture, "record_bounded_command", lambda *a, **k: calls.__setitem__("record", calls["record"] + 1))
    monkeypatch.setattr(vc.voice_approval, "parse_spoken_yes_no", lambda t: calls.__setitem__("parse", calls["parse"] + 1))
    monkeypatch.setattr(vc, "approve", lambda *a, **k: calls.__setitem__("approve", calls["approve"] + 1))
    monkeypatch.setattr(vc, "deny", lambda *a, **k: calls.__setitem__("deny", calls["deny"] + 1))
    monkeypatch.setattr(vc, "_await_visual_resolution", lambda *a, **k: calls.__setitem__("await_visual", calls["await_visual"] + 1))
    monkeypatch.setattr(vc.voice_tts, "speak", lambda *a, **k: None)
    monkeypatch.setattr(vc.voice_tts, "play_acknowledgment_chime", lambda *a, **k: None)

    task = {"task_id": "t1", "pending_approval_id": "a1"}
    vc._handle_pending_approval("http://x", task, {"steps": []})

    assert calls["record"] == 0, "a CRITICAL approval must never record a second spoken utterance"
    assert calls["parse"] == 0, "a CRITICAL approval must never parse a spoken yes/no"
    assert calls["approve"] == 0 and calls["deny"] == 0, "a CRITICAL approval must never be auto-decided by voice"
    assert calls["await_visual"] == 1, "a CRITICAL approval must route to the visual-only wait"


def test_high_approval_never_calls_spoken_consent_machinery(monkeypatch):
    monkeypatch.setattr(vc, "get_approval", lambda base_url, aid: _make_approval("high"))
    spy = {"record": 0}
    monkeypatch.setattr(vc.voice_capture, "record_bounded_command", lambda *a, **k: spy.__setitem__("record", spy["record"] + 1))
    monkeypatch.setattr(vc, "approve", lambda *a, **k: pytest.fail("must not auto-approve a HIGH-risk approval"))
    monkeypatch.setattr(vc, "deny", lambda *a, **k: pytest.fail("must not auto-deny a HIGH-risk approval"))
    monkeypatch.setattr(vc, "_await_visual_resolution", lambda *a, **k: None)
    monkeypatch.setattr(vc.voice_tts, "speak", lambda *a, **k: None)
    monkeypatch.setattr(vc.voice_tts, "play_acknowledgment_chime", lambda *a, **k: None)

    task = {"task_id": "t1", "pending_approval_id": "a1"}
    vc._handle_pending_approval("http://x", task, {"steps": []})
    assert spy["record"] == 0


def test_medium_approval_does_use_spoken_consent_machinery(monkeypatch):
    """Sanity/contrast: the SAME dispatch function, for medium risk, DOES
    record+parse+act on a spoken decision -- proving the critical/high
    tests above are testing a real branch, not a function that never
    calls these things at all."""
    import numpy as np

    monkeypatch.setattr(vc, "get_approval", lambda base_url, aid: _make_approval("medium"))
    monkeypatch.setattr(vc.voice_tts, "speak", lambda *a, **k: None)
    monkeypatch.setattr(vc.voice_tts, "play_acknowledgment_chime", lambda *a, **k: None)
    monkeypatch.setattr(vc.voice_tts, "play_stop_listening_chime", lambda *a, **k: None)
    monkeypatch.setattr(vc.voice_capture, "record_bounded_command", lambda *a, **k: np.zeros(1600, dtype=np.int16))
    monkeypatch.setattr(vc, "_save_temp_wav", lambda audio: "fake.wav")
    monkeypatch.setattr(vc, "_cleanup_temp_wav", lambda path: None)

    import app.audio_mode as audio_mode
    monkeypatch.setattr(audio_mode, "transcribe_audio", lambda path: {"success": True, "text": "yes"})

    approve_calls = []
    monkeypatch.setattr(vc, "approve", lambda base_url, aid: approve_calls.append(aid))
    monkeypatch.setattr(vc, "resume_task", lambda base_url, tid, aid: {"status": "completed", "result": {"final_answer": "done"}})

    task = {"task_id": "t1", "pending_approval_id": "a1"}
    vc._handle_pending_approval("http://x", task, {"steps": []})
    assert approve_calls == ["a1"]
