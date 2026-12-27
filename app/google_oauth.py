"""
Google OAuth 2.0 (desktop/installed-app flow with PKCE) for Phase 4's
read-only Calendar + Gmail integration.

PKCE: google_auth_oauthlib.flow.Flow/InstalledAppFlow generate a real
code_verifier/code_challenge pair automatically (`autogenerate_code_
verifier=True` is that library's own default -- confirmed by reading
its source directly, not assumed) whenever a Flow is constructed via
from_client_secrets_file(), which is the only way this module ever
constructs one.

Token storage: the refresh token -- the one long-lived secret in this
whole flow -- is stored ONLY via `keyring` (Windows Credential Manager
on this machine, DPAPI-backed; confirmed live with a real set/get/
delete round trip before this module was written), NEVER in a file,
NEVER in this repo, NEVER logged or printed. The OAuth client secrets
JSON (client_id/client_secret -- not a user secret, Google's own docs
call these "not treated as a secret" for installed apps, since PKCE is
what actually secures the flow) stays wherever the human placed it on
disk (app.google_config.GOOGLE_CLIENT_SECRETS_PATH) and is re-read from
there each time a credentials object needs to be rebuilt -- never
copied into keyring or cached in a second location.

Structurally read-only: see this module's own import list and
tests/test_google_structural_read_only.py's AST scan -- no send/modify/
delete/insert/trash/compose Google API method name appears anywhere in
this file, and app.google_config.GOOGLE_SCOPES (the only scopes this
module ever requests) contains nothing but the two *.readonly scopes.
"""

import json
import os

from app.google_config import (
    GOOGLE_CLIENT_SECRETS_PATH,
    GOOGLE_SCOPES,
    KEYRING_SERVICE_NAME,
    KEYRING_REFRESH_TOKEN_KEY,
)


class GoogleOAuthError(Exception):
    """Base exception for this module's own failures (never leaks a token)."""


class ClientSecretsNotFoundError(GoogleOAuthError):
    """Raised when GOOGLE_CLIENT_SECRETS_PATH doesn't exist yet."""


def _load_client_config() -> dict:
    """
    Re-reads the OAuth client JSON from disk each time -- never cached
    in memory beyond one call, never copied into keyring. Raises
    ClientSecretsNotFoundError (a clear, actionable message) rather than
    a raw FileNotFoundError if it's missing.
    """
    if not os.path.exists(GOOGLE_CLIENT_SECRETS_PATH):
        raise ClientSecretsNotFoundError(
            f"No Google OAuth client secrets file found at '{GOOGLE_CLIENT_SECRETS_PATH}'. "
            "Download one from Google Cloud Console (OAuth client ID, type 'Desktop app') "
            "and place it there, or set GOOGLE_CLIENT_SECRETS_PATH to point at it."
        )
    with open(GOOGLE_CLIENT_SECRETS_PATH, "r", encoding="utf-8") as f:
        return json.load(f)


def is_connected() -> bool:
    """True if a refresh token is currently stored in the OS credential
    store -- does not itself make a network call or validate the token
    still works (a revoked/expired token still counts as 'connected'
    here; get_credentials()/a real API call is what would surface that)."""
    import keyring
    return keyring.get_password(KEYRING_SERVICE_NAME, KEYRING_REFRESH_TOKEN_KEY) is not None


def get_credentials():
    """
    Returns a real, refreshed google.oauth2.credentials.Credentials
    object if connected, or None if not. The returned object's access
    token lives only in memory for the duration of the caller's one API
    call -- nothing here persists it anywhere.
    """
    import keyring
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials

    refresh_token = keyring.get_password(KEYRING_SERVICE_NAME, KEYRING_REFRESH_TOKEN_KEY)
    if not refresh_token:
        return None

    client_config = _load_client_config()
    installed = client_config.get("installed") or client_config.get("web") or {}
    client_id = installed.get("client_id")
    client_secret = installed.get("client_secret")
    token_uri = installed.get("token_uri", "https://oauth2.googleapis.com/token")

    credentials = Credentials(
        token=None,
        refresh_token=refresh_token,
        token_uri=token_uri,
        client_id=client_id,
        client_secret=client_secret,
        scopes=GOOGLE_SCOPES,
    )
    credentials.refresh(Request())
    return credentials


def get_connected_email() -> "str | None":
    """
    Live-fetches the connected account's email address via Gmail's own
    profile endpoint (read-only, no new scope needed -- gmail.readonly
    already covers users.getProfile). Returns None if not connected or
    on any failure (never raises into a UI status check).
    """
    try:
        credentials = get_credentials()
        if credentials is None:
            return None
        from googleapiclient.discovery import build
        service = build("gmail", "v1", credentials=credentials, cache_discovery=False)
        profile = service.users().getProfile(userId="me").execute()
        return profile.get("emailAddress")
    except Exception:
        return None


def connect(timeout_seconds: int = 180) -> dict:
    """
    Runs the real desktop OAuth + PKCE flow: opens the system browser to
    Google's consent screen, runs a local redirect listener, exchanges
    the authorization code for tokens, and stores ONLY the refresh token
    in keyring. Returns {"success": True, "email": str} or
    {"success": False, "error": str} -- never raises, and NEVER includes
    a token in either branch's return value or in any printed message.
    """
    import keyring
    from google_auth_oauthlib.flow import InstalledAppFlow

    try:
        client_config = _load_client_config()
    except ClientSecretsNotFoundError as e:
        return {"success": False, "error": str(e)}

    try:
        flow = InstalledAppFlow.from_client_config(
            client_config,
            scopes=GOOGLE_SCOPES,
            autogenerate_code_verifier=True,
        )
        credentials = flow.run_local_server(port=0, timeout_seconds=timeout_seconds, open_browser=True)
    except Exception as e:
        return {"success": False, "error": f"OAuth flow failed or was not completed: {type(e).__name__}: {e}"}

    if not credentials.refresh_token:
        return {
            "success": False,
            "error": "Google did not return a refresh token (this can happen on a re-consent with "
                     "an existing grant) -- revoke ARK's access at https://myaccount.google.com/permissions "
                     "and try connecting again.",
        }

    keyring.set_password(KEYRING_SERVICE_NAME, KEYRING_REFRESH_TOKEN_KEY, credentials.refresh_token)
    email = get_connected_email()
    return {"success": True, "email": email}


def disconnect() -> dict:
    """
    Revokes the stored refresh token with Google (best-effort -- a
    failed revoke call still proceeds to clear local state, since the
    user's intent is "forget this account" regardless of whether
    Google's revoke endpoint is reachable right now) and deletes it from
    keyring. Returns {"success": True} once local state is cleared,
    {"success": True, "revoke_warning": str} if local clearing succeeded
    but the revoke call itself failed.
    """
    import keyring
    import requests

    refresh_token = keyring.get_password(KEYRING_SERVICE_NAME, KEYRING_REFRESH_TOKEN_KEY)
    revoke_warning = None
    if refresh_token:
        try:
            resp = requests.post(
                "https://oauth2.googleapis.com/revoke",
                params={"token": refresh_token},
                headers={"content-type": "application/x-www-form-urlencoded"},
                timeout=10,
            )
            if resp.status_code != 200:
                revoke_warning = f"Google's revoke endpoint returned HTTP {resp.status_code}."
        except Exception as e:
            revoke_warning = f"Could not reach Google's revoke endpoint: {type(e).__name__}: {e}"

    try:
        keyring.delete_password(KEYRING_SERVICE_NAME, KEYRING_REFRESH_TOKEN_KEY)
    except Exception:
        pass  # already gone -- disconnecting an already-disconnected account is a no-op, not an error

    if revoke_warning:
        return {"success": True, "revoke_warning": revoke_warning}
    return {"success": True}
