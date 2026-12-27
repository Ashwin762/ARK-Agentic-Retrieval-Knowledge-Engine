"""
Real HTTP-level test of POST /api/v1/voice/stop-speaking -- same
TestClient(app) pattern as tests/test_api.py. app.voice_tts.stop_speaking
is monkeypatched so this never touches a real SAPI engine.
"""

from starlette.testclient import TestClient

from api.main import app

client = TestClient(app)


def test_stop_speaking_endpoint_calls_through_and_returns_success(monkeypatch):
    import app.voice_tts as tts

    calls = []
    monkeypatch.setattr(tts, "stop_speaking", lambda: calls.append(True))

    response = client.post("/api/v1/voice/stop-speaking")
    assert response.status_code == 200
    assert response.json() == {"success": True}
    assert calls == [True]


def test_stop_speaking_endpoint_degrades_to_no_op_on_error(monkeypatch):
    import app.voice_tts as tts

    def _raise():
        raise RuntimeError("engine not ready")

    monkeypatch.setattr(tts, "stop_speaking", _raise)

    response = client.post("/api/v1/voice/stop-speaking")
    assert response.status_code == 200
    body = response.json()
    assert body["success"] is False
    assert "engine not ready" in body["error"]
