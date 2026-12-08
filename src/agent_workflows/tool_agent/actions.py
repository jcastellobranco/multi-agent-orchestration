"""A tool with a side effect: issuing a refund into a separate, writable ledger.

The sales database stays read-only. Refunds go to their own SQLite ledger with a hard
per-refund cap, a check that the order exists and was delivered, an amount no larger
than the order total, and at most one refund per order (a UNIQUE constraint, so a
retry cannot double-pay even if two approvals race).
"""
from __future__ import annotations

import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

from .tools import Tool, ToolError

MAX_REFUND_USD = 500.0


class RefundLedger:
    def __init__(self, path: str | Path, sales_db: str | Path, max_refund_usd: float = MAX_REFUND_USD):
        self.path, self.sales_db, self.max_refund_usd = Path(path), Path(sales_db), max_refund_usd
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("CREATE TABLE IF NOT EXISTS refunds (order_id INTEGER PRIMARY KEY, amount_usd REAL NOT NULL, "
                       "reason TEXT NOT NULL, issued_at TEXT NOT NULL)")

    def issue(self, order_id: int, amount_usd: float, reason: str) -> dict:
        if amount_usd <= 0 or amount_usd > self.max_refund_usd:
            raise ToolError(f"Refund must be between 0 and {self.max_refund_usd:.2f} USD")
        with closing(sqlite3.connect(f"file:{self.sales_db}?mode=ro", uri=True)) as sales:
            row = sales.execute("SELECT status, total_usd FROM order_totals WHERE order_id = ?", (order_id,)).fetchone()
        if row is None:
            raise ToolError(f"Order {order_id} does not exist")
        status, total = row
        if status != "delivered":
            raise ToolError(f"Order {order_id} is {status}; only delivered orders can be refunded")
        if amount_usd > total:
            raise ToolError(f"Refund exceeds the order total of {total:.2f} USD")
        try:
            with closing(sqlite3.connect(self.path)) as db, db:
                db.execute("INSERT INTO refunds VALUES (?, ?, ?, ?)", (order_id, round(amount_usd, 2), reason[:300],
                                                                       datetime.now(timezone.utc).isoformat()))
        except sqlite3.IntegrityError:
            raise ToolError(f"Order {order_id} was already refunded") from None
        return {"refunded": True, "order_id": order_id, "amount_usd": round(amount_usd, 2)}

    def total(self) -> float:
        with closing(sqlite3.connect(self.path)) as db:
            return float(db.execute("SELECT COALESCE(SUM(amount_usd), 0) FROM refunds").fetchone()[0])


def refund_tool(ledger: RefundLedger) -> Tool:
    return Tool(
        "issue_refund",
        "Propose a refund for a delivered order. A person must approve it before it is paid.",
        {"type": "object", "properties": {
            "order_id": {"type": "integer", "minimum": 1},
            "amount_usd": {"type": "number", "minimum": 0.01, "maximum": 100000},
            "reason": {"type": "string", "maxLength": 300}},
         "required": ["order_id", "amount_usd", "reason"]},
        lambda order_id, amount_usd, reason: ledger.issue(order_id, amount_usd, reason),
        "refunds:propose", requires_approval=True)
