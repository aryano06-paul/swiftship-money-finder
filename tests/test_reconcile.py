"""Every rule has a hand-worked example. The expected cents were worked out on paper, not by the code.

The small rate card in conftest.py: Northline ground $100.00, Quickhaul ground $30.00.
The as-of time is 2026-12-30 12:00 UTC.
"""

import json
import random

import pytest

import config
from conftest import MANIFEST, bill, event, fault_ids, load, order
from pipeline import ingest
from pipeline.reconcile import load_shipments, reconcile
from pipeline.run import build, refresh
from pipeline.summary import summarize


def exceptions(conn) -> dict[str, tuple]:
    """Reconcile, then return {id: (rule, cents, money group)}."""
    refresh(conn)
    return {row["id"]: (row["rule"], row["amount_cents"], row["money_group"])
            for row in conn.execute("SELECT * FROM exceptions")}


def latest_status(conn) -> dict[str, str]:
    return {s.order["order_id"]: s.status for s in load_shipments(conn).values() if s.events}


# ---- the current status of an order ---------------------------------------------

def test_final_status_ignores_arrival_order(empty):
    lines = (config.SEED_DIR / "tracking_events.jsonl").read_text(encoding="utf-8").strip().split("\n")
    # The conflicting repeat must stay after its original, because the first one wins.
    others, conflict = lines[:-1], lines[-1]
    random.Random(7).shuffle(others)
    ingest.load_text(empty, "orders", (config.SEED_DIR / "orders.csv").read_text(encoding="utf-8"))
    ingest.load_text(empty, "tracking", "\n".join([*others, conflict]))
    assert latest_status(empty) == MANIFEST["final_status"]


def test_the_seed_really_has_events_out_of_order(seeded):
    for order_id in fault_ids("events out of order"):
        times = [row[0] for row in seeded.execute(
            "SELECT event_time FROM tracking_events WHERE order_id = ? ORDER BY received_at", (order_id,))]
        assert times != sorted(times)


def test_same_time_uses_the_delivery_sequence(empty):
    same = "2026-12-10T10:00:00Z"
    load(empty, [order()], [event("EV-1", "Delivered", same), event("EV-2", "InTransit", same)])
    assert latest_status(empty) == {"ORD-1": "Delivered"}


# ---- late deliveries ------------------------------------------------------------

def test_late_and_delivered(empty):
    # 2 days late: 1000.00 x 5% x 2 = 100.00
    load(empty, [order()], [event(time="2026-12-12T09:00:00Z")])
    assert exceptions(empty) == {"SLA-ORD-1": ("late_delivered", 10000, "lost")}


def test_late_standard_customer(empty):
    # 3 days late: 333.33 x 2% x 3 = 19.9998, rounded half up to 20.00
    load(empty, [order(tier="Standard", value="333.33")], [event(time="2026-12-13T09:00:00Z")])
    assert exceptions(empty) == {"SLA-ORD-1": ("late_delivered", 2000, "lost")}


def test_late_and_not_delivered(empty):
    # Promised 28 Dec, today is 30 Dec, 2 days: 1000.00 x 5% x 2 = 100.00
    load(empty, [order(promised="2026-12-28", status="Shipped")], [event(status="InTransit", time="2026-12-29T09:00:00Z")])
    assert exceptions(empty) == {"SLA-ORD-1": ("late_not_delivered", 10000, "lost")}


def test_penalty_stops_at_the_cap(empty):
    # 10 days late would be 50%. The cap is 20%: 200.00
    load(empty, [order()], [event(time="2026-12-20T09:00:00Z")])
    assert exceptions(empty) == {"SLA-ORD-1": ("late_delivered", 20000, "lost")}


def test_the_whole_promised_day_counts_as_on_time(empty):
    load(empty, [order("ORD-1"), order("ORD-2")],
         [event("EV-1", time="2026-12-10T23:59:59Z", order_id="ORD-1"),
          event("EV-2", time="2026-12-11T00:00:00Z", order_id="ORD-2")])
    # One second later is 1 day late: 1000.00 x 5% = 50.00
    assert exceptions(empty) == {"SLA-ORD-2": ("late_delivered", 5000, "lost")}


def test_due_today_is_not_late(empty):
    load(empty, [order(promised="2026-12-30", status="Shipped")], [event(status="InTransit", time="2026-12-29T13:00:00Z")])
    assert exceptions(empty) == {}


@pytest.mark.parametrize("value, currency, cents", [
    ("1000.00", "EUR", 11000),      # 1000 x 1.10 = 1100.00 USD, x 10% = 110.00
    ("100,000.00", "INR", 12000),   # 100000 x 0.012 = 1200.00 USD, x 10% = 120.00
])
def test_foreign_orders_are_converted_first(empty, value, currency, cents):
    load(empty, [order(value=value, currency=currency)], [event(time="2026-12-12T09:00:00Z")])
    assert exceptions(empty) == {"SLA-ORD-1": ("late_delivered", cents, "lost")}


def test_cancelled_orders_are_never_late_or_stalled(empty):
    load(empty, [order(status="Cancelled")], [event(status="PickedUp", time="2026-12-01T09:00:00Z")])
    assert exceptions(empty) == {}


# ---- stalled ----------------------------------------------------------------------

def test_stalled(empty):
    # Last event 48 hours and 1 minute ago: 1000.00 x 10% = 100.00
    load(empty, [order(promised="2026-12-31", status="Shipped")], [event(status="InTransit", time="2026-12-28T11:59:00Z")])
    assert exceptions(empty) == {"STL-ORD-1": ("stalled", 10000, "prevent")}


def test_exactly_48_hours_is_not_stalled(empty):
    load(empty, [order(promised="2026-12-31", status="Shipped")], [event(status="InTransit", time="2026-12-28T12:00:00Z")])
    assert exceptions(empty) == {}


def test_late_and_stalled_is_counted_once(empty):
    # Late 3 days: 150.00. The stalled flag stays but is worth nothing.
    load(empty, [order(promised="2026-12-27", status="Shipped")], [event(status="InTransit", time="2026-12-26T09:00:00Z")])
    assert exceptions(empty) == {"SLA-ORD-1": ("late_not_delivered", 15000, "lost"), "STL-ORD-1": ("stalled", 0, "prevent")}
    note = empty.execute("SELECT calculation FROM exceptions WHERE id = 'STL-ORD-1'").fetchone()[0]
    assert "already counted as late" in note


def test_no_tracking_at_all_is_not_stalled(empty):
    load(empty, [order(promised="2026-12-31", status="Shipped")])
    assert exceptions(empty) == {}


# ---- bills --------------------------------------------------------------------------

ON_TIME = [event(time="2026-12-10T09:00:00Z")]


def test_extra_bill(empty):
    # The later bill is the extra one, whatever order the rows are in. Full amount: 100.00
    load(empty, [order()], ON_TIME, [bill("INV-2", day="2026-12-09"), bill("INV-1", day="2026-12-08")])
    assert exceptions(empty) == {"OVR-INV-2": ("extra_bill", 10000, "claim_back")}


def test_extra_bill_on_the_same_day_uses_the_record_id(empty):
    load(empty, [order()], ON_TIME, [bill("INV-2"), bill("INV-1"), bill("INV-3")])
    assert exceptions(empty) == {"OVR-INV-2": ("extra_bill", 10000, "claim_back"),
                                 "OVR-INV-3": ("extra_bill", 10000, "claim_back")}


def test_extra_bill_above_contract_is_counted_once(empty):
    # The second bill is both extra and too high. Only its full amount counts: 150.00
    load(empty, [order()], ON_TIME, [bill("INV-1"), bill("INV-2", "150.00", day="2026-12-09")])
    assert exceptions(empty) == {"OVR-INV-2": ("extra_bill", 15000, "claim_back")}


def test_bill_for_a_cancelled_order(empty):
    load(empty, [order(status="Cancelled")], [], [bill()])
    assert exceptions(empty) == {"OVR-INV-1": ("billed_but_cancelled", 10000, "claim_back")}


def test_cancelled_but_delivered_goes_to_review(empty):
    load(empty, [order(status="Cancelled")], ON_TIME, [bill()])
    assert exceptions(empty) == {"CNF-ORD-1": ("cancelled_but_delivered", 0, "review")}


def test_above_contract(empty):
    # 140.00 - 100.00 = 40.00
    load(empty, [order()], ON_TIME, [bill(amount="140.00")])
    assert exceptions(empty) == {"OVR-INV-1": ("above_contract", 4000, "claim_back")}


def test_above_contract_in_euros(empty):
    # EUR 100.01 x 1.10 = 110.011 USD. Minus 100.00 = 10.011, rounded once to 10.01
    load(empty, [order()], ON_TIME, [bill(amount="100.01", currency="EUR")])
    assert exceptions(empty) == {"OVR-INV-1": ("above_contract", 1001, "claim_back")}


@pytest.mark.parametrize("carrier, amount, expected", [
    ("NORTHLINE", "102.00", {}),                                                     # exactly 2% of 100.00
    ("NORTHLINE", "102.01", {"OVR-INV-1": ("above_contract", 201, "claim_back")}),   # one cent more
    ("QUICKHAUL", "31.00", {}),                                                      # 2% is 0.60, so $1.00 applies
    ("QUICKHAUL", "31.01", {"OVR-INV-1": ("above_contract", 101, "claim_back")}),
    ("NORTHLINE", "80.00", {}),                                                      # cheaper is fine
])
def test_tolerance_edges(empty, carrier, amount, expected):
    load(empty, [order(carrier=carrier)], [event(time="2026-12-10T09:00:00Z", carrier=carrier)],
         [bill(amount=amount, carrier=carrier)])
    assert exceptions(empty) == expected


def test_bill_from_another_carrier(empty):
    load(empty, [order()], ON_TIME, [bill(carrier="QUICKHAUL")])
    assert exceptions(empty) == {"ORP-INV-1": ("carrier_mismatch", 0, "review")}


def test_no_contracted_rate(empty):
    load(empty, [order(carrier="METRO_CARGO")], [event(time="2026-12-10T09:00:00Z")], [bill(carrier="METRO_CARGO")])
    assert exceptions(empty) == {"ORP-INV-1": ("no_contracted_rate", 0, "review")}


# ---- orphans, claims and conflicts ----------------------------------------------------

def test_charge_and_claim_without_an_order(empty):
    load(empty, [], [], [bill("INV-1", "75.50"), bill("CLM-1", "20.00", kind="refund_claim")])
    assert exceptions(empty) == {"ORP-INV-1": ("charge_without_order", 7550, "claim_back"),
                                 "ORP-CLM-1": ("claim_without_order", 2000, "prevent")}


def test_tracking_without_an_order_is_one_problem_per_order(empty):
    load(empty, [], [event("EV-1", "PickedUp", "2026-12-01T09:00:00Z"), event("EV-2", "InTransit", "2026-12-02T09:00:00Z")])
    assert exceptions(empty) == {"TRK-ORD-1": ("tracking_without_order", 0, "review")}


def test_orphan_explains_when_its_order_row_was_set_aside(empty):
    load(empty, [order(promised="31/02/2026")], [], [bill()])
    assert exceptions(empty) == {"ORP-INV-1": ("charge_without_order", 10000, "claim_back")}
    text = empty.execute("SELECT explanation FROM exceptions").fetchone()[0]
    assert "order row was set aside" in text and "31/02/2026" in text


def test_claim_on_an_on_time_order(empty):
    load(empty, [order()], ON_TIME, [bill("CLM-1", "60.00", kind="refund_claim")])
    assert exceptions(empty) == {"ORP-CLM-1": ("claim_on_time_delivery", 6000, "prevent")}


def test_claim_on_a_late_order_adds_nothing(empty):
    load(empty, [order()], [event(time="2026-12-12T09:00:00Z")], [bill("CLM-1", "60.00", kind="refund_claim")])
    assert exceptions(empty) == {"SLA-ORD-1": ("late_delivered", 10000, "lost")}
    assert "CLM-1" in empty.execute("SELECT sources FROM exceptions").fetchone()[0]


def test_claim_on_a_cancelled_order_needs_review(empty):
    load(empty, [order(status="Cancelled")], [], [bill("CLM-1", "60.00", kind="refund_claim")])
    assert exceptions(empty) == {"ORP-CLM-1": ("claim_needs_review", 0, "review")}


def test_complete_but_not_delivered(empty):
    load(empty, [order(promised="2026-12-31")], [event(status="InTransit", time="2026-12-29T09:00:00Z")])
    assert exceptions(empty) == {"CNF-ORD-1": ("complete_but_not_delivered", 0, "review")}


# ---- the whole sample data set ----------------------------------------------------------

@pytest.fixture
def built(empty):
    build(empty)
    return empty


def test_every_planted_fault_is_found_and_nothing_else(built):
    expected = {(e["id"], e["type"], e["rule"], e["order_id"]) for e in MANIFEST["expected_exceptions"]}
    found = {tuple(row) for row in built.execute("SELECT id, type, rule, order_id FROM exceptions")}
    assert found == expected


def test_all_breakdowns_add_up_to_the_total(built):
    s = summarize(built)
    for part in ("by_type", "by_carrier", "by_group"):
        assert sum(row["amount_cents"] for row in s[part].values()) == s["total_cents"], part
    assert sum(row["amount_cents"] for row in s["by_type_and_carrier"]) == s["total_cents"]


def test_running_again_gives_identical_results(built):
    before = [tuple(row) for row in built.execute("SELECT * FROM exceptions ORDER BY id")]
    reconcile(built)
    build(built)
    assert [tuple(row) for row in built.execute("SELECT * FROM exceptions ORDER BY id")] == before


def test_each_bill_has_at_most_one_exception(built):
    ids = [json.loads(row[0]).get("bill_id") for row in built.execute("SELECT inputs FROM exceptions")]
    ids = [i for i in ids if i]
    assert len(ids) == len(set(ids))


def test_late_rate_leaves_out_cancelled_orders(empty):
    load(empty, [order("ORD-1"), order("ORD-2"), order("ORD-3", status="Cancelled")],
         [event("EV-1", time="2026-12-12T09:00:00Z", order_id="ORD-1"), event("EV-2", order_id="ORD-2")])
    refresh(empty)
    late = summarize(empty)["late"]
    assert (late["late"], late["orders"], late["percent"]) == (1, 2, 50)


def test_top_fixes_are_ranked_and_belong_to_the_data(built):
    fixes = summarize(built)["top_fixes"]
    assert len(fixes) == 3
    amounts = [fix["amount_cents"] for fix in fixes]
    assert amounts == sorted(amounts, reverse=True)
    groups = built.execute("SELECT SUM(amount_cents) FROM exceptions GROUP BY type, carrier_code, tier").fetchall()
    assert amounts == sorted((row[0] for row in groups), reverse=True)[:3]


# Written separately from reconcile.py, in plain SQL with whole numbers only.
# fx is the exchange rate x 1000. ROUND HALF UP of a/b is (2a + b) / (2b).
INDEPENDENT_TOTAL = """
WITH fx(currency, k) AS (VALUES ('USD', 1000), ('EUR', 1100), ('INR', 12)),
last_event AS (
    SELECT order_id, status, MAX(event_time || CASE status WHEN 'PickedUp' THEN 1 WHEN 'InTransit' THEN 2
           WHEN 'Delayed' THEN 3 WHEN 'OutForDelivery' THEN 4 ELSE 5 END) AS sort_key, event_time
    FROM tracking_events GROUP BY order_id),
o AS (
    SELECT orders.*, k, last_event.status AS track, last_event.event_time AS last_time,
           CASE WHEN orders.status = 'Cancelled' THEN 0 ELSE
             MAX(0, julianday(date(CASE WHEN last_event.status = 'Delivered' THEN last_event.event_time
                                        ELSE '2026-12-30' END)) - julianday(promised_date)) END AS days
    FROM orders JOIN fx USING (currency) LEFT JOIN last_event USING (order_id)),
late AS (
    SELECT value_cents * k * MIN(20, CAST(days AS INTEGER) * CASE tier WHEN 'Enterprise' THEN 5 ELSE 2 END) AS a, 100000 AS b
    FROM o WHERE days > 0),
stalled AS (
    SELECT value_cents * k * 10 AS a, 100000 AS b FROM o
    WHERE days = 0 AND status <> 'Cancelled' AND track <> 'Delivered'
      AND strftime('%s', '2026-12-30 12:00:00') - strftime('%s', last_time) > 48 * 3600),
b AS (
    SELECT billing_records.*, k,
           ROW_NUMBER() OVER (PARTITION BY order_id, record_type ORDER BY record_date, record_id) AS position
    FROM billing_records JOIN fx USING (currency)),
bills AS (
    SELECT CASE
        WHEN o.order_id IS NULL OR (b.record_type = 'carrier_charge' AND position > 1) THEN b.amount_cents * b.k
        WHEN b.record_type = 'refund_claim' THEN
            CASE WHEN o.days = 0 AND o.track = 'Delivered' AND o.status <> 'Cancelled' THEN b.amount_cents * b.k ELSE 0 END
        WHEN o.status = 'Cancelled' THEN CASE WHEN o.track = 'Delivered' THEN 0 ELSE b.amount_cents * b.k END
        WHEN r.rate_cents IS NULL OR b.carrier_code <> o.carrier_code THEN 0
        WHEN b.amount_cents * b.k - r.rate_cents * 1000 > MAX(r.rate_cents * 20, 100000)
            THEN b.amount_cents * b.k - r.rate_cents * 1000
        ELSE 0 END AS a, 1000 AS b
    FROM b LEFT JOIN o USING (order_id)
    LEFT JOIN rate_card r ON r.carrier_code = o.carrier_code AND r.service_level = o.service_level)
SELECT SUM((2 * a + b) / (2 * b)) FROM (SELECT * FROM late UNION ALL SELECT * FROM stalled UNION ALL SELECT * FROM bills)
"""


def test_an_independent_sql_calculation_gives_the_same_total(built):
    assert built.execute(INDEPENDENT_TOTAL).fetchone()[0] == summarize(built)["total_cents"]
