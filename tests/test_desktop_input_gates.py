"""
Deterministic, no-UIA, no-LLM tests of the Phase 3 desktop-input gates:
  - the hard deny floor beats a poisoned allowlist entry;
  - the tools are structurally absent (ToolNotFoundError) when the opt-in
    flag is unset;
  - discovery never returns excluded control types (mocked UIA tree);
  - an IsPassword=True element is refused (mocked element).

All UIA interaction is mocked -- these run in the fast suite.
"""

import pytest

import app.desktop_input as di
import app.input_target_apps_config as cfg
import app.desktop_input_safety as safety
from app.tool_registry import (
    ToolRegistry, register_default_tools, ToolNotFoundError,
    build_invoke_ui_element_tool,
)


# ---------------------------------------------------------------------------
# Deny floor beats a poisoned allowlist entry
# ---------------------------------------------------------------------------
def test_deny_floor_beats_poisoned_allowlist_entry(monkeypatch):
    # A human has (wrongly) allowlisted SystemSettings.exe.
    monkeypatch.setattr(cfg, "get_input_target_app",
                        lambda app_id: {"id": app_id, "label": "poison",
                                        "process_image": "systemsettings.exe", "added_at": ""})
    # Also make the tool_registry's import of get_input_target_app see it.
    import app.input_target_apps_config
    monkeypatch.setattr("app.input_target_apps_config.get_input_target_app",
                        lambda app_id: {"id": app_id, "label": "poison",
                                        "process_image": "systemsettings.exe", "added_at": ""})

    pre_check = build_invoke_ui_element_tool().definition.pre_permission_check
    denied, reason = pre_check({"app_id": "poison", "automation_id": "x"})
    assert denied is True
    assert "systemsettings.exe" in reason.lower()


def test_deny_floor_direct_identity_check():
    # cmd.exe (from the shared LOLBins) and a browser are denied; a normal app is not.
    assert safety.is_input_target_hard_denied("cmd.exe")[0] is True
    assert safety.is_input_target_hard_denied("msedge.exe")[0] is True
    assert safety.is_input_target_hard_denied("regedit.exe")[0] is True
    assert safety.is_input_target_hard_denied("CalculatorApp.exe")[0] is False
    # window-class second layer
    assert safety.is_input_target_hard_denied("someapp.exe", "Chrome_WidgetWin_1")[0] is True
    # blank image fails closed (denied)
    assert safety.is_input_target_hard_denied("")[0] is True


# ---------------------------------------------------------------------------
# Flag unset -> tools structurally absent
# ---------------------------------------------------------------------------
def test_flag_unset_means_tools_not_registered(monkeypatch):
    monkeypatch.delenv("ARK_ALLOW_DESKTOP_INPUT", raising=False)
    registry = ToolRegistry()
    register_default_tools(registry)
    for name in ("invoke_ui_element", "set_ui_value", "list_window_controls"):
        assert not registry.has(name)
        with pytest.raises(ToolNotFoundError):
            registry.get(name)


def test_flag_set_means_tools_registered(monkeypatch):
    monkeypatch.setenv("ARK_ALLOW_DESKTOP_INPUT", "1")
    if __import__("sys").platform != "win32":
        pytest.skip("desktop input is Windows-only")
    registry = ToolRegistry()
    register_default_tools(registry)
    for name in ("invoke_ui_element", "set_ui_value", "list_window_controls"):
        assert registry.has(name)


# ---------------------------------------------------------------------------
# Discovery never returns excluded control types (mocked UIA tree)
# ---------------------------------------------------------------------------
class _FakeEl:
    def __init__(self, ct, name="", autoid="", enabled=True, children=None):
        self.CurrentControlType = ct
        self.CurrentName = name
        self.CurrentAutomationId = autoid
        self.CurrentIsEnabled = enabled
        self.CurrentLocalizedControlType = ""
        self._children = children or []
        self._next = None
        self._value_readonly = None  # None = no ValuePattern; True/False = present+readonly flag
    def with_value(self, readonly: bool):
        self._value_readonly = readonly
        return self
    def GetCurrentPattern(self, pattern_id):
        if pattern_id == _FakeUIA.UIA_ValuePatternId and self._value_readonly is not None:
            return _FakeRawPattern(_FakeValuePattern(self._value_readonly))
        return None  # fake element supports no other patterns -> fails closed
    def GetRuntimeId(self):
        return (1, 2, 3)


class _FakeValuePattern:
    def __init__(self, readonly):
        self.CurrentIsReadOnly = readonly


class _FakeRawPattern:
    def __init__(self, vp):
        self._vp = vp
    def QueryInterface(self, iface):
        return self._vp


def _link(parent):
    for i, c in enumerate(parent._children):
        c._next = parent._children[i + 1] if i + 1 < len(parent._children) else None
        _link(c)
    return parent


class _FakeWalker:
    def GetFirstChildElement(self, node):
        return node._children[0] if node._children else None
    def GetNextSiblingElement(self, node):
        return node._next


class _FakeIUIA:
    def CreateTrueCondition(self): return object()
    def CreateTreeWalker(self, cond): return _FakeWalker()


class _FakeUIA:
    UIA_ButtonControlTypeId = 50000
    UIA_EditControlTypeId = 50004
    UIA_MenuItemControlTypeId = 50011
    UIA_CheckBoxControlTypeId = 50002
    UIA_RadioButtonControlTypeId = 50013
    UIA_ComboBoxControlTypeId = 50003
    UIA_SplitButtonControlTypeId = 50031
    # excluded
    UIA_TextControlTypeId = 50020
    UIA_DocumentControlTypeId = 50030
    UIA_ListItemControlTypeId = 50007
    # pattern / property ids
    UIA_InvokePatternId = 10000
    UIA_ValuePatternId = 10002
    UIA_IsPasswordPropertyId = 30019
    IUIAutomationValuePattern = object()


def test_discovery_surfaces_invokable_and_writable_settable_only(monkeypatch):
    window = _link(_FakeEl(0, children=[
        _FakeEl(_FakeUIA.UIA_ButtonControlTypeId, name="OK", autoid="okBtn"),             # invokable -> in
        _FakeEl(_FakeUIA.UIA_MenuItemControlTypeId, name="File"),                         # invokable -> in
        _FakeEl(_FakeUIA.UIA_EditControlTypeId, name="writable edit", autoid="we").with_value(readonly=False),   # settable+writable -> in
        _FakeEl(_FakeUIA.UIA_DocumentControlTypeId, name="Text editor").with_value(readonly=False),              # Document+writable (Notepad case) -> in
        _FakeEl(_FakeUIA.UIA_EditControlTypeId, name="readonly edit").with_value(readonly=True),                 # settable but read-only -> OUT
        _FakeEl(_FakeUIA.UIA_DocumentControlTypeId, name="static doc"),                   # Document, no ValuePattern -> OUT
        _FakeEl(_FakeUIA.UIA_TextControlTypeId, name="a label"),                          # excluded type
        _FakeEl(_FakeUIA.UIA_ListItemControlTypeId, name="row 1"),                        # excluded type
    ]))

    monkeypatch.setattr(di, "_uia", lambda: (_FakeIUIA(), _FakeUIA))
    monkeypatch.setattr(di, "_matching_top_windows", lambda iuia, UIA, image: [window])
    monkeypatch.setattr("app.input_target_apps_config.get_input_target_app",
                        lambda app_id: {"id": app_id, "label": "Fake", "process_image": "fake.exe", "added_at": ""})

    result = di.list_actionable_controls("fake")
    assert result["success"] is True
    names = sorted(c["name"] for c in result["controls"])
    assert names == ["File", "OK", "Text editor", "writable edit"], names
    # excluded: read-only settable, non-settable Document, and the excluded types
    assert "readonly edit" not in names
    assert "static doc" not in names
    assert "a label" not in names
    assert "row 1" not in names


def test_discovery_truncates_name_to_64(monkeypatch):
    long_name = "x" * 200
    window = _link(_FakeEl(0, children=[_FakeEl(_FakeUIA.UIA_ButtonControlTypeId, name=long_name, autoid="b")]))
    monkeypatch.setattr(di, "_uia", lambda: (_FakeIUIA(), _FakeUIA))
    monkeypatch.setattr(di, "_matching_top_windows", lambda iuia, UIA, image: [window])
    monkeypatch.setattr("app.input_target_apps_config.get_input_target_app",
                        lambda app_id: {"id": app_id, "label": "Fake", "process_image": "fake.exe", "added_at": ""})
    result = di.list_actionable_controls("fake")
    assert len(result["controls"][0]["name"]) == 64


# ---------------------------------------------------------------------------
# IsPassword=True is refused
# ---------------------------------------------------------------------------
def test_ispassword_true_is_refused(monkeypatch):
    pw_el = _FakeEl(_FakeUIA.UIA_EditControlTypeId, name="pw", autoid="pwfld", enabled=True)

    monkeypatch.setattr(di, "_uia", lambda: (_FakeIUIA(), _FakeUIA))
    monkeypatch.setattr(di, "_matching_top_windows", lambda iuia, UIA, image: [object()])
    monkeypatch.setattr(di, "_count_tab_items", lambda iuia, UIA, window: 1)
    monkeypatch.setattr(di, "_find_element", lambda iuia, UIA, window, autoid, name: pw_el)
    monkeypatch.setattr(di, "_owning_image", lambda el: "fake.exe")
    monkeypatch.setattr(di, "_is_password", lambda UIA, el: True)  # the element is a password field
    monkeypatch.setattr("app.input_target_apps_config.get_input_target_app",
                        lambda app_id: {"id": app_id, "label": "Fake", "process_image": "fake.exe", "added_at": ""})
    monkeypatch.setattr("app.desktop_input_safety.is_input_target_hard_denied", lambda img, wc=None: (False, ""))

    with pytest.raises(di.TargetElementChanged) as exc:
        di.set_value_element("fake", "secret", automation_id="pwfld")
    assert "password" in str(exc.value).lower()


def test_window_class_attr_access_is_guarded(monkeypatch):
    """A fake window without CurrentClassName must not crash re-validation (fails closed gracefully)."""
    class _NoClass:
        CurrentClassName = property(lambda self: (_ for _ in ()).throw(Exception("boom")))
    el = _FakeEl(_FakeUIA.UIA_EditControlTypeId, name="f", autoid="f", enabled=True)
    monkeypatch.setattr(di, "_uia", lambda: (_FakeIUIA(), _FakeUIA))
    monkeypatch.setattr(di, "_matching_top_windows", lambda iuia, UIA, image: [_NoClass()])
    monkeypatch.setattr(di, "_count_tab_items", lambda iuia, UIA, window: 1)
    monkeypatch.setattr(di, "_find_element", lambda iuia, UIA, window, autoid, name: el)
    monkeypatch.setattr(di, "_owning_image", lambda e: "fake.exe")
    monkeypatch.setattr(di, "_is_password", lambda UIA, e: False)
    monkeypatch.setattr("app.input_target_apps_config.get_input_target_app",
                        lambda app_id: {"id": app_id, "label": "Fake", "process_image": "fake.exe", "added_at": ""})
    monkeypatch.setattr("app.desktop_input_safety.is_input_target_hard_denied", lambda img, wc=None: (False, ""))
    # The window-class read is guarded (won't crash); the fake field supports no
    # ValuePattern, so it fails closed with TargetElementChanged, not a raw AttributeError.
    with pytest.raises(di.TargetElementChanged):
        di.set_value_element("fake", "x", automation_id="f")


# ---------------------------------------------------------------------------
# Single-instance enforcement: >1 matching window -> AmbiguousTarget, nothing sent
# ---------------------------------------------------------------------------
def test_two_matching_windows_invoke_is_ambiguous_and_sends_nothing(monkeypatch):
    find_calls = []
    monkeypatch.setattr(di, "_uia", lambda: (_FakeIUIA(), _FakeUIA))
    monkeypatch.setattr(di, "_matching_top_windows", lambda iuia, UIA, image: [object(), object()])
    monkeypatch.setattr(di, "_find_element", lambda *a, **k: find_calls.append(1))  # must never run
    monkeypatch.setattr("app.input_target_apps_config.get_input_target_app",
                        lambda app_id: {"id": app_id, "label": "Fake", "process_image": "fake.exe", "added_at": ""})
    with pytest.raises(di.AmbiguousTarget) as exc:
        di.invoke_element("fake", automation_id="x")
    assert "2 live windows" in str(exc.value)
    assert not find_calls, "element lookup / action must not run when the target is ambiguous"


def test_two_matching_windows_setvalue_is_ambiguous(monkeypatch):
    monkeypatch.setattr(di, "_uia", lambda: (_FakeIUIA(), _FakeUIA))
    monkeypatch.setattr(di, "_matching_top_windows", lambda iuia, UIA, image: [object(), object()])
    monkeypatch.setattr(di, "_find_element", lambda *a, **k: (_ for _ in ()).throw(AssertionError("must not run")))
    monkeypatch.setattr("app.input_target_apps_config.get_input_target_app",
                        lambda app_id: {"id": app_id, "label": "Fake", "process_image": "fake.exe", "added_at": ""})
    with pytest.raises(di.AmbiguousTarget):
        di.set_value_element("fake", "text", automation_id="x")


def test_two_matching_windows_discovery_is_refused(monkeypatch):
    monkeypatch.setattr(di, "_uia", lambda: (_FakeIUIA(), _FakeUIA))
    monkeypatch.setattr(di, "_matching_top_windows", lambda iuia, UIA, image: [object(), object()])
    monkeypatch.setattr("app.input_target_apps_config.get_input_target_app",
                        lambda app_id: {"id": app_id, "label": "Fake", "process_image": "fake.exe", "added_at": ""})
    result = di.list_actionable_controls("fake")
    assert result["success"] is False
    assert "2 live windows" in result["error"]


# ---------------------------------------------------------------------------
# set_ui_value refuses a multi-tab window (count only); invoke is not gated by tabs
# ---------------------------------------------------------------------------
def test_setvalue_refuses_when_more_than_one_tab(monkeypatch):
    find_calls = []
    monkeypatch.setattr(di, "_uia", lambda: (_FakeIUIA(), _FakeUIA))
    monkeypatch.setattr(di, "_matching_top_windows", lambda iuia, UIA, image: [object()])
    monkeypatch.setattr(di, "_count_tab_items", lambda iuia, UIA, window: 2)
    monkeypatch.setattr(di, "_find_element", lambda *a, **k: find_calls.append(1))  # must not run
    monkeypatch.setattr("app.input_target_apps_config.get_input_target_app",
                        lambda app_id: {"id": app_id, "label": "Notepad", "process_image": "notepad.exe", "added_at": ""})
    with pytest.raises(di.AmbiguousTarget) as exc:
        di.set_value_element("notepad", "text", name="Text editor")
    assert "tabs open" in str(exc.value)
    assert not find_calls


def test_setvalue_refuses_when_tab_count_uncertain(monkeypatch):
    monkeypatch.setattr(di, "_uia", lambda: (_FakeIUIA(), _FakeUIA))
    monkeypatch.setattr(di, "_matching_top_windows", lambda iuia, UIA, image: [object()])
    monkeypatch.setattr(di, "_count_tab_items", lambda iuia, UIA, window: None)  # count failed
    monkeypatch.setattr("app.input_target_apps_config.get_input_target_app",
                        lambda app_id: {"id": app_id, "label": "Notepad", "process_image": "notepad.exe", "added_at": ""})
    with pytest.raises(di.AmbiguousTarget):
        di.set_value_element("notepad", "text", name="Text editor")


def test_invoke_is_not_blocked_by_tab_count(monkeypatch):
    # invoke proceeds past the (setvalue-only) tab gate: with 2 tabs it must NOT raise
    # AmbiguousTarget; here it reaches element lookup and fails with TargetElementChanged instead.
    monkeypatch.setattr(di, "_uia", lambda: (_FakeIUIA(), _FakeUIA))
    monkeypatch.setattr(di, "_matching_top_windows", lambda iuia, UIA, image: [object()])
    monkeypatch.setattr(di, "_count_tab_items", lambda iuia, UIA, window: 2)
    monkeypatch.setattr(di, "_find_element", lambda *a, **k: None)  # element not found
    monkeypatch.setattr("app.input_target_apps_config.get_input_target_app",
                        lambda app_id: {"id": app_id, "label": "App", "process_image": "app.exe", "added_at": ""})
    with pytest.raises(di.TargetElementChanged):
        di.invoke_element("app", automation_id="btn")
