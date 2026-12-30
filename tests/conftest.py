"""Shared helpers. Small databases are built from hand-written rows, through the real intake code."""

import json
import sqlite3
from pathlib import Path

import pytest

import config
from pipeline import db, ingest

RATES = "carrier_code,service_level,contracted_rate_usd\nNORTHLINE,ground,100.00\nQUICKHAUL,ground,30.00\n"
MANIFEST = json.loads((config.SEED_DIR / "fault_manifest.json").read_text(encoding="utf-8"))


def order(order_id="ORD-1", tier="Enterprise", carrier="NORTHLINE", value="1000.00", currency="USD",
          promised="2026-12-10", status="Complete", service="ground") -> str:
    return f'{order_id},Test Co,{tier},{carrier},{service},"{value}",{currency},{promised},{status}'


def event(event_id="EV-1", status="Delivered", time="2026-12-10T10:00:00Z", order_id="ORD-1",
          carrier="NORTHLINE", received=None) -> str:
    return json.dumps({"event_id": event_id, "order_id": order_id, "carrier_code": carrier, "status": status,
                       "event_time": time, "received_at": received or time})


def bill(record_id="INV-1", amount="100.00", currency="USD", order_id="ORD-1", carrier="NORTHLINE",
         day="2026-12-08", kind="carrier_charge") -> str:
    return f'{record_id},{kind},{order_id},{carrier},"{amount}",{currency},{day}'


def load(conn: sqlite3.Connection, orders=(), events=(), bills=()) -> None:
    """Send rows through the same intake code as the real files."""
    def csv_text(kind: str, rows) -> str:
        return "\n".join([",".join(ingest.FEEDS[kind].columns), *rows])
    ingest.load_text(conn, "rate_card", RATES)
    ingest.load_text(conn, "orders", csv_text("orders", orders))
    ingest.load_text(conn, "tracking", "\n".join(events))
    ingest.load_text(conn, "billing", csv_text("billing", bills))


@pytest.fixture
def empty() -> sqlite3.Connection:
    return db.connect(":memory:")


@pytest.fixture
def seeded() -> sqlite3.Connection:
    conn = db.connect(":memory:")
    ingest.load_folder(conn, config.SEED_DIR)
    return conn


def fault_ids(name: str) -> list[str]:
    return [fault["record_id"] for fault in MANIFEST["faults"] if fault["fault"] == name]
