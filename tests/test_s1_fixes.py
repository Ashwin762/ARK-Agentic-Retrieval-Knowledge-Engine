"""
S1 fixes (done before S2): the floor wins ties (click-only cards), the
user layer fails closed, time-of-use re-checks, unverified clicks only for
LOW/MEDIUM, tests never touch the real audit log, the cleanup script.

No network, no Groq, no real Credential Manager.
"""

import json
import logging
import os
import subprocess
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import activity_log, grants, input_lock, user_policy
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
    monkeypatch.delenv("ARK_DEV_ALLOW_UNVERIFIED_CLICK", raising=False)
    grants.store().revoke_all()
    input_lock._reset_for_tests()
    before = user_policy.current()
    yield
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


# ═══ A1: the floor wins ties; floor cards never invite a spoken yes ═════
def test_floor_ask_wins_the_tie_and_carries_click_and_source():
    d = PermissionEngine().evaluate(tool("system.registry", "medium"))   # default: unknown cap -> ASK
    assert d.decision == Decision.ASK
    assert d.decision_source == "floor:F1" and d.required_channel == "click"
    crit = PermissionEngine().evaluate(tool("desktop.launch_app", "critical"))
    assert crit.decision_source == "floor:F3" and crit.required_channel == "click"
    assert PermissionEngine().evaluate(tool("system.volume_control", "medium")).required_channel is None


def test_floor_action_card_says_confirm_on_screen_and_audit_says_floor():
    from app.voice_approval import build_spoken_approval_prompt
    from ark.assistant.prompts import CONFIRM_ON_SCREEN, approval_prompt
    from tests.test_assistant_controller import FakeClient, make

    mgr = ApprovalManager()
    req = mgr.create_request("t1", "read_registry_value", "system.registry", "medium", {"key": "x"}, "r")
    approval = req.to_dict()
    assert approval["required_channel"] == "click"
    assert approval_prompt(approval).endswith(CONFIRM_ON_SCREEN)
    assert "can't accept a spoken yes" in build_spoken_approval_prompt(approval)

    # the assistant: MEDIUM risk, but click-only -> no spoken yes accepted
    task = {"task_id": "t1", "status": "waiting_for_approval", "pending_approval_id": req.approval_id,
            "result": {"plan": {"steps": [{"tool_name": "read_registry_value"}]}}}
    client = FakeClient(task=task, approval=approval)
    import tempfile
    c, tts, ui, _ = make(client, "read the registry", "yes", tmp_path=Path(tempfile.mkdtemp()))
    c.run_turn(lambda: False)
    assert tts.spoken[0].endswith(CONFIRM_ON_SCREEN) and len(ui.approvals) == 1
    c.run_turn(lambda: False)                                   # the spoken "yes"
    assert "approve" not in client.names()

    # the audit trail records the floor as the deciding layer
    reg_tool = NativeTool(tool("system.registry", "medium", name="read_registry_value"), lambda a: "x")
    b, _ = boundary_with(reg_tool)
    res = b.execute("read_registry_value", {}, context={"task_id": "t9"})
    assert not res.success and res.decision_source == "floor:F1"
    e = activity_log.log_action(tool_name="read_registry_value", decision="ask", result_status="awaiting_approval",
                                decision_source=res.decision_source)
    assert e["decision_source"] == "floor:F1"


def test_voice_client_waits_for_the_card_on_click_only_approvals():
    src = (REPO / "app" / "voice_client.py").read_text(encoding="utf-8")
    assert "voice_approval.click_only(approval)" in src


# ═══ A2: the user layer fails closed ════════════════════════════════════
def _raiser(*a, **k):
    raise RuntimeError("policy broke")


def test_raising_user_layer_turns_a_default_allow_into_ask(caplog):
    engine = PermissionEngine(user_policy=_raiser)
    with caplog.at_level(logging.WARNING, logger="ark.permission_engine"):
        d = engine.evaluate(tool("system.clock_read", "low"))
    assert d.decision == Decision.ASK and d.decision_source == "user_policy_error"
    assert "asking instead" in caplog.text
    assert activity_log.log_action(tool_name="x", decision="ask", result_status="r",
                                   decision_source="user_policy_error")


def test_raising_user_layer_never_allows_a_user_denied_tool(monkeypatch):
    pol = user_policy.UserPolicy("balanced", {"system.clock_read": {"decision": "deny"}})
    user_policy._set_current(pol)
    monkeypatch.setattr(user_policy.UserPolicy, "decide", _raiser)
    d = live_engine().evaluate(tool("system.clock_read", "low"))
    assert d.decision != Decision.ALLOW and d.decision == Decision.ASK
    # and the floor/default DENY still wins over a broken layer
    assert live_engine().evaluate(tool("filesystem.delete", "low")).decision == Decision.DENY


# ═══ A3: re-checked at the moment of execution ═══════════════════════════
def _approved(mgr, task_id, tool_name, cap, risk, args=None):
    req = mgr.create_request(task_id, tool_name, cap, risk, args or {}, "r")
    mgr.approve(req.approval_id, channel="click")
    return req.approval_id


def test_user_switching_to_deny_blocks_an_approved_action():
    ran = []
    t = NativeTool(tool("system.volume_control", "medium", name="set_vol"), lambda a: ran.append(1))
    b, mgr = boundary_with(t)
    aid = _approved(mgr, "task_a", "set_vol", "system.volume_control", "medium")
    user_policy._set_current(user_policy.UserPolicy("balanced", {"system.volume_control": {"decision": "deny"}}))
    res = b.execute("set_vol", {}, context={"task_id": "task_a", "approval_id": aid})
    assert not res.success and res.permission_decision["decision"] == "deny" and ran == []
    assert mgr.get_request(aid).status.value == "approved"          # not consumed


def test_an_expired_grant_no_longer_allows_at_execution():
    now = [1000.0]
    store = grants.GrantStore(clock=lambda: now[0])
    ran = []
    t = NativeTool(tool("desktop.launch_known_app", "low", name="open_app"), lambda a: ran.append(1))
    reg = ToolRegistry()
    reg.register(t)
    pol = user_policy.UserPolicy("balanced")
    engine = PermissionEngine(user_policy=lambda td, a, c: pol.decide(td, a, c, store))
    b = ExecutionBoundary(reg, engine)
    store.create("desktop.launch_known_app", "apps", ["code.exe"], 5)
    assert b.execute("open_app", {}, context={"task_id": "g"}).success is False  # no app_id: grant can't match
    t2 = ToolDefinition("open_app2", "d", {"type": "object", "properties": {"app_id": {"type": "string"}}},
                        capability="desktop.launch_known_app", risk_level="low")
    reg.register(NativeTool(t2, lambda a: ran.append(2)))
    assert b.execute("open_app2", {"app_id": "code.exe"}, context={"task_id": "g"}).success
    now[0] += 5 * 60 + 1                                                # the grant expires
    res = b.execute("open_app2", {"app_id": "code.exe"}, context={"task_id": "g"})
    assert not res.success and res.permission_decision["decision"] == "ask" and ran == [2]


def test_a_tampered_policy_reload_blocks_an_approved_action(monkeypatch, tmp_path):
    kr = FakeKeyring()
    ran = []
    t = NativeTool(tool("browser.control", "medium", name="browse"), lambda a: ran.append(1))
    b, mgr = boundary_with(t)
    aid = _approved(mgr, "task_c", "browse", "browser.control", "medium")
    path = tmp_path / "policy.json"
    user_policy.write_policy_file(path, "power_user", {}, kr)
    data = json.loads(path.read_text())
    data["mac"] = "0" * 64
    path.write_text(json.dumps(data))
    user_policy.load_at_startup(kr)                                     # reload: tampered -> Cautious
    assert user_policy.current().profile == "cautious"
    res = b.execute("browse", {}, context={"task_id": "task_c", "approval_id": aid})
    assert not res.success and res.permission_decision["decision"] == "deny" and ran == []


def test_the_floor_is_checked_at_execution_too():
    """An approval that somehow carries a voice channel for an F1 action is
    refused when the action runs, not only when it was approved."""
    ran = []
    t = NativeTool(tool("system.shell", "medium", name="shell"), lambda a: ran.append(1))
    b, mgr = boundary_with(t)
    aid = _approved(mgr, "task_f", "shell", "system.shell", "medium")
    mgr.get_request(aid).channel = "voice"
    res = b.execute("shell", {}, context={"task_id": "task_f", "approval_id": aid})
    assert not res.success and ran == []


# ═══ A4: unverified clicks only for LOW/MEDIUM ═══════════════════════════
@pytest.fixture
def api():
    import api.main as main
    return TestClient(main.app), main._approval_manager


@pytest.mark.parametrize("risk,ok", [("low", True), ("medium", True), ("high", False), ("critical", False)])
def test_no_key_click_is_accepted_only_for_low_and_medium(api, risk, ok):
    client, mgr = api
    cap = "desktop.launch_app" if risk == "critical" else "desktop.open_url" if risk == "high" else "system.volume_control"
    aid = mgr.create_request("t_a4", "x", cap, risk, {}, "r").approval_id
    for body in ({"channel": "click"}, {}):
        r = client.post(f"/api/v1/agent/approvals/{aid}/approve", json=body)
        if ok:
            assert r.status_code == 200 and r.json()["channel"] == "click_unverified"
            break
        assert r.status_code == 403 and mgr.get_request(aid).is_pending


def test_dev_flag_allows_unverified_high_clicks_and_logs_loudly(api, monkeypatch, caplog):
    client, mgr = api
    monkeypatch.setenv("ARK_DEV_ALLOW_UNVERIFIED_CLICK", "1")
    aid = mgr.create_request("t_dev", "x", "desktop.launch_app", "critical", {}, "r").approval_id
    with caplog.at_level(logging.WARNING, logger="ark.approval_manager"):
        r = client.post(f"/api/v1/agent/approvals/{aid}/approve", json={"channel": "click"})
    assert r.status_code == 200 and "UNVERIFIED" in caplog.text
    f1 = mgr.create_request("t_dev", "x", "system.shell", "medium", {}, "r").approval_id
    assert client.post(f"/api/v1/agent/approvals/{f1}/approve", json={"channel": "click"}).status_code == 403


def test_dev_flag_is_off_by_default():
    from app.approval_manager import dev_unverified_click_allowed
    assert not dev_unverified_click_allowed()
    m = ApprovalManager()
    aid = m.create_request("t", "x", "desktop.open_url", "high", {}, "r").approval_id
    with pytest.raises(ApprovalChannelError):
        m.approve(aid, channel="click_unverified")


# ═══ A5: the audit log in tests, and the cleanup script ══════════════════
def test_tests_never_write_the_real_audit_log():
    real = os.path.abspath(os.path.join(str(REPO), "vector_store", "activity_log.json"))
    assert os.path.abspath(activity_log.LOG_PATH) != real
    assert "ark-test-audit-" in os.environ["ARK_ACTIVITY_LOG_PATH"]


def test_cleanup_script_dry_run_and_apply_on_a_copy(tmp_path):
    log = tmp_path / "activity_log.json"
    real = {"tool_name": "get_time", "task_id": "task_1797486017_a1b2c3", "decision": "allow"}
    entries = [dict(real, id="r1", timestamp=1.0),
               {"id": "x1", "tool_name": "fake_click", "task_id": "t1", "timestamp": 2.0},
               {"id": "x2", "tool_name": "get_time", "task_id": "api_task_1", "timestamp": 3.0},
               {"id": "p1", "tool_name": "ark.policy", "task_id": None, "timestamp": 4.0},
               dict(real, id="r2", timestamp=5.0)]
    log.write_text(json.dumps({"entries": entries}))
    script = str(REPO / "scripts" / "clean_test_activity_log.py")
    dry = subprocess.run([sys.executable, script, "--log", str(log)], capture_output=True, text=True, timeout=120)
    assert dry.returncode == 0, dry.stderr
    assert "would keep 3, remove 2" in dry.stdout and "Dry run" in dry.stdout
    assert json.loads(log.read_text())["entries"] == entries         # untouched
    out = subprocess.run([sys.executable, script, "--log", str(log), "--apply"], capture_output=True, text=True,
                         timeout=120)
    assert out.returncode == 0, out.stderr
    kept = json.loads(log.read_text())["entries"]
    assert [e["id"] for e in kept] == ["r1", "p1", "r2"]
    assert "'intact': True" in out.stdout and list(tmp_path.glob("activity_log.backup-*.json"))


