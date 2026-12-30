"""The public demo: push a small messy batch through the normal intake code, or start again.

The batches are ordinary files in seed/demo_batches/1, 2 and 3. There are only that many,
so visitors cannot fill the database.
"""

import sqlite3

import config
from pipeline import db
from pipeline.ingest import FEEDS, load_text
from pipeline.replay import DemoError, total_cents
from pipeline.run import build, refresh

DEMO_FEEDS = ["orders", "tracking", "billing"]


def batch_count() -> int:
    return len([folder for folder in config.DEMO_DIR.iterdir() if folder.is_dir()])


def batches_loaded(conn: sqlite3.Connection) -> int:
    """The load log already records every batch, so it is also our counter."""
    return conn.execute("SELECT COUNT(*) FROM load_log WHERE source_file LIKE 'demo batch %: orders.csv'").fetchone()[0]


def demo_state(conn: sqlite3.Connection) -> dict:
    """Has anyone changed the original sample data?"""
    fixes = conn.execute("SELECT COUNT(*) FROM replays WHERE outcome <> 'failed'").fetchone()[0]
    actions = conn.execute("SELECT COUNT(*) FROM audit_log").fetchone()[0]
    return {"batches": batches_loaded(conn), "max_batches": batch_count(), "fixes": fixes, "actions": actions}


def push_next_batch(conn: sqlite3.Connection) -> dict:
    """Load the next batch and report what happened to every record."""
    number, limit = batches_loaded(conn) + 1, batch_count()
    if number > limit:
        raise DemoError(f"All {limit} demo batches are loaded. Reset the demo data to start again.", 429)
    before = total_cents(conn)
    last_quarantined = conn.execute("SELECT COALESCE(MAX(id), 0) FROM quarantine").fetchone()[0]
    files = []
    with db.transaction(conn):   # the whole batch or nothing, so a failure cannot leave half a batch behind
        for kind in DEMO_FEEDS:
            name = FEEDS[kind].file_name
            text = (config.DEMO_DIR / str(number) / name).read_text(encoding="utf-8")
            result = load_text(conn, kind, text, source=f"demo batch {number}: {name}")
            files.append({"file": name, "read": result.read, "loaded": result.loaded, "skipped": result.skipped,
                          "quarantined": result.quarantined, "notes": result.notes})
        refresh(conn)
    set_aside = conn.execute("SELECT record_key, reason FROM quarantine WHERE id > ? ORDER BY id", (last_quarantined,))
    return {"batch": number, "max_batches": limit, "files": files, "set_aside": [dict(row) for row in set_aside],
            "total_before_cents": before, "total_after_cents": total_cents(conn)}


def reset_demo(conn: sqlite3.Connection) -> None:
    """Build a clean copy in memory, then copy it over the live one in a single step."""
    fresh = db.connect(":memory:")
    build(fresh)
    fresh.backup(conn)
    fresh.close()
