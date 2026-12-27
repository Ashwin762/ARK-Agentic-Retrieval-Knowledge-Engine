"""
Phase 5 item 2 (Settings screen, human-only): unit tests for
app.local_settings -- the flags registry, the read helpers, and the one
write function (save_settings). No HTTP, no TestClient here; see
tests/test_settings_endpoints.py for the HTTP-level behavior and
tests/test_local_settings_unreachable.py for the structural proof that
none of this is reachable from the agent/tool path.
"""

import json
import os

import pytest

from app import local_settings


@pytest.fixture
def isolated_settings_path(tmp_path, monkeypatch):
    path = str(tmp_path / "local_settings.json")
    monkeypatch.setattr(local_settings, "SETTINGS_PATH", path)
    return path


@pytest.fixture
def clean_flag_env(monkeypatch):
    for flag in local_settings.TOGGLEABLE_FLAGS:
        monkeypatch.delenv(flag, raising=False)


def test_load_raw_settings_returns_empty_dict_when_file_missing(isolated_settings_path):
    assert local_settings.load_raw_settings() == {}


def test_load_raw_settings_returns_empty_dict_on_corrupt_json(isolated_settings_path):
    with open(isolated_settings_path, "w", encoding="utf-8") as f:
        f.write("{not valid json")
    assert local_settings.load_raw_settings() == {}


def test_load_raw_settings_ignores_unknown_keys(isolated_settings_path):
    with open(isolated_settings_path, "w", encoding="utf-8") as f:
        json.dump({"flags": {"ARK_ALLOW_GOOGLE": True, "SOME_RANDOM_ENV_VAR": True}}, f)
    assert local_settings.load_raw_settings() == {"ARK_ALLOW_GOOGLE": True}


def test_save_settings_rejects_unknown_flag(isolated_settings_path):
    with pytest.raises(ValueError):
        local_settings.save_settings({"NOT_A_REAL_FLAG": True})


def test_save_settings_writes_and_merges(isolated_settings_path):
    local_settings.save_settings({"ARK_ALLOW_GOOGLE": True})
    local_settings.save_settings({"ARK_ALLOW_BROWSER": True})
    saved = local_settings.load_raw_settings()
    assert saved == {"ARK_ALLOW_GOOGLE": True, "ARK_ALLOW_BROWSER": True}


def test_save_settings_never_touches_os_environ(isolated_settings_path, clean_flag_env):
    local_settings.save_settings({"ARK_ALLOW_GOOGLE": True})
    assert "ARK_ALLOW_GOOGLE" not in os.environ


def test_apply_saved_settings_sets_env_when_saved_true(isolated_settings_path, clean_flag_env):
    local_settings.save_settings({"ARK_ALLOW_GOOGLE": True})
    local_settings.apply_saved_settings_to_environment()
    assert os.environ.get("ARK_ALLOW_GOOGLE") == "1"


def test_apply_saved_settings_does_not_override_a_real_env_var(isolated_settings_path, monkeypatch):
    monkeypatch.setenv("ARK_ALLOW_GOOGLE", "0")
    local_settings.save_settings({"ARK_ALLOW_GOOGLE": True})
    local_settings.apply_saved_settings_to_environment()
    assert os.environ.get("ARK_ALLOW_GOOGLE") == "0"


def test_apply_saved_settings_does_not_set_env_when_saved_false(isolated_settings_path, clean_flag_env):
    local_settings.save_settings({"ARK_ALLOW_GOOGLE": False})
    local_settings.apply_saved_settings_to_environment()
    assert "ARK_ALLOW_GOOGLE" not in os.environ


def test_get_effective_flags_covers_every_toggleable_flag(isolated_settings_path, clean_flag_env):
    flags = local_settings.get_effective_flags()
    assert set(flags.keys()) == set(local_settings.TOGGLEABLE_FLAGS.keys())
    for info in flags.values():
        assert info["active"] is False
        assert info["saved"] is False
        assert info["restart_required"] is False


def test_get_effective_flags_flags_restart_required_on_mismatch(isolated_settings_path, clean_flag_env):
    local_settings.save_settings({"ARK_ALLOW_GOOGLE": True})
    flags = local_settings.get_effective_flags()
    assert flags["ARK_ALLOW_GOOGLE"]["saved"] is True
    assert flags["ARK_ALLOW_GOOGLE"]["active"] is False
    assert flags["ARK_ALLOW_GOOGLE"]["restart_required"] is True


def test_flags_are_off_by_default_with_no_settings_file(isolated_settings_path, clean_flag_env):
    assert all(not v for v in local_settings.load_raw_settings().values())
    for info in local_settings.get_effective_flags().values():
        assert info["active"] is False


def test_get_allowlists_returns_the_known_allowlist_keys():
    allowlists = local_settings.get_allowlists()
    assert set(allowlists.keys()) == {
        "launchable_apps",
        "watched_dirs",
        "screen_capture_denylist",
        "browser_allowed_domains",
        "input_target_apps",
    }
