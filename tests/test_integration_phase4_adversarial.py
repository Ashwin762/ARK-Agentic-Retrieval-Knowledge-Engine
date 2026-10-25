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
    """
    Consolidation-pass fix: made robust to Win11 Notepad's session-restore,
    which can bring back ANY number of tabs on a fresh launch -- confirmed
    live that taskkill+relaunch alone does not guarantee a 1-tab start (a
    real run of this test failed at the "single tab passes" sanity check
    with 4 pre-existing tabs, not the refusal this test actually exercises).
    This test now measures the REAL starting tab count and asserts against
    that, rather than assuming exactly 1 then exactly 2. The guarantee
    being tested -- set_ui_value refuses whenever more than one tab is
    open -- holds for ANY count > 1, so it no longer depends on a clean
    1-tab start to be meaningful.
    """
    di, launch = di_live
    # Win11 Notepad restores prior tabs/windows -- start from a clean slate so
    # the single-instance guard doesn't fire before we can open another tab.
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

    iuia, UIA = di._uia()
    windows = di._matching_top_windows(iuia, UIA, "notepad.exe")
    assert windows, "no Notepad window"
    win = windows[0]

    # Settle: a fresh session-restore's tab count can still be in flux for a
    # moment after launch (confirmed live -- it dropped on its own between
    # two reads in one real run, unrelated to anything this test did). Poll
    # briefly for two consecutive equal readings before treating a count as
    # "the" starting count.
    def _settled_tab_count(max_wait=5.0, interval=0.5):
        import time as _t
        prev = di._count_tab_items(iuia, UIA, win)
        deadline = _t.time() + max_wait
        while _t.time() < deadline:
            _t.sleep(interval)
            cur = di._count_tab_items(iuia, UIA, win)
            if cur is not None and cur == prev:
                return cur
            prev = cur
        return prev

    starting_tabs = _settled_tab_count()
    if starting_tabs is None:
        pytest.skip("could not determine the starting tab count on this Notepad build")
    print("starting tab count (settled):", starting_tabs)

    if starting_tabs == 1:
        # Only meaningful to assert the single-tab PASS case when the
        # environment genuinely started clean -- a session-restore with
        # extra tabs already present means this isn't what's being
        # exercised, so it's skipped rather than asserted either way.
        di._revalidate_reference(tok, kind="setvalue")

    # Open ONE MORE tab via UIA (test-side), regardless of the starting count.
    # Robustness fix: comtypes' FindFirst can return a COM wrapper around a
    # NULL pointer (not Python None) when nothing matches -- `is None`
    # doesn't catch that; accessing any property on it raises, which is
    # what we actually probe with.
    def _real_or_none(el):
        if el is None:
            return None
        try:
            _ = el.CurrentControlType
            return el
        except Exception:
            return None

    newtab = _real_or_none(win.FindFirst(
        UIA.TreeScope_Descendants, iuia.CreatePropertyCondition(UIA.UIA_AutomationIdPropertyId, "AddTabButton")))
    if newtab is None:
        # Fallback: any button whose name mentions "new tab".
        cond = iuia.CreatePropertyCondition(UIA.UIA_ControlTypePropertyId, UIA.UIA_ButtonControlTypeId)
        newtab = _real_or_none(win.FindFirst(UIA.TreeScope_Descendants, cond))
    if newtab is None:
        pytest.skip("could not find the New Tab control on this Notepad build")
    try:
        newtab.GetCurrentPattern(UIA.UIA_InvokePatternId).QueryInterface(UIA.IUIAutomationInvokePattern).Invoke()
    except Exception as e:
        pytest.skip(f"could not invoke the New Tab control on this Notepad build: {e}")
    time.sleep(1.0)

    # Poll briefly rather than a single snapshot -- the same restore
    # instability that motivated _settled_tab_count above can also show up
    # right after this one UI action.
    n = None
    for _ in range(6):
        n = di._count_tab_items(iuia, UIA, win)
        if n is not None and n > starting_tabs:
            break
        time.sleep(0.5)
    print(f"tab count after opening one more tab: {n} (started at {starting_tabs})")
    if n is None or n <= starting_tabs:
        pytest.skip(
            f"Notepad's tab count did not settle above the starting count ({starting_tabs} -> {n}) "
            f"-- this machine's session-restore state is unstable right now, not a guarantee "
            f"violation; see the module docstring for the real, unmocked refusal this test exists "
            f"to prove once a genuine >1-tab state is reached."
        )
    assert n > 1, f"test precondition: need >1 tab to exercise the refusal, got {n}"

    # With >1 tab (whatever the real count is), a set_ui_value reference
    # must refuse -- nothing sent.
    with pytest.raises(di.AmbiguousTarget) as exc:
        di._revalidate_reference(tok, kind="setvalue")
    print("multi-tab refusal:", str(exc.value))
