"""The sample data is repeatable and contains everything we planned."""

from collections import Counter

import config
from conftest import MANIFEST
from seed.generate_seed import write_seed

AT_LEAST = {
    "identical event": 6, "conflicting event": 1, "events out of order": 8, "identical order row": 3,
    "conflicting order row": 1, "missing carrier, repairable": 3, "missing carrier, not repairable": 1,
    "late and delivered": 9, "late and not delivered": 2, "stalled, not late": 5, "stalled and late": 1,
    "billed above contract": 5, "inside tolerance": 4, "second invoice": 3, "bill for cancelled order": 2,
    "cancelled but delivered": 1, "bill with no order": 4, "tracking with no order": 3,
    "claim on on-time order": 2, "claim on late order": 2, "late and overcharged": 2,
}


def test_two_runs_create_identical_files(tmp_path):
    write_seed(tmp_path / "a")
    write_seed(tmp_path / "b")
    for file in sorted((tmp_path / "a").iterdir()):
        assert file.read_bytes() == (tmp_path / "b" / file.name).read_bytes()
        assert file.read_bytes() == (config.SEED_DIR / file.name).read_bytes(), f"{file.name} was edited by hand"


def test_every_planned_fault_is_planted():
    counts = Counter(fault["fault"] for fault in MANIFEST["faults"])
    for name, minimum in AT_LEAST.items():
        assert counts[name] >= minimum, name
    assert sum(count for name, count in counts.items() if name.startswith("unreadable")) == 7


def test_sizes(seeded):
    def count(sql: str) -> int:
        return seeded.execute(sql).fetchone()[0]
    assert count("SELECT COUNT(*) FROM orders") == 60
    assert count("SELECT COUNT(*) FROM tracking_events") >= 180
    assert count("SELECT COUNT(*) FROM billing_records") >= 65
    per_carrier = dict(seeded.execute("SELECT carrier_received, COUNT(*) FROM orders GROUP BY 1").fetchall())
    for carrier in ("NORTHLINE", "QUICKHAUL", "METRO_CARGO"):
        assert 17 <= per_carrier[carrier] <= 23


def test_all_date_and_money_formats_appear():
    orders = (config.SEED_DIR / "orders.csv").read_text(encoding="utf-8")
    bills = (config.SEED_DIR / "billing.csv").read_text(encoding="utf-8")
    for text in (orders, bills):
        for sign in ("$", "\u20ac", "\u20b9", "/12/2026", " Dec 2026", "2026-12-"):
            assert sign in text


def test_the_pipeline_never_mentions_the_answer_key():
    for folder in ("pipeline", "app"):
        for file in (config.ROOT / folder).rglob("*.py"):
            assert "manifest" not in file.read_text(encoding="utf-8")
