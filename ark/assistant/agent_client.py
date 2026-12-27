"""
Loopback HTTP client for the backend's Agent API -- the same endpoints the
web UI calls (frontend/src/services/api.ts). The assistant reaches the
Agent Runtime only through these; it has no other path to a tool.
"""

import time
from typing import Any, Dict, Optional

import requests

DEFAULT_TIMEOUT = 120  # a task submit runs the plan synchronously, LLM calls included


class AgentClient:
    def __init__(self, base_url: str, token: Optional[str] = None, timeout: float = DEFAULT_TIMEOUT, session=None):
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self._session = session or requests.Session()
        self._headers = {"X-ARK-Agent-Token": token} if token else {}

    def _get(self, path: str) -> Dict[str, Any]:
        r = self._session.get(f"{self.base_url}{path}", headers=self._headers, timeout=self.timeout)
        r.raise_for_status()
        return r.json()

    def _post(self, path: str, body: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        r = self._session.post(f"{self.base_url}{path}", json=body or {}, headers=self._headers, timeout=self.timeout)
        r.raise_for_status()
        return r.json()

    def health(self) -> bool:
        try:
            r = self._session.get(f"{self.base_url}/health", timeout=5)
            return r.ok
        except requests.RequestException:
            return False

    def models_status(self) -> Dict[str, Any]:
        """Backend RAG model warm-up. Raises if the backend isn't up."""
        r = self._session.get(f"{self.base_url}/api/v1/status/models", timeout=2)
        r.raise_for_status()
        return r.json()

    def wait_until_healthy(self, timeout: float, interval: float = 0.5) -> bool:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self.health():
                return True
            time.sleep(interval)
        return False

    def route_intent(self, message: str) -> str:
        return self._post("/api/v1/agent/route-intent", {"message": message, "has_attachment": False})["route"]

    def submit_task(self, goal: str, response_style: Optional[str] = None) -> Dict[str, Any]:
        # R3: request metadata -- where it came from (the activity log and a
        # rewind's reversals record it). Not planning context.
        body: Dict[str, Any] = {"goal": goal, "context": {"origin": "voice"}}
        if response_style:
            body["response_style"] = response_style
        return self._post("/api/v1/agent/tasks", body)

    def get_task(self, task_id: str) -> Dict[str, Any]:
        return self._get(f"/api/v1/agent/tasks/{task_id}")

    def get_approval(self, approval_id: str) -> Dict[str, Any]:
        return self._get(f"/api/v1/agent/approvals/{approval_id}")

    def approve(self, approval_id: str, reason: str) -> Dict[str, Any]:
        return self._post(f"/api/v1/agent/approvals/{approval_id}/approve", {"reason": reason})

    def approve_via(self, approval_id: str, reason: str, channel: str) -> Dict[str, Any]:
        """Approve, saying how. "click" (the overlay card's Approve button)
        carries the click proof; "voice" (a spoken yes) never does, and the
        backend refuses it for HIGH/CRITICAL (floor rule F4)."""
        body: Dict[str, Any] = {"reason": reason, "channel": "voice"}
        if channel == "click":
            from app import click_proof
            body = {"reason": reason, "channel": "click", "click_proof": click_proof.proof_for(approval_id)}
        return self._post(f"/api/v1/agent/approvals/{approval_id}/approve", body)

    def approve_selection(self, approval_id: str, selected, digest: str, reason: str) -> Dict[str, Any]:
        """B1: approve only the ticked steps of a plan card. Always a click
        on the overlay card (with its click proof); never voice."""
        from app import click_proof
        body = {"selected": list(selected), "digest": digest, "reason": reason, "channel": "click",
                "click_proof": click_proof.proof_for(approval_id)}
        return self._post(f"/api/v1/agent/approvals/{approval_id}/approve-selection", body)

    def another_way(self, approval_id: str) -> Dict[str, Any]:
        """B4: "Show me another way" on a folder-organising card (approves nothing)."""
        return self._post(f"/api/v1/agent/approvals/{approval_id}/another-way", {"channel": "click"})

    def choose_branch(self, approval_id: str, branch: str, digest: str, selected, reason: str) -> Dict[str, Any]:
        """B4: pick one way of a branch card. Always a click on the overlay
        card (with its click proof); never voice."""
        from app import click_proof
        body = {"branch": branch, "digest": digest, "selected": list(selected) if selected else None,
                "reason": reason, "channel": "click", "click_proof": click_proof.proof_for(approval_id)}
        return self._post(f"/api/v1/agent/approvals/{approval_id}/choose-branch", body)

    def deny(self, approval_id: str, reason: str) -> Dict[str, Any]:
        return self._post(f"/api/v1/agent/approvals/{approval_id}/deny", {"reason": reason})

    def resume_task(self, task_id: str, approval_id: str, response_style: Optional[str] = None) -> Dict[str, Any]:
        body: Dict[str, Any] = {"approval_id": approval_id}
        if response_style:
            body["response_style"] = response_style
        return self._post(f"/api/v1/agent/tasks/{task_id}/resume", body)

    def cancel_task(self, task_id: str, reason: str) -> Dict[str, Any]:
        return self._post(f"/api/v1/agent/tasks/{task_id}/cancel", {"reason": reason})

    def chat(self, message: str, response_style: Optional[str] = None) -> Dict[str, Any]:
        body: Dict[str, Any] = {"message": message}
        if response_style:
            body["response_style"] = response_style
        return self._post("/api/v1/chat", body)

    def claim_alert_owner(self) -> Dict[str, Any]:
        return self._post("/api/v1/agent/reminders/owner", {"owner": "assistant"})

    def release_alert_owner(self) -> Dict[str, Any]:
        r = self._session.delete(f"{self.base_url}/api/v1/agent/reminders/owner", params={"owner": "assistant"},
                                 headers=self._headers, timeout=5)
        r.raise_for_status()
        return r.json()

    def rewind_active(self) -> bool:
        try:
            return bool(self._get("/api/v1/agent/rewind/status").get("active"))
        except Exception:
            return False

    def take_notifications(self) -> list:
        return self._post("/api/v1/agent/notifications/take").get("notifications", [])

    def due_reminders(self) -> list:
        return self._get("/api/v1/agent/reminders/due")

    def acknowledge_reminder(self, reminder_id: str) -> Dict[str, Any]:
        return self._post(f"/api/v1/agent/reminders/{reminder_id}/acknowledge")
