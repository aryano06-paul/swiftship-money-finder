"""Fix a quarantined record and send it back through the normal intake code.

The original line is never changed. Each edited version is saved as a new raw record,
so we can always see what arrived and what a person changed.
"""

import re
import sqlite3

import config
from pipeline.db import transaction
from pipeline.ingest import FEEDS, Feed, now_text, repair_carriers, save_raw, try_line, visible_key
from pipeline.normalize import RecordError
from pipeline.reconcile import rebuild_exceptions


class DemoError(Exception):
    """A change we refuse. 'status' is the HTTP status the API should answer with."""

    def __init__(self, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.status = status


def feed_for(source_file: str) -> Feed:
    return next(feed for feed in FEEDS.values() if source_file.endswith(feed.file_name))


def total_cents(conn: sqlite3.Connection) -> int:
    return conn.execute("SELECT COALESCE(SUM(amount_cents), 0) FROM exceptions").fetchone()[0]


def one_line(text: str, name: str) -> str:
    text = text.strip("\r\n")
    if "\n" in text or "\r" in text:
        raise DemoError(f"{name} must stay on one line")
    if not text.strip():
        raise DemoError(f"{name} is empty")
    if len(text) > config.MAX_RECORD_LENGTH:
        raise DemoError(f"{name} is longer than {config.MAX_RECORD_LENGTH} characters")
    if not text.isprintable():
        raise DemoError(f"{name} contains an invisible character")
    return text


def check_same_record(feed: Feed, original: sqlite3.Row, content: str, new_key: str | None) -> None:
    """A fix must fix THIS record. The ID may only change when the ID itself was the problem."""
    if "not valid UTF-8" in original["reason"] and re.search(r"\\x[89a-f][0-9a-f]", content):
        raise RecordError("whole line", "the unreadable character is still there (it looks like \\xe9). Type the right letter instead")
    old_key = original["record_key"]
    if old_key and new_key != old_key and original["field"] != feed.key:
        raise RecordError(feed.key, f"this record is {old_key}, and the fixed version must keep that {feed.key}")


def replay_record(conn: sqlite3.Connection, quarantine_id: int, content: str, header: str | None = None) -> dict:
    """Try the edited record. If it loads, mark the original resolved and update every total."""
    content = one_line(content, "The record")
    with transaction(conn):
        row = conn.execute("SELECT q.*, r.header FROM quarantine q JOIN raw_records r ON r.id = q.raw_id WHERE q.id = ?",
                           (quarantine_id,)).fetchone()
        if row is None:
            raise DemoError("There is no set-aside record with that number", 404)
        if row["status"] == "resolved":
            raise DemoError("This record is already fixed", 409)
        attempts = conn.execute("SELECT COUNT(*) FROM replays").fetchone()[0]
        if attempts >= config.MAX_REPLAYS:
            raise DemoError("This demo has reached its limit of replays. Reset the demo data to start again.", 429)
        if row["header"] is not None:   # a CSV record needs its column names
            header = one_line(header or row["header"], "The list of column names")
        else:
            header = None

        before = total_cents(conn)
        feed = feed_for(row["source_file"])
        raw_id = save_raw(conn, f"fix of set-aside record {quarantine_id}: {feed.file_name}", attempts + 1, header, content)
        new_key = visible_key(feed, header, content)
        try:
            check_same_record(feed, row, content, new_key)
            outcome = try_line(conn, feed, header, content, raw_id)
            if outcome == "skipped" and row["record_key"] and new_key != row["record_key"]:
                raise RecordError(feed.key, f"this is a copy of {new_key}, which is already loaded, so it does not "
                                            f"fix {row['record_key']}")
            reason = "The record was loaded." if outcome == "loaded" else "It now matches a record we already had."
            conn.execute("UPDATE quarantine SET status = 'resolved', resolution = ? WHERE id = ?", (reason, quarantine_id))
            repair_carriers(conn)
            rebuild_exceptions(conn)
        except RecordError as error:
            outcome, reason = "failed", error.reason
        conn.execute("INSERT INTO replays (quarantine_id, replayed_at, outcome, reason, raw_id) VALUES (?, ?, ?, ?, ?)",
                     (quarantine_id, now_text(), outcome, reason, raw_id))
        return {"outcome": outcome, "reason": reason, "total_before_cents": before, "total_after_cents": total_cents(conn)}
