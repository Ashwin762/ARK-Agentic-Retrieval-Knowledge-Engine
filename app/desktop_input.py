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

import base64
import hashlib
import hmac
import json
import os
import secrets
import time

import win32api
import win32con
import win32process

# Per-process secret for signing discovery references (Phase 3b). Generated
# fresh at import, held only in memory -- NEVER logged and NEVER put in any
# tool output, description, or anything sent to the LLM. A reference minted
# by one process cannot be verified by another (restart invalidates all
# outstanding references), which is the intended lifetime: references are
# only meant to survive within one task's discover->approve->act flow.
_REFERENCE_SECRET = secrets.token_bytes(32)
MAX_SEQUENCE_ENTRIES = 10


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
    not a specific window instance, so acting would have to GUESS which window. For discovery
    (which takes no reference) this still refuses. Reference-bearing sequence actions are NOT
    ambiguous (the reference names a specific window by hwnd), so they do not hit this."""


class BadReference(DesktopInputError):
    """A discovery reference failed HMAC verification (forged/tampered) or could not be decoded."""


class SequenceTooLong(DesktopInputError):
    """A sequence exceeds MAX_SEQUENCE_ENTRIES -- refused, never truncated."""


# ---------------------------------------------------------------------------
# Signed discovery references (Phase 3b)
# ---------------------------------------------------------------------------
def make_reference(fields: dict) -> str:
    """
    Encodes an opaque, HMAC-signed reference string from a discovery
    element's identity. `fields` carries window identity (window_hwnd,
    element_pid, element_create_time, process_image), element identity
    (runtime_id, automation_id, name, control_type) and the app's
    allowlist label. The token is base64(json) + '.' + hex(HMAC) -- the
    body is not secret (it is identity, not a credential), but the HMAC
    means only this process can MINT a valid token, so a fabricated or
    tampered reference fails verification before any window is touched.
    """
    body = json.dumps(fields, sort_keys=True, separators=(",", ":")).encode("utf-8")
    sig = hmac.new(_REFERENCE_SECRET, body, hashlib.sha256).hexdigest()
    return base64.urlsafe_b64encode(body).decode("ascii") + "." + sig


def decode_reference(token: str) -> dict:
    """Verifies the HMAC and returns the fields dict, or raises BadReference."""
    if not isinstance(token, str) or "." not in token:
        raise BadReference("reference is not a valid token string.")
    b64, _, sig = token.rpartition(".")
    try:
        body = base64.urlsafe_b64decode(b64.encode("ascii"))
    except Exception:
        raise BadReference("reference body could not be decoded.")
    expected = hmac.new(_REFERENCE_SECRET, body, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, sig):
        raise BadReference("reference signature is invalid (forged, tampered, or from a prior process).")
    try:
        return json.loads(body.decode("utf-8"))
    except Exception:
        raise BadReference("reference body is not valid JSON.")


def describe_reference(token: str) -> dict:
    """
    Decodes a reference and returns the human-facing bits ONLY (name,
    control_type, app_label) -- used server-side by the /approvals
    serializer to render the sequence card from the signed token, never
    from planner-supplied text. Returns {} if the token is invalid.
    """
    try:
        f = decode_reference(token)
        return {
            "name": f.get("name", ""),
            "automation_id": f.get("automation_id", ""),
            "control_type": f.get("control_type", ""),
            "app_label": f.get("app_label", ""),
        }
    except Exception:
        return {}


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


def _ark_own_target(element) -> tuple:
    """Floor rule F7: refuse any element owned by one of ARK's own processes.
    Runs after is_input_target_hard_denied(), which already refuses an
    element whose process can't be resolved (blank image fails closed), so
    an unreadable PID defers to that check here."""
    from app.desktop_input_safety import is_ark_own_process
    try:
        pid = int(element.CurrentProcessId)
    except Exception:
        return False, ""
    return is_ark_own_process(pid)


def _owning_image(element) -> str:
    try:
        return _resolve_image(element.CurrentProcessId)
    except Exception:
        return ""


def _process_create_time(pid: int):
    """
    Stable string form of `pid`'s creation time, via GetProcessTimes --
    identity only. Defeats PID reuse in references: a recycled PID has a
    different creation time. Returns "" on failure (fails closed at the
    reference check, since a token's create_time won't match "").
    """
    try:
        h = win32api.OpenProcess(win32con.PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        try:
            times = win32process.GetProcessTimes(h)
        finally:
            win32api.CloseHandle(h)
        ct = times.get("CreationTime") if isinstance(times, dict) else None
        return str(ct) if ct is not None else ""
    except Exception:
        return ""


def _native_hwnd(el):
    try:
        return int(el.CurrentNativeWindowHandle)
    except Exception:
        return 0


# ---------------------------------------------------------------------------
# Window-specific approval binding (closes the gap where an approval for
# invoke_ui_element/set_ui_value was bound only to an app_id -- a LOGICAL
# app identity -- not to the specific live window instance a human actually
# saw when approving). Reads a window's own Name (title) and ClassName,
# the same category of top-level-window IDENTITY/STATE read already used a
# few lines above for the deny-floor re-check (win_class) -- never a
# field's value/content.
# ---------------------------------------------------------------------------
def _window_identity(window) -> dict:
    """hwnd/title/class of one top-level window, best-effort (blank/0 on
    any read failure rather than raising -- identity binding that can't be
    read simply isn't added, handled by the caller)."""
    try:
        title = window.CurrentName or ""
    except Exception:
        title = ""
    try:
        wclass = window.CurrentClassName or ""
    except Exception:
        wclass = ""
    return {"window_hwnd": _native_hwnd(window), "window_title": title, "window_class": wclass}


def bind_window_identity_if_needed(tool_name: str, arguments: dict) -> None:
    """
    Called once by the agent runtime, immediately before an ASK approval is
    created for invoke_ui_element/set_ui_value (the app_id-based tools --
    run_ui_sequence is NOT in scope here, it already binds to one exact
    window instance via its own signed, hwnd-bound reference tokens).
    Mutates `arguments` IN PLACE, adding window_hwnd/window_title/
    window_class for the one live window currently matching app_id's
    allowlisted process image -- so the approval's action hash (computed
    from these exact arguments by approval_manager.calculate_action_hash)
    binds to THAT SPECIFIC WINDOW INSTANCE, not just the app's logical
    identity. These fields also appear verbatim in the approval card's
    existing "Inspect Action Arguments" section -- the human-readable
    window identifier the approval is now bound to, with no separate UI
    change needed.

    No-op for any other tool. No-op (idempotent) if `arguments` already
    carries a window_hwnd -- a step's arguments dict is reused unchanged
    across the ASK pass and the later approved resume, so this must never
    re-resolve and silently rebind to a DIFFERENT live window on a later
    call.

    Deliberately does NOT refuse on ambiguity (>1 window) here -- that is
    already refused earlier and unconditionally by
    app.tool_registry._desktop_input_action_pre_check, which runs before
    the Permission Engine is even consulted, so an ambiguous target should
    never reach this function in the normal flow. If it is reached anyway
    (e.g. a second window opened in the moment between that check and
    here), this simply adds no binding; the existing, unchanged
    len()==0 / len()>1 checks inside _revalidate_target remain as
    last-resort defense-in-depth, exactly as before this change.
    """
    if tool_name not in ("invoke_ui_element", "set_ui_value"):
        return
    if "window_hwnd" in arguments:
        return
    app_id = arguments.get("app_id")
    if not isinstance(app_id, str) or not app_id.strip():
        return
    from app.input_target_apps_config import get_input_target_app
    entry = get_input_target_app(app_id)
    if entry is None:
        return
    try:
        iuia, UIA = _uia()
        windows = _matching_top_windows(iuia, UIA, entry["process_image"])
    except Exception:
        return
    if len(windows) != 1:
        return
    arguments.update(_window_identity(windows[0]))


def _resolve_window_by_hwnd(iuia, UIA, hwnd: int):
    """The live top-level window whose NativeWindowHandle == hwnd, or None. A reference pins a
    specific window instance by hwnd, so (unlike discovery) this does not need single-instance."""
    walker = iuia.CreateTreeWalker(iuia.CreateTrueCondition())
    top = walker.GetFirstChildElement(iuia.GetRootElement())
    while top:
        try:
            if _native_hwnd(top) == hwnd:
                return top
        except Exception:
            pass
        top = walker.GetNextSiblingElement(top)
    return None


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


def _revalidate_target(app_id: str, automation_id: str, name: str, kind: str,
                        expected_hwnd: int = None, expected_title: str = None):
    """
    THE single re-validation gate, called immediately before every action.
    Locates the live window + element fresh, runs every gate, and returns
    (element, pattern) ready to act on. Raises TargetWindowChanged /
    TargetElementChanged on any mismatch -- never retargets, never acts on
    a fallback.
    `kind` is "invoke" or "setvalue" (selects + null-checks the pattern).

    `expected_hwnd`/`expected_title`: when set (by
    bind_window_identity_if_needed at approval time -- see its docstring),
    this call is bound to one SPECIFIC window instance, not merely "the
    app's process image." Closes a real gap: without this, an approval
    created while exactly one window was open could silently re-target a
    DIFFERENT window of the same app_id/process_image if the original
    closed and a new one opened before execution (a replayed/consumed
    approval landing on the wrong window), and a window that changed
    title between approval and execution (e.g. a different file now
    showing in the same app) went completely undetected. Both are refused
    here as TargetWindowChanged, nothing sent. When expected_hwnd is None
    (no caller passed a binding -- e.g. an older arguments shape, or a
    direct test call), behavior is UNCHANGED from before this gap was
    closed: any single live window of the app's process image is used,
    still refusing on 0 or >1 matches exactly as before.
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

    if expected_hwnd is not None:
        window = None
        for w in windows:
            if _native_hwnd(w) == expected_hwnd:
                window = w
                break
        if window is None:
            raise TargetWindowChanged(
                f"The specific window approved for app '{app_id}' (hwnd={expected_hwnd}) is no "
                f"longer open. It may have been closed; this approval will not be retargeted to "
                f"a different window of the same app. Nothing was sent."
            )
        try:
            live_title = window.CurrentName or ""
        except Exception:
            live_title = ""
        if expected_title is not None and live_title != expected_title:
            raise TargetWindowChanged(
                f"The approved window's title changed since approval for app '{app_id}' "
                f"(was {expected_title!r}, now {live_title!r}) -- refusing in case this is now a "
                f"different document/context than what was approved. Nothing was sent."
            )
    else:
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
    if not denied:
        denied, reason = _ark_own_target(el)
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

    win_hwnd = _native_hwnd(window)
    invokable = _invokable_type_ids(UIA)
    settable = _settable_type_ids(UIA)
    controls = []            # planner-facing (handles + metadata, NO tokens)
    handle_references = {}    # runtime-only: handle -> signed reference token
    walker = iuia.CreateTreeWalker(iuia.CreateTrueCondition())

    stack = [window]
    while stack and len(controls) < MAX_CONTROLS_RETURNED:
        node = stack.pop()
        child = walker.GetFirstChildElement(node)
        while child and len(controls) < MAX_CONTROLS_RETURNED:
            try:
                ct = child.CurrentControlType
                settable_here = ct in settable and _supports_writable_value(UIA, child)
                include = ct in invokable or settable_here
                if include:
                    handle = f"c{len(controls) + 1}"
                    ctype = child.CurrentLocalizedControlType or str(ct)
                    cname = (child.CurrentName or "")[:MAX_NAME_LEN]
                    caid = child.CurrentAutomationId or ""
                    controls.append({
                        "handle": handle,
                        "control_type": ctype,
                        "name": cname,
                        "automation_id": caid,
                        "is_enabled": bool(child.CurrentIsEnabled),
                        "settable": bool(settable_here),
                    })
                    el_pid = child.CurrentProcessId
                    handle_references[handle] = make_reference({
                        "window_hwnd": win_hwnd,
                        "element_pid": el_pid,
                        "element_create_time": _process_create_time(el_pid),
                        "process_image": entry["process_image"],
                        "runtime_id": list(child.GetRuntimeId() or ()),
                        "automation_id": caid,
                        "name": child.CurrentName or "",
                        "control_type": ctype,
                        "app_label": entry["label"],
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
        # Runtime-only handle->token map. The agent runtime pops this into
        # task state and strips it so the planner NEVER sees a signed token
        # (it works with the short handles in `controls`).
        "_handle_references": handle_references,
        "count": len(controls),
        "controls": controls,
        "capped": len(controls) >= MAX_CONTROLS_RETURNED,
    }


def invoke_element(app_id: str, automation_id: str = "", name: str = "",
                    expected_hwnd: int = None, expected_title: str = None) -> dict:
    """Invoke (press) one approved actionable element. Re-validates immediately before acting.
    expected_hwnd/expected_title (from the approval's window binding, when present) pin this to
    the one specific window instance approved -- see _revalidate_target's docstring."""
    el, pattern, identity = _revalidate_target(app_id, automation_id, name, kind="invoke",
                                                expected_hwnd=expected_hwnd, expected_title=expected_title)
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


def set_value_element(app_id: str, text: str, automation_id: str = "", name: str = "",
                       expected_hwnd: int = None, expected_title: str = None) -> dict:
    """Replace the contents of one approved editable field. Re-validates immediately before acting.
    expected_hwnd/expected_title (from the approval's window binding, when present) pin this to
    the one specific window instance approved -- see _revalidate_target's docstring."""
    if not isinstance(text, str):
        raise DesktopInputError("text must be a string.")
    el, pattern, identity = _revalidate_target(app_id, automation_id, name, kind="setvalue",
                                                expected_hwnd=expected_hwnd, expected_title=expected_title)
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


# ---------------------------------------------------------------------------
# Phase 3b: reference-bound sequence execution
# ---------------------------------------------------------------------------
# Per-call budget the runtime sets immediately before executing a sequence
# step (the tool handler cannot read the runtime's context, so this is the
# channel). Change 5: entries count against max_tool_calls and the runtime
# deadline is checked before each entry -- the runtime computes the remaining
# budget and the executor enforces it.
_SEQUENCE_BUDGET = {}


def set_sequence_budget(time_budget_s=None, max_entries=None):
    _SEQUENCE_BUDGET["time_budget_s"] = time_budget_s
    _SEQUENCE_BUDGET["max_entries"] = max_entries


def _take_sequence_budget():
    return _SEQUENCE_BUDGET.pop("time_budget_s", None), _SEQUENCE_BUDGET.pop("max_entries", None)


def _revalidate_reference(token: str, kind: str):
    """
    Decode + verify a signed reference and re-resolve its EXACT window and
    element live, confirming every identity field (hwnd, element pid +
    creation time, owning image + deny floor, RuntimeId, AutomationId,
    Name, ControlType) and the per-element gates (enabled, not password;
    for setvalue: not read-only, supports ValuePattern, and the window has
    at most one tab). Returns (element, pattern, label). Raises
    BadReference / TargetWindowChanged / TargetElementChanged / AmbiguousTarget
    on any mismatch -- nothing is acted on.
    """
    from app.desktop_input_safety import is_input_target_hard_denied

    f = decode_reference(token)  # raises BadReference if forged/tampered
    iuia, UIA = _uia()

    window = _resolve_window_by_hwnd(iuia, UIA, f["window_hwnd"])
    if window is None:
        raise TargetWindowChanged(f"The referenced window (hwnd={f['window_hwnd']}) is gone. Nothing was sent.")

    if kind == "setvalue":
        n_tabs = _count_tab_items(iuia, UIA, window)
        if n_tabs is None or n_tabs > 1:
            raise AmbiguousTarget(
                f"The referenced window has {'an uncertain number of' if n_tabs is None else n_tabs} tabs; "
                f"set_ui_value refuses to write with more than one tab. Nothing was sent."
            )

    try:
        win_class = window.CurrentClassName or ""
    except Exception:
        win_class = ""

    el = _find_element(iuia, UIA, window, f.get("automation_id", ""), f.get("name", ""))
    if el is None:
        raise TargetElementChanged("The referenced element is no longer present. Nothing was sent.")

    # Exact identity match against the signed token.
    if list(el.GetRuntimeId() or ()) != list(f.get("runtime_id") or []):
        raise TargetElementChanged("The referenced element's RuntimeId changed (stale reference). Nothing was sent.")
    if (el.CurrentAutomationId or "") != f.get("automation_id", ""):
        raise TargetElementChanged("The referenced element's AutomationId no longer matches. Nothing was sent.")
    if (el.CurrentName or "") != f.get("name", ""):
        raise TargetElementChanged("The referenced element's Name no longer matches. Nothing was sent.")

    live_image = _owning_image(el)
    denied, reason = is_input_target_hard_denied(live_image, win_class)
    if not denied:
        denied, reason = _ark_own_target(el)
    if denied:
        raise TargetElementChanged(f"The referenced target is hard-denied at action time: {reason} Nothing was sent.")
    if live_image != f.get("process_image"):
        raise TargetElementChanged("The referenced element's owning process no longer matches. Nothing was sent.")
    if _resolve_image(el.CurrentProcessId) and _process_create_time(el.CurrentProcessId) != f.get("element_create_time"):
        raise TargetElementChanged("The referenced process was replaced (creation time differs). Nothing was sent.")

    try:
        if not bool(el.CurrentIsEnabled):
            raise TargetElementChanged("The referenced element is disabled at action time. Nothing was sent.")
    except TargetElementChanged:
        raise
    except Exception:
        raise TargetElementChanged("Could not confirm the referenced element is enabled. Nothing was sent.")

    if _is_password(UIA, el):
        raise TargetElementChanged("The referenced element is (or became) a password field -- refusing input.")

    if kind == "invoke":
        raw = el.GetCurrentPattern(UIA.UIA_InvokePatternId)
        if not raw:
            raise TargetElementChanged("The referenced element does not support Invoke. Nothing was sent.")
        pattern = raw.QueryInterface(UIA.IUIAutomationInvokePattern)
    elif kind == "setvalue":
        raw = el.GetCurrentPattern(UIA.UIA_ValuePatternId)
        if not raw:
            raise TargetElementChanged("The referenced field does not support SetValue. Nothing was sent.")
        pattern = raw.QueryInterface(UIA.IUIAutomationValuePattern)
        try:
            if bool(pattern.CurrentIsReadOnly):
                raise TargetElementChanged("The referenced field is read-only. Nothing was sent.")
        except TargetElementChanged:
            raise
        except Exception:
            raise TargetElementChanged("Could not confirm the referenced field is writable. Nothing was sent.")
    else:
        raise DesktopInputError(f"internal: unknown action kind {kind!r}")

    label = (f.get("name") or f.get("automation_id") or "element")
    return el, pattern, f"{label} in {f.get('app_label', '')}".strip()


def run_sequence(actions: list, time_budget_s: float = None, max_entries_by_calls: int = None) -> dict:
    """
    Executes an ordered list of reference-bound actions, re-validating each
    immediately before acting, stopping on the FIRST failure, and reporting
    exactly which entries completed. Each entry:
      {"reference": <token>, "action": "invoke"|"setvalue", "text": <str?>}

    Refuses (never truncates) a list longer than MAX_SEQUENCE_ENTRIES.
    `time_budget_s` (remaining runtime) and `max_entries_by_calls` (remaining
    tool-call budget) come from the runtime; hitting either stops the
    sequence mid-way and is reported like any other partial completion.
    """
    if not isinstance(actions, list) or not actions:
        raise DesktopInputError("actions must be a non-empty list.")
    if len(actions) > MAX_SEQUENCE_ENTRIES:
        raise SequenceTooLong(
            f"This sequence has {len(actions)} steps, more than the maximum of {MAX_SEQUENCE_ENTRIES}. "
            f"Refused (not truncated) -- split it into smaller approved sequences."
        )

    start = time.perf_counter()
    completed = []
    for i, entry in enumerate(actions):
        # Bounded limits checked BEFORE each entry (change 5).
        if max_entries_by_calls is not None and i >= max_entries_by_calls:
            return _seq_result(False, completed, i, len(actions),
                               f"Stopped before step {i + 1}: per-task tool-call limit reached.")
        if time_budget_s is not None and (time.perf_counter() - start) > time_budget_s:
            return _seq_result(False, completed, i, len(actions),
                               f"Stopped before step {i + 1}: per-task time limit reached.")

        action = entry.get("action")
        token = entry.get("reference")
        if action not in ("invoke", "setvalue"):
            return _seq_result(False, completed, i, len(actions),
                               f"Stopped at step {i + 1}: unknown action {action!r}.")
        try:
            if action == "invoke":
                el, pattern, label = _revalidate_reference(token, kind="invoke")
                pattern.Invoke()
                completed.append(f"Pressed {label}")
            else:
                text = entry.get("text")
                if not isinstance(text, str):
                    return _seq_result(False, completed, i, len(actions),
                                       f"Stopped at step {i + 1}: setvalue requires literal 'text'.")
                el, pattern, label = _revalidate_reference(token, kind="setvalue")
                pattern.SetValue(text)
                completed.append(f"Replaced the contents of {label}")
        except DesktopInputError as e:
            return _seq_result(False, completed, i, len(actions), f"Stopped at step {i + 1}: {e}")
        time.sleep(0.15)  # let each UIA action settle before the next

    return _seq_result(True, completed, len(actions), len(actions), "Sequence completed.")


def _seq_result(success: bool, completed: list, stopped_at_index: int, total: int, message: str) -> dict:
    return {
        "success": success,
        "entries_total": total,
        "entries_executed": len(completed),
        "stopped_at_step": None if success else stopped_at_index + 1,
        "completed": completed,
        "message": (message if success else message)
                   + (f" Completed {len(completed)}/{total}: " + "; ".join(completed) + "." if completed else
                      (" No steps were executed." if not success else "")),
    }
