"""
ARK's own LLM key (P2): the user's Groq API key, kept ONLY in the OS
credential store -- Windows Credential Manager via `keyring`
(WinVaultKeyring, DPAPI-protected), the same store the Google refresh token
already uses (app.google_oauth). It is never written to a file, a log, the
settings JSON or diagnostics; the backend reads it into its own process
environment (GROQ_API_KEY) where app.model_gateway already looks for it.

An explicit GROQ_API_KEY in the environment or .env (dev setups) still
wins; this only fills it in when it's absent.

Read by nothing in the agent/tool path: only the loopback Settings API
(api/settings_api.py) and backend startup call it.
"""

import os
import re
from typing import Optional

KEYRING_SERVICE = "ARK"
GROQ_KEY_NAME = "groq_api_key"
ENV_NAME = "GROQ_API_KEY"
# Groq keys look like "gsk_" + 50ish alphanumerics; accept a reasonable range,
# reject anything with whitespace or control characters.
_KEY_RE = re.compile(r"^gsk_[A-Za-z0-9]{20,120}$")


class CredentialError(ValueError):
    pass


def _keyring():
    import keyring
    return keyring


def validate_groq_key(key: str) -> str:
    key = (key or "").strip()
    if not _KEY_RE.match(key):
        raise CredentialError("That doesn't look like a Groq API key (it should start with gsk_).")
    return key


def set_groq_key(key: str, kr=None) -> None:
    key = validate_groq_key(key)
    (kr or _keyring()).set_password(KEYRING_SERVICE, GROQ_KEY_NAME, key)
    os.environ[ENV_NAME] = key  # this process only; never persisted elsewhere


def get_groq_key(kr=None) -> Optional[str]:
    try:
        return (kr or _keyring()).get_password(KEYRING_SERVICE, GROQ_KEY_NAME)
    except Exception:
        return None


def has_groq_key(kr=None) -> bool:
    return bool(os.getenv(ENV_NAME)) or bool(get_groq_key(kr))


def delete_groq_key(kr=None) -> None:
    try:
        (kr or _keyring()).delete_password(KEYRING_SERVICE, GROQ_KEY_NAME)
    except Exception:
        pass  # already gone
    os.environ.pop(ENV_NAME, None)


def load_into_env(kr=None) -> bool:
    """Backend startup: fill GROQ_API_KEY from the credential store if it
    isn't already set. Returns True if a stored key was loaded."""
    if os.getenv(ENV_NAME):
        return False
    key = get_groq_key(kr)
    if key:
        os.environ[ENV_NAME] = key
        return True
    return False
