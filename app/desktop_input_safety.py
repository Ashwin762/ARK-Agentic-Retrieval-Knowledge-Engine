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
terminal/shell host, every mainstream browser -- UNION the full LOLBins
list already maintained in app.desktop_launch_safety
(DANGEROUS_EXECUTABLE_BASENAMES), so the launch deny floor and the input
deny floor can never drift apart.

Not exhaustive by design: this is defense-in-depth under a human-curated
allowlist that is itself the primary control. And note the honest limit
carried from the design report: input targeting is content/coordinate-
adjacent, so even a correct process-image gate cannot see WHICH control
inside a window has focus or what a field currently contains. This floor
bounds WHICH APPS, not what happens inside an allowed one.
"""

import os

from app.desktop_launch_safety import DANGEROUS_EXECUTABLE_BASENAMES

# Input-specific additions on top of the shared LOLBins list.
_INPUT_SPECIFIC_DENIED = {
    # Settings / registry / privilege / management surfaces
    "systemsettings.exe",
    "regedit.exe",
    "taskmgr.exe",
    "mmc.exe",
    "control.exe",
    "consent.exe",         # UAC consent dialog -- never drive this
    "lsass.exe",
    "userinit.exe",
    "winlogon.exe",
    # Terminal / shell hosts (console window hosts + modern terminals)
    "cmd.exe",
    "powershell.exe",
    "powershell_ise.exe",
    "pwsh.exe",
    "conhost.exe",
    "windowsterminal.exe",
    "openconsole.exe",
    # Browsers (address bar -> navigate anywhere; logged-in web apps)
    "chrome.exe",
    "msedge.exe",
    "firefox.exe",
    "brave.exe",
    "opera.exe",
    "iexplore.exe",
}

# Full deny set = input-specific UNION the shared launch LOLBins.
DENIED_PROCESS_IMAGES = {name.lower() for name in _INPUT_SPECIFIC_DENIED} | {
    name.lower() for name in DANGEROUS_EXECUTABLE_BASENAMES
}

# Second-layer window-class exclusions (consoles + browser top-levels).
# Weaker than the process-image gate (class is leaky), kept as defense in
# depth only.
DENIED_WINDOW_CLASSES = {
    "consolewindowclass",
    "cascadia_hosting_window_class",
    "chrome_widgetwin_1",
    "mozillawindowclass",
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
