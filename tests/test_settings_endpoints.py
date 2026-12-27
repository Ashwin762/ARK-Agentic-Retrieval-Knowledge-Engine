"""
Phase 5 item 2: HTTP-level tests of GET/POST /api/v1/settings/flags and
GET /api/v1/settings/allowlists -- same TestClient(app) pattern as
tests/test_google_api_endpoints.py. app.local_settings's real file I/O
is redirected to a temp path; no real settings file in the repo is ever
touched by this suite.
"""

import os

import pytest
from starlette.testclient import TestClient

import api.main as main
from api.main import app
from app import local_settings

client = TestClient(app)


@pytest.fixture
def isolated_settings_path(tmp_path, monkeypatch):
    path = str(tmp_path / "local_settings.json")
    monkeypatch.setattr(local_settings, "SETTINGS_PATH", path)
    return path


@pytest.fixture
def clean_flag_env(monkeypatch):
    for flag in local_settings.TOGGLEABLE_FLAGS:
        monkeypatch.delenv(flag, raising=False)


def test_get_flags_returns_every_toggleable_flag(isolated_settings_path, clean_flag_env):
    response = client.get("/api/v1/settings/flags")
    assert response.status_code == 200
    body = response.json()
    assert set(body["flags"].keys()) == set(local_settings.TOGGLEABLE_FLAGS.keys())


def test_post_flags_without_confirm_is_rejected(isolated_settings_path, clean_flag_env):
    response = client.post("/api/v1/settings/flags", json={"flags": {"ARK_ALLOW_GOOGLE": True}})
    assert response.status_code == 400
    assert local_settings.load_raw_settings() == {}


def test_post_flags_with_confirm_saves_and_reports_restart_required(isolated_settings_path, clean_flag_env):
    response = client.post(
        "/api/v1/settings/flags",
        json={"flags": {"ARK_ALLOW_GOOGLE": True}, "confirm": True},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["success"] is True
    assert body["restart_required"] is True
    assert local_settings.load_raw_settings() == {"ARK_ALLOW_GOOGLE": True}
    # Saving never applies to the already-running process.
    assert os.environ.get("ARK_ALLOW_GOOGLE") != "1"


def test_post_flags_rejects_unknown_flag_name(isolated_settings_path, clean_flag_env):
    response = client.post(
        "/api/v1/settings/flags",
        json={"flags": {"NOT_A_REAL_FLAG": True}, "confirm": True},
    )
    assert response.status_code == 400
    assert local_settings.load_raw_settings() == {}


def test_get_allowlists_returns_known_keys():
    response = client.get("/api/v1/settings/allowlists")
    assert response.status_code == 200
    body = response.json()
    assert "launchable_apps" in body["allowlists"]
    assert "watched_dirs" in body["allowlists"]


def test_settings_endpoints_reject_non_loopback_client(isolated_settings_path, clean_flag_env, monkeypatch):
    """
    Forces client_host outside ALLOWED_LOOPBACK_ORIGINS by monkeypatching
    the dependency's own check target, mirroring how
    tests/test_agent_communication.py proves the agent router's identical
    loopback gate (TestClient always reports "testclient" as the host, so
    this swaps the allowed-origins set itself rather than the request).
    """
    monkeypatch.setattr(main, "ALLOWED_LOOPBACK_ORIGINS", {"not-this-host"})
    response = client.get("/api/v1/settings/flags")
    assert response.status_code == 403


def test_settings_endpoints_require_token_when_one_is_configured(isolated_settings_path, clean_flag_env, monkeypatch):
    monkeypatch.setattr(main, "ARK_AGENT_TOKEN", "secret-token")
    response = client.get("/api/v1/settings/flags")
    assert response.status_code == 401

    response = client.get("/api/v1/settings/flags", headers={"X-ARK-Agent-Token": "secret-token"})
    assert response.status_code == 200
