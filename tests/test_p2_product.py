"""
P2: reminder single owner, FastAPI lifespan, installer build (CI-like),
first-run model downloader, key storage, settings round-trip, diagnostics
redaction, Clear all data, live settings reload, and the structural rule
that no agent/tool path can reach any of the new settings code.
No network, no Groq, no real Credential Manager, no real user files.
"""

import ast
import hashlib
import io
import json
import os
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest
from fastapi import FastAPI
from starlette.testclient import TestClient

REPO = Path(__file__).resolve().parent.parent
GROQ_KEY = "gsk_" + "A1b2C3d4E5f6G7h8I9j0" * 2  # fake, test-only
REAL_HOME = os.path.expanduser("~")  # captured before any fixture fakes USERPROFILE


# ═══ 1a. reminder alerts: one owner ═════════════════════════════════════
class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t


def test_assistant_owns_alerts_while_its_lease_lives_then_console_takes_over():
    from app.alert_owner import AlertOwner
    clock = Clock()
    owner = AlertOwner(clock=clock, lease_seconds=15)
    assert owner.state() == {"owner": None, "console_should_alert": True}  # no assistant: console alerts
    owner.claim("assistant")
    assert owner.state() == {"owner": "assistant", "console_should_alert": False}
    clock.t = 14
    owner.claim("assistant")  # renewed every poll
    clock.t = 28
    assert owner.current() == "assistant"
    clock.t = 30  # assistant died: lease runs out, console takes over by itself
    assert owner.state()["console_should_alert"] is True


def test_clean_quit_hands_alerts_back_immediately():
    from app.alert_owner import AlertOwner
    owner = AlertOwner(clock=Clock())
    owner.claim("assistant")
    owner.release("assistant")
    assert owner.current() is None


def test_unknown_alert_owner_rejected():
    from app.alert_owner import AlertOwner
    with pytest.raises(ValueError):
        AlertOwner().claim("some-web-page")


@pytest.fixture
def agent_api():
    from app.agent_communication import create_agent_api_router
    from app.alert_owner import ALERT_OWNER
    from app.agent_runtime import AgentRuntime
    from app.approval_manager import ApprovalManager
    from app.execution_boundary import ExecutionBoundary
    from app.local_agent import HostConfig, LocalAgentHost
    from app.permission_engine import PermissionEngine, PermissionPolicy
    from app.tool_registry import ToolRegistry
    reg = ToolRegistry()
    boundary = ExecutionBoundary(reg, PermissionEngine(PermissionPolicy.default()), approval_manager=ApprovalManager())
    host = LocalAgentHost(AgentRuntime(boundary, reg), config=HostConfig())
    app = FastAPI()
    app.include_router(create_agent_api_router(host))
    ALERT_OWNER.release("assistant")
    yield TestClient(app)
    ALERT_OWNER.release("assistant")


def test_owner_endpoints_hand_off_both_ways(agent_api):
    assert agent_api.get("/api/v1/agent/reminders/owner").json()["console_should_alert"] is True
    assert agent_api.post("/api/v1/agent/reminders/owner", json={"owner": "assistant"}).json()["owner"] == "assistant"
    assert agent_api.get("/api/v1/agent/reminders/owner").json()["console_should_alert"] is False
    assert agent_api.delete("/api/v1/agent/reminders/owner").json()["owner"] is None
    assert agent_api.post("/api/v1/agent/reminders/owner", json={"owner": "x"}).status_code == 400


def test_assistant_claims_on_every_poll_and_releases_on_stop(tmp_path):
    from ark.assistant.reminders import ReminderWatcher
    from tests.test_m13_voice_and_skills import AlertClient, make_controller
    from tests.test_assistant_controller import FakeClient

    class OwningClient(AlertClient):
        def __init__(self, due):
            super().__init__(due)
            self.claims, self.releases = 0, 0

        def claim_alert_owner(self):
            self.claims += 1

        def release_alert_owner(self):
            self.releases += 1

    client = OwningClient([{"id": "r1", "text": "Timer: 1 minute is up"}])
    c, tts, _ = make_controller(FakeClient(), tmp_path=tmp_path)
    w = ReminderWatcher(client, c, notify=lambda m: None)
    w.poll_once()
    w.poll_once()
    assert client.claims == 2 and tts.spoken == ["Timer: 1 minute is up."]  # spoken exactly once
    w.stop()
    assert client.releases == 1


def test_console_lists_but_never_toasts_or_acknowledges_while_assistant_owns():
    src = (REPO / "frontend" / "src" / "components" / "DueRemindersToast.tsx").read_text(encoding="utf-8")
    owner_branch = src[src.index("if (owner === 'assistant')"):src.index("const handleDismiss")]
    assert "reminder-list" in owner_branch and "acknowledge" not in owner_branch and "reminder-toast" not in owner_branch
    assert "getReminderAlertOwner()" in src


def test_electron_does_not_notify_while_assistant_owns():
    src = (REPO / "electron" / "main.js").read_text(encoding="utf-8")
    poll = src[src.index("async function pollDueReminders"):]
    poll = poll[:poll.index("\n}\n")]
    assert "/api/v1/agent/reminders/owner" in poll and "owner === 'assistant'" in poll
    assert poll.index("reminders/owner") < poll.index("reminders/due")


# ═══ 1b/1c. lifespan, dead code ═════════════════════════════════════════
def test_startup_uses_lifespan_not_on_event():
    src = (REPO / "api" / "main.py").read_text(encoding="utf-8")
    assert "@app.on_event" not in src and "lifespan=_lifespan" in src
    import api.main
    with TestClient(api.main.app) as client:  # runs the lifespan (warm-up is off in tests)
        assert client.get("/health").status_code == 200
        assert client.get("/api/v1/status/models").json()["ready"] is True


def test_backend_supervisor_is_gone():
    assert not (REPO / "electron" / "backendSupervisor.js").exists()
    for f in (REPO / "electron").glob("*.js"):
        assert "require('./backendSupervisor')" not in f.read_text(encoding="utf-8")


# ═══ 2. installer ═══════════════════════════════════════════════════════
def test_installer_ci_build_stages_layout_without_personal_data(tmp_path):
    out = subprocess.run([sys.executable, str(REPO / "installer" / "build_installer.py"), "--ci", "--stage-only",
                          "--build-dir", str(tmp_path)], capture_output=True, text=True, timeout=300, cwd=str(REPO))
    assert out.returncode == 0, out.stdout + out.stderr
    stage = tmp_path / "stage-ci"
    assert {p.name for p in stage.iterdir()} == {"app", "python", "window"}
    app = stage / "app"
    assert (app / "ark_start.pyw").exists() and (app / "ark.ico").exists()
    assert json.loads((app / "ark_install.json").read_text())["ci"] is True
    watched = json.loads((app / "config" / "watched_dirs.json").read_text())
    assert watched == {"watched_directories": [], "watched_audio_directories": []}  # none by default
    assert not (app / "config" / "local_settings.json").exists()


@pytest.mark.skipif(not os.getenv("ARK_MAKENSIS") or not Path(os.getenv("ARK_MAKENSIS", "x")).exists(),
                    reason="NSIS (makensis) not available; set ARK_MAKENSIS to compile the CI installer")
def test_installer_ci_build_compiles_with_nsis(tmp_path):
    out = subprocess.run([sys.executable, str(REPO / "installer" / "build_installer.py"), "--ci", "--build-dir",
                          str(tmp_path / "b"), "--out", str(tmp_path / "dist")], capture_output=True, text=True,
                         timeout=600, cwd=str(REPO))
    assert out.returncode == 0, out.stdout + out.stderr
    assert list((tmp_path / "dist").glob("ARK-Setup-*-ci.exe"))


def test_package_closure_excludes_dev_tools_and_models():
    sys.path.insert(0, str(REPO / "installer"))
    try:
        import build_installer as b
    finally:
        sys.path.pop(0)
    names = b.requirement_names(REPO / "requirements.txt")
    assert "fastapi" in names and "pytest" not in names and "streamlit" not in names
    closure = b.package_closure(["fastapi"])
    assert "starlette" in closure and "pydantic" in closure  # real dependency resolution
    assert any(p.search("openwakeword/resources/models/hey_jarvis_v0.1.onnx") for p in b.SITE_EXCLUDE_PATTERNS)
    assert any(p.search("x/__pycache__/y.cpython-314.pyc") for p in b.SITE_EXCLUDE_PATTERNS)


def test_nsis_script_is_per_user_with_optional_autostart_and_careful_uninstall():
    nsi = (REPO / "installer" / "ark.nsi").read_text(encoding="utf-8")
    assert "RequestExecutionLevel user" in nsi and 'InstallDir "$LOCALAPPDATA\\ARK"' in nsi
    assert 'Section /o "Start ARK when I sign in"' in nsi  # optional, off by default
    assert "HKLM" not in nsi  # nothing machine-wide
    assert "$SMPROGRAMS\\ARK\\ARK.lnk" in nsi
    uninstall = nsi[nsi.index('Section "Uninstall"'):]
    assert "MB_YESNO" in nsi and "/DELETEDATA" in nsi and "MB_DEFBUTTON2" in nsi  # asks; default keeps data
    data = uninstall[uninstall.index("; User data"):]
    assert 'RMDir /r "$PROFILE\\.ark"' in data and '${If} $DeleteData == "1"' in data
    assert 'RMDir /r "$PROFILE\\.ark"' not in uninstall[:uninstall.index("; User data")]
    assert "forget-credentials" in uninstall


# ═══ 2b. model downloader ═══════════════════════════════════════════════
class FakeResp:
    def __init__(self, body: bytes, status=200, fail_after=None):
        self.body, self.status_code, self.fail_after = body, status, fail_after

    def iter_content(self, n):
        sent = 0
        for i in range(0, len(self.body), 4):
            if self.fail_after is not None and sent >= self.fail_after:
                raise ConnectionError("connection dropped")
            chunk = self.body[i:i + 4]
            sent += len(chunk)
            yield chunk

    def close(self):
        pass


def model_files(tmp_path, payload=b"model-bytes-0123456789"):
    from ark.model_download import ModelFile
    return [ModelFile("g", "m.bin", "https://example.invalid/m.bin", len(payload), hashlib.sha256(payload).hexdigest(),
                      tmp_path / "g" / "m.bin")], payload


def test_download_verifies_checksum_and_marks_file(tmp_path):
    from ark import model_download as md
    files, payload = model_files(tmp_path)
    progress = []
    md.download_all(files, get=lambda url, h, t: FakeResp(payload), on_progress=lambda d, t, l: progress.append(d))
    assert files[0].dest.read_bytes() == payload and md.is_present(files[0]) and progress[-1] == len(payload)
    assert md.missing(files) == []


def test_checksum_failure_retries_once_then_stops_without_a_bad_file(tmp_path):
    from ark import model_download as md
    files, payload = model_files(tmp_path)
    calls = []

    def get(url, headers, timeout):
        calls.append(headers)
        return FakeResp(b"X" * len(payload))  # right size, wrong bytes

    with pytest.raises(md.ChecksumError):
        md.download_all(files, get=get)
    assert len(calls) == 2 and not files[0].dest.exists() and not files[0].part.exists()


def test_interrupted_download_resumes_with_range(tmp_path):
    from ark import model_download as md
    files, payload = model_files(tmp_path)
    calls = []

    def get(url, headers, timeout):
        calls.append(dict(headers))
        if len(calls) == 1:
            return FakeResp(payload, fail_after=8)  # drops after 8 bytes
        start = int(headers["Range"].split("=")[1].rstrip("-"))
        return FakeResp(payload[start:], status=206)

    md.download_all(files, get=get)
    assert "Range" not in calls[0] and calls[1]["Range"] == "bytes=8-"
    assert files[0].dest.read_bytes() == payload


def test_resume_across_restarts_and_server_ignoring_range(tmp_path):
    from ark import model_download as md
    files, payload = model_files(tmp_path)
    files[0].part.parent.mkdir(parents=True)
    files[0].part.write_bytes(payload[:5])  # left over from a previous run
    md.download_all(files, get=lambda url, h, t: FakeResp(payload, status=200))  # ignores Range: full body
    assert files[0].dest.read_bytes() == payload


def test_offline_gives_a_clear_error_and_keeps_partial_data(tmp_path):
    from ark import model_download as md
    files, payload = model_files(tmp_path)

    def get(url, headers, timeout):
        raise ConnectionError("no route to host")

    with pytest.raises(md.OfflineError) as err:
        md.download_all(files, get=get)
    assert "no internet connection" in str(err.value) and "start ARK again" in str(err.value)
    assert not files[0].dest.exists()


def test_manifest_is_pinned_and_checksummed():
    from ark import model_download as md
    m = md.load_manifest()
    assert {f["group"] for f in m["files"]} == set(m["groups"])
    for f in m["files"]:
        assert len(f["sha256"]) == 64 and f["size"] > 0
        assert f["url"].startswith("https://")
        assert "/resolve/main/" not in f["url"]  # pinned revision, not a moving branch
    env = md.model_env(Path("C:/ARK/models"))
    assert env["HF_HUB_OFFLINE"] == "1" and env["ARK_STT_MODEL"].endswith("whisper-base.en")


def test_installed_launcher_stops_if_models_cannot_be_prepared(monkeypatch, tmp_path):
    from ark import launcher
    monkeypatch.setenv("ARK_MODELS_DIR", str(tmp_path))
    monkeypatch.setenv("ARK_STT_MODEL", "restored-after-test")  # prepare_models writes os.environ directly
    import ark.model_setup_ui as ui
    monkeypatch.setattr(ui, "ensure_models", lambda root: None)
    assert launcher.prepare_models() is False
    monkeypatch.setattr(ui, "ensure_models", lambda root: {"ARK_STT_MODEL": str(tmp_path / "w")})
    assert launcher.prepare_models() is True and os.environ["ARK_STT_MODEL"] == str(tmp_path / "w")


# ═══ 3/4. key storage, settings, diagnostics ════════════════════════════
class FakeKeyring:
    def __init__(self):
        self.store = {}

    def set_password(self, service, name, value):
        self.store[(service, name)] = value

    def get_password(self, service, name):
        return self.store.get((service, name))

    def delete_password(self, service, name):
        self.store.pop((service, name), None)


@pytest.fixture
def sandbox(tmp_path, monkeypatch):
    """A fake home + working dir so nothing touches the real user's files."""
    home = tmp_path / "home"
    work = tmp_path / "work"
    (work / "config").mkdir(parents=True)
    home.mkdir()
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("ARK_SETTINGS_FILE", str(home / ".ark" / "settings.json"))
    monkeypatch.setenv("ARK_ASSISTANT_CONFIG", str(home / ".ark" / "assistant.json"))
    for name in ("GROQ_API_KEY", "ARK_MODEL_PROVIDER", "ARK_ASSISTANT_HOTKEY", "ARK_TTS_ENGINE", "ARK_WAKEWORD_ENABLED"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.chdir(work)
    kr = FakeKeyring()
    monkeypatch.setitem(sys.modules, "keyring", kr)
    return {"home": home, "work": work, "keyring": kr, "root": tmp_path}


def all_text_under(path: Path) -> str:
    out = []
    for f in path.rglob("*"):
        if f.is_file():
            out.append(f.read_bytes().decode("utf-8", errors="replace"))
    return "\n".join(out)


def test_groq_key_goes_only_to_the_credential_store(sandbox):
    from app import credentials
    credentials.set_groq_key(GROQ_KEY)
    assert sandbox["keyring"].store[("ARK", "groq_api_key")] == GROQ_KEY
    assert GROQ_KEY not in all_text_under(sandbox["root"])  # no file anywhere has it
    os.environ.pop("GROQ_API_KEY")
    assert credentials.load_into_env() is True and os.environ["GROQ_API_KEY"] == GROQ_KEY
    credentials.delete_groq_key()
    assert not credentials.has_groq_key()


def test_bad_keys_are_rejected(sandbox):
    from app import credentials
    for bad in ("", "sk-not-groq", "gsk_short", "gsk_" + "a" * 30 + " spaces"):
        with pytest.raises(credentials.CredentialError):
            credentials.set_groq_key(bad)


@pytest.fixture
def settings_client(sandbox):
    from api.settings_api import router
    app = FastAPI()
    app.include_router(router)
    return TestClient(app)


H = {"X-ARK-Settings": "1"}


def test_settings_api_never_echoes_or_files_the_key(settings_client, sandbox):
    r = settings_client.post("/api/v1/settings/llm-key", json={"key": GROQ_KEY}, headers=H)
    assert r.status_code == 200 and GROQ_KEY not in r.text
    body = settings_client.get("/api/v1/settings/app").json()
    assert body["llm"]["groq_key_set"] is True and GROQ_KEY not in json.dumps(body)
    assert settings_client.put("/api/v1/settings/app", json={"llm": {"groq_key": GROQ_KEY}}, headers=H).status_code == 400
    assert GROQ_KEY not in all_text_under(sandbox["root"])


def test_writes_need_the_settings_header(settings_client):
    assert settings_client.put("/api/v1/settings/app", json={"first_run_complete": True}).status_code == 400
    assert settings_client.post("/api/v1/settings/llm-key", json={"key": GROQ_KEY}).status_code == 400


def test_settings_round_trip(settings_client, sandbox, monkeypatch):
    folder = sandbox["root"] / "Docs"
    folder.mkdir()
    # path_safety treats any C:\Users\<name> that isn't the CURRENT profile as
    # another user's (blocked). The sandbox fakes USERPROFILE, so restore the
    # real one for the folder check; settings files still go to the sandbox.
    monkeypatch.setenv("USERPROFILE", REAL_HOME)
    r = settings_client.put("/api/v1/settings/app", headers=H, json={
        "assistant": {"hotkey": "Ctrl+Alt+A", "wake_word_enabled": False, "tts_voice": "Zira", "tts_rate": 1.3},
        "watched_folders": [{"path": str(folder), "label": "Docs"}],
        "llm": {"provider": "ollama", "ollama_model": "llama3.1:8b"},
        "first_run_complete": True,
    })
    assert r.status_code == 200, r.text
    again = settings_client.get("/api/v1/settings/app").json()
    assert again["assistant"]["hotkey"] == "ctrl+alt+a" and again["assistant"]["wake_word_enabled"] is False
    assert again["assistant"]["tts_voice"] == "Zira" and again["assistant"]["tts_rate"] == 1.3
    assert again["watched_folders"] == [{"path": str(folder), "label": "Docs"}]
    assert again["llm"]["provider"] == "ollama" and again["first_run_complete"] is True
    assert os.environ["ARK_MODEL_PROVIDER"] == "ollama"
    # the running assistant reads the same file
    from ark.assistant.config import load_config
    assert load_config().hotkey == "ctrl+alt+a"


@pytest.mark.parametrize("change,message", [
    ({"assistant": {"hotkey": "banana"}}, "hotkey"),
    ({"assistant": {"tts_engine": "kokoro"}}, "tts_engine"),
    ({"assistant": {"wake_threshold": 2}}, "wake_threshold"),
    ({"watched_folders": [{"path": "C:/definitely/not/here"}]}, "Folder not found"),
    ({"llm": {"ollama_base_url": "http://evil.example:11434"}}, "this computer"),
    ({"known_apps": [{"id": "shell", "paths": ["C:/Windows/System32/cmd.exe"]}]}, "can't be a known app"),
    ({"nonsense": 1}, "Unknown"),
])
def test_invalid_settings_are_rejected_and_nothing_changes(settings_client, change, message):
    before = settings_client.get("/api/v1/settings/app").json()
    r = settings_client.put("/api/v1/settings/app", headers=H, json=change)
    assert r.status_code == 400 and message.lower() in r.json()["detail"].lower()
    assert settings_client.get("/api/v1/settings/app").json() == before


def test_protected_folders_cannot_be_watched(settings_client):
    r = settings_client.put("/api/v1/settings/app", headers=H,
                            json={"watched_folders": [{"path": os.environ.get("WINDIR", "C:/Windows")}]})
    assert r.status_code == 400


def test_policy_is_read_only(settings_client):
    body = settings_client.get("/api/v1/settings/policy").json()
    assert body["editable"] is False
    rows = {r["tool"]: r for r in body["tools"]}
    assert rows["delete_sandbox_file"]["decision"] == "deny"
    for method in ("put", "post", "delete"):
        assert getattr(settings_client, method)("/api/v1/settings/policy", headers=H).status_code == 405


def test_diagnostics_have_no_transcripts_keys_or_file_contents(sandbox, monkeypatch):
    from app import diagnostics
    work = sandbox["work"]
    (work / "logs").mkdir()
    os.environ["GROQ_API_KEY"] = GROQ_KEY
    (work / "logs" / "assistant.jsonl").write_text(json.dumps({
        "event": "turn", "transcript": "read my secret diary", "status": "completed", "total_ms": 900,
        "error": "ValueError: details from my diary"}) + "\n", encoding="utf-8")
    (work / "logs" / "ark.log").write_text(
        "2026 INFO [startup] tray shown +6.2 s\n"
        f"2026 ERROR model gateway failed with key {GROQ_KEY} for me@example.com\n"
        "2026 INFO [agent_runtime] Fast path: no confident extraction (goal='read my secret diary')\n", encoding="utf-8")
    (work / "logs" / "backend.log").write_text("Created task 't1' for goal: read my secret diary\n", encoding="utf-8")
    secret_doc = work / "secret.txt"
    secret_doc.write_text("TOP SECRET DOCUMENT CONTENTS", encoding="utf-8")

    for include_logs in (False, True):
        data = diagnostics.build_diagnostics_zip(include_logs=include_logs, checks=[{"name": "mic", "status": "ok"}],
                                                 settings={"watched_folders": [{"path": str(work)}]})
        z = zipfile.ZipFile(io.BytesIO(data))
        text = "\n".join(z.read(n).decode("utf-8") for n in z.namelist())
        assert GROQ_KEY not in text and "secret diary" not in text and "diary" not in text
        assert "TOP SECRET DOCUMENT CONTENTS" not in text and "me@example.com" not in text
        assert ("logs/ark.log" in z.namelist()) is include_logs
        assert "[startup] tray shown" in z.read("startup.txt").decode()
        turns = [json.loads(l) for l in z.read("turns.jsonl").decode().splitlines()]
        assert turns == [{"event": "turn", "status": "completed", "total_ms": 900, "error": "ValueError"}]


def test_clear_all_data_removes_user_data_and_keys_but_not_app(sandbox):
    from app import credentials, diagnostics
    home, work = sandbox["home"], sandbox["work"]
    (home / ".ark").mkdir(exist_ok=True)
    for name in ("settings.json", "assistant.json", "assistant.lock"):
        (home / ".ark" / name).write_text("{}", encoding="utf-8")
    for d in ("vector_store", "data", "uploads", "logs"):
        (work / d).mkdir()
        (work / d / "x.json").write_text("{}", encoding="utf-8")
    (work / "config" / "watched_dirs.json").write_text(json.dumps({"watched_directories": [{"path": "C:/x"}]}), encoding="utf-8")
    (work / "ark").mkdir()
    (work / "ark" / "code.py").write_text("print()", encoding="utf-8")
    credentials.set_groq_key(GROQ_KEY)

    cleared = diagnostics.clear_all_data()
    assert not (home / ".ark" / "settings.json").exists() and (home / ".ark" / "assistant.lock").exists()
    for d in ("vector_store", "data", "uploads"):
        assert not (work / d).exists()
    assert json.loads((work / "config" / "watched_dirs.json").read_text())["watched_directories"] == []
    assert not credentials.has_groq_key() and (work / "ark" / "code.py").exists()
    assert "Groq key (Credential Manager)" in cleared


def test_clear_data_needs_explicit_confirmation(settings_client):
    assert settings_client.post("/api/v1/settings/clear-data", headers=H, json={}).status_code == 400


def test_wake_events_expose_only_time_and_score(settings_client, sandbox):
    (sandbox["work"] / "logs").mkdir()
    (sandbox["work"] / "logs" / "assistant.jsonl").write_text(
        json.dumps({"event": "wake", "timestamp": "2026-12-17T10:00:00+0530", "score": 0.91}) + "\n"
        + json.dumps({"event": "turn", "transcript": "hello"}) + "\n", encoding="utf-8")
    events = settings_client.get("/api/v1/settings/wake-events?since=0").json()["events"]
    assert len(events) == 1 and set(events[0]) == {"time", "score"} and events[0]["score"] == 0.91


# ═══ live settings in the running assistant ═════════════════════════════
def test_running_assistant_applies_changed_settings(tmp_path):
    from ark.assistant.config import AssistantConfig
    from ark.assistant.live_config import ConfigReloader
    path = tmp_path / "assistant.json"
    path.write_text("{}", encoding="utf-8")
    new = AssistantConfig(hotkey="ctrl+alt+a", wake_word_enabled=False, tts_rate=1.4)
    applied = []
    r = ConfigReloader(path, AssistantConfig(), lambda old, n, fields: applied.append(fields), load=lambda p: new)
    assert r.check_once() == set()  # unchanged file: nothing to do
    os.utime(path, (path.stat().st_atime, path.stat().st_mtime + 5))
    assert r.check_once() == {"hotkey", "wake_word_enabled", "tts_rate"} and r.current is new


def test_invalid_settings_file_keeps_the_running_config(tmp_path):
    from ark.assistant.config import AssistantConfig
    from ark.assistant.live_config import ConfigReloader
    path = tmp_path / "assistant.json"
    path.write_text("{}", encoding="utf-8")
    current = AssistantConfig()

    def bad(p):
        raise ValueError("broken")

    r = ConfigReloader(path, current, lambda *a: pytest.fail("must not apply"), load=bad)
    os.utime(path, (path.stat().st_atime, path.stat().st_mtime + 5))
    assert r.check_once() == set() and r.current is current


def test_tray_settings_opens_the_window_page():
    from ark.assistant import live_config
    calls = []
    import ark.install_layout as layout
    orig = layout.window_exe
    try:
        layout.window_exe = lambda app_dir=layout.APP_DIR: Path("C:/ARK/window/electron.exe")
        assert live_config.open_window("settings", popen=lambda args, **kw: calls.append(args)) is True
    finally:
        layout.window_exe = orig
    assert calls[0][0].endswith("electron.exe") and calls[0][-1] == "--open=settings"


# ═══ safety: none of this is reachable from the agent path ══════════════
NEW_SETTINGS_MODULES = {"app.app_settings", "app.credentials", "app.diagnostics", "api.settings_api"}
AGENT_PATH = ["app/agent_runtime.py", "app/execution_boundary.py", "app/permission_engine.py", "app/approval_manager.py",
              "app/tool_registry.py", "app/local_agent.py", "app/agent_communication.py", "app/model_gateway.py",
              "app/local_intents.py", "app/fast_path_extractors.py"]


@pytest.mark.parametrize("rel", AGENT_PATH)
def test_agent_path_never_imports_settings_or_credentials(rel):
    tree = ast.parse((REPO / rel).read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        names = []
        if isinstance(node, ast.Import):
            names = [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom) and node.module:
            names = [node.module] + [f"{node.module}.{a.name}" for a in node.names]
        assert not set(names) & NEW_SETTINGS_MODULES, f"{rel} imports {set(names) & NEW_SETTINGS_MODULES}"


def test_no_tool_can_write_settings_or_keys(monkeypatch):
    from app.tool_registry import ToolRegistry, register_default_tools
    for flag in ("ARK_ALLOW_GOOGLE", "ARK_ALLOW_SCREEN_READ", "ARK_ALLOW_DESKTOP_INPUT", "ARK_ALLOW_BROWSER",
                 "ARK_ALLOW_FULL_DISK_ACCESS", "ARK_ALLOW_CLIPBOARD_READ", "ARK_ALLOW_CLIPBOARD_WRITE"):
        monkeypatch.setenv(flag, "1")  # even with every opt-in tool registered
    reg = ToolRegistry()
    register_default_tools(reg)
    for name in reg.list_tool_names():
        lowered = name.lower()
        assert not any(w in lowered for w in ("setting", "credential", "keyring", "diagnostic", "clear_data"))


def test_settings_routes_are_not_on_the_agent_router():
    from app.agent_communication import create_agent_api_router
    from app.local_agent import LocalAgentHost
    from app.agent_runtime import AgentRuntime
    from app.execution_boundary import ExecutionBoundary
    from app.permission_engine import PermissionEngine, PermissionPolicy
    from app.tool_registry import ToolRegistry
    reg = ToolRegistry()
    router = create_agent_api_router(LocalAgentHost(AgentRuntime(ExecutionBoundary(reg, PermissionEngine(PermissionPolicy.default())), reg)))
    assert not [r.path for r in router.routes if "settings" in r.path or "llm-key" in r.path]


def test_settings_router_is_mounted_behind_the_loopback_guard():
    src = (REPO / "api" / "main.py").read_text(encoding="utf-8")
    assert "app.include_router(_settings_router, dependencies=[Depends(verify_local_settings_access)])" in src
