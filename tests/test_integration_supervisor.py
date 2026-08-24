"""
Integration smoke test: one real Supervisor Agent run -- real LLM code
generation, real local subprocess execution, real self-correction loop.
Makes real Groq API calls.

Run with: pytest --run-integration tests/test_integration_supervisor.py
"""

import pytest

from app.supervisor import run_supervisor_task

pytestmark = pytest.mark.integration


@pytest.mark.timeout(150)
def test_supervisor_real_run_completes_without_hanging_or_crashing(sample_csv_path, tmp_workdir):
    """
    Either a successful run (generated_files non-empty) or a clean
    failure after exhausting attempts is an acceptable pass here -- the
    point of this smoke test is confirming the attempt loop actually
    completes (doesn't hang, doesn't raise), not that the LLM always
    succeeds on real, uncontrolled generations.
    """
    result = run_supervisor_task(
        goal="Read the CSV and print the total revenue across all rows",
        data_file_path=sample_csv_path,
        workdir=tmp_workdir,
        max_attempts=2,
    )

    assert isinstance(result["success"], bool)
    assert isinstance(result["attempts"], int) and result["attempts"] >= 1
    assert result["run_dir"] is not None

    if result["success"]:
        assert isinstance(result["generated_files"], list)
        assert result["error"] is None
    else:
        assert result["error"].strip() != ""
