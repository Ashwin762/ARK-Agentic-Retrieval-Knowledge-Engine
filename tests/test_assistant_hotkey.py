"""
M11: hotkey parsing and the hotkey -> controller -> Agent Runtime call path,
with a fake user32 (no real Win32 hook, no mic, no network).
"""

import time

import pytest

from ark.assistant import hotkey as hk
from ark.assistant.controller import AssistantController
from ark.assistant.turn_log import TurnLogger
from tests.test_assistant_controller import FakeClient, FakeRecorder, FakeSTT, FakeTTS, FakeUI


def test_parse_hotkey_default_combo():
    assert hk.parse_hotkey("ctrl+alt+space") == (hk.MOD_CONTROL | hk.MOD_ALT, 0x20)


@pytest.mark.parametrize("combo,expected", [
    ("Ctrl+Shift+F9", (hk.MOD_CONTROL | hk.MOD_SHIFT, 0x78)),
    ("alt+v", (hk.MOD_ALT, ord("V"))),
    ("win+ctrl+1", (hk.MOD_WIN | hk.MOD_CONTROL, ord("1"))),
])
def test_parse_hotkey_variants(combo, expected):
    assert hk.parse_hotkey(combo) == expected


@pytest.mark.parametrize("bad", ["space", "ctrl+alt", "ctrl+a+b", "ctrl+banana", ""])
def test_parse_hotkey_rejects_bad_combos(bad):
    with pytest.raises(ValueError):
        hk.parse_hotkey(bad)


class FakeUser32:
    """Delivers one WM_HOTKEY, then WM_QUIT. Key reads as released."""

    def __init__(self, register_ok=True):
        self.register_ok = register_ok
        self.registered = []
        self.unregistered = 0
        self._delivered = False

    def RegisterHotKey(self, hwnd, hotkey_id, mods, vk):
        self.registered.append((hotkey_id, mods, vk))
        return 1 if self.register_ok else 0

    def UnregisterHotKey(self, hwnd, hotkey_id):
        self.unregistered += 1
        return 1

    def GetMessageW(self, msg_ref, hwnd, lo, hi):
        if self._delivered:
            return 0
        msg = msg_ref._obj
        msg.message = hk.WM_HOTKEY
        msg.wParam = hk.HOTKEY_ID
        self._delivered = True
        return 1

    def GetAsyncKeyState(self, vk):
        return 0

    def PostThreadMessageW(self, *args):
        return 1


class FakeKernel32:
    def GetCurrentThreadId(self):
        return 1234


def test_hotkey_press_drives_a_full_runtime_call(tmp_path):
    client = FakeClient()
    tts = FakeTTS()
    controller = AssistantController(client=client, recorder=FakeRecorder(), stt=FakeSTT("summarize my meeting notes"),
                                     tts=tts, ui=FakeUI(), turn_logger=TurnLogger(str(tmp_path / "a.jsonl")))
    user32 = FakeUser32()
    listener = hk.HotkeyListener("ctrl+alt+space", controller.on_hotkey, user32=user32, kernel32=FakeKernel32())
    listener.start()

    deadline = time.time() + 5
    while not tts.spoken and time.time() < deadline:
        time.sleep(0.01)

    assert user32.registered == [(hk.HOTKEY_ID, hk.MOD_CONTROL | hk.MOD_ALT | hk.MOD_NOREPEAT, 0x20)]
    assert client.calls == [("route_intent", "summarize my meeting notes"), ("submit_task", "summarize my meeting notes")]
    assert tts.spoken == ["Done it."]
    assert user32.unregistered == 1


def test_hotkey_held_by_another_app_fails_loudly():
    listener = hk.HotkeyListener("ctrl+alt+space", lambda is_held: None,
                                 user32=FakeUser32(register_ok=False), kernel32=FakeKernel32())
    with pytest.raises(hk.HotkeyUnavailableError, match="another app already owns it"):
        listener.start()
