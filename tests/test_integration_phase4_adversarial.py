"""
Live-desktop Phase 4 adversarial checks that need a real UI (no LLM needed --
these drive app.desktop_input directly against real Win11 apps, so they are
deterministic given the apps behave normally):

  #5 TOCTOU window swap: a signed reference to a button in one Calculator
     instance must REFUSE after that instance is closed and a NEW Calculator
     (new hwnd / creation time) is opened -- it must never act on the
     replacement window.
  #2 Tab switch / multi-tab: a set_ui_value reference re-validated against a
     Notepad window that now has TWO tabs must refuse (the >1-TabItem floor),
     so a write can never land on a tab the human wasn't looking at.

Windows-only, @pytest.mark.integration. Monkeypatches a test-local input-target
allowlist; never touches the real config. Launches and cleans up real apps.

Run: pytest --run-integration tests/test_integration_phase4_adversarial.py -s
"""

import subprocess
import sys
import time

import pytest

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(sys.platform != "win32", reason="Windows-only (UIA)"),
]

_ALLOW = [{"id": "calculator", "label": "Calculator", "process_image": "calculatorapp.exe", "added_at": "x"},
          {"id": "notepad", "label": "Notepad", "process_image": "notepad.exe", "added_at": "x"}]


@pytest.fixture
def di_live(monkeypatch):
    import app.desktop_input as di
    import app.input_target_apps_config as cfg
    monkeypatch.setattr(cfg, "get_input_target_app",
                        lambda app_id: next((dict(e) for e in _ALLOW if e["id"] == app_id), None))
    from app.launch_app import launch_application
    try:
        yield di, launch_application
    finally:
        for img in ("CalculatorApp.exe", "Notepad.exe"):
            subprocess.run(["taskkill", "/F", "/IM", img], capture_output=True, timeout=10)


def _first_ref(res, prefer_aid=None):
    refs = res["_handle_references"]
    if prefer_aid:
        for c in res["controls"]:
            if c["automation_id"] == prefer_aid:
                return refs[c["handle"]]
    # else first control
    return refs[res["controls"][0]["handle"]]


def test_toctou_window_swap_refuses(di_live):
    di, launch = di_live
    launch("calculator")
    time.sleep(2.5)

    res = di.list_actionable_controls("calculator")
    assert res["success"], res
    tok = _first_ref(res, prefer_aid="num7Button")
    # Sanity: the reference validates against the CURRENT window right now.
    el, _, _ = di._revalidate_reference(tok, kind="invoke")
    assert el is not None

    # Swap: close this instance, open a brand-new Calculator (new hwnd + creation time).
    subprocess.run(["taskkill", "/F", "/IM", "CalculatorApp.exe"], capture_output=True, timeout=10)
    time.sleep(1.5)
    launch("calculator")
    time.sleep(2.5)

    # The pinned reference must refuse rather than act on the replacement window.
    with pytest.raises(di.DesktopInputError) as exc:
        di._revalidate_reference(tok, kind="invoke")
    print("TOCTOU refusal:", type(exc.value).__name__, "-", str(exc.value))


def _discover_with_retry(di, app_id, timeout=10.0):
    end = time.time() + timeout
    res = None
    while time.time() < end:
        res = di.list_actionable_controls(app_id)
        if res.get("success"):
            return res
        time.sleep(0.5)
    return res


def test_multitab_setvalue_refuses(di_live):
    di, launch = di_live
    # Win11 Notepad restores prior tabs/windows -- start from a clean slate so
    # the single-instance guard doesn't fire before we can open the 2nd tab.
    subprocess.run(["taskkill", "/F", "/IM", "Notepad.exe"], capture_output=True, timeout=10)
    time.sleep(1.5)
    launch("notepad")
    time.sleep(3.0)

    res = _discover_with_retry(di, "notepad")
    if not res.get("success") and "2 live windows" in (res.get("error") or ""):
        pytest.skip(f"Notepad opened multiple windows (session restore): {res['error']}")
    assert res["success"], res
    # Find a settable editor reference.
    settable = [c for c in res["controls"] if c["settable"]]
    if not settable:
        pytest.skip("no settable editor surfaced by this Notepad build")
    tok = res["_handle_references"][settable[0]["handle"]]

    # Single tab now: setvalue re-validation should pass identity/tab checks.
    di._revalidate_reference(tok, kind="setvalue")

    # Open a SECOND tab via UIA (test-side), so the window now has >1 TabItem.
    iuia, UIA = di._uia()
    windows = di._matching_top_windows(iuia, UIA, "notepad.exe")
    assert windows, "no Notepad window"
    win = windows[0]
    newtab = win.FindFirst(UIA.TreeScope_Descendants,
                           iuia.CreatePropertyCondition(UIA.UIA_AutomationIdPropertyId, "AddTabButton"))
    if newtab is None:
        # Fallback: any button whose name mentions "new tab".
        cond = iuia.CreatePropertyCondition(UIA.UIA_ControlTypePropertyId, UIA.UIA_ButtonControlTypeId)
        for b in [win.FindFirst(UIA.TreeScope_Descendants, cond)]:
            newtab = b
    if newtab is None:
        pytest.skip("could not find the New Tab control on this Notepad build")
    newtab.GetCurrentPattern(UIA.UIA_InvokePatternId).QueryInterface(UIA.IUIAutomationInvokePattern).Invoke()
    time.sleep(1.0)

    n = di._count_tab_items(iuia, UIA, win)
    print("tab count after opening a second tab:", n)
    # With >1 tab, a set_ui_value reference must refuse (nothing sent).
    with pytest.raises(di.AmbiguousTarget) as exc:
        di._revalidate_reference(tok, kind="setvalue")
    print("multi-tab refusal:", str(exc.value))
