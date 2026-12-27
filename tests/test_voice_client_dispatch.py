"""
Deterministic (no mic, no TTS, no network) tests of app.voice_client's
dispatch logic:
  - an empty/garbage transcript is never forwarded to /route-intent;
  - handle_transcript's spoken confirmation (via voice_intent) is built
    from the routed/planned action, confirmed end-to-end through the
    actual dispatch function with a mocked backend whose PLAN disagrees
    with the raw transcript.
"""

import pytest

import app.voice_client as vc


# ---------------------------------------------------------------------------
# Empty/garbage transcript gating
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("text", ["", "   ", "\n", ".", "...", "!?", None, 123])
def test_unusable_transcripts_are_rejected(text):
    assert vc.is_transcript_usable(text) is False


@pytest.mark.parametrize("text", ["ok", "yes", "search the web for cats", "  hello  "])
def test_usable_transcripts_are_accepted(text):
    assert vc.is_transcript_usable(text) is True


def test_run_voice_client_never_calls_route_intent_for_unusable_transcript(monkeypatch):
    """Exercises the ACTUAL gating in the real-mic loop path: when the
    transcription result is empty/garbage, route_intent must never be
    called. Mocks the mic/wake layers entirely (no real audio)."""
    import numpy as np

    calls = {"route_intent": 0}
    monkeypatch.setattr(vc, "route_intent", lambda *a, **k: calls.__setitem__("route_intent", calls["route_intent"] + 1))
    monkeypatch.setattr(vc, "_ensure_wake_model_loaded", lambda: object())
    monkeypatch.setattr(vc, "_wait_for_trigger", lambda model, **kwargs: None)
    monkeypatch.setattr(vc.voice_tts, "play_acknowledgment_chime", lambda: None)
    monkeypatch.setattr(vc.voice_tts, "play_stop_listening_chime", lambda: None)
    monkeypatch.setattr(vc.voice_tts, "speak", lambda *a, **k: None)
    monkeypatch.setattr(vc.voice_capture, "record_bounded_command", lambda *a, **k: np.zeros(100, dtype="int16"))
    monkeypatch.setattr(vc, "_save_temp_wav", lambda audio: "fake.wav")
    monkeypatch.setattr(vc, "_cleanup_temp_wav", lambda path: None)

    import app.audio_mode as audio_mode
    monkeypatch.setattr(audio_mode, "transcribe_audio", lambda path: {"success": True, "text": "   "})  # garbage

    # Run exactly one iteration of the loop body by making the second
    # trigger raise KeyboardInterrupt to stop the `while True`.
    call_count = {"n": 0}

    def trigger_once_then_stop(model, **kwargs):
        call_count["n"] += 1
        if call_count["n"] > 1:
            raise KeyboardInterrupt()

    monkeypatch.setattr(vc, "_wait_for_trigger", trigger_once_then_stop)

    vc.run_voice_client(base_url="http://x")
    assert calls["route_intent"] == 0, "an empty/garbage transcript must never reach route_intent"


def test_run_voice_client_calls_route_intent_for_a_real_transcript(monkeypatch):
    """Contrast case: a real transcript DOES reach route_intent -- proving
    the test above exercises a real gate, not a function that never calls
    route_intent at all."""
    import numpy as np

    calls = []
    monkeypatch.setattr(vc, "route_intent", lambda base_url, msg, has_attachment=False: (calls.append(msg), "chat")[1])
    monkeypatch.setattr(vc, "chat", lambda base_url, msg: {"message": "answer"})
    monkeypatch.setattr(vc, "_ensure_wake_model_loaded", lambda: object())
    monkeypatch.setattr(vc.voice_tts, "play_acknowledgment_chime", lambda: None)
    monkeypatch.setattr(vc.voice_tts, "play_stop_listening_chime", lambda: None)
    monkeypatch.setattr(vc.voice_tts, "speak", lambda *a, **k: None)
    monkeypatch.setattr(vc.voice_capture, "record_bounded_command", lambda *a, **k: np.zeros(100, dtype="int16"))
    monkeypatch.setattr(vc, "_save_temp_wav", lambda audio: "fake.wav")
    monkeypatch.setattr(vc, "_cleanup_temp_wav", lambda path: None)

    import app.audio_mode as audio_mode
    monkeypatch.setattr(audio_mode, "transcribe_audio", lambda path: {"success": True, "text": "what time is it"})

    call_count = {"n": 0}

    def trigger_once_then_stop(model, **kwargs):
        call_count["n"] += 1
        if call_count["n"] > 1:
            raise KeyboardInterrupt()

    monkeypatch.setattr(vc, "_wait_for_trigger", trigger_once_then_stop)

    vc.run_voice_client(base_url="http://x")
    assert calls == ["what time is it"]


# ---------------------------------------------------------------------------
# End-to-end: spoken confirmation reflects the plan, not the raw transcript
# ---------------------------------------------------------------------------
def test_handle_transcript_speaks_the_planned_action_not_the_raw_words(monkeypatch):
    spoken = []
    monkeypatch.setattr(vc.voice_tts, "speak", lambda text: spoken.append(text))

    raw_transcript = "delete the file"
    monkeypatch.setattr(vc, "route_intent", lambda base_url, msg, has_attachment=False: "agent")
    monkeypatch.setattr(vc, "submit_task", lambda base_url, goal: {
        "status": "completed",
        "result": {
            "plan": {"steps": [{"step_id": "s1", "description": "Search local files for budget report",
                                "tool_name": "discover_and_answer"}]},
            "final_answer": "Found it.",
        },
    })

    vc.handle_transcript("http://x", raw_transcript)

    assert any("Search local files for budget report" in s for s in spoken), spoken
    assert not any(raw_transcript in s for s in spoken), \
        f"the spoken confirmation must not just echo the raw transcript: {spoken}"
    assert any("Found it." in s for s in spoken)
