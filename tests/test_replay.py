"""Stretch 1: fix a quarantined record and replay it."""

import pytest

import config
from pipeline import ingest
from pipeline.replay import DemoError, replay_record
from pipeline.run import build
from pipeline.summary import summarize


@pytest.fixture
def built(empty):
    build(empty)
    return empty


def quarantined(conn, key):
    return conn.execute("SELECT * FROM quarantine WHERE record_key = ?", (key,)).fetchone()


def test_a_good_fix_loads_the_record_and_updates_the_totals(built):
    # INV-3901 is dated 28 Dec. The order's other bill, for $121.00, is dated 29 Dec. The earliest bill
    # counts as the original, so the $121.00 bill becomes the extra one and the total grows by $121.00.
    row = quarantined(built, "INV-3901")
    before = summarize(built)
    answer = replay_record(built, row["id"], row["content"].replace("one hundred", "100.00"))
    after = summarize(built)
    assert answer["outcome"] == "loaded"
    assert after["total_cents"] - before["total_cents"] == 12100
    assert (answer["total_before_cents"], answer["total_after_cents"]) == (before["total_cents"], after["total_cents"])
    assert after["quarantined"] == before["quarantined"] - 1


def test_the_original_and_the_edited_version_are_both_kept(built):
    row = quarantined(built, "INV-3901")
    edited = row["content"].replace("one hundred", "100.00")
    replay_record(built, row["id"], edited)
    assert quarantined(built, "INV-3901")["content"] == row["content"]
    saved = built.execute("SELECT r.content FROM replays p JOIN raw_records r ON r.id = p.raw_id").fetchone()[0]
    assert saved == edited


def test_a_bad_fix_gives_the_new_reason_and_changes_nothing(built):
    row = quarantined(built, "INV-3901")
    before = summarize(built)
    answer = replay_record(built, row["id"], row["content"].replace("one hundred", "-5"))
    assert answer["outcome"] == "failed" and "negative" in answer["reason"]
    assert summarize(built) == before
    assert quarantined(built, "INV-3901")["status"] == "open"


def test_a_conflicting_duplicate_is_solved_by_agreeing_with_the_first(built):
    row = quarantined(built, "ORD-1057")
    first = built.execute("SELECT r.content FROM orders o JOIN raw_records r ON r.id = o.raw_id "
                          "WHERE o.order_id = 'ORD-1057'").fetchone()[0]
    assert replay_record(built, row["id"], first)["outcome"] == "skipped"
    assert quarantined(built, "ORD-1057")["status"] == "resolved"


def test_a_fixed_record_cannot_be_replayed_again(built):
    row = quarantined(built, "ORD-1061")
    fixed = row["content"].replace("31/02/2026", "31/12/2026")
    replay_record(built, row["id"], fixed)
    with pytest.raises(DemoError, match="already fixed"):
        replay_record(built, row["id"], fixed)


def test_running_the_pipeline_again_after_a_fix_changes_nothing(built):
    row = quarantined(built, "INV-3901")
    replay_record(built, row["id"], row["content"].replace("one hundred", "100.00"))
    before = summarize(built)
    results = ingest.load_folder(built, config.SEED_DIR)
    build(built)
    assert summarize(built) == before
    assert all(r.loaded == 0 and r.quarantined == 0 for r in results)


@pytest.mark.parametrize("text, complaint", [("a\nb", "one line"), ("  ", "empty"), ("x" * 5000, "longer")])
def test_odd_input_is_refused(built, text, complaint):
    with pytest.raises(DemoError, match=complaint):
        replay_record(built, 1, text)


def test_unknown_record_and_limit(built, monkeypatch):
    with pytest.raises(DemoError) as caught:
        replay_record(built, 999, "x")
    assert caught.value.status == 404
    monkeypatch.setattr(config, "MAX_REPLAYS", 1)
    replay_record(built, 1, "still broken")
    with pytest.raises(DemoError) as caught:
        replay_record(built, 1, "still broken")
    assert caught.value.status == 429
