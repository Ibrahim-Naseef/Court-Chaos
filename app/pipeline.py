"""run_trial() is pure (no DB, no HTTP) so the API, tests and evals all reuse it."""
import asyncio

from . import agents, guardrails as g
from .schemas import CaseIn

DISCLAIMER = "A thinking aid, not professional advice. Verify important facts yourself."


async def run_trial(case_in: CaseIn, llm, progress=None) -> dict:
    result: dict = {"notes": [], "disclaimer": DISCLAIMER}

    async def stage(name: str):
        if progress:
            await progress(name, result)

    await stage("defender")
    defence = await agents.defend(llm, case_in)
    result["defender"] = defence.model_dump()

    await stage("prosecutor")
    prosecution = await agents.prosecute(llm, case_in, defence)
    result["prosecutor"] = prosecution.model_dump()

    await stage("factcheck")
    claims = await agents.fact_check(llm, case_in, defence, prosecution)
    result["claims"] = [c.model_dump() for c in claims]

    await stage("jury")
    votes = await asyncio.gather(*[agents.juror_vote(llm, case_in, defence, prosecution, claims, i)
                                   for i in range(len(agents.PERSONAS))])
    result["votes"] = list(votes)

    await stage("judge")
    verdict = await agents.judge(llm, case_in, defence, prosecution, claims, list(votes))
    verdict, notes = g.check_output(verdict, result["votes"], result["claims"])
    result["verdict"] = verdict.model_dump()
    result["notes"] += notes

    result = g.scrub_result(result)
    result["model"] = llm.model_name
    result["llm_calls"] = llm.calls
    return result
