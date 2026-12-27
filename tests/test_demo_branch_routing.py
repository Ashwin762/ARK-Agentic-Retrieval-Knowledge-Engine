"""
Demo Part 1: branch requests always go to the STRONG model tier and are
retried once on an empty or unparseable reply. Single-intent requests keep
the R3.6 routing. Fakes only; no network, no Groq.
"""

import pytest

from app.agent_runtime import BranchError
from tests.test_branches_b4 import (ARCHIVE, BY_TYPE, GOAL, BranchLLM, bstack, bulk_card,  # noqa: F401
                                    folder_of, scratch_audit)
from tests.test_file_ops_s3 import FakeBin, fake_bin  # noqa: F401  (fixture)
from tests.test_preview_r3 import pstack  # noqa: F401  (fixture)
from tests.test_rewind_r2 import stack  # noqa: F401  (fixture)
from tests.test_system_control_s2 import FakeDesk, desk  # noqa: F401  (fixture)


@pytest.fixture
def tiers(bstack, monkeypatch):
    """Records the task type of every model request."""
    seen = []
    llm = bstack["ilm"]

    def get_llm(task_type="planning", text_length=500):
        seen.append(task_type)
        return llm
    monkeypatch.setattr(bstack["runtime"], "_get_llm", get_llm)
    return seen


def test_branch_requests_use_the_strong_tier_and_single_intents_dont(bstack, tiers):
    from app import model_gateway
    s = bstack
    task = bulk_card(s, folder_of(s))
    assert tiers == ["planning"]                                     # R3.6 single intent: unchanged
    s["ilm"].branches[GOAL] = {"branches": [BY_TYPE, ARCHIVE]}
    s["host"].request_branches(task.pending_approval_id, "click")
    assert tiers == ["planning", "planning_complex"]
    assert model_gateway.TASK_ROUTING["planning_complex"][0] == model_gateway.STRONG
    assert model_gateway.classify_task("planning_complex", 10)[0] == model_gateway.STRONG   # short prompt too


class Replies(BranchLLM):
    """Answers the branch prompt with a scripted list of replies, in order."""
    def __init__(self, fallback, replies):
        super().__init__(fallback)
        self.replies = list(replies)

    def invoke(self, messages):
        first = messages[-1].content.split("\n", 1)[0]
        if first.startswith("Branches for: ") and self.replies:
            import json
            value = self.replies.pop(0)
            self.calls.append(("", first))

            class R:
                content = value if isinstance(value, str) else json.dumps(value)
            return R()
        return super().invoke(messages)


def _with_replies(s, replies):
    llm = Replies(s["llm"], replies)
    llm.intents = s["ilm"].intents
    s["runtime"]._llm = llm
    s["ilm"] = llm
    return llm


@pytest.mark.parametrize("first", ["", "   ", "Sure! Here are two ways...", '{"branches": [ {"summary": "cut'])
def test_an_empty_or_unparseable_reply_is_retried_once(bstack, first):
    s = bstack
    task = bulk_card(s, folder_of(s))
    llm = _with_replies(s, [first, {"branches": [BY_TYPE, ARCHIVE]}])
    out = s["host"].request_branches(task.pending_approval_id, "click")
    assert out["kind"] == "branches"
    assert llm.kinds().count("branch") == 2 and s["runtime"]._branch_tries == 2


def test_two_bad_replies_fail_after_exactly_two_calls(bstack):
    s = bstack
    task = bulk_card(s, folder_of(s))
    llm = _with_replies(s, ["", "still not json"])
    with pytest.raises(BranchError, match="rules were rejected"):
        s["host"].request_branches(task.pending_approval_id, "click")
    assert llm.kinds().count("branch") == 2


def test_a_parseable_but_invalid_reply_is_not_retried(bstack):
    s = bstack
    task = bulk_card(s, folder_of(s))
    llm = _with_replies(s, [{"ways": [BY_TYPE, ARCHIVE]}, {"branches": [BY_TYPE, ARCHIVE]}])
    with pytest.raises(BranchError, match="rules were rejected"):
        s["host"].request_branches(task.pending_approval_id, "click")
    assert llm.kinds().count("branch") == 1                           # the schema decides; no second try


def test_a_good_first_reply_is_one_call(bstack):
    s = bstack
    task = bulk_card(s, folder_of(s))
    llm = _with_replies(s, [{"branches": [BY_TYPE, ARCHIVE]}])
    s["host"].request_branches(task.pending_approval_id, "click")
    assert llm.kinds().count("branch") == 1 and s["runtime"]._branch_tries == 1
