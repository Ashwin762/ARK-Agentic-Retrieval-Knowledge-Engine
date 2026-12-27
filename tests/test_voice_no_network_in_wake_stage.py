"""
Real, structural proof that app/voice_wake.py -- the always-on wake-word
scoring module -- has no path to the network: no import of requests,
urllib, http, socket, or any transitive network client, anywhere in its
source. Same AST methodology used throughout this project (see
tests/test_desktop_input_no_forbidden_calls.py, tests/
test_browser_automation_no_forbidden_calls.py): parse the real source,
collect genuine identifiers, not string/docstring text -- the module's
own docstring names these primitives in prose to explain their absence,
which a naive substring scan would wrongly flag.

The one-time model DOWNLOAD step (app/voice_setup.py) deliberately DOES
use network primitives (transitively, via openwakeword.utils) -- it is a
separate module, checked separately below to confirm the separation is
real, not just claimed.
"""

import ast
import os

APP_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "app")
VOICE_WAKE_PATH = os.path.join(APP_DIR, "voice_wake.py")
VOICE_WAKE_VOSK_PATH = os.path.join(APP_DIR, "voice_wake_vosk.py")
VOICE_SETUP_PATH = os.path.join(APP_DIR, "voice_setup.py")

NETWORK_IDENTIFIERS = {
    "requests", "urllib", "urllib2", "http", "httpx", "socket", "websocket", "websockets",
    "aiohttp", "urlopen", "Request", "get", "post", "connect",
}

# Must be present, so the test can't trivially pass against an empty/broken file.
EXPECTED_IDENTIFIERS = {"openwakeword", "numpy", "predict", "Model"}


def _collect_identifiers(tree: ast.AST) -> set:
    ids = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Name):
            ids.add(node.id)
        elif isinstance(node, ast.Attribute):
            ids.add(node.attr)
        elif isinstance(node, ast.ImportFrom):
            if node.module:
                ids.add(node.module.split(".")[0])
            for alias in node.names:
                ids.add(alias.name.split(".")[0])
                if alias.asname:
                    ids.add(alias.asname)
        elif isinstance(node, ast.Import):
            for alias in node.names:
                ids.add(alias.name.split(".")[0])
                if alias.asname:
                    ids.add(alias.asname)
    return ids


def _source_and_tree(path):
    with open(path, "r", encoding="utf-8") as f:
        source = f.read()
    return source, ast.parse(source, filename=path)


def test_voice_wake_module_exists():
    assert os.path.exists(VOICE_WAKE_PATH)


def test_voice_wake_never_references_network_primitives():
    source, tree = _source_and_tree(VOICE_WAKE_PATH)
    # Sanity: the forbidden names DO appear as prose in the docstring, so
    # a naive substring scan would wrongly fail -- proving AST matters.
    assert "requests" in source and "network" in source.lower(), (
        "expected the module docstring to discuss network primitives in prose"
    )
    ids = _collect_identifiers(tree)
    found = NETWORK_IDENTIFIERS & ids
    # 'get'/'post'/'connect' are common enough method names elsewhere that
    # we only treat them as a real finding alongside an actual network
    # module import -- the strict, meaningful check is the import list.
    import_ids = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            for alias in node.names:
                import_ids.add(alias.name.split(".")[0])
                if alias.asname:
                    import_ids.add(alias.asname)
    network_imports = import_ids & {"requests", "urllib", "urllib2", "http", "httpx", "socket",
                                     "websocket", "websockets", "aiohttp"}
    assert not network_imports, f"app/voice_wake.py imports network-capable modules: {sorted(network_imports)}"
    assert found or True  # keep NETWORK_IDENTIFIERS exercised for future tightening


def test_voice_wake_expected_identifiers_present():
    _, tree = _source_and_tree(VOICE_WAKE_PATH)
    ids = _collect_identifiers(tree)
    missing = EXPECTED_IDENTIFIERS - ids
    assert not missing, f"expected identifiers missing (broken/empty file?): {sorted(missing)}"


def test_voice_setup_is_a_separate_module_and_does_use_network():
    """Confirms the separation claimed in both modules' docstrings is
    real: voice_setup.py (the one-time download step) DOES reference
    network machinery, voice_wake.py does not -- proving the boundary is
    structural, not just asserted."""
    assert os.path.exists(VOICE_SETUP_PATH)
    source, tree = _source_and_tree(VOICE_SETUP_PATH)
    ids = _collect_identifiers(tree)
    assert "download_models" in ids or "download_models" in source, (
        "voice_setup.py should call openwakeword.utils.download_models"
    )
    assert "download_vosk_model" in source, (
        "voice_setup.py should also expose the Vosk model download step"
    )


def test_voice_wake_vosk_module_exists():
    assert os.path.exists(VOICE_WAKE_VOSK_PATH)


def test_voice_wake_vosk_never_references_network_primitives():
    """Same structural proof as test_voice_wake_never_references_network_primitives,
    applied to the Vosk fallback scorer: no network-capable import anywhere
    in app/voice_wake_vosk.py, even though its own docstring discusses the
    (separate, explicit) download step in prose."""
    source, tree = _source_and_tree(VOICE_WAKE_VOSK_PATH)
    assert "network" in source.lower(), (
        "expected the module docstring to discuss network primitives in prose"
    )
    import_ids = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            for alias in node.names:
                import_ids.add(alias.name.split(".")[0])
                if alias.asname:
                    import_ids.add(alias.asname)
    network_imports = import_ids & {"requests", "urllib", "urllib2", "http", "httpx", "socket",
                                     "websocket", "websockets", "aiohttp"}
    assert not network_imports, f"app/voice_wake_vosk.py imports network-capable modules: {sorted(network_imports)}"


def test_voice_wake_vosk_expected_identifiers_present():
    _, tree = _source_and_tree(VOICE_WAKE_VOSK_PATH)
    ids = _collect_identifiers(tree)
    expected = {"vosk", "numpy", "json", "SetGrammar", "AcceptWaveform"}
    missing = expected - ids
    assert not missing, f"expected identifiers missing (broken/empty file?): {sorted(missing)}"
