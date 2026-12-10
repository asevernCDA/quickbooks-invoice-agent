"""Drafts and the activity log, in SQLite. Every step anyone takes is an event."""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

SCHEMA = """
create table if not exists drafts (
    id              integer primary key,
    job_id          text not null,
    created_at      text not null,
    status          text not null,
    draft           text not null,
    checks          text not null,
    summary         text,
    model           text,
    approved_by     text,
    approved_at     text,
    large_ok        integer not null default 0,
    decision_note   text,
    qbo_invoice_id  text,
    posted_at       text
);
create table if not exists events (
    id        integer primary key,
    at        text not null,
    job_id    text,
    draft_id  integer,
    actor     text not null,
    event     text not null,
    detail    text
);
"""

OPEN_STATUSES = ("ready", "needs_person", "approved")


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Store:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)

    def log(self, actor: str, event: str, job_id: str | None = None, draft_id: int | None = None,
            detail: dict | None = None) -> None:
        self.db.execute(
            "insert into events (at, job_id, draft_id, actor, event, detail) values (?, ?, ?, ?, ?, ?)",
            (now(), job_id, draft_id, actor, event, json.dumps(detail or {}, default=str)),
        )
        self.db.commit()

    def add_draft(self, job_id: str, status: str, draft: dict, checks: list[dict], summary: str,
                  model: str) -> int:
        cur = self.db.execute(
            "insert into drafts (job_id, created_at, status, draft, checks, summary, model) "
            "values (?, ?, ?, ?, ?, ?, ?)",
            (job_id, now(), status, json.dumps(draft), json.dumps(checks), summary, model),
        )
        self.db.commit()
        return cur.lastrowid

    def update(self, draft_id: int, **fields) -> None:
        sets = ", ".join(f"{k} = ?" for k in fields)
        self.db.execute(f"update drafts set {sets} where id = ?", (*fields.values(), draft_id))
        self.db.commit()

    def get(self, draft_id: int) -> sqlite3.Row:
        row = self.db.execute("select * from drafts where id = ?", (draft_id,)).fetchone()
        if row is None:
            raise SystemExit(f"no draft {draft_id}")
        return row

    def drafts(self, status: str | None = None) -> list[sqlite3.Row]:
        if status:
            return self.db.execute("select * from drafts where status = ? order by id", (status,)).fetchall()
        return self.db.execute("select * from drafts order by id").fetchall()

    def open_jobs(self, exclude_draft: int | None = None) -> set[str]:
        rows = self.db.execute(
            f"select id, job_id from drafts where status in ({', '.join('?' * len(OPEN_STATUSES))})",
            OPEN_STATUSES,
        ).fetchall()
        return {r["job_id"] for r in rows if r["id"] != exclude_draft}

    def drafted_jobs(self) -> set[str]:
        return {r["job_id"] for r in self.db.execute("select job_id from drafts where status <> 'rejected'")}

    def events(self, job_id: str | None = None) -> list[sqlite3.Row]:
        if job_id:
            return self.db.execute("select * from events where job_id = ? order by id", (job_id,)).fetchall()
        return self.db.execute("select * from events order by id").fetchall()
