"""
Window-specific approval binding for invoke_ui_element/set_ui_value --
closes the gap where an approval was bound only to an app_id (a LOGICAL
app identity), not to the live WINDOW INSTANCE a human actually saw when
approving. Covers the three scenarios called out in docs/CORE_RESEARCH.md:
  1. Two matching windows -> refused BEFORE any approval is created.
  2. A window that changes title between approval and execution -> refused.
  3. A replayed approval retargeted onto a different window (same app,
     different instance) -> refused.
Plus direct tests of the enrichment helper (app.desktop_input.
bind_window_identity_if_needed) that makes this possible.

All UIA interaction is mocked, same style as tests/test_desktop_input_gates.py
-- no real Windows UI Automation, no real LLM calls, fast suite.
"""

import pytest

import app.desktop_input as di
from app.tool_registry import _desktop_input_action_pre_check


class _FakeWindow:
    def __init__(self, hwnd, title, win_class="Notepad"):
        self._hwnd = hwnd
        self.CurrentName = title
        self.CurrentClassName = win_class

    @property
    def CurrentNativeWindowHandle(self):
        return self._hwnd


class _FakeUIA:
    """Just enough UIA constant surface for the 'invoke' re-validation path."""
    UIA_InvokePatternId = 1
    IUIAutomationInvokePattern = object()


class _FakeInvokePattern:
    def Invoke(self):
        pass


class _FakeRawPattern:
    def QueryInterface(self, iface):
        return _FakeInvokePattern()


class _FakeActionElement:
    """A minimal real-shaped actionable element (enabled, supports Invoke)."""
    def __init__(self):
        self.CurrentIsEnabled = True
        self.CurrentAutomationId = "save"
        self.CurrentName = "Save"
        self.CurrentControlType = 50000

    def GetCurrentPattern(self, pattern_id):
        return _FakeRawPattern()

    def GetRuntimeId(self):
        return (1, 2, 3)


# ---------------------------------------------------------------------------
# 1. Two matching windows -> refused BEFORE any approval is created
# ---------------------------------------------------------------------------
def test_ambiguous_target_refused_before_approval_is_created(monkeypatch):
    w1 = _FakeWindow(111, "report.txt - Notepad")
    w2 = _FakeWindow(222, "other.txt - Notepad")
    monkeypatch.setattr(di, "_uia", lambda: (object(), object()))
    monkeypatch.setattr(di, "_matching_top_windows", lambda iuia, UIA, image: [w1, w2])
    monkeypatch.setattr("app.input_target_apps_config.get_input_target_app",
                        lambda app_id: {"id": app_id, "label": "Notepad", "process_image": "notepad.exe", "added_at": ""})
    monkeypatch.setattr("app.desktop_input_safety.is_input_target_hard_denied", lambda img, wc=None: (False, ""))

    denied, reason = _desktop_input_action_pre_check({"app_id": "notepad", "automation_id": "save"})
    assert denied is True
    assert "2 live windows" in reason
    assert "ambiguous" in reason.lower()


def test_single_window_not_refused_by_action_pre_check(monkeypatch):
    w1 = _FakeWindow(111, "report.txt - Notepad")
    monkeypatch.setattr(di, "_uia", lambda: (object(), object()))
    monkeypatch.setattr(di, "_matching_top_windows", lambda iuia, UIA, image: [w1])
    monkeypatch.setattr("app.input_target_apps_config.get_input_target_app",
                        lambda app_id: {"id": app_id, "label": "Notepad", "process_image": "notepad.exe", "added_at": ""})
    monkeypatch.setattr("app.desktop_input_safety.is_input_target_hard_denied", lambda img, wc=None: (False, ""))

    denied, reason = _desktop_input_action_pre_check({"app_id": "notepad", "automation_id": "save"})
    assert denied is False


# ---------------------------------------------------------------------------
# bind_window_identity_if_needed -- the enrichment helper itself
# ---------------------------------------------------------------------------
def test_bind_window_identity_enriches_arguments_for_single_window(monkeypatch):
    w1 = _FakeWindow(111, "report.txt - Notepad", "Notepad")
    monkeypatch.setattr(di, "_uia", lambda: (object(), object()))
    monkeypatch.setattr(di, "_matching_top_windows", lambda iuia, UIA, image: [w1])
    monkeypatch.setattr("app.input_target_apps_config.get_input_target_app",
                        lambda app_id: {"id": app_id, "label": "Notepad", "process_image": "notepad.exe", "added_at": ""})

    args = {"app_id": "notepad", "automation_id": "save"}
    di.bind_window_identity_if_needed("invoke_ui_element", args)
    assert args["window_hwnd"] == 111
    assert args["window_title"] == "report.txt - Notepad"
    assert args["window_class"] == "Notepad"


def test_bind_window_identity_is_noop_for_other_tools(monkeypatch):
    monkeypatch.setattr(di, "_matching_top_windows", lambda *a, **k: (_ for _ in ()).throw(AssertionError("must not run")))
    args = {"app_id": "notepad"}
    di.bind_window_identity_if_needed("ask_document", args)
    assert "window_hwnd" not in args


def test_bind_window_identity_is_idempotent(monkeypatch):
    """A step's arguments are reused unchanged across the ASK pass and the
    later approved resume -- re-resolving on resume could silently rebind
    to a DIFFERENT live window. Must never re-resolve once already bound."""
    calls = []

    def _matching(iuia, UIA, image):
        calls.append(1)
        return [_FakeWindow(999, "different.txt - Notepad")]

    monkeypatch.setattr(di, "_uia", lambda: (object(), object()))
    monkeypatch.setattr(di, "_matching_top_windows", _matching)
    monkeypatch.setattr("app.input_target_apps_config.get_input_target_app",
                        lambda app_id: {"id": app_id, "label": "Notepad", "process_image": "notepad.exe", "added_at": ""})

    args = {"app_id": "notepad", "window_hwnd": 111, "window_title": "report.txt - Notepad", "window_class": "Notepad"}
    di.bind_window_identity_if_needed("invoke_ui_element", args)
    assert args["window_hwnd"] == 111, "must not have been overwritten"
    assert not calls, "must not re-resolve a live window once already bound"


def test_bind_window_identity_noop_when_ambiguous(monkeypatch):
    monkeypatch.setattr(di, "_uia", lambda: (object(), object()))
    monkeypatch.setattr(di, "_matching_top_windows", lambda iuia, UIA, image: [_FakeWindow(1, "a"), _FakeWindow(2, "b")])
    monkeypatch.setattr("app.input_target_apps_config.get_input_target_app",
                        lambda app_id: {"id": app_id, "label": "Notepad", "process_image": "notepad.exe", "added_at": ""})
    args = {"app_id": "notepad"}
    di.bind_window_identity_if_needed("invoke_ui_element", args)
    assert "window_hwnd" not in args


# ---------------------------------------------------------------------------
# 2. A window that changes title between approval and execution -> refused
# ---------------------------------------------------------------------------
def test_title_changed_since_approval_is_refused(monkeypatch):
    # Same hwnd as approval time (111), but its title is now different --
    # e.g. the user opened a different file in the same window, or ARK's
    # own earlier step in this task changed what the window shows.
    live_window = _FakeWindow(111, "confidential_other_file.txt - Notepad")
    monkeypatch.setattr(di, "_uia", lambda: (object(), object()))
    monkeypatch.setattr(di, "_matching_top_windows", lambda iuia, UIA, image: [live_window])
    monkeypatch.setattr("app.input_target_apps_config.get_input_target_app",
                        lambda app_id: {"id": app_id, "label": "Notepad", "process_image": "notepad.exe", "added_at": ""})

    with pytest.raises(di.TargetWindowChanged) as exc:
        di._revalidate_target("notepad", "save", "", kind="invoke",
                               expected_hwnd=111, expected_title="report.txt - Notepad")
    assert "title changed" in str(exc.value).lower()
    assert "report.txt - notepad" in str(exc.value).lower()


def test_title_unchanged_since_approval_proceeds(monkeypatch):
    live_window = _FakeWindow(111, "report.txt - Notepad")
    save_btn = _FakeActionElement()
    monkeypatch.setattr(di, "_uia", lambda: (object(), _FakeUIA))
    monkeypatch.setattr(di, "_matching_top_windows", lambda iuia, UIA, image: [live_window])
    monkeypatch.setattr(di, "_count_tab_items", lambda iuia, UIA, window: 1)
    monkeypatch.setattr(di, "_find_element", lambda iuia, UIA, window, autoid, name: save_btn)
    monkeypatch.setattr(di, "_owning_image", lambda el: "notepad.exe")
    monkeypatch.setattr(di, "_is_password", lambda UIA, el: False)
    monkeypatch.setattr("app.input_target_apps_config.get_input_target_app",
                        lambda app_id: {"id": app_id, "label": "Notepad", "process_image": "notepad.exe", "added_at": ""})
    monkeypatch.setattr("app.desktop_input_safety.is_input_target_hard_denied", lambda img, wc=None: (False, ""))

    el, pattern, identity = di._revalidate_target(
        "notepad", "save", "", kind="invoke", expected_hwnd=111, expected_title="report.txt - Notepad")
    assert el is save_btn


# ---------------------------------------------------------------------------
# 3. A replayed approval retargeted onto a different window -> refused
# ---------------------------------------------------------------------------
def test_replayed_approval_on_different_window_is_refused(monkeypatch):
    """The window approved (hwnd=111) was closed; a NEW window of the same
    app (hwnd=333, a different instance -- e.g. the user closed report.txt
    and opened a fresh, unrelated document) is now the only live window of
    notepad.exe. Without hwnd-binding, the old len()==1-based check would
    silently accept this new window. With binding, it must refuse."""
    new_window = _FakeWindow(333, "unrelated_new_file.txt - Notepad")
    monkeypatch.setattr(di, "_uia", lambda: (object(), object()))
    monkeypatch.setattr(di, "_matching_top_windows", lambda iuia, UIA, image: [new_window])
    monkeypatch.setattr("app.input_target_apps_config.get_input_target_app",
                        lambda app_id: {"id": app_id, "label": "Notepad", "process_image": "notepad.exe", "added_at": ""})

    with pytest.raises(di.TargetWindowChanged) as exc:
        di._revalidate_target("notepad", "save", "", kind="invoke",
                               expected_hwnd=111, expected_title="report.txt - Notepad")
    assert "111" in str(exc.value)
    assert "no longer open" in str(exc.value)


def test_replayed_approval_when_bound_window_fully_closed(monkeypatch):
    """The bound window is gone entirely (zero live windows of the app at
    all) -- still refused via the same hwnd-not-found path."""
    monkeypatch.setattr(di, "_uia", lambda: (object(), object()))
    monkeypatch.setattr(di, "_matching_top_windows", lambda iuia, UIA, image: [])
    monkeypatch.setattr("app.input_target_apps_config.get_input_target_app",
                        lambda app_id: {"id": app_id, "label": "Notepad", "process_image": "notepad.exe", "added_at": ""})

    with pytest.raises(di.TargetWindowChanged):
        di._revalidate_target("notepad", "save", "", kind="invoke",
                               expected_hwnd=111, expected_title="report.txt - Notepad")


# ---------------------------------------------------------------------------
# Back-compat: no binding supplied -> unchanged pre-existing behavior
# ---------------------------------------------------------------------------
def test_no_binding_supplied_falls_back_to_prior_behavior(monkeypatch):
    """expected_hwnd=None (e.g. an older/unenriched arguments dict) must
    behave exactly as before this change: single live window -> proceed."""
    live_window = _FakeWindow(111, "report.txt - Notepad")
    btn = _FakeActionElement()
    monkeypatch.setattr(di, "_uia", lambda: (object(), _FakeUIA))
    monkeypatch.setattr(di, "_matching_top_windows", lambda iuia, UIA, image: [live_window])
    monkeypatch.setattr(di, "_count_tab_items", lambda iuia, UIA, window: 1)
    monkeypatch.setattr(di, "_find_element", lambda iuia, UIA, window, autoid, name: btn)
    monkeypatch.setattr(di, "_owning_image", lambda el: "notepad.exe")
    monkeypatch.setattr(di, "_is_password", lambda UIA, el: False)
    monkeypatch.setattr("app.input_target_apps_config.get_input_target_app",
                        lambda app_id: {"id": app_id, "label": "Notepad", "process_image": "notepad.exe", "added_at": ""})
    monkeypatch.setattr("app.desktop_input_safety.is_input_target_hard_denied", lambda img, wc=None: (False, ""))

    el, pattern, identity = di._revalidate_target("notepad", "save", "", kind="invoke")
    assert el is btn
