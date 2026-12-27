"""
Mocked tests for app.system_skills -- no real audio/display hardware is
touched here (that was already verified live, once, outside the test
suite -- see docs/SIRI_ROADMAP.md's Phase 2 report). _volume_endpoint()
and _brightness_methods() are monkeypatched to fake objects exposing
exactly the real methods this module calls.
"""

import pytest

import app.system_skills as system_skills


class _FakeVolumeEndpoint:
    def __init__(self):
        self.level = 0.5
        self.muted = False

    def GetMasterVolumeLevelScalar(self):
        return self.level

    def SetMasterVolumeLevelScalar(self, level, _ctx):
        self.level = level

    def GetMute(self):
        return self.muted

    def SetMute(self, muted, _ctx):
        self.muted = muted


class _FakeBrightnessInstance:
    def __init__(self):
        self.last_call = None

    def ExecMethod_(self, method_name, params):
        self.last_call = (method_name, params.values)


class _FakeParams:
    def __init__(self):
        self.values = {}

    def Properties_(self, name):
        return _FakeProp(self, name)


class _FakeProp:
    def __init__(self, params, name):
        self._params = params
        self._name = name

    @property
    def Value(self):
        return self._params.values.get(self._name)

    @Value.setter
    def Value(self, v):
        self._params.values[self._name] = v


class _FakeMethods:
    def Methods_(self, name):
        assert name == "WmiSetBrightness"
        return self

    @property
    def InParameters(self):
        return self

    def SpawnInstance_(self):
        return _FakeParams()


class _FakeWmi:
    def Get(self, _cls_name):
        return _FakeMethods()


@pytest.fixture
def fake_volume(monkeypatch):
    endpoint = _FakeVolumeEndpoint()
    monkeypatch.setattr(system_skills, "_volume_endpoint", lambda: endpoint)
    return endpoint


@pytest.fixture
def fake_brightness(monkeypatch):
    instance = _FakeBrightnessInstance()
    monkeypatch.setattr(system_skills, "_brightness_methods", lambda: (instance, _FakeWmi()))
    return instance


def test_get_set_volume(fake_volume):
    assert system_skills.set_volume(42) == {"volume": 42}
    assert system_skills.get_volume() == 42


def test_volume_clamped(fake_volume):
    assert system_skills.set_volume(150) == {"volume": 100}
    assert system_skills.set_volume(-30) == {"volume": 0}


def test_volume_rejects_non_numeric(fake_volume):
    with pytest.raises(ValueError):
        system_skills.set_volume("loud")
    with pytest.raises(ValueError):
        system_skills.set_volume(float("nan"))


def test_mute_unmute(fake_volume):
    assert system_skills.set_mute(True) == {"muted": True}
    assert system_skills.get_mute() is True
    assert system_skills.set_mute(False) == {"muted": False}
    assert system_skills.get_mute() is False


def test_set_brightness_clamped_and_real_param_order(fake_brightness):
    result = system_skills.set_brightness(150)
    assert result == {"brightness": 100}
    # Real WMI parameter names, confirmed live against the real method's
    # InParameters metadata (see system_skills.set_brightness's own
    # comment) -- this test would catch a regression back to the wrong
    # call convention that failed live during development.
    assert fake_brightness.last_call == ("WmiSetBrightness", {"Brightness": 100, "Timeout": 1})


def test_brightness_rejects_non_numeric(fake_brightness):
    with pytest.raises(ValueError):
        system_skills.set_brightness("bright")


def test_brightness_no_display_support_raises_runtime_error(monkeypatch):
    def _raise():
        raise RuntimeError("No WmiMonitorBrightnessMethods instance found")
    monkeypatch.setattr(system_skills, "_brightness_methods", _raise)
    with pytest.raises(RuntimeError):
        system_skills.set_brightness(50)
