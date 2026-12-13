"""run_trial() is pure (no DB, no HTTP) so the API, tests and evals all reuse it."""
import asyncio

from . import agents, guardrails as g
from .schemas import CaseIn

DISCLAIMER = "A thinking aid, not professional advice. Verify important facts yourself."


async def _gather_or_cancel(coros) -> list:
    """Like asyncio.gather, but if one fails the others are cancelled so they stop spending LLM calls."""
    tasks = [asyncio.ensure_future(c) for c in coros]
    try:
        return list(await asyncio.gather(*tasks))
    except BaseException:
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        raise


async def _jury_votes(llm, case_in, defence, prosecution, claims) -> list[dict]:
    def juror(i):
        return agents.juror_vote(llm, case_in, defence, prosecution, claims, i)

    n = len(agents.PERSONAS)
    if getattr(llm, "degraded", False):
        # A model already failed this trial: let one juror find a working model first instead of
        # having all three retry the broken one at the same time and burning the call budget.
        first = await juror(0)
        return [first, *await _gather_or_cancel([juror(i) for i in range(1, n)])]
    return await _gather_or_cancel([juror(i) for i in range(n)])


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
    votes = await _jury_votes(llm, case_in, defence, prosecution, claims)
    result["votes"] = votes

    await stage("judge")
    verdict = await agents.judge(llm, case_in, defence, prosecution, claims, votes)
    verdict, notes = g.check_output(verdict, result["votes"], result["claims"])
    result["verdict"] = verdict.model_dump()
    result["notes"] += notes

    result = g.scrub_result(result)
    result["model"] = llm.model_name
    result["llm_calls"] = llm.calls
    return result
