"""Stretch 3: decisions are saved, and they never change the total."""

import pytest

import config
from pipeline.audit import current_status, history, record_action
from pipeline.reconcile import reconcile
from pipeline.replay import DemoError
from pipeline.run import build
from pipeline.summary import summarize

OVERCHARGE = "OVR-INV-3010"   # $48.40


@pytest.fixture
def built(empty):
    build(empty)
    return empty


def test_every_step_is_saved(built):
    record_action(built, OVERCHARGE, "escalate", "  asked   legal ")
    record_action(built, OVERCHARGE, "approve_dispute")
    record_action(built, OVERCHARGE, "mark_resolved", "credit note received")
    rows = [tuple(r) for r in built.execute(
        "SELECT exception_id, action, old_status, new_status, note FROM audit_log ORDER BY id")]
    assert rows == [(OVERCHARGE, "escalate", "open", "escalated", "asked legal"),
                    (OVERCHARGE, "approve_dispute", "escalated", "dispute_approved", ""),
                    (OVERCHARGE, "mark_resolved", "dispute_approved", "resolved", "credit note received")]
    order_id = built.execute("SELECT order_id FROM exceptions WHERE id = ?", (OVERCHARGE,)).fetchone()[0]
    assert [h["new_status"] for h in history(built, order_id)] == ["Resolved", "Dispute approved", "Escalated"]


def test_a_wrong_click_can_be_undone_and_stays_in_the_history(built):
    record_action(built, OVERCHARGE, "mark_resolved")
    record_action(built, OVERCHARGE, "reopen")
    assert current_status(built, OVERCHARGE) == "open"
    assert built.execute("SELECT COUNT(*) FROM audit_log").fetchone()[0] == 2


def test_a_status_never_changes_the_total(built):
    before = summarize(built)
    record_action(built, OVERCHARGE, "mark_resolved")
    after = summarize(built)
    assert after["total_cents"] == before["total_cents"]
    assert after["by_status"]["resolved"] == 4840
    assert sum(after["by_status"].values()) == after["total_cents"]
    assert after["by_type"] == before["by_type"]


def test_a_decision_survives_a_rebuild(built):
    record_action(built, OVERCHARGE, "escalate")
    reconcile(built)
    assert current_status(built, OVERCHARGE) == "escalated"


def test_steps_that_make_no_sense_are_refused(built):
    with pytest.raises(DemoError, match="Only an overcharge"):
        record_action(built, "SLA-ORD-1003", "approve_dispute")
    record_action(built, OVERCHARGE, "mark_resolved")
    with pytest.raises(DemoError, match="while the status is resolved"):
        record_action(built, OVERCHARGE, "escalate")
    with pytest.raises(DemoError, match="no exception"):
        record_action(built, "NOPE", "escalate")
    with pytest.raises(DemoError, match="longer"):
        record_action(built, OVERCHARGE, "escalate", "x" * 301)


def test_the_number_of_actions_is_limited(built, monkeypatch):
    monkeypatch.setattr(config, "MAX_ACTIONS", 1)
    record_action(built, OVERCHARGE, "escalate")
    with pytest.raises(DemoError) as caught:
        record_action(built, OVERCHARGE, "mark_resolved")
    assert caught.value.status == 429
