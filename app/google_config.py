"""
Central, read-only config for Phase 4's Google Calendar + Gmail
integration -- every new env-var knob this phase introduces lives here,
in one place, mirroring the existing *_config.py read-only-loader
convention (watched_dirs_config.py, launchable_apps_config.py,
voice_config.py, ...): no write function exists here or anywhere else;
a human sets these as real environment variables or drops the OAuth
client JSON file at the configured path.

STRUCTURALLY READ-ONLY, by construction, not merely by convention:
GOOGLE_SCOPES below is the ONE place OAuth scopes are ever requested
(app.google_oauth imports this list verbatim, never constructs a scope
string itself) -- see tests/test_google_structural_read_only.py's
AST-based proof that no write/send/modify/delete/insert/trash/compose
method name or write-scope string appears anywhere in this phase's
modules.

ARK_ALLOW_GOOGLE gates the ENTIRE feature, same opt-in posture as
ARK_ALLOW_CLIPBOARD_READ/ARK_ALLOW_SCREEN_READ/ARK_ALLOW_FULL_DISK_
ACCESS elsewhere in this codebase: with it unset, the three tools this
phase adds (calendar_today, calendar_upcoming, gmail_unread_summary)
are never registered at all (see app.tool_registry.register_default_
tools()) -- not merely denied by the Permission Engine, structurally
absent from the agent's callable surface.
"""

import os

_TRUE_VALUES = {"1", "true", "yes"}


def _is_truthy(value: str) -> bool:
    return (value or "").strip().lower() in _TRUE_VALUES


# Off by default. Nothing in this phase does anything -- no tool
# registration, no OAuth client, no API call -- unless this is set.
GOOGLE_ALLOWED = _is_truthy(os.getenv("ARK_ALLOW_GOOGLE", ""))

# Read-only scopes ONLY. This exact list is asserted against directly in
# tests/test_google_structural_read_only.py -- changing it to include
# anything other than these two strings is treated as a test failure,
# not just a code-review concern.
GOOGLE_SCOPES = [
    "https://www.googleapis.com/auth/calendar.readonly",
    "https://www.googleapis.com/auth/gmail.readonly",
]

# Where the OAuth "installed app" client secrets JSON (downloaded once,
# by hand, from Google Cloud Console) lives on disk. Never shipped in
# this repo, never auto-created -- connect() fails with a clear message
# if nothing exists here yet. Overridable so a non-Windows/non-default
# layout can still point at a real file.
GOOGLE_CLIENT_SECRETS_PATH = os.path.expandvars(
    os.getenv("GOOGLE_CLIENT_SECRETS_PATH") or os.path.join("%USERPROFILE%", ".ark", "google_client.json")
)

# keyring service/account key -- identifies ARK's own entry in the OS
# credential store, never a filename, never on disk.
KEYRING_SERVICE_NAME = "ark_google_oauth"
KEYRING_REFRESH_TOKEN_KEY = "refresh_token"

# Gmail: how many unread messages a gmail_unread_summary call fetches
# when the planner/fast-path doesn't specify its own max_results.
DEFAULT_GMAIL_MAX_RESULTS = 10

# Calendar: how many days ahead calendar_upcoming looks when the
# planner/fast-path doesn't specify its own `days`.
DEFAULT_CALENDAR_UPCOMING_DAYS = 7
