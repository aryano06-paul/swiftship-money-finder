"""Nothing crashes, nothing duplicates, nothing disappears."""

import json

import pytest

import config
from conftest import MANIFEST, event, load, order
from pipeline import ingest

DATA_TABLES = ["raw_records", "orders", "tracking_events", "billing_records", "rate_card", "quarantine"]


def table_counts(conn) -> dict[str, int]:
    return {table: conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] for table in DATA_TABLES}


def test_loading_twice_changes_nothing_but_the_log(seeded):
    before = table_counts(seeded)
    ingest.load_folder(seeded, config.SEED_DIR)
    assert table_counts(seeded) == before
    assert seeded.execute("SELECT COUNT(*) FROM load_log").fetchone()[0] == 8


def test_every_line_is_accounted_for(seeded):
    for row in seeded.execute("SELECT * FROM load_log"):
        lines = (config.SEED_DIR / row["source_file"]).read_text(encoding="utf-8").strip().split("\n")
        expected = len(lines) - (1 if row["source_file"].endswith(".csv") else 0)
        assert row["records_read"] == expected
        assert row["records_read"] == row["records_loaded"] + row["records_skipped"] + row["records_quarantined"]


def test_quarantine_holds_exactly_the_planted_records(seeded):
    expected = {(f["file"], f["record_id"]): f["expected"] for f in MANIFEST["faults"]
                if f["fault"].startswith(("unreadable", "conflicting"))}
    found = {(row["source_file"], row["record_key"] or ""): row["reason"]
             for row in seeded.execute("SELECT * FROM quarantine")}
    assert found.keys() == expected.keys()
    for key, reason in found.items():
        assert expected[key] in reason


def test_raw_records_are_kept_exactly(seeded):
    for name in ("orders.csv", "tracking_events.jsonl", "billing.csv"):
        lines = (config.SEED_DIR / name).read_text(encoding="utf-8").split("\n")
        for row in seeded.execute("SELECT * FROM raw_records WHERE source_file = ?", (name,)):
            assert row["content"] == lines[row["line_number"] - 1]


def test_same_values_in_another_format_is_a_repeat_not_a_conflict(empty):
    load(empty, [order(value="1000.00", promised="2026-12-10"), order(value="1,000.00", promised="10/12/2026")])
    assert table_counts(empty)["orders"] == 1
    assert table_counts(empty)["quarantine"] == 0


def test_a_webhook_sent_again_later_is_a_repeat(empty):
    load(empty, [], [event(received="2026-12-10T10:05:00Z"), event(received="2026-12-10T11:00:00Z")])
    assert table_counts(empty)["quarantine"] == 0


def test_carrier_repair_needs_both_feeds_to_agree(seeded):
    ingest.repair_carriers(seeded)
    repaired = dict(seeded.execute("SELECT order_id, new_value FROM repairs").fetchall())
    assert repaired == {f["record_id"]: f["expected"] for f in MANIFEST["faults"]
                        if f["fault"] == "missing carrier, repairable"}
    unknown = [row[0] for row in seeded.execute("SELECT order_id FROM orders WHERE carrier_code = 'UNKNOWN'")]
    assert unknown == [f["record_id"] for f in MANIFEST["faults"] if f["fault"] == "missing carrier, not repairable"]


def test_a_crash_keeps_nothing_from_that_file(empty, monkeypatch):
    calls = []

    def crash_on_third(*args):
        calls.append(1)
        if len(calls) == 3:
            raise RuntimeError("power cut")
        return 1
    monkeypatch.setattr(ingest, "try_line", lambda *a: (crash_on_third(), "loaded")[1])
    with pytest.raises(RuntimeError):
        ingest.load_text(empty, "orders", (config.SEED_DIR / "orders.csv").read_text(encoding="utf-8"))
    assert table_counts(empty)["raw_records"] == 0
    assert empty.execute("SELECT COUNT(*) FROM load_log").fetchone()[0] == 0


@pytest.mark.parametrize("line, reason", [
    ('ORD-5,"Broken Co,Standard', "broken quote"),
    ("ORD-5,Short Co", "2 columns but the file has 9"),
    ("ORD-5,B\ufffdd,Standard,NORTHLINE,ground,10,USD,2026-12-10,Complete", "not valid UTF-8"),
    (order("ORD-5", tier="Gold"), "is not Enterprise or Standard"),
    (order("ORD-5", status="Lost"), "is not an order status we know"),
])
def test_a_bad_line_does_not_harm_its_neighbours(empty, line, reason):
    load(empty, [order("ORD-1"), line, order("ORD-2")])
    assert table_counts(empty)["orders"] == 2
    assert reason in empty.execute("SELECT reason FROM quarantine").fetchone()[0]


@pytest.mark.parametrize("line", ["[1, 2]", '"text"', "null", "[" * 5000, json.dumps({"event_id": {"a": 1}})])
def test_strange_json_is_quarantined(empty, line):
    load(empty, [], [line, event()])
    assert table_counts(empty)["tracking_events"] == 1
    assert table_counts(empty)["quarantine"] == 1


def test_an_empty_file_is_fine(empty):
    assert ingest.load_text(empty, "orders", "").read == 0
    assert ingest.load_text(empty, "tracking", "\n\n").read == 0


def test_the_database_itself_refuses_duplicates(seeded):
    import sqlite3
    for table in DATA_TABLES:
        row = seeded.execute(f"SELECT * FROM {table} LIMIT 1").fetchone()
        columns = [name for name in row.keys() if name != "id"]
        with pytest.raises(sqlite3.IntegrityError):
            seeded.execute(f"INSERT INTO {table} ({', '.join(columns)}) VALUES ({', '.join('?' * len(columns))})",
                           [row[name] for name in columns])
