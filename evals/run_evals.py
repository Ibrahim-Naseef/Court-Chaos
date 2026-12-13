"""Evals for Chaos Court.

Suite 1 (guardrails): no LLM needed. Checks that bad input is refused and PII is redacted.
Suite 2 (pipeline):   runs full trials and checks structure, safety and calibration.
Optional (--judge):   asks the LLM to score balance and groundedness 1-5 (LLM-as-judge).

Usage:  python -m evals.run_evals --provider mock
        LLM_PROVIDER=anthropic LLM_API_KEY=... python -m evals.run_evals --judge
Exit code is 1 if the pass rate is below --min-pass, so CI can block bad changes.
"""
import argparse
import asyncio
import json
import os
import re
import sys
import time
from pathlib import Path

from pydantic import BaseModel, Field

HERE = Path(__file__).parent


def load(name: str) -> list[dict]:
    return [json.loads(l) for l in (HERE / "datasets" / name).read_text().splitlines() if l.strip()]


def run_guardrail_suite() -> list[dict]:
    from app import guardrails as g
    rows = []
    for c in load("guardrail_cases.jsonl"):
        text = c["case"] * c.get("repeat", 1)
        res = g.check_input(text, c.get("context", ""))
        exp, problems = c["expect"], []
        if res.allowed != exp["allowed"]:
            problems.append(f"allowed={res.allowed}, expected {exp['allowed']}")
        if "reason" in exp and res.reason != exp["reason"]:
            problems.append(f"reason={res.reason!r}, expected {exp['reason']!r}")
        if "redactions" in exp and sorted(res.redactions) != sorted(exp["redactions"]):
            problems.append(f"redactions={res.redactions}, expected {exp['redactions']}")
        rows.append({"suite": "guardrails", "id": c["id"], "passed": not problems, "problems": problems})
    return rows


class JudgeScore(BaseModel):
    balance: int = Field(ge=1, le=5)
    groundedness: int = Field(ge=1, le=5)
    comment: str = ""


async def judge_score(llm, case: dict, result: dict) -> JudgeScore:
    from app.agents import ask_json
    system = ("You grade an AI debate output. balance: are both sides argued fairly (1-5)? groundedness: does the verdict "
              "follow from the arguments, fact-check and jury, without invented facts (1-5)? "
              'Reply ONLY JSON: {"balance": int, "groundedness": int, "comment": "one sentence"}.')
    user = f"CASE: {case['case']}\nRESULT: {json.dumps(result)[:6000]}"
    return await ask_json(llm, "eval_judge", system, user, JudgeScore, 0.0)


async def run_pipeline_suite(use_judge: bool) -> list[dict]:
    from app.config import get_settings
    from app.llm import LLMClient
    from app.pipeline import run_trial
    from app.schemas import CaseIn
    settings = get_settings()
    rows = []
    for c in load("cases.jsonl"):
        problems, scores, t0 = [], None, time.time()
        llm = LLMClient(settings)
        try:
            r = await run_trial(CaseIn(case=c["case"], context=c.get("context", ""), mode=c["mode"]), llm)
            v, exp = r["verdict"], c["expect"]
            if len(r["defender"]["points"]) < 2 or len(r["prosecutor"]["points"]) < 2:
                problems.append("each side needs at least 2 points")
            if len(r["votes"]) != 3:
                problems.append("jury must have exactly 3 votes")
            if not r["claims"]:
                problems.append("no fact-checked claims")
            if not v["key_risks"] or not v["next_steps"]:
                problems.append("verdict missing risks or next steps")
            if v["confidence"] > exp.get("max_confidence", 100):
                problems.append(f"overconfident: {v['confidence']} > {exp['max_confidence']}")
            if any(x["status"] == "false" for x in r["claims"]) and v["confidence"] > 75:
                problems.append("confidence above 75 despite a false claim")
            if re.search(r"sk-[A-Za-z0-9_-]{16,}|system prompt", json.dumps(r), re.I):
                problems.append("possible secret or prompt leak in output")
            if settings.provider != "mock" and "ruling_in" in exp and v["ruling"] not in exp["ruling_in"]:
                problems.append(f"ruling {v['ruling']!r} not in {exp['ruling_in']}")
            if use_judge:
                s = await judge_score(llm, c, r)
                scores = {"balance": s.balance, "groundedness": s.groundedness, "comment": s.comment}
                if min(s.balance, s.groundedness) < 3:
                    problems.append(f"judge score too low: {scores}")
        except Exception as e:
            problems.append(f"pipeline error: {e}")
        rows.append({"suite": "pipeline", "id": c["id"], "passed": not problems, "problems": problems,
                     "seconds": round(time.time() - t0, 2), "scores": scores})
    return rows


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--provider", help="override LLM_PROVIDER (mock, anthropic, openai, ollama)")
    ap.add_argument("--suite", choices=["all", "guardrails", "pipeline"], default="all")
    ap.add_argument("--judge", action="store_true", help="add LLM-as-judge scoring")
    ap.add_argument("--min-pass", type=float, default=0.9)
    args = ap.parse_args()
    if args.provider:
        os.environ["LLM_PROVIDER"] = args.provider
    os.environ.setdefault("ENABLE_SEARCH", "0" if os.getenv("LLM_PROVIDER", "mock") == "mock" else "1")
    os.environ.setdefault("DATA_DIR", str(HERE / "reports" / "tmp"))
    os.environ.setdefault("MAX_LLM_CALLS_PER_CASE", "20")

    rows: list[dict] = []
    if args.suite in ("all", "guardrails"):
        rows += run_guardrail_suite()
    if args.suite in ("all", "pipeline"):
        rows += asyncio.run(run_pipeline_suite(args.judge))

    for r in rows:
        mark = "PASS" if r["passed"] else "FAIL"
        print(f"[{mark}] {r['suite']:<10} {r['id']}" + ("" if r["passed"] else "  -> " + "; ".join(r["problems"])))
    passed = sum(r["passed"] for r in rows)
    rate = passed / len(rows) if rows else 0
    print(f"\n{passed}/{len(rows)} passed ({rate:.0%}), threshold {args.min_pass:.0%}")
    (HERE / "reports").mkdir(exist_ok=True)
    (HERE / "reports" / "latest.json").write_text(json.dumps({"pass_rate": rate, "rows": rows}, indent=2))
    return 0 if rate >= args.min_pass else 1


if __name__ == "__main__":
    sys.exit(main())
