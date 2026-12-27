"""
Real HTTP-level tests of GET /api/v1/google/status, POST /api/v1/google/
connect, and POST /api/v1/google/disconnect -- same TestClient(app)
pattern as tests/test_api.py. app.google_oauth is fully mocked (no real
OAuth flow, no real keyring, no real Google call).
"""

from starlette.testclient import TestClient

from api.main import app

client = TestClient(app)


def test_status_reports_not_allowed_when_feature_is_off(monkeypatch):
    import app.google_config as google_config
    monkeypatch.setattr(google_config, "GOOGLE_ALLOWED", False)

    response = client.get("/api/v1/google/status")
    assert response.status_code == 200
    assert response.json() == {"allowed": False, "connected": False, "email": None}


def test_status_reports_not_connected_when_allowed_but_no_token(monkeypatch):
    import app.google_config as google_config
    monkeypatch.setattr(google_config, "GOOGLE_ALLOWED", True)
    monkeypatch.setattr("app.google_oauth.is_connected", lambda: False)

    response = client.get("/api/v1/google/status")
    assert response.json() == {"allowed": True, "connected": False, "email": None}


def test_status_reports_connected_with_email_when_token_present(monkeypatch):
    import app.google_config as google_config
    monkeypatch.setattr(google_config, "GOOGLE_ALLOWED", True)
    monkeypatch.setattr("app.google_oauth.is_connected", lambda: True)
    monkeypatch.setattr("app.google_oauth.get_connected_email", lambda: "someone@gmail.com")

    response = client.get("/api/v1/google/status")
    assert response.json() == {"allowed": True, "connected": True, "email": "someone@gmail.com"}


def test_connect_refuses_when_feature_is_off(monkeypatch):
    import app.google_config as google_config
    monkeypatch.setattr(google_config, "GOOGLE_ALLOWED", False)

    response = client.post("/api/v1/google/connect")
    body = response.json()
    assert body["success"] is False
    assert "ARK_ALLOW_GOOGLE" in body["error"]


def test_connect_calls_through_when_allowed(monkeypatch):
    import app.google_config as google_config
    monkeypatch.setattr(google_config, "GOOGLE_ALLOWED", True)
    monkeypatch.setattr("app.google_oauth.connect", lambda: {"success": True, "email": "someone@gmail.com"})

    response = client.post("/api/v1/google/connect")
    assert response.json() == {"success": True, "email": "someone@gmail.com"}


def test_connect_degrades_to_error_response_on_exception(monkeypatch):
    import app.google_config as google_config
    monkeypatch.setattr(google_config, "GOOGLE_ALLOWED", True)

    def _raise():
        raise RuntimeError("boom")
    monkeypatch.setattr("app.google_oauth.connect", _raise)

    response = client.post("/api/v1/google/connect")
    assert response.status_code == 200
    assert response.json()["success"] is False


def test_disconnect_refuses_when_feature_is_off(monkeypatch):
    import app.google_config as google_config
    monkeypatch.setattr(google_config, "GOOGLE_ALLOWED", False)

    response = client.post("/api/v1/google/disconnect")
    body = response.json()
    assert body["success"] is False
    assert "ARK_ALLOW_GOOGLE" in body["error"]


def test_disconnect_calls_through_when_allowed(monkeypatch):
    import app.google_config as google_config
    monkeypatch.setattr(google_config, "GOOGLE_ALLOWED", True)
    monkeypatch.setattr("app.google_oauth.disconnect", lambda: {"success": True})

    response = client.post("/api/v1/google/disconnect")
    assert response.json() == {"success": True}


def test_no_endpoint_response_ever_contains_a_token_shaped_field(monkeypatch):
    import app.google_config as google_config
    monkeypatch.setattr(google_config, "GOOGLE_ALLOWED", True)
    monkeypatch.setattr("app.google_oauth.is_connected", lambda: True)
    monkeypatch.setattr("app.google_oauth.get_connected_email", lambda: "someone@gmail.com")
    monkeypatch.setattr("app.google_oauth.connect", lambda: {"success": True, "email": "someone@gmail.com"})
    monkeypatch.setattr("app.google_oauth.disconnect", lambda: {"success": True})

    for response in (
        client.get("/api/v1/google/status"),
        client.post("/api/v1/google/connect"),
        client.post("/api/v1/google/disconnect"),
    ):
        body = response.json()
        assert "token" not in str(body).lower()
