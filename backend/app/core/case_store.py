"""SQLite-backed store for per-domain Cases with lifecycle + analyst feedback.

Uses only the standard library (no external DB, no ORM). Each case belongs to
exactly one domain (ps1_behavioral or ps2_transaction) — there is no fusion
across domains here. Records analyst feedback, drives lifecycle transitions,
and maintains a simple suppression list: when an analyst dismisses a case for
an entity, future cases for that entity are flagged `suppressed`.
"""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from backend.app.api.serialize import to_dict
from backend.app.core.lifecycle import apply_action
from backend.app.shared.entities import Case, IncidentStatus

DEFAULT_DB = "data/cases.db"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _event_time_iso(case: Case) -> str | None:
    event_time = case.assessment.event_time
    if event_time is None:
        return None
    if event_time.tzinfo is None:
        event_time = event_time.replace(tzinfo=timezone.utc)
    return event_time.astimezone(timezone.utc).isoformat()


class CaseStore:
    def __init__(self, db_path: str = ":memory:") -> None:
        self.db_path = db_path
        if db_path != ":memory:":
            Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(db_path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self._init()

    def _init(self) -> None:
        self.conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS cases (
                case_id TEXT PRIMARY KEY,
                entity_id TEXT NOT NULL,
                domain TEXT NOT NULL,
                score REAL,
                event_time TEXT,
                status TEXT,
                access_decision TEXT,
                payload TEXT NOT NULL,
                created_at TEXT
            );
            CREATE INDEX IF NOT EXISTS idx_cases_domain ON cases(domain);
            CREATE TABLE IF NOT EXISTS feedback (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                case_id TEXT, action TEXT, reason TEXT, analyst TEXT, ts TEXT
            );
            CREATE TABLE IF NOT EXISTS suppressions (
                entity_id TEXT PRIMARY KEY, reason TEXT, ts TEXT
            );
            """
        )
        self.conn.commit()

    # ---- writes ----
    def seed(self, cases: list[Case]) -> None:
        """Insert cases that aren't already present (preserves analyst actions)."""
        for c in cases:
            self.conn.execute(
                "INSERT OR IGNORE INTO cases "
                "(case_id, entity_id, domain, score, event_time, status, access_decision, payload, created_at) "
                "VALUES (?,?,?,?,?,?,?,?,?)",
                (
                    c.case_id, c.entity_id, c.domain, c.score, _event_time_iso(c),
                    c.status.value, c.access_decision.value if c.access_decision else None,
                    json.dumps(to_dict(c)), _now(),
                ),
            )
        self.conn.commit()

    def upsert(self, cases: list[Case]) -> None:
        """Insert/refresh cases while preserving analyst lifecycle state."""
        for c in cases:
            existing = self.conn.execute(
                "SELECT status, created_at FROM cases WHERE case_id=?", (c.case_id,)
            ).fetchone()
            status = existing["status"] if existing else c.status.value
            created_at = existing["created_at"] if existing else _now()
            self.conn.execute(
                """INSERT INTO cases
                   (case_id, entity_id, domain, score, event_time, status, access_decision, payload, created_at)
                   VALUES (?,?,?,?,?,?,?,?,?)
                   ON CONFLICT(case_id) DO UPDATE SET
                     entity_id=excluded.entity_id,
                     domain=excluded.domain,
                     score=excluded.score,
                     event_time=excluded.event_time,
                     access_decision=excluded.access_decision,
                     payload=excluded.payload""",
                (c.case_id, c.entity_id, c.domain, c.score, _event_time_iso(c), status,
                 c.access_decision.value if c.access_decision else None,
                 json.dumps(to_dict(c)), created_at),
            )
        self.conn.commit()

    def record_feedback(self, case_id: str, action: str, reason: str | None = None,
                        analyst: str = "analyst") -> dict:
        row = self.conn.execute(
            "SELECT entity_id, status FROM cases WHERE case_id=?", (case_id,)
        ).fetchone()
        if row is None:
            raise KeyError(case_id)
        new_status = apply_action(IncidentStatus(row["status"]), action)  # may raise InvalidTransition
        self.conn.execute("UPDATE cases SET status=? WHERE case_id=?", (new_status.value, case_id))
        self.conn.execute(
            "INSERT INTO feedback (case_id, action, reason, analyst, ts) VALUES (?,?,?,?,?)",
            (case_id, action.lower(), reason, analyst, _now()),
        )
        if new_status is IncidentStatus.DISMISSED:
            self.conn.execute(
                "INSERT OR REPLACE INTO suppressions (entity_id, reason, ts) VALUES (?,?,?)",
                (row["entity_id"], reason or "dismissed by analyst", _now()),
            )
        self.conn.commit()
        return self.get_case(case_id)

    # ---- reads ----
    def _row_to_dict(self, row: sqlite3.Row) -> dict:
        data: dict[str, Any] = json.loads(row["payload"])
        data["status"] = row["status"]  # column is authoritative for status
        data["suppressed"] = self.is_suppressed(row["entity_id"])
        return data

    def list_cases(self, domain: str | None = None, status: str | None = None,
                   min_score: float | None = None) -> list[dict]:
        query, params = "SELECT * FROM cases", []
        clauses = []
        if domain:
            clauses.append("domain=?"); params.append(domain)
        if status:
            clauses.append("status=?"); params.append(status)
        if min_score is not None:
            clauses.append("score>=?"); params.append(min_score)
        if clauses:
            query += " WHERE " + " AND ".join(clauses)
        query += " ORDER BY score DESC"
        # Materialize before mapping: _row_to_dict issues its own query per row,
        # and nesting that inside an open cursor on the same connection raises
        # "bad parameter or other API misuse" once requests overlap on threads.
        rows = self.conn.execute(query, params).fetchall()
        return [self._row_to_dict(r) for r in rows]

    def get_case(self, case_id: str) -> dict:
        row = self.conn.execute("SELECT * FROM cases WHERE case_id=?", (case_id,)).fetchone()
        if row is None:
            raise KeyError(case_id)
        return self._row_to_dict(row)

    def is_suppressed(self, entity_id: str) -> bool:
        return self.conn.execute(
            "SELECT 1 FROM suppressions WHERE entity_id=?", (entity_id,)
        ).fetchone() is not None

    def suppressed_entities(self) -> list[str]:
        return [r["entity_id"] for r in self.conn.execute("SELECT entity_id FROM suppressions")]

    def feedback_log(self, case_id: str | None = None) -> list[dict]:
        if case_id:
            rows = self.conn.execute("SELECT * FROM feedback WHERE case_id=? ORDER BY id", (case_id,)).fetchall()
        else:
            rows = self.conn.execute("SELECT * FROM feedback ORDER BY id").fetchall()
        return [dict(r) for r in rows]
