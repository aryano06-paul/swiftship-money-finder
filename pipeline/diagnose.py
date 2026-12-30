"""Write the root causes and the two emails from the database, using templates.

No language model is involved. Each text separates what the records PROVE from
what is only LIKELY. tools/verify_outputs.py checks every figure afterwards.

    python -m pipeline.diagnose
"""

import json
import sqlite3
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

import config
from pipeline import db
from pipeline.normalize import day_text, money, rate_text, time_text, to_usd, usd_text
from pipeline.reconcile import (Shipment, amount_in_usd, carrier_name, event_time, load_shipments,
                                status_words)
from pipeline.run import build
from pipeline.summary import late_rates

SIGN_OFF = "Kind regards,\nSwiftShip Operations Team"


def spoken_name(code: str) -> str:
    """'Northline', or 'the carrier' when we do not know which one it is."""
    return "the carrier" if code == "UNKNOWN" else carrier_name(code)


def contracted_rate(conn: sqlite3.Connection, shipment: Shipment) -> Decimal | None:
    row = conn.execute("SELECT rate_cents FROM rate_card WHERE carrier_code = ? AND service_level = ?",
                       (shipment.order["carrier_code"], shipment.order["service_level"])).fetchone()
    return Decimal(row["rate_cents"]) / 100 if row else None


def duration_text(gap: timedelta) -> str:
    days, hours = gap.days, gap.seconds // 3600
    parts = [f"{n} {word}{'' if n == 1 else 's'}" for n, word in ((days, "day"), (hours, "hour")) if n]
    return " and ".join(parts) or "less than an hour"


# ---- root causes ----------------------------------------------------------------

def billing_facts(conn: sqlite3.Connection, shipment: Shipment) -> str:
    """Always show invoiced against contracted, even when they match."""
    rate = contracted_rate(conn, shipment)
    disputed = conn.execute("SELECT COUNT(*) FROM exceptions WHERE order_id = ? AND type = 'billing_overcharge'",
                            (shipment.order["order_id"],)).fetchone()[0]
    if not shipment.charges:
        return "No carrier invoice has arrived for this order yet."
    lines = []
    for bill in shipment.charges:
        text = f"{bill['record_id']} is for {amount_in_usd(bill['amount_cents'], bill['currency'])}."
        if bill["carrier_code"] != shipment.order["carrier_code"]:
            text += " It does not name the order's carrier, so no contracted rate applies."
        elif rate is None:
            text += " We found no contracted rate to compare it with."
        else:
            difference = to_usd(bill["amount_cents"], bill["currency"]) - rate
            text += f" The contracted rate is {usd_text(rate)}."
            if difference == 0:
                text += " They match." if disputed else " They match, so billing is not part of this problem."
            elif difference > 0:
                text += f" The invoice is {usd_text(difference)} higher."
            else:
                text += f" The invoice is {usd_text(-difference)} lower."
        lines.append(text)
    return " ".join(lines)


def longest_gap(shipment: Shipment) -> tuple[timedelta, sqlite3.Row, sqlite3.Row] | None:
    pairs = list(zip(shipment.events, shipment.events[1:]))
    if not pairs:
        return None
    return max(((event_time(b) - event_time(a), a, b) for a, b in pairs), key=lambda item: item[0])


def proven_facts(conn: sqlite3.Connection, shipment: Shipment) -> list[str]:
    order, carrier = shipment.order, spoken_name(shipment.order["carrier_code"])
    facts = [f"{order['customer_name']} was promised delivery by the end of {day_text(shipment.promised)}."]
    facts += [f"Tracking says \"{status_words(e['status'])}\" on {time_text(event_time(e))}." for e in shipment.events]
    if gap := longest_gap(shipment):
        length, before, after = gap
        facts.append(f"The longest wait between two updates was {duration_text(length)}, between "
                     f"\"{status_words(before['status'])}\" and \"{status_words(after['status'])}\".")
    facts.append(billing_facts(conn, shipment))
    rate = late_rates(conn)["by_carrier"].get(order["carrier_code"])
    if rate and order["carrier_code"] != "UNKNOWN":
        facts.append(f"{carrier} was late on {rate['late']} of {rate['orders']} orders this month.")
    return facts


def likely_cause(shipment: Shipment) -> str:
    """Reasoning, clearly labelled. The feeds never give a reason, so neither do we."""
    if not shipment.events:
        return "We have no tracking for this order, so we cannot say where it went wrong."
    carrier = spoken_name(shipment.events[0]["carrier_code"])   # whoever really moved the package
    picked_up = event_time(shipment.events[0]).date()
    if shipment.days_late and picked_up >= shipment.promised:
        return (f"The package probably started too late to arrive on time: {carrier} only collected it on "
                f"{day_text(picked_up)}, when it was already due. The records do not say whether it was packed late or "
                f"collected late, so check that before blaming {carrier}.")
    if shipment.days_late:
        return (f"The package probably waited inside {carrier}'s network, because the lost time falls after "
                f"{carrier} collected it. The tracking feed gives no reason for the wait, so only {carrier} can explain it.")
    if not shipment.delivered_at:
        return (f"The package may be lost, or {carrier} may have stopped sending updates. The records cannot tell us "
                "which one.")
    return "The delivery itself looks normal, so this is probably a paperwork error."


def next_step(row: sqlite3.Row, shipment: Shipment | None) -> str:
    carrier = spoken_name(row["carrier_code"])
    if row["type"] == "sla_breach" and shipment and not shipment.delivered_at:
        return (f"Call {carrier} today, get a confirmed delivery date and tell the customer. The penalty grows "
                "each day until it reaches the cap.")
    if row["type"] == "sla_breach":
        return (f"Ask {carrier} to explain the wait in writing, and use another carrier for this customer's urgent "
                "orders until they do. This money is already lost; the aim is to stop the next one.")
    if row["type"] == "stalled_shipment":
        return f"Call {carrier} today and ask where the package is, while there is still time to deliver it."
    if row["type"] == "billing_overcharge":
        return "Send the dispute email and hold the payment until the carrier replies."
    return "Hold the payment until someone finds the matching order or confirms there is none."


def diagnose_one(conn: sqlite3.Connection, number: int, row: sqlite3.Row, shipment: Shipment | None) -> str:
    parts = [f"## {number}. {row['order_id']}: {money(row['amount_cents'])}, {row['problem'].lower()}",
             "**What happened.** " + row["explanation"], "**What the records prove**"]
    facts = proven_facts(conn, shipment) if shipment else ["There is no order with this ID in the order file."]
    parts.append("\n".join(f"- {fact}" for fact in facts))
    if shipment:
        parts.append("**What is likely, but not proven.** " + likely_cause(shipment))
    parts.append("**How the figure is worked out**")
    parts.append("\n".join(f"- {step}" for step in json.loads(row["calculation"])))
    parts.append("**Next step.** " + next_step(row, shipment))
    return "\n\n".join(parts)


def diagnosis(conn: sqlite3.Connection) -> str:
    shipments = load_shipments(conn)
    rows = conn.execute("SELECT * FROM exceptions ORDER BY amount_cents DESC, id LIMIT 3").fetchall()
    rates = " and ".join(f"{share * 100:f}".rstrip("0").rstrip(".") + f"% a day for {tier}"
                         for tier, share in config.PENALTY_PER_DAY.items())
    intro = (f"# The three most expensive problems, {config.PERIOD_LABEL}\n\n"
             f"Based on the original sample data, as of {time_text(config.AS_OF)}. Penalty rates ({rates}) are our "
             "assumptions. Please check them against your contracts.")
    sections = [diagnose_one(conn, number, row, shipments.get(row["order_id"])) for number, row in enumerate(rows, 1)]
    return "\n\n".join([intro, *sections]) + "\n"


# ---- email 1: to a carrier ----------------------------------------------------------

def dispute_email(conn: sqlite3.Connection, exception_id: str) -> dict[str, str]:
    """A ready-to-send dispute for any billing overcharge."""
    row = conn.execute("SELECT * FROM exceptions WHERE id = ? AND type = 'billing_overcharge'", (exception_id,)).fetchone()
    if row is None:
        raise LookupError(f"{exception_id} is not a billing overcharge")
    shipment = load_shipments(conn)[row["order_id"]]
    inputs = json.loads(row["inputs"])
    bill = next(b for b in shipment.charges if b["record_id"] == inputs["bill_id"])
    first = shipment.charges[0]
    rate = contracted_rate(conn, shipment)
    # The bill's own carrier must answer for it, which is not always the order's carrier.
    carrier, claim = spoken_name(bill["carrier_code"]), money(row["amount_cents"])
    team = "billing team" if bill["carrier_code"] == "UNKNOWN" else f"{carrier} billing team"
    if first["carrier_code"] == bill["carrier_code"] != "UNKNOWN":
        already_billed = (f"You already billed this order on invoice {first['record_id']}, dated "
                          f"{day_text(date.fromisoformat(first['record_date']))}. We expect one invoice for each order.")
    else:   # no names or invoice numbers of one carrier in an email to another
        already_billed = "We already have another invoice for this order, and we expect only one."
    reply_by = day_text(config.AS_OF.date() + timedelta(days=config.CARRIER_REPLY_DAYS))

    # A good reply needs different proof in each case.
    reason, request, proof = {
        "above_contract": (
            f"The amount is above our contracted rate for {shipment.order['service_level']} delivery.",
            f"please send a credit note for {claim}, or a corrected invoice at the contracted rate",
            "a rate change that we signed"),
        "extra_bill": (
            already_billed,
            f"please cancel invoice {bill['record_id']} and send a credit note for {claim}",
            "proof of a second delivery"),
        "billed_but_cancelled": (
            "This order was cancelled, and our tracking records show no delivery." + (
                " They do show that you collected the package. If you charge for that, please send us the agreed fee separately."
                if shipment.events and shipment.events[0]["carrier_code"] == bill["carrier_code"] != "UNKNOWN" else ""),
            f"please cancel invoice {bill['record_id']} and send a credit note for {claim}",
            "proof of delivery"),
    }[row["rule"]]
    details = [f"Invoice: {bill['record_id']}, dated {day_text(date.fromisoformat(bill['record_date']))}",
               f"Order: {row['order_id']}"]
    # Never show one carrier the rate we agreed with another.
    if rate is not None and bill["carrier_code"] == shipment.order["carrier_code"]:
        details.append(f"Contracted rate: {usd_text(rate)}")
    details.append(f"Amount billed: {amount_in_usd(bill['amount_cents'], bill['currency'])}")
    if bill["currency"] != "USD":
        details.append(f"Exchange rate used: {rate_text(bill['currency'])}")
    details.append(f"Amount in dispute: {claim}")
    body = "\n\n".join([
        f"Hello {team},",
        f"We are disputing {claim} on invoice {bill['record_id']}. {reason}",
        "\n".join(f"- {line}" for line in details),
        f"By {reply_by}, {request}. If you believe the invoice is right, please reply by the same date with the document "
        f"that supports it, such as {proof}.",
        "If we have not paid this invoice yet, we will hold the disputed amount until this is settled. If we have already "
        "paid it, please send the credit to our account.",
        "Thank you for your help.", SIGN_OFF])
    return {"to": team, "subject": f"Dispute of invoice {bill['record_id']} for order {row['order_id']}",
            "body": body}


# ---- email 2: to a customer ------------------------------------------------------------

def customer_email(conn: sqlite3.Connection) -> dict[str, str]:
    """Write to the customer with the most valuable late order, preferring one still on its way."""
    row = conn.execute("SELECT * FROM exceptions WHERE type = 'sla_breach' "
                       "ORDER BY rule = 'late_not_delivered' DESC, amount_cents DESC, id LIMIT 1").fetchone()
    if row is None:
        raise LookupError("no order is late, so there is nothing to apologise for")
    shipment = load_shipments(conn)[row["order_id"]]
    order, carrier = shipment.order, spoken_name(row["carrier_code"])
    update_by = day_text(config.AS_OF.date() + timedelta(days=config.CUSTOMER_UPDATE_DAYS))
    promised = day_text(shipment.promised)
    if shipment.delivered_at:
        subject = f"Your late order {row['order_id']}"
        happened = f"Your order {row['order_id']} was due on {promised}. It arrived on {day_text(shipment.delivered_at.date())}."
        doing = f"We are asking {carrier} to explain what caused the delay."
        after = f"We will write to you again by the end of {update_by} with what we have found."
    else:
        subject = f"Your order {row['order_id']} is late"
        happened = f"Your order {row['order_id']} was due on {promised} and has not arrived yet."
        if shipment.events:
            last = shipment.events[-1]
            happened += (f" The latest update from {spoken_name(last['carrier_code'])}, our delivery partner, was \"{status_words(last['status'])}\" "
                         f"on {time_text(event_time(last))}.")
        doing = f"We are asking {carrier} where your package is now and when it will reach you."
        after = (f"We will write to you again by the end of {update_by}. If we have a confirmed delivery date by then, we "
                 "will share it. If we do not, we will tell you that too.")
    body = "\n\n".join([
        f"Hello {order['customer_name']} team,", happened,
        "We are sorry. You planned around the date we gave you, and we missed it.", doing,
        after + " You do not need to do anything for now.",
        "If the delay is causing you a problem, please reply to this email and tell us which items matter most.", SIGN_OFF])
    return {"to": order["customer_name"], "subject": subject, "body": body}


def email_file(email: dict[str, str]) -> str:
    return f"**To:** {email['to']}  \n**Subject:** {email['subject']}\n\n{email['body']}\n"


def write_outputs(conn: sqlite3.Connection, folder: Path = config.OUTPUT_DIR) -> None:
    # The dispute with the clearest evidence is a bill above the contracted rate, so we
    # use the largest of those and fall back to any other overcharge.
    dispute = conn.execute("SELECT id FROM exceptions WHERE type = 'billing_overcharge' "
                           "ORDER BY rule = 'above_contract' DESC, amount_cents DESC, id LIMIT 1").fetchone()["id"]
    folder.mkdir(exist_ok=True)
    for name, text in {"diagnosis.md": diagnosis(conn),
                       "email_carrier_dispute.md": email_file(dispute_email(conn, dispute)),
                       "email_customer_update.md": email_file(customer_email(conn))}.items():
        (folder / name).write_text(text, encoding="utf-8", newline="\n")


def main() -> None:
    # Always from a fresh copy of the seed files, never from a demo database someone has edited.
    conn = db.connect(":memory:")
    build(conn)
    write_outputs(conn)
    print(f"Wrote 3 files to {config.OUTPUT_DIR}")


if __name__ == "__main__":
    main()
