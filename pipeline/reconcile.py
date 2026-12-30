"""Compare the three systems and put a dollar figure on every mismatch.

The exceptions table is deleted and rebuilt on every run, so running it again is
always safe. Two rules stop a dollar being counted twice:
  1. each bill gets at most one exception (see check_charge), and
  2. a late order that is also stalled is valued only once, as late.
"""

import json
import re
import sqlite3
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import Decimal

import config
from pipeline.db import transaction
from pipeline.normalize import day_text, money, rate_text, round_to_cents, time_text, to_usd, usd_text


@dataclass
class Shipment:
    """One order with everything the other two systems say about it."""
    order: sqlite3.Row
    events: list[sqlite3.Row] = field(default_factory=list)    # oldest first, by event time
    charges: list[sqlite3.Row] = field(default_factory=list)   # oldest first
    claims: list[sqlite3.Row] = field(default_factory=list)

    @property
    def status(self) -> str | None:
        """The status of the latest event by the time it HAPPENED, not when it reached us."""
        return self.events[-1]["status"] if self.events else None

    @property
    def cancelled(self) -> bool:
        return self.order["status"] == "Cancelled"

    @property
    def delivered_at(self) -> datetime | None:
        """The first delivery. A stray later scan does not undo it (see check_status_conflict)."""
        return min((event_time(e) for e in self.events if e["status"] == "Delivered"), default=None)

    @property
    def promised(self) -> date:
        return date.fromisoformat(self.order["promised_date"])

    @property
    def days_late(self) -> int:
        """Calendar days after the promised date (UTC). Zero when on time or cancelled."""
        if self.cancelled:
            return 0
        end = self.delivered_at or config.AS_OF
        return max(0, (end.date() - self.promised).days)

    @property
    def value_usd(self) -> Decimal:
        return to_usd(self.order["value_cents"], self.order["currency"])


@dataclass
class ExceptionRow:
    """One problem, ready to save."""
    id: str
    type: str
    rule: str
    order_id: str
    carrier_code: str
    tier: str | None
    amount_cents: int
    money_group: str
    problem: str
    explanation: str
    calculation: list[str]
    inputs: dict
    sources: list[dict]


def event_time(event: sqlite3.Row) -> datetime:
    return datetime.fromisoformat(event["event_time"])


def event_order(event: sqlite3.Row) -> tuple:
    """Sort by event time. For a tie, use the normal delivery sequence."""
    return (event_time(event), config.DELIVERY_SEQUENCE.index(event["status"]), event["event_id"])


def load_shipments(conn: sqlite3.Connection) -> dict[str, Shipment]:
    """Join the three systems on order_id. Records with no order are handled in find_orphans."""
    shipments = {row["order_id"]: Shipment(row) for row in conn.execute("SELECT * FROM orders ORDER BY order_id")}
    for event in sorted(conn.execute("SELECT * FROM tracking_events").fetchall(), key=event_order):
        if event["order_id"] in shipments:
            shipments[event["order_id"]].events.append(event)
    for bill in conn.execute("SELECT * FROM billing_records ORDER BY record_date, record_id"):
        if bill["order_id"] in shipments:
            shipment = shipments[bill["order_id"]]
            (shipment.charges if bill["record_type"] == "carrier_charge" else shipment.claims).append(bill)
    for shipment in shipments.values():
        # The original bill is the earliest one from the order's own carrier. A bill from another
        # carrier must not turn the right carrier's bill into the "extra" one.
        own = shipment.order["carrier_code"]
        shipment.charges.sort(key=lambda b: (own not in ("UNKNOWN", b["carrier_code"]), b["record_date"], b["record_id"]))
    return shipments


# ---- small helpers -----------------------------------------------------------

def carrier_name(code: str) -> str:
    return config.CARRIER_NAMES.get(code, code.replace("_", " ").title())


def status_words(status: str) -> str:
    """OutForDelivery becomes 'out for delivery'."""
    return re.sub(r"(?<!^)([A-Z])", r" \1", status).lower()


def percent(share: Decimal) -> str:
    return f"{(share * 100).normalize():f}%"


def count_days(days: int) -> str:
    return f"{days} day" if days == 1 else f"{days} days"


def amount_in_usd(cents: int, currency: str) -> str:
    """'$110.00', or '€100.00, which is $110.00' for a foreign amount."""
    usd = usd_text(to_usd(cents, currency))
    return usd if currency == "USD" else f"{money(cents, currency)}, which is {usd}"


def source(table: str, row: sqlite3.Row, key: str) -> dict:
    return {"table": table, "record_id": row[key], "raw_id": row["raw_id"]}


def sources_for(shipment: Shipment, bills: list[sqlite3.Row] = (), events: bool = False) -> list[dict]:
    found = [source("orders", shipment.order, "order_id")]
    if events:
        found += [source("tracking_events", e, "event_id") for e in shipment.events]
    return found + [source("billing_records", b, "record_id") for b in bills]


def order_exception(shipment: Shipment, **details) -> ExceptionRow:
    """Fill in the parts every order-based exception shares."""
    order = shipment.order
    return ExceptionRow(order_id=order["order_id"], carrier_code=order["carrier_code"], tier=order["tier"], **details)


# ---- rule 1: late deliveries ---------------------------------------------------

def check_late(shipment: Shipment) -> ExceptionRow | None:
    days = shipment.days_late
    if days == 0:
        return None
    order, delivered = shipment.order, shipment.delivered_at
    daily = config.PENALTY_PER_DAY[order["tier"]]
    share = min(daily * days, config.PENALTY_CAP)
    amount = round_to_cents(shipment.value_usd * share)

    share_step = f"{count_days(days)} late at {percent(daily)} a day = {percent(daily * days)}"
    if share < daily * days:
        share_step += f", limited to the {percent(config.PENALTY_CAP)} cap"
    promised_text = f"Promised by the end of {day_text(shipment.promised)}. "
    if delivered:
        rule, story = "late_delivered", f"Delivered {time_text(delivered)}, {count_days(days)} late."
    else:
        rule = "late_not_delivered"
        story = f"Still not delivered on {day_text(config.AS_OF.date())}, {count_days(days)} late so far."
    for claim in shipment.claims:
        story += (f" The customer's refund claim {claim['record_id']} for "
                  f"{amount_in_usd(claim['amount_cents'], claim['currency'])} is linked to this penalty and adds nothing.")
    return order_exception(
        shipment, id=f"SLA-{order['order_id']}", type="sla_breach", rule=rule, amount_cents=amount, money_group="lost",
        problem=f"{count_days(days)} late", explanation=promised_text + story,
        calculation=[f"Order value: {amount_in_usd(order['value_cents'], order['currency'])}", share_step,
                     f"{percent(share)} of {usd_text(shipment.value_usd)} = {money(amount)} penalty"],
        inputs={"promised_date": order["promised_date"], "delivered_at": delivered.isoformat() if delivered else None,
                "days_late": days, "tier": order["tier"], "daily_rate": str(daily), "share_applied": str(share),
                "value_cents": order["value_cents"], "currency": order["currency"]},
        sources=sources_for(shipment, shipment.claims, events=True))


# ---- rule 2: packages that went silent -------------------------------------------

def check_stalled(shipment: Shipment) -> ExceptionRow | None:
    if shipment.cancelled or not shipment.events or shipment.delivered_at:
        return None
    last = event_time(shipment.events[-1])
    silent = config.AS_OF - last
    if silent <= timedelta(hours=config.STALLED_HOURS):
        return None
    order, hours = shipment.order, int(silent.total_seconds() // 3600)
    story = (f"The last tracking update was '{status_words(shipment.status)}' on {time_text(last)}. "
             f"Nothing in the {hours} hours since.")
    if shipment.days_late:   # its value is already in the late penalty
        amount, calculation = 0, ["already counted as late"]
        story += " The money for this order is already counted as late."
    else:
        amount = round_to_cents(shipment.value_usd * config.STALLED_SHARE)
        calculation = [f"Order value: {amount_in_usd(order['value_cents'], order['currency'])}",
                       f"{percent(config.STALLED_SHARE)} of {usd_text(shipment.value_usd)} = {money(amount)} at risk"]
    return order_exception(
        shipment, id=f"STL-{order['order_id']}", type="stalled_shipment", rule="stalled", amount_cents=amount,
        money_group="prevent", problem=f"No update for {hours} hours", explanation=story, calculation=calculation,
        inputs={"last_event_at": last.isoformat(), "last_status": shipment.status, "hours_silent": hours,
                "already_late": bool(shipment.days_late), "share": str(config.STALLED_SHARE),
                "value_cents": order["value_cents"], "currency": order["currency"]},
        sources=sources_for(shipment, events=True))


# ---- rule 3: carrier bills ----------------------------------------------------------

def check_charge(shipment: Shipment, bill: sqlite3.Row, position: int, rates: dict) -> ExceptionRow | None:
    """At most ONE exception per bill. The first match wins, and the order of checks matters."""
    order, bill_id = shipment.order, bill["record_id"]
    billed = to_usd(bill["amount_cents"], bill["currency"])
    billed_text = amount_in_usd(bill["amount_cents"], bill["currency"])
    contracted: Decimal | None = rates.get((order["carrier_code"], order["service_level"]))
    first = shipment.charges[0]
    billed_by = carrier_name(bill["carrier_code"])
    inputs = {"bill_id": bill_id, "billed_cents": bill["amount_cents"], "currency": bill["currency"],
              "contracted_usd": str(contracted) if contracted is not None else None}

    if bill["currency"] != "USD":
        billed_text += f" (we assume {rate_text(bill['currency'])})"

    def overcharge(rule: str, amount: Decimal, problem: str, story: str, steps: list[str], bills: list) -> ExceptionRow:
        row = order_exception(shipment, id=f"OVR-{bill_id}", type="billing_overcharge", rule=rule,
                               amount_cents=round_to_cents(amount), money_group="claim_back", problem=problem,
                               explanation=story, calculation=steps, inputs=inputs, sources=sources_for(shipment, bills))
        if bill["carrier_code"] != "UNKNOWN":
            row.carrier_code = bill["carrier_code"]   # the money is owed by whoever sent the bill
        return row

    def review(rule: str, problem: str, story: str) -> ExceptionRow:
        return order_exception(shipment, id=f"ORP-{bill_id}", type="orphan_or_conflict", rule=rule, amount_cents=0,
                               money_group="review", problem=problem, explanation=story,
                               calculation=["No dollar figure until someone checks which record is right"],
                               inputs=inputs, sources=sources_for(shipment, [bill]))

    # If we do not know the order's carrier, bills from two carriers do not tell us which one is extra.
    can_tell = order["carrier_code"] != "UNKNOWN" or bill["carrier_code"] == first["carrier_code"] != "UNKNOWN"
    if position > 0 and can_tell:
        times = "twice" if position == 1 else f"{position + 1} times"
        return overcharge("extra_bill", billed, f"Billed {times}",
                          f"{carrier_name(first['carrier_code'])} already billed this order on {first['record_id']} "
                          f"({day_text(date.fromisoformat(first['record_date']))}). {bill_id} from {billed_by} "
                          "is an extra bill for the same delivery.",
                          [f"Billed again: {billed_text}", "Bills expected for one delivery: 1",
                           f"To claim back: {usd_text(billed)}"], [first, bill])
    if shipment.cancelled:
        if shipment.delivered_at:
            return None   # it was delivered after all, so check_status_conflict sends it to review
        story = f"The order was cancelled and never delivered, but {billed_by} still sent {bill_id}."
        if shipment.events:
            pickup = shipment.events[0]
            story += (f" Tracking shows that {carrier_name(pickup['carrier_code'])} did collect the package on "
                      f"{time_text(event_time(pickup))}, so a collection fee may be due.")
        return overcharge("billed_but_cancelled", billed, "Billed, but cancelled", story,
                          [f"Billed: {billed_text}", "Deliveries made: 0", f"To claim back: {usd_text(billed)}"], [bill])
    if order["carrier_code"] == "UNKNOWN":
        def senders(rows: list[sqlite3.Row]) -> str:
            return " and ".join(sorted({carrier_name(r["carrier_code"]) for r in rows})) or "nobody"
        return review("no_contracted_rate", "Carrier not known",
                      f"The order has no carrier code, and we could not fill it in: tracking comes from "
                      f"{senders(shipment.events)}, and billing from {senders(shipment.charges)}. So we cannot tell which "
                      f"contracted rate applies to {bill_id}.")
    if contracted is None:
        return review("no_contracted_rate", "No agreed price found",
                      f"We cannot check {bill_id} because no contracted rate matches this order's carrier "
                      f"({carrier_name(order['carrier_code'])}) and service level ({order['service_level']}).")
    if bill["carrier_code"] != order["carrier_code"]:
        return review("carrier_mismatch", "Bill from another carrier",
                      f"The order says {carrier_name(order['carrier_code'])}, but {bill_id} came from {billed_by}.")
    tolerance = max(contracted * config.TOLERANCE_SHARE, config.TOLERANCE_MIN_USD)
    difference = billed - contracted
    if difference <= tolerance:
        return None
    return overcharge("above_contract", difference, "Above agreed price",
                      f"{billed_by} billed {usd_text(billed)} on {bill_id}. The contracted rate for "
                      f"{order['service_level']} delivery is {usd_text(contracted)}.",
                      [f"Billed: {billed_text}", f"Contracted rate: {usd_text(contracted)}",
                       f"Allowed difference: {usd_text(tolerance)}",
                       f"{usd_text(billed)} - {usd_text(contracted)} = {usd_text(difference)} to claim back"], [bill])


# ---- rule 4: records that contradict each other or match nothing ----------------------

def check_claim(shipment: Shipment, claim: sqlite3.Row) -> ExceptionRow | None:
    """A refund claim is fine on a late order. Otherwise it needs a question."""
    if shipment.days_late:
        return None   # linked to the penalty in check_late
    order, delivered = shipment.order, shipment.delivered_at
    claimed = amount_in_usd(claim["amount_cents"], claim["currency"])
    if delivered and not shipment.cancelled:
        rule, amount, group = "claim_on_time_delivery", round_to_cents(to_usd(claim["amount_cents"], claim["currency"])), "prevent"
        problem = "Refund claim, but on time"
        story = (f"The customer claims {claimed} on {claim['record_id']}, but the order arrived "
                 f"{time_text(delivered)}, within the promised date of {day_text(shipment.promised)}.")
        steps = [f"Claimed: {claimed}", "The delivery was on time", f"Do not pay without checking: {money(amount)}"]
    else:
        rule, amount, group, problem = "claim_needs_review", 0, "review", "Refund claim to check"
        state = "is cancelled" if shipment.cancelled else "is not late and not delivered yet"
        story = f"The customer claims {claimed} on {claim['record_id']}, but the order {state}."
        steps = ["No dollar figure until someone checks whether the refund is due"]
    return order_exception(
        shipment, id=f"ORP-{claim['record_id']}", type="orphan_or_conflict", rule=rule, amount_cents=amount,
        money_group=group, problem=problem, explanation=story, calculation=steps,
        inputs={"claim_id": claim["record_id"], "claimed_cents": claim["amount_cents"], "currency": claim["currency"],
                "delivered_at": delivered.isoformat() if delivered else None, "promised_date": order["promised_date"]},
        sources=sources_for(shipment, [claim], events=True))


def check_status_conflict(shipment: Shipment) -> ExceptionRow | None:
    """The order file and the tracking feed tell opposite stories."""
    order = shipment.order
    if shipment.cancelled and shipment.delivered_at:
        rule, problem = "cancelled_but_delivered", "Cancelled, but delivered"
        story = (f"The order file says Cancelled, but tracking says it was delivered {time_text(shipment.delivered_at)}. "
                 "Any carrier bill may be fair, so we do not claim it.")
    elif shipment.delivered_at and shipment.status != "Delivered":
        last = event_time(shipment.events[-1])
        rule, problem = "update_after_delivery", "Moving after delivery"
        story = (f"Tracking says it was delivered {time_text(shipment.delivered_at)}, but a later update says "
                 f"'{status_words(shipment.status)}' on {time_text(last)}. We count it as delivered.")
    elif order["status"] == "Complete" and not shipment.events:
        rule, problem = "complete_but_not_delivered", "Complete, but no tracking"
        story = "The order file says Complete, but we have no tracking updates at all for this order."
    elif order["status"] == "Complete" and not shipment.delivered_at:
        last = event_time(shipment.events[-1])
        rule, problem = "complete_but_not_delivered", "Complete, but not delivered"
        story = (f"The order file says Complete, but the last tracking update was '{status_words(shipment.status)}' "
                 f"on {time_text(last)}.")
    else:
        return None
    return order_exception(
        shipment, id=f"CNF-{order['order_id']}", type="orphan_or_conflict", rule=rule, amount_cents=0,
        money_group="review", problem=problem, explanation=story,
        calculation=["No dollar figure until someone checks which record is right"],
        inputs={"order_status": order["status"], "tracking_status": shipment.status},
        sources=sources_for(shipment, shipment.charges, events=True))


def find_orphans(conn: sqlite3.Connection) -> list[ExceptionRow]:
    """Readable bills and tracking events whose order we do not have."""
    found = []
    set_aside = {row["record_key"]: row["reason"] for row in conn.execute(
        "SELECT record_key, reason FROM quarantine WHERE source_file LIKE '%orders.csv' AND status = 'open' "
        "AND record_key NOT IN (SELECT order_id FROM orders)")}

    def no_order(order_id: str) -> str:
        text = f"No order {order_id} was loaded from the order file."
        if order_id in set_aside:
            text += f" Its order row was set aside ({set_aside[order_id]}), so fix that row first."
        return text

    for bill in conn.execute("SELECT * FROM billing_records WHERE order_id NOT IN (SELECT order_id FROM orders) "
                             "ORDER BY record_id"):
        is_charge = bill["record_type"] == "carrier_charge"
        amount = round_to_cents(to_usd(bill["amount_cents"], bill["currency"]))
        text = amount_in_usd(bill["amount_cents"], bill["currency"])
        carrier = carrier_name(bill["carrier_code"])
        found.append(ExceptionRow(
            id=f"ORP-{bill['record_id']}", type="orphan_or_conflict",
            rule="charge_without_order" if is_charge else "claim_without_order", order_id=bill["order_id"],
            carrier_code=bill["carrier_code"], tier=None, amount_cents=amount,
            money_group="claim_back" if is_charge else "prevent",
            problem="Bill with no order" if is_charge else "Refund claim with no order",
            explanation=(f"{carrier} billed {text} on {bill['record_id']}. " if is_charge else
                         f"Refund claim {bill['record_id']} asks for {text}. ") + no_order(bill["order_id"]),
            calculation=[f"{'Billed' if is_charge else 'Claimed'}: {text}", "Matching orders: 0",
                         f"{'To claim back' if is_charge else 'Do not pay without checking'}: {money(amount)}"],
            inputs={"bill_id": bill["record_id"], "billed_cents": bill["amount_cents"], "currency": bill["currency"]},
            sources=[source("billing_records", bill, "record_id")]))

    lost_events: dict[str, list[sqlite3.Row]] = {}
    for event in sorted(conn.execute("SELECT * FROM tracking_events WHERE order_id NOT IN "
                                     "(SELECT order_id FROM orders)").fetchall(), key=event_order):
        lost_events.setdefault(event["order_id"], []).append(event)
    for order_id, events in lost_events.items():   # one exception per unknown order, not per event
        carrier = events[-1]["carrier_code"]
        count = "1 tracking update" if len(events) == 1 else f"{len(events)} tracking updates"
        found.append(ExceptionRow(
            id=f"TRK-{order_id}", type="orphan_or_conflict", rule="tracking_without_order", order_id=order_id,
            carrier_code=carrier, tier=None, amount_cents=0, money_group="review", problem="Tracking with no order",
            explanation=f"{carrier_name(carrier)} sent {count} for this order. " + no_order(order_id),
            calculation=["No dollar figure: tracking alone does not cost money"], inputs={"events": len(events)},
            sources=[source("tracking_events", e, "event_id") for e in events]))
    return found


# ---- putting it together ------------------------------------------------------------

def find_exceptions(conn: sqlite3.Connection) -> list[ExceptionRow]:
    rates = {(row["carrier_code"], row["service_level"]): Decimal(row["rate_cents"]) / 100
             for row in conn.execute("SELECT * FROM rate_card")}
    found: list[ExceptionRow | None] = []
    for shipment in load_shipments(conn).values():
        found += [check_late(shipment), check_stalled(shipment), check_status_conflict(shipment)]
        found += [check_charge(shipment, bill, position, rates) for position, bill in enumerate(shipment.charges)]
        found += [check_claim(shipment, claim) for claim in shipment.claims]
    return [row for row in found if row is not None] + find_orphans(conn)


def reconcile(conn: sqlite3.Connection) -> int:
    """Rebuild the exceptions table. Returns how many problems were found."""
    with transaction(conn):
        return rebuild_exceptions(conn)


def rebuild_exceptions(conn: sqlite3.Connection) -> int:
    """The same, for a caller that already opened a transaction."""
    rows = find_exceptions(conn)
    conn.execute("DELETE FROM exceptions")
    for row in rows:
        values = {**vars(row), "calculation": json.dumps(row.calculation), "inputs": json.dumps(row.inputs),
                  "sources": json.dumps(row.sources)}
        conn.execute(f"INSERT INTO exceptions ({', '.join(values)}) VALUES ({', '.join('?' * len(values))})",
                     list(values.values()))
    return len(rows)
