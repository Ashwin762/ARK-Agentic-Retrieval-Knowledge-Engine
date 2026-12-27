"""
Hard, independent pre-check for ARK's open_url tool -- Phase 2 "daily
skills" (see docs/SIRI_ROADMAP.md). Runs BEFORE the Permission Engine
ever evaluates a request (ExecutionBoundary's pre_permission_check
step), the same "independent hard gate ahead of approval" pattern
app.path_safety.py and app.desktop_launch_safety.py already use for
their own capabilities -- a forged or replayed approval can never
reach a denied URL, because no approval lookup happens until after
this check has already passed.

CORRECTION from docs/SIRI_ROADMAP.md's original Phase 2 design note,
made per this task's own "if you disagree, use the stricter option"
instruction: the roadmap's risk table said "http://`/`https://` only";
this module is HTTPS-ONLY. Plain http:// is refused too, not just
file:///javascript:/custom schemes -- a plaintext connection has no
transport security at all (trivially interceptable/rewritable on a
hostile network), and a domain denylist is only meaningful once the
connection itself is at least confidential and tamper-evident. Every
real, mainstream site ARK would ever be asked to open already serves
HTTPS, so this costs no real capability.
"""

from urllib.parse import urlparse

# Denied regardless of scheme: loopback/private/link-local ranges and
# well-known internal-only hostnames. Not an attempt to enumerate every
# malicious domain (that's not a bounded, auditable list) -- this is a
# structural SSRF/local-service-access guard, the same category of
# defense-in-depth as app.path_safety.py's own fixed root list, not a
# content-moderation denylist.
_DENIED_HOSTNAMES = {
    "localhost", "127.0.0.1", "0.0.0.0", "::1",
    "169.254.169.254",  # cloud instance-metadata endpoint (AWS/GCP/Azure convention)
}
_DENIED_HOST_PREFIXES = (
    "127.", "10.", "192.168.",
    "169.254.",
)


def _is_private_172_range(hostname: str) -> bool:
    """172.16.0.0/12 is private but not a simple string-prefix match (172.16-172.31 only)."""
    parts = hostname.split(".")
    if len(parts) != 4 or parts[0] != "172":
        return False
    try:
        second_octet = int(parts[1])
    except ValueError:
        return False
    return 16 <= second_octet <= 31


def is_url_hard_denied(url: str) -> tuple:
    """
    Returns (True, reason) if `url` must never be opened regardless of
    allowlist/approval configuration, else (False, ""). Never raises --
    an unparseable URL fails CLOSED (treated as denied), matching
    app.path_safety's own posture.
    """
    if not isinstance(url, str) or not url.strip():
        return True, "URL is empty or not a string."

    try:
        parsed = urlparse(url.strip())
    except Exception as e:
        return True, f"Could not parse '{url}': {type(e).__name__}: {e}"

    scheme = (parsed.scheme or "").lower()
    if scheme != "https":
        return True, (
            f"'{url}' uses scheme '{scheme or '(none)'}', not 'https' -- ARK will only ever "
            "open https:// URLs, regardless of approval."
        )

    hostname = (parsed.hostname or "").lower()
    if not hostname:
        return True, f"'{url}' has no resolvable hostname."

    if hostname in _DENIED_HOSTNAMES:
        return True, f"'{hostname}' is a hard-denied local/internal hostname."
    if hostname.startswith(_DENIED_HOST_PREFIXES):
        return True, f"'{hostname}' resolves into a private/loopback IP range."
    if _is_private_172_range(hostname):
        return True, f"'{hostname}' resolves into the private 172.16.0.0/12 IP range."

    return False, ""
