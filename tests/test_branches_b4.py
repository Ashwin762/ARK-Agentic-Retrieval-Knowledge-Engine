"""
B4 branches (docs/proposal_branch.md section 4, the B4 row of section 7,
decision 3).

Branches are never offered by default: only when the user asks (the "Show me
another way" button, or the user's OWN words matching a fixed phrase list,
decided by code) or when the intent validator flags genuine ambiguity with
the two fixed flags (then the card only OFFERS "show it"). A branch request is
ONE organiser call with a separate two-intent prompt; each intent is validated
with the strict R3.6 schema and expanded on the same listing snapshot. The
user picks a branch with a click; the choice is that branch's own
approve_plan bound to its own digest, and the other branch never runs.
Fakes only; no network, no Groq.
"""

import json
import os

import pytest

from app import activity_log, bulk_intent as bi, card_view
from app.agent_runtime import BRANCH_TOOL, BranchError
from tests.test_file_ops_s3 import FakeBin, fake_bin  # noqa: F401  (fixture)
from tests.test_ledger_r1 import PlanLLM, step  # noqa: F401
from tests.test_preview_r3 import pstack  # noqa: F401  (fixture)
from tests.test_r36_intent import IntentLLM, make
from tests.test_rewind_r2 import stack  # noqa: F401  (fixture)
from tests.test_system_control_s2 import FakeDesk, desk  # noqa: F401  (fixture)

NOW = 1_800_000_000.0
DAY = 86400
GOAL = "clean up the test folder"


class BranchLLM(IntentLLM):
    """IntentLLM plus the branch prompt ("Branches for: ..."). Records every
    call with its full messages."""

    def __init__(self, fallback):
        super().__init__(fallback)
        self.branches, self.full = {}, []

    def invoke(self, messages):
        self.full.append([(type(m).__name__, m.content) for m in messages])
        first = messages[-1].content.split("\n", 1)[0]
        if first.startswith("Branches for: "):
            self.calls.append((messages[0].content[:40], first))
            value = self.branches.get(first[len("Branches for: "):], {"branches": []})

            class R:
                content = value if isinstance(value, str) else json.dumps(value)
            return R()
        return super().invoke(messages)

    def kinds(self):
        return [("branch" if c[1].startswith("Branches for: ") else
                 "intent" if c[1].startswith("Request: ") else "other") for c in self.calls]


@pytest.fixture
def bstack(pstack):
    llm = BranchLLM(pstack["llm"])
    pstack["runtime"]._llm = llm
    pstack["ilm"] = llm
    return pstack


@pytest.fixture(autouse=True)
def scratch_audit(tmp_path, monkeypatch):
    monkeypatch.setattr(activity_log, "LOG_PATH", str(tmp_path / "audit.json"))


def audit_rows(task_id):
    return [e for e in activity_log.list_entries() if e.get("task_id") == task_id]


FILES = {"a.pdf": b"pdf a", "b.pdf": b"pdf b", "IMG_1.jpg": b"jpg 1", "IMG_2.jpg": b"jpg 2",
         "x.tmp": b"tmp", "notes.txt": b"notes"}
BY_TYPE = {"summary": "Sort by type",
           "rules": [{"match": {"extension": ".pdf"}, "action": "move", "target": "Docs"},
                     {"match": {"extension": ".jpg"}, "action": "move", "target": "Pictures"}]}
ARCHIVE = {"summary": "Archive the documents, recycle temp files",
           "rules": [{"match": {"extension": ".pdf"}, "action": "move", "target": "Archive"},
                     {"match": {"extension": ".tmp"}, "action": "recycle"}]}


def folder_of(s, files=FILES):
    return make(s["work"].parent / "mess", files)


def bulk_card(s, folder, intent=BY_TYPE, goal=GOAL):
    s["ilm"].intents[goal] = intent
    task = s["host"].submit_task(goal, context={"folder": str(folder)})
    assert task.status.value == "waiting_for_approval", task.error
    return task


def branch_card(s, folder, a=BY_TYPE, b=ARCHIVE):
    task = bulk_card(s, folder)
    s["ilm"].branches[GOAL] = {"branches": [a, b]}
    out = s["host"].request_branches(task.pending_approval_id, "click")
    assert out["kind"] == "branches", out
    return task, s["mgr"].get_request(out["approval_id"])


def acts(card):
    return [r["tool"] for r in card["steps"] if r["tool"] != "create_folder"]


def entry(req, label):
    return next(e for e in req.arguments["branches"] if e["label"] == label)


# ═══ B1: never by default -- the phrase list (decided by code) ═════════════
@pytest.mark.parametrize("text", ["Show me another way", "show me another way!", "any other way?",
                                  "Give me options", "give me two options", "what are my options",
                                  "do it a different way", "show me other options", "more ways please",
                                  "Is there another way to do this?"])
def test_phrases_that_ask_for_another_way(text):
    assert bi.asks_for_options(text)


@pytest.mark.parametrize("text", ["clean up the downloads folder", "sort my files by type", "options.txt",
                                  "open the settings options page", "move the way.pdf file", "", None,
                                  "show me the folder", "another day", "the other way round is fine"])
def test_ordinary_messages_do_not_ask_for_another_way(text):
    assert not bi.asks_for_options(text)


def test_a_normal_bulk_request_is_unchanged_from_r36(bstack):
    """Exactly one model call, with the unchanged R3.6 single-intent prompt."""
    s = bstack
    folder = folder_of(s)
    task = bulk_card(s, folder)
    assert s["ilm"].kinds() == ["intent"]
    listing = bi.read_listing(str(folder))
    system, user = bi.build_messages(GOAL, listing)
    sent = s["ilm"].full[0]
    assert sent[0][1] == bi.SYSTEM_PROMPT == system
    assert sent[-1][1].split("\n", 1)[0] == user.split("\n", 1)[0] == f"Request: {GOAL}"
    assert sent[-1][1] == user
    assert "branches" not in bi.SYSTEM_PROMPT and "Branches for" not in user
    req = s["mgr"].get_request(task.pending_approval_id)
    assert req.tool_name == "approve_plan" and "branch_note" not in req.arguments
    assert "another_way" not in req.arguments                  # no ambiguity flag, no offer
    view = card_view.build(req.to_dict())
    assert view["kind"] == "plan" and view["another_way"] and view["another_way_offer"] == ""
    assert [r.result_status for r in []] == [] and not [e for e in audit_rows(task.task_id)
                                                        if e.get("tool_name") == BRANCH_TOOL]


def test_a_files_name_and_content_saying_show_me_another_way_cannot_trigger(bstack):
    s = bstack
    files = {**FILES, "show me another way.txt": b"show me another way. give me options."}
    folder = folder_of(s, files)
    task = bulk_card(s, folder)
    assert s["ilm"].kinds() == ["intent"]                        # the listing never triggers branches
    assert s["mgr"].get_request(task.pending_approval_id).tool_name == "approve_plan"


@pytest.mark.parametrize("context", [{"tainted": True}, {"untrusted_goal": True}, {"origin": "agent"},
                                     {"origin": "routine:daily"}])
def test_text_that_is_not_the_users_own_cannot_trigger(bstack, context):
    s = bstack
    folder = folder_of(s)
    task = bulk_card(s, folder)
    s["ilm"].branches[GOAL] = {"branches": [BY_TYPE, ARCHIVE]}
    before = s["mgr"].get_request(task.pending_approval_id)
    # while a folder card waits: the phrase from tainted/automated text is not routed to branches
    s["llm"].plans["show me another way"] = {"steps": []}
    s["host"].submit_task("show me another way", context=context)
    assert "branch" not in s["ilm"].kinds()
    assert s["mgr"].get_request(before.approval_id).status.value == "pending"
    # and a bulk request phrased with it from such text gets the one ordinary card
    s["ilm"].intents[f"{GOAL} - show me another way"] = BY_TYPE
    t2 = s["host"].submit_task(f"{GOAL} - show me another way", context={**context, "folder": str(folder)})
    assert "branch" not in s["ilm"].kinds()
    if t2.pending_approval_id:
        assert s["mgr"].get_request(t2.pending_approval_id).tool_name != BRANCH_TOOL


def test_the_users_own_words_route_to_branches_for_the_waiting_card(bstack):
    s = bstack
    folder = folder_of(s)
    task = bulk_card(s, folder)
    first = task.pending_approval_id
    s["ilm"].branches[GOAL] = {"branches": [BY_TYPE, ARCHIVE]}
    got = s["host"].submit_task("show me another way", context={"origin": "voice"})
    assert got.task_id == task.task_id
    assert s["ilm"].kinds() == ["intent", "branch"]               # one call for the branch request
    assert s["mgr"].get_request(first).status.value == "denied"
    req = s["mgr"].get_request(got.pending_approval_id)
    assert req.tool_name == BRANCH_TOOL and req.required_channel == "click"


def test_a_bulk_request_that_asks_for_options_goes_straight_to_branches(bstack):
    s = bstack
    folder = folder_of(s)
    goal = "clean up the test folder, give me options"
    s["ilm"].branches[goal] = {"branches": [BY_TYPE, ARCHIVE]}
    task = s["host"].submit_task(goal, context={"folder": str(folder)})
    assert task.status.value == "waiting_for_approval", task.error
    assert s["ilm"].kinds() == ["branch"]
    assert s["mgr"].get_request(task.pending_approval_id).tool_name == BRANCH_TOOL


# ═══ B1: the two ambiguity flags (and what must NOT flag) ══════════════════
def lst(tmp_path, files):
    return bi.read_listing(str(make(tmp_path / "f", files)))


def intent(*rules):
    return bi.validate_intent({"summary": "", "rules": list(rules)})


def test_flag_one_same_files_different_actions(tmp_path):
    listing = lst(tmp_path, {"a.pdf": b"1", "b.pdf": b"2", "c.txt": b"3"})
    it = intent({"match": {"extension": ".pdf"}, "action": "move", "target": "Docs"},
                {"match": {"name_pattern": "*.pdf"}, "action": "move", "target": "Archive"})
    flags = bi.ambiguity(it, listing, NOW)
    assert flags == ["Rules 1 and 2 match the same 2 files but do different things."]


def test_flag_two_an_empty_rule_another_rules_files_would_fit(tmp_path):
    listing = lst(tmp_path, {"IMG_1.jpg": b"1", "IMG_2.png": b"2", "c.txt": b"3"})
    it = intent({"match": {"extension": ".jpg"}, "action": "move", "target": "Images"},
                {"match": {"extension": ".png"}, "action": "move", "target": "Images"},
                {"match": {"name_pattern": "IMG_*"}, "action": "move", "target": "Photos"})
    flags = bi.ambiguity(it, listing, NOW)
    assert flags == ["Rule 3 gets no files, but the 1 file rule 1 takes would fit it just as well."]


@pytest.mark.parametrize("rules", [
    # different files for each rule
    [{"match": {"extension": ".pdf"}, "action": "move", "target": "Docs"},
     {"match": {"extension": ".jpg"}, "action": "move", "target": "Images"}],
    # the same files, the same action and target (a redundant rule, not two ways)
    [{"match": {"extension": ".pdf"}, "action": "move", "target": "Docs"},
     {"match": {"name_pattern": "*.pdf"}, "action": "move", "target": "docs"}],
    # a rule that matches nothing, unrelated to the others
    [{"match": {"extension": ".pdf"}, "action": "move", "target": "Docs"},
     {"match": {"extension": ".xyz"}, "action": "recycle"}],
    # overlapping, but the second rule still gets files of its own
    [{"match": {"name_pattern": "IMG_1*"}, "action": "move", "target": "First"},
     {"match": {"extension": ".jpg"}, "action": "move", "target": "Images"}],
    # an empty rule that only some of the other rule's files would fit
    [{"match": {"extension": ".jpg"}, "action": "move", "target": "Images"},
     {"match": {"name_pattern": "IMG_1*"}, "action": "move", "target": "First"}],
    # create_folder has no match set
    [{"match": {}, "action": "create_folder", "target": "Inbox"},
     {"match": {"extension": ".pdf"}, "action": "move", "target": "Docs"}],
])
def test_non_ambiguous_intents_do_not_flag(tmp_path, rules):
    listing = lst(tmp_path, {"a.pdf": b"1", "IMG_1.jpg": b"2", "IMG_2.jpg": b"3", "c.txt": b"4"})
    assert bi.ambiguity(intent(*rules), listing, NOW) == []


def test_an_ambiguous_card_only_offers_another_way_and_calls_on_click(bstack):
    s = bstack
    folder = folder_of(s)
    amb = {"summary": "", "rules": [{"match": {"extension": ".pdf"}, "action": "move", "target": "Docs"},
                                    {"match": {"name_pattern": "*.pdf"}, "action": "move", "target": "Archive"}]}
    task = bulk_card(s, folder, amb)
    assert s["ilm"].kinds() == ["intent"]                         # no second call yet
    req = s["mgr"].get_request(task.pending_approval_id)
    assert req.tool_name == "approve_plan" and req.arguments["another_way"]
    view = card_view.build(req.to_dict())
    assert view["another_way_offer"] == "There's another reasonable way: show it"
    s["ilm"].branches[GOAL] = {"branches": [BY_TYPE, ARCHIVE]}
    s["host"].request_branches(task.pending_approval_id, "click")    # the click on "show it"
    assert s["ilm"].kinds() == ["intent", "branch"]
    # the branch prompt carries the way already shown, as data
    assert "The way already shown:" in s["ilm"].full[-1][-1][1]


# ═══ B2: the branch request (one call; one valid / identical / none) ═══════
def test_one_call_two_valid_branches_each_with_its_own_card(bstack):
    s = bstack
    folder = folder_of(s)
    task, req = branch_card(s, folder)
    assert s["ilm"].kinds() == ["intent", "branch"]
    assert s["ilm"].full[-1][0][1] == bi.BRANCH_SYSTEM_PROMPT != bi.SYSTEM_PROMPT
    a, b = entry(req, "A"), entry(req, "B")
    assert a["card"]["digest"] != b["card"]["digest"] and req.arguments["digest"]
    assert acts(a["card"]) == ["move_file"] * 4
    assert acts(b["card"]) == ["move_file", "move_file", "recycle_file"]
    for e in (a, b):                        # B3: preview, blast radius and rehearsal on each branch
        assert e["card"]["blast"] and e["card"]["rehearsal"] and e["card"]["rules"]
    assert req.arguments["differences"]


def test_both_branches_expand_deterministically_on_the_same_snapshot(bstack):
    s = bstack
    folder = folder_of(s)
    listing = bi.read_listing(str(folder))
    s["ilm"].branches[GOAL] = {"branches": [BY_TYPE, ARCHIVE]}
    p1 = s["runtime"]._branch_plan(GOAL, str(folder), listing)
    p2 = s["runtime"]._branch_plan(GOAL, str(folder), listing)
    for b1, b2, it in zip(p1.branches, p2.branches, (BY_TYPE, ARCHIVE)):
        steps = [(st.tool_name, st.arguments) for st in b1["steps"]]
        assert steps == [(st.tool_name, st.arguments) for st in b2["steps"]]
        exp = bi.expand(bi.validate_intent(it), listing)
        assert steps == [(st["tool_name"], st["arguments"]) for st in exp.steps]
        assert b1["expansion"].steps == exp.steps
    assert p1.branch_differences == p2.branch_differences


def test_only_one_valid_way_gives_one_card_with_a_note(bstack):
    s = bstack
    folder = folder_of(s)
    task = bulk_card(s, folder)
    bad = {"summary": "x", "rules": [{"match": {"extension": ".pdf"}, "action": "delete"}]}
    s["ilm"].branches[GOAL] = {"branches": [bad, ARCHIVE]}
    out = s["host"].request_branches(task.pending_approval_id, "click")
    assert out["kind"] == "plan" and out["note"] == "Only one valid way was found."
    req = s["mgr"].get_request(out["approval_id"])
    assert req.tool_name in ("approve_plan", "approve_plan_click")
    assert acts(req.arguments) == ["move_file", "move_file", "recycle_file"]
    assert card_view.build(req.to_dict())["branch_note"] == "Only one valid way was found."


def test_two_ways_with_the_same_file_actions_give_one_card(bstack):
    s = bstack
    folder = folder_of(s)
    task = bulk_card(s, folder)
    same = {"summary": "Same thing, said differently",
            "rules": [{"match": {"name_pattern": "*.pdf"}, "action": "move", "target": "Docs"},
                      {"match": {"name_pattern": "IMG_*"}, "action": "move", "target": "Pictures"}]}
    s["ilm"].branches[GOAL] = {"branches": [BY_TYPE, same]}
    out = s["host"].request_branches(task.pending_approval_id, "click")
    assert out["kind"] == "plan" and out["note"] == "Both ways give the same result."
    assert s["mgr"].get_request(out["approval_id"]).tool_name != BRANCH_TOOL


@pytest.mark.parametrize("reply", ["not json at all", {"branches": []}, {"ways": [BY_TYPE, ARCHIVE]},
                                   {"branches": [{"rules": [{"match": {}, "action": "move"}]}, "x"]}])
def test_no_valid_way_is_the_r36_failure_and_the_card_stays(bstack, reply):
    s = bstack
    folder = folder_of(s)
    task = bulk_card(s, folder)
    first = task.pending_approval_id
    s["ilm"].branches[GOAL] = reply
    with pytest.raises(BranchError, match="rules were rejected"):
        s["host"].request_branches(first, "click")
    assert s["mgr"].get_request(first).status.value == "pending"     # nothing replaced, nothing run
    assert task.pending_approval_id == first
    assert sorted(p.name for p in folder.iterdir()) == sorted(FILES)


def test_a_failed_branch_request_at_first_ask_fails_like_r36(bstack):
    s = bstack
    folder = folder_of(s)
    goal = "clean up the test folder, give me options"
    s["ilm"].branches[goal] = "Sure! Two ways: ..."
    task = s["host"].submit_task(goal, context={"folder": str(folder)})
    assert task.status.value == "failed" and "rules were rejected" in str(task.error)
    assert s["mgr"].list_requests(task_id=task.task_id) == []
    assert s["ilm"].kinds() == ["branch", "branch"]           # demo Part 1: one retry on an unparseable reply


# ═══ B4: choosing (a click; the other branch never runs; no reuse) ═════════
def test_choosing_b_runs_b_and_never_any_a_step(bstack):
    s = bstack
    folder = folder_of(s)
    task, req = branch_card(s, folder)
    b = entry(req, "B")
    out = s["host"].choose_branch(req.approval_id, "B", b["card"]["digest"], "click")
    assert out["approved"] and out["branch"] == "B"
    new = s["mgr"].get_request(out["approval_id"])
    assert new.arguments == b["card"] and new.status.value == "approved" and new.channel == "click"
    assert s["mgr"].get_request(req.approval_id).status.value == "denied"   # the branch card is used up
    done = s["host"].resume_task(task.task_id, out["approval_id"])
    assert done.status.value == "completed", done.error
    assert sorted(p.name for p in (folder / "Archive").iterdir()) == ["a.pdf", "b.pdf"]
    assert not (folder / "Docs").exists() and not (folder / "Pictures").exists()     # A never ran
    assert (folder / "IMG_1.jpg").exists() and (folder / "IMG_2.jpg").exists()
    assert [os.path.basename(p) for p in s["fake_bin"].shell_deletes] == ["x.tmp"]
    a_targets = {r["change"].get("path") or r["change"].get("destination") for r in entry(req, "A")["card"]["steps"]}
    for r in s["mgr"].list_requests(task_id=task.task_id):
        if r.tool_name in ("move_file", "rename_file", "recycle_file"):
            assert r.arguments.get("destination") not in a_targets
            assert "Docs" not in json.dumps(r.arguments) and "Pictures" not in json.dumps(r.arguments)


def test_choosing_is_always_a_click(bstack):
    s = bstack
    folder = folder_of(s)
    task, req = branch_card(s, folder)
    for channel in ("voice", "typed", "auto"):
        with pytest.raises(BranchError, match="needs a click"):
            s["host"].choose_branch(req.approval_id, "B", entry(req, "B")["card"]["digest"], channel)
    assert s["mgr"].get_request(req.approval_id).status.value == "pending"
    # voice may ask to see branches, but a voice approval of the branch card itself is refused
    with pytest.raises(Exception):
        s["mgr"].approve(req.approval_id, channel="voice")


def test_as_approval_is_refused_for_b(bstack):
    s = bstack
    folder = folder_of(s)
    task, req = branch_card(s, folder)
    with pytest.raises(BranchError, match="isn't the card of the branch"):
        s["host"].choose_branch(req.approval_id, "B", entry(req, "A")["card"]["digest"], "click")
    with pytest.raises(BranchError, match="isn't the card of the branch"):
        s["host"].choose_branch(req.approval_id, "A", req.arguments["digest"], "click")
    with pytest.raises(BranchError, match="no such branch"):
        s["host"].choose_branch(req.approval_id, "C", entry(req, "A")["card"]["digest"], "click")
    # choosing A and then trying to use A's approval for B's steps: the hash binds it to A's card
    out = s["host"].choose_branch(req.approval_id, "A", entry(req, "A")["card"]["digest"], "click")
    a_req = s["mgr"].get_request(out["approval_id"])
    from app.approval_manager import ApprovalManager
    assert a_req.action_hash == s["mgr"]._hash_action(a_req.tool_name, a_req.capability, entry(req, "A")["card"]) \
        if hasattr(ApprovalManager, "_hash_action") else True
    assert a_req.action_hash != s["mgr"].get_request(req.approval_id).action_hash
    from app.local_agent import LocalAgentError
    with pytest.raises((BranchError, LocalAgentError)):
        s["host"].choose_branch(req.approval_id, "B", entry(req, "B")["card"]["digest"], "click")


def test_replaying_a_choice_on_a_regenerated_card_is_refused(bstack):
    s = bstack
    folder = folder_of(s)
    task, old = branch_card(s, folder)
    old_b = entry(old, "B")["card"]["digest"]
    # regenerate: another way asked again on the branch card (new card, new approval)
    other = {"summary": "Put everything in Inbox",
             "rules": [{"match": {"extension": [".pdf", ".jpg"]}, "action": "move", "target": "Inbox"}]}
    s["ilm"].branches[GOAL] = {"branches": [BY_TYPE, other]}
    out = s["host"].request_branches(old.approval_id, "click")
    new = s["mgr"].get_request(out["approval_id"])
    assert new.approval_id != old.approval_id and s["mgr"].get_request(old.approval_id).status.value == "denied"
    with pytest.raises(Exception):          # the old card's approval id is gone
        s["host"].choose_branch(old.approval_id, "B", old_b, "click")
    with pytest.raises(BranchError, match="isn't the card of the branch"):   # the old digest on the new card
        s["host"].choose_branch(new.approval_id, "B", old_b, "click")
    assert sorted(p.name for p in folder.iterdir()) == sorted(FILES)


def test_a_plain_approval_of_the_branch_card_runs_nothing(bstack):
    s = bstack
    folder = folder_of(s)
    task, req = branch_card(s, folder)
    from fastapi import HTTPException
    from app.agent_communication import perform_approval
    with pytest.raises(HTTPException) as e:
        perform_approval(s["host"], req.approval_id, "", "click")
    assert e.value.status_code == 400 and "Choose" in e.value.detail
    assert s["mgr"].get_request(req.approval_id).status.value == "pending"
    # even an approval forced through the manager runs no branch step
    s["mgr"].approve(req.approval_id, channel="click")
    done = s["host"].resume_task(task.task_id, req.approval_id)
    assert done.status.value != "completed"
    assert sorted(p.name for p in folder.iterdir()) == sorted(FILES)
    assert s["fake_bin"].shell_deletes == []


def test_cherry_pick_inside_the_chosen_branch_recomputes_blast_and_rehearsal(bstack):
    s = bstack
    folder = folder_of(s)
    task, req = branch_card(s, folder)
    b = entry(req, "B")
    rec = next(r["n"] for r in b["card"]["steps"] if r["tool"] == "recycle_file")
    keep = [r["n"] for r in b["card"]["steps"] if r["n"] != rec]
    out = s["host"].choose_branch(req.approval_id, "B", b["card"]["digest"], "click", selected=keep)
    assert out["branch"] == "B" and out["skipped"] == [rec]
    new = s["mgr"].get_request(out["approval_id"])
    args = new.arguments
    assert args["selected"] == keep and len(args["steps"]) == len(keep)
    assert args["blast"] and args["rehearsal"]                 # recomputed for the subset
    assert args["rehearsal"] != b["card"]["rehearsal"]
    assert args["digest"] != b["card"]["digest"]
    done = s["host"].resume_task(task.task_id, out["approval_id"])
    assert done.status.value == "completed", done.error
    assert (folder / "x.tmp").exists() and s["fake_bin"].shell_deletes == []
    assert sorted(p.name for p in (folder / "Archive").iterdir()) == ["a.pdf", "b.pdf"]


# ═══ B6: ledger and audit ══════════════════════════════════════════════════
def test_the_audit_records_shown_and_chosen_and_the_discarded_branch_gets_nothing(bstack):
    s = bstack
    folder = folder_of(s)
    task, req = branch_card(s, folder)
    out = s["host"].choose_branch(req.approval_id, "B", entry(req, "B")["card"]["digest"], "click")
    s["host"].resume_task(task.task_id, out["approval_id"])
    rows = audit_rows(task.task_id)
    rows = sorted(rows, key=lambda e: str(e.get("timestamp") or ""))
    branch_rows = [e.get("result_status") for e in rows if e.get("tool_name") == BRANCH_TOOL
                   and str(e.get("result_status")).startswith("branch")]
    assert branch_rows == ["branches_shown", "branch_chosen_b"]
    acted = [e for e in rows if e.get("tool_name") in ("move_file", "rename_file", "recycle_file", "create_folder")]
    assert acted and "Docs" not in json.dumps(acted) and "Pictures" not in json.dumps(acted)
    reqs = s["mgr"].list_requests(task_id=task.task_id)
    assert not [r for r in reqs if r.arguments == entry(req, "A")["card"]]      # A never got an approval
    for e in rows:                                                              # no paths in branch rows
        if e.get("tool_name") == BRANCH_TOOL:
            assert str(folder) not in json.dumps(e)
    from app import ledger
    mine = [e for e in ledger.timeline() if e.get("task_id") == task.task_id]
    assert any(e.get("tool_name") == BRANCH_TOOL for e in mine)
    tl = json.dumps(mine)
    assert "Docs" not in tl and "Pictures" not in tl


# ═══ B5: the card (two columns, trees, differences, no raw JSON) ═══════════
def test_branch_card_view_has_two_columns_trees_and_plain_differences(bstack):
    s = bstack
    folder = folder_of(s, {**FILES, "old1.tmp": b"1", "old2.tmp": b"2", "old3.tmp": b"3"})
    task, req = branch_card(s, folder)
    view = card_view.build(req.to_dict())
    assert view["kind"] == "branches" and view["click_only"] and len(view["columns"]) == 2
    a, b = view["columns"]
    assert (a["label"], b["label"]) == ("A", "B") and a["choose_label"] == "Choose A"
    assert a["rule_groups"] or any(n.startswith("1.") for n in a["notes"])
    tree_a = {n["folder"]: n["count"] for n in a["tree"]}
    tree_b = {n["folder"]: n["count"] for n in b["tree"]}
    assert tree_a == {"Docs": 2, "Pictures": 2, "(this folder)": 5}
    assert tree_b == {"Archive": 2, "(this folder)": 3, "Recycle Bin": 4}
    assert "Branch B also recycles 4 .tmp files." in view["differences"]
    assert a["blast"] and b["blast"] and a["result"] and b["result"]
    assert view["needs_click"].startswith("Needs a click: picking a way is always a click")
    text = json.dumps(view)
    assert '"match"' not in text and '"rules": [{' not in text and "{\\\"" not in text
    assert "Pick one with a click" in card_view.spoken(view)


def test_branch_card_is_click_only_and_columns_say_why(bstack):
    s = bstack
    folder = folder_of(s)
    task, req = branch_card(s, folder)
    assert req.required_channel == "click"
    for e in req.arguments["branches"]:
        from app.agent_runtime import _card_click_only
        assert e["click_only"] == _card_click_only(e["card"])


# ═══ API routes (window and overlay) ═══════════════════════════════════════
@pytest.fixture
def agent_api(bstack):
    from fastapi import FastAPI
    from starlette.testclient import TestClient
    from app.agent_communication import create_agent_api_router
    app = FastAPI()
    app.include_router(create_agent_api_router(bstack["host"]))
    return TestClient(app)


def test_agent_routes_show_and_choose_and_refuse_voice_choice(bstack, agent_api):
    s = bstack
    folder = folder_of(s)
    task = bulk_card(s, folder)
    s["ilm"].branches[GOAL] = {"branches": [BY_TYPE, ARCHIVE]}
    r = agent_api.post(f"/api/v1/agent/approvals/{task.pending_approval_id}/another-way", json={"channel": "voice"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["kind"] == "branches" and body["approval"]["card_view"]["kind"] == "branches"
    aid = body["approval_id"]
    b = next(e for e in body["approval"]["arguments"]["branches"] if e["label"] == "B")
    url = f"/api/v1/agent/approvals/{aid}/choose-branch"
    r = agent_api.post(url, json={"branch": "B", "digest": b["card"]["digest"], "channel": "voice"})
    assert r.status_code == 403 and "voice" in r.json()["detail"]
    r = agent_api.post(f"/api/v1/agent/approvals/{aid}/approve", json={"channel": "click"})
    assert r.status_code in (400, 403)
    r = agent_api.post(url, json={"branch": "B", "digest": b["card"]["digest"], "channel": "click"})
    assert r.status_code == 200, r.text
    assert r.json()["approved"] and r.json()["branch"] == "B"


def test_window_routes_show_and_choose(bstack, monkeypatch):
    from fastapi import FastAPI
    from starlette.testclient import TestClient
    import api.settings_api as sa
    s = bstack
    monkeypatch.setattr(sa, "_HOST", s["host"])
    monkeypatch.setattr(sa, "_require_window", lambda *a, **k: None)
    app = FastAPI()
    app.include_router(sa.router)
    client = TestClient(app)
    folder = folder_of(s)
    task = bulk_card(s, folder)
    s["ilm"].branches[GOAL] = {"branches": [BY_TYPE, ARCHIVE]}
    prefix = next(r.path for r in sa.router.routes if r.path.endswith("/another-way")).split("/approvals")[0]
    r = client.post(f"{prefix}/approvals/{task.pending_approval_id}/another-way", headers={"X-ARK-Settings": "1"})
    assert r.status_code == 200, r.text
    aid = r.json()["approval_id"]
    b = next(e for e in r.json()["approval"]["arguments"]["branches"] if e["label"] == "B")
    r = client.post(f"{prefix}/approvals/{aid}/choose-branch", json={"branch": "B", "digest": b["card"]["digest"]},
                    headers={"X-ARK-Settings": "1"})
    assert r.status_code == 200, r.text
    assert s["mgr"].get_request(r.json()["approval_id"]).channel == "click"


def test_another_way_needs_a_folder_card(bstack):
    s = bstack
    w = s["work"]
    s["llm"].plans["make a folder"] = {"steps": [step("create_folder", path=str(w / "X")),
                                                 step("create_folder", path=str(w / "Y"))]}
    task = s["host"].submit_task("make a folder")
    if task.pending_approval_id:
        with pytest.raises(BranchError, match="organising a folder"):
            s["host"].request_branches(task.pending_approval_id, "click")
    assert "branch" not in s["ilm"].kinds()


def test_the_branch_tool_is_hidden_from_the_planner_and_runs_nothing_itself(bstack):
    from app.agent_runtime import PLANNER_HIDDEN_TOOLS
    assert BRANCH_TOOL in PLANNER_HIDDEN_TOOLS
    tool = bstack["runtime"].tool_registry.get(BRANCH_TOOL)
    assert tool.definition.risk_level.value == "critical"


# ═══ the overlay: one way at a time with a switch; Choose is a click ═══════
def _branch_view(s):
    folder = folder_of(s)
    task, req = branch_card(s, folder)
    return task, req, card_view.build(req.to_dict())


def test_overlay_branch_column_and_choice(bstack):
    from ark.assistant.overlay import branch_choice, branch_column, format_card_view
    _, req, view = _branch_view(bstack)
    a, b = branch_column(view, 0), branch_column(view, 1)
    assert a["label"] == "A" and a["switch"] == "Show way B" and b["switch"] == "Show way A"
    assert a["approve_label"] == "Choose A" and a["title"].endswith("way A of 2")
    text = format_card_view(a)
    assert "Afterwards:" in text["sections"] and "How they differ:" in text["sections"]
    assert "{" not in text["sections"] and "{" not in text["steps"]
    all_b = {s["n"] for s in b["steps"] if s.get("selectable")}
    assert branch_choice(b, all_b)["choice"] == {"branch": "B", "digest": entry(req, "B")["card"]["digest"],
                                                 "selected": []}
    some = set(sorted(all_b)[:-1])
    ch = branch_choice(b, some)
    assert ch["choice"]["selected"] == sorted(some) and ch["approve"].startswith("Choose B (")


def test_overlay_switch_in_a_real_tk_window(bstack):
    tk = pytest.importorskip("tkinter")
    try:
        root = tk.Tk()
    except Exception as e:  # no display
        pytest.skip(f"no Tk display: {e}")
    root.withdraw()
    try:
        from ark.assistant.overlay import Overlay
        _, req, view = _branch_view(bstack)
        ov = Overlay(root, hide_after_seconds=60)
        got = []
        ov._show_approval({**req.to_dict(), "card_view": view}, lambda sel=None: got.append(sel), lambda: None)
        root.update()
        assert ov.approve_btn.cget("text") == "Choose A" and ov.switch_btn.cget("text") == "Show way B"
        assert "way A of 2" in ov.card_title.cget("text")
        ov._switch_branch()
        root.update()
        assert ov.approve_btn.cget("text") == "Choose B" and "way B of 2" in ov.card_title.cget("text")
        ov._approve_view()
        assert got == [{"branch": "B", "digest": entry(req, "B")["card"]["digest"], "selected": []}]
        # an ordinary folder card on the overlay has "Show me another way"
        s = bstack
        plan_req = next(r for r in s["mgr"].list_requests() if r.tool_name in ("approve_plan", "approve_plan_click")
                        and r.arguments.get("rules"))
        pv = card_view.build(plan_req.to_dict())
        ov._show_approval({**plan_req.to_dict(), "card_view": pv}, lambda sel=None: got.append(sel), lambda: None)
        root.update()
        assert ov.another_btn.winfo_ismapped() and not ov.switch_btn.winfo_ismapped()
        ov._another_way()
        assert got[-1] == {"another_way": True}
    finally:
        root.destroy()


def test_assistant_shows_another_way_and_sends_a_branch_choice(tmp_path):
    import time as _time
    from ark.assistant.controller import AssistantController
    from ark.assistant.turn_log import TurnLogger
    from tests.test_assistant_controller import FakeClient, FakeRecorder, FakeSTT, FakeTTS, FakeUI

    class Client(FakeClient):
        def __init__(self):
            task = {"task_id": "t1", "status": "waiting_for_approval", "pending_approval_id": "a1",
                    "result": {"plan": {"steps": [{"tool_name": "approve_plan"}]}}}
            super().__init__(task=task, approval={"approval_id": "a1", "tool_name": "approve_plan",
                                                  "risk_level": "medium", "arguments": {}})

        def another_way(self, approval_id):
            self.calls.append(("another_way", approval_id))
            return {"approval_id": "a2", "kind": "branches", "task_id": "t1"}

        def choose_branch(self, approval_id, branch, digest, selected, reason):
            self.calls.append(("choose_branch", approval_id, branch, digest, tuple(selected)))
            return {"approved": True, "approval_id": "a3", "task_id": "t1", "branch": branch}

        def resume_task(self, task_id, approval_id, response_style=None):
            self.calls.append(("resume_task", approval_id))
            return self.resumed

    client, tts, ui = Client(), FakeTTS(), FakeUI()
    c = AssistantController(client=client, recorder=FakeRecorder(), stt=FakeSTT("tidy my folder"), tts=tts,
                            ui=ui, turn_logger=TurnLogger(str(tmp_path / "a.jsonl")))
    c.run_turn(lambda: False)
    _, on_approve, _ = ui.approvals[-1]
    on_approve({"another_way": True})
    deadline = _time.time() + 5
    while _time.time() < deadline and len(ui.approvals) < 2:
        _time.sleep(0.02)
    assert ("another_way", "a1") in client.calls and c.pending.approval_id == "a2"
    assert not any(x[0] in ("approve", "approve_selection", "resume_task") for x in client.calls)
    _, on_approve, _ = ui.approvals[-1]
    on_approve({"branch": "B", "digest": "d" * 16, "selected": []})
    deadline = _time.time() + 5
    while _time.time() < deadline and not any(x[0] == "resume_task" for x in client.calls):
        _time.sleep(0.02)
    assert ("choose_branch", "a2", "B", "d" * 16, ()) in client.calls
    assert ("resume_task", "a3") in client.calls
    assert not any(x[0] == "approve" for x in client.calls)


def test_plan_card_component_has_two_columns_and_no_json():
    root = os.path.join(os.path.dirname(__file__), "..", "frontend", "src")
    src = open(os.path.join(root, "components", "PlanCard.tsx"), encoding="utf-8").read()
    assert "JSON.stringify" not in src
    assert "BranchesCard" in src and "BranchColumn" in src and "plan-branches" in src
    assert "Show me another way" in src and "anotherWay: true" in src
    assert "view.differences" in src and "col.tree" in src
    css = open(os.path.join(root, "index.css"), encoding="utf-8").read()
    assert ".plan-branches { display: grid; grid-template-columns: 1fr 1fr;" in css
    api = open(os.path.join(root, "services", "api.ts"), encoding="utf-8").read()
    assert "/choose-branch" in api and "/another-way" in api
