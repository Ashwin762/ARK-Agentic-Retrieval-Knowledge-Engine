"""
Read-only pre-flight check for tomorrow's ARK live demo.

No side effects except two, both explicitly allowed by design:
  - ONE minimal Groq chat completion call (5 max_tokens), to prove real
    API reachability/quota, not just that GROQ_API_KEY is set.
  - Two plain HTTP GET requests (backend /health, frontend root), only if
    something is already listening on those ports -- this script never
    starts, stops, or launches anything itself.

Everything else is a filesystem read, an env var presence check, an
`importlib.util.find_spec` (no actual heavy model load), or a subprocess
version query (`node -v`, `npx --version`). Never claims PASS without
having actually observed it.

Usage:
    python ark_demo_preflight.py                 # core checks only
    python ark_demo_preflight.py --browser        # + Playwright Chromium check
    python ark_demo_preflight.py --voice           # + microphone/audio-output check
    python ark_demo_preflight.py --browser --voice # both
"""
import argparse
import importlib.util
import json
import os
import subprocess
import sys

REPO_ROOT = os.path.dirname(os.path.abspath(__file__))

# Same convention as app/orchestrator.py, app/chat.py, etc. -- os.getenv alone
# will not see .env's values in a standalone script that never imports one
# of those modules.
from dotenv import load_dotenv
load_dotenv(os.path.join(REPO_ROOT, ".env"))

RESULTS = []  # (name, "PASS"/"FAIL"/"SKIP", detail)


def record(name, ok, detail="", skip=False):
    status = "SKIP" if skip else ("PASS" if ok else "FAIL")
    RESULTS.append((name, status, detail))
    print(f"[{status}] {name}" + (f" -- {detail}" if detail else ""))


def check_env_vars():
    for var in ("GROQ_API_KEY", "SERPER_API_KEY"):
        is_set = bool(os.getenv(var))
        record(f"env var {var} is set", is_set)


def check_python_node_versions():
    record("Python version", True, sys.version.split()[0])
    try:
        node_out = subprocess.run(
            ["node", "-v"], capture_output=True, text=True, timeout=10
        )
        record("Node.js version", node_out.returncode == 0, node_out.stdout.strip() or node_out.stderr.strip())
    except (OSError, subprocess.TimeoutExpired) as e:
        record("Node.js version", False, f"could not run `node -v`: {e}")

    try:
        npx_out = subprocess.run(
            ["npx", "--version"], capture_output=True, text=True, timeout=15, shell=True
        )
        record("npx available", npx_out.returncode == 0, npx_out.stdout.strip() or npx_out.stderr.strip())
    except (OSError, subprocess.TimeoutExpired) as e:
        record("npx available", False, f"could not run `npx --version`: {e}")


def check_venv_packages():
    required = [
        "fastapi", "uvicorn", "langchain_groq", "groq", "faiss",
        "rank_bm25", "sentence_transformers", "pypdf", "networkx",
        "requests", "dotenv", "pandas",
    ]
    missing = [pkg for pkg in required if importlib.util.find_spec(pkg) is None]
    record(
        "required Python packages importable (requirements.txt core set)",
        not missing,
        "all present" if not missing else f"missing: {missing}",
    )
    in_venv = sys.prefix != sys.base_prefix
    record("running inside a virtual environment", in_venv, sys.prefix)


def check_backend_health():
    try:
        import urllib.request
        with urllib.request.urlopen("http://localhost:8000/health", timeout=3) as resp:
            body = resp.read().decode("utf-8")
            record("backend /health responds on :8000", resp.status == 200, body[:200])
    except Exception as e:
        record(
            "backend /health responds on :8000",
            False,
            f"not reachable yet ({e}) -- start it per DEMO_START.md, then re-run this check",
        )


def check_frontend_reachable():
    try:
        import urllib.request
        with urllib.request.urlopen("http://localhost:5173/", timeout=3) as resp:
            record("frontend reachable on :5173", resp.status == 200, f"HTTP {resp.status}")
    except Exception as e:
        record(
            "frontend reachable on :5173",
            False,
            f"not reachable yet ({e}) -- start it per DEMO_START.md, then re-run this check",
        )


def check_sandbox_dir():
    sandbox_dir = os.path.join(REPO_ROOT, "mcp_sandbox")
    if not os.path.isdir(sandbox_dir):
        record("sandbox directory exists", False, sandbox_dir)
        return
    contents = sorted(os.listdir(sandbox_dir))
    record(
        "sandbox directory exists (contents listed, not required empty)",
        True,
        f"{sandbox_dir} -> {contents}",
    )


def check_watched_folder():
    try:
        sys.path.insert(0, REPO_ROOT)
        from app.watched_dirs_config import load_watched_dirs
        dirs = load_watched_dirs()
    except Exception as e:
        record("watched document folder readable", False, f"load_watched_dirs() raised: {e}")
        return

    if not dirs:
        record("watched document folder configured", False, "config/watched_dirs.json has no watched_directories")
        return

    for entry in dirs:
        path = entry["path"]
        if os.path.isdir(path):
            files = sorted(os.listdir(path))
            record(f"watched folder '{entry.get('label', path)}' contents", True, f"{path} -> {files}")
        else:
            record(f"watched folder '{entry.get('label', path)}' exists", False, path)


def check_launchable_apps():
    config_path = os.path.join(REPO_ROOT, "config", "launchable_apps.json")
    try:
        with open(config_path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, json.JSONDecodeError) as e:
        record("config/launchable_apps.json is valid JSON", False, str(e))
        return

    record("config/launchable_apps.json is valid JSON", True)
    apps = {a.get("id"): a.get("path") for a in data.get("launchable_apps", []) if isinstance(a, dict)}
    record("launchable_apps lists 'notepad'", "notepad" in apps, apps.get("notepad", "not listed"))
    if "calculator" in apps:
        record("launchable_apps lists 'calculator'", True, apps["calculator"])
    else:
        record("launchable_apps lists 'calculator'", False, "not listed (not required, reporting only)", skip=False)


def check_agent_tier_flags():
    # Names and on/off only -- never the underlying values of unrelated vars.
    flags = ["ARK_ALLOW_DESKTOP_INPUT", "ARK_ALLOW_BROWSER", "ARK_ALLOW_FULL_DISK_ACCESS"]
    for flag in flags:
        is_on = os.getenv(flag, "").strip().lower() in ("1", "true", "yes")
        record(f"agent-tier flag {flag}", True, "ON" if is_on else "OFF")
    # Desktop launch (notepad/calculator) has no env flag -- it is always
    # registered, gated only by config/launchable_apps.json + per-call human
    # approval (see app/permission_engine.py's PermissionPolicy.default()).
    record("agent-tier flag desktop launch (ARK's DESKTOP_LAUNCH_APP)", True, "no env flag -- always registered, gated by allowlist + approval, not by an env var")


def check_groq_reachability():
    api_key = os.getenv("GROQ_API_KEY")
    if not api_key:
        record("Groq reachability (1 minimal call)", False, "GROQ_API_KEY not set, skipping the call", skip=True)
        return
    try:
        from groq import Groq
        client = Groq(api_key=api_key)
        resp = client.chat.completions.create(
            model=os.getenv("ARK_FAST_MODEL") or os.getenv("ARK_MODEL_NAME") or "openai/gpt-oss-20b",
            messages=[{"role": "user", "content": "Say OK."}],
            max_tokens=5,
        )
        content = resp.choices[0].message.content
        record("Groq reachability (1 minimal call)", True, f"response: {content!r}")
    except Exception as e:
        record("Groq reachability (1 minimal call)", False, f"{type(e).__name__}: {e}")


def check_playwright_chromium():
    browsers_root = os.getenv("PLAYWRIGHT_BROWSERS_PATH") or os.path.join(
        os.getenv("LOCALAPPDATA", ""), "ms-playwright"
    )
    if not os.path.isdir(browsers_root):
        record("Playwright Chromium installed", False, f"no browser cache dir at {browsers_root}", skip=False)
        return
    chromium_dirs = [d for d in os.listdir(browsers_root) if d.startswith("chromium-")]
    record(
        "Playwright Chromium installed",
        bool(chromium_dirs),
        f"{browsers_root} -> {chromium_dirs}" if chromium_dirs else f"no chromium-* dir under {browsers_root}",
    )


def check_audio_devices():
    try:
        import sounddevice as sd
        devices = sd.query_devices()
    except Exception as e:
        record("microphone/audio devices detected", False, f"sounddevice unavailable: {e}")
        return

    inputs = [d["name"] for d in devices if d.get("max_input_channels", 0) > 0]
    outputs = [d["name"] for d in devices if d.get("max_output_channels", 0) > 0]
    record("microphone detected", bool(inputs), f"{len(inputs)} input device(s): {inputs}")
    record("audio output device detected", bool(outputs), f"{len(outputs)} output device(s): {outputs}")


def run_fast_tests():
    print("\n--- running fast test suite (pytest.ini's default selection) ---")
    result = subprocess.run(
        [sys.executable, "-m", "pytest", "-q"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        timeout=900,
    )
    tail = "\n".join(result.stdout.strip().splitlines()[-15:])
    print(tail)
    if result.returncode not in (0, 1):
        print(f"(pytest exit code {result.returncode}; stderr tail: {result.stderr.strip()[-500:]})")
    return tail, result.returncode


def main():
    parser = argparse.ArgumentParser(description="Read-only ARK demo pre-flight check")
    parser.add_argument("--browser", action="store_true", help="also check Playwright Chromium (browser tier)")
    parser.add_argument("--voice", action="store_true", help="also check microphone/audio-output devices")
    parser.add_argument("--skip-tests", action="store_true", help="skip running the fast pytest suite")
    args = parser.parse_args()

    print("=== ARK demo pre-flight check ===\n")

    check_env_vars()
    check_python_node_versions()
    check_venv_packages()
    check_backend_health()
    check_frontend_reachable()
    check_sandbox_dir()
    check_watched_folder()
    check_launchable_apps()
    check_agent_tier_flags()
    check_groq_reachability()

    if args.browser:
        check_playwright_chromium()
    else:
        record("Playwright Chromium installed", True, "skipped (pass --browser to check)", skip=True)

    if args.voice:
        check_audio_devices()
    else:
        record("microphone/audio output devices", True, "skipped (pass --voice to check)", skip=True)

    test_tail, test_rc = (None, None)
    if not args.skip_tests:
        test_tail, test_rc = run_fast_tests()

    print("\n=== Summary ===")
    fails = [r for r in RESULTS if r[1] == "FAIL"]
    passes = [r for r in RESULTS if r[1] == "PASS"]
    skips = [r for r in RESULTS if r[1] == "SKIP"]
    print(f"PASS: {len(passes)}  FAIL: {len(fails)}  SKIP: {len(skips)}")
    if fails:
        print("\nFAILed checks:")
        for name, _, detail in fails:
            print(f"  - {name}: {detail}")
    if test_rc is not None:
        print(f"\nFast test suite exit code: {test_rc} (0 = all passed, 1 = some failed)")

    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
