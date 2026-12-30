"""Totals, late rates and rankings. Everything is counted from the exceptions table."""

import sqlite3
from decimal import ROUND_HALF_UP, Decimal

import config
from pipeline.audit import LATEST_STATUS
from pipeline.reconcile import carrier_name

TYPES = ["sla_breach", "billing_overcharge", "stalled_shipment", "orphan_or_conflict"]
GROUPS = ["lost", "claim_back", "prevent", "review"]


def exception_filter(carrier: str | None, tier: str | None, kind: str | None) -> tuple[str, list[str]]:
    """Build the WHERE part. Values always travel separately, as parameters."""
    parts, values = ["1 = 1"], []
    for column, value in (("carrier_code", carrier), ("tier", tier), ("type", kind)):
        if value:
            parts.append(f"{column} = ?")
            values.append(value)
    return " AND ".join(parts), values


def rounded_percent(part: int, whole: int) -> int:
    if whole == 0:
        return 0
    return int((Decimal(part) * 100 / whole).quantize(Decimal("1"), ROUND_HALF_UP))


def totals_by(conn: sqlite3.Connection, column: str, where: str, values: list[str]) -> dict[str, dict]:
    rows = conn.execute(f"SELECT {column} AS name, SUM(amount_cents) AS cents, COUNT(*) AS count "
                        f"FROM exceptions WHERE {where} GROUP BY {column}", values)
    return {row["name"]: {"amount_cents": row["cents"], "count": row["count"]} for row in rows}


def late_rates(conn: sqlite3.Connection, carrier: str | None = None, tier: str | None = None) -> dict:
    """Late orders out of all orders that were not cancelled."""
    where, values = exception_filter(carrier, tier, None)
    rows = conn.execute(f"""
        SELECT carrier_code, COUNT(*) AS orders,
               SUM(order_id IN (SELECT order_id FROM exceptions WHERE type = 'sla_breach')) AS late
        FROM orders WHERE status <> 'Cancelled' AND {where} GROUP BY carrier_code""", values).fetchall()
    by_carrier = {row["carrier_code"]: {"late": row["late"], "orders": row["orders"],
                                        "percent": rounded_percent(row["late"], row["orders"])} for row in rows}
    late, orders = (sum(row[key] for row in by_carrier.values()) for key in ("late", "orders"))
    return {"late": late, "orders": orders, "percent": rounded_percent(late, orders), "by_carrier": by_carrier}


def totals_by_status(conn: sqlite3.Connection, where: str, values: list[str]) -> dict[str, int]:
    """The same total, split by what people decided. Statuses never change the total itself."""
    found = dict(conn.execute(f"""
        SELECT COALESCE(s.status, 'open'), SUM(amount_cents) FROM exceptions
        LEFT JOIN ({LATEST_STATUS}) s ON s.exception_id = exceptions.id AND s.rule = exceptions.rule
        WHERE {where} GROUP BY 1""", values).fetchall())
    return {name: found.get(name, 0) for name in ("open", "dispute_approved", "escalated", "resolved")}


def fix_text(kind: str, carrier: str, tier: str | None, count: int) -> str:
    """The action that would stop this group of problems."""
    name = carrier_name(carrier)
    if kind == "sla_breach":
        if count < config.MIN_LATE_TO_MOVE:
            return f"Ask {name} why {'an' if tier == 'Enterprise' else 'a'} {tier} order was late" if count == 1 else (
                f"Ask {name} why {count} {tier} orders were late")
        return f"Move new {tier} orders off {name}"
    if kind == "billing_overcharge":
        return f"Check {name} bills on {tier} orders before paying"
    if kind == "stalled_shipment":
        return f"Call {name} about {count} stuck {tier} package{'' if count == 1 else 's'}"
    if tier is None:
        return f"Hold {name} bills and claims that match no order"
    return f"Check {tier} refund claims on {name} deliveries before paying"


def top_fixes(conn: sqlite3.Connection, limit: int = 3) -> list[dict]:
    """Group by type, carrier and tier, then rank by dollars."""
    rows = conn.execute("""
        SELECT type, carrier_code, tier, SUM(amount_cents) AS cents, COUNT(*) AS count FROM exceptions
        GROUP BY type, carrier_code, tier HAVING cents > 0
        ORDER BY cents DESC, type, carrier_code, tier LIMIT ?""", (limit,))
    return [{"type": row["type"], "carrier_code": row["carrier_code"], "tier": row["tier"], "count": row["count"],
             "amount_cents": row["cents"], "action": fix_text(row["type"], row["carrier_code"], row["tier"], row["count"])}
            for row in rows]


def summarize(conn: sqlite3.Connection, carrier: str | None = None, tier: str | None = None,
              kind: str | None = None) -> dict:
    """Everything the top of the dashboard needs, for the chosen filters."""
    where, values = exception_filter(carrier, tier, kind)
    total, count = conn.execute(f"SELECT COALESCE(SUM(amount_cents), 0), COUNT(*) FROM exceptions WHERE {where}",
                                values).fetchone()
    nothing = {"amount_cents": 0, "count": 0}
    by_type = totals_by(conn, "type", where, values)
    by_group = totals_by(conn, "money_group", where, values)
    estimate = int(config.CLIENT_ESTIMATE_USD * 100)
    matrix = conn.execute(f"SELECT type, carrier_code, SUM(amount_cents) AS amount_cents, COUNT(*) AS count "
                          f"FROM exceptions WHERE {where} GROUP BY type, carrier_code ORDER BY type, carrier_code", values)
    return {
        "total_cents": total, "exception_count": count,
        "by_type": {name: by_type.get(name, nothing) for name in TYPES},
        "by_group": {name: by_group.get(name, nothing) for name in GROUPS},
        "by_carrier": totals_by(conn, "carrier_code", where, values),
        "by_type_and_carrier": [dict(row) for row in matrix],
        "by_status": totals_by_status(conn, where, values),
        "late": late_rates(conn, carrier, tier),
        # Penalties and stalled packages use rates we assumed. Bills and claims use real amounts.
        "assumed_cents": sum(by_type.get(name, nothing)["amount_cents"] for name in ("sla_breach", "stalled_shipment")),
        "overcharges_cents": by_type.get("billing_overcharge", nothing)["amount_cents"],
        "quarantined": conn.execute("SELECT COUNT(*) FROM quarantine WHERE status = 'open'").fetchone()[0],
        "estimate_cents": estimate, "traced_percent": rounded_percent(total, estimate),
        "top_fixes": top_fixes(conn),
    }
