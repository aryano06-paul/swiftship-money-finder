"""Stretch 2: the dirty feed, renamed columns and the reset button."""

import pytest

from conftest import RATES
from pipeline import db, ingest
from pipeline.replay import DemoError, replay_record
from pipeline.run import build
from pipeline.simulate import batch_count, demo_state, push_next_batch, reset_demo
from pipeline.summary import summarize


@pytest.fixture
def built(empty):
    build(empty)
    return empty


def by_file(answer) -> dict[str, tuple]:
    return {f["file"]: (f["read"], f["loaded"], f["skipped"], f["quarantined"]) for f in answer["files"]}


def exception(conn, key):
    row = conn.execute("SELECT rule, amount_cents FROM exceptions WHERE id = ?", (key,)).fetchone()
    return tuple(row) if row else None


def test_batch_1_has_a_renamed_column_we_know(built):
    answer = push_next_batch(built)
    assert by_file(answer) == {"orders.csv": (4, 2, 1, 1), "tracking_events.jsonl": (5, 4, 1, 0), "billing.csv": (3, 2, 0, 1)}
    assert answer["files"][0]["notes"] == ['column "delivery_promise" was read as "promised_date"']
    log = built.execute("SELECT note FROM load_log WHERE source_file = 'demo batch 1: orders.csv'").fetchone()[0]
    assert "delivery_promise" in log
    # 2 days late: 2400.00 x 5% x 2 = 240.00. Billed 285.00 against 242.00 = 43.00
    assert exception(built, "SLA-ORD-2001") == ("late_delivered", 24000)
    assert exception(built, "OVR-INV-4002") == ("above_contract", 4300)
    assert answer["total_after_cents"] - answer["total_before_cents"] == 24000 + 4300


def test_batch_2_has_a_column_nobody_agreed_on(built):
    push_next_batch(built)
    answer = push_next_batch(built)
    assert by_file(answer)["orders.csv"] == (2, 0, 0, 2)
    assert any('no "promised_date" column' in r["reason"] and '"eta_window"' in r["reason"] for r in answer["set_aside"])
    # The stuck package ORD-1037 was delivered, on time, so its $422.00 is no longer at risk.
    assert exception(built, "STL-ORD-1037") is None


def test_a_record_with_an_unknown_column_can_be_fixed_by_renaming_it(built):
    push_next_batch(built)
    push_next_batch(built)
    row = built.execute("SELECT q.id, q.content, r.header FROM quarantine q JOIN raw_records r ON r.id = q.raw_id "
                        "WHERE q.content LIKE 'ORD-2011%'").fetchone()
    answer = replay_record(built, row["id"], row["content"], row["header"].replace("eta_window", "promised_date"))
    assert answer["outcome"] == "loaded"
    # Promised 27 Dec, not delivered on 30 Dec: 1850.00 x 5% x 3 = 277.50
    assert exception(built, "SLA-ORD-2011") == ("late_not_delivered", 27750)


def test_batch_3_and_then_the_limit(built):
    for _ in range(batch_count()):
        answer = push_next_batch(built)
    assert by_file(answer) == {"orders.csv": (3, 2, 0, 1), "tracking_events.jsonl": (3, 1, 0, 2), "billing.csv": (3, 2, 0, 1)}
    # 2 days late: 3000.00 EUR = 3300.00 USD, x 10% = 330.00. Second bill 210.00 EUR = 231.00
    assert exception(built, "SLA-ORD-2021") == ("late_delivered", 33000)
    assert exception(built, "OVR-INV-4022") == ("extra_bill", 23100)
    with pytest.raises(DemoError) as caught:
        push_next_batch(built)
    assert caught.value.status == 429


def test_every_record_is_accounted_for(built):
    for _ in range(batch_count()):
        push_next_batch(built)
    for row in built.execute("SELECT * FROM load_log"):
        assert row["records_read"] == row["records_loaded"] + row["records_skipped"] + row["records_quarantined"]


def test_reset_brings_back_the_original_data(built, tmp_path):
    live = db.connect(tmp_path / "live.db")
    build(live)
    push_next_batch(live)
    replay_record(live, 1, "ORD-1061,Fernhollow Tea,Standard,QUICKHAUL,ground,420.00,USD,2026-12-31,Processing")
    assert demo_state(live)["batches"] == 1 and demo_state(live)["fixes"] == 1
    reset_demo(live)
    assert summarize(live) == summarize(built)
    assert demo_state(live) == {"batches": 0, "max_batches": 3, "fixes": 0, "actions": 0}
    live.close()


def test_an_alias_never_overrides_the_real_column(empty):
    header = "order_id,customer_name,tier,carrier_code,service_level,order_value,currency,promised_date,status,delivery_promise"
    ingest.load_text(empty, "rate_card", RATES)
    ingest.load_text(empty, "orders", header + "\nORD-1,Co,Standard,NORTHLINE,ground,10,USD,2026-12-20,Complete,2026-12-01")
    assert empty.execute("SELECT promised_date FROM orders").fetchone()[0] == "2026-12-20"


def test_renamed_fields_also_work_in_json(empty):
    ingest.load_text(empty, "tracking", '{"event_id": "EV-1", "order_id": "ORD-1", "carrier": "NORTHLINE", "status": "Delivered", '
                                        '"event_time": "2026-12-10T10:00:00Z", "received_at": "2026-12-10T10:00:00Z"}')
    assert empty.execute("SELECT carrier_code FROM tracking_events").fetchone()[0] == "NORTHLINE"
