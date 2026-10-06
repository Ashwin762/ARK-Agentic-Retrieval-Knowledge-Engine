"""
Non-configurable safety floor for Phase 5 browser automation, checked at
EVERY hop of EVERY navigation (the initial request, every redirect hop --
HTTP 3xx and JS/meta alike -- and the final landed URL), never only once.

Three independent checks, all must pass:
  1. Scheme ALLOWLIST (http/https only) -- simpler and safer than
     enumerating a denylist of dangerous schemes (file:, data:, blob:,
     about:, chrome:, javascript:, ...): anything not explicitly http/https
     is refused, so an exotic scheme nobody thought to denylist still
     fails closed instead of silently passing.
  2. SSRF IP denylist (loopback, 169.254.0.0/16 link-local, RFC-1918
     private) -- checked against the ACTUAL CONNECTED IP (via Playwright's
     response.server_addr(), confirmed live to work at both the pre-flight
     resolver and the live route() layer -- see app.browser_automation),
     NOT a separately-resolved hostname lookup. This is deliberately a
     hard floor independent of the domain allowlist: a human allowlisting
     "example.com" by name must not be enough to reach it if a hop (a
     redirect, DNS rebinding, or a compromised/CDN-fronted origin) actually
     connects to an internal address.
  3. Domain allowlist (config/browser_allowed_domains.json via
     app.browser_allowed_domains_config) -- mandatory and default-deny. An
     empty allowlist means every navigation is refused; there is no
     "open browsing" mode.

All three functions never raise for a malformed/unresolvable input -- they
fail CLOSED (return denied=True) the same way app.desktop_input_safety and
app.path_safety do.
"""

import ipaddress


# Anything not in this set is refused, regardless of denylists -- see the
# module docstring for why an allowlist is the safer shape here.
ALLOWED_SCHEMES = {"http", "https"}


def is_scheme_denied(scheme: str) -> tuple:
    """
    Returns (True, reason) if `scheme` (e.g. "http", "file", "javascript")
    is not in ALLOWED_SCHEMES; else (False, ""). Case-insensitive. A
    blank/non-string scheme fails closed (denied).
    """
    if not isinstance(scheme, str) or not scheme.strip():
        return True, "Could not determine the URL scheme -- refusing (fail closed)."
    s = scheme.strip().lower()
    if s not in ALLOWED_SCHEMES:
        return True, (
            f"Scheme '{s}' is not in the allowed set {sorted(ALLOWED_SCHEMES)} for browser "
            f"navigation -- refused regardless of the domain allowlist."
        )
    return False, ""


def is_ip_ssrf_denied(ip: str) -> tuple:
    """
    Returns (True, reason) if `ip` is loopback, link-local
    (169.254.0.0/16, and IPv6 equivalents), or RFC-1918 private; else
    (False, ""). An unparsable/blank IP fails closed (denied) -- the same
    "blank/unresolvable fails closed" posture as
    app.desktop_input_safety.is_input_target_hard_denied for a blank
    process image.
    """
    if not isinstance(ip, str) or not ip.strip():
        return True, "Could not determine the connected IP address -- refusing (fail closed)."
    try:
        addr = ipaddress.ip_address(ip.strip())
    except ValueError:
        return True, f"'{ip}' is not a valid IP address -- refusing (fail closed)."

    if addr.is_loopback:
        return True, f"'{ip}' is a loopback address -- hard-denied for browser navigation regardless of allowlist."
    if addr.is_link_local:
        return True, f"'{ip}' is a link-local address (169.254.0.0/16 or IPv6 equivalent) -- hard-denied regardless of allowlist."
    if addr.is_private:
        return True, f"'{ip}' is a private (RFC-1918 or IPv6 ULA) address -- hard-denied regardless of allowlist."
    return False, ""


def is_host_domain_denied(host: str, port) -> tuple:
    """
    Returns (False, "") if `host` (optionally with `port`) matches an
    entry in config/browser_allowed_domains.json; else (True, reason).
    Empty allowlist -> always denied (default-deny, no exceptions). Same
    DENIED-is-True polarity as is_scheme_denied / is_ip_ssrf_denied above
    -- deliberately consistent across all three checks so a caller can
    never accidentally invert one of them.

    Matching rules (see app.browser_allowed_domains_config for the
    rationale): an allowlist entry containing ':' requires an EXACT
    "host:port" match; an entry with no ':' matches `host` by registrable-
    domain suffix (so "example.com" also allows "www.example.com"),
    independent of port.
    """
    from app.browser_allowed_domains_config import load_browser_allowed_domains

    allowed = load_browser_allowed_domains()
    if not allowed:
        return True, "No domains are allowed for browser navigation. Add one to config/browser_allowed_domains.json."

    if not isinstance(host, str) or not host.strip():
        return True, "Could not determine the target host -- refusing (fail closed)."
    h = host.strip().lower()
    host_port = f"{h}:{port}" if port else h

    for entry in allowed:
        if ":" in entry:
            if host_port == entry:
                return False, ""
        else:
            if h == entry or h.endswith("." + entry):
                return False, ""

    return True, f"'{host_port}' is not in the browser domain allowlist (config/browser_allowed_domains.json)."
