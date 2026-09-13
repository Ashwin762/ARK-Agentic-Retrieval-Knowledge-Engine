"""
Tests for ARK Approval Manager — Phase 0.8.

Verifies:
  1. Action canonicalization and deterministic SHA-256 action hash calculation.
  2. Cryptographic binding to the full 5-tuple action identity.
  3. ApprovalRequest lifecycle transitions (PENDING, APPROVED, DENIED, EXPIRED, CANCELLED, CONSUMED).
  4. Lazy on-access TTL expiration (zero background loops).
  5. Separation of read-only validation from atomic consumption.
  6. Atomic single-use consumption and replay protection.
  7. Thread-safe lock protection against double-use races.
  8. Bounded in-memory storage and eviction.
"""

import concurrent.futures
import time
import pytest

from app.approval_manager import (
    ApprovalManager,
    ApprovalRequest,
    ApprovalStatus,
    ApprovalError,
    ApprovalNotFoundError,
    ApprovalStateError,
    ActionBindingError,
    canonicalize_action_payload,
    calculate_action_hash,
)
from app.tool_registry import RiskLevel


# =============================================================================
# 1. Action Canonicalization & Hashing Tests
# =============================================================================

def test_canonicalize_action_payload_ordering():
    """Verify that argument dictionary key ordering does not change canonical JSON output."""
    args1 = {"b": 2, "a": 1, "nested": {"z": 10, "y": 20}}
    args2 = {"a": 1, "nested": {"y": 20, "z": 10}, "b": 2}

    canon1 = canonicalize_action_payload("task_1", "fs_write", "filesystem_write", RiskLevel.HIGH, args1)
    canon2 = canonicalize_action_payload("task_1", "fs_write", "filesystem_write", "high", args2)

    assert canon1 == canon2
    assert "filesystem_write" in canon1
    assert "fs_write" in canon1
    assert "task_1" in canon1


def test_calculate_action_hash_deterministic():
    """Verify SHA-256 hash is deterministic and tamper-evident."""
    args = {"path": "/tmp/test.txt", "content": "hello"}
    hash1 = calculate_action_hash("task_1", "fs_write", "filesystem_write", RiskLevel.HIGH, args)
    hash2 = calculate_action_hash("task_1", "fs_write", "filesystem_write", RiskLevel.HIGH, args)

    assert hash1 == hash2
    assert len(hash1) == 64  # SHA-256 hex length

    # Tampering any field produces a different hash
    assert hash1 != calculate_action_hash("task_2", "fs_write", "filesystem_write", RiskLevel.HIGH, args)
    assert hash1 != calculate_action_hash("task_1", "fs_read", "filesystem_write", RiskLevel.HIGH, args)
    assert hash1 != calculate_action_hash("task_1", "fs_write", "filesystem_read", RiskLevel.HIGH, args)
    assert hash1 != calculate_action_hash("task_1", "fs_write", "filesystem_write", RiskLevel.MEDIUM, args)
    assert hash1 != calculate_action_hash("task_1", "fs_write", "filesystem_write", RiskLevel.HIGH, {"path": "/tmp/other.txt"})


# =============================================================================
# 2. Approval Request Lifecycle Tests
# =============================================================================

def test_approval_manager_create_and_get():
    """Verify creation and retrieval of pending approval request."""
    mgr = ApprovalManager()
    req = mgr.create_request(
        task_id="task_100",
        tool_name="delete_file",
        capability="filesystem_delete",
        risk_level=RiskLevel.CRITICAL,
        arguments={"path": "/important/data.db"},
        reason="Action requires file deletion",
        ttl_seconds=60.0,
    )

    assert req.approval_id.startswith("appr_")
    assert req.task_id == "task_100"
    assert req.tool_name == "delete_file"
    assert req.capability == "filesystem_delete"
    assert req.risk_level == "critical"
    assert req.status == ApprovalStatus.PENDING
    assert req.is_pending is True
    assert req.is_resolved is False

    retrieved = mgr.get_request(req.approval_id)
    assert retrieved.approval_id == req.approval_id
    assert retrieved.action_hash == req.action_hash


def test_approval_manager_get_not_found():
    """Verify ApprovalNotFoundError when querying nonexistent approval."""
    mgr = ApprovalManager()
    with pytest.raises(ApprovalNotFoundError):
        mgr.get_request("appr_nonexistent")


def test_approval_manager_approve_flow():
    """Verify granting approval transitions state to APPROVED."""
    mgr = ApprovalManager()
    req = mgr.create_request(
        task_id="task_1",
        tool_name="cmd_run",
        capability="system_execute",
        risk_level=RiskLevel.HIGH,
        arguments={"cmd": "ls"},
        reason="Need directory listing",
    )

    approved = mgr.approve(req.approval_id, reason="User authorized directory check")
    assert approved.status == ApprovalStatus.APPROVED
    assert approved.is_pending is False
    assert approved.is_resolved is True
    assert approved.resolution_reason == "User authorized directory check"
    assert approved.resolved_at is not None

    # Cannot re-approve an already approved request
    with pytest.raises(ApprovalStateError):
        mgr.approve(req.approval_id)


def test_approval_manager_deny_flow():
    """Verify denying approval transitions state to DENIED."""
    mgr = ApprovalManager()
    req = mgr.create_request(
        task_id="task_1",
        tool_name="reboot",
        capability="system_admin",
        risk_level=RiskLevel.CRITICAL,
        arguments={},
        reason="Need reboot",
    )

    denied = mgr.deny(req.approval_id, reason="Admin denied reboot")
    assert denied.status == ApprovalStatus.DENIED
    assert denied.is_pending is False
    assert denied.is_resolved is True
    assert denied.resolution_reason == "Admin denied reboot"

    # Cannot approve a denied request
    with pytest.raises(ApprovalStateError):
        mgr.approve(req.approval_id)


def test_approval_manager_cancel_flow():
    """Verify cancelling approval transitions state to CANCELLED."""
    mgr = ApprovalManager()
    req = mgr.create_request(
        task_id="task_1",
        tool_name="format_disk",
        capability="system_admin",
        risk_level=RiskLevel.CRITICAL,
        arguments={},
        reason="Need disk format",
    )

    cancelled = mgr.cancel(req.approval_id, reason="Task cancelled")
    assert cancelled.status == ApprovalStatus.CANCELLED
    assert cancelled.is_pending is False


def test_approval_manager_list_filtering():
    """Verify listing approval requests with status and task_id filters."""
    mgr = ApprovalManager()
    r1 = mgr.create_request("t1", "tool_a", "cap_a", "low", {}, "r1")
    r2 = mgr.create_request("t1", "tool_b", "cap_b", "high", {}, "r2")
    r3 = mgr.create_request("t2", "tool_c", "cap_c", "medium", {}, "r3")

    mgr.approve(r1.approval_id)
    mgr.deny(r2.approval_id)

    pending = mgr.list_requests(status="pending")
    assert len(pending) == 1
    assert pending[0].approval_id == r3.approval_id

    t1_all = mgr.list_requests(task_id="t1")
    assert len(t1_all) == 2

    approved = mgr.list_requests(status=ApprovalStatus.APPROVED)
    assert len(approved) == 1
    assert approved[0].approval_id == r1.approval_id


# =============================================================================
# 3. Lazy Expiration Tests
# =============================================================================

def test_approval_lazy_expiration():
    """Verify that requests expire on access once TTL elapses."""
    mgr = ApprovalManager()
    # Create request with very short TTL (0.01 seconds)
    req = mgr.create_request(
        task_id="t1",
        tool_name="tool_a",
        capability="cap_a",
        risk_level="low",
        arguments={},
        reason="test",
        ttl_seconds=0.01,
    )

    time.sleep(0.02)

    # Accessing via get_request triggers lazy expiration
    accessed = mgr.get_request(req.approval_id)
    assert accessed.status == ApprovalStatus.EXPIRED

    # Cannot approve expired request
    with pytest.raises(ApprovalStateError):
        mgr.approve(req.approval_id)


# =============================================================================
# 4. Validation vs Atomic Consumption Tests
# =============================================================================

def test_validate_approval_read_only():
    """Verify read-only validation does not consume or alter approval state."""
    mgr = ApprovalManager()
    args = {"filename": "output.txt"}
    req = mgr.create_request(
        task_id="task_val",
        tool_name="write_file",
        capability="fs_write",
        risk_level=RiskLevel.HIGH,
        arguments=args,
        reason="Write output",
    )

    # Initially pending -> invalid
    valid, msg = mgr.validate_approval(
        req.approval_id, "task_val", "write_file", "fs_write", RiskLevel.HIGH, args
    )
    assert valid is False

    # Approve
    mgr.approve(req.approval_id)

    # Valid with correct 5-tuple
    valid, msg = mgr.validate_approval(
        req.approval_id, "task_val", "write_file", "fs_write", RiskLevel.HIGH, args
    )
    assert valid is True
    assert "authorized" in msg.lower()

    # Still in APPROVED state (not consumed)
    check = mgr.get_request(req.approval_id)
    assert check.status == ApprovalStatus.APPROVED

    # Invalid if arguments differ
    valid, msg = mgr.validate_approval(
        req.approval_id, "task_val", "write_file", "fs_write", RiskLevel.HIGH, {"filename": "other.txt"}
    )
    assert valid is False
    assert "mismatch" in msg.lower()


def test_consume_approval_atomic_and_replay_protection():
    """Verify consume transitions to CONSUMED and prevents double use."""
    mgr = ApprovalManager()
    args = {"target": "production"}
    req = mgr.create_request(
        task_id="task_prod",
        tool_name="deploy",
        capability="deploy_service",
        risk_level=RiskLevel.CRITICAL,
        arguments=args,
        reason="Deploy to prod",
    )
    mgr.approve(req.approval_id)

    # First consumption succeeds
    success, msg = mgr.consume_approval(
        req.approval_id, "task_prod", "deploy", "deploy_service", RiskLevel.CRITICAL, args
    )
    assert success is True

    # State is now CONSUMED
    consumed_req = mgr.get_request(req.approval_id)
    assert consumed_req.status == ApprovalStatus.CONSUMED
    assert consumed_req.consumed_at is not None

    # Replay attempt (second consumption) FAILS
    success2, msg2 = mgr.consume_approval(
        req.approval_id, "task_prod", "deploy", "deploy_service", RiskLevel.CRITICAL, args
    )
    assert success2 is False
    assert "state 'consumed'" in msg2.lower()

    # Re-validation also fails
    valid, v_msg = mgr.validate_approval(
        req.approval_id, "task_prod", "deploy", "deploy_service", RiskLevel.CRITICAL, args
    )
    assert valid is False
    assert "already been consumed" in v_msg.lower()


def test_concurrent_consumption_thread_safety():
    """Verify thread-safe lock prevents race conditions on consumption."""
    mgr = ApprovalManager()
    args = {"val": 42}
    req = mgr.create_request(
        task_id="task_race",
        tool_name="race_tool",
        capability="cap_race",
        risk_level=RiskLevel.HIGH,
        arguments=args,
        reason="Race test",
    )
    mgr.approve(req.approval_id)

    results = []

    def attempt_consume():
        return mgr.consume_approval(
            req.approval_id, "task_race", "race_tool", "cap_race", RiskLevel.HIGH, args
        )

    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as executor:
        futures = [executor.submit(attempt_consume) for _ in range(8)]
        for f in concurrent.futures.as_completed(futures):
            results.append(f.result())

    # Exactly one thread should succeed
    successes = [r for r in results if r[0] is True]
    failures = [r for r in results if r[0] is False]

    assert len(successes) == 1
    assert len(failures) == 7


# =============================================================================
# 5. Bounded Storage & Eviction Tests
# =============================================================================

def test_bounded_storage_eviction():
    """Verify oldest resolved approval requests are evicted when capacity is reached."""
    mgr = ApprovalManager(max_stored_requests=10)

    # Create 10 requests
    reqs = []
    for i in range(10):
        r = mgr.create_request(f"t{i}", f"tool_{i}", "cap", "low", {}, f"r{i}")
        reqs.append(r)

    # Resolve first 2 requests
    mgr.approve(reqs[0].approval_id)
    mgr.deny(reqs[1].approval_id)

    # Add 11th request -> should evict reqs[0] (oldest resolved)
    r11 = mgr.create_request("t11", "tool_11", "cap", "low", {}, "r11")

    with pytest.raises(ApprovalNotFoundError):
        mgr.get_request(reqs[0].approval_id)

    # reqs[1] should still exist
    assert mgr.get_request(reqs[1].approval_id).approval_id == reqs[1].approval_id
    # r11 should exist
    assert mgr.get_request(r11.approval_id).approval_id == r11.approval_id
