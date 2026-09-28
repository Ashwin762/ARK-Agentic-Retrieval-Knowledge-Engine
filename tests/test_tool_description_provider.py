"""
Real, deterministic tests that config-dependent tool descriptions are
evaluated fresh on every access (via ToolDefinition.description_provider),
not baked in once at registration time -- the real bug found live while
testing launch_application through the frontend: the description built
at backend startup went stale the moment a human edited config/
launchable_apps.json, and stayed stale (misleading the planner) until
the next restart.

For each of the three config-dependent tools (launch_application,
discover_and_answer, discover_and_answer_audio), this: builds the tool
once, changes the real config file it reads, and confirms accessing
`.description` again -- in the SAME process, no restart -- reflects the
new config. Also rebuilds a real AgentRuntime-style planning prompt
(_format_available_tools_for_prompt) to confirm the new text reaches
that surface too, since that's the actual planning prompt the LLM sees.

Uses tmp_path-based real config files and monkeypatches each config
module's CONFIG_PATH -- never touches the real project's config/ files.
"""

import json
import os

import pytest

from app.tool_registry import (
    ToolRegistry,
    build_launch_application_tool,
    build_discover_and_answer_tool,
    build_discover_and_answer_audio_tool,
)
from app import launchable_apps_config
from app import watched_dirs_config


@pytest.fixture
def isolated_launchable_apps_config(tmp_path):
    real_path = launchable_apps_config.CONFIG_PATH
    cfg_path = tmp_path / "launchable_apps.json"
    cfg_path.write_text(json.dumps({"launchable_apps": []}), encoding="utf-8")
    launchable_apps_config.CONFIG_PATH = str(cfg_path)
    try:
        yield cfg_path
    finally:
        launchable_apps_config.CONFIG_PATH = real_path


@pytest.fixture
def isolated_watched_dirs_config(tmp_path):
    real_path = watched_dirs_config.CONFIG_PATH
    cfg_path = tmp_path / "watched_dirs.json"
    cfg_path.write_text(json.dumps({"watched_directories": [], "watched_audio_directories": []}), encoding="utf-8")
    watched_dirs_config.CONFIG_PATH = str(cfg_path)
    try:
        yield cfg_path
    finally:
        watched_dirs_config.CONFIG_PATH = real_path


def test_launch_application_description_reflects_config_change_without_restart(isolated_launchable_apps_config):
    tool = build_launch_application_tool()

    before = tool.definition.description
    assert "notepad" not in before.lower() or "No applications are currently approved" in before
    assert "No applications are currently approved" in before

    # A human edits the real config file -- same process, tool object never rebuilt.
    new_dir = os.path.dirname(str(isolated_launchable_apps_config))
    notepad_path = os.path.join(new_dir, "fake_notepad.exe")
    open(notepad_path, "w").close()
    isolated_launchable_apps_config.write_text(json.dumps({
        "launchable_apps": [{"id": "notepad", "label": "Notepad", "path": notepad_path, "added_at": "2026-01-01T00:00:00Z"}]
    }), encoding="utf-8")

    after = tool.definition.description
    assert "'notepad'" in after
    assert after != before


def test_discover_and_answer_description_reflects_config_change_without_restart(tmp_path, isolated_watched_dirs_config):
    tool = build_discover_and_answer_tool()

    before = tool.definition.description
    assert "No directories are currently watched" in before

    watch_dir = tmp_path / "watched_docs"
    watch_dir.mkdir()
    isolated_watched_dirs_config.write_text(json.dumps({
        "watched_directories": [{"path": str(watch_dir), "label": "Test Docs", "added_at": "2026-01-01T00:00:00Z"}],
        "watched_audio_directories": [],
    }), encoding="utf-8")

    after = tool.definition.description
    assert str(watch_dir) in after
    assert "Test Docs" in after
    assert after != before


def test_discover_and_answer_audio_description_reflects_config_change_without_restart(tmp_path, isolated_watched_dirs_config):
    tool = build_discover_and_answer_audio_tool()

    before = tool.definition.description
    assert "No audio directories are currently watched" in before

    watch_dir = tmp_path / "watched_audio"
    watch_dir.mkdir()
    isolated_watched_dirs_config.write_text(json.dumps({
        "watched_directories": [],
        "watched_audio_directories": [{"path": str(watch_dir), "label": "Test Audio", "added_at": "2026-01-01T00:00:00Z"}],
    }), encoding="utf-8")

    after = tool.definition.description
    assert str(watch_dir) in after
    assert "Test Audio" in after
    assert after != before


def test_planning_prompt_reflects_config_change_without_restart(isolated_launchable_apps_config):
    """
    The actual surface a real planner reads: AgentRuntime._format_
    available_tools_for_prompt() -- built fresh per _create_plan() call,
    so a live config edit reaches the real planning prompt too, not just
    the ToolDefinition object in isolation.
    """
    from app.agent_runtime import AgentRuntime

    registry = ToolRegistry()
    registry.register(build_launch_application_tool())

    # Build a minimal AgentRuntime -- only tool_registry is used by
    # _format_available_tools_for_prompt(), so stub the rest.
    runtime = AgentRuntime.__new__(AgentRuntime)
    runtime.tool_registry = registry

    prompt_before = runtime._format_available_tools_for_prompt()
    assert "No applications are currently approved" in prompt_before

    new_dir = os.path.dirname(str(isolated_launchable_apps_config))
    calc_path = os.path.join(new_dir, "fake_calc.exe")
    open(calc_path, "w").close()
    isolated_launchable_apps_config.write_text(json.dumps({
        "launchable_apps": [{"id": "calculator", "label": "Calculator", "path": calc_path, "added_at": "2026-01-01T00:00:00Z"}]
    }), encoding="utf-8")

    prompt_after = runtime._format_available_tools_for_prompt()
    assert "'calculator'" in prompt_after
    assert prompt_after != prompt_before
