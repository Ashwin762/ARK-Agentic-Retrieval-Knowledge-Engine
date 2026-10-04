"""
Shared fake UI Automation objects for deterministic desktop-input tests
(no real UIA / pywin32 calls). Kept minimal: enough for list_actionable_controls
tree walks and for _revalidate_reference identity/pattern checks.
"""


class FakeUIA:
    UIA_ButtonControlTypeId = 50000
    UIA_EditControlTypeId = 50004
    UIA_MenuItemControlTypeId = 50011
    UIA_CheckBoxControlTypeId = 50002
    UIA_RadioButtonControlTypeId = 50013
    UIA_ComboBoxControlTypeId = 50003
    UIA_SplitButtonControlTypeId = 50031
    UIA_TextControlTypeId = 50020
    UIA_DocumentControlTypeId = 50030
    UIA_ListItemControlTypeId = 50007
    UIA_InvokePatternId = 10000
    UIA_ValuePatternId = 10002
    UIA_IsPasswordPropertyId = 30019
    IUIAutomationInvokePattern = object()
    IUIAutomationValuePattern = object()


_CT = {
    "button": FakeUIA.UIA_ButtonControlTypeId,
    "edit": FakeUIA.UIA_EditControlTypeId,
    "menuitem": FakeUIA.UIA_MenuItemControlTypeId,
    "document": FakeUIA.UIA_DocumentControlTypeId,
    "text": FakeUIA.UIA_TextControlTypeId,
}


class _InvokePattern:
    def __init__(self): self.invoked = 0
    def Invoke(self): self.invoked += 1


class _ValuePattern:
    def __init__(self, readonly=False): self.CurrentIsReadOnly = readonly; self.set_to = None
    def SetValue(self, v): self.set_to = v


class _Raw:
    def __init__(self, obj): self._obj = obj
    def QueryInterface(self, iface): return self._obj


class FakeEl:
    """A UIA element usable both as a discovery-tree node (children/siblings,
    control type) and as a re-validation target (RuntimeId / patterns)."""
    def __init__(self, runtime_id, automation_id, name, control_type=None,
                 enabled=True, pid=4321, hwnd=111, value_readonly=None, children=None):
        self._rt = list(runtime_id)
        self.CurrentAutomationId = automation_id
        self.CurrentName = name
        self.CurrentControlType = control_type if control_type is not None else FakeUIA.UIA_ButtonControlTypeId
        self.CurrentLocalizedControlType = "button"
        self.CurrentIsEnabled = enabled
        self.CurrentProcessId = pid
        self.CurrentNativeWindowHandle = hwnd
        self._children = children or []
        self._next = None
        self.invoke_pattern = _InvokePattern()
        self.value_pattern = _ValuePattern(value_readonly) if value_readonly is not None else None

    def GetRuntimeId(self):
        return tuple(self._rt)

    def GetCurrentPattern(self, pid):
        if pid == FakeUIA.UIA_InvokePatternId:
            return _Raw(self.invoke_pattern)
        if pid == FakeUIA.UIA_ValuePatternId and self.value_pattern is not None:
            return _Raw(self.value_pattern)
        return None


class _Walker:
    def GetFirstChildElement(self, node):
        return node._children[0] if getattr(node, "_children", None) else None
    def GetNextSiblingElement(self, node):
        return getattr(node, "_next", None)


class FakeIUIA:
    def CreateTrueCondition(self): return object()
    def CreateTreeWalker(self, cond): return _Walker()


def _link(parent):
    for i, c in enumerate(parent._children):
        c._next = parent._children[i + 1] if i + 1 < len(parent._children) else None
        _link(c)
    return parent


def install_discovery_window(monkeypatch, di_mod, controls, process_image, label):
    """
    Patch di_mod so list_actionable_controls(app_id) enumerates `controls`
    (list of (control_type, name, automation_id)) in one allowlisted window.
    """
    kids = [FakeEl([1, i + 1], aid, name, control_type=_CT.get(ct, FakeUIA.UIA_ButtonControlTypeId))
            for i, (ct, name, aid) in enumerate(controls)]
    window = _link(FakeEl([0], "", "", children=kids))

    monkeypatch.setattr(di_mod, "_uia", lambda: (FakeIUIA(), FakeUIA))
    monkeypatch.setattr(di_mod, "_matching_top_windows", lambda i, U, image: [window])
    monkeypatch.setattr(di_mod, "_native_hwnd", lambda el: 111)
    monkeypatch.setattr(di_mod, "_process_create_time", lambda pid: "t0")
    monkeypatch.setattr("app.input_target_apps_config.get_input_target_app",
                        lambda app_id: {"id": app_id, "label": label,
                                        "process_image": process_image, "added_at": ""})
    return window
