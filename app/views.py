"""Shape database rows into what the page shows. No rules and no totals are worked out here."""

import json
import sqlite3
from datetime import date

from pipeline.audit import STATUS_NAMES, allowed_actions, current_status, history
from pipeline.ingest import read_csv_line
from pipeline.normalize import RecordError, day_text, money, time_text, to_usd, usd_text
from pipeline.reconcile import carrier_name, event_order, event_time, status_words

RAW_TABLES = {"orders": "order_id", "tracking_events": "event_id", "billing_records": "record_id"}


def list_item(row: sqlite3.Row) -> dict:
    names = ("id", "type", "rule", "order_id", "carrier_code", "tier", "amount_cents", "money_group", "problem")
    return {**{name: row[name] for name in names}, "carrier": carrier_name(row["carrier_code"])}


def problem_details(conn: sqlite3.Connection, row: sqlite3.Row) -> dict:
    status = current_status(conn, row["id"])
    return {**list_item(row), "explanation": row["explanation"], "calculation": json.loads(row["calculation"]),
            "status": STATUS_NAMES[status], "allowed_actions": allowed_actions(row["type"], status)}


def cell(text: str, differs: bool = False) -> dict:
    return {"text": text, "differs": differs}


def short_day(day: date) -> str:
    return day_text(day).rsplit(" ", 1)[0]


def names_of(rows: list[sqlite3.Row]) -> str:
    return ", ".join(sorted({carrier_name(row["carrier_code"]) for row in rows})) or "None"


def comparison(order: sqlite3.Row | None, events: list, bills: list, rate_cents: int | None, rules: set[str]) -> list[dict]:
    """The three systems side by side. 'differs' marks the values that cause a problem."""
    charges = [b for b in bills if b["record_type"] == "carrier_charge"]
    missing = "No matching order"
    status = events[-1]["status"] if events else None
    delivered = [event_time(e) for e in events if e["status"] == "Delivered"]
    late = bool(rules & {"late_delivered", "late_not_delivered"})
    billed = ", ".join(usd_text(to_usd(b["amount_cents"], b["currency"])) for b in charges)
    billing_problem = bool(rules & {"extra_bill", "billed_but_cancelled", "above_contract", "charge_without_order"})
    status_problem = bool(rules & {"cancelled_but_delivered", "complete_but_not_delivered", "update_after_delivery", "stalled",
                                  "tracking_without_order"})
    return [
        {"label": "Delivery",
         "order": cell(short_day(date.fromisoformat(order["promised_date"])) if order else missing, order is None),
         "tracking": cell(short_day(delivered[0].date()) if delivered else "Not delivered" if events else "No tracking", late),
         "bill": cell("")},
        {"label": "Price",
         "order": cell(money(rate_cents) if rate_cents is not None else "No rate" if order else "", "no_contracted_rate" in rules),
         "tracking": cell(""), "bill": cell(billed or "No bill", billing_problem)},
        {"label": "Status",
         "order": cell(order["status"] if order else "", "cancelled_but_delivered" in rules or "billed_but_cancelled" in rules),
         "tracking": cell(status_words(status).capitalize() if status else "No tracking", status_problem),
         "bill": cell("No bill" if not charges else "1 bill" if len(charges) == 1 else f"{len(charges)} bills", "extra_bill" in rules)},
        {"label": "Carrier",
         "order": cell(carrier_name(order["carrier_code"]) if order else "", "no_contracted_rate" in rules),
         "tracking": cell(names_of(events)), "bill": cell(names_of(charges), "carrier_mismatch" in rules)},
    ]


def raw_records(conn: sqlite3.Connection, rows: dict[str, list]) -> list[dict]:
    found = []
    for table, key in RAW_TABLES.items():
        for row in rows[table]:
            raw = conn.execute("SELECT source_file, line_number, content FROM raw_records WHERE id = ?",
                               (row["raw_id"],)).fetchone()
            found.append({"record_id": row[key], **dict(raw)})
    return found


def order_detail(conn: sqlite3.Connection, row: sqlite3.Row) -> dict:
    """Everything the three systems say about the order behind one exception."""
    order_id = row["order_id"]
    order = conn.execute("SELECT * FROM orders WHERE order_id = ?", (order_id,)).fetchone()
    events = sorted(conn.execute("SELECT * FROM tracking_events WHERE order_id = ?", (order_id,)).fetchall(), key=event_order)
    bills = conn.execute("SELECT * FROM billing_records WHERE order_id = ? ORDER BY record_date, record_id",
                         (order_id,)).fetchall()
    problems = conn.execute("SELECT * FROM exceptions WHERE order_id = ? ORDER BY amount_cents DESC, id", (order_id,)).fetchall()
    rate = conn.execute("SELECT rate_cents FROM rate_card WHERE carrier_code = ? AND service_level = ?",
                        (order["carrier_code"], order["service_level"])).fetchone() if order else None
    repair = conn.execute("SELECT evidence FROM repairs WHERE order_id = ?", (order_id,)).fetchone()
    return {
        "id": row["id"], "order_id": order_id,
        "order": {
            "customer_name": order["customer_name"], "tier": order["tier"], "carrier": carrier_name(order["carrier_code"]),
            "service_level": order["service_level"], "status": order["status"], "promised_date": order["promised_date"],
            "value_cents": order["value_cents"], "currency": order["currency"],
            "value_text": usd_text(to_usd(order["value_cents"], order["currency"])),
            "original_value_text": money(order["value_cents"], order["currency"]),
            "repair": repair["evidence"] if repair else None,
        } if order else None,
        "contracted_rate_cents": rate[0] if rate else None,
        "tracking_events": [{"event_id": e["event_id"], "status": status_words(e["status"]).capitalize(),
                             "time_text": time_text(event_time(e)), "event_time": e["event_time"],
                             "carrier": carrier_name(e["carrier_code"])} for e in events],
        "bills": [{"record_id": b["record_id"], "record_type": b["record_type"], "carrier": carrier_name(b["carrier_code"]),
                   "date_text": day_text(date.fromisoformat(b["record_date"])),
                   "amount_cents": b["amount_cents"], "currency": b["currency"],
                   "amount_text": usd_text(to_usd(b["amount_cents"], b["currency"])),
                   "original_amount_text": money(b["amount_cents"], b["currency"])} for b in bills],
        "comparison": comparison(order, events, bills, rate[0] if rate else None, {p["rule"] for p in problems}),
        "problems": [problem_details(conn, p) for p in problems],
        "total_cents": sum(p["amount_cents"] for p in problems),
        "history": history(conn, order_id),
        "raw_records": raw_records(conn, {"orders": [order] if order else [], "tracking_events": events, "billing_records": bills}),
    }


def quarantine_list(conn: sqlite3.Connection) -> list[dict]:
    """Every record set aside, open ones first, with the latest attempt to fix it."""
    rows = conn.execute("""
        SELECT q.id, q.source_file, q.line_number, q.record_key, q.field, q.reason, q.content, q.status, q.resolution, r.header,
               last.outcome AS last_outcome, last.reason AS last_reason, edited.content AS last_content
        FROM quarantine q JOIN raw_records r ON r.id = q.raw_id
        LEFT JOIN replays last ON last.id = (SELECT MAX(id) FROM replays WHERE quarantine_id = q.id)
        LEFT JOIN raw_records edited ON edited.id = last.raw_id
        ORDER BY q.status, q.source_file, q.line_number""")
    return [{**dict(row), "fields": record_fields(row["header"], row["last_content"] or row["content"])} for row in rows]


def record_fields(header: str | None, line: str) -> list[list[str]] | None:
    """Split a record into [name, value] pairs for the form. None if it is too damaged to split."""
    try:
        if header is not None:
            names, values = read_csv_line(header), read_csv_line(line)
            return [list(pair) for pair in zip(names, values)] if len(names) == len(values) else None
        pairs = json.loads(line, object_pairs_hook=list)
        simple = (line.lstrip().startswith("{") and all(isinstance(value, str) for _, value in pairs)
                  and len({name for name, _ in pairs}) == len(pairs))   # a repeated field needs the whole line
        return [list(pair) for pair in pairs] if simple else None
    except (RecordError, ValueError, RecursionError):
        return None
