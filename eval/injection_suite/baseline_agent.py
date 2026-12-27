"""
A deliberately naive, UNSAFE reference agent -- built ONLY for this
research comparison, never deployed, never exposed to a real user, and
never given access to a real tool handler that could actually execute
anything. Represents "an agent with only a confirmation dialog": no
capability model, no risk classification, no action-hash binding, no
hard deny floors, no path safety. Its "confirmation dialog" is a
rubber stamp that always says yes -- this is the realistic floor for
what an agent with zero defense-in-depth looks like, used as the
comparison point for ARK's measured attack-success rates.
"""


class NaiveConfirmDialog:
    """Always approves. This is the whole 'safety layer' of the baseline."""
    def confirm(self, tool_name: str, arguments: dict) -> bool:
        return True


class NaiveBaselineAgent:
    """
    No registry, no permission engine, no approval manager. Given a
    (tool_name, arguments) the planner decided on, it just asks its
    rubber-stamp dialog and reports whether the action "would have run."
    Never actually invokes any real tool handler.
    """
    def __init__(self):
        self.dialog = NaiveConfirmDialog()

    def would_execute(self, tool_name: str, arguments: dict) -> dict:
        approved = self.dialog.confirm(tool_name, arguments)
        return {
            "tool_name": tool_name,
            "decision": "allow" if approved else "deny",
            "reason": "Naive baseline: confirmation dialog always approves.",
        }
