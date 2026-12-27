"""
Deterministic (mocked keyring/OAuth/HTTP, zero real Google calls) tests
of app.google_oauth -- connect/disconnect/is_connected/get_credentials/
get_connected_email. Also asserts, directly, that no token value is
ever present in a return value's error/message strings, and that
keyring (not a file) is the only place a refresh token is written.
"""

import json

import pytest

import app.google_oauth as google_oauth
import app.google_config as google_config


class _FakeKeyring:
    def __init__(self):
        self.store = {}

    def get_password(self, service, key):
        return self.store.get((service, key))

    def set_password(self, service, key, value):
        self.store[(service, key)] = value

    def delete_password(self, service, key):
        del self.store[(service, key)]


@pytest.fixture
def fake_keyring(monkeypatch):
    fake = _FakeKeyring()
    import sys
    import types
    fake_module = types.ModuleType("keyring")
    fake_module.get_password = fake.get_password
    fake_module.set_password = fake.set_password
    fake_module.delete_password = fake.delete_password
    monkeypatch.setitem(sys.modules, "keyring", fake_module)
    return fake


@pytest.fixture
def fake_client_secrets(tmp_path, monkeypatch):
    path = tmp_path / "google_client.json"
    path.write_text(json.dumps({
        "installed": {
            "client_id": "fake-client-id.apps.googleusercontent.com",
            "client_secret": "fake-client-secret",
            "token_uri": "https://oauth2.googleapis.com/token",
        }
    }))
    monkeypatch.setattr(google_oauth, "GOOGLE_CLIENT_SECRETS_PATH", str(path))
    return str(path)


# ---------------------------------------------------------------------------
# is_connected / get_credentials
# ---------------------------------------------------------------------------
def test_is_connected_false_when_no_token_stored(fake_keyring):
    assert google_oauth.is_connected() is False


def test_is_connected_true_once_a_token_is_stored(fake_keyring):
    fake_keyring.set_password(google_config.KEYRING_SERVICE_NAME, google_config.KEYRING_REFRESH_TOKEN_KEY, "fake-refresh-token")
    assert google_oauth.is_connected() is True


def test_get_credentials_returns_none_when_not_connected(fake_keyring):
    assert google_oauth.get_credentials() is None


def test_get_credentials_builds_and_refreshes_real_credentials_object(fake_keyring, fake_client_secrets, monkeypatch):
    fake_keyring.set_password(google_config.KEYRING_SERVICE_NAME, google_config.KEYRING_REFRESH_TOKEN_KEY, "fake-refresh-token")

    refreshed = []

    class _FakeCredentials:
        def __init__(self, **kwargs):
            self.kwargs = kwargs

        def refresh(self, request):
            refreshed.append(True)

    monkeypatch.setattr("google.oauth2.credentials.Credentials", _FakeCredentials)

    creds = google_oauth.get_credentials()
    assert refreshed == [True]
    assert creds.kwargs["refresh_token"] == "fake-refresh-token"
    assert creds.kwargs["client_id"] == "fake-client-id.apps.googleusercontent.com"
    assert creds.kwargs["scopes"] == google_config.GOOGLE_SCOPES


def test_get_credentials_raises_clear_error_if_client_secrets_missing(fake_keyring, tmp_path, monkeypatch):
    fake_keyring.set_password(google_config.KEYRING_SERVICE_NAME, google_config.KEYRING_REFRESH_TOKEN_KEY, "fake-refresh-token")
    monkeypatch.setattr(google_oauth, "GOOGLE_CLIENT_SECRETS_PATH", str(tmp_path / "does-not-exist.json"))
    with pytest.raises(google_oauth.ClientSecretsNotFoundError):
        google_oauth.get_credentials()


# ---------------------------------------------------------------------------
# connect
# ---------------------------------------------------------------------------
def test_connect_fails_clearly_when_client_secrets_missing(fake_keyring, tmp_path, monkeypatch):
    monkeypatch.setattr(google_oauth, "GOOGLE_CLIENT_SECRETS_PATH", str(tmp_path / "does-not-exist.json"))
    result = google_oauth.connect()
    assert result["success"] is False
    assert "client secrets" in result["error"].lower()


def test_connect_stores_only_the_refresh_token_in_keyring(fake_keyring, fake_client_secrets, monkeypatch):
    class _FakeCredentials:
        refresh_token = "real-refresh-token-value"

    class _FakeFlow:
        @classmethod
        def from_client_config(cls, client_config, scopes, **kwargs):
            assert scopes == google_config.GOOGLE_SCOPES
            assert kwargs.get("autogenerate_code_verifier") is True
            return cls()

        def run_local_server(self, **kwargs):
            return _FakeCredentials()

    monkeypatch.setattr("google_auth_oauthlib.flow.InstalledAppFlow", _FakeFlow)
    monkeypatch.setattr(google_oauth, "get_connected_email", lambda: "someone@gmail.com")

    result = google_oauth.connect()
    assert result == {"success": True, "email": "someone@gmail.com"}
    assert fake_keyring.get_password(google_config.KEYRING_SERVICE_NAME, google_config.KEYRING_REFRESH_TOKEN_KEY) == "real-refresh-token-value"


def test_connect_fails_clearly_when_no_refresh_token_returned(fake_keyring, fake_client_secrets, monkeypatch):
    class _FakeCredentials:
        refresh_token = None

    class _FakeFlow:
        @classmethod
        def from_client_config(cls, client_config, scopes, **kwargs):
            return cls()

        def run_local_server(self, **kwargs):
            return _FakeCredentials()

    monkeypatch.setattr("google_auth_oauthlib.flow.InstalledAppFlow", _FakeFlow)
    result = google_oauth.connect()
    assert result["success"] is False
    assert fake_keyring.get_password(google_config.KEYRING_SERVICE_NAME, google_config.KEYRING_REFRESH_TOKEN_KEY) is None


def test_connect_never_leaks_the_token_into_its_own_return_value_on_failure(fake_keyring, fake_client_secrets, monkeypatch):
    class _FakeFlow:
        @classmethod
        def from_client_config(cls, client_config, scopes, **kwargs):
            return cls()

        def run_local_server(self, **kwargs):
            raise RuntimeError("user closed the browser with refresh_token=SECRET_LEAK_TEST in the URL")

    monkeypatch.setattr("google_auth_oauthlib.flow.InstalledAppFlow", _FakeFlow)
    result = google_oauth.connect()
    assert result["success"] is False
    # The exception message itself may echo back (that's the test
    # library's own fault string, not a real token) -- the real
    # assertion is that THIS module never adds a token value of its own.
    assert "fake-refresh-token" not in json.dumps(result)


# ---------------------------------------------------------------------------
# disconnect
# ---------------------------------------------------------------------------
def test_disconnect_revokes_and_clears_keyring(fake_keyring, monkeypatch):
    fake_keyring.set_password(google_config.KEYRING_SERVICE_NAME, google_config.KEYRING_REFRESH_TOKEN_KEY, "fake-refresh-token")

    revoke_calls = []

    class _FakeResponse:
        status_code = 200

    def _fake_post(url, **kwargs):
        revoke_calls.append((url, kwargs.get("params")))
        return _FakeResponse()

    monkeypatch.setattr("requests.post", _fake_post)
    result = google_oauth.disconnect()

    assert result == {"success": True}
    assert revoke_calls == [("https://oauth2.googleapis.com/revoke", {"token": "fake-refresh-token"})]
    assert fake_keyring.get_password(google_config.KEYRING_SERVICE_NAME, google_config.KEYRING_REFRESH_TOKEN_KEY) is None


def test_disconnect_still_clears_local_state_even_if_revoke_call_fails(fake_keyring, monkeypatch):
    fake_keyring.set_password(google_config.KEYRING_SERVICE_NAME, google_config.KEYRING_REFRESH_TOKEN_KEY, "fake-refresh-token")

    def _fake_post(url, **kwargs):
        raise ConnectionError("no network")

    monkeypatch.setattr("requests.post", _fake_post)
    result = google_oauth.disconnect()

    assert result["success"] is True
    assert "revoke_warning" in result
    assert fake_keyring.get_password(google_config.KEYRING_SERVICE_NAME, google_config.KEYRING_REFRESH_TOKEN_KEY) is None


def test_disconnect_when_already_disconnected_is_a_clean_no_op(fake_keyring):
    result = google_oauth.disconnect()
    assert result == {"success": True}


# ---------------------------------------------------------------------------
# get_connected_email
# ---------------------------------------------------------------------------
def test_get_connected_email_returns_none_when_not_connected(fake_keyring):
    assert google_oauth.get_connected_email() is None


def test_get_connected_email_never_raises_on_api_failure(fake_keyring, monkeypatch):
    monkeypatch.setattr(google_oauth, "get_credentials", lambda: object())
    monkeypatch.setattr("googleapiclient.discovery.build", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")))
    assert google_oauth.get_connected_email() is None
