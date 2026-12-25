"""Private, process-safe grants and idempotency receipts. No jobs are queued."""
from contextlib import closing, contextmanager
import json
import sqlite3
import time

from fastapi import HTTPException


@contextmanager
def transaction(state):
    state.parent.mkdir(mode=0o700, exist_ok=True, parents=True)
    with closing(sqlite3.connect(state.with_suffix(".sqlite3"), timeout=1)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("""CREATE TABLE IF NOT EXISTS grants (
            identity TEXT PRIMARY KEY, data TEXT NOT NULL)""")
        db.execute("""CREATE TABLE IF NOT EXISTS receipts (
            identity TEXT, uuid TEXT, spool INTEGER, template TEXT, created REAL,
            outcome TEXT, reason TEXT, PRIMARY KEY(identity, uuid))""")
        db.execute("CREATE INDEX IF NOT EXISTS expiration ON receipts(created)")
        yield db


def grants(state):
    with transaction(state) as db:
        return {key: json.loads(data) for key, data in db.execute("SELECT * FROM grants")}


def grant(state, identity):
    with transaction(state) as db:
        row = db.execute("SELECT data FROM grants WHERE identity=?", (identity,)).fetchone()
        return json.loads(row[0]) if row else None


def update(state, identity, data):
    with transaction(state) as db:
        if data is None:
            db.execute("DELETE FROM grants WHERE identity=?", (identity,))
        else:
            row = db.execute("SELECT data FROM grants WHERE identity=?", (identity,)).fetchone()
            if row and json.loads(row[0])["owner"] != data["owner"]:
                raise HTTPException(409, "Revoke the existing grant first")
            db.execute("INSERT OR REPLACE INTO grants VALUES (?,?)", (identity, json.dumps(data)))


def reserve(state, identity, job):
    now = time.time()
    key = identity, str(job.request_id)
    with transaction(state) as db:
        db.execute("DELETE FROM receipts WHERE created <= ?", (now - 86400,))
        row = db.execute("""SELECT spool, template, created, outcome, reason FROM receipts
                            WHERE identity=? AND uuid=?""", key).fetchone()
        if row:
            if row[:2] != (job.spool_id, job.template_id):
                raise HTTPException(409, detail={"code": "request_conflict"})
            if row[3] is None:
                return "outcome_unknown", "request_in_progress" if now-row[2] <= 35 else "timeout"
            return row[3:]
        db.execute("INSERT INTO receipts VALUES (?,?,?,?,?,NULL,NULL)",
                   (*key, job.spool_id, job.template_id, now))


def finish(state, identity, job, outcome, reason):
    with transaction(state) as db:
        db.execute("""UPDATE receipts SET outcome=?, reason=? WHERE identity=? AND uuid=?""",
                   (outcome, reason, identity, str(job.request_id)))
