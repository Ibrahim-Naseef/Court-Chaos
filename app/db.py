import json
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone

from .config import get_settings

CASES = """CREATE TABLE IF NOT EXISTS cases (
    id TEXT PRIMARY KEY, created TEXT NOT NULL, status TEXT NOT NULL, stage TEXT,
    input TEXT NOT NULL, result TEXT, error TEXT, client TEXT)"""
SESSIONS = """CREATE TABLE IF NOT EXISTS sessions (
    sid_hash TEXT PRIMARY KEY, token_fp TEXT NOT NULL, expires INTEGER NOT NULL)"""
INTERRUPTED = "The server restarted while this case was running. Please open the case again."


def _conn() -> sqlite3.Connection:
    d = get_settings().data_dir
    d.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(d / "court.db", timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=10000")
    conn.execute(CASES)
    conn.execute(SESSIONS)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_cases_created ON cases(created)")
    if "client" not in {r[1] for r in conn.execute("PRAGMA table_info(cases)")}:
        try:
            conn.execute("ALTER TABLE cases ADD COLUMN client TEXT")  # upgrade older databases
        except sqlite3.OperationalError:
            pass  # another worker added it first
    return conn


@contextmanager
def _db():
    """Commit on success, roll back on error, and always close the connection."""
    conn = _conn()
    try:
        with conn:
            yield conn
    finally:
        conn.close()


def create_case(case_input: dict, client: str = "") -> str:
    cid = uuid.uuid4().hex
    with _db() as c:
        c.execute("INSERT INTO cases (id, created, status, stage, input, client) VALUES (?,?,?,?,?,?)",
                  (cid, datetime.now(timezone.utc).isoformat(), "queued", "queued", json.dumps(case_input), client))
    return cid


def update(cid: str, status: str | None = None, stage: str | None = None,
           result: dict | None = None, error: str | None = None) -> None:
    sets, vals = [], []
    for col, val in (("status", status), ("stage", stage), ("error", error)):
        if val is not None:
            sets.append(f"{col}=?")
            vals.append(val)
    if result is not None:
        sets.append("result=?")
        vals.append(json.dumps(result))
    if not sets:
        return
    with _db() as c:
        c.execute(f"UPDATE cases SET {', '.join(sets)} WHERE id=?", (*vals, cid))


def get(cid: str) -> dict | None:
    with _db() as c:
        row = c.execute("SELECT * FROM cases WHERE id=?", (cid,)).fetchone()
    if not row:
        return None
    return {"id": row["id"], "status": row["status"], "stage": row["stage"],
            "input": json.loads(row["input"]),
            "result": json.loads(row["result"]) if row["result"] else None,
            "error": row["error"]}


def delete(cid: str) -> bool:
    with _db() as c:
        return c.execute("DELETE FROM cases WHERE id=?", (cid,)).rowcount > 0


def count_today(client: str | None = None) -> int:
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    sql, args = "SELECT COUNT(*) FROM cases WHERE created LIKE ?", [today + "%"]
    if client is not None:
        sql, args = sql + " AND client=?", [*args, client]
    with _db() as c:
        return c.execute(sql, args).fetchone()[0]


def recover_interrupted() -> int:
    """Cases still queued/running at startup lost their background task in a restart."""
    with _db() as c:
        return c.execute("UPDATE cases SET status='error', error=? WHERE status IN ('queued','running')",
                         (INTERRUPTED,)).rowcount


def purge_older_than(days: int) -> int:
    cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
    with _db() as c:
        return c.execute("DELETE FROM cases WHERE created < ?", (cutoff,)).rowcount


# ---- server-side login sessions (revocable; only a hash of the cookie value is stored)
def create_session(sid_hash: str, token_fp: str, expires: int) -> None:
    with _db() as c:
        c.execute("INSERT OR REPLACE INTO sessions (sid_hash, token_fp, expires) VALUES (?,?,?)",
                  (sid_hash, token_fp, expires))


def session_ok(sid_hash: str, token_fp: str, now: int) -> bool:
    with _db() as c:
        row = c.execute("SELECT token_fp, expires FROM sessions WHERE sid_hash=?", (sid_hash,)).fetchone()
    return bool(row) and row["expires"] > now and row["token_fp"] == token_fp


def delete_session(sid_hash: str) -> None:
    with _db() as c:
        c.execute("DELETE FROM sessions WHERE sid_hash=?", (sid_hash,))


def purge_sessions(now: int) -> int:
    with _db() as c:
        return c.execute("DELETE FROM sessions WHERE expires <= ?", (now,)).rowcount
