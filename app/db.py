import json
import sqlite3
import uuid
from datetime import datetime, timezone

from .config import get_settings

SCHEMA = """CREATE TABLE IF NOT EXISTS cases (
    id TEXT PRIMARY KEY, created TEXT NOT NULL, status TEXT NOT NULL, stage TEXT,
    input TEXT NOT NULL, result TEXT, error TEXT)"""


def _conn() -> sqlite3.Connection:
    d = get_settings().data_dir
    d.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(d / "court.db", timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute(SCHEMA)
    return conn


def create_case(case_input: dict) -> str:
    cid = uuid.uuid4().hex
    with _conn() as c:
        c.execute("INSERT INTO cases (id, created, status, stage, input) VALUES (?,?,?,?,?)",
                  (cid, datetime.now(timezone.utc).isoformat(), "queued", "queued", json.dumps(case_input)))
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
    with _conn() as c:
        c.execute(f"UPDATE cases SET {', '.join(sets)} WHERE id=?", (*vals, cid))


def get(cid: str) -> dict | None:
    with _conn() as c:
        row = c.execute("SELECT * FROM cases WHERE id=?", (cid,)).fetchone()
    if not row:
        return None
    return {"id": row["id"], "status": row["status"], "stage": row["stage"],
            "input": json.loads(row["input"]),
            "result": json.loads(row["result"]) if row["result"] else None,
            "error": row["error"]}


def count_today() -> int:
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    with _conn() as c:
        return c.execute("SELECT COUNT(*) FROM cases WHERE created LIKE ?", (today + "%",)).fetchone()[0]
