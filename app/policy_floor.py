"""
The non-overridable floor (docs/proposal_system_control.md section 3).

PermissionEngine._evaluate_policy() calls floor_decision() as step 0, before
tool overrides, the default policy and the user's policy. Its result can
only make a decision stricter, never looser. Nothing in this module reads
the user's policy, grants, settings or environment: what the floor says
depends only on the tool being evaluated.

  F1  shell, installs, registry, security settings, sending messages,
      payments, credentials -> at least ASK, approved by an on-screen click
  F2  permanent delete, shutdown/reboot/format, unrestricted overwrite -> DENY
  F3  CRITICAL risk -> never allowed without an approval (click)
  F4  voice never approves HIGH/CRITICAL or anything under F1
      (voice_may_approve(); enforced by ApprovalManager and the HTTP endpoint)
  F5  user Allow and grants never apply to F1/F2/F3 (app.user_policy checks
      is_floor_capability(); the engine ignores a user ALLOW whenever
      floor_decision() returned a rule)
  F6  no agent tool may touch ARK's own policy/settings/allowlists/install
      (app.path_safety hard roots, checked before policy evaluation)
  F7  input automation never targets ARK's own windows or Windows security
      surfaces (app.desktop_input_safety)
  F8  input lock: approvals, grants and loosening policy changes are refused
      while ARK is clicking/typing/running a shell command, and 2 s after
      (app.input_lock, INPUT_LOCK_CAPABILITIES below)
  F9  unknown capability -> ASK; unknown risk -> treated as HIGH (unchanged,
      PermissionEngine steps 8 and _get_risk_rank)

The module is frozen: its constants are frozensets/MappingProxyType, and the
module object itself refuses attribute assignment, so a monkeypatch or a
stray `policy_floor.X = ...` raises TypeError instead of silently loosening
the floor (tests/test_policy_floor.py checks this).
"""

import sys
import types
from types import MappingProxyType
from typing import Any, Dict, Optional

# F1: always at least ASK, and only an on-screen click may approve.
F1_CLICK_CAPABILITIES = frozenset({
    "system.shell",
    "system.install",
    "system.registry",
    "system.security",
    "messaging.send",
    "email.send",
    "payment.make",
    "credentials.read",
    "credentials.use",
})
# Any capability in these families is F1 too, so a new payment.* or
# credentials.* capability is covered the day it is added.
F1_CLICK_PREFIXES = ("payment.", "credentials.", "messaging.", "email.send")

# F2: always DENY. Kept in PermissionPolicy.default().denied_capabilities as
# well, on purpose.
F2_DENY_CAPABILITIES = frozenset({
    "filesystem.delete",
    "filesystem.write_unrestricted",
    "system.shutdown",
    "system.reboot",
    "system.format",
})

# F8: capabilities that act on the user's screen or shell. While one of these
# runs (and for INPUT_LOCK_TAIL_SECONDS after), approvals, grants and
# loosening policy writes are refused.
INPUT_LOCK_CAPABILITIES = frozenset({"desktop.input", "browser.control", "system.shell"})
INPUT_LOCK_TAIL_SECONDS = 2.0

# F4: the only risk levels a spoken "yes" can ever approve.
VOICE_RISK_LEVELS = frozenset({"low", "medium"})

RULES = MappingProxyType({
    "F1": "Always asks, and only an on-screen click can approve it.",
    "F2": "Never allowed (permanent delete, shutdown/reboot/format, overwriting any file).",
    "F3": "Critical actions always need your approval.",
    "F4": "A spoken yes never approves high-risk, critical or always-click actions.",
    "F5": "Your settings and temporary permissions can't loosen these rules.",
    "F6": "ARK's own settings, policy and program files are off-limits to its tools.",
    "F7": "ARK never clicks or types into its own windows or Windows security screens.",
    "F8": "Approvals and permission changes are refused while ARK is acting on your screen.",
    "F9": "Anything unknown asks first.",
})

ASK = "ask"
DENY = "deny"
CLICK = "click"


class FloorRule:
    """What the floor requires for one evaluation. decision is "deny" or
    "ask"; required_channel is "click" for every ASK the floor produces."""

    __slots__ = ("rule", "decision", "required_channel", "reason")

    def __init__(self, rule: str, decision: str, required_channel: Optional[str], reason: str):
        object.__setattr__(self, "rule", rule)
        object.__setattr__(self, "decision", decision)
        object.__setattr__(self, "required_channel", required_channel)
        object.__setattr__(self, "reason", reason)

    def __setattr__(self, name, value):
        raise TypeError("FloorRule is immutable")

    def __repr__(self) -> str:
        return f"<FloorRule {self.rule} {self.decision} channel={self.required_channel}>"


def _risk_value(risk_level: Any) -> str:
    value = getattr(risk_level, "value", risk_level)
    return value.strip().lower() if isinstance(value, str) else ""


def requires_click(capability: Any) -> bool:
    """F1 membership."""
    if not isinstance(capability, str):
        return False
    cap = capability.strip().lower()
    return cap in F1_CLICK_CAPABILITIES or cap.startswith(F1_CLICK_PREFIXES)


def is_always_denied(capability: Any) -> bool:
    """F2 membership."""
    return isinstance(capability, str) and capability.strip().lower() in F2_DENY_CAPABILITIES


def is_floor_capability(capability: Any) -> bool:
    """F1 or F2: capabilities a user Allow or a grant may never loosen."""
    return requires_click(capability) or is_always_denied(capability)


def floor_decision(tool_definition: Any, arguments: Optional[Dict[str, Any]] = None,
                   context: Optional[Dict[str, Any]] = None) -> Optional[FloorRule]:
    """Step 0 of PermissionEngine evaluation. Returns the floor's minimum for
    this tool, or None when the floor has no opinion. Depends only on the
    tool's capability and risk level (arguments and context are accepted
    for future argument-level rules and ignored today)."""
    capability = getattr(tool_definition, "capability", "")
    tool_name = getattr(tool_definition, "name", "?")
    if is_always_denied(capability):
        return FloorRule("F2", DENY, None,
                         f"Capability '{capability}' is explicitly denied by policy "
                         "(floor rule F2: never allowed in ARK).")
    if requires_click(capability):
        return FloorRule("F1", ASK, CLICK,
                         f"'{capability}' always needs your approval with an on-screen click (floor rule F1).")
    if _risk_value(getattr(tool_definition, "risk_level", "")) == "critical":
        return FloorRule("F3", ASK, CLICK,
                         f"Tool '{tool_name}' carries CRITICAL risk and cannot be automatically allowed; "
                         "requires explicit user approval (floor rule F3).")
    return None


def voice_may_approve(risk_level: Any, capability: Any) -> bool:
    """F4: True only for LOW/MEDIUM actions outside F1/F2. Unknown or blank
    risk fails closed (False), like app.voice_approval.accepts_spoken_consent."""
    return _risk_value(risk_level) in VOICE_RISK_LEVELS and not is_floor_capability(capability)


def locks_input(capability: Any) -> bool:
    """F8 membership."""
    return isinstance(capability, str) and capability.strip().lower() in INPUT_LOCK_CAPABILITIES


class _FrozenModule(types.ModuleType):
    def __setattr__(self, name, value):
        raise TypeError(f"app.policy_floor is frozen; refusing to set '{name}'")

    def __delattr__(self, name):
        raise TypeError(f"app.policy_floor is frozen; refusing to delete '{name}'")


sys.modules[__name__].__class__ = _FrozenModule
