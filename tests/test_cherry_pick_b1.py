"""
B1 cherry-pick (docs/proposal_branch.md, section 1 and the B1 exit criteria).

The user unticks plan steps; code works out what else must be unticked; the
server re-checks the selection, re-previews only the ticked steps and puts a
new card through the Execution Boundary, so every remaining step is still
approved by its own hash. Unticked steps never run and are logged as
"skipped by you". Fakes only; no network, no Groq.
"""

import os
import random

import pytest

from app import activity_log, card_view, plan_deps, preview
from app.agent_runtime import PlanSelectionError
from app.approval_manager import ApprovalChannelError
from tests.test_file_ops_s3 import FakeBin, fake_bin  # noqa: F401  (fixture)
from tests.test_ledger_r1 import PlanLLM, step  # noqa: F401
from tests.test_preview_r3 import cleanup_plan, plan_task, pstack  # noqa: F401  (fixture)
from tests.test_rewind_r2 import stack  # noqa: F401  (fixture)
from tests.test_system_control_s2 import FakeDesk, desk  # noqa: F401  (fixture)


def card_of(s, task):
    return s["mgr"].get_request(task.pending_approval_id).arguments


def select(s, task, selected, channel="click", digest=None):
    card = card_of(s, task)
    return s["host"].select_plan_steps(task.pending_approval_id, selected, digest or card["digest"], channel)


def audit_rows(task_id):
    return [e for e in activity_log.list_entries() if e.get("task_id") == task_id]


@pytest.fixture(autouse=True)
def scratch_audit(tmp_path, monkeypatch):
    monkeypatch.setattr(activity_log, "LOG_PATH", str(tmp_path / "audit.json"))


# ═══ the dependency graph ═══════════════════════════════════════════════
def rows_of(s, steps, goal="tidy into docs"):
    task = plan_task(s, goal, steps)
    return task, card_of(s, task)["steps"]


def test_dependencies_of_the_cleanup_plan(pstack):
    task, rows = rows_of(pstack, cleanup_plan(pstack["work"]))
    # 1 create Docs; 2 move a -> Docs; 3 move b -> Docs; 4 rename c -> c-final; 5 create Docs/a (2).txt; 6 recycle c-final
    assert plan_deps.requires(rows) == {1: [], 2: [1], 3: [1], 4: [], 5: [1], 6: [4]}
    req = plan_deps.requires(rows)
    assert plan_deps.toggle({1, 2, 3, 4, 5, 6}, 1, False, req) == ({4, 6}, [2, 3, 5])
    assert plan_deps.toggle({4}, 5, True, req) == ({1, 4, 5}, [1])
    assert plan_deps.toggle({1, 2, 3, 4, 5, 6}, 6, False, req) == ({1, 2, 3, 4, 5}, [])
    assert plan_deps.untick_message([2, 3, 5], 1, rows) == "Also unticked: steps 2, 3 and 5 (they need step 1)."
    assert plan_deps.tick_message([1], 5) == "Also ticked: step 1 (step 5 needs it)."


def test_selection_problems_are_named():
    rows = [{"n": 1, "decision": "asks", "summary": "create folder Docs", "change": {"kind": "dir_create", "path": "C:\\w\\Docs"}},
            {"n": 2, "decision": "asks", "change": {"kind": "move", "source": "C:\\w\\a", "path": "C:\\w\\Docs\\a"}},
            {"n": 3, "decision": "refused", "change": {"kind": "problem", "problem": "x"}}]
    assert plan_deps.problems(rows, [2]) == ["Step 2 needs step 1 (create folder Docs), which isn't ticked."]
    assert plan_deps.problems(rows, []) == ["Tick at least one step, or press Cancel."]
    assert plan_deps.problems(rows, [1, 9]) == ["Step 9 isn't on this card."]
    assert plan_deps.problems(rows, [1, 3]) == ["Step 3 is refused, so it can't be ticked."]
    assert plan_deps.problems(rows, [True]) == ["Step numbers must be whole numbers."]
    assert plan_deps.problems(rows, ["1"]) == ["Step numbers must be whole numbers."]
    assert plan_deps.problems(rows, [1, 1, 2]) == ["A step was sent twice."]
    assert plan_deps.problems(rows, [1, 2]) == []
    assert plan_deps.selectable(rows) == [1, 2]


def test_decided_after_window_and_setting_dependencies():
    rows = [{"n": 1, "decision": "asks", "change": {"kind": "read"}},
            {"n": 2, "decision": "later", "decided_after": 1, "change": {"kind": "decided_later", "tentative": {
                "kind": "move", "source": "C:\\w\\a", "path": "C:\\w\\b"}}},
            {"n": 3, "decision": "asks", "change": {"kind": "window", "window_id": 7}},
            {"n": 4, "decision": "asks", "change": {"kind": "focus", "window_id": 7}},
            {"n": 5, "decision": "asks", "change": {"kind": "setting", "setting": "wifi"}},
            {"n": 6, "decision": "asks", "change": {"kind": "setting", "setting": "wifi"}},
            {"n": 7, "decision": "asks", "change": {"kind": "setting", "setting": "bluetooth"}}]
    assert plan_deps.requires(rows) == {1: [], 2: [1], 3: [], 4: [3], 5: [], 6: [5], 7: []}


def _brute_closure(rows, selected):
    """Fixed point straight from the rule, independent of plan_deps' graph."""
    def inside(p, b):
        p, b = os.path.normcase(os.path.normpath(p)), os.path.normcase(os.path.normpath(b))
        return p == b or p.startswith(b.rstrip("\\") + "\\")
    live = {r["n"]: r for r in rows if r.get("decision") != "refused"}

    def ps(r):
        c = (r.get("change") or {}).get("tentative") or r.get("change") or {}
        return [c[k] for k in ("source", "path") if isinstance(c.get(k), str)]
    out = set(selected)
    while True:
        add = {a for b in out for a in live if a < b and (
            live[b].get("decided_after") == a or any(inside(x, y) for x in ps(live[b]) for y in ps(live[a])))}
        if add <= out:
            return out
        out |= add


# ═══ approving a selection ══════════════════════════════════════════════
def test_untick_the_last_step_the_rest_runs_on_one_click(pstack):
    s, w = pstack, pstack["work"]
    task = plan_task(s, "tidy into docs", cleanup_plan(w))
    first = task.pending_approval_id
    out = select(s, task, [1, 2, 3, 4, 5])
    assert out["approved"] and out["changes"] == [] and out["skipped"] == [6]
    new = s["mgr"].get_request(out["approval_id"])
    assert new.tool_name == "approve_plan" and new.status.value == "approved" and new.channel == "click"
    assert new.arguments["selected"] == [1, 2, 3, 4, 5] and new.arguments["of"] == 6
    assert s["mgr"].get_request(first).status.value == "denied"                        # the old card is gone
    assert s["host"].get_task(task.task_id).pending_approval_id == out["approval_id"]

    done = s["host"].resume_task(task.task_id, out["approval_id"])
    assert done.status.value == "completed", done.error
    assert (w / "c-final.txt").exists()                                # step 6 (recycle) never ran
    assert (w / "Docs" / "a.txt").exists() and (w / "Docs" / "a (2).txt").read_text() == "clash"
    inner = [r for r in s["mgr"].list_requests(task_id=task.task_id) if not r.tool_name.startswith("approve_plan")]
    assert sorted(r.tool_name for r in inner) == ["create_file", "create_folder", "move_file", "move_file", "rename_file"]
    assert all(r.status.value == "consumed" and r.channel == "click" for r in inner)      # each its own hash
    assert not any(r.tool_name == "recycle_file" for r in inner)
    skipped = [e for e in audit_rows(task.task_id) if e["result_status"] == "skipped_by_user"]
    assert [(e["tool_name"], e["human_decision"], e["approval_channel"]) for e in skipped] == [
        ("recycle_file", "skipped", "click")]
    from app import ledger
    rows = [r for r in ledger.timeline(task_id=task.task_id) if r["result"] == "skipped_by_user"]
    assert len(rows) == 1 and rows[0]["undo_state"] != "undoable" and rows[0]["summary"] is None


def test_unticking_changes_a_prediction_so_the_new_card_waits(pstack):
    s, w = pstack, pstack["work"]
    task = plan_task(s, "tidy into docs", cleanup_plan(w))
    first = task.pending_approval_id
    out = select(s, task, [1, 3, 4, 5, 6])          # no "move a.txt into Docs": step 5 is now Docs/a.txt
    assert not out["approved"]
    assert out["changes"] == ["Step 5: now Docs/a.txt (was Docs/a (2).txt)."]
    new = s["mgr"].get_request(out["approval_id"])
    assert new.status.value == "pending" and new.arguments["changed_by_selection"] == out["changes"]
    view = card_view.build(new.to_dict())
    assert view["changes"] == out["changes"] and view["changes_title"] == "Changed because of the steps you unticked"
    assert [st["n"] for st in view["steps"]] == [1, 3, 4, 5, 6]               # the numbers the user saw
    assert view["notes"][0] == "You ticked 5 of 6 steps. Unticked, so they won't run: step 2."
    assert view["title"] == "ARK wants to make 5 changes"
    from app.local_agent import LocalAgentError
    with pytest.raises(LocalAgentError, match="different approval"):
        s["host"].resume_task(task.task_id, first)                           # the old card can't run anything
    s2 = s["host"].get_task(task.task_id)
    assert s2.status.value == "waiting_for_approval" and s2.pending_approval_id == out["approval_id"]
    s["mgr"].approve(out["approval_id"], channel="click")
    done = s["host"].resume_task(task.task_id, out["approval_id"])
    assert done.status.value == "completed", done.error
    assert (w / "a.txt").exists() and (w / "Docs" / "a.txt").read_text() == "clash"
    assert s2.task_id == task.task_id


def test_ticking_everything_is_the_ordinary_approval(pstack):
    s, w = pstack, pstack["work"]
    task = plan_task(s, "tidy into docs", cleanup_plan(w))
    out = select(s, task, [1, 2, 3, 4, 5, 6])
    assert out["approval_id"] == task.pending_approval_id and out["approved"]
    assert s["host"].resume_task(task.task_id, out["approval_id"]).status.value == "completed"


@pytest.mark.parametrize("selected, message", [
    ([2, 3, 4, 5, 6], "Step 2 needs step 1"),
    ([1, 2, 99], "Step 99 isn't on this card"),
    ([], "Tick at least one step"),
    ([1, 1], "sent twice"),
])
def test_bad_selections_are_rejected_and_nothing_changes(pstack, selected, message):
    s, w = pstack, pstack["work"]
    task = plan_task(s, "tidy into docs", cleanup_plan(w))
    with pytest.raises(PlanSelectionError, match=message):
        select(s, task, selected)
    assert s["mgr"].get_request(task.pending_approval_id).status.value == "pending"
    assert s["host"].get_task(task.task_id).pending_approval_id == task.pending_approval_id
    assert all(st.status != "skipped" for st in task.result.plan.steps)


def test_stale_digest_voice_and_answered_cards_are_rejected(pstack):
    s, w = pstack, pstack["work"]
    task = plan_task(s, "tidy into docs", cleanup_plan(w))
    with pytest.raises(PlanSelectionError, match="changed since you ticked"):
        select(s, task, [1, 2], digest="0" * 16)
    with pytest.raises(PlanSelectionError, match="can't be done by voice"):
        select(s, task, [1, 2], channel="voice")
    first = task.pending_approval_id
    other = plan_task(s, "tidy something else", cleanup_plan(w)[:3])
    with pytest.raises(PlanSelectionError, match="changed since you ticked"):      # replayed onto another plan
        s["host"].select_plan_steps(other.pending_approval_id, [1, 2], card_of(s, task)["digest"], "click")
    s["mgr"].deny(first, reason="no")
    from app.local_agent import LocalAgentError
    with pytest.raises((PlanSelectionError, LocalAgentError)):
        select(s, task, [1, 2])


def test_a_refused_step_cannot_be_ticked(pstack):
    s, w = pstack, pstack["work"]
    plan = cleanup_plan(w)[:3] + [step("move_file", source=str(w / "missing.txt"), destination=str(w / "Docs"))]
    task = plan_task(s, "tidy into docs", plan)
    rows = card_of(s, task)["steps"]
    assert rows[3]["decision"] == "refused"
    with pytest.raises(PlanSelectionError, match="Step 4 is refused"):
        select(s, task, [1, 2, 4])
    out = select(s, task, [1, 2])
    assert out["skipped"] == [3]                    # step 4 is refused, not "skipped by you"


def test_click_only_cards_stay_click_only(pstack):
    s, w = pstack, pstack["work"]
    from app.tool_registry import NativeTool, ToolDefinition
    s["runtime"].tool_registry.register(NativeTool(ToolDefinition(
        "launch_portal", "d", {"type": "object", "properties": {"url": {"type": "string"}}, "required": ["url"]},
        capability="desktop.open_url", risk_level="high"), lambda a: "ok"))
    task = plan_task(s, "sort the work folder, then the next thing",
                     cleanup_plan(w)[:3] + [step("launch_portal", url="https://example.com")])
    assert s["mgr"].get_request(task.pending_approval_id).tool_name == "approve_plan_click"
    out = select(s, task, [1, 2, 4])
    new = s["mgr"].get_request(out["approval_id"])
    assert new.tool_name == "approve_plan_click" and new.required_channel == "click"
    assert out["approved"] and new.channel == "click"


def test_click_only_narrowed_card_that_waits_refuses_voice(pstack):
    s, w = pstack, pstack["work"]
    from app.tool_registry import NativeTool, ToolDefinition
    s["runtime"].tool_registry.register(NativeTool(ToolDefinition(
        "launch_portal", "d", {"type": "object", "properties": {"url": {"type": "string"}}, "required": ["url"]},
        capability="desktop.open_url", risk_level="high"), lambda a: "ok"))
    task = plan_task(s, "sort the work folder, then the next thing",
                     cleanup_plan(w)[:5] + [step("launch_portal", url="https://example.com")])
    out = select(s, task, [1, 3, 4, 5, 6])          # a prediction changes: the new card waits
    assert not out["approved"]
    with pytest.raises(ApprovalChannelError):
        s["mgr"].approve(out["approval_id"], channel="voice")


def test_rewind_after_a_partial_plan_ignores_skipped_steps(pstack):
    s, w = pstack, pstack["work"]
    task = plan_task(s, "tidy into docs", cleanup_plan(w))
    out = select(s, task, [1, 2, 3, 4, 5])
    s["host"].resume_task(task.task_id, out["approval_id"])
    from app import rewind
    c = rewind.card(rewind.build_plan({"scope": "request", "task_id": task.task_id}))
    assert len(c["restore"]) == 5 and not any("Recycled" in x for x in c["restore"])
    assert c["skip"] == [] and c["cannot_undo"] == []          # the unticked step isn't a failure or irreversible


# ═══ through the API (window and overlay routes) ═════════════════════════
@pytest.fixture
def agent_api(pstack):
    from fastapi import FastAPI
    from starlette.testclient import TestClient
    from app.agent_communication import create_agent_api_router
    app = FastAPI()
    app.include_router(create_agent_api_router(pstack["host"]))
    return TestClient(app)


def test_agent_route_selects_and_refuses_voice(pstack, agent_api):
    s, w = pstack, pstack["work"]
    task = plan_task(s, "tidy into docs", cleanup_plan(w))
    card = card_of(s, task)
    url = f"/api/v1/agent/approvals/{task.pending_approval_id}/approve-selection"
    r = agent_api.post(url, json={"selected": [1, 2, 3], "digest": card["digest"], "channel": "voice"})
    assert r.status_code == 403 and "voice" in r.json()["detail"]
    r = agent_api.post(url, json={"selected": [2, 3], "digest": card["digest"], "channel": "click"})
    assert r.status_code == 400 and "needs step 1" in r.json()["detail"]
    r = agent_api.post(url, json={"selected": [1, 2, 3, 4, 5], "digest": card["digest"], "channel": "click"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["approved"] and body["approval"]["card_view"]["kind"] == "plan" and body["skipped"] == [6]
    assert body["approval"]["status"] == "approved"


def test_window_route_selects(pstack, monkeypatch):
    from fastapi import FastAPI
    from starlette.testclient import TestClient
    import api.settings_api as sa
    s, w = pstack, pstack["work"]
    monkeypatch.setattr(sa, "_HOST", s["host"])
    monkeypatch.setattr(sa, "_require_window", lambda *a, **k: None)
    app = FastAPI()
    app.include_router(sa.router)
    client = TestClient(app)
    task = plan_task(s, "tidy into docs", cleanup_plan(w))
    card = card_of(s, task)
    prefix = next(r.path for r in sa.router.routes if r.path.endswith("/approve-selection")).split("/approvals")[0]
    r = client.post(f"{prefix}/approvals/{task.pending_approval_id}/approve-selection",
                    json={"selected": [1, 2, 3, 4, 5], "digest": card["digest"]}, headers={"X-ARK-Settings": "1"})
    assert r.status_code == 200, r.text
    assert r.json()["approved"] and s["mgr"].get_request(r.json()["approval_id"]).channel == "click"


# ═══ card view and intent rule groups ═══════════════════════════════════
def test_card_view_has_checkbox_data(pstack):
    s, w = pstack, pstack["work"]
    task = plan_task(s, "tidy into docs", cleanup_plan(w))
    v = card_view.build(s["mgr"].get_request(task.pending_approval_id).to_dict())
    assert v["selectable"] and v["total"] == 6 and v["digest"] == card_of(s, task)["digest"]
    assert [st["requires"] for st in v["steps"]] == [[], [1], [1], [], [1], [4]]
    assert all(st["selectable"] for st in v["steps"])


def test_intent_plans_get_one_checkbox_per_rule(pstack):
    import json as _json
    from tests.test_r36_intent import FILES, GOOD, IntentLLM, make
    s = pstack
    llm = IntentLLM(s["llm"])
    s["runtime"]._llm = llm
    folder = make(s["work"].parent / "mess", FILES)
    llm.intents["clean up the test folder"] = GOOD
    task = s["host"].submit_task("clean up the test folder", context={"folder": str(folder)})
    req = s["mgr"].get_request(task.pending_approval_id)
    v = card_view.build(req.to_dict())
    groups = {g["k"]: g["steps"] for g in v["rule_groups"]}
    rows = req.arguments["steps"]
    assert groups[2] == [r["n"] for r in rows if r.get("rule") == 2]          # the Documents folder + 3 moves
    assert [rows[n - 1]["tool"] for n in groups[2]] == ["create_folder", "move_file", "move_file", "move_file"]
    assert all(r.get("rule") for r in rows)
    assert not any(n.startswith("Planned from these rules") for n in v["notes"])   # the checkboxes are the rules
    assert _json.dumps(v)                                                   # serialisable


# ═══ property test: random plans, random selections ═════════════════════
FILE_OPS = ("create_file", "create_folder", "copy_file", "move_file", "rename_file", "recycle_file")


def _random_plan(root, rnd):
    from tests.rewind_harness import _literal_step
    overlay = preview.World()
    plan = []
    for i in range(rnd.randint(4, 12)):
        op = (rnd.choice(FILE_OPS), rnd.randint(0, 50), rnd.randint(0, 50))
        st = _literal_step(overlay, root, op, i)
        if st is None:
            continue
        preview.dry_run(st[0], st[1], overlay)
        plan.append(step(st[0], **st[1]))
    return plan


def _tree(root):
    out = {}
    for base, dirs, files in os.walk(root):
        for d in dirs:
            out[os.path.relpath(os.path.join(base, d), root)] = ("dir", None)
        for f in files:
            p = os.path.join(base, f)
            out[os.path.relpath(p, root)] = ("file", os.path.getsize(p))
    return out


@pytest.mark.timeout(600)
def test_property_random_plans_and_selections(pstack, tmp_path, monkeypatch):
    s = pstack
    rnd = random.Random(20261221)
    stats = {"plans": 0, "selections": 0, "auto": 0, "reasked": 0, "rejected_open": 0, "steps": 0,
             "predicted": 0, "matched": 0, "skipped": 0}
    calls, misses = [], []
    real = s["runtime"]._execute_via_boundary

    def spy(plan, tool, args, ctx):
        root = getattr(spy, "root", None)
        before = preview_snapshot(root) if root and not tool.startswith("approve_plan") else None
        res = real(plan, tool, args, ctx)
        if before is not None and res.success:
            calls.append((tool, args, before, preview_snapshot(root)))
        return res
    from tests.rewind_harness import kind_snapshot as preview_snapshot
    monkeypatch.setattr(s["runtime"], "_execute_via_boundary", spy)

    for k in range(40):
        root = tmp_path / f"w{k}"
        (root / "sub" / "deep").mkdir(parents=True)
        for name, text in (("a.txt", "alpha"), ("b.log", "bravo!"), ("sub/c.txt", "charlie"), ("sub/deep/d.md", "dd")):
            (root / name).write_text(text, encoding="utf-8")
        plan = _random_plan(str(root), rnd)
        if len(plan) < 2:
            continue
        task = plan_task(s, f"batch {k} file shuffle", plan)
        if task.status.value != "waiting_for_approval" or not task.result.plan.steps[0].tool_name.startswith("approve_plan"):
            continue
        rows = card_of(s, task)["steps"]
        tick = plan_deps.selectable(rows)
        if len(tick) < 2:
            s["mgr"].deny(task.pending_approval_id, reason="too small")
            continue
        stats["plans"] += 1
        req = plan_deps.requires(rows)
        # (a) the graph's closure equals a brute-force fixed point, for random seeds
        for _ in range(5):
            seed = rnd.sample(tick, rnd.randint(1, len(tick)))
            assert plan_deps.closure(seed, req) == _brute_closure(rows, seed), (rows, seed)
        # (e) an open (not closed) selection is rejected
        open_sel = [n for n in tick if req.get(n)]
        if open_sel:
            n = open_sel[0]
            bad = [m for m in tick if m != req[n][0]]
            with pytest.raises(PlanSelectionError, match="needs step"):
                select(s, task, bad)
            stats["rejected_open"] += 1
        # a random closed selection: untick some, the card unticks their dependents
        sel = set(tick)
        for n in rnd.sample(tick, rnd.randint(1, max(1, len(tick) // 2))):
            sel, _ = plan_deps.toggle(sel, n, False, req)
        if not sel:
            sel = {tick[0]} | plan_deps.closure([tick[0]], req)
        sel = sorted(sel)
        assert plan_deps.problems(rows, sel) == []
        old = {r["n"]: r for r in rows}
        out = select(s, task, sel)
        stats["selections"] += 1
        new_card = s["mgr"].get_request(out["approval_id"]).arguments
        # soundness: no selected step becomes refused or acts on another source than on the full card
        if sel != tick:
            for r in new_card["steps"]:
                was = old[r["n"]]
                assert not (r["decision"] == "refused" and was["decision"] != "refused"), (r, was)
                src = lambda c: (c.get("tentative") or c).get("source")  # noqa: E731
                assert src(r["change"]) == src(was["change"]), (r, was)
        if not out["approved"]:
            stats["reasked"] += 1
            s["mgr"].approve(out["approval_id"], channel="click")
        else:
            stats["auto"] += 1
        calls.clear()
        spy.root = str(root)
        done = s["host"].resume_task(task.task_id, out["approval_id"])
        spy.root = None
        assert done.status.value == "completed", done.error
        body = [st for st in done.result.plan.steps if not st.tool_name.startswith("approve_plan")]
        ran = [i for i, st in enumerate(body, 1) if st.status == "completed"]
        run_rows = {r["n"]: r for r in new_card["steps"]}
        expected_run = [n for n in sel if run_rows[n]["decision"] != "refused"]
        # (b) exactly the ticked steps ran (minus any the narrowed card refused), nothing else
        assert ran == expected_run, (ran, sel)
        stats["steps"] += len(ran)
        # (c) every executed step consumed its own approval, bound to its hash, with the click channel
        inner = [r for r in s["mgr"].list_requests(task_id=task.task_id) if not r.tool_name.startswith("approve_plan")]
        consumed = [r for r in inner if r.status.value == "consumed"]
        assert len(consumed) == len(ran) and all(r.channel == "click" for r in consumed)
        for i in ran:
            st = body[i - 1]
            assert any(r.tool_name == st.tool_name and r.arguments == st.arguments for r in consumed)
        # (d) unticked steps never ran and are logged "skipped by you"
        skipped = sorted(set(tick) - set(sel))
        assert all(body[i - 1].status == "skipped" for i in skipped)
        logged = [e for e in audit_rows(task.task_id) if e["result_status"] == "skipped_by_user"]
        assert len(logged) == len(skipped)
        stats["skipped"] += len(skipped)
        # (f) subset re-preview accuracy: each executed step's predicted change vs what happened
        assert len(calls) == len(ran)
        for (tool, args, before, after), i in zip(calls, ran):   # in execution order (a plan can repeat a step)
            st = body[i - 1]
            assert (st.tool_name, st.arguments) == (tool, args)
            exp_add, exp_gone = preview.expected_delta(st.preview_change, str(root))
            act_add, act_gone = preview.actual_delta(before, after)
            stats["predicted"] += 1
            ok = exp_add == act_add and exp_gone == act_gone
            stats["matched"] += int(ok)
            if not ok:
                misses.append({"plan": k, "tool": tool, "args": args, "predicted": st.preview_change,
                               "expected_add": exp_add, "actual_add": act_add,
                               "expected_gone": sorted(exp_gone), "actual_gone": sorted(act_gone),
                               "selected": sel, "rows": [(r["n"], r["tool"], r["decision"]) for r in rows]})

    print("\nB1 property:", stats)
    for m in misses:
        print("MISS", m)
    assert stats["plans"] >= 25 and stats["selections"] == stats["plans"]
    assert stats["reasked"] > 0 and stats["auto"] > 0 and stats["rejected_open"] > 0
    assert stats["predicted"] == stats["steps"] and stats["matched"] == stats["predicted"]


# ═══ the window's tick logic matches the server's ═══════════════════════
REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TS = os.path.join(REPO, "frontend", "src", "utils", "planSelection.ts")
TSC = os.path.join(REPO, "frontend", "node_modules", "typescript", "lib", "typescript.js")


def _random_graph(rnd, n):
    return {i: sorted(rnd.sample(range(1, i), rnd.randint(0, min(3, i - 1)))) for i in range(1, n + 1)}


def test_typescript_toggle_matches_python_on_random_graphs(tmp_path):
    import json
    import shutil
    import subprocess
    node = shutil.which("node")
    if not node or not os.path.exists(TSC):
        pytest.skip("node or the frontend's typescript isn't installed")
    rnd = random.Random(7)
    cases = []
    for _ in range(300):
        n = rnd.randint(1, 14)
        req = _random_graph(rnd, n)
        sel = sorted(rnd.sample(range(1, n + 1), rnd.randint(0, n)))
        k, on = rnd.randint(1, n), rnd.random() < 0.5
        new, changed = plan_deps.toggle(sel, k, on, req)
        msg = plan_deps.tick_message(changed, k) if on else plan_deps.untick_message(changed, k, [])
        cases.append({"req": {str(a): b for a, b in req.items()}, "sel": sel, "n": k, "on": on,
                      "want": [sorted(new), changed, msg]})
    script = tmp_path / "run.js"
    script.write_text(f"""
const ts = require({json.dumps(TSC)});
const fs = require('fs');
const src = fs.readFileSync({json.dumps(TS)}, 'utf8');
const js = ts.transpileModule(src, {{ compilerOptions: {{ module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2019 }} }}).outputText;
const m = {{ exports: {{}} }};
new Function('module', 'exports', js)(m, m.exports);
const sel = m.exports;
const cases = JSON.parse(fs.readFileSync(process.argv[2], 'utf8'));
let bad = [];
cases.forEach((c, i) => {{
  const req = {{}};
  for (const k of Object.keys(c.req)) req[Number(k)] = c.req[k];
  const [next, changed] = sel.toggle(c.sel, c.n, c.on, req);
  const msg = c.on ? sel.tickMessage(changed, c.n) : sel.untickMessage(changed, c.n);
  const got = [Array.from(next).sort((a, b) => a - b), changed, msg];
  if (JSON.stringify(got) !== JSON.stringify(c.want)) bad.push({{ i, got, want: c.want }});
}});
console.log(JSON.stringify({{ n: cases.length, bad: bad.slice(0, 3), nbad: bad.length }}));
""", encoding="utf-8")
    data = tmp_path / "cases.json"
    data.write_text(json.dumps(cases), encoding="utf-8")
    out = subprocess.run([node, str(script), str(data)], capture_output=True, text=True, timeout=120)
    assert out.returncode == 0, out.stderr
    res = json.loads(out.stdout.strip().splitlines()[-1])
    assert res["n"] == 300 and res["nbad"] == 0, res


def test_plan_card_component_has_checkboxes_and_no_json():
    src = open(os.path.join(REPO, "frontend", "src", "components", "PlanCard.tsx"), encoding="utf-8").read()
    assert 'type="checkbox"' in src and "Approve ${count} of ${all.length}" in src
    assert "JSON.stringify" not in src and "untickMessage" in src
    api = open(os.path.join(REPO, "frontend", "src", "services", "api.ts"), encoding="utf-8").read()
    assert "/approve-selection" in api and "'X-ARK-Settings': '1'" in api


# ═══ the overlay and the assistant ══════════════════════════════════════
def _cleanup_view(pstack):
    task = plan_task(pstack, "tidy into docs", cleanup_plan(pstack["work"]))
    req = pstack["mgr"].get_request(task.pending_approval_id)
    return task, req.to_dict(), card_view.build(req.to_dict())


def test_overlay_selection_state(pstack):
    from ark.assistant.overlay import requires_of, selection_state, tickable
    _, _, v = _cleanup_view(pstack)
    assert tickable(v) and requires_of(v) == {1: [], 2: [1], 3: [1], 4: [], 5: [1], 6: [4]}
    assert selection_state(v, {1, 2, 3, 4, 5, 6}) == {"approve": "Approve all 6", "selection": None, "count": 6}
    st = selection_state(v, {4, 6})
    assert st["approve"] == "Approve 2 of 6" and st["selection"] == {"selected": [4, 6], "digest": v["digest"]}
    assert not tickable({"kind": "rewind", "selectable": True})


def test_overlay_checkboxes_in_a_real_tk_window(pstack):
    tk = pytest.importorskip("tkinter")
    try:
        root = tk.Tk()
    except Exception as e:  # no display
        pytest.skip(f"no Tk display: {e}")
    root.withdraw()
    try:
        from ark.assistant.overlay import Overlay
        _, approval, v = _cleanup_view(pstack)
        ov = Overlay(root, hide_after_seconds=60)
        got = []
        ov._show_approval({**approval, "card_view": v}, lambda sel=None: got.append(sel), lambda: got.append("deny"))
        root.update()
        boxes = [w for w in ov.view_checks.winfo_children() if isinstance(w, tk.Checkbutton)]
        assert len(boxes) == 6 and ov.approve_btn.cget("text") == "Approve all 6"
        ov._tick(1, False)                                   # untick "create folder Docs"
        root.update()
        assert ov._ticked == {4, 6}
        assert ov.view_notice.cget("text") == "Also unticked: steps 2, 3 and 5 (they need step 1)."
        assert ov.approve_btn.cget("text") == "Approve 2 of 6"
        ov._tick(5, True)                                    # ticking step 5 re-ticks step 1
        assert ov._ticked == {1, 4, 5, 6} and "Also ticked: step 1" in ov.view_notice.cget("text")
        ov._approve_view()
        assert got == [{"selected": [1, 4, 5, 6], "digest": v["digest"]}]
        ov._show_approval({**approval, "card_view": v}, lambda sel=None: got.append(sel), lambda: None)
        ov._approve_view()                                    # all ticked: the ordinary approval (no selection)
        assert got[-1] is None
    finally:
        root.destroy()


def test_assistant_sends_a_selection_from_the_overlay_click(tmp_path):
    import time as _time
    from ark.assistant.controller import AssistantController
    from ark.assistant.turn_log import TurnLogger
    from tests.test_assistant_controller import FakeClient, FakeRecorder, FakeSTT, FakeTTS, FakeUI

    class Client(FakeClient):
        def __init__(self, approved):
            task = {"task_id": "t1", "status": "waiting_for_approval", "pending_approval_id": "a1",
                    "result": {"plan": {"steps": [{"tool_name": "approve_plan"}]}}}
            super().__init__(task=task, approval={"approval_id": "a1", "tool_name": "approve_plan",
                                                  "risk_level": "medium", "arguments": {}})
            self.approved = approved

        def approve_selection(self, approval_id, selected, digest, reason):
            self.calls.append(("approve_selection", approval_id, tuple(selected), digest))
            return {"approved": self.approved, "approval_id": "a2", "task_id": "t1"}

        def resume_task(self, task_id, approval_id, response_style=None):
            self.calls.append(("resume_task", approval_id))
            return self.resumed

    for approved in (True, False):
        client, tts, ui = Client(approved), FakeTTS(), FakeUI()
        c = AssistantController(client=client, recorder=FakeRecorder(), stt=FakeSTT("tidy my folder"), tts=tts,
                                ui=ui, turn_logger=TurnLogger(str(tmp_path / f"a{approved}.jsonl")))
        c.run_turn(lambda: False)
        _, on_approve, _ = ui.approvals[-1]
        on_approve({"selected": [1, 4], "digest": "d" * 16})
        deadline = _time.time() + 5
        while _time.time() < deadline and not any(x[0] in ("resume_task",) for x in client.calls) \
                and len(ui.approvals) < 2:
            _time.sleep(0.02)
        _time.sleep(0.1)
        assert ("approve_selection", "a1", (1, 4), "d" * 16) in client.calls
        assert not any(x[0] == "approve" for x in client.calls)              # never the plain approve
        if approved:
            assert ("resume_task", "a2") in client.calls
        else:
            assert not any(x[0] == "resume_task" for x in client.calls)
            assert len(ui.approvals) == 2 and c.pending.approval_id == "a2"   # the new card is shown


def test_ledger_page_labels_a_skipped_step():
    src = open(os.path.join(REPO, "frontend", "src", "components", "settings", "LedgerPage.tsx"), encoding="utf-8").read()
    assert "r.result === 'skipped_by_user' ? 'skipped by you'" in src
