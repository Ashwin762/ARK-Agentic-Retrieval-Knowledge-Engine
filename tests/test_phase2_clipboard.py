"""
Mocked tests for app.clipboard_skills -- win32clipboard is mocked at
module level (sys.modules) so this runs without touching the real
system clipboard. The real clipboard round-trip was already verified
live, once, outside the test suite.
"""

import sys
import types

import pytest


@pytest.fixture
def fake_win32clipboard(monkeypatch):
    state = {"text": None, "open": False, "format_available": True}

    fake = types.ModuleType("win32clipboard")
    fake.CF_UNICODETEXT = 13

    def OpenClipboard():
        state["open"] = True

    def CloseClipboard():
        state["open"] = False

    def IsClipboardFormatAvailable(fmt):
        return state["format_available"]

    def GetClipboardData(fmt):
        return state["text"]

    def EmptyClipboard():
        state["text"] = None

    def SetClipboardData(fmt, data):
        state["text"] = data

    fake.OpenClipboard = OpenClipboard
    fake.CloseClipboard = CloseClipboard
    fake.IsClipboardFormatAvailable = IsClipboardFormatAvailable
    fake.GetClipboardData = GetClipboardData
    fake.EmptyClipboard = EmptyClipboard
    fake.SetClipboardData = SetClipboardData

    fake_win32con = types.ModuleType("win32con")
    fake_win32con.CF_UNICODETEXT = 13

    monkeypatch.setitem(sys.modules, "win32clipboard", fake)
    monkeypatch.setitem(sys.modules, "win32con", fake_win32con)
    return state


def test_read_write_round_trip(fake_win32clipboard):
    import app.clipboard_skills as clipboard_skills

    assert clipboard_skills.write_clipboard("hello ARK") == {"written_length": 9}
    assert clipboard_skills.read_clipboard() == "hello ARK"


def test_read_returns_empty_string_when_no_text_format(fake_win32clipboard):
    import app.clipboard_skills as clipboard_skills

    fake_win32clipboard["format_available"] = False
    assert clipboard_skills.read_clipboard() == ""


def test_write_rejects_non_string_and_oversized(fake_win32clipboard):
    import app.clipboard_skills as clipboard_skills

    with pytest.raises(ValueError):
        clipboard_skills.write_clipboard(12345)
    with pytest.raises(ValueError):
        clipboard_skills.write_clipboard("x" * (clipboard_skills.MAX_WRITE_LENGTH + 1))
