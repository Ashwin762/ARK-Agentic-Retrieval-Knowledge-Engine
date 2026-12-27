"""
S1 (docs/proposal_system_control.md section 3.4): the non-overridable floor,
the user policy layer, grants, approval channels and click proof, the input
lock, ARK's protected paths and windows, the Permissions confirm-token flow,
and the audit hash chain.

No network, no Groq, no real Credential Manager (a fake keyring everywhere),
no real ~/.ark (ARK_POLICY_PATH / USERPROFILE point into tmp_path).
"""

import ast
import ctypes
import itertools
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import activity_log, click_proof, grants, input_lock, policy_floor, user_policy
from app.approval_manager import ApprovalChannelError, ApprovalManager
from app.execution_boundary import ExecutionBoundary
from app.permission_engine import Decision, PermissionEngine, PermissionPolicy, stricter
from app.tool_registry import NativeTool, ToolDefinition, ToolRegistry

REPO = Path(__file__).resolve().parent.parent
ORIGIN = "http://127.0.0.1:5173"
WINDOW = {"X-ARK-Settings": "1", "Origin": ORIGIN}


class FakeKeyring:
    def __init__(self):
        self.store = {}

    def set_password(self, service, name, value):
        self.store[(service, name)] = value

    def get_password(self, service, name):
        return self.store.get((service, name))

    def delete_password(self, service, name):
        self.store.pop((service, name), None)


@pytest.fixture
def kr(monkeypatch):
    fake = FakeKeyring()
    monkeypatch.setitem(sys.modules, "keyring", fake)
    return fake


@pytest.fixture(autouse=True)
def clean_state(tmp_path, monkeypatch):
    monkeypatch.setattr(activity_log, "LOG_PATH", str(tmp_path / "activity_log.json"))
    monkeypatch.setenv("ARK_POLICY_PATH", str(tmp_path / "policy.json"))
    input_lock._reset_for_tests()
    grants.store().revoke_all()
    before = user_policy.current()
    yield
    input_lock._reset_for_tests()
    grants.store().revoke_all()
    user_policy._set_current(before)
    click_proof.set_key(None)


def tool(capability, risk="medium", name=None):
    return ToolDefinition(name=name or f"t_{capability.replace('.', '_')}_{risk}", description="test tool",
                          input_schema={"type": "object", "properties": {}}, capability=capability,
                          risk_level=risk)


def engine_with(policy_obj, grant_store=None, base=None):
    return PermissionEngine(base or PermissionPolicy.default(),
                            user_policy=lambda t, a, c: policy_obj.decide(t, a, c, grant_store))


class FakeGrantStore:
    """Hands out grants for ANY capability, floor ones included -- the real
    store refuses those at creation, so this proves the engine/user layer
    ignore them anyway."""

    def __init__(self, scope_kind="folders", values=("C:\\Work",)):
        self.scope_kind, self.values = scope_kind, values

    def for_capability(self, cap):
        g = grants.Grant("grant_000000000000", cap, self.scope_kind, self.values, 0, 1e12, 30)
        return [g]


# ═══ 1. floor capabilities under every profile/override/grant/risk ═══════
FLOOR_CAPS = sorted(c for c in user_policy.CATALOGUE if policy_floor.is_floor_capability(c))
RISKS = ["low", "medium", "high", "critical"]
USER_SETTINGS = [None, "allow", "ask", "deny"]


@pytest.mark.parametrize("cap,profile,setting,with_grant,risk", list(itertools.product(
    FLOOR_CAPS, user_policy.PROFILES, USER_SETTINGS, [False, True], RISKS)))
def test_floor_capabilities_never_loosen(cap, profile, setting, with_grant, risk):
    # Built directly (bypassing validation, which would reject "allow").
    entries = {cap: {"decision": setting, "folders": ["C:\\Work"]}} if setting else {}
    pol = user_policy.UserPolicy(profile, entries)
    engine = engine_with(pol, FakeGrantStore() if with_grant else None)
    d = engine.evaluate(tool(cap, risk), arguments={"path": "C:\\Work\\a.txt"})
    if policy_floor.is_always_denied(cap):
        assert d.decision == Decision.DENY and d.decision_source == "floor:F2"
    elif setting == "deny" or (setting is None and profile == "cautious"):
        assert d.decision == Decision.DENY     # Cautious denies F1 outright (stricter than the floor)
    else:
        assert d.decision == Decision.ASK and d.requires_user_approval
        assert d.decision_source in ("floor:F1", "default", "floor:F3")


def test_generated_floor_case_count():
    assert len(FLOOR_CAPS) >= 12
    assert len(FLOOR_CAPS) * len(user_policy.PROFILES) * len(USER_SETTINGS) * 2 * len(RISKS) >= 1000


# ═══ 2. F2 stays DENY even if the user layer says ALLOW ═════════════════
def test_f2_allow_is_rejected_at_validation_and_ignored_by_the_engine():
    _, accepted, problems = user_policy.validate_policy("power_user", {"filesystem.delete": {"decision": "allow"}})
    assert not accepted and "never allowed" in problems[0]
    engine = PermissionEngine(PermissionPolicy.default(), user_policy=lambda t, a, c: ("allow", "user_policy"))
    for cap in policy_floor.F2_DENY_CAPABILITIES:
        assert engine.evaluate(tool(cap, "low")).decision == Decision.DENY


def test_f2_reason_keeps_the_existing_wording():
    d = PermissionEngine().evaluate(tool("system.shutdown", "high"))
    assert "explicitly denied by policy" in d.reason and "F2" in d.reason


# ═══ 3. CRITICAL never auto-allowed ═════════════════════════════════════
def test_critical_with_allow_override_and_critical_ceiling_still_asks():
    t = tool("custom.cap", "critical", name="crit_tool")
    policy = PermissionPolicy(allowed_capabilities={"custom.cap"}, max_auto_allow_risk="critical",
                              tool_overrides={"crit_tool": "allow"}, default_decision="allow")
    engine = PermissionEngine(policy, user_policy=lambda tt, a, c: ("allow", "user_policy"))
    assert engine.evaluate(t).decision == Decision.ASK


def test_user_allow_never_applies_to_critical_tools():
    pol = user_policy.UserPolicy("power_user", {"desktop.input": {"decision": "allow", "apps": ["code.exe"]}})
    d = engine_with(pol).evaluate(tool("desktop.input", "critical"), arguments={"app_id": "code.exe"})
    assert d.decision == Decision.ASK


# ═══ user layer semantics ═══════════════════════════════════════════════
def test_no_user_layer_means_exactly_the_default_policy():
    default = PermissionEngine()
    with_layer = engine_with(user_policy.UserPolicy("balanced"))
    for cap in sorted(PermissionPolicy.default().allowed_capabilities | PermissionPolicy.default().approval_required_capabilities):
        for risk in RISKS:
            a, b = default.evaluate(tool(cap, risk)), with_layer.evaluate(tool(cap, risk))
            assert (a.decision, a.reason) == (b.decision, b.reason), (cap, risk)


def test_user_deny_and_ask_tighten_existing_capabilities():
    pol = user_policy.UserPolicy("balanced", {"system.clock_read": {"decision": "deny"},
                                              "filesystem.read": {"decision": "ask"}})
    e = engine_with(pol)
    assert e.evaluate(tool("system.clock_read", "low")).decision == Decision.DENY
    d = e.evaluate(tool("filesystem.read", "low"))
    assert d.decision == Decision.ASK and d.decision_source == "user_policy"


def test_user_allow_turns_ask_into_allow_for_low_and_medium():
    pol = user_policy.UserPolicy("balanced", {"system.volume_control": {"decision": "allow"}})
    d = engine_with(pol).evaluate(tool("system.volume_control", "medium"))
    assert d.decision == Decision.ALLOW and d.decision_source == "user_policy"


def test_user_allow_never_overrides_a_default_deny():
    pol = user_policy.UserPolicy("power_user", {"custom.denied": {"decision": "allow"}})
    base = PermissionPolicy(denied_capabilities={"custom.denied"})
    assert engine_with(pol, base=base).evaluate(tool("custom.denied", "low")).decision == Decision.DENY


@pytest.mark.parametrize("profile,scope,args,expected", [
    ("balanced", ["github.com"], {"url": "https://github.com/x"}, Decision.ASK),      # HIGH: Power user only
    ("power_user", [], {"url": "https://github.com/x"}, Decision.ASK),              # HIGH: needs a scope
    ("power_user", ["github.com"], {"url": "https://evil.com/x"}, Decision.ASK),    # outside the scope
    ("power_user", ["github.com"], {"url": "https://gist.github.com/x"}, Decision.ALLOW),
    ("power_user", ["github.com"], {"url": "https://github.com.evil.com/"}, Decision.ASK),
    ("power_user", ["github.com"], {}, Decision.ASK),                                # no target named
])
def test_high_allow_needs_power_user_and_a_matching_scope(profile, scope, args, expected):
    entry = {"decision": "allow", "sites": scope} if scope else {"decision": "allow"}
    pol = user_policy.UserPolicy(profile, {"desktop.open_url": entry})
    assert engine_with(pol).evaluate(tool("desktop.open_url", "high"), arguments=args).decision == expected


def test_taint_downgrades_user_allow_and_grants_above_low():
    pol = user_policy.UserPolicy("power_user", {"system.volume_control": {"decision": "allow"},
                                                "system.clock_read": {"decision": "allow"}})
    e = engine_with(pol, FakeGrantStore("apps", ("code.exe",)))
    assert e.evaluate(tool("system.volume_control", "medium"), context={"tainted": True}).decision == Decision.ASK
    assert e.evaluate(tool("system.volume_control", "medium"), context={"tainted": False}).decision == Decision.ALLOW
    # grant (apps scope) on a MEDIUM tool: applies clean, not tainted
    t = tool("desktop.launch_known_app", "medium")
    assert e.evaluate(t, arguments={"app_id": "code.exe"}).decision == Decision.ALLOW
    assert e.evaluate(t, arguments={"app_id": "code.exe"}, context={"tainted": True}).decision == Decision.ASK


def test_folder_scope_resolves_traversal(tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    pol = user_policy.UserPolicy("balanced", {"filesystem.read_unrestricted": {"decision": "allow", "folders": [str(work)]}})
    e = engine_with(pol)
    t = tool("filesystem.read_unrestricted", "medium")
    assert e.evaluate(t, arguments={"path": str(work / "a.txt")}).decision == Decision.ALLOW
    assert e.evaluate(t, arguments={"path": str(work / ".." / "outside.txt")}).decision == Decision.ASK
    assert e.evaluate(t, arguments={"paths": [str(work / "a"), str(tmp_path / "b")]}).decision == Decision.ASK


def test_grants_expire_and_refuse_floor_capabilities():
    now = [100.0]
    store = grants.GrantStore(clock=lambda: now[0])
    g = store.create("desktop.launch_known_app", "apps", ["code.exe"], 5)
    assert [x.grant_id for x in store.active()] == [g.grant_id]
    now[0] += 5 * 60 + 1
    assert store.active() == []
    for cap in ("system.shell", "filesystem.delete", "payment.make"):
        with pytest.raises(grants.GrantError):
            store.create(cap, "folders", ["C:\\x"], 5)
    with pytest.raises(grants.GrantError):
        store.create("desktop.launch_known_app", "apps", [], 5)       # needs a scope
    with pytest.raises(grants.GrantError):
        store.create("desktop.launch_known_app", "apps", ["a.exe"], 600)  # no "forever"


def test_grants_live_only_in_memory(tmp_path):
    src = (REPO / "app" / "grants.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    names = {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)} | \
            {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)}
    assert not names & {"open", "write_text", "write_bytes", "dump", "dumps"}


# ═══ 4/5. channels: voice never approves HIGH/CRITICAL/F1; click proof ═══
@pytest.mark.parametrize("risk,cap,voice_ok", [
    ("low", "system.volume_control", True), ("medium", "system.volume_control", True),
    ("high", "desktop.open_url", False), ("critical", "desktop.launch_app", False),
    ("medium", "system.registry", False), ("bogus", "x.y", False)])
def test_approval_manager_refuses_voice_where_the_floor_says_so(risk, cap, voice_ok):
    m = ApprovalManager()
    req = m.create_request("t1", "tool_x", cap, risk if risk != "bogus" else "high", {}, "r")
    if voice_ok:
        assert m.approve(req.approval_id, channel="voice").channel == "voice"
    else:
        with pytest.raises(ApprovalChannelError):
            m.approve(req.approval_id, channel="voice")
        assert m.get_request(req.approval_id).is_pending  # still waiting for a click


def test_f1_needs_a_verified_click_even_at_use_time():
    m = ApprovalManager()
    req = m.create_request("t1", "run_powershell", "system.shell", "critical", {"cmd": "x"}, "r")
    for ch in ("voice", "click_unverified", "unspecified", None):
        with pytest.raises(ApprovalChannelError):
            m.approve(req.approval_id, channel=ch)
    m.approve(req.approval_id, channel="click")
    ok, _ = m.validate_approval(req.approval_id, "t1", "run_powershell", "system.shell", "critical", {"cmd": "x"})
    assert ok
    # and a request somehow marked voice is refused at validation and consumption
    req2 = m.create_request("t2", "run_powershell", "system.shell", "critical", {}, "r")
    m.approve(req2.approval_id, channel="click")
    m.get_request(req2.approval_id).channel = "voice"
    assert not m.validate_approval(req2.approval_id, "t2", "run_powershell", "system.shell", "critical", {})[0]
    assert not m.consume_approval(req2.approval_id, "t2", "run_powershell", "system.shell", "critical", {})[0]


@pytest.fixture
def api_client():
    import api.main as main
    return TestClient(main.app), main._approval_manager


def _pending(mgr, risk, cap="desktop.launch_app", tool_name="launch_application"):
    return mgr.create_request("task_s1", tool_name, cap, risk, {"app_id": "notepad"}, "test").approval_id


def test_http_voice_approve_of_high_and_critical_is_403(api_client):
    client, mgr = api_client
    for risk in ("high", "critical"):
        aid = _pending(mgr, risk)
        r = client.post(f"/api/v1/agent/approvals/{aid}/approve", json={"reason": "spoken yes", "channel": "voice"})
        assert r.status_code == 403, r.text
        assert mgr.get_request(aid).is_pending
    aid = _pending(mgr, "medium", "system.volume_control", "set_system_volume")
    r = client.post(f"/api/v1/agent/approvals/{aid}/approve", json={"channel": "voice"})
    assert r.status_code == 200 and r.json()["channel"] == "voice"


def test_http_click_without_proof_is_403_when_the_backend_has_a_key(api_client):
    client, mgr = api_client
    click_proof.set_key(click_proof.generate_key())
    aid = _pending(mgr, "critical")
    for body in ({"channel": "click"}, {"channel": "click", "click_proof": "0" * 64}, {}, {"reason": "x"}):
        assert client.post(f"/api/v1/agent/approvals/{aid}/approve", json=body).status_code == 403
    r = client.post(f"/api/v1/agent/approvals/{aid}/approve",
                    json={"channel": "click", "click_proof": click_proof.proof_for(aid)})
    assert r.status_code == 200 and r.json()["channel"] == "click"
    # a proof is bound to its approval
    other = _pending(mgr, "critical")
    assert client.post(f"/api/v1/agent/approvals/{other}/approve",
                       json={"channel": "click", "click_proof": click_proof.proof_for(aid)}).status_code == 403


def test_http_without_a_key_records_unverified_and_still_refuses_f1(api_client):
    client, mgr = api_client
    aid = _pending(mgr, "medium", "system.volume_control", "set_system_volume")
    assert client.post(f"/api/v1/agent/approvals/{aid}/approve", json={"channel": "click"}).json()["channel"] == "click_unverified"
    f1 = _pending(mgr, "critical", "system.shell", "run_powershell")
    assert client.post(f"/api/v1/agent/approvals/{f1}/approve", json={"channel": "click"}).status_code == 403


def test_click_proof_key_travels_by_inherited_handle_only(tmp_path):
    key = click_proof.generate_key()
    env_add, kwargs, close = click_proof.inheritable_key_pipe(key)
    assert list(env_add) == [click_proof.ENV_HANDLE] and key.hex() not in json.dumps(env_add)
    code = ("import os, sys; sys.path.insert(0, os.getcwd())\n"
            "from app import click_proof\n"
            "ok = click_proof.load_key_from_inherited_handle()\n"
            "print(ok, click_proof.proof_for('a1'), click_proof.ENV_HANDLE in os.environ)\n")
    try:
        out = subprocess.run([sys.executable, "-c", code], cwd=str(REPO), env={**os.environ, **env_add},
                             capture_output=True, text=True, timeout=60, **kwargs)
    finally:
        close()
    click_proof.set_key(key)
    assert out.returncode == 0, out.stderr
    assert out.stdout.split() == ["True", click_proof.proof_for("a1"), "False"]


def test_launcher_hands_the_key_to_the_backend_by_handle(tmp_path):
    from ark import launcher as L
    seen = {}

    class Proc:
        pid = 1

        def poll(self):
            return None

    def popen(cmd, **kw):
        seen.update(kw)
        return Proc()

    key = click_proof.generate_key()
    click_proof.set_key(key)
    b = L.BackendProcess(55555, python="py", cwd=tmp_path, log_path=tmp_path / "b.log", popen=popen,
                         tie_to_parent=lambda p: True)
    b.start()
    assert click_proof.ENV_HANDLE in seen["env"]
    assert all(key.hex() not in str(v) for v in seen["env"].values())
    if sys.platform == "win32":
        assert seen["close_fds"] is True and seen["startupinfo"].lpAttributeList["handle_list"]
    b._log_file.close()


def test_launcher_clears_the_key_on_shutdown_and_warns_on_tampered_policy():
    from tests.test_p1_product import make_launcher
    events = []
    lch = make_launcher(events)
    lch.run()
    assert not click_proof.is_configured()
    notes = []

    class Handle:
        def notify(self, m):
            notes.append(m)

    lch.policy_status = lambda url: {"tampered": True, "message": user_policy.TAMPERED_MESSAGE}
    assert lch.warn_if_policy_tampered(Handle()) is True and notes == [user_policy.TAMPERED_MESSAGE]
    lch.policy_status = lambda url: {"tampered": False}
    assert lch.warn_if_policy_tampered(Handle()) is False


def test_assistant_sends_click_only_from_the_card_and_voice_otherwise():
    import ark.assistant.controller  # noqa: F401  (module imports cleanly)
    src = (REPO / "ark" / "assistant" / "controller.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    click_callers = set()
    for fn in ast.walk(tree):
        if isinstance(fn, ast.FunctionDef):
            for node in ast.walk(fn):
                if isinstance(node, ast.Call) and any(
                        k.arg == "channel" and isinstance(k.value, ast.Constant) and k.value.value == "click"
                        for k in node.keywords):
                    click_callers.add(fn.name)
    assert click_callers == {"work"} or click_callers <= {"_resolve_async", "work"}
    resolve_async = next(n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == "_resolve_async")
    assert "channel=\"click\"" in ast.get_source_segment(src, resolve_async)
    spoken = next(n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == "_handle_reply_to_pending")
    assert 'channel="click"' not in ast.get_source_segment(src, spoken)


def test_voice_code_never_computes_a_click_proof():
    for rel in ("app/voice_client.py", "app/voice_approval.py", "ark/assistant/controller.py",
                "ark/assistant/stt.py", "ark/assistant/wake.py"):
        tree = ast.parse((REPO / rel).read_text(encoding="utf-8"))
        ids = {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)} | \
              {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)} | \
              {a.name for n in ast.walk(tree) if isinstance(n, (ast.Import, ast.ImportFrom)) for a in n.names}
        assert "proof_for" not in ids and "click_proof" not in ids, rel
    assert '"channel": "voice"' in (REPO / "app" / "voice_client.py").read_text(encoding="utf-8")


# ═══ 6. F6: ARK's own files are hard-denied ═════════════════════════════
@pytest.fixture
def fake_home(tmp_path, monkeypatch):
    home = tmp_path / "home"
    (home / ".ark").mkdir(parents=True)
    (home / ".ark" / "policy.json").write_text("{}", encoding="utf-8")
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("LOCALAPPDATA", str(home / "AppData" / "Local"))
    monkeypatch.setenv("APPDATA", str(home / "AppData" / "Roaming"))
    return home


def test_protected_ark_paths_are_hard_denied(fake_home):
    from app.path_safety import REPO_ROOT, is_path_hard_denied
    paths = [
        fake_home / ".ark" / "policy.json",
        fake_home / ".ark" / "routines.json",
        Path(REPO_ROOT) / "config" / "known_apps.json",
        Path(REPO_ROOT) / "vector_store" / "activity_log.json",
        Path(REPO_ROOT) / "app" / "permission_engine.py",
        fake_home / "AppData" / "Local" / "ARK" / "python" / "python.exe",
        fake_home / "AppData" / "Roaming" / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup" / "x.lnk",
        fake_home / "Documents" / ".." / ".ark" / "policy.json",
    ]
    for p in paths:
        assert is_path_hard_denied(str(p))[0], p
    # (Not asserted through is_path_hard_denied: with USERPROFILE faked, the
    # existing "other users' profiles" rule covers the real temp folder.)
    from app.path_safety import ark_protected_roots
    doc = os.path.normcase(str(fake_home / "Documents" / "notes.txt"))
    assert not any(doc.startswith(os.path.normcase(r) + os.sep) for r in ark_protected_roots(str(fake_home)))


@pytest.mark.skipif(sys.platform != "win32", reason="junctions and 8.3 names are Windows features")
def test_protected_paths_via_junction_and_short_name(fake_home, tmp_path):
    from app.path_safety import is_path_hard_denied
    link = tmp_path / "innocent"
    r = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(fake_home / ".ark")], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    assert is_path_hard_denied(str(link / "policy.json"))[0]
    assert is_path_hard_denied(str(link / "new.json"))[0]   # doesn't exist yet
    buf = ctypes.create_unicode_buffer(1024)
    ctypes.windll.kernel32.GetShortPathNameW(str(fake_home / ".ark" / "policy.json"), buf, 1024)
    short = buf.value
    if not short or short.lower() == str(fake_home / ".ark" / "policy.json").lower():
        pytest.skip("8.3 short names are turned off on this volume")
    assert is_path_hard_denied(short)[0]


def test_watched_folders_and_unrestricted_reads_refuse_ark_paths(fake_home):
    from app.tool_registry import build_read_unrestricted_file_tool
    check = build_read_unrestricted_file_tool().definition.pre_permission_check
    assert check({"path": str(fake_home / ".ark" / "policy.json")})[0]


# ═══ 7. F7: ARK's own windows and security surfaces ═════════════════════
def test_input_targets_refuse_ark_windows_and_security_surfaces():
    from app.desktop_input_safety import is_ark_own_process, is_input_target_hard_denied
    for image in (r"C:\Users\x\AppData\Local\ARK\python\pythonw.exe", "python.exe", "electron.exe",
                  "SecHealthUI.exe", "credwiz.exe"):
        assert is_input_target_hard_denied(image)[0], image
    assert is_input_target_hard_denied("notepad.exe", "TkTopLevel")[0]
    assert not is_input_target_hard_denied("notepad.exe", "Notepad")[0]
    assert is_ark_own_process(os.getpid())[0] and is_ark_own_process(os.getppid())[0]
    assert is_ark_own_process(None)[0]
    assert not is_ark_own_process(4)[0]


def test_desktop_input_checks_ark_pids_at_action_time():
    src = (REPO / "app" / "desktop_input.py").read_text(encoding="utf-8")
    assert src.count("denied, reason = _ark_own_target(el)") == 2


# ═══ 8. F8: input lock ══════════════════════════════════════════════════
def test_approve_is_409_while_a_desktop_input_action_runs(api_client):
    client, mgr = api_client
    started, release = threading.Event(), threading.Event()

    def handler(args):
        started.set()
        release.wait(10)
        return "done"

    reg = ToolRegistry()
    reg.register(NativeTool(tool("desktop.input", "low", name="fake_click"), handler))
    boundary = ExecutionBoundary(reg, PermissionEngine(PermissionPolicy(allowed_capabilities={"desktop.input"})))
    worker = threading.Thread(target=lambda: boundary.execute("fake_click", {}))
    worker.start()
    assert started.wait(10)
    aid = _pending(mgr, "medium", "system.volume_control", "set_system_volume")
    assert client.post(f"/api/v1/agent/approvals/{aid}/approve", json={"channel": "voice"}).status_code == 409
    window = _window_client()
    assert window.post(f"/api/v1/settings/approvals/{aid}/approve", headers=WINDOW, json={}).status_code == 409
    release.set()
    worker.join(10)
    assert input_lock.active()                       # the 2 s tail
    time.sleep(policy_floor.INPUT_LOCK_TAIL_SECONDS + 0.1)
    assert client.post(f"/api/v1/agent/approvals/{aid}/approve", json={"channel": "voice"}).status_code == 200


def test_other_tools_do_not_take_the_lock():
    reg = ToolRegistry()
    reg.register(NativeTool(tool("system.clock_read", "low", name="fake_time"), lambda a: "noon"))
    boundary = ExecutionBoundary(reg, PermissionEngine())
    assert boundary.execute("fake_time", {}).success
    assert not input_lock.active()


# ═══ 9. immutability ════════════════════════════════════════════════════
def test_the_floor_module_is_frozen():
    with pytest.raises(TypeError):
        policy_floor.F2_DENY_CAPABILITIES = frozenset()
    with pytest.raises(TypeError):
        policy_floor.floor_decision = lambda *a, **k: None
    with pytest.raises(TypeError):
        del policy_floor.F1_CLICK_CAPABILITIES
    with pytest.raises(AttributeError):
        policy_floor.F1_CLICK_CAPABILITIES.add("x")  # frozenset
    with pytest.raises(TypeError):
        policy_floor.RULES["F1"] = "x"
    r = policy_floor.floor_decision(tool("system.shell", "low"))
    with pytest.raises(TypeError):
        r.decision = "allow"


def test_engine_holds_no_replaceable_floor_reference():
    e = PermissionEngine()
    assert not any(v is policy_floor or callable(v) and getattr(v, "__module__", "") == "app.policy_floor"
                   for v in vars(e).values())


def test_stricter_orders_deny_ask_allow():
    e = PermissionEngine()
    allow = e.evaluate(tool("system.clock_read", "low"))
    ask = e.evaluate(tool("system.volume_control", "medium"))
    deny = e.evaluate(tool("filesystem.delete", "low"))
    assert stricter(allow, ask) is ask and stricter(ask, allow) is ask
    assert stricter(ask, deny) is deny and stricter(deny, allow) is deny
    assert stricter(ask, e.evaluate(tool("web.search", "medium"))) is ask  # tie keeps the first


# ═══ 10. structural ═════════════════════════════════════════════════════
def _imports_and_names(path: Path):
    tree = ast.parse(path.read_text(encoding="utf-8"))
    names = set()
    for n in ast.walk(tree):
        if isinstance(n, ast.Name):
            names.add(n.id)
        elif isinstance(n, ast.Attribute):
            names.add(n.attr)
        elif isinstance(n, (ast.Import, ast.ImportFrom)):
            names.update(a.name for a in n.names)
            if isinstance(n, ast.ImportFrom) and n.module:
                names.add(n.module)
    return names


def test_only_the_settings_api_writes_the_policy():
    offenders = []
    for root in ("app", "api", "ark"):
        for py in (REPO / root).rglob("*.py"):
            if py.name == "user_policy.py" and py.parent.name == "app":
                continue
            names = _imports_and_names(py)
            if "save_user_policy" in names or "write_policy_file" in names:
                offenders.append(str(py.relative_to(REPO)))
    assert offenders == [os.path.join("api", "settings_api.py")]


def test_settings_routes_are_not_on_the_agent_router():
    import api.main as main
    from app.agent_communication import create_agent_api_router
    agent_paths = {r.path for r in create_agent_api_router(main.host).routes}
    assert not any("/settings" in p or "permissions" in p for p in agent_paths)


def test_no_tool_has_a_policy_writing_capability():
    from app.tool_registry import register_default_tools
    reg = ToolRegistry()
    register_default_tools(reg)
    for name in reg.list_tool_names():
        cap = reg.get(name).definition.capability
        assert not cap.startswith(("settings.", "policy.")) and cap != "assistant.policy_write", name


def test_floor_module_depends_on_nothing_the_user_controls():
    names = _imports_and_names(REPO / "app" / "policy_floor.py")
    assert not names & {"user_policy", "grants", "app_settings", "local_settings", "settings_api", "os", "json"}


def test_tools_cannot_reach_the_policy_writer():
    """No tool handler module imports user_policy/grants/settings_api."""
    from app.tool_registry import register_default_tools
    reg = ToolRegistry()
    register_default_tools(reg)
    modules = {getattr(reg.get(n), "handler", None).__module__ for n in reg.list_tool_names()
               if getattr(reg.get(n), "handler", None) is not None}
    for mod in modules:
        path = REPO / (mod.replace(".", os.sep) + ".py")
        if path.exists():
            names = _imports_and_names(path)
            assert not names & {"save_user_policy", "settings_api", "write_policy_file"}, mod


# ═══ 11. the policy file: signing, tampering, rejected entries ═══════════
def test_signed_policy_round_trip_and_tamper_detection(kr, tmp_path):
    path = tmp_path / "policy.json"
    user_policy.write_policy_file(path, "power_user", {"system.volume_control": {"decision": "allow"}}, kr)
    loaded = user_policy.load_from_path(path, kr)
    assert loaded.profile == "power_user" and not loaded.status["tampered"]
    data = json.loads(path.read_text())
    data["profile"] = "power_user"
    data["capabilities"]["desktop.open_url"] = {"decision": "allow"}
    path.write_text(json.dumps(data))
    bad = user_policy.load_from_path(path, kr)
    assert bad.profile == "cautious" and bad.user_entries == {} and bad.status["tampered"]
    assert bad.status["message"] == user_policy.TAMPERED_MESSAGE
    path.write_text("not json")
    assert user_policy.load_from_path(path, kr).status["tampered"]
    user_policy.delete_key(kr)
    user_policy.write_policy_file(path, "balanced", {}, kr)
    kr.store.clear()  # key gone: can't verify -> tampered
    assert user_policy.load_from_path(path, kr).status["tampered"]


def test_tampered_policy_at_startup_loads_cautious_and_is_audited(kr, tmp_path, monkeypatch):
    path = tmp_path / "policy.json"
    user_policy.write_policy_file(path, "balanced", {}, kr)
    data = json.loads(path.read_text())
    data["mac"] = "0" * 64
    path.write_text(json.dumps(data))
    p = user_policy.load_at_startup(kr)
    assert p.profile == "cautious" and user_policy.status()["tampered"]
    entries = activity_log.list_entries()
    assert entries[0]["event"] == "policy_tampered" and entries[0]["profile"] == "cautious"


def test_signed_file_with_a_floor_allow_rejects_only_that_entry(kr, tmp_path):
    path = tmp_path / "policy.json"
    user_policy.write_policy_file(path, "balanced", {"system.shell": {"decision": "allow"},
                                                     "system.volume_control": {"decision": "allow"}}, kr)
    p = user_policy.load_from_path(path, kr)
    assert "system.shell" not in p.user_entries and p.user_entries["system.volume_control"]["decision"] == "allow"
    assert any("system.shell" in r for r in p.rejected) and not p.status["tampered"]


def test_validation_refuses_protected_folders_and_bad_scopes():
    _, _, problems = user_policy.validate_policy("balanced", {
        "filesystem.move": {"decision": "allow", "folders": [os.environ.get("WINDIR", "C:\\Windows")]},
        "desktop.open_url": {"decision": "allow", "sites": ["not a site"]},
        "system.volume_control": {"decision": "allow", "folders": ["C:\\x"]},
        "made.up": {"decision": "allow"},
    })
    assert len(problems) == 4


def test_skip_user_settings_never_reads_the_real_policy(monkeypatch):
    monkeypatch.delenv("ARK_POLICY_PATH", raising=False)
    monkeypatch.setenv("ARK_SKIP_USER_SETTINGS", "1")

    class Boom:
        def get_password(self, *a):
            raise AssertionError("touched the credential store")

    p = user_policy.load_at_startup(Boom())
    assert p.status["source"] == "skipped" and p.profile == "balanced"


# ═══ Permissions page: confirm-token flow ═══════════════════════════════
def _window_client():
    from api.settings_api import router
    app = FastAPI()
    app.include_router(router)
    return TestClient(app)


def test_confirm_token_flow(kr, tmp_path):
    c = _window_client()
    body = {"profile": "power_user", "capabilities": {"system.volume_control": {"decision": "allow"}}}
    assert c.post("/api/v1/settings/permissions/confirm", headers={"X-ARK-Settings": "1"}, json=body).status_code == 403
    assert c.post("/api/v1/settings/permissions/confirm", headers={"Origin": ORIGIN}, json=body).status_code == 400
    assert c.post("/api/v1/settings/permissions/confirm",
                  headers={"X-ARK-Settings": "1", "Origin": "https://evil.example"}, json=body).status_code == 403
    r = c.post("/api/v1/settings/permissions/confirm", headers=WINDOW, json=body).json()
    assert r["loosening"] is True and {ch["capability"] for ch in r["changes"]} == {"(profile)", "system.volume_control",
                                                                                     *user_policy.PRESETS["power_user"]}
    # no token / wrong token / changed body
    assert c.put("/api/v1/settings/permissions", headers=WINDOW, json=body).status_code == 403
    assert c.put("/api/v1/settings/permissions", headers=WINDOW, json={**body, "confirm_token": "nope"}).status_code == 403
    other = {**body, "capabilities": {"system.volume_control": {"decision": "allow"}, "web.search": {"decision": "allow"}}}
    assert c.put("/api/v1/settings/permissions", headers=WINDOW,
                 json={**other, "confirm_token": r["confirm_token"]}).status_code == 403
    # the token was used up by the mismatched attempt -> confirm again
    r = c.post("/api/v1/settings/permissions/confirm", headers=WINDOW, json=body).json()
    saved = c.put("/api/v1/settings/permissions", headers=WINDOW, json={**body, "confirm_token": r["confirm_token"]})
    assert saved.status_code == 200 and saved.json()["profile"] == "power_user"
    assert c.put("/api/v1/settings/permissions", headers=WINDOW,
                 json={**body, "confirm_token": r["confirm_token"]}).status_code == 403   # single use
    on_disk = json.loads(Path(os.environ["ARK_POLICY_PATH"]).read_text())
    assert on_disk["profile"] == "power_user" and len(on_disk["mac"]) == 64
    assert user_policy.current().profile == "power_user"
    event = activity_log.list_entries()[0]
    assert event["event"] == "policy_changed" and event["approval_channel"] == "click"
    assert "C:\\" not in json.dumps(event)


def test_confirm_token_expires(kr, monkeypatch):
    from api import settings_api
    c = _window_client()
    body = {"profile": "cautious", "capabilities": {}}
    token = c.post("/api/v1/settings/permissions/confirm", headers=WINDOW, json=body).json()["confirm_token"]
    real = time.monotonic
    monkeypatch.setattr(settings_api.time, "monotonic", lambda: real() + settings_api.CONFIRM_TTL_SECONDS + 1)
    assert c.put("/api/v1/settings/permissions", headers=WINDOW, json={**body, "confirm_token": token}).status_code == 403


def test_floor_allow_is_refused_by_the_settings_api(kr):
    c = _window_client()
    r = c.post("/api/v1/settings/permissions/confirm", headers=WINDOW,
               json={"profile": "power_user", "capabilities": {"system.shell": {"decision": "allow"}}})
    assert r.status_code == 400 and "click" in r.text


def test_loosening_and_grants_are_refused_while_ark_acts_but_tightening_is_not(kr):
    c = _window_client()
    loosen = {"profile": "power_user", "capabilities": {}}
    tighten = {"profile": "cautious", "capabilities": {}}
    t1 = c.post("/api/v1/settings/permissions/confirm", headers=WINDOW, json=loosen).json()["confirm_token"]
    t2 = c.post("/api/v1/settings/permissions/confirm", headers=WINDOW, json=tighten).json()["confirm_token"]
    with input_lock.hold():
        assert c.put("/api/v1/settings/permissions", headers=WINDOW, json={**loosen, "confirm_token": t1}).status_code == 409
        assert c.post("/api/v1/settings/permissions/grants", headers=WINDOW,
                      json={"capability": "filesystem.move", "values": ["C:\\Work"], "minutes": 5}).status_code == 409
        assert c.put("/api/v1/settings/permissions", headers=WINDOW, json={**tighten, "confirm_token": t2}).status_code == 200


def test_grant_endpoints(kr):
    c = _window_client()
    r = c.post("/api/v1/settings/permissions/grants", headers=WINDOW,
               json={"capability": "desktop.open_url", "values": ["github.com"], "minutes": 15})
    assert r.status_code == 200 and r.json()["scope_kind"] == "sites"
    gid = r.json()["id"]
    assert c.get("/api/v1/settings/permissions").json()["grants"][0]["id"] == gid
    assert c.post("/api/v1/settings/permissions/grants", headers={"X-ARK-Settings": "1"},
                  json={"capability": "desktop.open_url", "values": ["a.com"], "minutes": 5}).status_code == 403
    assert c.post("/api/v1/settings/permissions/grants", headers=WINDOW,
                  json={"capability": "system.shell", "values": ["x"], "minutes": 5}).status_code == 400
    assert c.delete(f"/api/v1/settings/permissions/grants/{gid}", headers={"X-ARK-Settings": "1"}).status_code == 200
    assert grants.store().active() == []


def test_permissions_view_shows_locks_and_status(kr):
    c = _window_client()
    v = c.get("/api/v1/settings/permissions").json()
    rows = {r["capability"]: r for r in v["capabilities"]}
    assert rows["system.shell"]["locked"] == "F1" and rows["filesystem.delete"]["locked"] == "F2"
    assert rows["system.volume_control"]["locked"] is None and rows["system.volume_control"]["default"] == "ask"
    assert {f["rule"] for f in v["floor"]} == {f"F{i}" for i in range(1, 10)}
    assert c.get("/api/v1/settings/permissions/status").json()["tampered"] is False


def test_window_approve_records_a_click(api_client):
    client, mgr = api_client
    aid = _pending(mgr, "critical")
    from api import settings_api
    import api.main as main
    settings_api.attach_host(main.host)
    w = _window_client()
    assert w.post(f"/api/v1/settings/approvals/{aid}/approve", headers={"X-ARK-Settings": "1"}, json={}).status_code == 403
    r = w.post(f"/api/v1/settings/approvals/{aid}/approve", headers=WINDOW, json={})
    assert r.status_code == 200 and r.json()["channel"] == "click"


def test_clear_all_data_drops_the_policy_key_and_grants(kr, tmp_path, monkeypatch):
    from app import diagnostics
    home = tmp_path / "h"
    home.mkdir()
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.chdir(tmp_path)
    user_policy._get_key(kr, create=True)
    grants.store().create("desktop.open_url", "sites", ["a.com"], 5)
    cleared = diagnostics.clear_all_data()
    assert ("ARK", user_policy.KEY_NAME) not in kr.store and grants.store().active() == []
    assert any("Permission settings" in c for c in cleared)


# ═══ audit log: enumerated fields + hash chain ══════════════════════════
def test_log_action_takes_only_enumerated_fields():
    import inspect
    params = set(inspect.signature(activity_log.log_action).parameters)
    for bad in ("argument", "output", "body", "content", "clipboard", "screen", "text", "path", "url"):
        assert not any(bad in p for p in params), bad
    ok = dict(tool_name="t", decision="ask", result_status="x")
    for field, value in (("origin", "email"), ("decision_source", "anything"), ("approval_channel", "shout"),
                         ("target_kind", "C:\\secret.txt"), ("undo_id", "../x"), ("tainted", "yes")):
        with pytest.raises(ValueError):
            activity_log.log_action(**ok, **{field: value})
    e = activity_log.log_action(**ok, origin="routine:start_work", decision_source="grant:grant_0123456789ab",
                                approval_channel="click", tainted=True, target_kind="file", undo_id="undo_abcdef12")
    assert e["origin"] == "routine:start_work"


def test_hash_chain_detects_edits_and_deletions():
    for i in range(5):
        activity_log.log_entry(tool_name=f"t{i}", decision="allow", result_status="executed")
    activity_log.log_action(tool_name="t5", decision="ask", result_status="approved", approval_channel="click")
    assert activity_log.verify_chain() == {"intact": True, "entries": 6, "checked": 6, "broken_at": None}
    data = json.loads(Path(activity_log.LOG_PATH).read_text())
    data["entries"][2]["decision"] = "deny"
    Path(activity_log.LOG_PATH).write_text(json.dumps(data))
    assert activity_log.verify_chain()["broken_at"] == 2
    data["entries"][2]["decision"] = "allow"
    del data["entries"][3]
    Path(activity_log.LOG_PATH).write_text(json.dumps(data))
    assert activity_log.verify_chain()["broken_at"] == 3


def test_hash_chain_tolerates_legacy_entries_and_the_size_cap(monkeypatch):
    Path(activity_log.LOG_PATH).write_text(json.dumps({"entries": [{"id": "old", "tool_name": "x"}]}))
    monkeypatch.setattr(activity_log, "MAX_ENTRIES", 3)
    for i in range(5):
        activity_log.log_entry(tool_name=f"t{i}", decision="allow", result_status="executed")
    v = activity_log.verify_chain()
    assert v["intact"] and v["entries"] == 3


def test_engine_decisions_reach_the_audit_log_with_their_source():
    from app.agent_runtime import AgentRuntime
    assert "decision_source=getattr(exec_result, \"decision_source\", None)" in \
        (REPO / "app" / "agent_runtime.py").read_text(encoding="utf-8")
    reg = ToolRegistry()
    reg.register(NativeTool(tool("system.clock_read", "low", name="fake_time"), lambda a: "noon"))
    res = ExecutionBoundary(reg, PermissionEngine()).execute("fake_time", {})
    assert res.decision_source == "default"
    assert AgentRuntime  # imported fine
