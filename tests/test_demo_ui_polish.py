"""Demo review, Part 3: UI polish is display only. The plan card's new outcome
line and the on-disk spelling of its folder never touch the hashed approval
or the engine's decision (the B2 and B4 golden hashes still hold), and the
window's "Done. Rewind this" comes from the task's real step results."""

import copy
import os
import re
import sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, "tests"))

from app import card_view  # noqa: E402
from test_blast_radius_b2 import GOLDEN, GOLDEN_BLAST, _golden_card  # noqa: E402
from test_b4_part_a_fixes import REWIND_ARGS, REWIND_GOLDEN  # noqa: E402

FRONT = os.path.join(REPO, "frontend", "src")


def _src(*parts):
    return open(os.path.join(FRONT, *parts), encoding="utf-8").read()


def _move(n, src, dst):
    return {"n": n, "tool": "move_file", "decision": "asks", "untrusted_target": False,
            "change": {"kind": "move", "source": src, "path": dst, "items": [[src, "file", 5]]}}


def _folder(n, path):
    return {"n": n, "tool": "create_folder", "decision": "asks", "untrusted_target": False,
            "change": {"kind": "create_folder", "path": path}}


def test_outcome_line_counts_files_and_folders():
    rows = [_folder(1, r"C:\w\Docs"), _folder(2, r"C:\w\Pics"),
            _move(3, r"C:\w\a.txt", r"C:\w\Docs\a.txt"), _move(4, r"C:\w\b.txt", r"C:\w\Docs\b.txt"),
            _move(5, r"C:\w\c.jpg", r"C:\w\Pics\c.jpg")]
    v = card_view._plan_view({"steps": rows, "counts": {}, "digest": "x"}, click_only=False)
    assert v["outcome"] == "Organises 3 files into 2 folders"
    assert v["title"] == "ARK wants to make 5 changes"          # the old title is still there, under it


def test_outcome_without_new_folders_counts_destinations_and_skips_refused():
    rows = [_move(1, r"C:\w\a.txt", r"C:\w\Old\a.txt"), _move(2, r"C:\w\b.txt", r"C:\w\Old\b.txt")]
    rows.append(dict(_move(3, r"C:\w\c.txt", r"C:\w\New\c.txt"), decision="refused", reason="no"))
    v = card_view._plan_view({"steps": rows, "counts": {}, "digest": "x"}, click_only=False)
    assert v["outcome"] == "Organises 2 files into 1 folder"


def test_display_case_uses_the_spelling_on_disk(tmp_path):
    real = tmp_path / "Demo Folder" / "Sub"
    real.mkdir(parents=True)
    lowered = str(real).lower()
    assert card_view._display_case(lowered).endswith(os.path.join("Demo Folder", "Sub"))
    assert card_view._display_case(lowered + r"\missing") == lowered + r"\missing"   # not on disk: as given
    assert card_view._display_case(None) is None


def test_polish_leaves_plan_hashes_and_decisions_unchanged():
    from app.approval_manager import ApprovalManager, calculate_action_hash
    from app.permission_engine import PermissionEngine
    from app.tool_registry import build_plan_approval_tools
    tools = {t.definition.name: t.definition for t in build_plan_approval_tools()}
    eng = PermissionEngine()
    for label, blast in GOLDEN_BLAST.items():
        for name in ("approve_plan", "approve_plan_click"):
            args = _golden_card(copy.deepcopy(blast))
            d = tools[name]
            dec = eng.evaluate(d, args, {"task_id": "t-golden"})
            want_risk, want_dec, want_hash = GOLDEN[f"{label}/{name}"]
            assert (d.risk_level.value, dec.decision.value) == (want_risk, want_dec)
            req = ApprovalManager().create_request("t-golden", name, d.capability, d.risk_level.value, args, "r",
                                                   click_only=name == "approve_plan_click")
            before = copy.deepcopy(req.arguments)
            v = card_view.build(req.to_dict())
            assert req.arguments == before and req.action_hash == want_hash
            assert calculate_action_hash("t-golden", name, d.capability, d.risk_level.value, args) == want_hash
            assert v["outcome"] and "outcome" not in req.arguments


def test_polish_leaves_the_rewind_golden_unchanged():
    from app.approval_manager import calculate_action_hash
    from app.permission_engine import PermissionEngine, PermissionPolicy
    from app.tool_registry import build_rewind_tools
    d = {t.definition.name: t.definition for t in build_rewind_tools()}["run_rewind"]
    args = copy.deepcopy(REWIND_ARGS)
    dec = PermissionEngine(PermissionPolicy.default()).evaluate(d, args, {"task_id": "t-golden"})
    assert (d.risk_level.value, dec.decision.value) == REWIND_GOLDEN[:2]
    assert calculate_action_hash("t-golden", "run_rewind", d.capability, d.risk_level.value, args) == REWIND_GOLDEN[2]


# ── the window (source checks; the live screenshots show the rest) ───────
def test_plan_card_leads_with_the_outcome_and_folds_the_steps():
    src = _src("components", "PlanCard.tsx")
    assert "view.outcome" in src and 'data-section="outcome"' in src
    assert "foldAll" in src and "Show all ${view.steps.length} steps" in src
    # the click-only reason is outside the folded part
    assert src.index('data-section="needs-click"') < src.index("plan-steps")


def test_done_line_comes_from_step_results_and_rewind_goes_through_the_card():
    rs = _src("utils", "runSummary.ts")
    assert "observations" in rs and "o.success" in rs
    assert "undo what you did in request ${taskId}" in rs            # the ordinary rewind request
    from app.local_intents import match_local_intent
    hit = match_local_intent("undo what you did in request task_1798380000_ab12cd")
    assert hit.tool_name == "plan_rewind" and hit.arguments == {"scope": "request", "task_id": "task_1798380000_ab12cd"}
    app = _src("App.tsx")
    assert "summariseRun(task.task_id, observations)" in app
    assert re.search(r"forceAgent \? 'agent' : await routeIntent", app)


def test_motion_is_short_and_respects_reduced_motion():
    css = _src("index.css")
    assert "--motion: 180ms ease" in css
    assert "@media (prefers-reduced-motion: reduce)" in css
    assert "@media (min-width: 1600px)" in css and "@media (max-height: 760px)" in css


def test_no_developer_text_on_the_home_screen():
    assert "ARK_ALLOW_GOOGLE=1" not in _src("components", "GoogleCard.tsx")


def test_errors_show_as_stopped_and_details_are_short():
    tr = _src("components", "ExecutionTrace.tsx")
    assert "Stopped" in tr and "shortDetail" in tr and "useState(!!isStreaming)" in tr


def test_verify_fixes_are_display_only():
    """Found in the real-window runs: the global approvals panel repeated (and lagged
    behind) the chat's own card; a setup's Done line said "ran 2 others step"; a
    read file showed as raw JSON; the default-ask reason was engine text."""
    app = _src("App.tsx")
    assert "excludeTaskIds={messages" in app
    panel = _src("components", "PendingApprovalsPanel.tsx")
    assert "!excludeTaskIds.includes(a.task_id)" in panel
    rs = _src("utils", "runSummary.ts")
    assert "set_system_volume: 'volume'" in rs and "other steps" in rs and "'other step')" not in rs
    assert "shown as text only" in app
    card = _src("components", "ApprovalCard.tsx")
    assert "plainReason(approval.reason)" in card
