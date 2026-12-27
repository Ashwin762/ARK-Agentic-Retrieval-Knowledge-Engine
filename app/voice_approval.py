"""
The load-bearing voice safety rule, made STRUCTURAL rather than a prompt
suggestion: a spoken "yes" is accepted as consent ONLY for LOW/MEDIUM
risk approvals. For CRITICAL and HIGH risk approvals, no spoken yes/no
is ever parsed or acted on -- consent requires the visual approval
card's click, full stop. This module is the one place that decision is
made; app.voice_client never independently decides to accept a spoken
yes/no for a high-risk action.

This changes NOTHING about the underlying approval mechanism: every
approval this module ever sees still goes through the exact same
ApprovalManager / ExecutionBoundary / PermissionEngine gate a web-client
approval does (see app.voice_client's module docstring for the full
"second local client, no new authority" statement). This module only
decides whether voice is ALLOWED TO SPEAK the consent on the human's
behalf for a given risk tier -- it never bypasses, weakens, or
shortcuts the approval gate itself.
"""

from typing import Optional

# Risk tiers for which a spoken "yes"/"no" is accepted as the human's
# decision. Deliberately NOT {"low", "medium", "high", "critical"} --
# high and critical are excluded by construction, not by a runtime
# config a prompt or a bug could widen.
VOICE_SPOKEN_CONSENT_RISK_LEVELS = frozenset({"low", "medium"})

_YES_WORDS = {"yes", "yeah", "yep", "sure", "approve", "approved", "confirm", "confirmed", "ok", "okay", "do it"}
_NO_WORDS = {"no", "nope", "deny", "denied", "reject", "rejected", "cancel", "stop", "don't"}


def accepts_spoken_consent(risk_level) -> bool:
    """
    True only for low/medium risk (case-insensitive string or RiskLevel
    enum). Anything else -- high, critical, an unrecognized/blank value,
    a non-string -- returns False: unknown risk fails CLOSED to
    visual-only, the same "unrecognized -> safer" posture as ARK's
    other default-deny gates (e.g. an empty domain allowlist).
    """
    level = getattr(risk_level, "value", risk_level)
    if not isinstance(level, str):
        return False
    return level.strip().lower() in VOICE_SPOKEN_CONSENT_RISK_LEVELS


def click_only(approval: dict) -> bool:
    """True when the backend says only an on-screen click may approve this
    request (required_channel "click": floor rules F1/F4), whatever its risk."""
    return isinstance(approval, dict) and approval.get("required_channel") == "click"


def build_spoken_approval_prompt(approval: dict, planned_action: Optional[str] = None) -> str:
    """
    Builds what voice SAYS about a pending approval. For low/medium, this
    is a real request for a spoken decision. For high/critical, it is
    announcement-only -- the wording itself tells the human a spoken
    yes/no will not be accepted, matching accepts_spoken_consent's
    decision so the two can never say different things.
    """
    risk = str(getattr(approval.get("risk_level"), "value", approval.get("risk_level", "unknown"))).upper()
    what = planned_action or f"use the '{approval.get('tool_name', 'requested')}' tool"

    if accepts_spoken_consent(approval.get("risk_level")) and not click_only(approval):
        return f"This needs permission to {what}. Say yes to approve, or no to deny."
    return (
        f"This is a {risk} action -- I've shown the approval card on screen. "
        f"Please confirm it there; I can't accept a spoken yes for this one."
    )


def parse_spoken_yes_no(transcript: str) -> Optional[bool]:
    """
    Returns True for a "yes"-shaped transcript, False for a "no"-shaped
    one, or None if neither is clearly present (ambiguous/garbage --
    callers must treat None as "no decision," never default it to
    either answer).
    """
    if not isinstance(transcript, str) or not transcript.strip():
        return None
    words = transcript.strip().lower().rstrip(".!?").split()
    text = " ".join(words)

    has_yes = any(w in _YES_WORDS for w in words) or "do it" in text
    has_no = any(w in _NO_WORDS for w in words)

    if has_yes and not has_no:
        return True
    if has_no and not has_yes:
        return False
    return None
