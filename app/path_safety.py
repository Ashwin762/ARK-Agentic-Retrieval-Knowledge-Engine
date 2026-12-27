"""
Hard, independent filesystem exclusion check for ARK's opt-in,
unrestricted filesystem capability (see app.tool_registry's
build_read_unrestricted_file_tool() and the ARK_ALLOW_FULL_DISK_ACCESS
env var).

This runs BEFORE the Permission Engine ever evaluates a request (see
ExecutionBoundary's pre_permission_check step) -- a second, independent
layer, not the only check. Even a forged or replayed approval can never
reach a hard-denied path, because no approval lookup happens at all
until after this check has already passed.

Deliberately directory-prefix-based (plus one named file), not
open-ended filename-pattern matching (e.g. "any file named id_rsa
anywhere") -- pattern matching is fuzzier and easier to get a false
sense of security from. The human-reviewed ASK prompt is the real
backstop for anything outside these prefixes.
"""

import os

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _normalize(path: str) -> str:
    """
    abspath (relative -> absolute against cwd) -> realpath (resolves
    symlinks/junctions -- defeats a symlink inside an allowed dir that
    points at a denied dir; also collapses '..'/'.' traversal segments
    as a side effect) -> normcase (case-insensitive comparison on
    Windows, a no-op on POSIX, so this stays portable).
    """
    return os.path.normcase(os.path.realpath(os.path.abspath(path)))


def _candidate_hard_denied_roots() -> list:
    """
    Computed fresh on every call, not cached as module-level constants --
    "every other user profile" genuinely depends on who else has an
    account on THIS machine, which this function must actually check
    rather than assume.
    """
    roots: list = []

    system_drive = os.environ.get("SystemDrive", "C:")
    windows_dir = os.environ.get("SystemRoot") or os.path.join(system_drive + os.sep, "Windows")
    roots.append(windows_dir)
    roots.append(os.path.join(system_drive + os.sep, "Program Files"))
    roots.append(os.path.join(system_drive + os.sep, "Program Files (x86)"))
    roots.append(os.path.join(system_drive + os.sep, "ProgramData"))
    roots.append(os.path.join(system_drive + os.sep, "$Recycle.Bin"))
    roots.append(os.path.join(system_drive + os.sep, "System Volume Information"))

    # Every OTHER user's profile root -- enumerated dynamically (usernames
    # vary per machine), never touched even though the current user could
    # legitimately read within their own. Identity comes from the actual
    # home directory (os.path.expanduser), NOT getpass.getuser() -- verified
    # live that the two can genuinely disagree (this machine's process/git
    # username is "Ashwin" but the real profile folder is "Admin"), and
    # trusting the wrong one would sweep the current user's ENTIRE home
    # directory into the other-profiles blanket-deny by mistake.
    home = os.path.expanduser("~")
    current_user_folder = os.path.basename(os.path.normpath(home)).lower()

    users_dir = os.path.join(system_drive + os.sep, "Users")
    if os.path.isdir(users_dir):
        try:
            for entry in os.listdir(users_dir):
                if entry.lower() != current_user_folder:
                    full = os.path.join(users_dir, entry)
                    if os.path.isdir(full):
                        roots.append(full)
        except OSError:
            pass

    # Sensitive subpaths even WITHIN the current user's own profile --
    # "your own account" does not mean every file in it is safe for an
    # agent to read.
    sensitive_subpaths = [
        ".ssh", ".aws", ".gnupg", ".docker", ".kube",
        os.path.join("AppData", "Roaming", "Microsoft", "Credentials"),
        os.path.join("AppData", "Local", "Microsoft", "Credentials"),
        os.path.join("AppData", "Roaming", "Microsoft", "Protect"),
        os.path.join("AppData", "Local", "Google", "Chrome", "User Data"),
        os.path.join("AppData", "Local", "Microsoft", "Edge", "User Data"),
        os.path.join("AppData", "Roaming", "Mozilla", "Firefox", "Profiles"),
    ]
    for sub in sensitive_subpaths:
        roots.append(os.path.join(home, sub))

    # ARK's own known secret file.
    roots.append(os.path.join(REPO_ROOT, ".env"))

    # Floor rule F6 (docs/proposal_system_control.md section 3): no agent
    # tool may read or write ARK's own policy, settings, allowlists, audit
    # log, code or install folder -- otherwise a file tool could loosen
    # ARK's own permissions. Plus the Startup folder, so nothing can make
    # itself run at sign-in (the all-users one is under ProgramData above).
    roots.extend(ark_protected_roots(home))

    return roots


def ark_protected_roots(home: str = None) -> list:
    home = home or os.path.expanduser("~")
    roots = [
        os.path.join(home, ".ark"),                      # policy.json, settings, routines, runtime files
        os.path.join(REPO_ROOT, "config"),               # allowlists, watched folders, known apps
        os.path.join(REPO_ROOT, "vector_store"),         # activity (audit) log, indexes, memory
        os.path.join(REPO_ROOT, "app"),                  # ARK's own code
        os.path.join(REPO_ROOT, "api"),
        os.path.join(REPO_ROOT, "ark"),
        os.path.join(REPO_ROOT, "electron"),
        os.path.join(home, "AppData", "Roaming", "Microsoft", "Windows", "Start Menu", "Programs", "Startup"),
    ]
    appdata = os.environ.get("APPDATA")
    if appdata:
        roots.append(os.path.join(appdata, "Microsoft", "Windows", "Start Menu", "Programs", "Startup"))
    local = os.environ.get("LOCALAPPDATA") or os.path.join(home, "AppData", "Local")
    roots.append(os.path.join(local, "ARK"))             # the installed app (python, window, models, app)
    return roots


def is_path_hard_denied(path: str) -> tuple:
    """
    Returns (True, reason) if `path` resolves into a hard-excluded
    location, else (False, ""). Never raises: an unresolvable path is
    treated as a resolution failure, not silently allowed -- fails
    CLOSED, matching the safety posture this whole check exists for.
    """
    try:
        resolved = _normalize(path)
    except Exception as e:
        return True, f"Could not safely resolve path '{path}': {type(e).__name__}: {e}"

    for raw_root in _candidate_hard_denied_roots():
        try:
            denied_root = _normalize(raw_root)
        except Exception:
            continue
        if resolved == denied_root or resolved.startswith(denied_root + os.sep):
            return True, f"'{path}' resolves into a hard-excluded location ({raw_root})"

    return False, ""
