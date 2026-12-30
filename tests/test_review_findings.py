"""One test for every bug found in the strict review, so none of them can come back."""

import json

import pytest

import config
from conftest import bill, event, load, order
from pipeline import ingest
from pipeline.diagnose import dispute_email
from pipeline.replay import DemoError, replay_record
from pipeline.run import build, refresh

ORDER_COLUMNS = ",".join(ingest.FEEDS["orders"].columns)


def reasons(conn) -> list[str]:
    return [row[0] for row in conn.execute("SELECT reason FROM quarantine ORDER BY id")]


def count(conn, table: str) -> int:
    return conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]


@pytest.mark.parametrize("line", [
    '{"event_id": "EV-9", "order_id": "ORD\\ud800"}',                # half of a character pair
    '{"event_id": "EV-9", "order_id": ' + "9" * 5000 + "}",          # a number Python refuses to read
])
def test_a_strange_line_never_stops_the_file(empty, line):
    load(empty, [], [line, event()])
    assert count(empty, "tracking_events") == 1 and count(empty, "quarantine") == 1


def test_an_unexpected_error_in_one_record_is_quarantined(empty, monkeypatch):
    def surprise(row):
        raise ZeroDivisionError
    monkeypatch.setattr(ingest.FEEDS["orders"], "clean", surprise)
    load(empty, [order()])
    assert "could not be read (ZeroDivisionError)" in reasons(empty)[0]


def test_a_missing_file_loads_nothing(empty, tmp_path):
    (tmp_path / "orders.csv").write_text(ORDER_COLUMNS, encoding="utf-8")
    with pytest.raises(FileNotFoundError, match="billing.csv"):
        ingest.load_folder(empty, tmp_path)
    assert count(empty, "load_log") == 0


def test_an_interrupted_first_start_is_finished_by_the_next_one(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from app.main import app
    from pipeline import db
    conn = db.connect(tmp_path / "half.db")
    ingest.load_text(conn, "orders", (config.SEED_DIR / "orders.csv").read_text(encoding="utf-8"))
    conn.close()
    monkeypatch.setenv("SWIFTSHIP_DB", str(tmp_path / "half.db"))
    with TestClient(app) as client:
        assert client.get("/api/summary").json()["total_cents"] == 664470


@pytest.mark.parametrize("ending", ["\r", "\r\n", "\n"])
def test_every_kind_of_line_ending_works(empty, ending):
    result = ingest.load_text(empty, "orders", ending.join([ORDER_COLUMNS, order("ORD-1"), order("ORD-2")]))
    assert (result.read, result.loaded) == (2, 2)


def test_two_columns_with_one_name_are_not_guessed(empty):
    ingest.load_text(empty, "billing", "record_id,record_type,order_id,carrier_code,amount,currency,record_date,amount\n"
                                       "INV-1,carrier_charge,ORD-1,NORTHLINE,100,USD,2026-12-08,1")
    aliases = ORDER_COLUMNS.replace("promised_date", "delivery_promise") + ",promise_date"
    ingest.load_text(empty, "orders", aliases + "\n" + order() + ",2026-12-01")
    ingest.load_text(empty, "tracking", event()[:-1] + ', "order_id": "ORD-2"}')
    assert count(empty, "billing_records") + count(empty, "orders") + count(empty, "tracking_events") == 0
    assert [reason.split(",")[0] for reason in reasons(empty)] == [
        'there are two columns for "amount"', 'there are two columns for "promised_date"', 'there are two fields for "order_id"']


def test_a_scan_after_delivery_is_a_conflict_not_a_penalty(empty):
    load(empty, [order()], [event("EV-1", time="2026-12-09T10:00:00Z"), event("EV-2", "InTransit", "2026-12-10T10:00:00Z")])
    refresh(empty)
    assert [tuple(r) for r in empty.execute("SELECT rule, amount_cents FROM exceptions")] == [("update_after_delivery", 0)]


@pytest.mark.parametrize("line, reason", [
    (order("ORD\u200b-1"), "invisible character"), (ORDER_COLUMNS, "repeats the column names"),
    (order("NULL"), "order_id is missing"), (order("X" * 200000), "far too long"),
])
def test_reasons_are_clear(empty, line, reason):
    load(empty, [line])
    assert reason in reasons(empty)[0]


def test_an_unknown_time_zone_gets_an_example(empty):
    load(empty, [], [event(time="2026-12-10 10:00 IST")])
    assert "+05:30" in reasons(empty)[0]


def test_an_order_with_a_hidden_character_is_still_linked_to_its_bill(empty):
    load(empty, [order("ORD\u200b-1")], [], [bill()])
    refresh(empty)
    assert "order row was set aside" in empty.execute("SELECT explanation FROM exceptions").fetchone()[0]


def test_an_order_in_a_file_with_an_unknown_column_is_still_linked(empty):
    ingest.load_text(empty, "orders", ORDER_COLUMNS.replace("promised_date", "eta") + "\n" + order())
    load(empty, [], [event()])
    refresh(empty)
    assert "order row was set aside" in empty.execute("SELECT explanation FROM exceptions").fetchone()[0]


def test_a_replay_cannot_close_a_different_record(empty):
    build(empty)
    row = empty.execute("SELECT * FROM quarantine WHERE record_key = 'INV-3901'").fetchone()
    other = empty.execute("SELECT r.content FROM billing_records b JOIN raw_records r ON r.id = b.raw_id "
                          "WHERE b.record_id = 'INV-3050'").fetchone()[0]
    for text in (other, row["content"].replace("INV-3901", "INV-7777").replace("one hundred", "5")):
        answer = replay_record(empty, row["id"], text)
        assert answer["outcome"] == "failed" and "must keep that record_id" in answer["reason"]


def test_a_conflict_cannot_be_closed_with_a_copy_of_another_record(empty):
    build(empty)
    row = empty.execute("SELECT * FROM quarantine WHERE record_key = 'ORD-1057'").fetchone()
    other = empty.execute("SELECT r.content FROM orders o JOIN raw_records r ON r.id = o.raw_id "
                          "WHERE o.order_id = 'ORD-1001'").fetchone()[0]
    assert "copy of ORD-1001" in replay_record(empty, row["id"], other)["reason"]
    # A wrong ID is a real cause of a conflict, so giving the record its own ID is allowed.
    assert replay_record(empty, row["id"], row["content"].replace("ORD-1057", "ORD-1099"))["outcome"] == "loaded"


def test_a_replay_with_half_a_character_is_refused_politely(empty):
    build(empty)
    with pytest.raises(DemoError, match="invisible"):
        replay_record(empty, 1, "ORD\ud800")


def test_a_cancelled_order_that_was_collected_says_so(empty):
    load(empty, [order(status="Cancelled")], [event(status="PickedUp", time="2026-12-06T10:00:00Z")], [bill()])
    refresh(empty)
    row = empty.execute("SELECT * FROM exceptions").fetchone()
    assert "did collect the package" in row["explanation"]
    assert "you collected the package" in dispute_email(empty, row["id"])["body"]
    assert "Nothing should be owed" not in json.loads(row["calculation"])


def test_exception_ids_cannot_collide(empty):
    # A bill whose own ID looks like an order ID, next to a conflict on that order
    load(empty, [order(promised="2026-12-31")], [event(status="InTransit", time="2026-12-29T09:00:00Z")],
         [bill("ORD-1", order_id="ORD-9")])
    refresh(empty)
    assert {row[0] for row in empty.execute("SELECT id FROM exceptions")} == {"CNF-ORD-1", "ORP-ORD-1"}


def test_a_decision_does_not_carry_over_to_a_different_problem(empty):
    from pipeline.audit import current_status, record_action
    load(empty, [], [event()], [bill(amount="150.00")])
    refresh(empty)
    record_action(empty, "ORP-INV-1", "mark_resolved")
    assert current_status(empty, "ORP-INV-1") == "resolved"
    ingest.load_text(empty, "orders", ORDER_COLUMNS + "\n" + order(carrier="QUICKHAUL"))
    refresh(empty)
    assert empty.execute("SELECT rule FROM exceptions WHERE id = 'ORP-INV-1'").fetchone()[0] == "carrier_mismatch"
    assert current_status(empty, "ORP-INV-1") == "open"


def test_a_wrong_carriers_bill_does_not_make_the_right_one_extra(empty):
    load(empty, [order()], [event()], [bill("INV-1", carrier="QUICKHAUL", day="2026-12-06"), bill("INV-2", day="2026-12-08")])
    refresh(empty)
    assert [row[0] for row in empty.execute("SELECT id FROM exceptions")] == ["OVR-INV-1"]
    email = dispute_email(empty, "OVR-INV-1")
    assert email["to"].startswith("Quickhaul") and "already have another invoice" in email["body"]
    # One carrier must not learn another's name or invoice number from us.
    assert "Northline" not in email["body"] and "INV-2" not in email["body"]


def test_resending_a_corrected_file_clears_its_quarantine(empty):
    bad_header = ORDER_COLUMNS.replace("promised_date", "eta")
    ingest.load_text(empty, "orders", bad_header + "\n" + order())
    assert reasons(empty)
    for _ in range(2):
        ingest.load_text(empty, "orders", ORDER_COLUMNS + "\n" + order())
        assert [tuple(r) for r in empty.execute("SELECT status FROM quarantine")] == [("resolved",)]
    raw = empty.execute("SELECT r.header FROM orders o JOIN raw_records r ON r.id = o.raw_id").fetchone()[0]
    assert raw == ORDER_COLUMNS


# ---- second review round -------------------------------------------------------------

def test_the_money_is_owed_by_the_carrier_that_sent_the_bill(empty):
    load(empty, [order()], [event()], [bill("INV-1", carrier="QUICKHAUL", day="2026-12-06"), bill("INV-2")])
    refresh(empty)
    assert [tuple(r) for r in empty.execute("SELECT id, carrier_code FROM exceptions")] == [("OVR-INV-1", "QUICKHAUL")]


def test_two_carriers_on_an_order_without_a_carrier_go_to_review(empty):
    load(empty, [order(carrier="")], [event()], [bill("INV-1", day="2026-12-06"), bill("INV-2", carrier="QUICKHAUL")])
    refresh(empty)
    assert {tuple(r) for r in empty.execute("SELECT id, amount_cents FROM exceptions")} == {("ORP-INV-1", 0), ("ORP-INV-2", 0)}


def test_complete_without_any_tracking_is_a_conflict(empty):
    load(empty, [order(promised="2026-12-31")])
    refresh(empty)
    assert empty.execute("SELECT problem FROM exceptions").fetchone()[0] == "Complete, but no tracking"


def test_the_same_line_can_fail_again_for_a_new_reason(empty):
    header = ",".join(ingest.FEEDS["billing"].columns)
    ingest.load_text(empty, "billing", header.replace("amount", "amt") + "\n" + bill(amount="150"))
    ingest.load_text(empty, "billing", header + "\n" + bill(amount="100"))
    result = ingest.load_text(empty, "billing", header + "\n" + bill(amount="150"))
    assert result.quarantined == 1
    assert "conflicting duplicate" in empty.execute("SELECT reason FROM quarantine WHERE status = 'open'").fetchone()[0]


def test_a_damaged_line_still_shows_its_id_and_cannot_be_closed_with_another(empty):
    build(empty)
    row = empty.execute("SELECT * FROM quarantine WHERE record_key = 'EV-59003'").fetchone()
    other = empty.execute("SELECT r.content FROM tracking_events e JOIN raw_records r ON r.id = e.raw_id LIMIT 1").fetchone()[0]
    assert replay_record(empty, row["id"], other)["outcome"] == "failed"


def test_a_demo_batch_is_all_or_nothing(empty, monkeypatch):
    from pipeline import simulate
    build(empty)
    before = count(empty, "raw_records")

    def crash(*_):
        raise RuntimeError("power cut")
    with monkeypatch.context() as patch:
        patch.setattr(simulate, "refresh", crash)
        with pytest.raises(RuntimeError):
            simulate.push_next_batch(empty)
    assert count(empty, "raw_records") == before
    assert simulate.push_next_batch(empty)["batch"] == 1


def test_one_late_order_is_a_question_not_a_reason_to_change_carrier(empty):
    from pipeline.summary import top_fixes
    late = [event(f"EV-{n}", time="2026-12-12T09:00:00Z", order_id=f"ORD-{n}") for n in (1, 2, 3)]
    load(empty, [order("ORD-1")], late[:1])
    refresh(empty)
    assert top_fixes(empty)[0]["action"] == "Ask Northline why an Enterprise order was late"
    load(empty, [order("ORD-1"), order("ORD-2"), order("ORD-3")], late)
    refresh(empty)
    assert top_fixes(empty)[0]["action"] == "Move new Enterprise orders off Northline"


def test_a_foreign_bill_states_the_exchange_rate(empty):
    load(empty, [order()], [event()], [bill(amount="150.00", currency="EUR")])
    refresh(empty)
    row = empty.execute("SELECT * FROM exceptions").fetchone()
    assert "we assume 1 EUR = 1.10 USD" in row["calculation"]
    assert "Exchange rate used: 1 EUR = 1.10 USD" in dispute_email(empty, row["id"])["body"]


def test_a_third_bill_is_told_apart_from_the_second(empty):
    load(empty, [order()], [event()], [bill("INV-1"), bill("INV-2"), bill("INV-3")])
    refresh(empty)
    assert dict(empty.execute("SELECT id, problem FROM exceptions").fetchall()) == {
        "OVR-INV-2": "Billed twice", "OVR-INV-3": "Billed 3 times"}


# ---- third review round ----------------------------------------------------------------

def test_an_email_never_shows_one_carrier_the_rate_of_another(empty):
    load(empty, [order()], [event()], [bill("INV-1"), bill("INV-2", "30.00", carrier="QUICKHAUL")])
    refresh(empty)
    email = dispute_email(empty, "OVR-INV-2")
    assert email["to"].startswith("Quickhaul") and "Contracted rate" not in email["body"]


def test_bytes_that_are_not_utf8_are_kept_readable(empty, tmp_path):
    for feed in ingest.FEEDS.values():
        (tmp_path / feed.file_name).write_bytes((config.SEED_DIR / feed.file_name).read_bytes())
    with (tmp_path / "orders.csv").open("ab") as file:
        file.write(order("ORD-7001").replace("Test Co", "Caf\u00e9").encode("latin-1") + b"\n")
    build(empty, tmp_path)
    row = empty.execute("SELECT content, reason, record_key FROM quarantine WHERE content LIKE 'ORD-7001%'").fetchone()
    assert "Caf\\xe9" in row["content"] and "UTF-8" in row["reason"] and row["record_key"] == "ORD-7001"
    assert empty.execute("SELECT COUNT(*) FROM orders").fetchone()[0] == 60


def test_the_form_shows_the_whole_line_when_a_field_is_repeated():
    from app.views import record_fields
    assert record_fields(None, '{"a": "1", "a": "2"}') is None
    assert record_fields(None, '{"a": "1", "b": "2"}') == [["a", "1"], ["b", "2"]]
    assert record_fields("a,b", '1,"2,3"') == [["a", "1"], ["b", "2,3"]]


def test_only_the_carrier_that_collected_is_said_to_have_collected(empty):
    load(empty, [order(status="Cancelled")], [event(status="PickedUp", time="2026-12-06T10:00:00Z")], [bill(carrier="QUICKHAUL")])
    refresh(empty)
    row = empty.execute("SELECT * FROM exceptions").fetchone()
    assert "Northline did collect the package" in row["explanation"]
    assert "collected" not in dispute_email(empty, row["id"])["body"]


def test_the_customer_email_names_the_carrier_that_sent_the_update(empty):
    from pipeline.diagnose import customer_email
    load(empty, [order(promised="2026-12-28", status="Shipped")],
         [event(status="InTransit", time="2026-12-29T10:00:00Z", carrier="QUICKHAUL")])
    refresh(empty)
    assert "update from Quickhaul" in customer_email(empty)["body"]


def test_an_unreadable_byte_must_be_typed_again(empty):
    ingest.load_text(empty, "orders", (ORDER_COLUMNS + "\n" + order()).replace("Test Co", "Caf\udce9"))
    text = empty.execute("SELECT content FROM quarantine").fetchone()[0]
    assert "still there" in replay_record(empty, 1, text)["reason"]
    assert replay_record(empty, 1, text.replace("\\xe9", "\u00e9"))["outcome"] == "loaded"


CARRIERS = {"NORTHLINE": "Northline", "QUICKHAUL": "Quickhaul", "": None}


@pytest.mark.parametrize("own", CARRIERS)
@pytest.mark.parametrize("tracker", CARRIERS)
@pytest.mark.parametrize("first", CARRIERS)
@pytest.mark.parametrize("second", CARRIERS)
@pytest.mark.parametrize("status", ["Complete", "Cancelled"])
def test_no_text_claims_what_the_records_do_not_show(empty, own, tracker, first, second, status):
    """Every mix of order, tracking and bill carrier, including missing codes."""
    from pipeline.diagnose import customer_email, diagnosis
    load(empty, [order(carrier=own, status=status), order("ORD-2", carrier=own, promised="2026-12-27", status="Shipped")],
         [event("EV-1", "PickedUp", "2026-12-06T10:00:00Z", carrier=tracker),
          event("EV-2", "InTransit", "2026-12-29T10:00:00Z", order_id="ORD-2", carrier=tracker)],
         [bill("INV-1", "250.00", carrier=first), bill("INV-2", "250.00", carrier=second, day="2026-12-09")])
    refresh(empty)
    for row in empty.execute("SELECT id, inputs FROM exceptions WHERE type = 'billing_overcharge'").fetchall():
        invoice = json.loads(row["inputs"])["bill_id"]
        sender, other = (first, second) if invoice == "INV-1" else (second, first)
        text = " ".join(dispute_email(empty, row["id"]).values())
        for code, name in CARRIERS.items():
            if name and code != sender:
                assert name not in text          # nothing about another carrier
        if "You already billed" in text:
            assert sender == other != ""
        if "you collected" in text:
            assert sender == tracker != ""
        if "Contracted rate:" in text:
            assert sender != ""
    customer, story = customer_email(empty)["body"], diagnosis(empty)
    assert "nknown carrier" not in customer
    for section in story.split("## ")[1:]:
        if section.startswith(("1. ORD-1:", "2. ORD-1:", "3. ORD-1:")) and "billed" in section.split("\n")[0]:
            assert "billing is not part of this problem" not in section
