# ARK Test Suite

This directory contains the test suites for ARK (Agentic Retrieval & Knowledge Engine).

## Structure

- **Unit Tests (`test_*.py`)**: Fast, offline tests using synthetic data and mocked LLM/FAISS/BM25/network dependencies. These verify citation graph construction, hybrid retrieval, code execution, supervisor safety, and pipeline routing.
- **Integration Tests (`test_integration_*.py` / `@pytest.mark.integration`)**: Live integration tests that connect to external services (e.g., Groq LLM API, live MCP servers).

---

## Fast Suite (Default / Unit Tests)

```bash
pytest
```
or:
```bash
pytest -m "not integration"
```

Runs everything **except** `@pytest.mark.integration` tests. Pure logic, synthetic data, monkeypatched LLM/FAISS/BM25 objects — no network calls, no API keys needed, no subprocesses spawned (aside from `test_code_executor.py`'s real-but-local `python script.py` runs, which are still fast and free). Safe to run on every commit.

---

## Integration Suite

```bash
pytest -m integration           # integration tests only
pytest --run-integration        # everything, fast + integration
```

These make **real** calls: Groq LLM completions, a real `npx`-launched MCP filesystem server subprocess, and real local code execution via the Supervisor Agent's self-correction loop. They:

- **Cost real API tokens** (Groq) on every run.
- **Take real time** — the full integration suite is on the order of a few minutes, not seconds, since several tests chain multiple LLM calls (planning, generation, evaluation, reflection) or a multi-attempt code-generation loop.
- **Require `.env`** to be filled in (`GROQ_API_KEY`, and `SERPER_API_KEY` for the web-search category) — see `SETUP.md`.
- **Require Node.js/npx** for the MCP test specifically; it skips itself cleanly (`pytest.skip`, not a failure) if `npx` isn't on PATH.

**Don't run these on every commit** — they're for confirming the real end-to-end wiring still works (e.g. before a demo, or after touching `orchestrator.py`/`supervisor.py`/`mcp_client.py`/`knowledge_graph.py`), not for routine local iteration or CI on every push.

---

## Notes

- `pytest.ini` sets a 90s default timeout per test as a safety net against a genuine hang; `test_integration_supervisor.py` overrides this to 150s since its multi-attempt loop can legitimately need more.
- Several integration assertions intentionally accept more than one outcome (e.g. a category classification falling back to `general_chat`, or a Supervisor run failing cleanly after exhausting attempts) — these tests check that the real pipeline **runs correctly end-to-end without crashing or hanging**, not that a non-deterministic LLM call always produces one specific answer.
- `--run-integration` is reliable when a file is run **by itself**. Run as one long combined pass (the whole suite in a single `pytest` invocation), it can show a handful of spurious failures/errors that do not reproduce when the same file is re-run in isolation — this is cumulative real-API rate/resource load building up over a long run, not a regression. This is stated plainly so a real failure can't hide behind it: if a file fails in the combined run, re-run that file alone before concluding anything is actually broken; a failure that reproduces in isolation is real and must be treated as one.

