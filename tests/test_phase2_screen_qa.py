"""
Mocked tests for app.screen_qa -- app.screen_capture.capture_screen_png
and app.model_gateway.describe_image_bytes are both monkeypatched so no
real screen is captured and no real Groq call is made. The real
capture+PNG-encode+vision pipeline was verified live, once, outside
the test suite (a real screen was captured, decoded, and validated as
a genuine PNG) -- see docs/SIRI_ROADMAP.md's Phase 2 report.
"""

import pytest

import app.screen_qa as screen_qa


@pytest.fixture
def mocked_capture_and_vision(monkeypatch):
    calls = {"captured": False, "asked": None}

    def fake_capture():
        calls["captured"] = True
        return b"FAKE_PNG_BYTES"

    def fake_describe_image_bytes(image_bytes, mime_type="image/png", question=None):
        calls["asked"] = question
        assert image_bytes == b"FAKE_PNG_BYTES"
        return "There is a code editor open."

    monkeypatch.setattr("app.screen_capture.capture_screen_png", fake_capture)
    monkeypatch.setattr("app.model_gateway.describe_image_bytes", fake_describe_image_bytes)
    monkeypatch.setattr(screen_qa, "_foreground_process_image", lambda: "notepad.exe")
    return calls


def test_ask_about_screen_happy_path(mocked_capture_and_vision):
    result = screen_qa.ask_about_screen("what is open?")
    assert result == {"answer": "There is a code editor open."}
    assert mocked_capture_and_vision["captured"] is True
    assert mocked_capture_and_vision["asked"] == "what is open?"


def test_ask_about_screen_rejects_empty_question(mocked_capture_and_vision):
    with pytest.raises(ValueError):
        screen_qa.ask_about_screen("")
    assert mocked_capture_and_vision["captured"] is False  # never even attempted a capture


def test_ask_about_screen_rejects_oversized_question(mocked_capture_and_vision):
    with pytest.raises(ValueError):
        screen_qa.ask_about_screen("x" * (screen_qa.MAX_QUESTION_LENGTH + 1))


@pytest.mark.parametrize("process", ["consent.exe", "logonui.exe", "winlogon.exe", "credentialuibroker.exe"])
def test_hard_denied_credential_processes_block_capture(monkeypatch, process):
    monkeypatch.setattr(screen_qa, "_foreground_process_image", lambda: process)
    captured = {"happened": False}
    monkeypatch.setattr("app.screen_capture.capture_screen_png", lambda: captured.update(happened=True))
    with pytest.raises(RuntimeError):
        screen_qa.ask_about_screen("what is on screen?")
    assert captured["happened"] is False


def test_configurable_denylist_blocks_capture(monkeypatch):
    monkeypatch.setattr(screen_qa, "_foreground_process_image", lambda: "keepass.exe")
    from app.screen_capture_denylist_config import load_screen_capture_denylist
    assert "keepass.exe" in load_screen_capture_denylist()  # real default, not mocked
    with pytest.raises(RuntimeError):
        screen_qa.ask_about_screen("what is on screen?")


def test_configurable_denylist_is_human_editable_and_additive(monkeypatch):
    """A human-added entry not in the shipped defaults is honored too."""
    monkeypatch.setattr("app.screen_capture_denylist_config.load_screen_capture_denylist", lambda: ["mybank.exe"])
    monkeypatch.setattr(screen_qa, "_foreground_process_image", lambda: "mybank.exe")
    with pytest.raises(RuntimeError):
        screen_qa.ask_about_screen("what is on screen?")


def test_unresolvable_foreground_process_is_not_treated_as_a_denial(monkeypatch):
    """An unresolvable (elevated/protected) foreground process is a frequent, mundane condition -- must not fail closed."""
    monkeypatch.setattr(screen_qa, "_foreground_process_image", lambda: "")
    assert screen_qa._screen_capture_denial_reason() == ""


def test_image_bytes_are_never_part_of_the_returned_result(mocked_capture_and_vision):
    """The tool's own result dict must never leak the raw image bytes it captured."""
    result = screen_qa.ask_about_screen("describe this")
    assert "FAKE_PNG_BYTES" not in str(result)
    assert set(result.keys()) == {"answer"}
