"""
Phase 3 desktop input via UI Automation control patterns -- ARK's
element-targeted keyboard/mouse-equivalent input, scoped to one
allowlisted, human-approved application window.

WHY UI AUTOMATION, NOT GLOBAL INPUT (live-verified in the design phase):
the reliable Win32 input primitives (keybd_event, mouse_event, SendInput)
are GLOBAL -- they inject into the system queue and land in whatever
window currently holds OS focus, so a focus change between approval and
execution would mistarget them. UIA control patterns
(InvokePattern.Invoke, ValuePattern.SetValue) instead target an ELEMENT
REFERENCE: the action goes to the specific element regardless of which
window has focus, so focus theft cannot mistarget it. (Measured caveat,
carried honestly: on packaged apps the action may itself bring the target
window to the foreground -- that is a side effect, not a mistargeting
risk, and is not relied on for anything.)

STRUCTURAL BOUNDARY (proven by tests/test_desktop_input_no_forbidden_calls.py,
AST scan, same method as Phases 1-2). This module must NEVER reference:
  - Global/synthetic input: keybd_event, mouse_event, SendInput,
    SetForegroundWindow, SetFocus, SetCursorPos, PostMessage, SendMessage.
  - Process creation: CreateProcess, ShellExecute, WinExec, subprocess,
    os.system (launching is app.launch_app's job).
  - Clipboard: OpenClipboard, GetClipboardData, SetClipboardData,
    win32clipboard.
  - Screen capture: BitBlt, PrintWindow, GetDC, ImageGrab.
  - Content reads: the ValuePattern value (CurrentValue / CachedValue /
    UIA_ValueValuePropertyId) and TextPattern (UIA_TextPatternId) -- this
    module reads IDENTITY and STATE only (name, automation id, control
    type, runtime id, owning process, is-enabled, is-password,
    is-read-only), never the text/content of any field or document
    (reading content is app.desktop_awareness's concern, not this one).

Two independent gates run before any action, in order:
  1. app.input_target_apps_config.get_input_target_app(app_id) -- the
     human-edited allowlist, keyed on the element-owning process image.
  2. app.desktop_input_safety.is_input_target_hard_denied(image, class) --
     the hard, non-configurable deny floor (shells/terminals/browsers/
     settings/LOLBins), checked here against the LIVE element's owning
     process (defense in depth beyond the tool's pre_permission_check).
Plus, immediately before every Invoke/SetValue, full re-validation of the
window + element identity and the per-element gates (enabled, not
password, not read-only, pattern supported). Any mismatch fails closed
with TargetWindowChanged / TargetElementChanged and NEVER retargets.
"""

import os

import win32api
import win32con
import win32process


# Control types the DISCOVERY tool may surface, split by how they are judged:
#   INVOKABLE  -- always surfaced (they are pressable via InvokePattern).
#   SETTABLE   -- surfaced ONLY when the element actually supports ValuePattern
#                 and is not read-only, so a later set_ui_value has a real,
#                 writable target. Edit AND Document both live here: Win11
#                 Notepad's editor is a Document control, so gating on
#                 ValuePattern (not control type) is what lets discovery
#                 surface it instead of the planner having to guess its Name.
# Everything else (Text, ListItem, DataItem, TreeItem, Hyperlink, ...) is
# excluded.
INVOKABLE_CONTROL_TYPE_NAMES = (
    "Button", "MenuItem", "CheckBox", "RadioButton", "ComboBox", "SplitButton",
)
SETTABLE_CONTROL_TYPE_NAMES = ("Edit", "Document")
MAX_CONTROLS_RETURNED = 200
MAX_NAME_LEN = 64


class DesktopInputError(Exception):
    """Base class for desktop-input failures."""


class TargetWindowChanged(DesktopInputError):
    """No live, allowlisted, non-denied window matched the approved target at action time."""


class TargetElementChanged(DesktopInputError):
    """The approved element is gone, changed identity, or failed a safety gate at action time."""


class AmbiguousTarget(DesktopInputError):
    """More than one live window of the allowlisted app is open -- an approval binds to the app,
    not a specific window instance (until Phase 3b adds window references), so acting would
    have to GUESS which window. Refuses instead of choosing. Nothing is sent."""


# ---------------------------------------------------------------------------
# Lazy UIA bootstrap -- comtypes is imported only when actually used, so
# importing this module (e.g. for the AST scan, or on a machine without
# the flag set) is cheap and side-effect-free.
# ---------------------------------------------------------------------------
_UIA_CACHE = {}


def _uia():
    """Returns (IUIAutomation instance, generated UIAutomationClient module)."""
    if "iuia" not in _UIA_CACHE:
        from comtypes.client import GetModule, CreateObject
        GetModule("UIAutomationCore.dll")
        from comtypes.gen import UIAutomationClient as UIA
        _UIA_CACHE["UIA"] = UIA
        _UIA_CACHE["iuia"] = CreateObject(UIA.CUIAutomation, interface=UIA.IUIAutomation)
    return _UIA_CACHE["iuia"], _UIA_CACHE["UIA"]


def _invokable_type_ids(UIA) -> set:
    return {getattr(UIA, f"UIA_{n}ControlTypeId") for n in INVOKABLE_CONTROL_TYPE_NAMES}


def _settable_type_ids(UIA) -> set:
    return {getattr(UIA, f"UIA_{n}ControlTypeId") for n in SETTABLE_CONTROL_TYPE_NAMES}


def _supports_writable_value(UIA, el) -> bool:
    """
    True iff `el` exposes ValuePattern AND is not read-only -- i.e. a real,
    writable set_ui_value target. Reads only the pattern's read-only STATE,
    never the field's value/text.
    """
    try:
        raw = el.GetCurrentPattern(UIA.UIA_ValuePatternId)
        if not raw:
            return False
        vp = raw.QueryInterface(UIA.IUIAutomationValuePattern)
        return not bool(vp.CurrentIsReadOnly)
    except Exception:
        return False


def _resolve_image(pid: int) -> str:
    """
    Lowercase basename of the image owning `pid`, via the minimal
    PROCESS_QUERY_LIMITED_INFORMATION right -- identity only, same read
    app.desktop_awareness performs; never acts on the process. Returns ""
    on failure (which the deny floor treats as fail-closed).
    """
    try:
        h = win32api.OpenProcess(win32con.PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        try:
            return os.path.basename(win32process.GetModuleFileNameEx(h, 0)).strip().lower()
        finally:
            win32api.CloseHandle(h)
    except Exception:
        return ""


def _owning_image(element) -> str:
    try:
        return _resolve_image(element.CurrentProcessId)
    except Exception:
        return ""


def _matching_top_windows(iuia, UIA, process_image: str) -> list:
    """
    ALL top-level windows whose real app content is owned by
    `process_image`. Handles both the classic case (the top-level window
    itself is owned by the app, e.g. Notepad.exe) and the packaged/UWP
    case (the top-level ApplicationFrameWindow is owned by the shared host
    ApplicationFrameHost.exe, but its DIRECT child CoreWindow is owned by
    the real app, e.g. CalculatorApp.exe).

    Returns a LIST (not first-match) so callers can enforce single-instance:
    an approval binds to the app, not a specific window, so with >1 live
    window the caller must refuse rather than guess which one.

    Deliberately checks only the top-level window and its DIRECT children
    -- never a full-subtree descendant search, which is both expensive on
    complex windows and wrong here (the first Button descendant of an
    ApplicationFrameWindow is a title-bar button owned by the HOST, not
    the app).
    """
    walker = iuia.CreateTreeWalker(iuia.CreateTrueCondition())
    top = walker.GetFirstChildElement(iuia.GetRootElement())
    matches = []
    while top:
        try:
            if _owning_image(top) == process_image:
                matches.append(top)
            else:
                child = walker.GetFirstChildElement(top)
                while child:
                    if _owning_image(child) == process_image:
                        matches.append(top)
                        break
                    child = walker.GetNextSiblingElement(child)
        except Exception:
            pass
        top = walker.GetNextSiblingElement(top)
    return matches


def _count_tab_items(iuia, UIA, window):
    """
    Number of TabItem controls in `window` (count only -- never reads tab
    names/content). Returns an int, or None if the count could not be
    taken. Live-verified reliable on Win11 Notepad (reports 1 for a single
    tab, 2 for two). set_value_element uses this to refuse writing when a
    window has more than one tab, because UIA gives no guarantee that the
    editor element it resolves is the tab that was showing when the human
    approved (each tab's editor has a distinct RuntimeId, and the resolved
    element is not tied to the visible tab) -- so a mid-approval tab switch
    could land the text in the wrong document. Refusing is the safe choice
    until Phase 3b adds per-element/window references.
    """
    try:
        res = window.FindAll(
            UIA.TreeScope_Descendants,
            iuia.CreatePropertyCondition(UIA.UIA_ControlTypePropertyId, UIA.UIA_TabItemControlTypeId),
        )
        return res.Length if res is not None else 0
    except Exception:
        return None  # fail closed: caller treats an uncertain count as "refuse"


def _find_element(iuia, UIA, window, automation_id: str, name: str):
    """Locate the target element in `window` by AutomationId (preferred) then Name."""
    if automation_id:
        el = window.FindFirst(
            UIA.TreeScope_Descendants,
            iuia.CreatePropertyCondition(UIA.UIA_AutomationIdPropertyId, automation_id),
        )
        if el:
            return el
    if name:
        return window.FindFirst(
            UIA.TreeScope_Descendants,
            iuia.CreatePropertyCondition(UIA.UIA_NamePropertyId, name),
        )
    return None


def _element_identity(UIA, el) -> dict:
    return {
        "runtime_id": tuple(el.GetRuntimeId() or ()),
        "automation_id": el.CurrentAutomationId or "",
        "name": el.CurrentName or "",
        "control_type": el.CurrentControlType,
        "process_image": _owning_image(el),
    }


def _is_password(UIA, el) -> bool:
    try:
        return bool(el.GetCurrentPropertyValue(UIA.UIA_IsPasswordPropertyId))
    except Exception:
        # Unknown password-state fails closed: treat as password (refuse).
        return True


def _revalidate_target(app_id: str, automation_id: str, name: str, kind: str):
    """
    THE single re-validation gate, called immediately before every action.
    Locates the live window + element fresh, runs every gate, and returns
    (element, pattern) ready to act on. Raises TargetWindowChanged /
    TargetElementChanged on any mismatch -- never retargets, never acts on
    a fallback.
    `kind` is "invoke" or "setvalue" (selects + null-checks the pattern).
    """
    from app.input_target_apps_config import get_input_target_app
    from app.desktop_input_safety import is_input_target_hard_denied

    entry = get_input_target_app(app_id)
    if entry is None:
        # Not an ordinary "window changed" condition -- it's a config
        # problem the caller surfaces as a plain error; signalled distinctly.
        raise DesktopInputError(f"'{app_id}' is not a currently-approved input-target app.")

    iuia, UIA = _uia()
    expected_image = entry["process_image"]

    windows = _matching_top_windows(iuia, UIA, expected_image)
    if len(windows) == 0:
        raise TargetWindowChanged(
            f"No live window owned by approved process '{expected_image}' for app '{app_id}' "
            f"was found at action time -- it may have been closed or replaced. Nothing was sent."
        )
    if len(windows) > 1:
        raise AmbiguousTarget(
            f"{len(windows)} live windows of app '{app_id}' ('{expected_image}') are open -- the "
            f"approval binds to the app, not a specific window, so ARK will not guess which one. "
            f"Close the extra window(s) and try again. Nothing was sent."
        )
    window = windows[0]

    # set_ui_value only: refuse when the window has more than one tab. UIA
    # does not tie the resolved editor element to the VISIBLE tab, and a
    # mid-approval tab switch could land the text in the wrong document
    # (each tab's editor has a distinct RuntimeId). Count only; never read
    # tab names. An uncertain count (None) also refuses (fail closed).
    if kind == "setvalue":
        n_tabs = _count_tab_items(iuia, UIA, window)
        if n_tabs is None or n_tabs > 1:
            raise AmbiguousTarget(
                f"The target window for app '{app_id}' has "
                f"{'an uncertain number of' if n_tabs is None else n_tabs} tabs open; set_ui_value "
                f"refuses to write when more than one tab is present, because it cannot guarantee "
                f"the text would land in the tab that was showing at approval. Close extra tabs and "
                f"try again. Nothing was sent."
            )

    # Deny floor re-checked against the LIVE window class + element owner.
    try:
        win_class = window.CurrentClassName or ""
    except Exception:
        win_class = ""

    el = _find_element(iuia, UIA, window, automation_id, name)
    if el is None:
        raise TargetElementChanged(
            f"The approved element (automation_id={automation_id!r}, name={name!r}) was not "
            f"found in app '{app_id}' at action time. Nothing was sent."
        )

    live_image = _owning_image(el)
    denied, reason = is_input_target_hard_denied(live_image, win_class)
    if denied:
        raise TargetElementChanged(
            f"The live target in app '{app_id}' is hard-denied at action time: {reason} Nothing was sent."
        )
    if live_image != expected_image:
        raise TargetElementChanged(
            f"The live target element in app '{app_id}' is owned by '{live_image}', not the "
            f"approved '{expected_image}'. Nothing was sent."
        )

    # Per-element state gates.
    try:
        if not bool(el.CurrentIsEnabled):
            raise TargetElementChanged(f"The approved element in app '{app_id}' is disabled at action time. Nothing was sent.")
    except TargetElementChanged:
        raise
    except Exception:
        raise TargetElementChanged(f"Could not confirm the approved element is enabled in app '{app_id}'. Nothing was sent.")

    if _is_password(UIA, el):
        raise TargetElementChanged(
            f"The approved element in app '{app_id}' is (or became) a password field -- refusing to send input."
        )

    # Pattern selection + null-check (unsupported pattern returns None).
    if kind == "invoke":
        raw = el.GetCurrentPattern(UIA.UIA_InvokePatternId)
        if not raw:
            raise TargetElementChanged(f"The approved element in app '{app_id}' does not support Invoke at action time. Nothing was sent.")
        pattern = raw.QueryInterface(UIA.IUIAutomationInvokePattern)
    elif kind == "setvalue":
        raw = el.GetCurrentPattern(UIA.UIA_ValuePatternId)
        if not raw:
            raise TargetElementChanged(f"The approved field in app '{app_id}' does not support SetValue at action time. Nothing was sent.")
        pattern = raw.QueryInterface(UIA.IUIAutomationValuePattern)
        try:
            if bool(pattern.CurrentIsReadOnly):
                raise TargetElementChanged(f"The approved field in app '{app_id}' is read-only at action time. Nothing was sent.")
        except TargetElementChanged:
            raise
        except Exception:
            raise TargetElementChanged(f"Could not confirm the approved field is writable in app '{app_id}'. Nothing was sent.")
    else:
        raise DesktopInputError(f"internal: unknown action kind {kind!r}")

    # Capture identity here (inside re-validation) so the caller does NOTHING
    # between re-validation and the action itself. app_label is the human-
    # facing allowlist label, used in result wording instead of the app_id.
    identity = _element_identity(UIA, el)
    identity["app_label"] = entry.get("label") or app_id
    return el, pattern, identity


# ---------------------------------------------------------------------------
# Public operations
# ---------------------------------------------------------------------------

def list_actionable_controls(app_id: str) -> dict:
    """
    Read-only: enumerate the actionable controls of the one allowlisted
    window, returning identity/state (never value/text content). Capped at
    MAX_CONTROLS_RETURNED; each Name truncated to MAX_NAME_LEN.

    Invokable controls (Button/MenuItem/CheckBox/RadioButton/ComboBox/
    SplitButton) are surfaced unconditionally. Edit AND Document controls
    are surfaced ONLY when they actually support ValuePattern and are not
    read-only -- so Notepad's Document editor shows up as a real
    set_ui_value target instead of the planner having to guess its Name,
    while non-settable Documents/Edits stay hidden. Text, ListItem,
    DataItem, TreeItem and Hyperlink are always excluded.
    """
    from app.input_target_apps_config import get_input_target_app

    entry = get_input_target_app(app_id)
    if entry is None:
        return {"success": False, "error": f"'{app_id}' is not a currently-approved input-target app."}

    iuia, UIA = _uia()
    windows = _matching_top_windows(iuia, UIA, entry["process_image"])
    if len(windows) == 0:
        return {"success": False, "error": f"No live window owned by '{entry['process_image']}' for app '{app_id}' was found."}
    if len(windows) > 1:
        return {"success": False, "error": (
            f"{len(windows)} live windows of app '{app_id}' ('{entry['process_image']}') are open -- "
            f"ARK will not guess which one to inspect. Close the extra window(s) and try again."
        )}
    window = windows[0]

    invokable = _invokable_type_ids(UIA)
    settable = _settable_type_ids(UIA)
    controls = []
    walker = iuia.CreateTreeWalker(iuia.CreateTrueCondition())

    stack = [window]
    while stack and len(controls) < MAX_CONTROLS_RETURNED:
        node = stack.pop()
        child = walker.GetFirstChildElement(node)
        while child and len(controls) < MAX_CONTROLS_RETURNED:
            try:
                ct = child.CurrentControlType
                include = ct in invokable or (ct in settable and _supports_writable_value(UIA, child))
                if include:
                    controls.append({
                        "control_type": child.CurrentLocalizedControlType or str(ct),
                        "name": (child.CurrentName or "")[:MAX_NAME_LEN],
                        "automation_id": child.CurrentAutomationId or "",
                        "is_enabled": bool(child.CurrentIsEnabled),
                    })
                stack.append(child)
            except Exception:
                pass
            child = walker.GetNextSiblingElement(child)

    return {
        "success": True,
        "app_id": app_id,
        "label": entry["label"],
        "process_image": entry["process_image"],
        "count": len(controls),
        "controls": controls,
        "capped": len(controls) >= MAX_CONTROLS_RETURNED,
    }


def invoke_element(app_id: str, automation_id: str = "", name: str = "") -> dict:
    """Invoke (press) one approved actionable element. Re-validates immediately before acting."""
    el, pattern, identity = _revalidate_target(app_id, automation_id, name, kind="invoke")
    pattern.Invoke()
    label = identity["name"] or identity["automation_id"] or "element"
    return {
        "success": True,
        "app_id": app_id,
        "action": "invoke",
        "element_name": identity["name"],
        "element_automation_id": identity["automation_id"],
        "message": f"Pressed {label} in {identity['app_label']}.",
    }


def set_value_element(app_id: str, text: str, automation_id: str = "", name: str = "") -> dict:
    """Replace the contents of one approved editable field. Re-validates immediately before acting."""
    if not isinstance(text, str):
        raise DesktopInputError("text must be a string.")
    el, pattern, identity = _revalidate_target(app_id, automation_id, name, kind="setvalue")
    pattern.SetValue(text)
    label = identity["name"] or identity["automation_id"] or "field"
    return {
        "success": True,
        "app_id": app_id,
        "action": "setvalue",
        "element_name": identity["name"],
        "element_automation_id": identity["automation_id"],
        "message": f"Replaced the contents of {label} in {identity['app_label']}.",
    }
