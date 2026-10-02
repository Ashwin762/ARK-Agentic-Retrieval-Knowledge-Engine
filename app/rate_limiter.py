"""
Minimal, dependency-free per-IP rate limiting for ARK's real-cost-bearing
endpoints -- every task/goal submission triggers real LLM planning/
generation calls, and once ARK is reachable by anyone, that's real money
and real compute per request.

Fixed-window counter, in-memory, thread-safe. Good enough for a single-
process deployment; a multi-process/multi-instance deployment would need
a shared store (e.g. Redis) instead -- out of scope here, and worth
revisiting if ARK is ever run with multiple workers/replicas, since each
process would otherwise enforce its own separate limit.

Configurable via env vars so operators can tune it without a code change:
  ARK_RATE_LIMIT_MAX_REQUESTS   (default 10)
  ARK_RATE_LIMIT_WINDOW_SECONDS (default 60)
"""

import os
import threading
import time
from typing import Dict, Tuple

from fastapi import HTTPException, Request, status


def _env_or_default(name: str, default: str) -> str:
    """
    Like os.getenv(name, default), but also falls back to `default` when
    the variable is present and merely BLANK (e.g. `KEY=` in a .env file
    copied from .env.example without filling in a value) -- python-dotenv
    sets that to an empty string, not "unset", so a plain os.getenv
    default would never kick in and int("")/float("") would raise.
    """
    value = os.getenv(name)
    return value if value and value.strip() else default


RATE_LIMIT_MAX_REQUESTS = int(_env_or_default("ARK_RATE_LIMIT_MAX_REQUESTS", "10"))
RATE_LIMIT_WINDOW_SECONDS = float(_env_or_default("ARK_RATE_LIMIT_WINDOW_SECONDS", "60"))

# /route-intent's own ceiling -- deliberately NOT the same env var as
# task submission's: routing is a cheap FAST-tier classification call,
# not a full planning/generation call, so it earns a real, separate,
# higher default rather than either sharing task_submission_limiter's
# budget (which halved real task/chat capacity the moment routing
# started costing a real LLM call -- confirmed live, see the verification
# pass that found this) or being exempt from limiting entirely (still a
# real per-call cost in public mode, which is exactly what a limiter
# exists to bound). Same window default as task submission (60s) --
# reusing RATE_LIMIT_WINDOW_SECONDS, not a third env var, since nothing
# about the two buckets' time windows needs to differ, only their ceilings.
ROUTE_INTENT_RATE_LIMIT_MAX_REQUESTS = int(_env_or_default("ARK_ROUTE_INTENT_RATE_LIMIT_MAX_REQUESTS", "30"))


class FixedWindowRateLimiter:
    """Simple per-key fixed-window request counter, thread-safe."""

    def __init__(self, max_requests: int, window_seconds: float):
        if max_requests <= 0:
            raise ValueError(f"max_requests must be positive, got {max_requests}.")
        if window_seconds <= 0:
            raise ValueError(f"window_seconds must be positive, got {window_seconds}.")
        self.max_requests = max_requests
        self.window_seconds = window_seconds
        self._lock = threading.Lock()
        self._counters: Dict[str, Tuple[int, float]] = {}  # key -> (count, window_start)

    def allow(self, key: str) -> bool:
        """Returns True if this call is within the limit for `key`, False if it should be refused."""
        now = time.monotonic()
        with self._lock:
            count, window_start = self._counters.get(key, (0, now))
            if now - window_start >= self.window_seconds:
                count, window_start = 0, now
            count += 1
            self._counters[key] = (count, window_start)
            return count <= self.max_requests

    def reset(self) -> None:
        """Clears all counters -- for tests."""
        with self._lock:
            self._counters.clear()


# One shared limiter instance for task/goal submission specifically --
# the endpoint that actually costs real LLM tokens per call. Shared
# across api/main.py's chat endpoints and app/agent_communication.py's
# POST /tasks, so a client can't dodge the limit by hitting a different
# submission endpoint.
task_submission_limiter = FixedWindowRateLimiter(RATE_LIMIT_MAX_REQUESTS, RATE_LIMIT_WINDOW_SECONDS)

# Separate instance for POST /route-intent specifically -- a genuinely
# different bucket, not a shared key on task_submission_limiter, so a
# burst of routing decisions can never eat into the budget real task or
# chat submissions need, and vice versa.
route_intent_limiter = FixedWindowRateLimiter(ROUTE_INTENT_RATE_LIMIT_MAX_REQUESTS, RATE_LIMIT_WINDOW_SECONDS)


def _client_key(request: Request) -> str:
    return request.client.host if request.client else "unknown"


def enforce_task_submission_rate_limit(request: Request) -> None:
    """
    FastAPI dependency: raises HTTP 429 if this client's IP has exceeded
    the per-IP task/goal-submission rate limit. Add as a Depends() on
    every endpoint that triggers a real LLM call per request.
    """
    key = _client_key(request)
    if not task_submission_limiter.allow(key):
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=(
                f"Rate limit exceeded: max {RATE_LIMIT_MAX_REQUESTS} requests per "
                f"{RATE_LIMIT_WINDOW_SECONDS:.0f}s per client. Please slow down and try again shortly."
            ),
        )


def enforce_route_intent_rate_limit(request: Request) -> None:
    """
    FastAPI dependency: raises HTTP 429 if this client's IP has exceeded
    the per-IP routing-decision rate limit. Deliberately NOT the same
    limiter/key as enforce_task_submission_rate_limit -- see route_intent_
    limiter's own comment above for why routing needs its own bucket
    rather than sharing or being exempt from one.
    """
    key = _client_key(request)
    if not route_intent_limiter.allow(key):
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=(
                f"Rate limit exceeded: max {ROUTE_INTENT_RATE_LIMIT_MAX_REQUESTS} routing requests per "
                f"{RATE_LIMIT_WINDOW_SECONDS:.0f}s per client. Please slow down and try again shortly."
            ),
        )
