"""
Deterministic (no real browser, no network) tests of browser slice 2's
safety floor: browser_click / browser_type.

Proves, without ever launching Chromium:
  - an unknown handle refuses browser_click/browser_type, with NO browser
    session ever launched as a side effect (the handle lookup happens
    before _ensure_page_async() is ever called)
  - a tampered/forged reference is refused by click()/type_text() and
    by browser_click's/browser_type's pre_permission_check (a hard
    refusal BEFORE any approval is created)
  - a captcha-labeled control refuses browser_click at pre_permission_
    check time
  - _is_password_like's live detection logic (type=password authoritative,
    autocomplete secondary, name/id heuristic, fail-closed on read error)
  - the /approvals card for browser_click/browser_type is built from the
    SIGNED reference (via expand_handle + describe_browser_reference),
    not from anything else in the arguments dict -- and a reference that
    can't be resolved collapses the WHOLE approval to a refusal rather
    than rendering an "unreadable" card (same rule as addition 1 below)
  - the submit-ish static warning attaches when the reference says so
  - the EXISTING run_ui_sequence card now applies the identical
    decode-failure-is-a-hard-refusal rule (the consolidation-pass fix)

Real-browser behavior (discover() excluding password fields, every
executed action clearing the handle map, navigation-id staleness, popup
containment) is covered in tests/test_integration_browser_click_type.py.
"""

import asyncio

import pytest

import app.browser_automation as ba


# ---------------------------------------------------------------------------
# Unknown/stale handle refused, no browser launched
# ---------------------------------------------------------------------------
def test_click_unknown_handle_refused_without_launching_a_browser(monkeypatch):
    def _fail(*a, **k):
        raise AssertionError("must not launch a browser session for an unknown handle")
    monkeypatch.setattr(ba, "_ensure_page_async", _fail)

    result = ba.click("not-a-real-handle")
    assert result["success"] is False
    assert "not from the current page's discovery result" in result["error"]
    assert result["message"] == result["error"]


def test_type_unknown_handle_refused_without_launching_a_browser(monkeypatch):
    def _fail(*a, **k):
        raise AssertionError("must not launch a browser session for an unknown handle")
    monkeypatch.setattr(ba, "_ensure_page_async", _fail)

    result = ba.type_text("not-a-real-handle", "hello")
    assert result["success"] is False
    assert "not from the current page's discovery result" in result["error"]


def test_type_rejects_non_string_text():
    result = ba.type_text("e1", 12345)
    assert result["success"] is False
    assert "text must be a string" in result["error"]


# ---------------------------------------------------------------------------
# Tampered/forged reference refused
# ---------------------------------------------------------------------------
def test_click_refuses_a_tampered_reference(monkeypatch):
    ba._last_handle_references["e_bad"] = "not-a-valid-hmac-token"
    try:
        result = ba.click("e_bad")
        assert result["success"] is False
        assert "failed verification" in result["error"]
    finally:
        ba._last_handle_references.clear()


def test_browser_click_pre_check_refuses_unknown_handle():
    from app.tool_registry import build_browser_click_tool
    pre_check = build_browser_click_tool().definition.pre_permission_check
    denied, reason = pre_check({"handle": "definitely-not-registered"})
    assert denied is True
    assert "could not be resolved" in reason


def test_browser_type_pre_check_refuses_unknown_handle():
    from app.tool_registry import build_browser_type_tool
    pre_check = build_browser_type_tool().definition.pre_permission_check
    denied, reason = pre_check({"handle": "definitely-not-registered"})
    assert denied is True
    assert "could not be resolved" in reason


# ---------------------------------------------------------------------------
# CAPTCHA soft denylist
# ---------------------------------------------------------------------------
def _mint(role="button", accessible_name="OK", **extra):
    fields = {
        "frame_url": "https://example.com/", "origin": "https://example.com",
        "navigation_id": 0, "backend_node_id": None, "role": role,
        "accessible_name": accessible_name, "dom_path": f"{role}[name={accessible_name!r}][0]",
        "bbox": {"x": 0, "y": 0, "width": 10, "height": 10}, "element_id": None, "href": None,
        "likely_submit": False,
    }
    fields.update(extra)
    return ba.make_reference(fields)


def test_browser_click_pre_check_refuses_captcha_label():
    from app.tool_registry import build_browser_click_tool
    ba._last_handle_references["e1"] = _mint(accessible_name="I'm not a robot")
    try:
        pre_check = build_browser_click_tool().definition.pre_permission_check
        denied, reason = pre_check({"handle": "e1"})
        assert denied is True
        assert "CAPTCHA" in reason
    finally:
        ba._last_handle_references.clear()


def test_browser_click_pre_check_allows_ordinary_label():
    from app.tool_registry import build_browser_click_tool
    ba._last_handle_references["e1"] = _mint(accessible_name="Continue shopping")
    try:
        pre_check = build_browser_click_tool().definition.pre_permission_check
        denied, reason = pre_check({"handle": "e1"})
        assert denied is False
    finally:
        ba._last_handle_references.clear()


def test_is_captcha_like_matches_known_variants():
    assert ba._is_captcha_like("checkbox", "I'm not a robot")
    assert ba._is_captcha_like("button", "Verify you are human")
    assert ba._is_captcha_like("checkbox", "hCaptcha check")
    assert not ba._is_captcha_like("button", "Continue to checkout")


# ---------------------------------------------------------------------------
# _is_password_like: live detection logic, fail-closed on ambiguity
# ---------------------------------------------------------------------------
class _FakeAttrEl:
    def __init__(self, attrs):
        self._attrs = attrs

    async def get_attribute(self, name):
        return self._attrs.get(name)


class _RaisingEl:
    async def get_attribute(self, name):
        raise RuntimeError("element detached")


def test_password_type_attribute_is_authoritative():
    el = _FakeAttrEl({"type": "password"})
    assert asyncio.run(ba._is_password_like(el)) is True


def test_autocomplete_current_password_is_secondary_signal():
    el = _FakeAttrEl({"type": "text", "autocomplete": "current-password"})
    assert asyncio.run(ba._is_password_like(el)) is True


def test_autocomplete_new_password_is_secondary_signal():
    el = _FakeAttrEl({"type": "text", "autocomplete": "new-password"})
    assert asyncio.run(ba._is_password_like(el)) is True


def test_name_substring_heuristic_catches_unlabeled_password_field():
    el = _FakeAttrEl({"type": "text", "name": "user_pwd"})
    assert asyncio.run(ba._is_password_like(el)) is True


def test_id_substring_heuristic_catches_unlabeled_password_field():
    el = _FakeAttrEl({"type": "text", "id": "login-password-input"})
    assert asyncio.run(ba._is_password_like(el)) is True


def test_ordinary_text_field_is_not_password_like():
    el = _FakeAttrEl({"type": "text", "name": "email", "id": "email-field", "autocomplete": "email"})
    assert asyncio.run(ba._is_password_like(el)) is False


def test_read_failure_fails_closed_as_password():
    assert asyncio.run(ba._is_password_like(_RaisingEl())) is True


# ---------------------------------------------------------------------------
# _is_submit_like: heuristic, warning-only, never a refusal
# ---------------------------------------------------------------------------
def test_submit_type_attribute_is_detected():
    assert ba._is_submit_like("button", "Go", "submit") is True


def test_submit_label_substring_is_detected():
    assert ba._is_submit_like("button", "Place order", None) is True


def test_ordinary_button_is_not_submit_like():
    assert ba._is_submit_like("button", "Learn more", None) is False


# ---------------------------------------------------------------------------
# The /approvals card is built from the signed reference, never from
# anything else -- and an unresolvable handle collapses the WHOLE
# approval to a refusal rather than rendering an "unreadable" card.
# ---------------------------------------------------------------------------
def _approval_client_and_manager():
    from fastapi import FastAPI
    from starlette.testclient import TestClient
    from app.tool_registry import ToolRegistry, build_browser_click_tool, build_browser_type_tool, Capabilities, RiskLevel
    from app.permission_engine import PermissionEngine, PermissionPolicy
    from app.execution_boundary import ExecutionBoundary
    from app.agent_runtime import AgentRuntime
    from app.approval_manager import ApprovalManager
    from app.local_agent import LocalAgentHost, HostConfig
    from app.agent_communication import create_agent_api_router

    registry = ToolRegistry()
    registry.register(build_browser_click_tool())
    registry.register(build_browser_type_tool())

    approval_manager = ApprovalManager()
    engine = PermissionEngine(PermissionPolicy.default(), approval_manager=approval_manager)
    boundary = ExecutionBoundary(registry, engine, approval_manager=approval_manager)
    runtime = AgentRuntime(boundary, registry, approval_manager=approval_manager)
    host = LocalAgentHost(runtime, config=HostConfig(), approval_manager=approval_manager)
    host.start()

    app = FastAPI()
    app.include_router(create_agent_api_router(host))
    client = TestClient(app)
    return client, approval_manager, Capabilities, RiskLevel


def test_browser_click_card_renders_the_real_discovered_name_not_anything_else():
    client, am, Capabilities, RiskLevel = _approval_client_and_manager()
    ba._last_handle_references["e9"] = _mint(role="button", accessible_name="Add to cart")
    try:
        req = am.create_request(
            task_id="tc1", tool_name="browser_click", capability=Capabilities.BROWSER_CONTROL,
            risk_level=RiskLevel.CRITICAL, arguments={"handle": "e9"}, reason="needs approval",
        )
        resp = client.get(f"/api/v1/agent/approvals/{req.approval_id}")
        assert resp.status_code == 200, resp.text
        data = resp.json()
        assert data["status"] == "pending"
        assert 'Press "Add to cart"' in data["browser_action_preview"]
        assert "example.com" in data["browser_action_preview"]
    finally:
        ba._last_handle_references.clear()


def test_browser_type_card_shows_literal_text_verbatim():
    client, am, Capabilities, RiskLevel = _approval_client_and_manager()
    ba._last_handle_references["e9"] = _mint(role="textbox", accessible_name="Comment")
    try:
        req = am.create_request(
            task_id="tc2", tool_name="browser_type", capability=Capabilities.BROWSER_CONTROL,
            risk_level=RiskLevel.CRITICAL, arguments={"handle": "e9", "text": "Hello, world!"}, reason="x",
        )
        resp = client.get(f"/api/v1/agent/approvals/{req.approval_id}")
        data = resp.json()
        assert "Hello, world!" in data["browser_action_preview"]
        assert '"Comment"' in data["browser_action_preview"]
    finally:
        ba._last_handle_references.clear()


def test_browser_click_card_collapses_to_refusal_when_handle_cannot_be_resolved():
    client, am, Capabilities, RiskLevel = _approval_client_and_manager()
    # Note: NO entry registered in ba._last_handle_references for "e_ghost" --
    # simulates the handle map having moved on (cleared by another action,
    # or never valid) by the time this approval is viewed.
    req = am.create_request(
        task_id="tc3", tool_name="browser_click", capability=Capabilities.BROWSER_CONTROL,
        risk_level=RiskLevel.CRITICAL, arguments={"handle": "e_ghost"}, reason="x",
    )
    resp = client.get(f"/api/v1/agent/approvals/{req.approval_id}")
    data = resp.json()
    assert data["status"] == "denied", f"expected the unresolvable-reference approval to be auto-denied, got {data}"
    assert "browser_action_preview" not in data
    assert "could not be resolved" in data["approval_warning"]

    # And a second GET must not crash trying to re-deny an already-resolved request.
    resp2 = client.get(f"/api/v1/agent/approvals/{req.approval_id}")
    assert resp2.status_code == 200
    assert resp2.json()["status"] == "denied"


def test_browser_click_submit_warning_attaches_when_reference_says_likely_submit():
    client, am, Capabilities, RiskLevel = _approval_client_and_manager()
    ba._last_handle_references["e9"] = _mint(role="button", accessible_name="Place order", likely_submit=True)
    try:
        req = am.create_request(
            task_id="tc4", tool_name="browser_click", capability=Capabilities.BROWSER_CONTROL,
            risk_level=RiskLevel.CRITICAL, arguments={"handle": "e9"}, reason="x",
        )
        data = client.get(f"/api/v1/agent/approvals/{req.approval_id}").json()
        assert "cannot be undone" in data["approval_warning"]
    finally:
        ba._last_handle_references.clear()


def test_browser_click_no_submit_warning_for_an_ordinary_control():
    client, am, Capabilities, RiskLevel = _approval_client_and_manager()
    ba._last_handle_references["e9"] = _mint(role="link", accessible_name="About us", likely_submit=False)
    try:
        req = am.create_request(
            task_id="tc5", tool_name="browser_click", capability=Capabilities.BROWSER_CONTROL,
            risk_level=RiskLevel.CRITICAL, arguments={"handle": "e9"}, reason="x",
        )
        data = client.get(f"/api/v1/agent/approvals/{req.approval_id}").json()
        assert "cannot be undone" not in (data["approval_warning"] or "")
    finally:
        ba._last_handle_references.clear()


# ---------------------------------------------------------------------------
# Addition 1: the EXISTING run_ui_sequence card now applies the identical
# decode-failure-is-a-hard-refusal rule.
# ---------------------------------------------------------------------------
def test_run_ui_sequence_with_tampered_reference_refuses_at_card_build_not_render():
    from app.tool_registry import ToolRegistry, build_run_ui_sequence_tool, Capabilities, RiskLevel
    from app.permission_engine import PermissionEngine, PermissionPolicy
    from app.execution_boundary import ExecutionBoundary
    from app.agent_runtime import AgentRuntime
    from app.approval_manager import ApprovalManager
    from app.local_agent import LocalAgentHost, HostConfig
    from app.agent_communication import create_agent_api_router
    from fastapi import FastAPI
    from starlette.testclient import TestClient

    registry = ToolRegistry()
    registry.register(build_run_ui_sequence_tool())
    approval_manager = ApprovalManager()
    engine = PermissionEngine(PermissionPolicy.default(), approval_manager=approval_manager)
    boundary = ExecutionBoundary(registry, engine, approval_manager=approval_manager)
    runtime = AgentRuntime(boundary, registry, approval_manager=approval_manager)
    host = LocalAgentHost(runtime, config=HostConfig(), approval_manager=approval_manager)
    host.start()
    app = FastAPI()
    app.include_router(create_agent_api_router(host))
    client = TestClient(app)

    req = approval_manager.create_request(
        task_id="tseqbad", tool_name="run_ui_sequence", capability=Capabilities.DESKTOP_INPUT,
        risk_level=RiskLevel.CRITICAL,
        arguments={"actions": [{"reference": "totally-forged-not-an-hmac-token", "action": "invoke"}]},
        reason="needs approval",
    )
    resp = client.get(f"/api/v1/agent/approvals/{req.approval_id}")
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["status"] == "denied", f"expected the tampered-reference sequence to be auto-denied, got {data}"
    assert "sequence_preview" not in data
    assert "could not be verified" in data["approval_warning"]
    assert "unreadable" not in data["approval_warning"].lower()


def test_run_ui_sequence_pre_check_hard_refuses_tampered_reference():
    from app.tool_registry import build_run_ui_sequence_tool
    pre_check = build_run_ui_sequence_tool().definition.pre_permission_check
    denied, reason = pre_check({"actions": [{"reference": "garbage", "action": "invoke"}]})
    assert denied is True
    assert "could not be verified" in reason
