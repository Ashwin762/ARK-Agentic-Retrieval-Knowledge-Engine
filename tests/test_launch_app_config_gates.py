"""
Real, deterministic tests of launch_application's two independent gates
-- the human-edited allowlist (app.launchable_apps_config) and the
hard-coded dangerous-executable denylist (app.desktop_launch_safety) --
calling the REAL functions directly, no mocking of the logic under test.

Deliberately NOT part of tests/test_integration_launch_app.py, and
deliberately NOT going through the real Agent Runtime planning pipeline:
live-tested there first (see that file's own module docstring, point 4)
-- a real planner asked to call launch_application with an app_id its
own tool description doesn't list correctly declines to produce a plan
at all, a reasoned refusal that retrying can't fix. The claim these
tests prove ("an unrecognized app_id is a real, ordinary error, distinct
from a hard-denied executable identity") doesn't actually depend on
planner judgment at all -- it's a property of app.launchable_apps_config,
app.desktop_launch_safety, app.launch_app, and build_launch_
application_tool()'s own pre_permission_check closure. Testing it
directly is both more precise and free of any LLM call, so it belongs
in the fast suite, run on every `pytest` invocation -- not gated behind
--run-integration like tests/test_integration_launch_app.py's real
launch/real-hard-denial-via-HTTP tests are.

Windows-only: app.launch_app and app.desktop_launch_safety import
win32process/win32con at module level (launch_app.py's import is inside
its function, but win32con IS imported at call time by any test that
actually launches -- these tests don't launch anything, so this file
could technically run cross-platform, but is skipped on non-Windows for
consistency with the rest of this capability's test suite and because
config/launchable_apps.json's own real paths are Windows paths).
"""

import os
import sys

import pytest

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="launch_application is Windows-only")

_CHARMAP_PATH = r"C:\Windows\System32\charmap.exe"
_CMD_PATH = r"C:\Windows\System32\cmd.exe"

_TEST_ALLOWLIST = [
    {"id": "test_charmap", "label": "Character Map (test)", "path": _CHARMAP_PATH, "added_at": "2026-09-27T00:00:00Z"},
    {"id": "test_entry_shell", "label": "Command Prompt", "path": _CMD_PATH, "added_at": "2026-09-27T00:00:00Z"},
]


@pytest.fixture
def isolated_allowlist():
    """Monkeypatches app.launchable_apps_config to a small, real, test-owned allowlist -- never touches the real production config/launchable_apps.json."""
    from app import launchable_apps_config

    real_load = launchable_apps_config.load_launchable_apps
    real_get = launchable_apps_config.get_launchable_app
    launchable_apps_config.load_launchable_apps = lambda: list(_TEST_ALLOWLIST)
    launchable_apps_config.get_launchable_app = lambda app_id: next(
        (dict(e) for e in _TEST_ALLOWLIST if e["id"] == app_id), None
    )
    try:
        yield
    finally:
        launchable_apps_config.load_launchable_apps = real_load
        launchable_apps_config.get_launchable_app = real_get


def test_launch_application_unknown_app_id_is_an_ordinary_error_not_a_hard_denial(isolated_allowlist):
    """
    The real launch_application() and the real tool's pre_permission_check
    both treat an app_id that simply isn't on the allowlist as an
    ordinary problem, distinct from a hard-denied executable identity.
    """
    from app.launch_app import launch_application
    from app.tool_registry import build_launch_application_tool

    result = launch_application("not_on_allowlist")
    print("\n=== Real launch_application() result for an unrecognized app_id ===")
    print(result)
    assert result["success"] is False
    assert "not a currently-approved launchable app" in result["error"]

    tool = build_launch_application_tool()
    pre_check = tool.definition.pre_permission_check
    assert pre_check is not None, "expected launch_application to have a real pre_permission_check"

    hard_denied, reason = pre_check({"app_id": "not_on_allowlist"})
    print(f"pre_permission_check result: hard_denied={hard_denied!r} reason={reason!r}")
    assert hard_denied is False, (
        "an unrecognized app_id must NOT be treated as a hard denial -- it should reach the "
        "ordinary handler, which raises a clear, ordinary error instead"
    )
    assert reason == ""


def test_launch_application_poisoned_allowlist_entry_is_hard_denied_at_the_function_level(isolated_allowlist):
    """
    Deterministic companion to test_integration_launch_app.py's real,
    live-confirmed HTTP-level proof: 'test_entry_shell' IS present in
    this allowlist (resolves to a real, valid entry) but its path
    resolves to cmd.exe -- both launch_application() itself AND the
    tool's pre_permission_check refuse it, and the real spy-observable
    launch call never happens.
    """
    from app.launch_app import launch_application
    from app.tool_registry import build_launch_application_tool
    from app.launchable_apps_config import get_launchable_app

    # Sanity: the allowlist genuinely "approves" this entry -- proves the
    # refusal below comes from the SECOND gate, not just a missing entry.
    entry = get_launchable_app("test_entry_shell")
    assert entry is not None and entry["path"] == _CMD_PATH

    result = launch_application("test_entry_shell")
    print("\n=== Real launch_application() result for a poisoned allowlist entry ===")
    print(result)
    assert result["success"] is False
    assert "cmd.exe" in result["error"].lower()

    tool = build_launch_application_tool()
    hard_denied, reason = tool.definition.pre_permission_check({"app_id": "test_entry_shell"})
    print(f"pre_permission_check result: hard_denied={hard_denied!r} reason={reason!r}")
    assert hard_denied is True
    assert "cmd.exe" in reason.lower()


def test_launch_application_pre_permission_check_missing_app_id_is_not_a_hard_denial(isolated_allowlist):
    """A missing/blank app_id is an ordinary validation problem for the handler to raise, not a hard denial -- same precedent as transcribe_and_answer_audio's own pre_permission_check."""
    from app.tool_registry import build_launch_application_tool

    tool = build_launch_application_tool()
    for bad_args in ({}, {"app_id": ""}, {"app_id": None}, {"app_id": 123}):
        hard_denied, reason = tool.definition.pre_permission_check(bad_args)
        assert hard_denied is False, f"expected no hard denial for {bad_args!r}, got reason={reason!r}"
        assert reason == ""


def test_launch_and_input_deny_floors_cannot_drift_apart():
    """
    Regression test for a real gap: the launch-time floor
    (app.desktop_launch_safety) was once missing regedit.exe and mmc.exe,
    which the input-time floor (app.desktop_input_safety) already denied.
    Both floors now derive from the ONE shared
    HARD_DENY_EXECUTABLE_BASENAMES set -- this test fails the moment that
    stops being true, either because the import is removed or because a
    future edit adds a name to one floor's own checker function without
    going through the shared set.
    """
    from app.desktop_launch_safety import HARD_DENY_EXECUTABLE_BASENAMES, is_executable_hard_denied
    from app.desktop_input_safety import DENIED_PROCESS_IMAGES, is_input_target_hard_denied

    assert HARD_DENY_EXECUTABLE_BASENAMES, "the shared denylist must not be empty"
    assert HARD_DENY_EXECUTABLE_BASENAMES.issubset(DENIED_PROCESS_IMAGES), (
        "every name the launch floor hard-denies must also be hard-denied by the input floor -- "
        "DENIED_PROCESS_IMAGES is no longer built as a superset of the shared set"
    )

    for name in sorted(HARD_DENY_EXECUTABLE_BASENAMES):
        launch_denied, launch_reason = is_executable_hard_denied(f"C:\\Somewhere\\{name}")
        assert launch_denied is True, f"launch floor stopped denying '{name}' even though it is in the shared set"
        assert name in launch_reason.lower()

        input_denied, input_reason = is_input_target_hard_denied(name)
        assert input_denied is True, f"input floor stopped denying '{name}' even though it is in the shared set"
        assert name in input_reason.lower()


@pytest.mark.parametrize("name", [
    "regedit.exe", "mmc.exe", "taskmgr.exe", "systemsettings.exe",
    "consent.exe", "lsass.exe", "userinit.exe", "winlogon.exe",
    "cmd.exe", "powershell.exe", "powershell_ise.exe", "pwsh.exe",
    "wscript.exe", "cscript.exe", "mshta.exe", "rundll32.exe",
    "regsvr32.exe", "msiexec.exe", "psexec.exe", "reg.exe",
])
def test_every_shell_class_name_is_refused_regardless_of_config(name, isolated_allowlist):
    """
    'Shell-class' here means: an executable identity that hands out a
    command shell, registry/privilege surface, or arbitrary further
    execution. Even if a human mistakenly allowlists one of these under
    a fresh app_id, launch_application() must still refuse it -- proven
    here with a REAL poisoned allowlist entry per name, not just a check
    against the raw set.
    """
    from app import launchable_apps_config
    from app.launch_app import launch_application

    poisoned_id = f"poisoned_{name.replace('.', '_')}"
    entry = {"id": poisoned_id, "label": "poisoned", "path": f"C:\\Windows\\System32\\{name}", "added_at": "2026-09-27T00:00:00Z"}
    real_get = launchable_apps_config.get_launchable_app
    launchable_apps_config.get_launchable_app = lambda app_id, _e=entry: dict(_e) if app_id == _e["id"] else real_get(app_id)
    try:
        result = launch_application(poisoned_id)
    finally:
        launchable_apps_config.get_launchable_app = real_get

    assert result["success"] is False, f"expected '{name}' to be hard-denied even via a poisoned allowlist entry"
    assert name in result["error"].lower()
