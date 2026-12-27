"""
ARK Approval Manager — Phase 0.8.

Provides first-class, action-bound human consent and authorization management
for PermissionEngine ASK decisions.

Core Responsibilities:
  1. Manages ApprovalRequest lifecycle (PENDING, APPROVED, DENIED, EXPIRED, CANCELLED, CONSUMED).
  2. Cryptographically binds approvals to the full 5-tuple action identity:
     (task_id, tool_name, capability, risk_level, canonicalized_arguments) via SHA-256.
  3. Separates read-only authorization validation from atomic single-use consumption.
  4. Provides thread-safe, lock-protected atomic consumption to prevent replay or double-use races.
  5. Enforces lazy on-access TTL expiration with zero background worker threads.
  6. Maintains bounded in-memory approval storage.

Architectural Invariants:
  - Approval only satisfies ASK decisions; it can NEVER override policy DENY.
  - No Boolean bypasses (context["approved"] = True is strictly ignored).
  - No direct tool execution; approval only updates authorization state.
  - Zero provider-specific imports.
"""

from enum import Enum
import hashlib
import json
import logging
import os
import threading
import time
import uuid
from typing import Any, Dict, List, Optional, Tuple, Union

from app import policy_floor
from app.tool_registry import RiskLevel

# How an approval was given (floor rule F4). "click" is a verified on-screen
# click (click proof checked, or the Settings window's own channel);
# "voice" a spoken yes; "click_unverified" a click on a backend that has no
# click-proof key (started without the launcher); "unspecified" an internal
# caller that didn't say.
APPROVAL_CHANNELS = ("click", "voice", "click_unverified", "unspecified")
_log = logging.getLogger("ark.approval_manager")


# =============================================================================
# 1. Approval Status Enum & Error Hierarchy
# =============================================================================

class ApprovalStatus(str, Enum):
    """Explicit lifecycle states for an approval request."""
    PENDING = "pending"
    APPROVED = "approved"
    DENIED = "denied"
    EXPIRED = "expired"
    CANCELLED = "cancelled"
    CONSUMED = "consumed"


class ApprovalError(Exception):
    """Base exception for approval manager operations."""
    pass


class ApprovalNotFoundError(ApprovalError):
    """Raised when an approval request ID is not found."""
    pass


class ApprovalStateError(ApprovalError):
    """Raised when an invalid approval state transition is attempted."""
    pass


class ActionBindingError(ApprovalError):
    """Raised when action identity verification or hash calculation fails."""
    pass


class ApprovalChannelError(ApprovalError):
    """Raised when an approval arrives through a channel that may not approve
    it: a spoken yes for a HIGH/CRITICAL or floor (F1) action (floor rule F4),
    or anything but a verified click for a floor (F1) action."""
    pass


DEV_UNVERIFIED_CLICK_ENV = "ARK_DEV_ALLOW_UNVERIFIED_CLICK"


def dev_unverified_click_allowed() -> bool:
    """ARK_DEV_ALLOW_UNVERIFIED_CLICK=1: a backend without the launcher's
    click key may accept unverified clicks for HIGH/CRITICAL. Development
    only; off by default; every use is logged as a warning."""
    return os.getenv(DEV_UNVERIFIED_CLICK_ENV, "").strip() == "1"


def channel_may_approve(channel: str, risk_level: Any, capability: str) -> Tuple[bool, str]:
    """Floor rule F4, in one place for approve() and validate_approval()."""
    if channel == "voice" and not policy_floor.voice_may_approve(risk_level, capability):
        return False, ("A spoken yes can't approve this action (high risk, critical, or always-click); "
                       "confirm it on screen.")
    if policy_floor.requires_click(capability) and channel != "click":
        return False, "This action can only be approved with a click on ARK's own approval card."
    if channel == "click_unverified" and not policy_floor.voice_may_approve(risk_level, capability):
        if dev_unverified_click_allowed():
            _log.warning("ARK_DEV_ALLOW_UNVERIFIED_CLICK=1: accepting an UNVERIFIED click for a %s action "
                         "(development only; never set this in a real install)", risk_level)
            return True, ""
        return False, ("High-risk and critical actions need a verified click on ARK's own approval card "
                       "(this backend wasn't started by ARK's launcher).")
    return True, ""


def _channel_risk(approval: Any) -> Any:
    """A click-only request (R3.5: a plan step whose target came from
    untrusted content) is treated like a HIGH one for who may approve it."""
    return "high" if getattr(approval, "click_only", False) else approval.risk_level


# =============================================================================
# 2. Action Hash & Canonicalization
# =============================================================================

def canonicalize_action_payload(
    task_id: str,
    tool_name: str,
    capability: str,
    risk_level: Union[RiskLevel, str],
    arguments: Optional[Dict[str, Any]],
) -> str:
    """
    Produces a deterministic, canonical JSON representation of the 5-tuple action identity.
    Keys are sorted alphabetically, separators are compact, and whitespace is trimmed.
    """
    risk_str = risk_level.value if isinstance(risk_level, RiskLevel) else str(risk_level).strip().lower()
    canonical_dict = {
        "arguments": arguments if arguments is not None else {},
        "capability": str(capability).strip(),
        "risk_level": risk_str,
        "task_id": str(task_id).strip(),
        "tool_name": str(tool_name).strip(),
    }
    return json.dumps(canonical_dict, sort_keys=True, separators=(",", ":"))


def calculate_action_hash(
    task_id: str,
    tool_name: str,
    capability: str,
    risk_level: Union[RiskLevel, str],
    arguments: Optional[Dict[str, Any]],
) -> str:
    """
    Computes a SHA-256 hash over the canonical 5-tuple action payload.
    Guarantees that altering any action component invalidates the hash.
    """
    canonical_str = canonicalize_action_payload(
        task_id=task_id,
        tool_name=tool_name,
        capability=capability,
        risk_level=risk_level,
        arguments=arguments,
    )
    return hashlib.sha256(canonical_str.encode("utf-8")).hexdigest()


# =============================================================================
# 3. Domain Model: ApprovalRequest
# =============================================================================

class ApprovalRequest:
    """
    First-class, serializable authorization artifact representing a human consent request.
    """
    def __init__(
        self,
        approval_id: str,
        task_id: str,
        tool_name: str,
        capability: str,
        risk_level: Union[RiskLevel, str],
        arguments: Optional[Dict[str, Any]],
        action_hash: str,
        reason: str,
        created_at: Optional[float] = None,
        ttl_seconds: float = 300.0,
        status: ApprovalStatus = ApprovalStatus.PENDING,
        resolved_at: Optional[float] = None,
        consumed_at: Optional[float] = None,
        resolution_reason: Optional[str] = None,
    ):
        self.approval_id = str(approval_id).strip()
        self.task_id = str(task_id).strip()
        self.tool_name = str(tool_name).strip()
        self.capability = str(capability).strip()
        self.risk_level = risk_level.value if isinstance(risk_level, RiskLevel) else str(risk_level).strip().lower()
        self.arguments = arguments if arguments is not None else {}
        self.action_hash = str(action_hash).strip()
        self.reason = str(reason).strip()
        self.created_at = created_at if created_at is not None else time.time()
        self.expires_at = self.created_at + float(ttl_seconds)
        self.status = status if isinstance(status, ApprovalStatus) else ApprovalStatus(str(status))
        self.resolved_at = resolved_at
        self.consumed_at = consumed_at
        self.resolution_reason = resolution_reason
        self.channel: Optional[str] = None  # set by approve()
        # "click" when only an on-screen click may approve this request
        # (floor rules F1/F4: always-click capabilities, HIGH and CRITICAL).
        # Cards and spoken prompts use it so they never invite a spoken yes.
        self.required_channel: Optional[str] = (
            None if policy_floor.voice_may_approve(self.risk_level, self.capability) else "click"
        )
        self.click_only = False   # set by create_request(click_only=True)

    @property
    def is_pending(self) -> bool:
        return self.status == ApprovalStatus.PENDING

    @property
    def is_resolved(self) -> bool:
        return self.status in {ApprovalStatus.APPROVED, ApprovalStatus.DENIED, ApprovalStatus.EXPIRED, ApprovalStatus.CANCELLED, ApprovalStatus.CONSUMED}

    def to_dict(self) -> Dict[str, Any]:
        return {
            "approval_id": self.approval_id,
            "task_id": self.task_id,
            "tool_name": self.tool_name,
            "capability": self.capability,
            "risk_level": self.risk_level,
            "arguments": self.arguments,
            "action_hash": self.action_hash,
            "reason": self.reason,
            "created_at": self.created_at,
            "expires_at": self.expires_at,
            "status": self.status.value,
            "resolved_at": self.resolved_at,
            "consumed_at": self.consumed_at,
            "resolution_reason": self.resolution_reason,
            "channel": self.channel,
            "required_channel": self.required_channel,
            "click_only": self.click_only,
        }


# =============================================================================
# 4. Approval Manager
# =============================================================================

class ApprovalManager:
    """
    Thread-safe manager for approval request creation, resolution, validation,
    and single-use consumption.
    """
    def __init__(self, max_stored_requests: int = 1000):
        self._max_stored_requests = max(10, int(max_stored_requests))
        self._approvals: Dict[str, ApprovalRequest] = {}
        self._lock = threading.Lock()

    def _check_lazy_expiration(self, approval: ApprovalRequest) -> None:
        """Transitions PENDING requests to EXPIRED if current time exceeds expires_at."""
        if approval.status == ApprovalStatus.PENDING:
            if time.time() >= approval.expires_at:
                approval.status = ApprovalStatus.EXPIRED
                approval.resolved_at = approval.expires_at
                approval.resolution_reason = "Approval request expired (TTL exceeded)."

    def create_request(
        self,
        task_id: str,
        tool_name: str,
        capability: str,
        risk_level: Union[RiskLevel, str],
        arguments: Optional[Dict[str, Any]],
        reason: str,
        ttl_seconds: float = 300.0,
        click_only: bool = False,
    ) -> ApprovalRequest:
        """
        Creates a new PENDING approval request with an exact action hash.
        """
        if not task_id or not str(task_id).strip():
            raise ApprovalError("task_id must be a non-empty string.")
        if not tool_name or not str(tool_name).strip():
            raise ApprovalError("tool_name must be a non-empty string.")

        action_hash = calculate_action_hash(
            task_id=task_id,
            tool_name=tool_name,
            capability=capability,
            risk_level=risk_level,
            arguments=arguments,
        )
        approval_id = f"appr_{int(time.time())}_{uuid.uuid4().hex[:8]}"

        request = ApprovalRequest(
            approval_id=approval_id,
            task_id=task_id,
            tool_name=tool_name,
            capability=capability,
            risk_level=risk_level,
            arguments=arguments,
            action_hash=action_hash,
            reason=reason,
            ttl_seconds=ttl_seconds,
        )
        if click_only:
            request.click_only = True
            request.required_channel = "click"

        with self._lock:
            # Enforce bounded history
            if len(self._approvals) >= self._max_stored_requests:
                # Evict oldest resolved request first
                resolved_keys = [k for k, v in self._approvals.items() if v.is_resolved]
                if resolved_keys:
                    del self._approvals[resolved_keys[0]]
                else:
                    del self._approvals[next(iter(self._approvals))]

            self._approvals[approval_id] = request

        return request

    def get_request(self, approval_id: str) -> ApprovalRequest:
        """Retrieves an approval request by ID with lazy expiration check."""
        with self._lock:
            if approval_id not in self._approvals:
                raise ApprovalNotFoundError(f"Approval request '{approval_id}' was not found.")
            approval = self._approvals[approval_id]
            self._check_lazy_expiration(approval)
            return approval

    def list_requests(
        self,
        task_id: Optional[str] = None,
        status: Optional[Union[ApprovalStatus, str]] = None,
        limit: Optional[int] = None,
    ) -> List[ApprovalRequest]:
        """Lists approval requests with optional filtering and lazy expiration checks."""
        target_status = status.value if isinstance(status, ApprovalStatus) else (status.lower() if status else None)

        with self._lock:
            results = []
            for approval in list(self._approvals.values()):
                self._check_lazy_expiration(approval)
                if task_id and approval.task_id != task_id:
                    continue
                if target_status and approval.status.value != target_status:
                    continue
                results.append(approval)

            if limit is not None and limit > 0:
                return results[-limit:]
            return results

    def approve(self, approval_id: str, reason: str = "", channel: Optional[str] = None) -> ApprovalRequest:
        """
        User grants consent for the pending action. `channel` records how
        (APPROVAL_CHANNELS); a channel that may not approve this action
        raises ApprovalChannelError and leaves the request PENDING.
        """
        channel = channel or "unspecified"
        if channel not in APPROVAL_CHANNELS:
            raise ApprovalChannelError(f"Unknown approval channel '{channel}'.")
        with self._lock:
            if approval_id not in self._approvals:
                raise ApprovalNotFoundError(f"Approval request '{approval_id}' was not found.")
            approval = self._approvals[approval_id]
            self._check_lazy_expiration(approval)

            if approval.status != ApprovalStatus.PENDING:
                raise ApprovalStateError(
                    f"Cannot approve request '{approval_id}' in state '{approval.status.value}'."
                )

            ok, why = channel_may_approve(channel, _channel_risk(approval), approval.capability)
            if not ok:
                raise ApprovalChannelError(why)

            approval.status = ApprovalStatus.APPROVED
            approval.resolved_at = time.time()
            approval.resolution_reason = reason or "Approved by user."
            approval.channel = channel
            return approval

    def deny(self, approval_id: str, reason: str = "") -> ApprovalRequest:
        """
        User rejects consent for the pending action.
        """
        with self._lock:
            if approval_id not in self._approvals:
                raise ApprovalNotFoundError(f"Approval request '{approval_id}' was not found.")
            approval = self._approvals[approval_id]
            self._check_lazy_expiration(approval)

            if approval.status != ApprovalStatus.PENDING:
                raise ApprovalStateError(
                    f"Cannot deny request '{approval_id}' in state '{approval.status.value}'."
                )

            approval.status = ApprovalStatus.DENIED
            approval.resolved_at = time.time()
            approval.resolution_reason = reason or "Denied by user."
            return approval

    def cancel(self, approval_id: str, reason: str = "") -> ApprovalRequest:
        """
        Cancels an approval request (e.g. host shutdown or task cancellation).
        """
        with self._lock:
            if approval_id not in self._approvals:
                raise ApprovalNotFoundError(f"Approval request '{approval_id}' was not found.")
            approval = self._approvals[approval_id]
            self._check_lazy_expiration(approval)

            if approval.status != ApprovalStatus.PENDING:
                raise ApprovalStateError(
                    f"Cannot cancel request '{approval_id}' in state '{approval.status.value}'."
                )

            approval.status = ApprovalStatus.CANCELLED
            approval.resolved_at = time.time()
            approval.resolution_reason = reason or "Cancelled."
            return approval

    # -------------------------------------------------------------------------
    # Authorization & Consumption Separation
    # -------------------------------------------------------------------------

    def validate_approval(
        self,
        approval_id: str,
        task_id: str,
        tool_name: str,
        capability: str,
        risk_level: Union[RiskLevel, str],
        arguments: Optional[Dict[str, Any]],
    ) -> Tuple[bool, str]:
        """
        Verifies that an approval is valid, unexpired, and cryptographically matches
        the exact 5-tuple action identity. Does NOT consume the approval or otherwise
        resolve it (never transitions to APPROVED/DENIED/CONSUMED here).

        Note: like every other method on this class, this calls
        _check_lazy_expiration() internally, so a still-PENDING request whose TTL
        has elapsed WILL be transitioned to EXPIRED as a side effect of calling
        this method -- that's intentional (lazy expiration has no background
        worker to do it any other way), but it means this method is not strictly
        read-only for a request in that specific state. In the normal call
        pattern -- checking a request that's already APPROVED -- this is a no-op.
        """
        with self._lock:
            if approval_id not in self._approvals:
                return False, f"Approval request '{approval_id}' does not exist."

            approval = self._approvals[approval_id]
            self._check_lazy_expiration(approval)

            if approval.status == ApprovalStatus.EXPIRED:
                return False, f"Approval request '{approval_id}' has expired."
            if approval.status == ApprovalStatus.DENIED:
                return False, f"Approval request '{approval_id}' was denied by user."
            if approval.status == ApprovalStatus.CANCELLED:
                return False, f"Approval request '{approval_id}' was cancelled."
            if approval.status == ApprovalStatus.CONSUMED:
                return False, f"Approval request '{approval_id}' has already been consumed (single-use)."
            if approval.status != ApprovalStatus.APPROVED:
                return False, f"Approval request '{approval_id}' is not in approved state (current: {approval.status.value})."

            # Floor rule F4, checked again at use time (defence in depth).
            ok, why = channel_may_approve(approval.channel or "unspecified", _channel_risk(approval), approval.capability)
            if not ok:
                return False, why

            # Verify exact action identity
            expected_hash = calculate_action_hash(
                task_id=task_id,
                tool_name=tool_name,
                capability=capability,
                risk_level=risk_level,
                arguments=arguments,
            )
            if approval.action_hash != expected_hash:
                return False, (
                    f"Action binding mismatch for approval '{approval_id}'. "
                    f"Approval was granted for an action with hash {approval.action_hash[:8]}..., "
                    f"but requested action has hash {expected_hash[:8]}..."
                )

            return True, "Approval is valid and authorized."

    def consume_approval(
        self,
        approval_id: str,
        task_id: str,
        tool_name: str,
        capability: str,
        risk_level: Union[RiskLevel, str],
        arguments: Optional[Dict[str, Any]],
    ) -> Tuple[bool, str]:
        """
        Atomically validates and transitions an approved request to CONSUMED.
        Thread-safe under lock to prevent concurrent double-use / race conditions.
        """
        with self._lock:
            if approval_id not in self._approvals:
                return False, f"Approval request '{approval_id}' does not exist."

            approval = self._approvals[approval_id]
            self._check_lazy_expiration(approval)

            if approval.status != ApprovalStatus.APPROVED:
                return False, f"Cannot consume approval '{approval_id}' in state '{approval.status.value}'."

            expected_hash = calculate_action_hash(
                task_id=task_id,
                tool_name=tool_name,
                capability=capability,
                risk_level=risk_level,
                arguments=arguments,
            )
            if approval.action_hash != expected_hash:
                return False, "Action binding mismatch during consumption."

            ok, why = channel_may_approve(approval.channel or "unspecified", _channel_risk(approval), approval.capability)
            if not ok:
                return False, why

            # Atomic consumption
            approval.status = ApprovalStatus.CONSUMED
            approval.consumed_at = time.time()
            return True, "Approval successfully consumed."
