"""
A scripted stand-in for the Groq model, so the integration files that used
to need a real LLM run offline (S3 item 1). It answers the four kinds of
prompt ARK sends, deterministically, from the goal text alone:

  planning ("Goal: ...")            -> a plan JSON
  fast-path argument extraction     -> the tool's arguments JSON (or null)
  UI sequence planning              -> {"actions": [...]} from the listed handles
  intent routing                    -> {"route": "agent" | "chat"}

Goals it understands (the ones the integration files use):
  "Use the <tool> tool ... app_id 'x' ... automation_id 'y' / path 'p' /
   name 'n' ... with the text 't'"          -> one step calling <tool>
  "Open <App> and work out 7 plus 7."       -> launch_application + list_window_controls

It never sees the network. Use the `scripted_llm` fixture (tests/conftest.py);
`pytest --real-groq` turns it off so the same tests run against the real model.
"""

import json
import re
from typing import Any, Dict, List

_WORDS = {"0": "Zero", "1": "One", "2": "Two", "3": "Three", "4": "Four", "5": "Five", "6": "Six",
          "7": "Seven", "8": "Eight", "9": "Nine", "plus": "Plus", "minus": "Minus", "times": "Multiply by",
          "divided": "Divide by"}


class _Reply:
    def __init__(self, text: str):
        self.content = text


def _quoted(goal: str, label: str) -> Any:
    m = re.search(label + r"\s+'([^']*)'", goal)
    return m.group(1) if m else None


def arguments_for(tool: str, goal: str) -> Dict[str, Any]:
    args: Dict[str, Any] = {}
    for key, label in (("app_id", r"app_id"), ("automation_id", r"automation_id"), ("path", r"path"),
                       ("name", r"field with name"), ("text", r"with the text")):
        value = _quoted(goal, label)
        if value is not None:
            args[key] = value
    return args


def plan_for(goal: str) -> Dict[str, Any]:
    m = re.search(r"Use the (\w+) tool", goal)
    if m:
        tool = m.group(1)
        return {"steps": [{"step_id": "1", "description": f"Call {tool} as asked.", "tool_name": tool,
                           "arguments": arguments_for(tool, goal), "expected_outcome": "The tool runs."}]}
    m = re.search(r"Open (\w+) and work out", goal, re.I)
    if m:
        app = m.group(1).lower()
        return {"steps": [
            {"step_id": "1", "description": f"Open {m.group(1)}.", "tool_name": "launch_application",
             "arguments": {"app_id": app}, "expected_outcome": "It opens."},
            {"step_id": "2", "description": "Look at its controls.", "tool_name": "list_window_controls",
             "arguments": {"app_id": app}, "expected_outcome": "Controls listed."},
        ]}
    return {"steps": []}


def sequence_for(goal: str, listing: str) -> Dict[str, Any]:
    controls = re.findall(r'^\s*(c\d+): .*?"(.*)"', listing, re.M)
    by_name = {name.strip().lower(): handle for handle, name in controls}
    m = re.search(r"work out (.+?)\.?$", goal, re.I)
    words = (m.group(1) if m else "").split()
    actions: List[Dict[str, str]] = []
    for w in words + ["equals"]:
        name = _WORDS.get(w.lower(), w.capitalize()).lower()
        handle = by_name.get(name) or next((h for n, h in by_name.items() if n.startswith(name)), None)
        if handle:
            actions.append({"handle": handle, "action": "invoke"})
    return {"actions": actions}


class ScriptedLLM:
    def __init__(self):
        self.calls: List[str] = []

    def invoke(self, messages) -> _Reply:
        system = getattr(messages[0], "content", "")
        user = getattr(messages[-1], "content", "")
        if "Extract ONLY the JSON arguments" in system:
            self.calls.append("extract")
            tool = re.search(r"^Tool: (\w+)", user, re.M)
            goal = re.search(r"User request: (.*)", user, re.S)
            args = arguments_for(tool.group(1), goal.group(1)) if tool and goal else {}
            return _Reply(json.dumps(args) if args else "null")
        if "Discovered controls" in user:
            self.calls.append("sequence")
            goal = re.search(r"^Goal: (.*)$", user, re.M).group(1)
            return _Reply(json.dumps(sequence_for(goal, user)))
        if user.startswith("User message:"):
            self.calls.append("route")
            message = user.split("\n", 1)[0].lower()
            agent = any(w in message for w in ("press", "open", "launch", "read", "use the", "click", "type"))
            return _Reply(json.dumps({"route": "agent" if agent else "chat"}))
        if user.startswith("Goal:"):
            self.calls.append("plan")
            goal = user.split("\n", 1)[0][len("Goal: "):]
            return _Reply(json.dumps(plan_for(goal)))
        self.calls.append("other")
        return _Reply("{}")
