"""
Hard, non-configurable safety floor beneath app.launchable_apps_config's
human-edited allowlist -- a small, fixed set of executable identities
that app.launch_app must NEVER start, even if a human mistakenly adds
one of them to config/launchable_apps.json.

Why this exists as a SEPARATE layer from the allowlist itself: the
allowlist answers "which specific apps has a human approved," which is
the right place for ordinary curation. It is not the right place for
"which apps would hand out broad, unbounded control if launched" --
that is a property of the binary itself, not a per-deployment choice,
and a human editing a JSON file by hand is exactly the kind of place a
copy-paste mistake (or a well-intentioned "let me just allow powershell
for admin tasks" decision made without weighing the consequences) can
happen. Same "no single point of trust" principle already used for
app.path_safety.is_path_hard_denied() as an independent layer beneath
read_unrestricted_file's approval gate -- except path_safety.py's roots
(C:\\Windows, C:\\Program Files, ...) are exactly where legitimate,
real launchable apps live, so that function is NOT reusable here (it
would block launching notepad.exe itself). This module checks
executable IDENTITY (resolved basename), not location.

DANGEROUS_EXECUTABLE_BASENAMES is a real "living-off-the-land binaries"
(LOLBins) list: standard, legitimate Windows executables that are
routinely abused because they can execute arbitrary further
commands/scripts, load arbitrary code, or grant shell-level control --
categorically different from "an app that does one specific thing"
(Notepad, Calculator, a specific line-of-business tool). Not exhaustive
by design -- this is a defense-in-depth floor under a human-curated
allowlist that is itself the primary control, not a substitute for
reviewing what goes into that allowlist.
"""

import os

DANGEROUS_EXECUTABLE_BASENAMES = {
    # Command/script interpreters -- arbitrary further command execution
    "cmd.exe",
    "powershell.exe",
    "powershell_ise.exe",
    "pwsh.exe",
    "wscript.exe",
    "cscript.exe",
    "mshta.exe",
    "wmic.exe",
    # Code loaders / installers -- can execute arbitrary DLLs or MSI payloads
    "rundll32.exe",
    "regsvr32.exe",
    "regsvcs.exe",
    "regasm.exe",
    "installutil.exe",
    "msiexec.exe",
    "msbuild.exe",
    "csc.exe",
    # Download/transfer/encode primitives commonly chained into further execution
    "bitsadmin.exe",
    "certutil.exe",
    "curl.exe",
    "wget.exe",
    # Scheduling / remote execution / privilege-relevant admin tools
    "at.exe",
    "schtasks.exe",
    "psexec.exe",
    "wmic.exe",
    "reg.exe",
    "net.exe",
    "net1.exe",
    "sc.exe",
    "taskkill.exe",
    "control.exe",
}

# Settings / registry / privilege / management surfaces -- catastrophic if
# launched OR driven with input, so this set is the ONE shared source of
# truth consumed by BOTH this module's launch-time floor (via
# HARD_DENY_EXECUTABLE_BASENAMES below) and app.desktop_input_safety's
# input-time floor. Before this existed, the two floors held separately
# hand-maintained lists and drifted: the launch floor was missing
# regedit.exe and mmc.exe even though the input floor already denied them.
# A name belongs here, not in DANGEROUS_EXECUTABLE_BASENAMES, if its danger
# is "hands a human-level admin/privilege surface to whoever drives it",
# not "executes arbitrary further commands".
PRIVILEGE_SURFACE_BASENAMES = {
    "regedit.exe",
    "mmc.exe",
    "taskmgr.exe",
    "systemsettings.exe",
    "consent.exe",
    "lsass.exe",
    "userinit.exe",
    "winlogon.exe",
}

# The complete, canonical hard-deny-by-identity set. Both
# is_executable_hard_denied() below and app.desktop_input_safety's
# is_input_target_hard_denied() check membership derived from this same
# set, so they cannot drift apart again.
HARD_DENY_EXECUTABLE_BASENAMES = {name.lower() for name in DANGEROUS_EXECUTABLE_BASENAMES} | {
    name.lower() for name in PRIVILEGE_SURFACE_BASENAMES
}


def is_executable_hard_denied(path: str) -> tuple:
    """
    Returns (True, reason) if `path`'s resolved basename matches a known
    dangerous executable identity, else (False, ""). Never raises: an
    unresolvable path is treated as a resolution failure, not silently
    allowed -- fails CLOSED, matching app.path_safety.is_path_hard_denied()'s
    own posture.

    Checked by basename only, case-insensitively -- deliberately NOT by
    full resolved path, since the whole point is to catch the identity
    regardless of which directory a human's allowlist entry happens to
    point at (e.g. a renamed or relocated copy of cmd.exe is still
    cmd.exe).
    """
    try:
        resolved = os.path.abspath(path)
        basename = os.path.basename(resolved).lower()
    except Exception as e:
        return True, f"Could not safely resolve path '{path}': {type(e).__name__}: {e}"

    if basename in HARD_DENY_EXECUTABLE_BASENAMES:
        return True, (
            f"'{path}' resolves to '{basename}', a known dangerous executable identity "
            "that ARK will never launch regardless of allowlist configuration"
        )

    return False, ""
