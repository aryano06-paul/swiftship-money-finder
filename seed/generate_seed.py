"""Create the sample files. The same seed number always gives identical files.

Run from the project folder:  python seed/generate_seed.py

The story of every special order is written out in SPECIAL_ORDERS, so you can
see what was planted. The random generator only fills in ordinary details such as
order values, hours and which date format a row uses.

This file repeats no pipeline code on purpose. It also writes
fault_manifest.json, the answer key, which only the tests may read.
"""

import csv
import io
import json
import random
import sys
from datetime import date, datetime, timedelta, timezone
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

SEED = 20261230
AS_OF = datetime(2026, 12, 30, 12, 0, tzinfo=timezone.utc)
HERE = Path(__file__).resolve().parent

NL, QH, MC = "NORTHLINE", "QUICKHAUL", "METRO_CARGO"
ENT, STD = "Enterprise", "Standard"

RATES = {
    (NL, "ground"): Decimal("110.00"), (NL, "express"): Decimal("220.00"),
    (QH, "ground"): Decimal("132.00"), (QH, "express"): Decimal("242.00"),
    (MC, "ground"): Decimal("121.00"), (MC, "express"): Decimal("231.00"),
}
TO_USD = {"USD": Decimal("1"), "EUR": Decimal("1.10"), "INR": Decimal("0.012")}
SYMBOL = {"USD": "$", "EUR": "\u20ac", "INR": "\u20b9"}

# Invented companies. Each customer always has the same tier.
CUSTOMERS = {
    ENT: ["Alderbrook Foods", "Corvane Medical", "Halden Optics", "Junipero Home",
          "Marrowby Tools", "Pellworth Auto", "Tessaly Labs"],
    STD: ["Bramblewick Books", "Dovetail Toys", "Fernhollow Tea", "Kitepaper Studio",
          "Lanternfish Bikes", "Osprey Lane Candles", "Quillmark Prints", "Wrenfield Garden"],
}

# (carrier, tier, story, extra details). "days" is the number of days late.
SPECIAL_ORDERS = [
    # Late and delivered: 10, of which 2 are also overcharged
    (NL, ENT, "late", {"days": 4, "over": "38.00"}),
    (NL, ENT, "late", {"days": 3, "over": "27.50"}),
    (NL, ENT, "late", {"days": 6}),               # past the 20% cap
    (NL, ENT, "late", {"days": 2}),
    (NL, ENT, "late", {"days": 3, "claim": "180.00"}),
    (NL, STD, "late", {"days": 2}),
    (QH, ENT, "late", {"days": 2}),
    (QH, STD, "late", {"days": 3, "claim": "45.00"}),
    (MC, STD, "late", {"days": 1}),
    (MC, ENT, "late", {"days": 1}),
    # Late and still not delivered: 2
    (NL, ENT, "late_open", {"days": 3}),
    (QH, STD, "late_open", {"days": 2}),
    # Silent for more than 48 hours: 1 is also late, 5 are not late yet
    (NL, STD, "stalled_late", {"days": 3}),
    (NL, ENT, "stalled", {}),
    (QH, ENT, "stalled", {}),
    (QH, STD, "stalled", {}),
    (MC, ENT, "stalled", {}),
    (MC, STD, "stalled", {}),
    # Billed above contract, delivered on time
    (NL, STD, "on_time", {"over": "33.00"}),
    (QH, ENT, "on_time", {"over": "48.40"}),
    (MC, STD, "on_time", {"over": "24.20"}),
    # Billed above contract but inside the tolerance. The first is exactly on it.
    (NL, ENT, "on_time", {"within": "2.20", "service": "ground"}),
    (QH, STD, "on_time", {"within": "1.75"}),
    (MC, STD, "on_time", {"within": "2.00"}),
    (MC, ENT, "on_time", {"within": "1.10"}),
    # A second invoice for the same shipment
    (NL, ENT, "on_time", {"second_bill": True}),
    (QH, STD, "on_time", {"second_bill": True}),
    (MC, ENT, "on_time", {"second_bill": True}),
    # Cancelled orders
    (NL, STD, "cancelled", {"billed": True}),
    (MC, ENT, "cancelled", {"billed": True}),
    (MC, STD, "cancelled", {"billed": False}),
    (QH, ENT, "cancelled_delivered", {}),
    # Missing carrier code in the order file
    (NL, STD, "on_time", {"blank_carrier": True}),
    (QH, ENT, "on_time", {"blank_carrier": True}),
    (MC, STD, "on_time", {"blank_carrier": True}),
    (None, STD, "on_time", {"blank_carrier": True}),  # tracking and billing disagree
    # The invoice came from a different carrier than the one on the order
    (QH, STD, "on_time", {"bill_carrier": MC}),
    # The order file says Complete but tracking shows it is still on its way
    (MC, STD, "moving", {"erp_status": "Complete"}),
    # A customer asks for a refund although the order arrived on time
    (NL, ENT, "on_time", {"claim": "260.00"}),
    (MC, STD, "on_time", {"claim": "75.00"}),
]
# Ordinary orders with nothing wrong. "moving" is on its way and on schedule.
ORDINARY_ORDERS = [
    *[(NL, tier, "on_time", {}) for tier in (ENT, STD, STD, STD)],
    *[(QH, tier, "on_time", {}) for tier in (ENT, ENT, STD, STD, STD, STD)],
    *[(MC, tier, "on_time", {}) for tier in (ENT, ENT, STD, STD, STD)],
    (NL, STD, "moving", {}), (QH, ENT, "moving", {}), (QH, STD, "moving", {}),
    (MC, ENT, "moving", {}), (MC, STD, "moving", {}),
]


def cents(value: Decimal) -> Decimal:
    return value.quantize(Decimal("0.01"), ROUND_HALF_UP)


class SeedBuilder:
    """Collects rows for the three files and notes every planted fault."""

    def __init__(self) -> None:
        self.rng = random.Random(SEED)
        self.orders: list[dict] = []
        self.events: list[dict] = []      # each has a private "_received" sort key
        self.bills: list[dict] = []
        self.faults: list[dict] = []
        self.exceptions: list[dict] = []
        self.final_status: dict[str, str] = {}
        self.next_event = 50001
        self.next_bill = 3001
        self.next_claim = 7001

    # ---- writing the answer key -------------------------------------------
    def fault(self, name: str, file: str, record_id: str, expected: str) -> None:
        self.faults.append({"fault": name, "file": file, "record_id": record_id, "expected": expected})

    def expect(self, exception_id: str, kind: str, rule: str, order_id: str) -> None:
        self.exceptions.append({"id": exception_id, "type": kind, "rule": rule, "order_id": order_id})

    # ---- messy formats ----------------------------------------------------
    def messy_date(self, day: date) -> str:
        style = self.rng.randrange(3)
        if style == 0:
            return day.isoformat()
        if style == 1:
            return day.strftime("%d/%m/%Y")
        return f"{day.day} {day.strftime('%b')} {day.year}"

    def messy_time(self, moment: datetime) -> str:
        style = self.rng.randrange(8)
        if style == 0:
            return moment.strftime("%d/%m/%Y %H:%M")
        if style == 1:
            return f"{moment.day} {moment.strftime('%b')} {moment.year} {moment.strftime('%H:%M')}"
        if style == 2:   # the same moment written in India time
            return moment.astimezone(timezone(timedelta(hours=5, minutes=30))).isoformat()
        if style == 3:   # no time zone, which we read as UTC
            return moment.strftime("%Y-%m-%dT%H:%M:%S")
        return moment.strftime("%Y-%m-%dT%H:%M:%SZ")

    def messy_money(self, amount: Decimal, currency: str) -> str:
        style = self.rng.randrange(3)
        if style == 0:
            return f"{SYMBOL[currency]}{amount:,.2f}"
        if style == 1 and amount == amount.to_integral_value():
            return str(int(amount))
        return f"{amount:,.2f}"

    # ---- building rows ----------------------------------------------------
    def add_event(self, order_id: str, carrier: str, status: str, moment: datetime) -> dict:
        received = moment + timedelta(minutes=self.rng.randint(5, 90))
        event = {
            "event_id": f"EV-{self.next_event}", "order_id": order_id, "carrier_code": carrier,
            "status": status, "event_time": self.messy_time(moment),
            "received_at": received.strftime("%Y-%m-%dT%H:%M:%SZ"), "_received": received,
        }
        self.next_event += 1
        self.events.append(event)
        return event

    def add_bill(self, kind: str, order_id: str, carrier: str, usd: Decimal, day: date,
                 currency: str = "USD") -> str:
        if kind == "carrier_charge":
            record_id, self.next_bill = f"INV-{self.next_bill}", self.next_bill + 1
        else:
            record_id, self.next_claim = f"CLM-{self.next_claim}", self.next_claim + 1
        amount = cents(usd / TO_USD[currency])
        self.bills.append({
            "record_id": record_id, "record_type": kind, "order_id": order_id, "carrier_code": carrier,
            "amount": self.messy_money(amount, currency), "currency": currency,
            "record_date": self.messy_date(day),
        })
        return record_id

    def at(self, day: date, first_hour: int, last_hour: int) -> datetime:
        return datetime(day.year, day.month, day.day, self.rng.randint(first_hour, last_hour),
                        self.rng.randrange(0, 60, 5), tzinfo=timezone.utc)

    def add_order(self, number: int, carrier: str | None, tier: str, story: str, extra: dict) -> None:
        rng = self.rng
        order_id = f"ORD-{number}"
        service = extra.get("service") or rng.choice(["ground", "ground", "express"])
        currency = rng.choice(["USD", "USD", "USD", "EUR", "INR"])
        usd_value = Decimal(rng.randrange(1200, 4900, 20) if tier == ENT else rng.randrange(180, 940, 10))
        value = cents(usd_value / TO_USD[currency])
        if currency == "INR":
            value = value.quantize(Decimal("1"))
        # For the one order whose carrier cannot be repaired, the two feeds disagree.
        tracking_carrier = carrier or QH
        bill_carrier = extra.get("bill_carrier") or carrier or MC

        promised, first_day = self.add_story(order_id, tracking_carrier, story, extra)
        self.orders.append({
            "order_id": order_id, "customer_name": rng.choice(CUSTOMERS[tier]), "tier": tier,
            "carrier_code": "" if extra.get("blank_carrier") else carrier, "service_level": service,
            "order_value": self.messy_money(value, currency), "currency": currency,
            "promised_date": self.messy_date(promised),
            "status": extra.get("erp_status") or {
                "on_time": "Complete", "late": "Complete", "cancelled": "Cancelled",
                "cancelled_delivered": "Cancelled"}.get(story, "Shipped"),
        })
        if extra.get("erp_status"):
            self.fault("complete but not delivered", "orders.csv", order_id, "review")
            self.expect(f"CNF-{order_id}", "orphan_or_conflict", "complete_but_not_delivered", order_id)
        self.add_billing(order_id, carrier, bill_carrier, service, story, extra, first_day)
        if extra.get("blank_carrier"):
            if carrier:
                self.fault("missing carrier, repairable", "orders.csv", order_id, carrier)
            else:
                self.fault("missing carrier, not repairable", "orders.csv", order_id, "UNKNOWN")

    def add_story(self, order_id: str, carrier: str, story: str, extra: dict) -> tuple[date, date]:
        """Add the tracking events. Returns the promised date and the pickup date."""
        rng, days = self.rng, extra.get("days", 0)
        today, one_day = AS_OF.date(), timedelta(days=1)

        if story in ("on_time", "late", "cancelled_delivered"):
            promised = date(2026, 12, rng.randint(7, 22))
            delivered = promised + days * one_day if days else promised - rng.randint(0, 1) * one_day
            start = promised - 4 * one_day
            self.add_event(order_id, carrier, "PickedUp", self.at(start, 9, 18))
            self.add_event(order_id, carrier, "InTransit", self.at(start + one_day, 6, 20))
            if story == "late":
                self.add_event(order_id, carrier, "Delayed", self.at(promised, 8, 20))
            else:
                self.add_event(order_id, carrier, "InTransit", self.at(start + 2 * one_day, 6, 20))
            self.add_event(order_id, carrier, "OutForDelivery", self.at(delivered, 6, 9))
            self.add_event(order_id, carrier, "Delivered", self.at(delivered, 10, 18))
            self.final_status[order_id] = "Delivered"
            if story == "late":
                self.fault("late and delivered", "orders.csv", order_id, f"{days} days late")
                self.expect(f"SLA-{order_id}", "sla_breach", "late_delivered", order_id)
            if story == "cancelled_delivered":
                self.fault("cancelled but delivered", "orders.csv", order_id, "review")
                self.expect(f"CNF-{order_id}", "orphan_or_conflict", "cancelled_but_delivered", order_id)
            return promised, start

        if story == "cancelled":
            promised = date(2026, 12, rng.randint(10, 20))
            start = promised - 4 * one_day
            if extra["billed"]:   # the carrier collected it before the cancellation
                self.add_event(order_id, carrier, "PickedUp", self.at(start, 9, 16))
                self.final_status[order_id] = "PickedUp"
            return promised, start

        # Everything below has not been delivered yet.
        last_day = date(2026, 12, 29)
        promised = today + rng.randint(0, 3) * one_day
        if story in ("late_open", "stalled_late"):
            promised = today - days * one_day
        if story == "stalled_late":
            last_day = date(2026, 12, 26)
        if story == "stalled":
            last_day = date(2026, 12, rng.randint(25, 27))
        start = last_day - 2 * one_day
        last_status = "Delayed" if story == "late_open" else "InTransit"
        self.add_event(order_id, carrier, "PickedUp", self.at(start, 9, 18))
        self.add_event(order_id, carrier, "InTransit", self.at(start + one_day, 6, 20))
        self.add_event(order_id, carrier, last_status, self.at(last_day, 8, 20))
        self.final_status[order_id] = last_status

        if story in ("late_open", "stalled_late"):
            self.fault("late and not delivered" if story == "late_open" else "stalled and late",
                       "orders.csv", order_id, f"{days} days late")
            self.expect(f"SLA-{order_id}", "sla_breach", "late_not_delivered", order_id)
        if story == "stalled":
            self.fault("stalled, not late", "tracking_events.jsonl", order_id, "at risk")
        if story in ("stalled", "stalled_late"):
            self.expect(f"STL-{order_id}", "stalled_shipment", "stalled", order_id)
        return promised, start

    def add_billing(self, order_id: str, carrier: str | None, bill_carrier: str, service: str,
                    story: str, extra: dict, first_day: date) -> None:
        if story == "cancelled" and not extra["billed"]:
            return
        rate = RATES[(carrier or bill_carrier, service)]
        bill_day = first_day + timedelta(days=2)
        amount = rate + Decimal(extra.get("over") or extra.get("within") or "0")
        # Use a foreign currency only where the amount converts exactly, so an
        # ordinary bill is not off by a fraction of a cent.
        choices = [c for c in ("USD", "USD", "EUR", "INR") if cents(amount / TO_USD[c]) * TO_USD[c] == amount]
        bill = self.add_bill("carrier_charge", order_id, bill_carrier, amount, bill_day, self.rng.choice(choices))
        if extra.get("over"):
            self.fault("billed above contract", "billing.csv", bill, f"{extra['over']} USD over")
            self.expect(f"OVR-{bill}", "billing_overcharge", "above_contract", order_id)
            if story == "late":
                self.fault("late and overcharged", "orders.csv", order_id, "both flags")
        if extra.get("within"):
            self.fault("inside tolerance", "billing.csv", bill, "no exception")
        if story == "cancelled":
            self.fault("bill for cancelled order", "billing.csv", bill, "full bill")
            self.expect(f"OVR-{bill}", "billing_overcharge", "billed_but_cancelled", order_id)
        if carrier is None:
            self.expect(f"ORP-{bill}", "orphan_or_conflict", "no_contracted_rate", order_id)
        elif extra.get("bill_carrier"):
            self.fault("carrier mismatch", "billing.csv", bill, "review")
            self.expect(f"ORP-{bill}", "orphan_or_conflict", "carrier_mismatch", order_id)
        if extra.get("second_bill"):
            second = self.add_bill("carrier_charge", order_id, bill_carrier, rate, bill_day + timedelta(days=3))
            self.fault("second invoice", "billing.csv", second, "full bill")
            self.expect(f"OVR-{second}", "billing_overcharge", "extra_bill", order_id)
        if extra.get("claim"):
            claim = self.add_bill("refund_claim", order_id, bill_carrier, Decimal(extra["claim"]), date(2026, 12, 28))
            if story == "late":
                self.fault("claim on late order", "billing.csv", claim, "linked, adds nothing")
            else:
                self.fault("claim on on-time order", "billing.csv", claim, "full claim")
                self.expect(f"ORP-{claim}", "orphan_or_conflict", "claim_on_time_delivery", order_id)

    # ---- records that match no order --------------------------------------
    def add_orphans(self) -> None:
        for order_id, carrier, usd in [("ORD-9107", NL, "220.00"), ("ORD-9122", QH, "132.00"),
                                       ("ORD-9135", MC, "121.00"), ("ORD-9148", NL, "110.00")]:
            bill = self.add_bill("carrier_charge", order_id, carrier, Decimal(usd), date(2026, 12, 17))
            self.fault("bill with no order", "billing.csv", bill, "full bill")
            self.expect(f"ORP-{bill}", "orphan_or_conflict", "charge_without_order", order_id)
        claim = self.add_bill("refund_claim", "ORD-9160", QH, Decimal("95.00"), date(2026, 12, 21))
        self.fault("claim with no order", "billing.csv", claim, "full claim")
        self.expect(f"ORP-{claim}", "orphan_or_conflict", "claim_without_order", "ORD-9160")
        for order_id, carrier, status, day in [("ORD-9201", QH, "PickedUp", 15), ("ORD-9201", QH, "InTransit", 16),
                                               ("ORD-9214", MC, "InTransit", 18)]:
            event = self.add_event(order_id, carrier, status, self.at(date(2026, 12, day), 8, 18))
            self.fault("tracking with no order", "tracking_events.jsonl", event["event_id"], order_id)
        for order_id in ("ORD-9201", "ORD-9214"):
            self.expect(f"TRK-{order_id}", "orphan_or_conflict", "tracking_without_order", order_id)

    # ---- repeats, late arrivals and unreadable records ----------------------
    def make_events_arrive_late(self) -> None:
        """For 8 delivered orders, an early event reaches us after the delivery event."""
        delivered = sorted(o for o, s in self.final_status.items() if s == "Delivered")
        for order_id in sorted(self.rng.sample(delivered, 8)):
            events = [e for e in self.events if e["order_id"] == order_id]
            straggler = self.rng.choice(events[1:4])
            received = events[-1]["_received"] + timedelta(hours=self.rng.randint(2, 20))
            straggler["_received"] = received
            straggler["received_at"] = received.strftime("%Y-%m-%dT%H:%M:%SZ")
            self.fault("events out of order", "tracking_events.jsonl", order_id, "Delivered")

    def order_rows(self) -> list[dict]:
        rows = list(self.orders)
        repeats = self.rng.sample(range(len(self.orders)), 4)
        for index in repeats[:3]:
            rows.append(dict(self.orders[index]))
            self.fault("identical order row", "orders.csv", self.orders[index]["order_id"], "skipped")
        # One order comes back with different details. We keep the first version.
        changed = dict(self.orders[repeats[3]], promised_date="2026-12-29", order_value="999.00")
        rows.append(changed)
        self.fault("conflicting order row", "orders.csv", changed["order_id"], "conflicting duplicate")
        details = {"customer_name": "Fernhollow Tea", "tier": STD, "carrier_code": QH, "service_level": "ground",
                   "status": "Processing"}
        rows.insert(20, {"order_id": "ORD-1061", "order_value": "420.00", "currency": "USD",
                         "promised_date": "31/02/2026", **details})
        rows.insert(41, {"order_id": "ORD-1062", "order_value": "515.00", "currency": "XYZ",
                         "promised_date": "2026-12-31", **details})
        self.fault("unreadable: impossible date", "orders.csv", "ORD-1061",
                   'promised_date "31/02/2026" is not a real date')
        self.fault("unreadable: unknown currency", "orders.csv", "ORD-1062",
                   'currency "XYZ" is not one we can convert (EUR, INR, USD)')
        return rows

    def event_lines(self) -> list[str]:
        def as_line(event: dict) -> str:
            return json.dumps({k: v for k, v in event.items() if not k.startswith("_")})

        self.events.sort(key=lambda e: (e["_received"], e["event_id"]))
        lines = [as_line(e) for e in self.events]
        chosen = self.rng.sample(range(len(self.events)), 7)
        for index in chosen[:6]:
            lines.append(lines[index])
            self.fault("identical event", "tracking_events.jsonl", self.events[index]["event_id"], "skipped")
        original = self.events[chosen[6]]
        lines.append(as_line(dict(original, status="Delayed", event_time="2026-12-01T03:00:00Z")))
        self.fault("conflicting event", "tracking_events.jsonl", original["event_id"], "conflicting duplicate")

        moving = self.first_undelivered()
        base = {"order_id": moving["order_id"], "carrier_code": moving["carrier_code"]}
        lines.insert(60, json.dumps({"event_id": "EV-59001", **base, "status": "Teleported",
                                     "event_time": "2026-12-28T10:00:00Z", "received_at": "2026-12-28T10:20:00Z"}))
        lines.insert(120, json.dumps({"event_id": "EV-59002", **base, "status": "Delivered",
                                      "event_time": "2027-01-04T10:00:00Z", "received_at": "2026-12-30T08:00:00Z"}))
        lines.insert(150, f'{{"event_id": "EV-59003", "order_id": "{moving["order_id"]}", "carrier_code": "NORTH')
        self.fault("unreadable: unknown status", "tracking_events.jsonl", "EV-59001",
                   'status "Teleported" is not a tracking status we know')
        self.fault("unreadable: event after as-of time", "tracking_events.jsonl", "EV-59002",
                   'event_time "2027-01-04T10:00:00Z" is in the future')
        self.fault("unreadable: broken JSON", "tracking_events.jsonl", "EV-59003", "the line is damaged: it is not valid JSON")
        return lines

    def first_undelivered(self) -> dict:
        return next(o for o in self.orders if self.final_status.get(o["order_id"]) == "InTransit")

    def bill_rows(self) -> list[dict]:
        rows = list(self.bills)
        target = self.first_undelivered()
        base = {"record_type": "carrier_charge", "currency": "USD", "record_date": "2026-12-28"}
        rows.insert(15, {"record_id": "INV-3901", "order_id": target["order_id"],
                         "carrier_code": target["carrier_code"], "amount": "one hundred", **base})
        rows.insert(48, {"record_id": "INV-3902", "order_id": "", "carrier_code": MC, "amount": "121.00", **base})
        self.fault("unreadable: amount is not a number", "billing.csv", "INV-3901",
                   'amount "one hundred" is not a number')
        self.fault("unreadable: missing order ID", "billing.csv", "INV-3902", "order_id is missing")
        return rows

    def build(self) -> dict[str, str]:
        """Return the finished files as text, keyed by file name."""
        plans = SPECIAL_ORDERS + ORDINARY_ORDERS
        assert len(plans) == 60, len(plans)
        self.rng.shuffle(plans)
        for offset, (carrier, tier, story, extra) in enumerate(plans):
            self.add_order(1001 + offset, carrier, tier, story, extra)
        self.add_orphans()
        self.make_events_arrive_late()
        orders, events, bills = self.order_rows(), self.event_lines(), self.bill_rows()
        rates = [{"carrier_code": c, "service_level": s, "contracted_rate_usd": str(r)} for (c, s), r in RATES.items()]
        manifest = {"faults": self.faults, "expected_exceptions": sorted(self.exceptions, key=lambda e: e["id"]),
                    "final_status": self.final_status}
        return {
            "orders.csv": to_csv(orders, ["order_id", "customer_name", "tier", "carrier_code", "service_level",
                                          "order_value", "currency", "promised_date", "status"]),
            "tracking_events.jsonl": "\n".join(events) + "\n",
            "billing.csv": to_csv(bills, ["record_id", "record_type", "order_id", "carrier_code", "amount",
                                          "currency", "record_date"]),
            "rate_card.csv": to_csv(rates, ["carrier_code", "service_level", "contracted_rate_usd"]),
            "fault_manifest.json": json.dumps(manifest, indent=2) + "\n",
        }


def to_csv(rows: list[dict], columns: list[str]) -> str:
    out = io.StringIO()
    writer = csv.DictWriter(out, columns, lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)
    return out.getvalue()


def write_seed(folder: Path) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    for name, text in SeedBuilder().build().items():
        (folder / name).write_text(text, encoding="utf-8", newline="\n")


if __name__ == "__main__":
    target = Path(sys.argv[1]) if len(sys.argv) > 1 else HERE
    write_seed(target)
    print(f"Wrote 5 files to {target}")
