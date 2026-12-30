"""Approve Dispute, Mark Resolved, Escalate and Reopen, with a history that is only ever added to.

The latest entry for an exception is its current status. Totals never change because of a
status: money still open and money marked resolved are reported next to each other.
"""

import sqlite3

import config
from pipeline.db import transaction
from pipeline.ingest import now_text
from pipeline.replay import DemoError

# action: (new status, the statuses it may start from)
ACTIONS = {
    "approve_dispute": ("dispute_approved", {"open", "escalated"}),
    "mark_resolved": ("resolved", {"open", "escalated", "dispute_approved"}),
    "escalate": ("escalated", {"open", "dispute_approved"}),
    "reopen": ("open", {"resolved"}),   # for a wrong click: the history keeps both steps
}
STATUS_NAMES = {"open": "Open", "dispute_approved": "Dispute approved", "resolved": "Resolved", "escalated": "Escalated"}

# The latest status of every exception that has one. Used inside other queries.
LATEST_STATUS = """SELECT exception_id, rule, new_status AS status FROM audit_log
                   WHERE id IN (SELECT MAX(id) FROM audit_log GROUP BY exception_id, rule)"""


def current_status(conn: sqlite3.Connection, exception_id: str) -> str:
    row = conn.execute("SELECT a.new_status FROM audit_log a JOIN exceptions e ON e.id = a.exception_id AND e.rule = a.rule "
                       "WHERE e.id = ? ORDER BY a.id DESC LIMIT 1", (exception_id,)).fetchone()
    return row["new_status"] if row else "open"


def allowed_actions(kind: str, status: str) -> list[str]:
    """Which buttons make sense now. Only an overcharge can be disputed."""
    return [name for name, (_, starts) in ACTIONS.items()
            if status in starts and (name != "approve_dispute" or kind == "billing_overcharge")]


def record_action(conn: sqlite3.Connection, exception_id: str, action: str, note: str = "") -> dict:
    """Save one decision. Nothing is sent to anyone."""
    note = " ".join(note.split())   # one tidy line
    if len(note) > config.MAX_NOTE_LENGTH:
        raise DemoError(f"The note is longer than {config.MAX_NOTE_LENGTH} characters")
    with transaction(conn):
        row = conn.execute("SELECT type, rule FROM exceptions WHERE id = ?", (exception_id,)).fetchone()
        if row is None:
            raise DemoError(f"There is no exception called {exception_id}", 404)
        if conn.execute("SELECT COUNT(*) FROM audit_log").fetchone()[0] >= config.MAX_ACTIONS:
            raise DemoError("This demo has reached its limit of actions. Reset the demo data to start again.", 429)
        old = current_status(conn, exception_id)
        if action not in allowed_actions(row["type"], old):
            if action == "approve_dispute" and row["type"] != "billing_overcharge":
                raise DemoError("Only an overcharge can be disputed")
            raise DemoError(f"This cannot be done while the status is {STATUS_NAMES[old].lower()}", 409)
        new = ACTIONS[action][0]
        conn.execute("INSERT INTO audit_log (acted_at, exception_id, rule, action, old_status, new_status, note) "
                     "VALUES (?, ?, ?, ?, ?, ?, ?)", (now_text(), exception_id, row["rule"], action, old, new, note))
    return {"exception_id": exception_id, "old_status": old, "new_status": new}


def history(conn: sqlite3.Connection, order_id: str) -> list[dict]:
    """Every decision about one order's problems, newest first."""
    rows = conn.execute("""SELECT a.*, e.problem FROM audit_log a JOIN exceptions e ON e.id = a.exception_id AND e.rule = a.rule
                           WHERE e.order_id = ? ORDER BY a.id DESC""", (order_id,))
    return [{"acted_at": row["acted_at"], "exception_id": row["exception_id"], "problem": row["problem"],
             "action": row["action"], "old_status": STATUS_NAMES[row["old_status"]],
             "new_status": STATUS_NAMES[row["new_status"]], "note": row["note"]} for row in rows]
