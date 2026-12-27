"""
Phase 5 item 1 (safety test first, TEST-ONLY -- no production code
changed by this file): calendar.read and email.read must resolve to ASK
under the default policy, and no Google tool may EVER resolve to ALLOW,
even under policy configurations an operator might reasonably choose
(a raised max_auto_allow_risk ceiling). This does not modify
app/permission_engine.py, app/approval_manager.py, or
app/execution_boundary.py -- it only exercises them.

Real guarantee under test: calendar.read/email.read are deliberately
NOT added to PermissionPolicy.default()'s allowed_capabilities (see
app/tool_registry.py's own comment on Capabilities.CALENDAR_READ/
EMAIL_READ) -- they fall to PermissionEngine.evaluate()'s "unknown
capability" precedence step, which resolves to ASK as long as
unknown_capability_requires_approval is True (the default's own
setting, untouched). This test proves that holds across every risk
ceiling a policy could set, not just today's specific values.
"""

import pytest

from app.tool_registry import ToolRegistry, register_default_tools, Capabilities, RiskLevel
from app.permission_engine import PermissionEngine, PermissionPolicy, Decision

GOOGLE_TOOL_NAMES = ["calendar_today", "calendar_upcoming", "gmail_unread_summary"]

_SAMPLE_ARGS = {
    "calendar_today": {},
    "calendar_upcoming": {"days": 7},
    "gmail_unread_summary": {"max_results": 10},
}


@pytest.fixture
def google_registry(monkeypatch):
    monkeypatch.setenv("ARK_ALLOW_GOOGLE", "1")
    reg = ToolRegistry()
    register_default_tools(reg)
    return reg


@pytest.mark.parametrize("tool_name", GOOGLE_TOOL_NAMES)
def test_google_tool_resolves_to_ask_under_default_policy(google_registry, tool_name):
    tool = google_registry.get(tool_name)
    engine = PermissionEngine(policy=PermissionPolicy.default())
    decision = engine.evaluate(tool.definition, _SAMPLE_ARGS[tool_name])
    assert decision.decision == Decision.ASK, (
        f"{tool_name}: expected ASK under the default policy, got {decision.decision} ({decision.reason})"
    )


@pytest.mark.parametrize("tool_name", GOOGLE_TOOL_NAMES)
@pytest.mark.parametrize("ceiling", [RiskLevel.LOW, RiskLevel.MEDIUM, RiskLevel.HIGH, RiskLevel.CRITICAL])
def test_google_tool_never_resolves_to_allow_under_any_auto_allow_ceiling(google_registry, tool_name, ceiling):
    """
    Sweeps max_auto_allow_risk across every real RiskLevel -- even an
    operator who raises the auto-allow ceiling all the way to CRITICAL
    must NOT cause calendar_today/calendar_upcoming/gmail_unread_summary
    to auto-execute, because calendar.read/email.read are never in
    allowed_capabilities at all (the risk-ceiling check only applies to
    capabilities actually IN that set).
    """
    tool = google_registry.get(tool_name)
    policy = PermissionPolicy(
        allowed_capabilities=PermissionPolicy.default().allowed_capabilities,
        approval_required_capabilities=PermissionPolicy.default().approval_required_capabilities,
        denied_capabilities=PermissionPolicy.default().denied_capabilities,
        max_auto_allow_risk=ceiling,
        unknown_capability_requires_approval=True,
        unknown_tool_requires_approval=True,
        default_decision=Decision.ASK,
    )
    engine = PermissionEngine(policy=policy)
    decision = engine.evaluate(tool.definition, _SAMPLE_ARGS[tool_name])
    assert decision.decision != Decision.ALLOW, (
        f"{tool_name}: resolved to ALLOW under max_auto_allow_risk={ceiling.value} -- this must never happen"
    )


def test_calendar_read_and_email_read_are_absent_from_allowed_capabilities():
    """Direct, explicit structural check: neither capability is in the
    default policy's own allowed_capabilities set -- this is WHY they
    can never auto-allow, not an incidental side effect."""
    policy = PermissionPolicy.default()
    assert Capabilities.CALENDAR_READ not in policy.allowed_capabilities
    assert Capabilities.EMAIL_READ not in policy.allowed_capabilities


def test_calendar_read_and_email_read_are_absent_from_denied_capabilities():
    """Also not DENIED outright -- the intended outcome is ASK (a human
    decides each time), not a hard refusal."""
    policy = PermissionPolicy.default()
    assert Capabilities.CALENDAR_READ not in policy.denied_capabilities
    assert Capabilities.EMAIL_READ not in policy.denied_capabilities


def test_unknown_capability_requires_approval_is_true_in_the_default_policy():
    """The actual mechanism that makes the guarantee above hold --
    asserted explicitly so a future change to this one flag would fail
    this test loudly rather than silently weaken Google's ASK gate."""
    assert PermissionPolicy.default().unknown_capability_requires_approval is True
