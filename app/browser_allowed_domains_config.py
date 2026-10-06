"""
Read-only loader for ARK's browser-navigation domain allowlist
(config/browser_allowed_domains.json) -- Phase 5's mandatory, default-deny
session allowlist. Empty by default: with no entries, app.browser_safety
refuses EVERY browser_navigate call, with no "open browsing" mode.

Entry format: each string is either
  - a bare domain, e.g. "example.com" -- matches that host AND any
    subdomain of it ("www.example.com"), on ANY port; or
  - a "host:port" pair, e.g. "127.0.0.1:8771" -- matches that EXACT host
    and port only, no subdomain logic (used for pinning a specific local/
    dev service rather than opening every port on a shared loopback IP).

By design this module contains NO write/save function, and no write
function to this config exists anywhere else in the codebase either --
same "no agent-reachable writer" principle as input_target_apps_config.py,
launchable_apps_config.py, and watched_dirs_config.py. Only a human
editing config/browser_allowed_domains.json directly can change which
domains ARK's browser may navigate to.

This allowlist is NOT the only gate: app.browser_safety also enforces a
hard-coded, non-configurable SSRF IP denylist (loopback, 169.254.0.0/16,
RFC-1918) against the ACTUAL CONNECTED IP of every hop -- refused even if
a human allowlists a domain name that later resolves (or redirects) to
one of those addresses.
"""

import json
import os

CONFIG_PATH = os.path.abspath("./config/browser_allowed_domains.json")


def load_browser_allowed_domains() -> list:
    """
    Loads config/browser_allowed_domains.json and returns a list of
    lowercase, stripped domain / "host:port" strings.

    A missing file, malformed JSON, or a missing/malformed
    'allowed_domains' list all degrade to an empty list (nothing
    allowed) rather than raising -- the safe failure direction for a
    default-deny allowlist.
    """
    if not os.path.exists(CONFIG_PATH):
        return []

    try:
        with open(CONFIG_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, json.JSONDecodeError) as e:
        print(f"[browser_allowed_domains_config] Failed to read '{CONFIG_PATH}', treating as no allowed domains: {e}")
        return []

    entries = data.get("allowed_domains") if isinstance(data, dict) else None
    if not isinstance(entries, list):
        print(f"[browser_allowed_domains_config] '{CONFIG_PATH}' has no valid 'allowed_domains' list, ignoring.")
        return []

    valid = []
    for entry in entries:
        if not isinstance(entry, str) or not entry.strip():
            print(f"[browser_allowed_domains_config] Skipping malformed allowed-domain entry: {entry!r}")
            continue
        valid.append(entry.strip().lower())

    return valid
