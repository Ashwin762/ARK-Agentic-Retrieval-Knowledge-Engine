"""
Structural tests proving Phase 2's daily-skills tools are classified
exactly as docs/SIRI_ROADMAP.md's table says, and that every opt-in
tool (clipboard read/write, screen read) is genuinely ABSENT from the
registry -- not merely denied -- when its flag is unset. Mirrors the
existing structural-check style used elsewhere (e.g.
test_launch_app_no_control_capability.py), real registry/policy
objects, no mocking of the classification logic itself.
"""

import os

import pytest

from app.tool_registry import ToolRegistry, register_default_tools, Capabilities, RiskLevel
from app.permission_engine import PermissionEngine, PermissionPolicy, Decision

EXPECTED = {
    "create_note":           (Capabilities.ASSISTANT_NOTES_WRITE, RiskLevel.MEDIUM, Decision.ASK),
    "list_notes":             (Capabilities.ASSISTANT_NOTES_READ, RiskLevel.LOW, Decision.ALLOW),
    "complete_note":          (Capabilities.ASSISTANT_NOTES_WRITE, RiskLevel.MEDIUM, Decision.ASK),
    "delete_note":            (Capabilities.ASSISTANT_NOTES_WRITE, RiskLevel.MEDIUM, Decision.ASK),
    "create_reminder":        (Capabilities.ASSISTANT_REMINDER_WRITE, RiskLevel.MEDIUM, Decision.ASK),
    "list_reminders":         (Capabilities.ASSISTANT_REMINDER_READ, RiskLevel.LOW, Decision.ALLOW),
    "cancel_reminder":        (Capabilities.ASSISTANT_REMINDER_WRITE, RiskLevel.MEDIUM, Decision.ASK),
    "search_file_names":      (Capabilities.FILESYSTEM_SEARCH, RiskLevel.LOW, Decision.ALLOW),
    "search_file_contents":   (Capabilities.FILESYSTEM_SEARCH_CONTENTS, RiskLevel.MEDIUM, Decision.ASK),
    "open_url":                (Capabilities.DESKTOP_OPEN_URL, RiskLevel.HIGH, Decision.ASK),
    "set_system_volume":      (Capabilities.SYSTEM_VOLUME_CONTROL, RiskLevel.LOW, Decision.ASK),  # LOW since M13: still ASK, spoken yes accepted
    "set_volume_mute":        (Capabilities.SYSTEM_VOLUME_CONTROL, RiskLevel.LOW, Decision.ASK),  # LOW since M13: still ASK, spoken yes accepted
    "set_screen_brightness":  (Capabilities.SYSTEM_BRIGHTNESS_CONTROL, RiskLevel.LOW, Decision.ASK),  # LOW since M13: still ASK, spoken yes accepted
    "read_clipboard":          (Capabilities.DESKTOP_CLIPBOARD_READ, RiskLevel.HIGH, Decision.ASK),
    "write_clipboard":        (Capabilities.DESKTOP_CLIPBOARD_WRITE, RiskLevel.MEDIUM, Decision.ASK),
    "ask_about_screen":       (Capabilities.DESKTOP_SCREEN_READ, RiskLevel.HIGH, Decision.ASK),
}

_SAMPLE_ARGS = {
    "create_note": {"text": "x"}, "list_notes": {}, "complete_note": {"note_id": "x"},
    "delete_note": {"note_id": "x"}, "create_reminder": {"text": "x", "fire_at": "2030-01-01T00:00:00Z"},
    "list_reminders": {}, "cancel_reminder": {"reminder_id": "x"},
    "search_file_names": {"query": "x"}, "search_file_contents": {"query": "x"},
    "open_url": {"url": "https://example.com"},
    "set_system_volume": {"percent": 30}, "set_volume_mute": {"muted": True},
    "set_screen_brightness": {"percent": 50}, "read_clipboard": {}, "write_clipboard": {"text": "x"},
    "ask_about_screen": {"question": "x"},
}


@pytest.fixture
def full_registry(monkeypatch):
    for flag in ("ARK_ALLOW_CLIPBOARD_READ", "ARK_ALLOW_CLIPBOARD_WRITE", "ARK_ALLOW_SCREEN_READ"):
        monkeypatch.setenv(flag, "1")
    reg = ToolRegistry()
    register_default_tools(reg)
    return reg


@pytest.mark.parametrize("tool_name,expected", EXPECTED.items())
def test_every_phase2_tool_matches_the_classification_table(full_registry, tool_name, expected):
    expected_cap, expected_risk, expected_decision = expected
    tool = full_registry.get(tool_name)
    assert tool.definition.capability == expected_cap
    assert tool.definition.risk_level == expected_risk

    engine = PermissionEngine(policy=PermissionPolicy.default())
    decision = engine.evaluate(tool.definition, _SAMPLE_ARGS[tool_name])
    assert decision.decision == expected_decision, (
        f"{tool_name}: expected {expected_decision}, got {decision.decision} ({decision.reason})"
    )


def test_no_phase2_capability_is_auto_allowed_above_low_risk():
    """Structural floor stated in the brief: no new Phase 2 capability may be ALLOW above LOW risk."""
    policy = PermissionPolicy.default()
    for tool_name, (cap, risk, decision) in EXPECTED.items():
        if risk != RiskLevel.LOW:
            assert cap not in policy.allowed_capabilities, f"{tool_name}'s capability '{cap}' must not be in allowed_capabilities above LOW risk"


@pytest.mark.parametrize("flag,tool_name,builder_module_attr", [
    ("ARK_ALLOW_CLIPBOARD_READ", "read_clipboard", None),
    ("ARK_ALLOW_CLIPBOARD_WRITE", "write_clipboard", None),
    ("ARK_ALLOW_SCREEN_READ", "ask_about_screen", None),
])
def test_opt_in_tool_is_structurally_absent_with_flag_unset(monkeypatch, flag, tool_name, builder_module_attr):
    """
    Not merely denied -- genuinely unregistered. Clears ALL three flags
    (not just the one under test) so a leaked env var from an earlier
    test/fixture can't produce a false pass.
    """
    for f in ("ARK_ALLOW_CLIPBOARD_READ", "ARK_ALLOW_CLIPBOARD_WRITE", "ARK_ALLOW_SCREEN_READ"):
        monkeypatch.delenv(f, raising=False)
    reg = ToolRegistry()
    register_default_tools(reg)
    assert reg.has(tool_name) is False
    with pytest.raises(Exception):
        reg.get(tool_name)


@pytest.mark.parametrize("flag_value", ["0", "false", "no", "", "nonsense"])
def test_opt_in_tool_absent_for_every_falsy_flag_value(monkeypatch, flag_value):
    monkeypatch.setenv("ARK_ALLOW_SCREEN_READ", flag_value)
    reg = ToolRegistry()
    register_default_tools(reg)
    assert reg.has("ask_about_screen") is False


def test_open_application_reuses_the_existing_tool_unchanged(full_registry):
    """
    Per docs/SIRI_ROADMAP.md: Phase 2 adds NO new 'open_application'
    tool or capability -- launch_application (already CRITICAL/ASK,
    already gated by its own two-gate allowlist/denylist) is reused
    verbatim.
    """
    tool = full_registry.get("launch_application")
    assert tool.definition.capability == Capabilities.DESKTOP_LAUNCH_APP
    assert tool.definition.risk_level == RiskLevel.CRITICAL
