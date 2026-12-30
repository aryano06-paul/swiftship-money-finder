"""Check every ID, date and dollar figure in the written documents against the database.

    python tools/verify_outputs.py                 checks outputs/ and CUSTOMER_HANDOVER.md if it exists
    python tools/verify_outputs.py some_file.md    checks one file

How it works. Each order has a set of facts: its own amounts, dates and record IDs.
A line that names an order may only use that order's facts. Other lines may use the
facts of the orders named in the same section, plus overall totals. A real figure
next to the wrong order is therefore an error too.
"""

import json
import re
import sqlite3
import sys
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import Decimal
from itertools import combinations
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import config  # noqa: E402
from pipeline import db  # noqa: E402
from pipeline.normalize import SYMBOLS, parse_date, rate_text, round_to_cents, to_usd  # noqa: E402
from pipeline.reconcile import carrier_name  # noqa: E402
from pipeline.run import build  # noqa: E402
from pipeline.summary import summarize  # noqa: E402

DOCUMENTS = ["diagnosis.md", "email_carrier_dispute.md", "email_customer_update.md"]
HANDOVER = "CUSTOMER_HANDOVER.md"

ID = re.compile(r"\b(?:ORD|INV|CLM|EV)-\d+\b")
MONEY = re.compile(r"([$\u20ac\u20b9])\s?(\d[\d,]*(?:\.\d+)?)(\s?(?:k|m|thousand|million)\b)?", re.IGNORECASE)
MONTH = (r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|sep(?:tember)?|oct(?:ober)?|"
         r"nov(?:ember)?|dec(?:ember)?)")
DATE = re.compile(rf"\b(\d{{1,2}}) ({MONTH})\b(?: (\d{{4}}))?|\b({MONTH}) (\d{{1,2}})\b(?!\d)(?:, (\d{{4}}))?|"
                  r"\b(\d{4}-\d{2}-\d{2})\b|\b(\d{1,2}/\d{1,2}/\d{4})\b", re.IGNORECASE)
CLOCK = re.compile(r"\b(\d{1,2}:\d{2})\b")
LATE_COUNT = re.compile(r"\b(\d+) (?:out )?of (?:the |its |their )?(\d+) orders\b")
# Labels that say what kind of figure follows. A real figure under the wrong label is still wrong.
CONTRACTED = re.compile(r"contracted rate[^$\n]{0,25}\$([\d,.]*\d)", re.IGNORECASE)
BILLED = re.compile(r"amount billed[^$\u20ac\u20b9\n]{0,10}([$\u20ac\u20b9])([\d,.]*\d)", re.IGNORECASE)
DISPUTED = re.compile(r"(?:in dispute|disput(?:e|ing)|credit note for)[^$\n]{0,10}\$([\d,.]*\d)", re.IGNORECASE)
# "Late deliveries cost $875.10" uses a real total, but of the wrong kind of problem.
LABELLED_TOTALS = {kind: re.compile(label + r"\w*(?:(?! and) \w+){0,3}:? \$([\d,.]*\d)", re.IGNORECASE) for kind, label in {
    "sla_breach": r"late (?:deliver|penalt)", "billing_overcharge": r"overcharge",
    "stalled_shipment": r"(?:stuck|stalled) (?:package|shipment)"}.items()}
NUMBER_WORDS = {word: str(number) for number, word in enumerate(
    "one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen".split(), start=1)}
DAYS_LATE = re.compile(r"\b(\d+) days? late\b")
DAILY_RATE = re.compile(r"(\d+(?:\.\d+)?)% (?:a|per) day")
OTHER_MONEY = re.compile(r"\d[\d,.]* ?(?:USD|EUR|INR|dollars|euros|rupees)\b|[\u00a3\u00a5]\s?\d[\d,.]*", re.IGNORECASE)
PLACEHOLDER = re.compile(r"\bTODO\b|\bTBD\b|\bXX+\b|\{[^}\n]*\}|\[(?!x\]| \])[^\]\n]*\](?!\()|lorem ipsum", re.IGNORECASE)


@dataclass
class Facts:
    """What may truthfully be said about one order, or about the whole month."""
    ids: set[str] = field(default_factory=set)
    money: set[tuple[str, int]] = field(default_factory=set)    # (currency symbol, cents)
    dates: set[date] = field(default_factory=set)
    clocks: set[str] = field(default_factory=set)
    contracted: set[int] = field(default_factory=set)
    billed: set[tuple[str, int]] = field(default_factory=set)
    disputed: set[int] = field(default_factory=set)
    days_late: set[int] = field(default_factory=set)
    totals_of_type: set[tuple[str, int]] = field(default_factory=set)

    def add_text(self, text: str) -> None:
        """Take the figures out of a stored calculation or explanation."""
        self.money |= {(sign, to_cents(number)) for sign, number, _ in MONEY.findall(text)}

    def merge(self, other: "Facts") -> None:
        for name in vars(self):
            getattr(self, name).update(getattr(other, name))


def to_cents(number: str) -> int:
    return round_to_cents(Decimal(number.replace(",", "")))


def add_amount(facts: Facts, cents: int, currency: str) -> set[tuple[str, int]]:
    """Add an amount in its own currency and in dollars. Returns both."""
    sign = {code: symbol for symbol, code in SYMBOLS.items()}[currency]
    both = {(sign, cents), ("$", round_to_cents(to_usd(cents, currency)))}
    facts.money |= both
    return both


def order_facts(conn: sqlite3.Connection) -> dict[str, Facts]:
    """Collect the facts of every order, including the orders we only know from orphans."""
    facts: dict[str, Facts] = {}
    for row in conn.execute("SELECT * FROM orders"):
        f = facts.setdefault(row["order_id"], Facts())
        add_amount(f, row["value_cents"], row["currency"])
        f.dates.add(date.fromisoformat(row["promised_date"]))
        rate = conn.execute("SELECT rate_cents FROM rate_card WHERE carrier_code = ? AND service_level = ?",
                            (row["carrier_code"], row["service_level"])).fetchone()
        if rate:
            f.money.add(("$", rate[0]))
            f.contracted.add(rate[0])
    for row in conn.execute("SELECT * FROM tracking_events"):
        f = facts.setdefault(row["order_id"], Facts())
        moment = datetime.fromisoformat(row["event_time"])
        f.ids.add(row["event_id"])
        f.dates.add(moment.date())
        f.clocks.add(f"{moment:%H:%M}")
    for row in conn.execute("SELECT * FROM billing_records"):
        f = facts.setdefault(row["order_id"], Facts())
        f.ids.add(row["record_id"])
        f.billed |= add_amount(f, row["amount_cents"], row["currency"])
        f.dates.add(date.fromisoformat(row["record_date"]))
    for row in conn.execute("SELECT * FROM exceptions"):
        f = facts[row["order_id"]]
        f.money.add(("$", row["amount_cents"]))
        f.add_text(row["explanation"])
        if row["type"] == "billing_overcharge":
            f.disputed.add(row["amount_cents"])
        if row["type"] == "sla_breach":
            f.days_late.add(json.loads(row["inputs"])["days_late"])
        for step in json.loads(row["calculation"]):
            f.add_text(step)
    for row in conn.execute("SELECT order_id, SUM(amount_cents) AS cents FROM exceptions GROUP BY order_id"):
        facts[row["order_id"]].money.add(("$", row["cents"]))
    for order_id, f in facts.items():
        f.ids.add(order_id)
        f.dates.add(config.AS_OF.date())
        f.clocks.add(f"{config.AS_OF:%H:%M}")
    return facts


def overall_facts(conn: sqlite3.Connection) -> tuple[Facts, dict[str, tuple[int, int]]]:
    """Totals and the dates we set ourselves. Returns the facts and the late count for each carrier and overall."""
    s = summarize(conn)
    amounts = [s["total_cents"], s["estimate_cents"], s["assumed_cents"], round_to_cents(config.TOLERANCE_MIN_USD)]
    # What can still be recovered or prevented, added together: everything that is not already lost.
    amounts.append(s["by_group"]["claim_back"]["amount_cents"] + s["by_group"]["prevent"]["amount_cents"])
    # Every true subtotal may be quoted: by type, by carrier, by type and tier, and so on.
    columns = ["type", "rule", "carrier_code", "tier", "money_group"]
    for size in range(1, len(columns) + 1):
        for chosen in combinations(columns, size):
            amounts += [row[0] for row in conn.execute(
                f"SELECT SUM(amount_cents) FROM exceptions GROUP BY {', '.join(chosen)}")]
    today = config.AS_OF.date()
    facts = Facts(money={("$", cents) for cents in amounts}, clocks={f"{config.AS_OF:%H:%M}"},
                  dates={today, today + timedelta(days=config.CARRIER_REPLY_DAYS),
                         today + timedelta(days=config.CUSTOMER_UPDATE_DAYS)})
    for columns_used in ("type", "type, carrier_code", "type, tier", "type, carrier_code, tier", "type, rule"):
        facts.totals_of_type |= {(row[0], row[1]) for row in conn.execute(
            f"SELECT type, SUM(amount_cents) FROM exceptions GROUP BY {columns_used}")}
    facts.ids = {row[0] for row in conn.execute("SELECT record_key FROM quarantine WHERE record_key IS NOT NULL")}
    late = {carrier_name(code): (row["late"], row["orders"]) for code, row in s["late"]["by_carrier"].items()}
    late["all carriers"] = (s["late"]["late"], s["late"]["orders"])
    return facts, late


def read_date(match: re.Match) -> date:
    day, month, year, month2, day2, year2, iso, slash = match.groups()
    if iso or slash:
        return parse_date("date", iso or slash)
    return parse_date("date", f"{day or day2} {month or month2} {year or year2 or config.AS_OF.year}")


def money_matches(allowed: set[tuple[str, int]], sign: str, number: str) -> bool:
    cents = to_cents(number)
    if (sign, cents) in allowed:
        return True
    # A figure written without cents may be a rounded version of a real one.
    return "." not in number and any(s == sign and round_to_cents(Decimal(c) / 10000) * 100 == cents for s, c in allowed)


def split_by_order(line: str, orders: dict[str, Facts]) -> list[str]:
    """Cut a line that names several orders, so each figure is checked against the right one.

    'ORD-1 cost $5 and ORD-2 cost $6' is cut before each order. If a figure comes before the
    first order, as in '$5 for ORD-1 and $6 for ORD-2', it is cut after each order.
    """
    found = [m for m in ID.finditer(line) if m.group(0) in orders]
    if len({m.group(0) for m in found}) < 2:
        return [line]
    figure = MONEY.search(line)
    figure_first = figure is not None and figure.start() < found[0].start()
    cuts = [m.end() for m in found[:-1]] if figure_first else [m.start() for m in found[1:]]
    edges = [0, *cuts, len(line)]
    return [line[a:b] for a, b in zip(edges, edges[1:])]


def check_late_counts(line: str, late: dict[str, tuple[int, int]]) -> list[str]:
    """'Northline was late on x of y orders' must be Northline's own count."""
    problems = []
    if re.search(r"\blate\b", line):   # "Eight of 19 orders were late"
        line = re.sub(r"\b[A-Za-z]+\b", lambda word: NUMBER_WORDS.get(word.group(0).lower(), word.group(0)), line)
    for match in LATE_COUNT.finditer(line):
        pair = (int(match.group(1)), int(match.group(2)))
        before, after = line[:match.start()], line[match.end():].split(".")[0]
        named = None   # the closest carrier before the count, or else the first one after it
        if any(name in before for name in late):
            named = max(late, key=before.rfind)
        elif any(name in after for name in late):
            named = min((name for name in late if name in after), key=after.find)
        allowed = {late[named], late["all carriers"]} if named else set(late.values())
        if pair not in allowed:
            about = f" for {named}" if named else ""
            problems.append(f"'{match.group(0)}' is not a late count in the database{about}")
    return problems


def check_line(line: str, near: list[str], orders: dict[str, Facts], overall: Facts, late: dict[str, tuple[int, int]],
               plan_dates_allowed: bool) -> list[str]:
    """Return the problems on one line. 'near' lists the orders named in the same section."""
    pieces = split_by_order(line, orders)
    if len(pieces) > 1:
        return [p for piece in pieces for p in check_line(piece, near, orders, overall, late, plan_dates_allowed)]
    problems = check_late_counts(line, late)
    owner = {record_id: order_id for order_id, f in orders.items() for record_id in f.ids}
    here = ID.findall(line)
    named = [i for i in here if i in orders]
    for record_id in here:
        if record_id not in owner and record_id not in overall.ids:
            problems.append(f"{record_id} is not in the database")
        elif record_id in owner and owner[record_id] not in (named or near or [owner[record_id]]):
            problems.append(f"{record_id} belongs to {owner[record_id]}, not to {', '.join(named or near)}")

    # A line that names a record may only use that record's order. Otherwise use the section and the totals.
    owners = named or [owner[i] for i in here if i in owner]
    allowed = Facts()
    for order_id in owners or near:
        allowed.merge(orders[order_id])
    if not owners:
        allowed.merge(overall)
    else:
        allowed.dates |= overall.dates
    about = f" for {', '.join(owners or near)}" if (owners or near) else ""

    for sign, number, suffix in MONEY.findall(line):
        if suffix:
            problems.append(f"{sign}{number}{suffix} is shortened; write the full figure so it can be checked")
        elif not money_matches(allowed.money, sign, number) and owners and money_matches(overall.money, sign, number):
            problems.append(f"{sign}{number} is a real total, but this line is about {', '.join(owners)}. "
                            "Put the total on its own line")
        elif not money_matches(allowed.money, sign, number):
            problems.append(f"{sign}{number} does not match any figure in the database{about}")
    for number in CONTRACTED.findall(line):
        if allowed.contracted and to_cents(number) not in allowed.contracted:
            problems.append(f"${number} is not the contracted rate{about}")
    tolerance = round_to_cents(config.TOLERANCE_MIN_USD)
    for kind, pattern in LABELLED_TOTALS.items():
        for number in pattern.findall(line):
            if not owners and not near and "." in number and (
                    (kind, to_cents(number)) not in overall.totals_of_type and to_cents(number) != tolerance):
                problems.append(f"${number} is not a total for {kind.replace('_', ' ')}")
    for sign, number in BILLED.findall(line):
        if allowed.billed and (sign, to_cents(number)) not in allowed.billed:
            problems.append(f"{sign}{number} is not the billed amount{about}")
    for number in DISPUTED.findall(line):
        if allowed.disputed and to_cents(number) not in allowed.disputed:
            problems.append(f"${number} is not an overcharge{about}")
    for days in DAYS_LATE.findall(line):
        if allowed.days_late and int(days) not in allowed.days_late:
            problems.append(f"'{days} days late' does not match the database{about}")
    for rate in DAILY_RATE.findall(line):
        if Decimal(rate) / 100 not in config.PENALTY_PER_DAY.values():
            problems.append(f"{rate}% a day is not one of our penalty rates")
    without_rates = line
    for currency in config.FX_TO_USD:   # "1 EUR = 1.10 USD" is an exchange rate, not an amount
        without_rates = without_rates.replace(rate_text(currency), "")
    for amount in OTHER_MONEY.findall(without_rates):
        problems.append(f"write {amount.strip()} with a $, \u20ac or \u20b9 sign so it can be checked")
    for match in DATE.finditer(line):
        try:
            found = read_date(match)
        except Exception as error:   # an impossible date is a problem to report, not a crash
            problems.append(str(error))
            continue
        is_plan = plan_dates_allowed and not owners and found > config.AS_OF.date()
        if found not in allowed.dates and not is_plan:
            problems.append(f"the date {match.group(0)} does not match the database{about}")
    for clock in CLOCK.findall(line):
        if clock not in allowed.clocks and not (plan_dates_allowed and not owners):
            problems.append(f"the time {clock} does not match the database{about}")
    if found := PLACEHOLDER.search(line):
        problems.append(f"leftover placeholder: {found.group(0)}")
    return problems


def check_text(conn: sqlite3.Connection, text: str, plan_dates_allowed: bool = False) -> list[str]:
    orders = order_facts(conn)
    overall, late = overall_facts(conn)
    problems, number = [], 0
    for section in re.split(r"(?m)^(?=#{1,3} )", text):
        near = sorted({i for i in ID.findall(section) if i in orders})
        for line in section.split("\n")[:-1] if section.endswith("\n") else section.split("\n"):
            number += 1
            problems += [f"line {number}: {p}" for p in
                         check_line(line, near, orders, overall, late, plan_dates_allowed)]
    return problems


def main() -> int:
    conn = db.connect(":memory:")   # always the original sample data, never an edited demo database
    build(conn)
    if len(sys.argv) > 1:
        files = [Path(name) for name in sys.argv[1:]]
    else:
        files = [config.OUTPUT_DIR / name for name in DOCUMENTS]
        if (config.ROOT / HANDOVER).exists():
            files.append(config.ROOT / HANDOVER)
    failed = False
    for file in files:
        if not file.exists():
            print(f"FAIL  {file.name}: the file is missing")
            failed = True
            continue
        # The handover is a plan, so it may name future dates and working hours that no record contains.
        problems = check_text(conn, file.read_text(encoding="utf-8"), plan_dates_allowed=file.name == HANDOVER)
        print(f"{'FAIL' if problems else 'OK  '}  {file.name}")
        for problem in problems:
            print(f"      {problem}")
        failed = failed or bool(problems)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
