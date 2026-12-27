"""
Click proof (floor rule F4, docs/proposal_system_control.md section 3.2).

The launcher makes a random 32-byte key for each run. It keeps the key in
memory (the tray assistant and its overlay run in the launcher's process)
and hands it to the backend through an inherited, anonymous pipe handle:
not an environment variable, a file or a command-line argument. The backend
reads the 32 bytes once at startup and closes the pipe; the environment
only carries the handle number (ARK_CLICK_KEY_HANDLE), which is useless to
any other process.

A click on the overlay's Approve button sends
proof = HMAC-SHA256(key, "approve:" + approval_id). The backend's approve
endpoint requires a valid proof for channel "click" whenever a key is
configured. A spoken "yes" is sent as channel "voice" and never carries a
proof: the voice path (app/voice_client.py and the spoken branch of
ark/assistant/controller.py) never calls proof_for() (checked structurally
by tests/test_policy_floor.py).

When no key is configured (backend started on its own with uvicorn, the
Docker Space, the test suite), click proofs can't be checked. Voice is
still refused for HIGH/CRITICAL, and floor (F1) capabilities still can't be
approved at all through the agent endpoint.

Limits: this defends against ARK's own bugs, the agent and web pages. It
does not defend against malware already running as the user.
"""

import hashlib
import hmac
import os
import secrets
import subprocess
import sys
import threading
from typing import Dict, Optional, Tuple

ENV_HANDLE = "ARK_CLICK_KEY_HANDLE"
KEY_BYTES = 32

_key: Optional[bytes] = None
_key_lock = threading.Lock()


def generate_key() -> bytes:
    return secrets.token_bytes(KEY_BYTES)


def set_key(key: Optional[bytes]) -> None:
    global _key
    if key is not None and (not isinstance(key, (bytes, bytearray)) or len(key) != KEY_BYTES):
        raise ValueError("click proof key must be 32 bytes")
    with _key_lock:
        _key = bytes(key) if key is not None else None


def is_configured() -> bool:
    with _key_lock:
        return _key is not None


def key_for_backend() -> Optional[bytes]:
    """Launcher side: the key to hand to the backend child, if any."""
    with _key_lock:
        return _key


def proof_for(approval_id: str) -> str:
    """Only the on-screen Approve button's code path calls this."""
    with _key_lock:
        key = _key
    if key is None:
        return ""
    return hmac.new(key, f"approve:{approval_id}".encode("utf-8"), hashlib.sha256).hexdigest()


def verify(approval_id: str, proof: Optional[str]) -> bool:
    with _key_lock:
        key = _key
    if key is None or not isinstance(proof, str) or not proof:
        return False
    expected = hmac.new(key, f"approve:{approval_id}".encode("utf-8"), hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, proof)


# ── handing the key to the backend ──────────────────────────────────────
def inheritable_key_pipe(key: bytes) -> Tuple[Dict[str, str], dict, callable]:
    """Launcher side. Writes `key` into a fresh anonymous pipe and returns
    (env additions, extra Popen kwargs, close function). Call close() right
    after Popen: the child has its own copy of the handle by then."""
    read_fd, write_fd = os.pipe()
    try:
        os.write(write_fd, key)
    finally:
        os.close(write_fd)
    if sys.platform == "win32":
        import msvcrt
        handle = msvcrt.get_osfhandle(read_fd)
        os.set_handle_inheritable(handle, True)
        startupinfo = subprocess.STARTUPINFO()
        # Inherit ONLY this handle (plus the std handles Popen adds itself).
        startupinfo.lpAttributeList = {"handle_list": [handle]}
        popen_kwargs = {"startupinfo": startupinfo, "close_fds": True}
        env = {ENV_HANDLE: str(handle)}
    else:
        os.set_inheritable(read_fd, True)
        popen_kwargs = {"pass_fds": (read_fd,)}
        env = {ENV_HANDLE: str(read_fd)}

    def close() -> None:
        try:
            os.close(read_fd)
        except OSError:
            pass

    return env, popen_kwargs, close


def load_key_from_inherited_handle(environ=None) -> bool:
    """Backend side, once at startup. Reads the key from the inherited pipe,
    closes it, and removes the handle number from the environment. Returns
    True if a key was loaded."""
    environ = os.environ if environ is None else environ
    raw = environ.pop(ENV_HANDLE, None)
    if not raw:
        return False
    try:
        number = int(raw)
        if sys.platform == "win32":
            import msvcrt
            fd = msvcrt.open_osfhandle(number, os.O_RDONLY)
        else:
            fd = number
        try:
            data = b""
            while len(data) < KEY_BYTES:
                chunk = os.read(fd, KEY_BYTES - len(data))
                if not chunk:
                    break
                data += chunk
        finally:
            os.close(fd)
    except (OSError, ValueError):
        return False
    if len(data) != KEY_BYTES:
        return False
    set_key(data)
    return True
