"""
Time-limited grants (docs/proposal_system_control.md section 2.3).

"Allow moving files in Downloads for 30 minutes." Grants live in the backend
process's memory only, never on disk, so a restart or crash reverts them.
Each grant names one capability and one scope (folders, apps or sites) and
expires on a monotonic clock. Grants never apply to floor capabilities
(F1/F2) and never to CRITICAL tools; above LOW they don't apply in a tainted
turn, and HIGH grants apply only in the Power user profile (checked by
app.user_policy at evaluation time, the same ceiling as a user Allow).

Created only by the Settings window (api/settings_api.py, a click through
the window's own channel), never by a tool, the LLM or voice.
"""

import secrets
import threading
import time
from typing import Dict, List, Optional

from app import policy_floor

DURATIONS_MINUTES = (5, 15, 30, 60)
SCOPE_KINDS = ("folders", "apps", "sites")
UNTIL_QUIT = 0  # minutes == 0 means "until ARK quits"
_UNTIL_QUIT_SECONDS = 10 * 365 * 24 * 3600.0


class GrantError(ValueError):
    pass


class Grant:
    __slots__ = ("grant_id", "capability", "scope_kind", "values", "created_at", "expires_at", "minutes")

    def __init__(self, grant_id, capability, scope_kind, values, created_at, expires_at, minutes):
        self.grant_id = grant_id
        self.capability = capability
        self.scope_kind = scope_kind
        self.values = tuple(values)
        self.created_at = created_at
        self.expires_at = expires_at
        self.minutes = minutes

    def remaining_seconds(self, now: Optional[float] = None) -> float:
        now = time.monotonic() if now is None else now
        return max(0.0, self.expires_at - now)

    def to_dict(self, now: Optional[float] = None) -> Dict:
        return {
            "id": self.grant_id,
            "capability": self.capability,
            "scope_kind": self.scope_kind,
            "values": list(self.values),
            "minutes": self.minutes,
            "until_quit": self.minutes == UNTIL_QUIT,
            "remaining_seconds": round(self.remaining_seconds(now)),
        }


class GrantStore:
    def __init__(self, clock=time.monotonic):
        self._clock = clock
        self._grants: Dict[str, Grant] = {}
        self._lock = threading.Lock()

    def create(self, capability: str, scope_kind: str, values: List[str], minutes: int) -> Grant:
        if not isinstance(capability, str) or not capability.strip():
            raise GrantError("A grant needs a capability.")
        capability = capability.strip()
        if policy_floor.is_floor_capability(capability):
            raise GrantError(f"'{capability}' is covered by ARK's fixed safety rules; it can't be granted.")
        if scope_kind not in SCOPE_KINDS:
            raise GrantError("A grant needs a scope: folders, apps or sites.")
        cleaned = [v.strip() for v in (values or []) if isinstance(v, str) and v.strip()]
        if not cleaned:
            raise GrantError("A grant needs at least one folder, app or site.")
        if minutes not in DURATIONS_MINUTES and minutes != UNTIL_QUIT:
            raise GrantError("Grants last 5, 15, 30 or 60 minutes, or until ARK quits.")
        now = self._clock()
        seconds = _UNTIL_QUIT_SECONDS if minutes == UNTIL_QUIT else minutes * 60.0
        grant = Grant(f"grant_{secrets.token_hex(6)}", capability, scope_kind, cleaned, now, now + seconds, minutes)
        with self._lock:
            self._grants[grant.grant_id] = grant
        return grant

    def revoke(self, grant_id: str) -> bool:
        with self._lock:
            return self._grants.pop(grant_id, None) is not None

    def revoke_all(self) -> int:
        with self._lock:
            n = len(self._grants)
            self._grants.clear()
            return n

    def active(self) -> List[Grant]:
        now = self._clock()
        with self._lock:
            for gid in [g.grant_id for g in self._grants.values() if g.expires_at <= now]:
                del self._grants[gid]
            return list(self._grants.values())

    def for_capability(self, capability: str) -> List[Grant]:
        return [g for g in self.active() if g.capability == capability]


_STORE = GrantStore()


def store() -> GrantStore:
    return _STORE
