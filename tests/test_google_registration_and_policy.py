"""
Structural tests proving Phase 4's Google tools are classified exactly
as intended (capability/risk/decision) and are genuinely ABSENT from
the registry -- not merely denied -- when ARK_ALLOW_GOOGLE is unset.
Same convention as tests/test_phase2_registration_and_policy.py.
"""

import pytest

from app.tool_registry import ToolRegistry, register_default_tools, Capabilities, RiskLevel
from app.permission_engine import PermissionEngine, PermissionPolicy, Decision

EXPECTED = {
    "calendar_today":      (Capabilities.CALENDAR_READ, RiskLevel.MEDIUM, Decision.ASK),
    "calendar_upcoming":   (Capabilities.CALENDAR_READ, RiskLevel.MEDIUM, Decision.ASK),
    "gmail_unread_summary": (Capabilities.EMAIL_READ, RiskLevel.HIGH, Decision.ASK),
}

_SAMPLE_ARGS = {
    "calendar_today": {},
    "calendar_upcoming": {"days": 7},
    "gmail_unread_summary": {"max_results": 10},
}


@pytest.fixture
def full_registry(monkeypatch):
    monkeypatch.setenv("ARK_ALLOW_GOOGLE", "1")
    reg = ToolRegistry()
    register_default_tools(reg)
    return reg


@pytest.mark.parametrize("tool_name,expected", EXPECTED.items())
def test_every_google_tool_matches_the_classification_table(full_registry, tool_name, expected):
    expected_cap, expected_risk, expected_decision = expected
    tool = full_registry.get(tool_name)
    assert tool.definition.capability == expected_cap
    assert tool.definition.risk_level == expected_risk

    engine = PermissionEngine(policy=PermissionPolicy.default())
    decision = engine.evaluate(tool.definition, _SAMPLE_ARGS[tool_name])
    assert decision.decision == expected_decision, (
        f"{tool_name}: expected {expected_decision}, got {decision.decision} ({decision.reason})"
    )


def test_no_google_capability_is_auto_allowed_above_low_risk():
    policy = PermissionPolicy.default()
    for tool_name, (cap, risk, decision) in EXPECTED.items():
        if risk != RiskLevel.LOW:
            assert cap not in policy.allowed_capabilities, f"{tool_name}'s capability '{cap}' must not be in allowed_capabilities above LOW risk"


@pytest.mark.parametrize("tool_name", list(EXPECTED.keys()))
def test_google_tools_are_structurally_absent_with_flag_unset(monkeypatch, tool_name):
    """Not merely denied -- genuinely unregistered."""
    monkeypatch.delenv("ARK_ALLOW_GOOGLE", raising=False)
    reg = ToolRegistry()
    register_default_tools(reg)
    assert reg.has(tool_name) is False
    with pytest.raises(Exception):
        reg.get(tool_name)


@pytest.mark.parametrize("flag_value", ["0", "false", "no", "", "nonsense"])
def test_google_tools_absent_for_every_falsy_flag_value(monkeypatch, flag_value):
    monkeypatch.setenv("ARK_ALLOW_GOOGLE", flag_value)
    reg = ToolRegistry()
    register_default_tools(reg)
    for tool_name in EXPECTED:
        assert reg.has(tool_name) is False


def test_google_tools_present_when_flag_truthy(full_registry):
    for tool_name in EXPECTED:
        assert full_registry.has(tool_name) is True


def test_calendar_today_takes_no_arguments(full_registry):
    tool = full_registry.get("calendar_today")
    assert tool.definition.input_schema["properties"] == {}


def test_calendar_upcoming_requires_days_argument(full_registry):
    tool = full_registry.get("calendar_upcoming")
    assert "days" in tool.definition.input_schema["required"]


def test_gmail_unread_summary_requires_max_results_argument(full_registry):
    tool = full_registry.get("gmail_unread_summary")
    assert "max_results" in tool.definition.input_schema["required"]


def test_google_approval_warnings_name_the_connected_account(full_registry, monkeypatch):
    monkeypatch.setattr("app.google_oauth.get_connected_email", lambda: "someone@gmail.com")
    for tool_name in EXPECTED:
        tool = full_registry.get(tool_name)
        assert "someone@gmail.com" in tool.definition.approval_warning


def test_google_approval_warnings_handle_not_yet_connected(full_registry, monkeypatch):
    monkeypatch.setattr("app.google_oauth.get_connected_email", lambda: None)
    for tool_name in EXPECTED:
        tool = full_registry.get(tool_name)
        assert "no account connected yet" in tool.definition.approval_warning
