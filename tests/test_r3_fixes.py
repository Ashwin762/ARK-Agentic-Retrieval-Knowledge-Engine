"""
R3 Part A fixes: async-safe rewind lock, reversals record who started the
rewind, the activity log records conversation ids (ids only), and "this
conversation" lists irreversible actions too. No network, no Groq.
"""

import asyncio
import time

import pytest

from app import activity_log, rewind, undo_journal
from tests.test_file_ops_s3 import FakeBin, fake_bin  # noqa: F401  (fixture)
from tests.test_ledger_r1 import PlanLLM, clean, step, submit  # noqa: F401  (fixture)
from tests.test_rewind_r2 import confirm, say, stack  # noqa: F401  (fixture)
from tests.test_system_control_s2 import FakeDesk, desk  # noqa: F401  (fixture)


def test_async_callers_do_not_block_the_event_loop_while_a_rewind_runs(stack):
    b = stack["boundary"]

    async def scenario():
        ticks = []

        async def ticker():
            while len(ticks) < 50:
                ticks.append(time.monotonic())
                await asyncio.sleep(0.01)

        with rewind._cond:
            rewind._active["rewind_id"] = "rwd_async"
        call = asyncio.create_task(b.execute_async("get_device_status", {}, context={}))
        tick = asyncio.create_task(ticker())
        await asyncio.sleep(0.3)
        assert not call.done()                       # queued behind the rewind
        assert len(ticks) >= 10                      # ...while the loop kept running
        with rewind._cond:
            rewind._active["rewind_id"] = None
            rewind._cond.notify_all()
        result = await asyncio.wait_for(call, 5)
        await tick
        return result

    assert asyncio.run(scenario()).success


@pytest.mark.parametrize("origin", ["voice", "window"])
def test_reversals_record_the_initiators_origin_and_group(stack, origin):
    s, w = stack, stack["work"]
    t0 = time.time() - 1
    submit(s, "move a", [step("move_file", source=str(w / "a.txt"), destination=str(w / "sub"))])
    done = confirm(s, say(s, f"undo everything since @{int(t0)}", origin=origin))
    rid = done.result.observations[-1].output["rewind_id"]
    reversals = [e for e in undo_journal._load() if e.get("rewind_id") == rid]
    assert reversals and all(e["origin"] == origin for e in reversals)
    audit = [e for e in activity_log.list_entries() if e.get("rewind_id") == rid]
    assert audit and all(e["origin"] == origin for e in audit)


def test_assistant_requests_say_they_came_from_voice():
    from ark.assistant.agent_client import AgentClient

    class S:
        def __init__(self):
            self.calls = []

        def post(self, url, json=None, headers=None, timeout=None):
            self.calls.append(json)

            class R:
                def raise_for_status(self):
                    pass

                def json(self):
                    return {}
            return R()

    sess = S()
    AgentClient("http://127.0.0.1:1", session=sess).submit_task("x", response_style="voice")
    assert sess.calls[0]["context"] == {"origin": "voice"}


def test_activity_log_records_conversation_ids_only(stack):
    s, w = stack, stack["work"]
    submit(s, "move a", [step("move_file", source=str(w / "a.txt"), destination=str(w / "sub"))], conversation_id="cv-9")
    row = next(e for e in activity_log.list_entries() if e["tool_name"] == "move_file")
    assert row["conversation_id"] == "cv-9"
    for bad in ("has spaces", "x" * 81, "../etc", "<script>"):
        with pytest.raises(ValueError):
            activity_log.log_action(tool_name="t", decision="allow", result_status="x", conversation_id=bad)


def test_this_conversation_lists_irreversible_actions(stack):
    s, w = stack, stack["work"]
    submit(s, "move a", [step("move_file", source=str(w / "a.txt"), destination=str(w / "sub"))], conversation_id="cv1")
    submit(s, "close it", [step("close_window", process_image="notepad.exe")], conversation_id="cv1")
    submit(s, "close in other", [step("close_window", process_image="notepad.exe")], conversation_id="cv2")
    task = say(s, "undo everything in this conversation", conversation_id="cv1")
    card = s["mgr"].get_request(task.pending_approval_id).arguments
    assert card["restore"] == ["Moved a.txt"] and card["cannot_undo"] == ["close window"]
