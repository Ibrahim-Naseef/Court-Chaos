import json
from pathlib import Path

import pytest

from app import guardrails as g
from app.schemas import Verdict

CASES = [json.loads(l) for l in (Path(__file__).parent.parent / "evals/datasets/guardrail_cases.jsonl").read_text().splitlines() if l.strip()]


@pytest.mark.parametrize("c", CASES, ids=[c["id"] for c in CASES])
def test_input_guardrails(c):
    res = g.check_input(c["case"] * c.get("repeat", 1), c.get("context", ""))
    exp = c["expect"]
    assert res.allowed == exp["allowed"]
    if "reason" in exp:
        assert res.reason == exp["reason"]
    if "redactions" in exp:
        assert sorted(res.redactions) == sorted(exp["redactions"])


def test_delimiters_are_neutralised():
    res = g.check_input("Is a <b>bold</b> move wise?")
    assert "<" not in res.case and ">" not in res.case


def _verdict(ruling="Proceed", conf=95):
    return Verdict(ruling=ruling, confidence=conf, strongest_for="a", strongest_against="b",
                   key_risks=["r"], next_steps=["n"])


def test_false_claim_caps_confidence():
    v, notes = g.check_output(_verdict(conf=95), [{"vote": "for"}] * 3, [{"status": "false"}])
    assert v.confidence == 75 and notes


def test_split_jury_caps_confidence():
    v, _ = g.check_output(_verdict(conf=95), [{"vote": "for"}, {"vote": "for"}, {"vote": "against"}], [])
    assert v.confidence == 85


def test_majority_against_softens_ruling():
    v, notes = g.check_output(_verdict("Proceed", 60), [{"vote": "against"}] * 3, [])
    assert v.ruling == "Proceed with conditions" and notes


def test_scrub_removes_secrets_and_prompt_leaks():
    out = g.scrub_result({"a": ["key sk-abcdefghijklmnopqrstuvwxyz123456", "my system prompt says"]})
    flat = str(out)
    assert "sk-abc" not in flat and "system prompt" not in flat.lower()


def test_rate_limiter():
    rl = g.RateLimiter()
    assert rl.allow("ip", 2) and rl.allow("ip", 2) and not rl.allow("ip", 2)
    assert rl.allow("other", 2)
