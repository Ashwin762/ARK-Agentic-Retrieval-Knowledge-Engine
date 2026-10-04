"""
Deterministic, no-UIA, no-LLM tests of Phase 3b reference-bound sequences.

Covered (all free, fast-suite, fully mocked):
  * signed references: round-trip, forged token, tampered body all fail HMAC;
  * re-validation rejects a stale RuntimeId, an altered live Name, and an
    altered live AutomationId against the signed token;
  * the action hash (the existing calculate_action_hash over arguments)
    changes when a sequence is reordered, an entry removed, an entry added,
    or an entry's text edited -- so a tampered plan no longer matches its
    approval;
  * run_sequence refuses (never truncates) more than MAX_SEQUENCE_ENTRIES;
  * partial completion reports exactly the entries that ran and stops on the
    first failure;
  * the per-task tool-call budget and the runtime deadline each stop a
    sequence mid-way;
  * the approval card's per-action label is rendered from the signed token,
    not from any planner-supplied text (describe_reference).
"""

import pytest

import app.desktop_input as di
from app.approval_manager import calculate_action_hash


# ---------------------------------------------------------------------------
# Signed references: round-trip, forgery, tampering
# ---------------------------------------------------------------------------
def _fields(**over):
    base = {
        "window_hwnd": 12345,
        "element_pid": 4321,
        "element_create_time": "2026-10-04 09:00:00",
        "process_image": "calculatorapp.exe",
        "runtime_id": [42, 7, 3],
        "automation_id": "num7Button",
        "name": "Seven",
        "control_type": "button",
        "app_label": "Calculator",
    }
    base.update(over)
    return base


def test_reference_round_trip_ok():
    tok = di.make_reference(_fields())
    got = di.decode_reference(tok)
    assert got["name"] == "Seven"
    assert got["automation_id"] == "num7Button"
    assert got["runtime_id"] == [42, 7, 3]


def test_forged_token_fails_hmac():
    # A token minted with a DIFFERENT key (simulated by hand-rolling a body +
    # bogus signature) must not verify against this process's secret.
    import base64, json
    body = json.dumps(_fields(), sort_keys=True, separators=(",", ":")).encode()
    forged = base64.urlsafe_b64encode(body).decode("ascii") + "." + ("0" * 64)
    with pytest.raises(di.BadReference):
        di.decode_reference(forged)


def test_tampered_body_fails_hmac():
    # Mint a real token, then alter the encoded body (change the Name) while
    # keeping the original signature -> HMAC mismatch.
    import base64, json
    tok = di.make_reference(_fields(name="Seven"))
    b64, _, sig = tok.rpartition(".")
    body = json.loads(base64.urlsafe_b64decode(b64.encode()))
    body["name"] = "Eight"  # attacker rewrites the target
    new_b64 = base64.urlsafe_b64encode(
        json.dumps(body, sort_keys=True, separators=(",", ":")).encode()
    ).decode("ascii")
    tampered = new_b64 + "." + sig  # old signature, new body
    with pytest.raises(di.BadReference):
        di.decode_reference(tampered)


def test_garbage_token_fails():
    for bad in ("", "no-dot", "notbase64.deadbeef", 12345):
        with pytest.raises(di.BadReference):
            di.decode_reference(bad)  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# Re-validation against the live element (mocked UIA)
# ---------------------------------------------------------------------------
class _FakeInvokePattern:
    def __init__(self): self.invoked = 0
    def Invoke(self): self.invoked += 1


class _FakeValuePattern:
    def __init__(self, readonly=False): self.CurrentIsReadOnly = readonly; self.set_to = None
    def SetValue(self, v): self.set_to = v


class _FakeRaw:
    def __init__(self, obj): self._obj = obj
    def QueryInterface(self, iface): return self._obj


class _SeqUIA:
    UIA_InvokePatternId = 10000
    UIA_ValuePatternId = 10002
    UIA_IsPasswordPropertyId = 30019
    IUIAutomationInvokePattern = object()
    IUIAutomationValuePattern = object()


class _SeqEl:
    def __init__(self, runtime_id, automation_id, name, pid=4321, enabled=True,
                 invoke=True, value_readonly=None):
        self._rt = list(runtime_id)
        self.CurrentAutomationId = automation_id
        self.CurrentName = name
        self.CurrentProcessId = pid
        self.CurrentIsEnabled = enabled
        self._invoke = invoke
        self._value_readonly = value_readonly
        self.invoke_pattern = _FakeInvokePattern()
        self.value_pattern = (_FakeValuePattern(value_readonly)
                              if value_readonly is not None else None)

    def GetRuntimeId(self):
        return tuple(self._rt)

    def GetCurrentPattern(self, pid):
        if pid == _SeqUIA.UIA_InvokePatternId and self._invoke:
            return _FakeRaw(self.invoke_pattern)
        if pid == _SeqUIA.UIA_ValuePatternId and self.value_pattern is not None:
            return _FakeRaw(self.value_pattern)
        return None


class _SeqWindow:
    CurrentClassName = "ApplicationFrameWindow"


def _install_revalidation_world(monkeypatch, el, *, image="calculatorapp.exe",
                                create_time="2026-10-04 09:00:00", tabs=1):
    """Mock every helper _revalidate_reference reaches so the given element is
    the live target. By default everything matches the token minted by _fields()."""
    monkeypatch.setattr(di, "_uia", lambda: (object(), _SeqUIA))
    monkeypatch.setattr(di, "_resolve_window_by_hwnd", lambda iuia, UIA, hwnd: _SeqWindow())
    monkeypatch.setattr(di, "_count_tab_items", lambda iuia, UIA, window: tabs)
    monkeypatch.setattr(di, "_find_element", lambda iuia, UIA, window, autoid, name: el)
    monkeypatch.setattr(di, "_owning_image", lambda e: image)
    monkeypatch.setattr(di, "_resolve_image", lambda pid: image)
    monkeypatch.setattr(di, "_process_create_time", lambda pid: create_time)
    monkeypatch.setattr(di, "_is_password", lambda UIA, e: False)
    monkeypatch.setattr("app.desktop_input_safety.is_input_target_hard_denied",
                        lambda img, wc=None: (False, ""))


def test_revalidation_succeeds_when_everything_matches(monkeypatch):
    tok = di.make_reference(_fields())
    el = _SeqEl([42, 7, 3], "num7Button", "Seven")
    _install_revalidation_world(monkeypatch, el)
    got_el, pattern, label = di._revalidate_reference(tok, kind="invoke")
    assert got_el is el
    assert "Seven" in label and "Calculator" in label
    pattern.Invoke()
    assert el.invoke_pattern.invoked == 1


def test_revalidation_rejects_stale_runtime_id(monkeypatch):
    tok = di.make_reference(_fields(runtime_id=[42, 7, 3]))
    el = _SeqEl([99, 99, 99], "num7Button", "Seven")  # RuntimeId differs
    _install_revalidation_world(monkeypatch, el)
    with pytest.raises(di.TargetElementChanged) as exc:
        di._revalidate_reference(tok, kind="invoke")
    assert "runtimeid" in str(exc.value).lower()


def test_revalidation_rejects_altered_live_name(monkeypatch):
    tok = di.make_reference(_fields(name="Seven"))
    el = _SeqEl([42, 7, 3], "num7Button", "Eight")  # live Name no longer matches token
    _install_revalidation_world(monkeypatch, el)
    with pytest.raises(di.TargetElementChanged) as exc:
        di._revalidate_reference(tok, kind="invoke")
    assert "name" in str(exc.value).lower()


def test_revalidation_rejects_altered_live_automation_id(monkeypatch):
    tok = di.make_reference(_fields(automation_id="num7Button"))
    el = _SeqEl([42, 7, 3], "num8Button", "Seven")  # live AutomationId differs
    _install_revalidation_world(monkeypatch, el)
    with pytest.raises(di.TargetElementChanged) as exc:
        di._revalidate_reference(tok, kind="invoke")
    assert "automationid" in str(exc.value).lower()


def test_revalidation_rejects_changed_owning_process(monkeypatch):
    tok = di.make_reference(_fields(process_image="calculatorapp.exe"))
    el = _SeqEl([42, 7, 3], "num7Button", "Seven")
    _install_revalidation_world(monkeypatch, el, image="someotherapp.exe")
    with pytest.raises(di.TargetElementChanged) as exc:
        di._revalidate_reference(tok, kind="invoke")
    assert "owning process" in str(exc.value).lower()


def test_revalidation_rejects_replaced_process_create_time(monkeypatch):
    tok = di.make_reference(_fields(element_create_time="2026-10-04 09:00:00"))
    el = _SeqEl([42, 7, 3], "num7Button", "Seven")
    _install_revalidation_world(monkeypatch, el, create_time="2026-10-04 11:11:11")
    with pytest.raises(di.TargetElementChanged) as exc:
        di._revalidate_reference(tok, kind="invoke")
    assert "creation time" in str(exc.value).lower()


# ---------------------------------------------------------------------------
# Action hash changes when the sequence is tampered (binds to approval)
# ---------------------------------------------------------------------------
def _hash_for(actions):
    return calculate_action_hash(
        task_id="task_x",
        tool_name="run_ui_sequence",
        capability="desktop_input",
        risk_level="critical",
        arguments={"actions": actions},
    )


def test_action_hash_changes_on_reorder_remove_add_and_text_edit():
    a = {"reference": "refA", "action": "invoke"}
    b = {"reference": "refB", "action": "invoke"}
    c = {"reference": "refC", "action": "setvalue", "text": "7+7"}
    base = [a, b, c]
    h = _hash_for(base)

    assert _hash_for([b, a, c]) != h, "reorder must change the hash"
    assert _hash_for([a, b]) != h, "removing an entry must change the hash"
    assert _hash_for([a, b, c, {"reference": "refD", "action": "invoke"}]) != h, \
        "adding an entry must change the hash"
    c2 = {"reference": "refC", "action": "setvalue", "text": "8+8"}
    assert _hash_for([a, b, c2]) != h, "editing an entry's text must change the hash"
    # Same content -> same hash (so a legitimately-unchanged plan still matches).
    assert _hash_for([dict(a), dict(b), dict(c)]) == h


# ---------------------------------------------------------------------------
# run_sequence orchestration: cap, partial completion, budgets, deadline
# (revalidation itself is mocked here to isolate the sequencing logic)
# ---------------------------------------------------------------------------
def _ok_revalidator():
    """Returns a _revalidate_reference stand-in that always succeeds, plus a
    record of how many times it ran."""
    calls = {"n": 0}
    pat = _FakeInvokePattern()

    def fake(token, kind):
        calls["n"] += 1
        if kind == "setvalue":
            return object(), _FakeValuePattern(), f"field<{token}>"
        return object(), pat, f"button<{token}>"

    return fake, calls


def test_run_sequence_refuses_over_the_cap_without_truncating(monkeypatch):
    fake, calls = _ok_revalidator()
    monkeypatch.setattr(di, "_revalidate_reference", fake)
    too_many = [{"reference": f"r{i}", "action": "invoke"}
                for i in range(di.MAX_SEQUENCE_ENTRIES + 1)]
    with pytest.raises(di.SequenceTooLong) as exc:
        di.run_sequence(too_many)
    assert str(di.MAX_SEQUENCE_ENTRIES) in str(exc.value)
    assert calls["n"] == 0, "nothing may be validated or acted on when refused"


def test_run_sequence_at_the_cap_is_allowed(monkeypatch):
    fake, calls = _ok_revalidator()
    monkeypatch.setattr(di, "_revalidate_reference", fake)
    exactly = [{"reference": f"r{i}", "action": "invoke"}
               for i in range(di.MAX_SEQUENCE_ENTRIES)]
    res = di.run_sequence(exactly)
    assert res["success"] is True
    assert res["entries_executed"] == di.MAX_SEQUENCE_ENTRIES
    assert calls["n"] == di.MAX_SEQUENCE_ENTRIES


def test_run_sequence_partial_completion_reports_exact_entries(monkeypatch):
    # Entry 2 (index 1) fails re-validation; entries 1 runs, 3 never does.
    pat = _FakeInvokePattern()

    def fake(token, kind):
        if token == "BAD":
            raise di.TargetElementChanged("the referenced element is gone")
        return object(), pat, f"button<{token}>"

    monkeypatch.setattr(di, "_revalidate_reference", fake)
    actions = [
        {"reference": "ok1", "action": "invoke"},
        {"reference": "BAD", "action": "invoke"},
        {"reference": "ok3", "action": "invoke"},
    ]
    res = di.run_sequence(actions)
    assert res["success"] is False
    assert res["entries_total"] == 3
    assert res["entries_executed"] == 1
    assert res["stopped_at_step"] == 2
    assert res["completed"] == ["Pressed button<ok1>"]
    assert "Stopped at step 2" in res["message"]
    assert pat.invoked == 1, "only the first entry should have acted"


def test_run_sequence_stops_at_tool_call_budget(monkeypatch):
    fake, calls = _ok_revalidator()
    monkeypatch.setattr(di, "_revalidate_reference", fake)
    actions = [{"reference": f"r{i}", "action": "invoke"} for i in range(5)]
    # Only 2 tool calls remain in the task's budget.
    res = di.run_sequence(actions, max_entries_by_calls=2)
    assert res["success"] is False
    assert res["entries_executed"] == 2
    assert res["stopped_at_step"] == 3
    assert "tool-call limit" in res["message"]
    assert calls["n"] == 2


def test_run_sequence_stops_at_deadline(monkeypatch):
    # First entry runs; a monkeypatched clock then jumps past the budget so
    # the check before entry 2 stops the sequence.
    fake, calls = _ok_revalidator()
    monkeypatch.setattr(di, "_revalidate_reference", fake)
    monkeypatch.setattr(di.time, "sleep", lambda s: None)

    ticks = iter([0.0, 0.0, 999.0, 999.0, 999.0])

    def fake_perf():
        try:
            return next(ticks)
        except StopIteration:
            return 999.0

    monkeypatch.setattr(di.time, "perf_counter", fake_perf)
    actions = [{"reference": f"r{i}", "action": "invoke"} for i in range(4)]
    res = di.run_sequence(actions, time_budget_s=1.0)
    assert res["success"] is False
    assert "time limit" in res["message"]
    assert res["entries_executed"] < 4


def test_run_sequence_setvalue_requires_literal_text(monkeypatch):
    fake, _ = _ok_revalidator()
    monkeypatch.setattr(di, "_revalidate_reference", fake)
    res = di.run_sequence([{"reference": "r", "action": "setvalue"}])  # no text
    assert res["success"] is False
    assert "requires literal 'text'" in res["message"]


# ---------------------------------------------------------------------------
# The approval card label comes from the signed token, never planner text
# ---------------------------------------------------------------------------
def test_describe_reference_renders_from_token_not_planner_text():
    tok = di.make_reference(_fields(name="Seven", app_label="Calculator"))
    desc = di.describe_reference(tok)
    assert desc["name"] == "Seven"
    assert desc["app_label"] == "Calculator"
    # Even if a planner smuggled a different 'name' alongside the reference in
    # the action dict, describe_reference only ever reads the signed token.
    assert desc["control_type"] == "button"


def test_describe_reference_of_forged_token_is_empty():
    assert di.describe_reference("garbage.token") == {}
