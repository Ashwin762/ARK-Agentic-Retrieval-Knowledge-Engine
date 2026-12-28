"""
S2 (docs/proposal_system_control.md section 7.4) and taint tracking
(moved here from S4). The S1 fixes are in tests/test_s1_fixes.py.

  Part B  taint: every untrusted-content source marks the turn; tainted
          turns lose user Allows and grants above LOW.
  Part C  window control, device controls, notifications, undo: every tool
          through the Execution Boundary, Win32/WinRT/WNF replaced by fakes.

No network, no Groq, no real Credential Manager, no real windows or radios.
"""

import json
import logging
import os
import subprocess
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import activity_log, grants, input_lock, notifications, taint, undo_journal, user_policy
from app.approval_manager import ApprovalChannelError, ApprovalManager
from app.execution_boundary import ExecutionBoundary
from app.permission_engine import Decision, PermissionEngine, PermissionPolicy
from app.tool_registry import NativeTool, ToolDefinition, ToolRegistry

REPO = Path(__file__).resolve().parent.parent


class FakeKeyring:
    def __init__(self):
        self.store = {}

    def set_password(self, s, n, v):
        self.store[(s, n)] = v

    def get_password(self, s, n):
        return self.store.get((s, n))

    def delete_password(self, s, n):
        self.store.pop((s, n), None)


@pytest.fixture(autouse=True)
def clean(tmp_path, monkeypatch):
    monkeypatch.setenv("ARK_POLICY_PATH", str(tmp_path / "policy.json"))
    monkeypatch.setenv("ARK_UNDO_JOURNAL", str(tmp_path / "undo.json"))
    monkeypatch.delenv("ARK_DEV_ALLOW_UNVERIFIED_CLICK", raising=False)
    taint.tracker().reset()
    grants.store().revoke_all()
    input_lock._reset_for_tests()
    notifications._reset_for_tests()
    before = user_policy.current()
    yield
    taint.tracker().reset()
    grants.store().revoke_all()
    user_policy._set_current(before)


def tool(cap, risk="medium", name=None):
    return ToolDefinition(name=name or f"t_{cap.replace('.', '_')}_{risk}", description="test tool",
                          input_schema={"type": "object", "properties": {}}, capability=cap, risk_level=risk)


def live_engine(base=None, approval_manager=None):
    """An engine whose user layer is the LIVE policy + grants, like api.main's."""
    return PermissionEngine(base or PermissionPolicy.default(), approval_manager=approval_manager,
                            user_policy=user_policy.decide_for_engine)


def boundary_with(*native_tools, base=None, mgr=None):
    reg = ToolRegistry()
    for t in native_tools:
        reg.register(t)
    mgr = mgr or ApprovalManager()
    return ExecutionBoundary(reg, live_engine(base, mgr), approval_manager=mgr), mgr


def _approved(mgr, task_id, tool_name, cap, risk, args=None):
    req = mgr.create_request(task_id, tool_name, cap, risk, args or {}, "r")
    mgr.approve(req.approval_id, channel="click")
    return req.approval_id


@pytest.fixture
def api():
    import api.main as main
    return TestClient(main.app), main._approval_manager


# ═══ B: taint ════════════════════════════════════════════════════════════
@pytest.mark.parametrize("cap", sorted(taint.TAINTING_CAPABILITIES))
def test_each_untrusted_source_taints_the_turn(cap):
    reader = NativeTool(tool(cap, "low", name="reader"), lambda a: "untrusted text")
    actor = NativeTool(tool("system.volume_control", "medium", name="actor"), lambda a: "done")
    user_policy._set_current(user_policy.UserPolicy("balanced", {"system.volume_control": {"decision": "allow"}}))
    base = PermissionPolicy(allowed_capabilities={cap}, max_auto_allow_risk="low",
                            approval_required_capabilities={"system.volume_control"})
    b, _ = boundary_with(reader, actor, base=base)
    assert b.execute("actor", {}, context={"task_id": "clean"}).success          # Allowed by the user
    assert b.execute("reader", {}, context={"task_id": "turn1"}).success
    assert taint.tracker().sources("turn1") == {cap}
    res = b.execute("actor", {}, context={"task_id": "turn1"})
    assert not res.success and res.permission_decision["decision"] == "ask" and res.tainted is True
    assert b.execute("actor", {}, context={"task_id": "turn2"}).success          # other turns unaffected


def test_real_tools_that_taint_are_exactly_the_untrusted_readers(monkeypatch):
    from app.tool_registry import register_default_tools
    for flag in ("ARK_ALLOW_DESKTOP_INPUT", "ARK_ALLOW_BROWSER", "ARK_ALLOW_CLIPBOARD_READ", "ARK_ALLOW_CLIPBOARD_WRITE",
                 "ARK_ALLOW_SCREEN_READ", "ARK_ALLOW_GOOGLE", "ARK_ALLOW_FULL_DISK_ACCESS",
                 "ARK_ALLOW_WINDOW_CONTROL", "ARK_ALLOW_SYSTEM_SETTINGS"):
        monkeypatch.setenv(flag, "1")
    reg = ToolRegistry()
    register_default_tools(reg)
    tainting = {n for n in reg.list_tool_names() if taint.taints(reg.get(n).definition)}
    assert tainting == {
        "search_web", "browser_read_page", "browser_discover", "browser_navigate", "browser_click", "browser_type",
        "ask_about_screen", "list_window_controls", "list_open_applications", "invoke_ui_element", "set_ui_value",
        "run_ui_sequence", "read_clipboard", "ask_document", "discover_and_answer", "transcribe_and_answer_audio",
        "discover_and_answer_audio", "list_sandbox_files", "read_unrestricted_file", "search_file_names",
        "search_file_contents", "search_watched_folders", "gmail_unread_summary", "calendar_today",
        "calendar_upcoming", "analyze_codebase", "run_sandbox_python", "list_windows",
        "research",                                   # reads file and web text: untrusted
    }


def test_a_caller_cannot_untaint_a_turn():
    reader = NativeTool(tool("web.search", "low", name="reader"), lambda a: "page")
    actor = NativeTool(tool("system.volume_control", "medium", name="actor"), lambda a: "done")
    user_policy._set_current(user_policy.UserPolicy("balanced", {"system.volume_control": {"decision": "allow"}}))
    b, _ = boundary_with(reader, actor, base=PermissionPolicy(allowed_capabilities={"web.search"},
                                                              approval_required_capabilities={"system.volume_control"}))
    b.execute("reader", {}, context={"task_id": "T"})
    assert not b.execute("actor", {}, context={"task_id": "T", "tainted": False}).success


def test_taint_keeps_low_allows_but_drops_grants_above_low():
    reader = NativeTool(tool("email.read", "low", name="reader"), lambda a: "mail")
    low = NativeTool(tool("system.clock_read", "low", name="low"), lambda a: "noon")
    med = ToolDefinition("med", "d", {"type": "object", "properties": {"app_id": {"type": "string"}}},
                         capability="desktop.launch_known_app", risk_level="medium")
    grants.store().create("desktop.launch_known_app", "apps", ["code.exe"], 5)
    b, _ = boundary_with(reader, low, NativeTool(med, lambda a: "ok"),
                         base=PermissionPolicy(allowed_capabilities={"email.read", "system.clock_read"},
                                               approval_required_capabilities={"desktop.launch_known_app"}))
    assert b.execute("med", {"app_id": "code.exe"}, context={"task_id": "G"}).success      # grant applies
    b.execute("reader", {}, context={"task_id": "G"})
    assert b.execute("low", {}, context={"task_id": "G"}).success                          # LOW still fine
    assert not b.execute("med", {"app_id": "code.exe"}, context={"task_id": "G"}).success  # grant dropped


def test_screenshot_saving_does_not_taint():
    assert not taint.taints(tool("desktop.screen_read", "medium", name="take_screenshot"))
    assert taint.taints(tool("desktop.screen_read", "high", name="ask_about_screen"))


def test_runtime_logs_taint_from_the_boundary():
    src = (REPO / "app" / "agent_runtime.py").read_text(encoding="utf-8")
    assert 'getattr(exec_result, "tainted", None)' in src


# ═══ C: window control with a fake desktop ══════════════════════════════
class FakeDesk:
    """Stands in for user32 + the window table. Rects are [l, t, r, b]."""

    def __init__(self):
        self.win = {
            101: {"pid": 5001, "image": r"C:\Windows\notepad.exe", "class": "Notepad", "title": "notes - Notepad",
                  "rect": [100, 100, 900, 700], "state": "normal"},
            102: {"pid": 5002, "image": r"C:\Program Files\Google\Chrome\chrome.exe", "class": "Chrome_WidgetWin_1",
                  "title": "notepad.exe - definitely notepad", "rect": [0, 0, 1000, 800], "state": "maximized"},
            103: {"pid": os.getpid(), "image": r"C:\ARK\python\pythonw.exe", "class": "TkTopLevel",
                  "title": "ARK", "rect": [1500, 800, 1900, 1000], "state": "normal"},
            104: {"pid": 5004, "image": r"C:\ARK\window\electron.exe", "class": "Chrome_WidgetWin_1",
                  "title": "ARK settings", "rect": [200, 200, 1200, 900], "state": "normal"},
            105: {"pid": 5005, "image": r"C:\Windows\SystemApps\SecHealthUI.exe", "class": "x",
                  "title": "Windows Security", "rect": [10, 10, 500, 500], "state": "normal"},
        }
        self.fg = 102
        self.closed = []

    @staticmethod
    def h(x):
        return getattr(x, "value", x)

    # user32 surface used by app.windows_control
    def SetWindowPos(self, hwnd, after, x, y, cx, cy, flags):
        w = self.win[self.h(hwnd)]
        l, t, r, b = w["rect"]
        if flags & 0x2:  # SWP_NOMOVE
            x, y = l, t
        if flags & 0x1:  # SWP_NOSIZE
            cx, cy = r - l, b - t
        w["rect"] = [x, y, x + cx, y + cy]
        return 1

    def ShowWindow(self, hwnd, cmd):
        self.win[self.h(hwnd)]["state"] = {6: "minimized", 3: "maximized", 9: "normal", 1: "normal"}[cmd]
        return 1

    def PostMessageW(self, hwnd, msg, w, l):
        self.closed.append(self.h(hwnd))
        return 1

    def IsIconic(self, hwnd):
        return self.win[self.h(hwnd)]["state"] == "minimized"

    def IsZoomed(self, hwnd):
        return self.win[self.h(hwnd)]["state"] == "maximized"

    def IsWindow(self, hwnd):
        return self.h(hwnd) in self.win

    def GetForegroundWindow(self):
        return self.fg

    def SetForegroundWindow(self, hwnd):
        self.fg = self.h(hwnd)
        return 1

    def BringWindowToTop(self, hwnd):
        return 1

    def AttachThreadInput(self, *a):
        return 1

    def GetWindowThreadProcessId(self, hwnd, p):
        return 1


@pytest.fixture
def desk(monkeypatch):
    from app import windows_control as wc
    d = FakeDesk()
    monkeypatch.setattr(wc, "user32", d)
    monkeypatch.setattr(wc, "_top_level_windows", lambda: [
        {"hwnd": h, "pid": w["pid"], "image": w["image"], "created": f"c{w['pid']}", "class": w["class"],
         "title": w["title"]} for h, w in d.win.items()])
    monkeypatch.setattr(wc, "_pid_of", lambda h: d.win[d.h(h)]["pid"] if d.h(h) in d.win else 0)
    by_pid = lambda pid: next(((w["image"], f"c{pid}") for w in d.win.values() if w["pid"] == pid), ("", ""))
    monkeypatch.setattr(wc, "_image_and_created", by_pid)
    monkeypatch.setattr(wc, "_class_of", lambda h: d.win[d.h(h)]["class"])
    monkeypatch.setattr(wc, "_rect", lambda h: list(d.win[d.h(h)]["rect"]))
    monkeypatch.setattr(wc, "_state", lambda h: d.win[d.h(h)]["state"])
    monkeypatch.setattr(wc, "_get_placement", lambda h: {"flags": 0, "showCmd": {"normal": 1, "maximized": 3,
                                                                                 "minimized": 2}[d.win[h]["state"]],
                                                         "min": [0, 0], "max": [0, 0], "normal": list(d.win[h]["rect"]),
                                                         "rect": list(d.win[h]["rect"])})

    def set_placement(h, p):
        d.win[h]["state"] = {1: "normal", 3: "maximized", 2: "minimized"}[p["showCmd"]]
        d.win[h]["rect"] = list(p["rect"])
    monkeypatch.setattr(wc, "_set_placement", set_placement)
    monkeypatch.setattr(wc, "_frame_margins", lambda h: (0, 0, 0, 0))
    monkeypatch.setattr(wc, "_work_area", lambda h: (0, 0, 1920, 1040))
    return d


@pytest.fixture
def window_boundary(desk):
    from app.tool_registry import build_undo_action_tool, build_window_control_tools
    user_policy._set_current(user_policy.UserPolicy("balanced"))
    reg = ToolRegistry()
    for t in build_window_control_tools() + [build_undo_action_tool()]:
        reg.register(t)
    mgr = ApprovalManager()
    return ExecutionBoundary(reg, live_engine(approval_manager=mgr), approval_manager=mgr), mgr, desk


def run(b, name, args, task="w1", **ctx):
    return b.execute(name, args, context={"task_id": task, **ctx})


def run_approved(b, mgr, name, args, task="w1"):
    d = b.registry.get(name).definition
    aid = _approved(mgr, task, name, d.capability, d.risk_level.value, args)
    return run(b, name, args, task, approval_id=aid)


def undo(b, mgr, task="w1", **args):
    """S3 undo: undo_action (LOW) only looks up the inverse; the inverse then
    runs as its own call through the boundary, with its own permission check
    (approved by a click when it asks)."""
    out = run(b, "undo_action", args, task)
    inverse = (out.output or {}).get("inverse")
    if not inverse:
        return out, None
    res = run(b, inverse["tool_name"], inverse["arguments"], task)
    if not res.success and (res.permission_decision or {}).get("decision") == "ask":
        res = run_approved(b, mgr, inverse["tool_name"], inverse["arguments"], task)
    return out, res


def test_move_resize_snap_through_the_boundary_and_undo_restores(window_boundary):
    b, mgr, d = window_boundary
    res = run(b, "move_window", {"process_image": "notepad.exe", "x": 300, "y": 50})
    assert res.success and d.win[101]["rect"] == [300, 50, 1100, 650]       # Balanced: LOW just happens
    assert res.decision_source == "user_policy"
    run(b, "resize_window", {"process_image": "notepad.exe", "width": 640, "height": 480})
    assert d.win[101]["rect"] == [300, 50, 940, 530]
    run(b, "snap_window", {"process_image": "notepad.exe", "position": "left"})
    assert d.win[101]["rect"] == [0, 0, 960, 1040]
    # newest first; each inverse runs through the boundary (restore_window_placement, LOW)
    for expected in ([300, 50, 940, 530], [300, 50, 1100, 650], [100, 100, 900, 700]):
        out, res = undo(b, mgr)
        assert out.output["inverse"]["tool_name"] == "restore_window_placement", out.output
        assert res.success and d.win[101]["rect"] == expected


def test_undo_refuses_if_the_window_moved_since_or_closed(window_boundary):
    b, mgr, d = window_boundary
    run(b, "move_window", {"process_image": "notepad.exe", "x": 10, "y": 10})
    d.win[101]["rect"] = [500, 500, 1300, 1100]                              # the user moved it
    out, res = undo(b, mgr)
    assert res is None and out.output["inverse"] is None and "moved since" in out.output["message"]
    assert d.win[101]["rect"] == [500, 500, 1300, 1100]
    run(b, "move_window", {"process_image": "notepad.exe", "x": 20, "y": 20})
    del d.win[101]
    assert "closed" in undo(b, mgr)[0].output["message"]


def test_undo_refuses_when_the_user_turned_the_capability_off(window_boundary):
    b, mgr, d = window_boundary
    run(b, "move_window", {"process_image": "notepad.exe", "x": 10, "y": 10})
    user_policy._set_current(user_policy.UserPolicy("balanced", {"desktop.window": {"decision": "deny"}}))
    out, res = undo(b, mgr)          # the inverse gets the FULL permission check: the user's Deny applies
    assert not res.success and res.permission_decision["decision"] == "deny" and d.win[101]["rect"][:2] == [10, 10]


def test_state_focus_and_close(window_boundary):
    b, mgr, d = window_boundary
    assert run(b, "set_window_state", {"process_image": "notepad.exe", "state": "maximized"}).success
    assert d.win[101]["state"] == "maximized"
    assert undo(b, mgr)[1].success and d.win[101]["state"] == "normal"
    assert run(b, "focus_window", {"process_image": "notepad.exe"}).success and d.fg == 101
    assert undo(b, mgr)[1].success and d.fg == 102
    assert not run(b, "close_window", {"process_image": "notepad.exe"}).success   # MEDIUM: asks
    out = run_approved(b, mgr, "close_window", {"process_image": "notepad.exe"})
    assert out.success and d.closed == [101] and out.output["undo_id"] is None


def test_targets_are_programs_never_titles(window_boundary):
    b, mgr, d = window_boundary
    # chrome's title says "notepad.exe"; the real notepad window is the one moved
    run(b, "move_window", {"process_image": "notepad.exe", "x": 1, "y": 2})
    assert d.win[101]["rect"][:2] == [1, 2] and d.win[102]["rect"] == [0, 0, 1000, 800]
    # a window_id must belong to the named program
    res = run(b, "move_window", {"process_image": "notepad.exe", "window_id": 102, "x": 5, "y": 5})
    assert not res.success and "isn't an open notepad.exe window" in res.error["message"]
    # list_windows needs approval (MEDIUM) and hides ARK's and security windows
    listed = run_approved(b, mgr, "list_windows", {})
    images = {w["process_image"] for w in listed.output["windows"]}
    assert images == {"notepad.exe", "chrome.exe"}
    assert taint.tracker().is_tainted("w1")                                    # titles are untrusted


@pytest.mark.parametrize("image", ["pythonw.exe", "electron.exe", "SecHealthUI.exe"])
def test_ark_and_security_windows_are_refused(window_boundary, image):
    b, mgr, d = window_boundary
    res = run(b, "move_window", {"process_image": image, "x": 0, "y": 0})
    assert not res.success
    assert "ARK" in res.error["message"] or "security" in res.error["message"]


def test_ambiguous_program_is_refused(window_boundary):
    b, mgr, d = window_boundary
    d.win[106] = dict(d.win[101], rect=[0, 0, 10, 10])
    res = run(b, "move_window", {"process_image": "notepad.exe", "x": 0, "y": 0})
    assert not res.success and "2 windows" in res.error["message"] and d.win[101]["rect"] == [100, 100, 900, 700]
    assert run(b, "move_window", {"process_image": "notepad.exe", "window_id": 106, "x": 3, "y": 3}).success


def test_window_floor_helper():
    from app.desktop_input_safety import is_window_target_hard_denied as denied
    assert denied("C:/x/pythonw.exe")[0] and denied("electron.exe")[0] and denied("LogonUI.exe")[0]
    assert denied("notepad.exe", "Shell_TrayWnd")[0] and denied("notepad.exe", "TkTopLevel")[0]
    assert denied("notepad.exe", "Notepad", os.getpid())[0] and denied("")[0]
    assert not denied("chrome.exe", "Chrome_WidgetWin_1", 999999)[0]


# ═══ C: device controls with fake Windows APIs ══════════════════════════
@pytest.fixture
def devices(monkeypatch):
    from app import system_settings as ss
    state = {"wifi": "on", "bluetooth": "off", "focus_assist": "off", "power_mode": "balanced"}
    writes = []
    for k in state:
        monkeypatch.setitem(ss._READERS, k, (lambda k=k: state[k]))
        monkeypatch.setitem(ss._WRITERS, k, (lambda v, k=k: (writes.append((k, v)), state.__setitem__(k, v))))
    monkeypatch.setattr(ss, "radio_state", lambda kind: state[kind])
    monkeypatch.setattr(ss, "focus_assist_mode", lambda: state["focus_assist"])
    monkeypatch.setattr(ss, "power_mode", lambda: state["power_mode"])
    from app.tool_registry import build_device_control_tools, build_undo_action_tool
    user_policy._set_current(user_policy.UserPolicy("balanced"))
    reg = ToolRegistry()
    for t in build_device_control_tools() + [build_undo_action_tool()]:
        reg.register(t)
    mgr = ApprovalManager()
    return ExecutionBoundary(reg, live_engine(approval_manager=mgr), approval_manager=mgr), mgr, state, writes


def test_device_status_is_low_and_has_no_untrusted_text(devices):
    b, mgr, state, writes = devices
    res = run(b, "get_device_status", {})
    assert res.success and res.output == state and writes == []
    assert not taint.tracker().is_tainted("w1")


def test_focus_assist_toggle_and_undo(devices):
    b, mgr, state, writes = devices
    res = run(b, "set_focus_assist", {"mode": "priority"})                    # LOW: Balanced allows
    assert res.success and state["focus_assist"] == "priority" and res.output["undo_id"]
    assert run(b, "set_focus_assist", {"mode": "priority"}).output["changed"] is False
    out, res = undo(b, mgr)
    assert res.success and state["focus_assist"] == "off"


def test_radio_changes_ask_and_undo_refuses_after_outside_change(devices):
    b, mgr, state, writes = devices
    assert not run(b, "set_wifi", {"on": False}).success and writes == []    # MEDIUM: asks
    out = run_approved(b, mgr, "set_wifi", {"on": False})
    assert out.success and state["wifi"] == "off"
    state["wifi"] = "on"                                                     # someone turned it back on
    out, res = undo(b, mgr)
    assert res is None and "changed since" in out.output["message"]
    assert writes == [("wifi", "off")]


def test_power_mode_and_lock_screen_risk(devices):
    b, mgr, state, writes = devices
    assert b.registry.get("set_power_mode").definition.risk_level.value == "medium"
    assert b.registry.get("lock_screen").definition.risk_level.value == "low"
    out = run_approved(b, mgr, "set_power_mode", {"mode": "best_performance"})
    assert out.success and state["power_mode"] == "best_performance"
    assert not run(b, "set_power_mode", {"mode": "turbo"}, task="w2").success


# ═══ C: notifications ═══════════════════════════════════════════════════
def test_show_notification_is_sanitised_rate_limited_and_queued():
    t = [0.0]
    out = notifications.show_notification({"text": "Hi\x00 there\u202e\nfriend"}, clock=lambda: t[0])
    assert out["text"] == "ARK note: Hi there friend"
    notifications.show_notification({"text": "x" * 500}, clock=lambda: t[0])
    notifications.show_notification({"text": "three"}, clock=lambda: t[0])
    with pytest.raises(notifications.NotificationError):
        notifications.show_notification({"text": "four"}, clock=lambda: t[0])
    t[0] = 61
    notifications.show_notification({"text": "later"}, clock=lambda: t[0])
    items = notifications.take()
    assert [len(i["text"]) <= 130 for i in items] == [True] * 4 and notifications.take() == []


def test_assistant_shows_queued_notifications():
    from ark.assistant.reminders import ReminderWatcher
    shown = []

    class Client:
        def take_notifications(self):
            return [{"text": "ARK: done"}]

        def due_reminders(self):
            return []

    w = ReminderWatcher(Client(), controller=None, notify=shown.append)
    w.poll_once()
    assert shown == ["ARK: done"]


def test_notifications_endpoint(api):
    client, _ = api
    notifications.show_notification({"text": "hello"})
    assert client.post("/api/v1/agent/notifications/take").json() == {"notifications": [
        {"text": "ARK note: hello", "queued_at": pytest.approx(__import__("time").time(), abs=60)}]}


# ═══ C: registration and naming ═════════════════════════════════════════
S2_WINDOW = {"list_windows", "focus_window", "move_window", "resize_window", "snap_window", "set_window_state",
             "close_window"}
S2_DEVICE = {"get_device_status", "set_wifi", "set_bluetooth", "set_focus_assist", "set_power_mode", "lock_screen"}


def _names(monkeypatch, **flags):
    from app.tool_registry import register_default_tools
    for f in ("ARK_ALLOW_WINDOW_CONTROL", "ARK_ALLOW_SYSTEM_SETTINGS"):
        monkeypatch.delenv(f, raising=False)
    for f, v in flags.items():
        monkeypatch.setenv(f, v)
    reg = ToolRegistry()
    register_default_tools(reg)
    return set(reg.list_tool_names()), reg


@pytest.mark.skipif(sys.platform != "win32", reason="Windows-only tools")
def test_flags_are_off_by_default_and_gate_the_tools(monkeypatch):
    names, _ = _names(monkeypatch)
    assert not names & (S2_WINDOW | S2_DEVICE | {"undo_action"}) and "show_notification" in names
    names, _ = _names(monkeypatch, ARK_ALLOW_WINDOW_CONTROL="1")
    assert S2_WINDOW | {"undo_action"} <= names and not names & S2_DEVICE
    names, reg = _names(monkeypatch, ARK_ALLOW_SYSTEM_SETTINGS="1")
    assert S2_DEVICE | {"undo_action"} <= names and not names & S2_WINDOW
    for n in S2_WINDOW | S2_DEVICE | {"undo_action", "show_notification"}:
        if n in names:
            d = reg.get(n).definition
            assert "setting" not in n and "setting" not in d.capability   # never confused with ARK's own settings


def test_new_flags_are_not_in_the_default_environment():
    for f in ("ARK_ALLOW_WINDOW_CONTROL", "ARK_ALLOW_SYSTEM_SETTINGS", "ARK_DEV_ALLOW_UNVERIFIED_CLICK"):
        assert os.environ.get(f, "") in ("", "0")


def test_balanced_profile_decisions_for_s2_tools():
    pol = user_policy.UserPolicy("balanced")
    e = PermissionEngine(user_policy=lambda t, a, c: pol.decide(t, a, c, None))
    assert e.evaluate(tool("desktop.window", "low")).decision == Decision.ALLOW
    assert e.evaluate(tool("desktop.window", "medium")).decision == Decision.ASK
    assert e.evaluate(tool("system.device_control", "low")).decision == Decision.ALLOW
    assert e.evaluate(tool("system.device_control", "medium")).decision == Decision.ASK
    assert e.evaluate(tool("assistant.undo", "medium")).decision == Decision.ASK
    cautious = user_policy.UserPolicy("cautious")
    e2 = PermissionEngine(user_policy=lambda t, a, c: cautious.decide(t, a, c, None))
    assert e2.evaluate(tool("desktop.window", "low")).decision == Decision.ASK


def test_undo_journal_holds_no_titles_and_lives_in_protected_ark_dir(window_boundary, monkeypatch):
    b, mgr, d = window_boundary
    run(b, "move_window", {"process_image": "notepad.exe", "x": 7, "y": 7})
    text = Path(os.environ["ARK_UNDO_JOURNAL"]).read_text()
    assert "notes - Notepad" not in text and "notepad.exe" in text
    monkeypatch.delenv("ARK_UNDO_JOURNAL")
    from app.path_safety import is_path_hard_denied
    assert is_path_hard_denied(str(undo_journal.journal_path()))[0]
