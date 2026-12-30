"""Load the files safely: nothing crashes, nothing duplicates, nothing disappears.

For each line: save it raw, try to clean it, then store it, skip it as a repeat,
or set it aside in quarantine with the reason.
"""

import csv
import hashlib
import json
import re
import sqlite3
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

import config
from pipeline.db import transaction
from pipeline.normalize import (RecordError, parse_carrier, parse_cents, parse_choice, parse_currency, parse_date,
                                parse_id, parse_past_date, parse_past_time, required_text)


@dataclass
class LoadResult:
    """What happened to one file. Always: read = loaded + skipped + quarantined."""
    source_file: str
    read: int = 0
    loaded: int = 0
    skipped: int = 0
    quarantined: int = 0
    notes: list[str] = field(default_factory=list)


@dataclass
class Feed:
    """How to read one kind of file."""
    file_name: str
    table: str
    key: str                              # the column that must be unique
    columns: list[str]
    clean: Callable[[dict], dict]
    ignore_in_comparison: tuple[str, ...] = ()


# ---- cleaning one record of each kind ----------------------------------------

def clean_order(row: dict) -> dict:
    currency = parse_currency("currency", row.get("currency"))
    carrier = parse_carrier("carrier_code", row.get("carrier_code"))
    return {
        "order_id": parse_id("order_id", row.get("order_id")),
        "customer_name": required_text("customer_name", row.get("customer_name")),
        "tier": parse_choice("tier", row.get("tier"), list(config.PENALTY_PER_DAY), "Enterprise or Standard"),
        "carrier_received": carrier,
        "carrier_code": carrier or "UNKNOWN",
        "service_level": parse_choice("service_level", row.get("service_level"), config.SERVICE_LEVELS,
                                      "a service level we know"),
        "value_cents": parse_cents("order_value", row.get("order_value"), currency),
        "currency": currency,
        "promised_date": parse_date("promised_date", row.get("promised_date")).isoformat(),
        "status": parse_choice("status", row.get("status"), config.ORDER_STATUSES, "an order status we know"),
    }


def clean_event(row: dict) -> dict:
    return {
        "event_id": parse_id("event_id", row.get("event_id")),
        "order_id": parse_id("order_id", row.get("order_id")),
        "carrier_code": parse_carrier("carrier_code", row.get("carrier_code")) or "UNKNOWN",
        "status": parse_choice("status", row.get("status"), config.DELIVERY_SEQUENCE, "a tracking status we know"),
        "event_time": parse_past_time("event_time", row.get("event_time")).isoformat(),
        "received_at": parse_past_time("received_at", row.get("received_at")).isoformat(),
    }


def clean_bill(row: dict) -> dict:
    currency = parse_currency("currency", row.get("currency"))
    return {
        "record_id": parse_id("record_id", row.get("record_id")),
        "record_type": parse_choice("record_type", row.get("record_type"), ["carrier_charge", "refund_claim"],
                                    "a carrier charge or a refund claim"),
        "order_id": parse_id("order_id", row.get("order_id")),
        "carrier_code": parse_carrier("carrier_code", row.get("carrier_code")) or "UNKNOWN",
        "amount_cents": parse_cents("amount", row.get("amount"), currency),
        "currency": currency,
        "record_date": parse_past_date("record_date", row.get("record_date")).isoformat(),
    }


def clean_rate(row: dict) -> dict:
    carrier = parse_carrier("carrier_code", row.get("carrier_code"))
    if carrier is None:
        raise RecordError("carrier_code", "carrier_code is missing")
    service = parse_choice("service_level", row.get("service_level"), config.SERVICE_LEVELS, "a service level we know")
    return {
        "rate_key": f"{carrier}|{service}", "carrier_code": carrier, "service_level": service,
        "rate_cents": parse_cents("contracted_rate_usd", row.get("contracted_rate_usd"), "USD"),
    }


FEEDS = {
    "rate_card": Feed("rate_card.csv", "rate_card", "rate_key",
                      ["carrier_code", "service_level", "contracted_rate_usd"], clean_rate),
    "orders": Feed("orders.csv", "orders", "order_id",
                   ["order_id", "customer_name", "tier", "carrier_code", "service_level", "order_value", "currency",
                    "promised_date", "status"], clean_order),
    # A webhook sent again arrives later, so the arrival time does not make it different.
    "tracking": Feed("tracking_events.jsonl", "tracking_events", "event_id",
                     ["event_id", "order_id", "carrier_code", "status", "event_time", "received_at"], clean_event,
                     ignore_in_comparison=("received_at",)),
    "billing": Feed("billing.csv", "billing_records", "record_id",
                    ["record_id", "record_type", "order_id", "carrier_code", "amount", "currency", "record_date"],
                    clean_bill),
}


# ---- reading lines ---------------------------------------------------------

def is_csv(feed: Feed) -> bool:
    return feed.file_name.endswith(".csv")


def read_csv_line(line: str) -> list[str]:
    """Each physical line is one record, so a stray quote cannot swallow the next rows."""
    try:
        return next(csv.reader([line], strict=True))
    except csv.Error as error:
        if "field limit" in str(error):
            raise RecordError("whole line", "a value on the line is far too long") from None
        raise RecordError("whole line", "the line has a broken quote, so its columns cannot be told apart") from None


def known_names(names: list[str], feed: Feed) -> tuple[list[str], list[str]]:
    """Replace agreed alternative column names. Returns the new names and a note for each change."""
    result, notes = [], []
    for name in (raw.strip() for raw in names):
        wanted = config.COLUMN_ALIASES.get(name)
        if wanted in feed.columns and wanted not in names:
            notes.append(f'column "{name}" was read as "{wanted}"')
            name = wanted
        elif name not in feed.columns:
            notes.append(f'column "{name}" is not one we know')
        result.append(name)
    return result, notes


def check_no_repeats(names: list[str], word: str) -> None:
    """With two columns of the same name we cannot know which one is right."""
    for name in names:
        if names.count(name) > 1:
            raise RecordError(name, f'there are two {word}s for "{name}", so we cannot tell which one is right')


def header_notes(feed: Feed, header: str | None) -> list[str]:
    """What the load log should say about this file's column names."""
    if not header:
        return []
    try:
        return known_names(read_csv_line(header), feed)[1]
    except RecordError as error:
        return [error.reason]


def parse_line(feed: Feed, header: str | None, line: str) -> dict:
    """Split one line into named fields."""
    if "\ufffd" in line or "\x00" in line or show_bad_bytes(line) != line:
        raise RecordError("whole line", "the line contains characters that are not valid UTF-8 text")
    if is_csv(feed):
        names, _ = known_names(read_csv_line(header or ""), feed)
        missing = [name for name in feed.columns if name not in names]
        if missing:
            unknown = [f'"{name}"' for name in names if name not in feed.columns]
            hint = f". It has a column we do not know: {', '.join(unknown)}" if unknown else ""
            raise RecordError(missing[0], f'the file has no "{missing[0]}" column{hint}')
        check_no_repeats(names, "column")
        values = read_csv_line(line)
        if len(values) != len(names):
            raise RecordError("whole line", f"the line has {len(values)} columns but the file has {len(names)}")
        if known_names(values, feed)[0] == names:
            raise RecordError("whole line", "the line repeats the column names and holds no data")
        return dict(zip(names, values))
    try:
        # Pairs, not a dict: a dict would silently keep only the last of two fields with the same name.
        row = json.loads(line, object_pairs_hook=lambda pairs: pairs)
    except (ValueError, RecursionError):
        raise RecordError("whole line", "the line is damaged: it is not valid JSON") from None
    if not line.lstrip().startswith("{"):
        raise RecordError("whole line", "the line is valid JSON but not a record with named fields")
    names, _ = known_names([name for name, _ in row], feed)
    check_no_repeats(names, "field")
    return dict(zip(names, (value for _, value in row)))


def show_bad_bytes(text: str) -> str:
    """load_folder marks bytes that are not UTF-8. Write them as \\xe9, so nothing is lost and people can see them."""
    return text.encode("utf-8", "surrogateescape").decode("utf-8", "backslashreplace")


def split_file(feed: Feed, text: str) -> tuple[str | None, Iterator[tuple[int, str]]]:
    """Return the CSV header (or None) and the numbered data lines. Blank lines are not records."""
    # Windows, Linux and old Mac files end their lines differently.
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    lines = list(enumerate(text.split("\n"), start=1))
    lines = [(number, line) for number, line in lines if line.strip()]
    if is_csv(feed):
        header = lines[0][1] if lines else ""
        return header, iter(lines[1:])
    return None, iter(lines)


def now_text() -> str:
    """The real clock, used only to note when a file was loaded. Never in a calculation."""
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


# ---- storing ----------------------------------------------------------------

def save_raw(conn: sqlite3.Connection, source: str, number: int, header: str | None, line: str) -> int:
    # The column names are part of the identity: the same line under a corrected header is new.
    where = (source, number, sha256(f"{header or ''}\n{line}"))
    conn.execute(
        "INSERT OR IGNORE INTO raw_records (source_file, line_number, content_hash, header, content, arrived_at) "
        "VALUES (?, ?, ?, ?, ?, ?)", (*where, header, line, now_text()))
    return conn.execute("SELECT id FROM raw_records WHERE source_file = ? AND line_number = ? AND content_hash = ?",
                        where).fetchone()[0]


def store_clean(conn: sqlite3.Connection, feed: Feed, clean: dict, raw_id: int) -> str:
    """Insert a clean record. Returns 'loaded', or 'skipped' for an identical repeat."""
    compared = {name: value for name, value in clean.items() if name not in feed.ignore_in_comparison}
    fingerprint = sha256(json.dumps(compared, sort_keys=True))
    columns = [*clean, "fingerprint", "raw_id"]
    marks = ", ".join("?" for _ in columns)
    # Table and column names come from FEEDS above, never from the data.
    added = conn.execute(f"INSERT INTO {feed.table} ({', '.join(columns)}) VALUES ({marks}) "
                         f"ON CONFLICT ({feed.key}) DO NOTHING", [*clean.values(), fingerprint, raw_id]).rowcount
    if added:
        return "loaded"
    existing = conn.execute(f"SELECT fingerprint FROM {feed.table} WHERE {feed.key} = ?",
                            (clean[feed.key],)).fetchone()[0]
    if existing == fingerprint:
        return "skipped"
    raise RecordError(feed.key, f"conflicting duplicate: {clean[feed.key]} was already loaded with different "
                                "contents, so we kept the first one")


def try_line(conn: sqlite3.Connection, feed: Feed, header: str | None, line: str, raw_id: int) -> str:
    """The one path every record takes. Raises RecordError if it must be set aside."""
    try:
        clean = feed.clean(parse_line(feed, header, line))
    except RecordError:
        raise
    except Exception as error:   # a surprise in one record must never stop the whole file
        raise RecordError("whole line", f"the record could not be read ({type(error).__name__})") from error
    return store_clean(conn, feed, clean, raw_id)


def visible_key(feed: Feed, header: str | None, line: str) -> str | None:
    """The record's own ID, if we can still see it in an unreadable record."""
    try:
        if is_csv(feed):
            names, _ = known_names(read_csv_line(header or ""), feed)
            value = dict(zip(names, read_csv_line(line))).get(feed.key)
        else:
            value = parse_line(feed, header, line).get(feed.key)
    except RecordError:   # too damaged to split, so look for the ID in the text itself
        found = re.search(rf'"{feed.key}"\s*:\s*"([^"]+)"', line)
        value = found.group(1) if found else None
    visible = "".join(char for char in str(value or "") if char.isprintable())
    try:
        return parse_id(feed.key, visible)
    except RecordError:   # this is only a label, so any problem simply means "no label"
        return None


def set_aside(conn: sqlite3.Connection, source: str, number: int, line: str, key: str | None, error: RecordError,
              raw_id: int) -> str:
    """Add to quarantine. If this exact record is already there, count it as skipped."""
    added = conn.execute(
        "INSERT INTO quarantine (source_file, line_number, content, content_hash, record_key, field, reason, "
        "quarantined_at, raw_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT (source_file, content_hash, reason) DO NOTHING",
        (source, number, line, sha256(line), key, error.field, error.reason, now_text(), raw_id)).rowcount
    return "quarantined" if added else "skipped"


def resolve_earlier_failures(conn: sqlite3.Connection, feed: Feed, key: str | None) -> None:
    """A good version of this record arrived, so its earlier unreadable version needs no more work."""
    conn.execute("UPDATE quarantine SET status = 'resolved', resolution = 'A readable version of this record arrived later.' "
                 "WHERE status = 'open' AND record_key = ? AND field <> ? AND source_file LIKE ?",
                 (key, feed.key, f"%{feed.file_name}"))


def load_text(conn: sqlite3.Connection, kind: str, text: str, source: str | None = None) -> LoadResult:
    """Load one whole file in one transaction, so a crash cannot leave it half-loaded."""
    feed = FEEDS[kind]
    result = LoadResult(source or feed.file_name)
    header, lines = split_file(feed, text)
    header = show_bad_bytes(header) if header is not None else None
    result.notes = header_notes(feed, header)
    with transaction(conn):
        for number, line in lines:
            readable = show_bad_bytes(line)
            raw_id = save_raw(conn, result.source_file, number, header, readable)
            try:
                outcome = try_line(conn, feed, header, line, raw_id)
                if outcome == "loaded":
                    resolve_earlier_failures(conn, feed, visible_key(feed, header, line))
            except RecordError as error:
                outcome = set_aside(conn, result.source_file, number, readable, visible_key(feed, header, readable), error,
                                    raw_id)
            result.read += 1
            setattr(result, outcome, getattr(result, outcome) + 1)
        conn.execute(
            "INSERT INTO load_log (source_file, loaded_at, records_read, records_loaded, records_skipped, "
            "records_quarantined, note) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (result.source_file, now_text(), result.read, result.loaded, result.skipped, result.quarantined,
             "; ".join(result.notes)))
    return result


def load_folder(conn: sqlite3.Connection, folder: Path) -> list[LoadResult]:
    """Load the four files. Bytes that are not UTF-8 are marked, not fatal."""
    missing = [feed.file_name for feed in FEEDS.values() if not (folder / feed.file_name).is_file()]
    if missing:   # check first, so we never compare half of the systems
        raise FileNotFoundError(f"Nothing was loaded, because these files are missing in {folder}: {', '.join(missing)}")
    results = []
    for kind, feed in FEEDS.items():
        text = (folder / feed.file_name).read_bytes().decode("utf-8-sig", errors="surrogateescape")
        results.append(load_text(conn, kind, text))
    return results


def repair_carriers(conn: sqlite3.Connection) -> None:
    """Fill a missing carrier only when tracking and billing agree on one carrier.

    Recalculated from scratch each time, because new records can change the evidence.
    """
    conn.execute("DELETE FROM repairs")
    for (order_id,) in conn.execute("SELECT order_id FROM orders WHERE carrier_received IS NULL").fetchall():
        tracking, billing = (
            {row[0] for row in conn.execute(f"SELECT DISTINCT carrier_code FROM {table} WHERE order_id = ?", (order_id,))}
            for table in ("tracking_events", "billing_records"))
        carrier = "UNKNOWN"
        if len(tracking) == 1 and tracking == billing and tracking != {"UNKNOWN"}:
            carrier = tracking.pop()
            conn.execute("INSERT INTO repairs VALUES (?, 'carrier_code', ?, ?)",
                         (order_id, carrier, "tracking and billing both name this carrier and no other"))
        conn.execute("UPDATE orders SET carrier_code = ? WHERE order_id = ?", (carrier, order_id))
