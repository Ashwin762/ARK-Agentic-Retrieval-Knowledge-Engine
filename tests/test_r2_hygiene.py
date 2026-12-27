"""
R2 hygiene: request metadata never becomes planning context, and a backend
process has exactly one agent host (the one api.main creates), which every
router -- agent API and Settings router alike -- uses.

The host checks run in a fresh subprocess so they don't depend on what
other tests have imported.
"""

import json
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent

_ONE_HOST = r'''
import gc, json, os, sys
sys.path.insert(0, os.getcwd())
os.environ["ARK_SKIP_USER_SETTINGS"] = "1"
os.environ["ARK_WARM_MODELS"] = "0"
import api.settings_api as settings_api
from app.local_agent import LocalAgentHost
before_main = sum(isinstance(o, LocalAgentHost) for o in gc.get_objects())
import api.main as main
from fastapi.testclient import TestClient
c = TestClient(main.app)
w = {"X-ARK-Settings": "1", "Origin": "http://127.0.0.1:5173"}
c.get("/api/v1/settings/permissions")                       # reads CORS origins (the R1 bug path)
c.get("/api/v1/settings/ledger")
c.post("/api/v1/settings/approvals/nope/approve", headers=w, json={})
c.post("/api/v1/settings/ledger/undo_ffffffffffffffff/undo", headers=w)
c.get("/api/v1/agent/approvals")
gc.collect()
hosts = [o for o in gc.get_objects() if isinstance(o, LocalAgentHost)]
print(json.dumps({"before_main": before_main, "hosts": len(hosts),
                  "running": sum(1 for h in hosts if h.is_running),
                  "settings_host_is_main_host": settings_api._HOST is main.host}))
'''


def test_one_agent_host_per_backend_process():
    out = subprocess.run([sys.executable, "-c", _ONE_HOST], cwd=str(REPO), capture_output=True, text=True, timeout=180)
    assert out.returncode == 0, out.stderr[-3000:]
    result = json.loads(out.stdout.strip().splitlines()[-1])
    assert result == {"before_main": 0, "hosts": 1, "running": 1, "settings_host_is_main_host": True}


def test_settings_router_never_imports_api_main():
    import ast
    tree = ast.parse((REPO / "api" / "settings_api.py").read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            assert node.module != "api.main", "settings_api must not import api.main (it would start a second host)"
        if isinstance(node, ast.Import):
            assert all(a.name != "api.main" for a in node.names)


def test_only_api_main_constructs_an_agent_host():
    offenders = []
    for root in ("app", "api", "ark"):
        for py in (REPO / root).rglob("*.py"):
            text = py.read_text(encoding="utf-8")
            if "LocalAgentHost(" in text and not text.count("class LocalAgentHost"):
                offenders.append(str(py.relative_to(REPO)))
    assert offenders == [str(Path("api") / "main.py")]


def test_metadata_is_not_planning_context():
    """origin / conversation / routine / history refs don't disable local
    intents or the fast path, and never reach the planner prompt; ids and
    safety flags (task_id, approval_id, tainted) don't either."""
    from app.agent_runtime import AgentRuntime, _NOT_FOR_THE_PLANNER, _REQUEST_METADATA_KEYS
    from app.execution_boundary import ExecutionBoundary
    from app.permission_engine import PermissionEngine
    from app.tool_registry import ToolRegistry, build_get_time_tool

    seen = []

    class Spy:
        def invoke(self, messages):
            seen.append(messages[-1].content)

            class R:
                content = '{"steps": []}'
            return R()

    reg = ToolRegistry()
    reg.register(build_get_time_tool())
    rt = AgentRuntime(ExecutionBoundary(reg, PermissionEngine()), reg, llm=Spy())
    meta = {"origin": "voice", "conversation_id": "c1", "routine_id": "r1", "history_refs": ["x:1"]}
    plan = rt._create_plan("what time is it", context=meta)
    assert plan.steps[0].tool_name == "get_time" and seen == []          # local intent still used, no LLM
    from app.agent_runtime import AgentPlanningError
    try:  # the stub returns no steps; only the prompt it was given matters here
        rt._create_plan("tell me something about planets",
                        context={**meta, "task_id": "t", "approval_id": "a", "tainted": True, "topic": "space"})
    except AgentPlanningError:
        pass
    prompt = seen[-1]
    assert '"topic": "space"' in prompt
    for key in _REQUEST_METADATA_KEYS | _NOT_FOR_THE_PLANNER:
        assert f'"{key}"' not in prompt, key
