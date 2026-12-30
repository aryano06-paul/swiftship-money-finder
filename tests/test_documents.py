"""The documents are true, and the checker really notices when they are not."""

import subprocess
import sys

import pytest

import config
from conftest import bill, event, load, order
from pipeline import db
from pipeline.diagnose import customer_email, dispute_email, write_outputs
from pipeline.run import build, refresh
from tools.verify_outputs import DOCUMENTS, check_text


@pytest.fixture(scope="module")
def built():
    conn = db.connect(":memory:")
    build(conn)
    return conn


def read(name: str) -> str:
    return (config.OUTPUT_DIR / name).read_text(encoding="utf-8")


def test_committed_files_are_up_to_date(built, tmp_path):
    write_outputs(built, tmp_path)
    for name in DOCUMENTS:
        assert (tmp_path / name).read_text(encoding="utf-8") == read(name), "run: python -m pipeline.diagnose"


@pytest.mark.parametrize("name", DOCUMENTS)
def test_real_files_pass(built, name):
    assert check_text(built, read(name)) == []


@pytest.mark.parametrize("name, old, new, complaint", [
    ("diagnosis.md", "$948.00 penalty", "$949.00 penalty", "$949.00 does not match"),
    ("diagnosis.md", "ORD-1003:", "ORD-1993:", "ORD-1993 is not in the database"),
    ("diagnosis.md", "Delivered 14 Dec 2026", "Delivered 13 Dec 2026", "13 Dec 2026 does not match"),
    ("diagnosis.md", "at 11:05 UTC", "at 11:06 UTC", "11:06 does not match"),
    ("diagnosis.md", "8 of 19 orders", "9 of 19 orders", "not a late count"),
    # Real values, but they belong to a different order
    ("diagnosis.md", "INV-3004 is for", "INV-3053 is for", "belongs to ORD-1051"),
    ("diagnosis.md", "$4,740.00\n", "$3,700.00\n", "does not match any figure in the database for ORD-1003"),
    ("email_carrier_dispute.md", "Contracted rate: $132.00", "Contracted rate: $180.40", "is not the contracted rate"),
    # Real figures of the same order under the wrong label, and claims that are not dollars
    ("email_carrier_dispute.md", "disputing $48.40", "disputing $180.40", "$180.40 is not an overcharge"),
    ("email_carrier_dispute.md", "Amount billed: $180.40", "Amount billed: $132.00", "$132.00 is not the billed amount"),
    ("diagnosis.md", "6 days late", "60 days late", "'60 days late' does not match"),
    ("diagnosis.md", "5% a day =", "50% a day =", "not one of our penalty rates"),
    ("diagnosis.md", "Northline was late on 8 of 19", "Quickhaul was late on 8 of 19", "not a late count in the database for Quickhaul"),
    ("diagnosis.md", "$948.00 penalty", "99,999 USD penalty", "so it can be checked"),
    ("email_carrier_dispute.md", "$48.40, or", "$48.4k, or", "shortened"),
    ("email_carrier_dispute.md", "Hello Quickhaul", "Hello [name]", "placeholder"),
    ("email_carrier_dispute.md", "INV-3010, dated", "INV-3011, dated", "INV-3011 belongs to"),
    ("email_customer_update.md", "due on 27 Dec 2026", "due on 26 Dec 2026", "26 Dec 2026 does not match"),
    ("email_customer_update.md", "ORD-1051 was", "ORD-1050 was", "does not match"),
])
def test_a_changed_fact_is_caught(built, name, old, new, complaint):
    text = read(name)
    assert old in text
    assert any(complaint in problem for problem in check_text(built, text.replace(old, new, 1)))


def test_handover_style_text(built):
    good = "We traced $6,644.70, or $6,645, of the $18,000 you estimated.\nWe review this on 15 January 2027 at 09:00.\n"
    assert check_text(built, good, plan_dates_allowed=True) == []
    assert check_text(built, good) != []
    assert check_text(built, "We save $9,999.\n", plan_dates_allowed=True) != []


def test_a_total_next_to_an_order_gets_a_helpful_message(built):
    problems = check_text(built, "ORD-1003 is part of the $3,055.00 we could avoid.\n")
    assert len(problems) == 1 and "Put the total on its own line" in problems[0]


@pytest.mark.parametrize("text, ok", [
    ("ORD-1003 cost $948.00 and ORD-1051 cost $555.00.", True), ("ORD-1003 cost $555.00 and ORD-1051 cost $948.00.", False),
    ("$948.00 for ORD-1003 and $555.00 for ORD-1051.", True), ("$555.00 for ORD-1003 and $948.00 for ORD-1051.", False),
    ("Late deliveries cost $3,691.60.", True), ("Late deliveries cost $875.10.", False),
    ("Late penalties and stuck packages, $4,756.60, use assumed rates.", True),
    ("Late deliveries are the biggest part of the $6,644.70 total.", True),
    ("Overcharges under a $1.00 tolerance are ignored.", True), ("One of the three orders is still moving.", True),
    ("Overcharges: $875.10.", True), ("Stuck packages put $875.10 at risk.", False),
    ("We dispute $48.40 for ORD-1009.", True), ("We dispute $132.00 for ORD-1009.", False),
    ("Eight of 19 orders were late at Northline.", True), ("Eight of 19 orders were late at Quickhaul.", False),
    ("Northline 8 of 19 orders, Quickhaul 3 of 18 orders", True), ("Northline 3 of 18 orders, Quickhaul 8 of 19 orders", False),
])
def test_figures_belong_to_the_name_beside_them(built, text, ok):
    assert (check_text(built, text + "\n") == []) is ok


def test_money_not_yet_lost_may_be_added_together(built):
    # 1,458.10 to claim back + 1,495.00 to prevent = 2,953.10
    assert check_text(built, "The opportunity is $2,953.10.\n") == []
    assert check_text(built, "The opportunity is $2,953.20.\n") != []


def test_true_subtotals_are_accepted(built):
    text = "Bills with no order are $583.00.\nORD-1025 puts $420.50 at risk.\n"
    assert check_text(built, text) == []
    assert check_text(built, text.replace("583", "584").replace("420.50", "420.60")) != []


def test_command_line_exits_with_an_error(tmp_path):
    bad = tmp_path / "diagnosis.md"
    bad.write_text(read("diagnosis.md").replace("$948.00", "$1.00"), encoding="utf-8")
    script = str(config.ROOT / "tools" / "verify_outputs.py")
    assert subprocess.run([sys.executable, script, str(bad)], capture_output=True).returncode == 1
    assert subprocess.run([sys.executable, script], capture_output=True).returncode == 0


def test_every_overcharge_has_a_correct_email(built):
    for row in built.execute("SELECT id FROM exceptions WHERE type = 'billing_overcharge'").fetchall():
        email = dispute_email(built, row["id"])
        assert check_text(built, f"{email['subject']}\n{email['body']}\n") == [], row["id"]


def test_dispute_email_never_mentions_our_own_penalty(built):
    for row in built.execute("SELECT id FROM exceptions WHERE type = 'billing_overcharge'").fetchall():
        text = dispute_email(built, row["id"])["body"].lower()
        assert "penalty" not in text and "late" not in text.replace("later", "")


def test_only_overcharges_have_a_dispute_email(built):
    with pytest.raises(LookupError):
        dispute_email(built, "SLA-ORD-1003")


def test_customer_email_shows_no_money(built):
    text = customer_email(built)["body"].lower()
    for word in ("$", "penalty", "refund", "compensat", "credit"):
        assert word not in text


def test_customer_email_when_everything_late_has_arrived(empty):
    load(empty, [order()], [event(time="2026-12-12T09:00:00Z")], [bill()])
    refresh(empty)
    text = customer_email(empty)["body"]
    assert "It arrived on 12 Dec 2026" in text and "has not arrived" not in text
