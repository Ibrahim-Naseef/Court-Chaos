import hashlib
import hmac
import logging
import time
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
app = FastAPI(title="Chaos Court", version="1.0.0")
limiter = g.RateLimiter()
auth_limiter = g.RateLimiter()
AUTH_COOKIE = "chaos_court_session"
AUTH_COOKIE_MAX_AGE = 12 * 60 * 60


def client_ip(request: Request) -> str:
    if get_settings().trust_proxy:
        fwd = request.headers.get("x-forwarded-for", "")
        if fwd:
            return fwd.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


def require_token(request: Request) -> None:
    token = get_settings().access_token
    if not token:
        return
    header_token = request.headers.get("x-access-token", "")
    cookie_valid = _valid_session(request.cookies.get(AUTH_COOKIE, ""), token)
    if not (hmac.compare_digest(header_token, token) or cookie_valid):
        raise HTTPException(401, {"error": "unauthorized", "message": "Missing or wrong access token."})


def _session_value(token: str, expires: int) -> str:
    payload = f"chaos-court:{expires}".encode()
    signature = hmac.new(token.encode(), payload, hashlib.sha256).hexdigest()
    return f"{expires}.{signature}"


def _valid_session(value: str, token: str) -> bool:
    try:
        expiry_text, signature = value.split(".", 1)
        expires = int(expiry_text)
    except (ValueError, AttributeError):
        return False
    if expires <= int(time.time()):
        return False
    expected = _session_value(token, expires).split(".", 1)[1]
    return hmac.compare_digest(signature, expected)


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
            "max_case_chars": g.MAX_CASE_CHARS, "max_context_chars": g.MAX_CONTEXT_CHARS}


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
    if not hmac.compare_digest(body.token, token):
        raise HTTPException(401, {"error": "unauthorized", "message": "Incorrect access token."})
    response = JSONResponse({"authenticated": True})
    response.set_cookie(
        AUTH_COOKIE,
        _session_value(token, int(time.time()) + AUTH_COOKIE_MAX_AGE),
        max_age=AUTH_COOKIE_MAX_AGE,
        httponly=True,
        secure=True,
        samesite="strict",
        path="/",
    )
    return response


@app.post("/api/auth/logout")
def auth_logout():
    response = JSONResponse({"authenticated": False})
    response.delete_cookie(AUTH_COOKIE, path="/", httponly=True, secure=True, samesite="strict")
    return response


@app.post("/api/cases", status_code=202)
async def create_case(body: CaseIn, request: Request, background: BackgroundTasks):
    require_token(request)
    s = get_settings()
    if not limiter.allow(client_ip(request), s.rate_limit_per_min):
        raise HTTPException(429, {"error": "rate_limited", "message": "Too many cases. Wait a minute and try again."})
    if db.count_today() >= s.max_cases_per_day:
        raise HTTPException(429, {"error": "daily_limit", "message": "The daily case limit was reached. Try tomorrow."})
    check = g.check_input(body.case, body.context)
    if not check.allowed:
        raise HTTPException(422, {"error": check.reason, "message": check.message})
    clean = {"case": check.case, "context": check.context, "mode": body.mode}
    cid = db.create_case(clean)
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


async def execute(case_id: str) -> None:
    row = db.get(case_id)
    if not row:
        return
    llm = LLMClient(get_settings())

    async def progress(stage: str, result: dict):
        db.update(case_id, status="running", stage=stage, result=result)

    try:
        result = await run_trial(CaseIn(**row["input"]), llm, progress)
        db.update(case_id, status="done", stage="done", result=result)
    except LLMError as e:
        db.update(case_id, status="error", error=str(e))
    except Exception:
        log.exception("trial failed")
        db.update(case_id, status="error", error="Unexpected error while running the trial.")


app.mount("/", StaticFiles(directory=Path(__file__).parent / "static", html=True), name="static")
