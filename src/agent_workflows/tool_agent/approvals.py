"""Human approval for tools with side effects.

The agent can only *propose* such a call. The run stops with status `pending_approval`.
A person approves or rejects it; on approval the policy gate is consulted again and the
tool runs exactly once. Identical proposals are deduplicated by an idempotency key, and
every transition is written to an append-only audit table.

The agent does not resume its conversation after approval: durable checkpoints are a
roadmap item. The approved action runs and its result is recorded for the approver.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from .gate import Gate
from .tools import Tool, ToolError

SCHEMA = """
CREATE TABLE IF NOT EXISTS approvals (
  id TEXT PRIMARY KEY, idempotency_key TEXT UNIQUE NOT NULL, run_id TEXT NOT NULL, tool TEXT NOT NULL,
  arguments TEXT NOT NULL, status TEXT NOT NULL CHECK (status IN ('pending','executing','rejected','executed','failed')),
  requested_at TEXT NOT NULL, decided_at TEXT, decided_by TEXT, result TEXT, note TEXT);
CREATE TABLE IF NOT EXISTS audit_log (
  seq INTEGER PRIMARY KEY AUTOINCREMENT, approval_id TEXT NOT NULL, event TEXT NOT NULL,
  actor TEXT NOT NULL, at TEXT NOT NULL, detail TEXT);
CREATE TRIGGER IF NOT EXISTS audit_log_no_update BEFORE UPDATE ON audit_log
  BEGIN SELECT RAISE(ABORT, 'audit log is append-only'); END;
CREATE TRIGGER IF NOT EXISTS audit_log_no_delete BEFORE DELETE ON audit_log
  BEGIN SELECT RAISE(ABORT, 'audit log is append-only'); END;
"""
RESERVED_ACTORS = {"agent", "system", "model", ""}


class ApprovalError(ValueError):
    pass


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def idempotency_key(tool: str, arguments: dict) -> str:
    return hashlib.sha256(f"{tool}:{json.dumps(arguments, sort_keys=True)}".encode()).hexdigest()


class ApprovalStore:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self._conn()) as db, db:
            db.executescript(SCHEMA)

    def _conn(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.path, isolation_level=None)
        db.row_factory = sqlite3.Row
        return db

    def _audit(self, db, approval_id: str, event: str, actor: str, detail: dict | None = None):
        db.execute("INSERT INTO audit_log (approval_id, event, actor, at, detail) VALUES (?,?,?,?,?)",
                   (approval_id, event, actor, _now(), json.dumps(detail or {})))

    def request(self, run_id: str, tool: str, arguments: dict) -> dict:
        """Record a proposal. A repeat of an identical proposal returns the existing one."""
        key = idempotency_key(tool, arguments)
        with closing(self._conn()) as db:
            db.execute("BEGIN IMMEDIATE")
            existing = db.execute("SELECT * FROM approvals WHERE idempotency_key = ?", (key,)).fetchone()
            if existing:
                self._audit(db, existing["id"], "duplicate_proposal", "agent", {"run_id": run_id})
                db.execute("COMMIT")
                return dict(existing) | {"duplicate": True}
            approval_id = f"apr_{uuid4().hex[:12]}"
            db.execute("INSERT INTO approvals (id, idempotency_key, run_id, tool, arguments, status, requested_at) "
                       "VALUES (?,?,?,?,?, 'pending', ?)",
                       (approval_id, key, run_id, tool, json.dumps(arguments, sort_keys=True), _now()))
            self._audit(db, approval_id, "proposed", "agent", {"run_id": run_id, "tool": tool})
            db.execute("COMMIT")
            return self.get(approval_id) | {"duplicate": False}

    def get(self, approval_id: str) -> dict:
        with closing(self._conn()) as db:
            row = db.execute("SELECT * FROM approvals WHERE id = ?", (approval_id,)).fetchone()
        if row is None:
            raise ApprovalError(f"Unknown approval {approval_id}")
        return dict(row)

    def list(self, status: str | None = None) -> list[dict]:
        with closing(self._conn()) as db:
            query = "SELECT * FROM approvals" + (" WHERE status = ?" if status else "") + " ORDER BY requested_at"
            return [dict(r) for r in db.execute(query, (status,) if status else ())]

    def audit(self, approval_id: str | None = None) -> list[dict]:
        with closing(self._conn()) as db:
            query = "SELECT * FROM audit_log" + (" WHERE approval_id = ?" if approval_id else "") + " ORDER BY seq"
            return [dict(r) for r in db.execute(query, (approval_id,) if approval_id else ())]

    def _claim(self, approval_id: str, actor: str) -> sqlite3.Row:
        if actor.strip().lower() in RESERVED_ACTORS:
            raise ApprovalError("Approvals must be made by a named person")
        return self.get(approval_id)

    def reject(self, approval_id: str, actor: str, note: str = "") -> dict:
        self._claim(approval_id, actor)
        with closing(self._conn()) as db:
            db.execute("BEGIN IMMEDIATE")
            changed = db.execute("UPDATE approvals SET status='rejected', decided_at=?, decided_by=?, note=? "
                                 "WHERE id=? AND status='pending'", (_now(), actor, note, approval_id)).rowcount
            if not changed:
                db.execute("ROLLBACK")
                raise ApprovalError("Only pending approvals can be rejected")
            self._audit(db, approval_id, "rejected", actor, {"note": note})
            db.execute("COMMIT")
        return self.get(approval_id)

    def approve(self, approval_id: str, actor: str, tools: dict[str, Tool], gate: Gate | None = None) -> dict:
        """Execute the approved call once. Concurrent approvals cannot both execute it.

        A crash during execution leaves the row in `executing`; it is never re-run automatically.
        """
        record = self._claim(approval_id, actor)
        tool = tools.get(record["tool"])
        if tool is None:
            raise ApprovalError(f"Tool {record['tool']} is not available")
        arguments = json.loads(record["arguments"])
        with closing(self._conn()) as db:
            db.execute("BEGIN IMMEDIATE")
            claimed = db.execute("UPDATE approvals SET status='executing', decided_at=?, decided_by=? "
                                 "WHERE id=? AND status='pending'", (_now(), actor, approval_id)).rowcount
            if not claimed:
                db.execute("ROLLBACK")
                raise ApprovalError("Only pending approvals can be approved")
            self._audit(db, approval_id, "approved", actor)
            db.execute("COMMIT")
        status, note, result = "executed", "", None
        decision = gate.check(tool.name, arguments) if gate else None
        if decision and decision.outcome == "block":
            status, note = "failed", f"blocked by policy at execution: {','.join(decision.reasons)}"
        else:
            try:
                result = tool.fn(**tool.validate(arguments))
            except ToolError as exc:
                status, note = "failed", str(exc)
            except Exception:
                status, note = "failed", "tool failed"
        with closing(self._conn()) as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("UPDATE approvals SET status=?, note=?, result=? WHERE id=?",
                       (status, note, json.dumps(result, default=str) if result is not None else None, approval_id))
            self._audit(db, approval_id, status, "system",
                        {"note": note, "policy": decision.to_trace() if decision else None})
            db.execute("COMMIT")
        return self.get(approval_id)
