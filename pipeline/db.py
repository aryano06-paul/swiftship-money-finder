"""The database: tables, connections and transactions.

Uniqueness is enforced here, by the database itself, so a mistake in the loading
code still cannot create duplicates.
"""

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

SCHEMA = """
-- Every line exactly as it arrived.
CREATE TABLE IF NOT EXISTS raw_records (
    id            INTEGER PRIMARY KEY,
    source_file   TEXT NOT NULL,
    line_number   INTEGER NOT NULL,
    header        TEXT,                 -- the CSV column names, empty for JSON
    content       TEXT NOT NULL,
    content_hash  TEXT NOT NULL,
    arrived_at    TEXT NOT NULL,
    UNIQUE (source_file, line_number, content_hash)
);
CREATE TABLE IF NOT EXISTS orders (
    order_id         TEXT PRIMARY KEY,
    customer_name    TEXT NOT NULL,
    tier             TEXT NOT NULL CHECK (tier IN ('Enterprise', 'Standard')),
    carrier_received TEXT,              -- what the order file said, may be empty
    carrier_code     TEXT NOT NULL,     -- after repair, or UNKNOWN
    service_level    TEXT NOT NULL,
    value_cents      INTEGER NOT NULL,  -- in the order's own currency
    currency         TEXT NOT NULL,
    promised_date    TEXT NOT NULL,
    status           TEXT NOT NULL,
    fingerprint      TEXT NOT NULL,     -- hash of the cleaned values, to compare repeats
    raw_id           INTEGER NOT NULL REFERENCES raw_records(id)
);
CREATE TABLE IF NOT EXISTS tracking_events (
    event_id     TEXT PRIMARY KEY,
    order_id     TEXT NOT NULL,         -- may match no order: that is an orphan
    carrier_code TEXT NOT NULL,
    status       TEXT NOT NULL,
    event_time   TEXT NOT NULL,         -- UTC
    received_at  TEXT NOT NULL,         -- UTC
    fingerprint  TEXT NOT NULL,
    raw_id       INTEGER NOT NULL REFERENCES raw_records(id)
);
CREATE INDEX IF NOT EXISTS idx_events_order ON tracking_events(order_id);
CREATE TABLE IF NOT EXISTS billing_records (
    record_id    TEXT PRIMARY KEY,
    record_type  TEXT NOT NULL CHECK (record_type IN ('carrier_charge', 'refund_claim')),
    order_id     TEXT NOT NULL,         -- may match no order: that is an orphan
    carrier_code TEXT NOT NULL,
    amount_cents INTEGER NOT NULL,      -- in the bill's own currency
    currency     TEXT NOT NULL,
    record_date  TEXT NOT NULL,
    fingerprint  TEXT NOT NULL,
    raw_id       INTEGER NOT NULL REFERENCES raw_records(id)
);
CREATE INDEX IF NOT EXISTS idx_bills_order ON billing_records(order_id);
CREATE TABLE IF NOT EXISTS rate_card (
    rate_key      TEXT PRIMARY KEY,     -- carrier and service level together
    carrier_code  TEXT NOT NULL,
    service_level TEXT NOT NULL,
    rate_cents    INTEGER NOT NULL,     -- USD
    fingerprint   TEXT NOT NULL,
    raw_id        INTEGER NOT NULL REFERENCES raw_records(id)
);
-- Records we could not read, or that contradict one we already hold.
CREATE TABLE IF NOT EXISTS quarantine (
    id             INTEGER PRIMARY KEY,
    source_file    TEXT NOT NULL,
    line_number    INTEGER NOT NULL,
    content        TEXT NOT NULL,
    content_hash   TEXT NOT NULL,
    record_key     TEXT,                -- the record's own ID, when we can see one
    field          TEXT NOT NULL,
    reason         TEXT NOT NULL,
    quarantined_at TEXT NOT NULL,
    raw_id         INTEGER NOT NULL REFERENCES raw_records(id),
    status         TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'resolved')),
    resolution     TEXT NOT NULL DEFAULT '',   -- how it was resolved
    UNIQUE (source_file, content_hash, reason)   -- the same line may fail for a different reason later
);
-- Every attempt to fix a quarantined record. The original stays in quarantine and raw_records.
CREATE TABLE IF NOT EXISTS replays (
    id            INTEGER PRIMARY KEY,
    quarantine_id INTEGER NOT NULL REFERENCES quarantine(id),
    replayed_at   TEXT NOT NULL,
    outcome       TEXT NOT NULL CHECK (outcome IN ('loaded', 'skipped', 'failed')),
    reason        TEXT NOT NULL,        -- why it failed, or what happened
    raw_id        INTEGER NOT NULL REFERENCES raw_records(id)   -- the edited version
);
-- One row per file per run. For every row: read = loaded + skipped + quarantined.
CREATE TABLE IF NOT EXISTS load_log (
    id                 INTEGER PRIMARY KEY,
    source_file        TEXT NOT NULL,
    loaded_at          TEXT NOT NULL,
    records_read       INTEGER NOT NULL,
    records_loaded     INTEGER NOT NULL,
    records_skipped    INTEGER NOT NULL,
    records_quarantined INTEGER NOT NULL,
    note               TEXT NOT NULL DEFAULT '',
    CHECK (records_read = records_loaded + records_skipped + records_quarantined)
);
-- Missing carrier codes we filled in, and the evidence.
CREATE TABLE IF NOT EXISTS repairs (
    order_id  TEXT PRIMARY KEY,
    field     TEXT NOT NULL,
    new_value TEXT NOT NULL,
    evidence  TEXT NOT NULL
);
-- Every decision a person took. Rows are only added, never changed.
CREATE TABLE IF NOT EXISTS audit_log (
    id           INTEGER PRIMARY KEY,
    acted_at     TEXT NOT NULL,
    exception_id TEXT NOT NULL,          -- exception IDs stay the same when the table is rebuilt
    rule         TEXT NOT NULL,          -- if the record later breaks a different rule, that is a new problem
    action       TEXT NOT NULL,
    old_status   TEXT NOT NULL,
    new_status   TEXT NOT NULL,
    note         TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_audit_exception ON audit_log(exception_id);
-- Rebuilt from scratch on every run by reconcile.py.
CREATE TABLE IF NOT EXISTS exceptions (
    id           TEXT PRIMARY KEY,
    type         TEXT NOT NULL,
    rule         TEXT NOT NULL,
    order_id     TEXT NOT NULL,
    carrier_code TEXT NOT NULL,
    tier         TEXT,                  -- empty when there is no order
    amount_cents INTEGER NOT NULL CHECK (amount_cents >= 0),
    money_group  TEXT NOT NULL CHECK (money_group IN ('lost', 'claim_back', 'prevent', 'review')),
    problem      TEXT NOT NULL,         -- a few words for the list
    explanation  TEXT NOT NULL,         -- one or two plain sentences
    calculation  TEXT NOT NULL,         -- JSON list of readable steps
    inputs       TEXT NOT NULL,         -- JSON of the values the rule used
    sources      TEXT NOT NULL          -- JSON list of the records it came from
);
"""


def connect(path: Path | str) -> sqlite3.Connection:
    """Open the database and make sure every table exists."""
    # isolation_level=None means nothing is hidden: transactions start and end
    # only where the code says so. The web server may move one request between threads,
    # so the thread check is off; each request still has its own connection.
    conn = sqlite3.connect(path, isolation_level=None, timeout=15, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    if conn.execute("SELECT COUNT(*) FROM sqlite_master WHERE name = 'exceptions'").fetchone()[0] == 0:
        conn.executescript(SCHEMA)
    return conn


@contextmanager
def transaction(conn: sqlite3.Connection) -> Iterator[None]:
    """All or nothing: if anything inside fails, no change is kept.

    Inside another transaction this simply joins it, so the outer one decides.
    """
    if conn.in_transaction:
        yield
        return
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    conn.execute("COMMIT")
