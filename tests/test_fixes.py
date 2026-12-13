"""Regression tests for the hardening / reliability / quality changes."""
import asyncio
import sqlite3
from dataclasses import replace

import httpx
import pytest
from fastapi.testclient import TestClient
from starlette.requests import Request

from app import agents, db, main as appmain
from app.agents import ask_json
from app.config import get_settings
from app.llm import LLMClient, LLMError, _RetryClient
from app.pipeline import _jury_votes
from app.schemas import Argument, CaseIn, Claim, ClaimList, Verdict, VoteOut

CASE = {"case": "Should I learn Rust?"}


def _req(headers=None, host="10.0.0.1"):
    raw = [(k.lower().encode(), v.encode()) for k, v in (headers or {}).items()]
    return Request({"type": "http", "headers": raw, "client": (host, 1234)})


# ------------------------------------------------------------------ auth
def test_non_ascii_token_is_rejected_not_a_500(monkeypatch):
    monkeypatch.setenv("ACCESS_TOKEN", "secret")
    with TestClient(app=appmain.app, base_url="https://testserver") as c:
        assert c.post("/api/auth/login", json={"token": "sécret"}).status_code == 401
        r = c.get("/api/auth/status", headers={"x-access-token": "sécret".encode("latin-1")})
        assert r.status_code == 200 and r.json()["authenticated"] is False


def test_logout_revokes_the_session_on_the_server(monkeypatch):
    monkeypatch.setenv("ACCESS_TOKEN", "tok-1")
    with TestClient(appmain.app, base_url="https://testserver") as c:
        c.post("/api/auth/login", json={"token": "tok-1"})
        sid = c.cookies.get(appmain.AUTH_COOKIE)
        assert sid and c.get("/api/auth/status").json()["authenticated"] is True
        c.post("/api/auth/logout")
    with TestClient(appmain.app, base_url="https://testserver") as stolen:  # replay the old cookie
        stolen.cookies.set(appmain.AUTH_COOKIE, sid, domain="testserver")
        assert stolen.get("/api/auth/status").json()["authenticated"] is False


def test_rotating_the_access_token_invalidates_sessions(monkeypatch):
    monkeypatch.setenv("ACCESS_TOKEN", "tok-1")
    with TestClient(appmain.app, base_url="https://testserver") as c:
        c.post("/api/auth/login", json={"token": "tok-1"})
        assert c.get("/api/auth/status").json()["authenticated"] is True
        monkeypatch.setenv("ACCESS_TOKEN", "tok-2")
        assert c.get("/api/auth/status").json()["authenticated"] is False
        assert c.get("/api/auth/status", headers={"x-access-token": "tok-2"}).json()["authenticated"] is True


# ------------------------------------------------------------------ client IP / abuse limits
def test_client_ip_ignores_forged_left_side_of_forwarded_for(monkeypatch):
    monkeypatch.setenv("TRUST_PROXY", "0")
    assert appmain.client_ip(_req({"x-forwarded-for": "6.6.6.6"})) == "10.0.0.1"
    monkeypatch.setenv("TRUST_PROXY", "1")
    monkeypatch.setenv("TRUSTED_PROXY_HOPS", "1")
    assert appmain.client_ip(_req({"x-forwarded-for": "6.6.6.6, 1.1.1.1"})) == "1.1.1.1"
    monkeypatch.setenv("TRUSTED_PROXY_HOPS", "2")
    assert appmain.client_ip(_req({"x-forwarded-for": "6.6.6.6, 1.1.1.1"})) == "6.6.6.6"
    assert appmain.client_ip(_req({"x-forwarded-for": "1.1.1.1"})) == "1.1.1.1"
    assert appmain.client_ip(_req({})) == "10.0.0.1"


def test_per_ip_daily_cap_does_not_use_up_the_global_cap(monkeypatch):
    used = db.count_today(appmain.client_key("testclient"))
    monkeypatch.setenv("MAX_CASES_PER_IP_PER_DAY", str(used + 1))
    with TestClient(appmain.app) as c:
        assert c.post("/api/cases", json=CASE).status_code == 202
        blocked = c.post("/api/cases", json=CASE)
        assert blocked.status_code == 429 and blocked.json()["detail"]["error"] == "ip_daily_limit"
        monkeypatch.setenv("TRUST_PROXY", "1")  # a different client is unaffected
        other = c.post("/api/cases", json=CASE, headers={"x-forwarded-for": "9.9.9.9"})
        assert other.status_code == 202


# ------------------------------------------------------------------ database
def test_interrupted_cases_are_marked_error_on_startup():
    cid = db.create_case({"case": "Learn Rust?", "context": "", "mode": "Career move"})
    db.update(cid, status="running", stage="jury")
    with TestClient(appmain.app) as c:
        got = c.get(f"/api/cases/{cid}").json()
    assert got["status"] == "error" and "restarted" in got["error"]


def test_delete_case_endpoint(monkeypatch):
    with TestClient(appmain.app) as c:
        cid = c.post("/api/cases", json=CASE).json()["id"]
        assert c.delete(f"/api/cases/{cid}").json() == {"deleted": True}
        assert c.get(f"/api/cases/{cid}").status_code == 404
        assert c.delete(f"/api/cases/{cid}").status_code == 404
        monkeypatch.setenv("ACCESS_TOKEN", "tok")
        assert c.delete("/api/cases/anything").status_code == 401


def test_retention_purges_only_old_cases():
    old = db.create_case({"case": "old?", "context": "", "mode": "Career move"})
    new = db.create_case({"case": "new?", "context": "", "mode": "Career move"})
    with db._db() as conn:
        conn.execute("UPDATE cases SET created=? WHERE id=?", ("2000-01-01T00:00:00+00:00", old))
    assert db.purge_older_than(30) >= 1
    assert db.get(old) is None and db.get(new) is not None


def test_database_uses_wal_and_upgrades_old_schema(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    legacy = sqlite3.connect(tmp_path / "court.db")  # a database from before the `client` column existed
    legacy.execute("CREATE TABLE cases (id TEXT PRIMARY KEY, created TEXT NOT NULL, status TEXT NOT NULL, "
                   "stage TEXT, input TEXT NOT NULL, result TEXT, error TEXT)")
    legacy.commit()
    legacy.close()
    db.create_case({"case": "x?", "context": "", "mode": "Career move"}, "abc")
    assert db.count_today("abc") == 1
    with db._db() as conn:
        assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"


# ------------------------------------------------------------------ LLM client reliability
def test_retry_client_retries_429_with_capped_backoff(monkeypatch):
    sleeps, calls, retried = [], [], []

    async def fake_sleep(seconds):
        sleeps.append(seconds)

    monkeypatch.setattr("app.llm.asyncio.sleep", fake_sleep)

    def handler(request):
        calls.append(1)
        if len(calls) == 1:
            return httpx.Response(429, headers={"retry-after": "60"})
        return httpx.Response(200, json={"ok": True})

    async def run():
        async with _RetryClient(transport=httpx.MockTransport(handler), on_retry=lambda: retried.append(1)) as c:
            return await c.post("https://x.test/")

    r = asyncio.run(run())
    assert r.status_code == 200 and len(calls) == 2 and retried == [1]
    assert sleeps and sleeps[0] <= 5.2  # a huge Retry-After is capped


def _openai_settings(**kw):
    return replace(get_settings(), provider="openai", api_key="k", model="m", fallback_models=[],
                   openai_base_url="https://example.test/v1", fallback_backends=[], **kw)


def test_json_mode_rejected_with_400_is_retried_without_it(monkeypatch):
    seen = []

    class FakeClient:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return None

        async def post(self, url, json, **kw):
            seen.append("response_format" in json)
            req = httpx.Request("POST", url)
            if "response_format" in json:
                return httpx.Response(400, request=req)
            return httpx.Response(200, request=req, json={"choices": [{"message": {"content": "{}"}}]})

    monkeypatch.setattr("app.llm._RetryClient", lambda **kw: FakeClient())
    llm = LLMClient(_openai_settings())
    assert asyncio.run(llm.complete("defender", "s", "u")) == "{}"
    assert asyncio.run(llm.complete("defender", "s", "u")) == "{}"
    assert seen == [True, False, False]  # remembered: the second call does not retry the rejected option


def test_failed_models_are_skipped_for_later_calls():
    llm = LLMClient(replace(_openai_settings(), fallback_models=["b", "c"]))
    everyone = llm.model_candidates()
    assert [t.model for t in everyone] == ["m", "b", "c"] and not llm.degraded
    llm.mark_failed(everyone[0])
    assert llm.degraded and [t.model for t in llm.model_candidates()] == ["b", "c"]
    for t in everyone:
        llm.mark_failed(t)
    assert len(llm.model_candidates()) == 3  # when all have failed, try them all rather than none


def test_ask_json_flags_unusable_models_and_forwards_max_tokens():
    class FakeLLM:
        def __init__(self):
            self.failed, self.tokens = [], []

        def model_candidates(self, requested=None, role=None):
            return ["bad", "good"]

        def mark_failed(self, c):
            self.failed.append(c)

        async def complete(self, role, system, user, temperature=0.7, model=None, max_tokens=None):
            self.tokens.append(max_tokens)
            return "not json" if model == "bad" else '{"points":["ok"]}'

    llm = FakeLLM()
    out = asyncio.run(ask_json(llm, "judge", "", "", Argument, max_tokens=1400))
    assert out.points == ["ok"] and llm.failed == ["bad"] and llm.tokens == [1400, 1400]


def test_all_models_failing_raises_a_clear_error():
    class FakeLLM:
        def model_candidates(self, requested=None, role=None):
            return ["a", "b"]

        async def complete(self, *args, **kwargs):
            raise LLMError("Backend returned HTTP 429.")

    with pytest.raises(LLMError, match="All 2 configured model backends failed"):
        asyncio.run(ask_json(FakeLLM(), "defender", "", "", Argument))


def test_judge_gets_a_larger_token_budget(monkeypatch):
    seen = {}

    async def fake_ask(llm, role, system, user, cls, temperature=0.7, model=None, max_tokens=None):
        seen["max_tokens"] = max_tokens
        return Verdict(ruling="Proceed", confidence=50, strongest_for="a", strongest_against="b",
                       key_risks=["r"], next_steps=["n"])

    monkeypatch.setattr("app.agents.ask_json", fake_ask)
    asyncio.run(agents.judge(None, CaseIn(case="x?"), Argument(points=["a"]), Argument(points=["b"]),
                             [Claim(text="c", status="verified")],
                             [{"juror": "A", "vote": "for", "reason": "r"}]))
    assert seen["max_tokens"] >= 1200


# ------------------------------------------------------------------ jury: parallel, staggered, cancelled
def _fake_vote(events, fail_first=False):
    async def fake(llm, c, d, p, cl, i):
        events.append(("start", i))
        await asyncio.sleep(0.01)
        if fail_first and i == 0:
            raise LLMError("boom")
        events.append(("end", i))
        return {"juror": str(i), "vote": "for", "reason": "r"}
    return fake


class _L:
    def __init__(self, degraded):
        self.degraded = degraded


def test_jurors_run_in_parallel_normally(monkeypatch):
    events = []
    monkeypatch.setattr("app.pipeline.agents.juror_vote", _fake_vote(events))
    asyncio.run(_jury_votes(_L(False), None, None, None, []))
    assert [e[0] for e in events[:3]] == ["start"] * 3


def test_jurors_are_staggered_once_a_model_has_failed(monkeypatch):
    events = []
    monkeypatch.setattr("app.pipeline.agents.juror_vote", _fake_vote(events))
    votes = asyncio.run(_jury_votes(_L(True), None, None, None, []))
    assert events[:2] == [("start", 0), ("end", 0)] and len(votes) == 3


def test_a_failing_juror_cancels_the_others(monkeypatch):
    cancelled = []

    async def fake(llm, c, d, p, cl, i):
        if i == 0:
            await asyncio.sleep(0.01)
            raise LLMError("boom")
        try:
            await asyncio.sleep(5)
        except asyncio.CancelledError:
            cancelled.append(i)
            raise

    monkeypatch.setattr("app.pipeline.agents.juror_vote", fake)
    with pytest.raises(LLMError):
        asyncio.run(_jury_votes(_L(False), None, None, None, []))
    assert sorted(cancelled) == [1, 2]


def test_jurors_use_different_models_and_alternate_argument_order(monkeypatch):
    seen = []

    async def fake_ask(llm, role, system, user, cls, temperature=0.7, model=None, max_tokens=None):
        seen.append((model, user))
        return VoteOut(vote="for", reason="r")

    monkeypatch.setattr("app.agents.ask_json", fake_ask)
    llm = LLMClient(replace(get_settings(), fallback_models=["m2", "m3"], jury_models=[], jury_diverse=True))
    for i in range(3):
        asyncio.run(agents.juror_vote(llm, CaseIn(case="x?"), Argument(points=["pro"]), Argument(points=["con"]), [], i))
    assert [m for m, _ in seen] == ["mock", "m2", "m3"]
    assert seen[0][1].index("FOR:") < seen[0][1].index("AGAINST:")
    assert seen[1][1].index("AGAINST:") < seen[1][1].index("FOR:")

    seen.clear()  # opting out keeps every juror on the default model
    llm = LLMClient(replace(get_settings(), fallback_models=["m2", "m3"], jury_models=[], jury_diverse=False))
    for i in range(3):
        asyncio.run(agents.juror_vote(llm, CaseIn(case="x?"), Argument(points=["pro"]), Argument(points=["con"]), [], i))
    assert [m for m, _ in seen] == [None, None, None]


# ------------------------------------------------------------------ fact-check quality
def test_claimlist_accepts_strings_objects_and_alternative_keys():
    cl = ClaimList.model_validate({"claims": ["A plain claim", {"claim": "B", "search_query": "b kw"}, {"text": "C"}]})
    assert [c.text for c in cl.claims] == ["A plain claim", "B", "C"]
    assert cl.claims[1].search_query() == "b kw"
    long = ClaimList.model_validate({"claims": [" ".join(f"w{i}" for i in range(40))]})
    assert len(long.claims[0].search_query().split()) == 12


def test_fact_check_searches_short_queries_and_keeps_only_http_sources(monkeypatch):
    queries = []

    async def fake_search(query, n=4):
        queries.append(query)
        return [{"text": "title: body", "url": "https://example.com/a"},
                {"text": "other: body", "url": "javascript:alert(1)"}]

    monkeypatch.setattr("app.agents.search_snippets", fake_search)
    llm = LLMClient(replace(get_settings(), enable_search=True))
    claims = asyncio.run(agents.fact_check(llm, CaseIn(case="x?"), Argument(points=["a"]), Argument(points=["b"])))
    assert queries == ["niche business problem prevalence", "target market size", "existing competitors coverage"]
    assert all(c.sources == ["https://example.com/a"] for c in claims)


# ------------------------------------------------------------------ UI + datasets
def test_ui_has_delete_button_and_source_links():
    with TestClient(appmain.app) as c:
        page = c.get("/").text
    assert 'id="delcase"' in page and "noopener noreferrer" in page


def test_eval_datasets_have_unique_ids_and_labelled_rulings():
    import json
    from pathlib import Path
    base = Path(__file__).parent.parent / "evals" / "datasets"
    for name, minimum in (("guardrail_cases.jsonl", 25), ("cases.jsonl", 20)):
        rows = [json.loads(l) for l in (base / name).read_text().splitlines() if l.strip()]
        ids = [r["id"] for r in rows]
        assert len(ids) == len(set(ids)) and len(rows) >= minimum, name
    cases = [json.loads(l) for l in (base / "cases.jsonl").read_text().splitlines() if l.strip()]
    assert sum("ruling_in" in r["expect"] for r in cases) >= 10


def test_new_settings_have_safe_defaults(monkeypatch):
    for k in ("TRUSTED_PROXY_HOPS", "MAX_CASES_PER_IP_PER_DAY", "RETENTION_DAYS", "JURY_DIVERSE"):
        monkeypatch.delenv(k, raising=False)
    s = get_settings()
    assert (s.trusted_proxy_hops, s.max_cases_per_ip_per_day, s.retention_days, s.jury_diverse) == (1, 10, 30, True)
