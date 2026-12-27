"""
Hard, non-configurable deny floor beneath the human-edited input-target
allowlist (app.input_target_apps_config). A fixed set of process
identities ARK must NEVER send UI Automation input to, plus a window-class
second layer -- refused even if a human mistakenly allowlists one, and
checked BEFORE the Permission Engine is consulted.

Why this exists as a separate layer, and why it is by IDENTITY not class:
Phase-0 live verification confirmed packaged apps (Calculator) own their
target elements in a per-app process (CalculatorApp.exe) distinct from
the shared top-level host (ApplicationFrameHost.exe). So the primary,
reliable signal for "what am I about to drive" is the ELEMENT'S OWNING
PROCESS IMAGE. This module denies by that image. Window class is kept as
a weaker SECOND layer (consoles and browser top-levels), not the primary
gate, because class alone is leaky (Chrome_WidgetWin_1 is shared by
Electron apps too).

DENIED_PROCESS_IMAGES: surfaces where "do anything a human could do in
this window" is catastrophic or escapes every sandbox ARK controls --
settings/registry/privilege UIs, task manager, MMC consoles, every
terminal/shell host, every mainstream browser -- UNION the full canonical
denylist already maintained in app.desktop_launch_safety
(HARD_DENY_EXECUTABLE_BASENAMES, itself LOLBins UNION privilege-surface
basenames), so the launch deny floor and the input deny floor read from
ONE shared source of truth and can never drift apart.

Not exhaustive by design: this is defense-in-depth under a human-curated
allowlist that is itself the primary control. And note the honest limit
carried from the design report: input targeting is content/coordinate-
adjacent, so even a correct process-image gate cannot see WHICH control
inside a window has focus or what a field currently contains. This floor
bounds WHICH APPS, not what happens inside an allowed one.
"""

import os

from app.desktop_launch_safety import HARD_DENY_EXECUTABLE_BASENAMES

# Input-specific additions on top of the shared canonical denylist --
# ONLY names whose danger is specific to being driven by input, not to
# being launched (a terminal host or browser is a normal, legitimate
# thing to launch; letting ARK type into one is not). Everything whose
# danger applies to BOTH launching and driving (regedit.exe, mmc.exe,
# taskmgr.exe, systemsettings.exe, consent.exe, lsass.exe, userinit.exe,
# winlogon.exe, every LOLBin) lives ONLY in
# app.desktop_launch_safety.HARD_DENY_EXECUTABLE_BASENAMES now, so there
# is nowhere left for the two floors to drift apart.
_INPUT_SPECIFIC_DENIED = {
    # Terminal / shell hosts not already in the shared launch-floor set
    # (cmd.exe/powershell.exe/pwsh.exe/powershell_ise.exe are covered
    # there already)
    "conhost.exe",
    "windowsterminal.exe",
    "openconsole.exe",
    # Browsers (address bar -> navigate anywhere; logged-in web apps) --
    # legitimate to LAUNCH, dangerous to DRIVE, so these stay input-only.
    "chrome.exe",
    "msedge.exe",
    "firefox.exe",
    "brave.exe",
    "opera.exe",
    "iexplore.exe",
    # Floor rule F7: ARK's own windows (the tray overlay and approval card
    # run in python/pythonw; the settings/history window is Electron) --
    # otherwise ARK could click its own Approve button or Settings toggles.
    "python.exe",
    "pythonw.exe",
    "electron.exe",
    "ark.exe",
    # Floor rule F7: Windows security surfaces.
    "credwiz.exe",
    "sechealthui.exe",
    "securityhealthhost.exe",
    "securityhealthsystray.exe",
}

# Full deny set = input-specific additions UNION the one shared canonical
# denylist from app.desktop_launch_safety.
DENIED_PROCESS_IMAGES = {name.lower() for name in _INPUT_SPECIFIC_DENIED} | HARD_DENY_EXECUTABLE_BASENAMES

# Second-layer window-class exclusions (consoles + browser top-levels).
# Weaker than the process-image gate (class is leaky), kept as defense in
# depth only.
DENIED_WINDOW_CLASSES = {
    "consolewindowclass",
    "cascadia_hosting_window_class",
    "chrome_widgetwin_1",
    "mozillawindowclass",
    "tktoplevel",  # F7: ARK's overlay and approval card are Tk windows
}


def is_input_target_hard_denied(process_image: str, window_class: str = None) -> tuple:
    """
    Returns (True, reason) if the given element-owning process image, or
    (optionally) the top-level window class, is on the hard deny floor;
    else (False, ""). Never raises -- an unresolvable/blank image fails
    CLOSED (treated as denied), matching app.path_safety /
    app.desktop_launch_safety posture.

    Checked by basename, case-insensitively, so a renamed or relocated
    copy of a denied binary is still caught by identity.
    """
    if not isinstance(process_image, str) or not process_image.strip():
        return True, "Could not resolve the target element's owning process image -- refusing (fail closed)."

    image = os.path.basename(process_image).strip().lower()
    if image in DENIED_PROCESS_IMAGES:
        return True, (
            f"'{image}' is a hard-denied process identity for desktop input "
            f"(shell/terminal/browser/settings/privilege surface or LOLBin) that "
            f"ARK will never drive, regardless of allowlist configuration."
        )

    if isinstance(window_class, str) and window_class.strip():
        wc = window_class.strip().lower()
        if wc in DENIED_WINDOW_CLASSES:
            return True, (
                f"window class '{window_class}' is a hard-denied console/browser "
                f"class for desktop input, regardless of allowlist configuration."
            )

    return False, ""


def ark_process_ids() -> set:
    """Floor rule F7: PIDs of ARK's own processes -- this backend, its parent
    (the launcher, which also runs the tray assistant and overlay), and the
    PIDs in ~/.ark's runtime files (assistant.lock, backend.json)."""
    import json
    from pathlib import Path

    pids = {os.getpid()}
    try:
        pids.add(os.getppid())
    except Exception:
        pass
    ark_dir = Path.home() / ".ark"
    for name in ("assistant.lock", "backend.json"):
        try:
            pid = json.loads((ark_dir / name).read_text(encoding="utf-8")).get("pid")
            if isinstance(pid, int) and pid > 0:
                pids.add(pid)
        except Exception:
            continue
    return pids


def is_ark_own_process(pid) -> tuple:
    """(True, reason) if `pid` is one of ARK's own processes. An unknown PID
    (None) fails closed."""
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
        return True, "Could not resolve the target window's process -- refusing (fail closed)."
    if pid in ark_process_ids():
        return True, "That window belongs to ARK itself; ARK never clicks or types into its own windows (floor rule F7)."
    return False, ""


# ── S2: window control targets (app.windows_control) ───────────────────
# Moving/resizing a browser or terminal window is fine (unlike typing into
# it), so window control has its own, narrower floor: ARK's own windows,
# Windows security and sign-in surfaces, and the desktop/taskbar.
ARK_OWN_IMAGES = frozenset({"python.exe", "pythonw.exe", "electron.exe", "ark.exe"})
SECURITY_SURFACE_IMAGES = frozenset({
    "credwiz.exe", "sechealthui.exe", "securityhealthhost.exe", "securityhealthsystray.exe",
    "consent.exe", "logonui.exe", "lockapp.exe", "credentialuibroker.exe",
})
WINDOW_CONTROL_DENIED_CLASSES = frozenset({
    "tktoplevel", "progman", "workerw", "shell_traywnd", "shell_secondarytraywnd",
})


def is_window_target_hard_denied(process_image: str, window_class: str = None, pid=None) -> tuple:
    """(True, reason) if window control must never touch this window (floor
    rule F7). Unresolvable image fails closed."""
    if not isinstance(process_image, str) or not process_image.strip():
        return True, "Could not resolve the window's process -- refusing (fail closed)."
    image = os.path.basename(process_image).strip().lower()
    if image in ARK_OWN_IMAGES:
        return True, "That window belongs to ARK itself; ARK never moves or closes its own windows (floor rule F7)."
    if image in SECURITY_SURFACE_IMAGES:
        return True, f"'{image}' is a Windows security or sign-in screen; ARK never controls it (floor rule F7)."
    if isinstance(window_class, str) and window_class.strip().lower() in WINDOW_CONTROL_DENIED_CLASSES:
        return True, "That is ARK's overlay or the Windows desktop/taskbar; ARK never controls it."
    if pid is not None:
        denied, reason = is_ark_own_process(pid)
        if denied:
            return True, reason
    return False, ""
