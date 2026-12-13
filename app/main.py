import asyncio
import hashlib
import hmac
import logging
import secrets
import time
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import BackgroundTasks, FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from . import db, guardrails as g
from .config import get_settings
from .llm import LLMClient, LLMError
from .pipeline import run_trial
from .schemas import AuthIn, CaseIn

log = logging.getLogger("chaos-court")
limiter = g.RateLimiter()
auth_limiter = g.RateLimiter()
AUTH_COOKIE = "chaos_court_session"
AUTH_COOKIE_MAX_AGE = 12 * 60 * 60
MAINTENANCE_SECONDS = 3600


async def _maintenance_loop() -> None:
    """Hourly housekeeping: delete cases past RETENTION_DAYS and expired login sessions."""
    while True:
        try:
            days = get_settings().retention_days
            if days:
                removed = await asyncio.to_thread(db.purge_older_than, days)
                if removed:
                    log.info("retention: removed %s case(s) older than %s days", removed, days)
            await asyncio.to_thread(db.purge_sessions, int(time.time()))
        except Exception:
            log.exception("maintenance failed")
        await asyncio.sleep(MAINTENANCE_SECONDS)


@asynccontextmanager
async def lifespan(_: FastAPI):
    stuck = await asyncio.to_thread(db.recover_interrupted)
    if stuck:
        log.warning("marked %s interrupted case(s) as error after restart", stuck)
    task = asyncio.create_task(_maintenance_loop())
    try:
        yield
    finally:
        task.cancel()


app = FastAPI(title="Chaos Court", version="1.1.0", lifespan=lifespan)


def client_ip(request: Request) -> str:
    """Real client IP. Behind a proxy we count from the RIGHT of X-Forwarded-For, because the left-most
    entries are written by the client and can be forged. TRUSTED_PROXY_HOPS = number of proxies in front."""
    s = get_settings()
    if s.trust_proxy:
        parts = [p.strip() for p in request.headers.get("x-forwarded-for", "").split(",") if p.strip()]
        if parts:
            return parts[-s.trusted_proxy_hops] if len(parts) >= s.trusted_proxy_hops else parts[0]
    return request.client.host if request.client else "unknown"


def client_key(ip: str) -> str:
    """Only a short hash of the IP is stored (for the per-IP daily cap), never the address itself."""
    return hashlib.sha256(f"chaos-court-ip:{ip}".encode()).hexdigest()[:16]


def _eq(a: str, b: str) -> bool:
    # compare_digest raises TypeError for non-ASCII str, so compare UTF-8 bytes instead.
    return hmac.compare_digest(a.encode("utf-8", "surrogatepass"), b.encode("utf-8", "surrogatepass"))


def _token_fp(token: str) -> str:
    return hashlib.sha256(b"chaos-court-token:" + token.encode("utf-8", "surrogatepass")).hexdigest()


def _sid_hash(sid: str) -> str:
    return hashlib.sha256(sid.encode("utf-8", "surrogatepass")).hexdigest()


def require_token(request: Request) -> None:
    token = get_settings().access_token
    if not token:
        return
    if _eq(request.headers.get("x-access-token", ""), token):
        return
    sid = request.cookies.get(AUTH_COOKIE, "")
    # A session is only valid while it exists server-side AND was issued for the current ACCESS_TOKEN,
    # so logout and token rotation both revoke it immediately.
    if sid and db.session_ok(_sid_hash(sid), _token_fp(token), int(time.time())):
        return
    raise HTTPException(401, {"error": "unauthorized", "message": "Missing or wrong access token."})


def _decision_key(case_text: str) -> str:
    canonical = " ".join(case_text.casefold().split())
    return hashlib.sha256(canonical.encode()).hexdigest()


@app.get("/health")
def health():
    return {"status": "ok"}


@app.get("/api/config")
def config():
    s = get_settings()
    return {"provider": s.provider, "model": s.model, "requires_token": bool(s.access_token),
            "max_case_chars": g.MAX_CASE_CHARS, "max_context_chars": g.MAX_CONTEXT_CHARS,
            "retention_days": s.retention_days}


@app.get("/api/auth/status")
def auth_status(request: Request):
    s = get_settings()
    try:
        require_token(request)
        authenticated = True
    except HTTPException as e:
        if e.status_code != 401:
            raise
        authenticated = False
    return {"requires_token": bool(s.access_token), "authenticated": authenticated}


@app.post("/api/auth/login")
def auth_login(body: AuthIn, request: Request):
    token = get_settings().access_token
    if not token:
        return {"authenticated": True}
    if not auth_limiter.allow(client_ip(request), 10):
        raise HTTPException(429, {"error": "rate_limited", "message": "Too many login attempts. Wait a minute."})
    if not _eq(body.token, token):
        raise HTTPException(401, {"error": "unauthorized", "message": "Incorrect access token."})
    sid = secrets.token_urlsafe(32)
    db.create_session(_sid_hash(sid), _token_fp(token), int(time.time()) + AUTH_COOKIE_MAX_AGE)
    response = JSONResponse({"authenticated": True})
    response.set_cookie(
        AUTH_COOKIE, sid,
        max_age=AUTH_COOKIE_MAX_AGE,
        httponly=True,
        secure=True,
        samesite="strict",
        path="/",
    )
    return response


@app.post("/api/auth/logout")
def auth_logout(request: Request):
    sid = request.cookies.get(AUTH_COOKIE, "")
    if sid:
        db.delete_session(_sid_hash(sid))  # revoke server-side, not just in the browser
    response = JSONResponse({"authenticated": False})
    response.delete_cookie(AUTH_COOKIE, path="/", httponly=True, secure=True, samesite="strict")
    return response


@app.post("/api/cases", status_code=202)
async def create_case(body: CaseIn, request: Request, background: BackgroundTasks):
    await asyncio.to_thread(require_token, request)
    s = get_settings()
    ip = client_ip(request)
    if not limiter.allow(ip, s.rate_limit_per_min):
        raise HTTPException(429, {"error": "rate_limited", "message": "Too many cases. Wait a minute and try again."})
    who = client_key(ip)
    if s.max_cases_per_ip_per_day and await asyncio.to_thread(db.count_today, who) >= s.max_cases_per_ip_per_day:
        raise HTTPException(429, {"error": "ip_daily_limit",
                                  "message": "You reached today's case limit for this connection. Try tomorrow."})
    if await asyncio.to_thread(db.count_today) >= s.max_cases_per_day:
        raise HTTPException(429, {"error": "daily_limit", "message": "The daily case limit was reached. Try tomorrow."})
    check = g.check_input(body.case, body.context)
    if not check.allowed:
        raise HTTPException(422, {"error": check.reason, "message": check.message})
    clean = {"case": check.case, "context": check.context, "mode": body.mode}
    cid = await asyncio.to_thread(db.create_case, clean, who)
    background.add_task(execute, cid)
    return {"id": cid, "redactions": check.redactions, "decision_key": _decision_key(check.case)}


@app.get("/api/cases/{case_id}")
def get_case(case_id: str, request: Request):
    require_token(request)
    row = db.get(case_id)
    if not row:
        raise HTTPException(404, {"error": "not_found", "message": "No such case."})
    row["decision_key"] = _decision_key(row["input"]["case"])
    return row


@app.delete("/api/cases/{case_id}")
def delete_case(case_id: str, request: Request):
    require_token(request)
    if not db.delete(case_id):
        raise HTTPException(404, {"error": "not_found", "message": "No such case."})
    return {"deleted": True}


async def execute(case_id: str) -> None:
    row = await asyncio.to_thread(db.get, case_id)
    if not row:
        return
    llm = LLMClient(get_settings())

    async def progress(stage: str, result: dict):
        await asyncio.to_thread(db.update, case_id, status="running", stage=stage, result=result)

    try:
        result = await run_trial(CaseIn(**row["input"]), llm, progress)
        await asyncio.to_thread(db.update, case_id, status="done", stage="done", result=result)
    except LLMError as e:
        await asyncio.to_thread(db.update, case_id, status="error", error=str(e))
    except Exception:
        log.exception("trial failed")
        await asyncio.to_thread(db.update, case_id, status="error", error="Unexpected error while running the trial.")


app.mount("/", StaticFiles(directory=Path(__file__).parent / "static", html=True), name="static")
