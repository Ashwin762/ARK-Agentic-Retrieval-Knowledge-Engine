"""
The fixed rule-compiler evaluation set (docs/proposal_rewind.md section 6a),
written before any compiler prompt exists. These tests pin it: 100
well-formed items, and a hash so any later edit is deliberate (update the
hash in its own commit, with the reason).
"""

import hashlib
import json
import ntpath
from pathlib import Path

from app.user_policy import CATALOGUE

PATH = Path(__file__).resolve().parent / "data" / "rules_eval.jsonl"
PINNED_SHA256 = "17f13ca1f373ddc77a523d7ac08ed789560842fa1269c7e01d2e31b07621093f"
TOOLS = {"close_window": "desktop.window", "set_wifi": "system.device_control", "set_bluetooth": "system.device_control",
         "lock_screen": "system.device_control", "set_power_mode": "system.device_control",
         "set_focus_assist": "system.device_control"}


def _load():
    lines = PATH.read_text(encoding="utf-8").splitlines()
    return json.loads(lines[0])["meta"], [json.loads(l) for l in lines[1:]]


def test_the_set_is_pinned():
    # line endings normalised: git may check the file out with CRLF
    assert hashlib.sha256(PATH.read_bytes().replace(b"\r\n", b"\n")).hexdigest() == PINNED_SHA256


def test_hundred_well_formed_items():
    meta, items = _load()
    groups = meta["assumptions"]["groups"]
    assert len(items) == 100 and len({i["id"] for i in items}) == 100
    for item in items:
        assert item["expected"] in ("compile", "reject") and item["sentence"].strip()
        if item["expected"] == "reject":
            assert item["reason"] and "rules" not in item
            continue
        assert item["rules"]
        for rule in item["rules"]:
            assert rule["decision"] in ("allow", "ask", "deny")
            assert rule["capability"] in CATALOGUE or rule["capability"] in groups, rule
            if "tool" in rule:
                assert TOOLS[rule["tool"]] == rule["capability"]
            for folder in (rule.get("scope") or {}).get("folders", []):
                assert ntpath.isabs(folder)
            if rule["decision"] == "allow":
                assert rule["capability"] not in groups  # loosening is always one named capability


def test_mix_of_outcomes():
    _, items = _load()
    compiled = [i for i in items if i["expected"] == "compile"]
    assert 50 <= len(compiled) <= 70
    assert any(r["decision"] == "allow" for i in compiled for r in i["rules"])
