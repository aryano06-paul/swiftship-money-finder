"""Interview practice: break one record in a COPY of the data and print only the symptom.

    python tools/break_record.py                 a random case
    python tools/break_record.py --case 7        the same case again
    python tools/break_record.py --reveal        what was broken in the last case

The broken copy and its database go to private/practice/. The real seed files are only read.
"""

import argparse
import csv
import io
import json
import random
import shutil
import sqlite3
import sys
from collections.abc import Callable
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import config  # noqa: E402
from pipeline import db  # noqa: E402
from pipeline.normalize import money  # noqa: E402
from pipeline.run import build  # noqa: E402
from pipeline.summary import summarize  # noqa: E402

PRACTICE = config.ROOT / "private" / "practice"
FILES = ["orders.csv", "tracking_events.jsonl", "billing.csv", "rate_card.csv"]


def edit_line(folder: Path, conn: sqlite3.Connection, raw_id: int, change: Callable[[dict], None]) -> tuple[str, int, str, str]:
    """Change one line of the copied files. Returns file, line number, old text and new text."""
    raw = conn.execute("SELECT * FROM raw_records WHERE id = ?", (raw_id,)).fetchone()
    path = folder / raw["source_file"]
    lines = path.read_text(encoding="utf-8").split("\n")
    old = lines[raw["line_number"] - 1]
    if path.suffix == ".csv":
        names = next(csv.reader([lines[0]]))
        row = dict(zip(names, next(csv.reader([old]))))
        change(row)
        out = io.StringIO()
        csv.writer(out, lineterminator="").writerow(row.values())
        new = out.getvalue()
    else:
        row = json.loads(old)
        change(row)
        new = json.dumps(row)
    lines[raw["line_number"] - 1] = new
    path.write_text("\n".join(lines), encoding="utf-8", newline="\n")
    return raw["source_file"], raw["line_number"], old, new


def healthy_orders(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    """Delivered orders with one bill and no problem, so any new problem comes from our change."""
    return conn.execute("""
        SELECT o.*, b.raw_id AS bill_raw, e.raw_id AS delivered_raw FROM orders o
        JOIN billing_records b ON b.order_id = o.order_id AND b.record_type = 'carrier_charge'
        JOIN tracking_events e ON e.order_id = o.order_id AND e.status = 'Delivered'
        WHERE o.order_id NOT IN (SELECT order_id FROM exceptions) AND o.carrier_received IS NOT NULL
        -- skip orders whose row appears twice in the file, because the copy would confuse the exercise
        AND (SELECT COUNT(*) FROM raw_records r WHERE r.source_file = 'orders.csv'
             AND r.content LIKE o.order_id || ',%') = 1
        ORDER BY o.order_id""").fetchall()


# Each breakage: a name for the answer, and a function that breaks the chosen order.

def impossible_date(folder, conn, order, rng):
    return edit_line(folder, conn, order["raw_id"], lambda r: r.update(promised_date="30/02/2026"))


def month_first_date(folder, conn, order, rng):
    year, month, day = order["promised_date"].split("-")
    return edit_line(folder, conn, order["raw_id"], lambda r: r.update(promised_date=f"{month}/{day}/{year}"))


def wrong_carrier(folder, conn, order, rng):
    others = [c for c in ("NORTHLINE", "QUICKHAUL", "METRO_CARGO") if c != order["carrier_code"]]
    other = rng.choice(others)
    return edit_line(folder, conn, order["raw_id"], lambda r: r.update(carrier_code=other))


def amount_times_ten(folder, conn, order, rng):
    bill = conn.execute("SELECT * FROM billing_records WHERE raw_id = ?", (order["bill_raw"],)).fetchone()
    return edit_line(folder, conn, order["bill_raw"], lambda r: r.update(amount=f"{bill['amount_cents'] / 10:.2f}"))


def order_id_typo(folder, conn, order, rng):
    typo = f"ORD-{rng.randint(8000, 8999)}"
    return edit_line(folder, conn, order["bill_raw"], lambda r: r.update(order_id=typo))


def missing_order_id(folder, conn, order, rng):
    return edit_line(folder, conn, order["bill_raw"], lambda r: r.update(order_id=""))


def delivery_in_the_future(folder, conn, order, rng):
    event = conn.execute("SELECT * FROM tracking_events WHERE raw_id = ?", (order["delivered_raw"],)).fetchone()
    late_time = event["event_time"].replace("2026-", "2027-")
    return edit_line(folder, conn, order["delivered_raw"], lambda r: r.update(event_time=late_time))


def reused_event_id(folder, conn, order, rng):
    first = conn.execute("SELECT event_id FROM tracking_events WHERE order_id <> ? ORDER BY raw_id LIMIT 1",
                         (order["order_id"],)).fetchone()[0]
    return edit_line(folder, conn, order["delivered_raw"], lambda r: r.update(event_id=first))


BREAKAGES = {
    "The promised date is impossible, so the order was set aside": impossible_date,
    "The promised date was written month first, but we read dates day first": month_first_date,
    "The order names the wrong carrier": wrong_carrier,
    "The bill amount is ten times too high (a moved decimal point)": amount_times_ten,
    "The order ID on the bill has a typing error": order_id_typo,
    "The order ID on the bill is missing, so the bill was set aside": missing_order_id,
    "The delivery event has the wrong year, so it is in the future and was set aside": delivery_in_the_future,
    "The delivery event reuses another event's ID, so it was set aside as a conflicting duplicate": reused_event_id,
}


def picture(conn: sqlite3.Connection) -> dict:
    """What a person would notice on the dashboard."""
    summary = summarize(conn)
    rows = conn.execute("SELECT id, order_id, problem, amount_cents FROM exceptions").fetchall()
    return {"total": summary["total_cents"], "set_aside": summary["quarantined"],
            "problems": {row["id"]: f"{row['order_id']}: {row['problem']}, {money(row['amount_cents'])}" for row in rows}}


def describe_symptom(before: dict, after: dict) -> list[str]:
    lines = [f"Total at risk was {money(before['total'])}. It is now {money(after['total'])}.",
             f"Records set aside: {before['set_aside']} before, {after['set_aside']} now."]
    lines += [f"New in the problem list:  {text}" for key, text in after["problems"].items() if key not in before["problems"]]
    lines += [f"Gone from the problem list:  {text}" for key, text in before["problems"].items() if key not in after["problems"]]
    return lines


def make_case(number: int, folder: Path = PRACTICE) -> dict:
    """Break one record in a copy. Returns the symptom and the answer."""
    shutil.rmtree(folder, ignore_errors=True)
    folder.mkdir(parents=True)
    for name in FILES:
        shutil.copy(config.SEED_DIR / name, folder / name)
    original = db.connect(":memory:")
    build(original)
    rng = random.Random(number)
    names = list(BREAKAGES)
    name = names[number % len(names)]
    # A month-first date only goes unnoticed when the day could also be a month.
    orders = [o for o in healthy_orders(original) if name != names[1] or int(o["promised_date"][-2:]) < 12]
    order = rng.choice(orders)
    file, line, old, new = BREAKAGES[name](folder, original, order, rng)

    broken = db.connect(folder / "practice.db")
    build(broken, folder)
    case = {"case": number, "symptom": describe_symptom(picture(original), picture(broken)),
            "answer": {"what": name, "order": order["order_id"], "file": file, "line": line, "before": old, "after": new}}
    broken.close()
    original.close()
    (folder / "answer.json").write_text(json.dumps(case, indent=2, ensure_ascii=False), encoding="utf-8")
    return case


def main() -> int:
    parser = argparse.ArgumentParser(description="Practise tracing a broken record.")
    parser.add_argument("--case", type=int, help="repeat a case by its number")
    parser.add_argument("--reveal", action="store_true", help="show the answer to the last case")
    options = parser.parse_args()
    if options.reveal:
        answer_file = PRACTICE / "answer.json"
        if not answer_file.exists():
            print("There is no case yet. Run this without --reveal first.")
            return 1
        for name, value in json.loads(answer_file.read_text(encoding="utf-8"))["answer"].items():
            print(f"{name:>7}: {value}")
        return 0
    case = make_case(options.case if options.case is not None else random.randrange(10000))
    print(f"Case {case['case']}. One record is broken. This is what the VP noticed:\n")
    for text in case["symptom"]:
        print(f"  - {text}")
    print(f"\nFind the record and explain it. Files and practice.db are in {PRACTICE}")
    print("When you are done: python tools/break_record.py --reveal")
    return 0


if __name__ == "__main__":
    sys.exit(main())
