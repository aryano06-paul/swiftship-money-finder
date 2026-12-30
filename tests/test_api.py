"""The API gives the same figures as the database and refuses bad input politely."""

import pytest
from fastapi.testclient import TestClient

from conftest import MANIFEST, fault_ids
from pipeline import db
from pipeline.summary import TYPES, summarize


@pytest.fixture
def site(tmp_path, monkeypatch):
    """A running site with its own fresh database, built at startup."""
    path = tmp_path / "test.db"
    monkeypatch.setenv("SWIFTSHIP_DB", str(path))
    from app.main import app
    with TestClient(app) as client:
        client.db = db.connect(path)
        yield client
        client.db.close()


def test_health_and_page(site):
    assert site.get("/health").json() == {"status": "ok", "orders": 60}
    page = site.get("/")
    assert page.status_code == 200 and '<p class="brand">SwiftShip</p>' in page.text
    assert "default-src 'self'" in page.headers["content-security-policy"]
    for file in ("styles.css", "app.js"):
        assert site.get(f"/static/{file}").status_code == 200


def test_summary_matches_the_database_for_every_filter(site):
    for carrier in (None, "NORTHLINE", "QUICKHAUL", "METRO_CARGO", "UNKNOWN"):
        for tier in (None, "Enterprise", "Standard"):
            for kind in (None, *TYPES):
                params = {k: v for k, v in (("carrier", carrier), ("tier", tier), ("type", kind)) if v}
                answer = site.get("/api/summary", params=params).json()
                rows = site.get("/api/exceptions", params=params).json()
                expected = summarize(site.db, carrier, tier, kind)
                assert answer["total_cents"] == expected["total_cents"] == sum(row["amount_cents"] for row in rows)
                assert answer["exception_count"] == len(rows)
                assert answer["late"] == expected["late"]


def test_list_is_sorted_and_complete(site):
    rows = site.get("/api/exceptions").json()
    assert [r["amount_cents"] for r in rows] == sorted((r["amount_cents"] for r in rows), reverse=True)
    assert {r["id"] for r in rows} == {e["id"] for e in MANIFEST["expected_exceptions"]}


def test_every_exception_opens(site):
    for row in site.get("/api/exceptions").json():
        detail = site.get(f"/api/exceptions/{row['id']}").json()
        assert row["id"] in [p["id"] for p in detail["problems"]]
        assert detail["total_cents"] == sum(p["amount_cents"] for p in detail["problems"])
        assert detail["raw_records"] and [r["label"] for r in detail["comparison"]] == ["Delivery", "Price", "Status", "Carrier"]
        assert any(cell["differs"] for line in detail["comparison"] for cell in (line["order"], line["tracking"], line["bill"])) \
            or {p["rule"] for p in detail["problems"]} <= {"claim_on_time_delivery", "claim_needs_review"}, row["id"]


def test_an_orphan_says_no_matching_order(site):
    detail = site.get(f"/api/exceptions/ORP-{fault_ids('bill with no order')[0]}").json()
    assert detail["order"] is None
    assert detail["comparison"][0]["order"]["text"] == "No matching order"


def test_an_order_with_two_problems_shows_both(site):
    order_id = fault_ids("late and overcharged")[0]
    detail = site.get(f"/api/exceptions/SLA-{order_id}").json()
    assert {p["type"] for p in detail["problems"]} == {"sla_breach", "billing_overcharge"}


def test_dispute_email_only_for_overcharges(site):
    good = site.get(f"/api/exceptions/OVR-{fault_ids('second invoice')[0]}/dispute-email")
    assert good.status_code == 200 and good.json()["subject"].startswith("Dispute of invoice")
    bad = site.get(f"/api/exceptions/SLA-{fault_ids('late and delivered')[0]}/dispute-email")
    assert bad.status_code == 400 and "only for a billing overcharge" in bad.json()["error"]


def test_quarantine_lists_every_record_with_its_reason(site):
    rows = site.get("/api/quarantine").json()
    assert len(rows) == site.get("/api/summary").json()["quarantined"] == 9
    assert all(row["reason"] and row["content"] and row["line_number"] for row in rows)


@pytest.mark.parametrize("path, status", [
    ("/api/summary?carrier=NOPE", 400), ("/api/summary?tier=Gold", 422), ("/api/exceptions?type=x' OR 1=1", 422),
    ("/api/exceptions/NOT-REAL", 404), ("/api/exceptions/<b>", 422), ("/api/nothing", 404),
])
def test_bad_input_gets_a_clear_error(site, path, status):
    answer = site.get(path)
    assert answer.status_code == status
    assert answer.json()["error"]


# ---- stretch 1: replay over the API ---------------------------------------------------

def test_replay_over_the_api(site):
    row = next(r for r in site.get("/api/quarantine").json() if r["record_key"] == "INV-3901")
    url = f"/api/quarantine/{row['id']}/replay"
    assert site.post(url, json={"content": "nonsense"}).json()["outcome"] == "failed"
    good = site.post(url, json={"content": row["content"].replace("one hundred", "100.00")}).json()
    assert good["outcome"] == "loaded"
    assert site.get("/api/summary").json()["total_cents"] == good["total_after_cents"]
    assert site.post(url, json={"content": row["content"]}).status_code == 409
    saved = next(r for r in site.get("/api/quarantine").json() if r["id"] == row["id"])
    assert saved["status"] == "resolved" and "one hundred" in saved["content"] and "100.00" in saved["last_content"]


def test_large_or_strange_bodies_are_refused(site):
    url = "/api/quarantine/1/replay"
    assert site.post(url, json={"content": "x" * 3000}).status_code == 422
    assert site.post(url, content=b"x" * 50000).status_code == 413
    assert site.post(url, content=iter([b"{}"])).status_code == 411
    assert site.post(url, json={"content": "a", "extra": 1}).status_code == 422
    assert site.post("/api/quarantine/999/replay", json={"content": "a"}).status_code == 404


# ---- stretch 2: the dirty feed over the API ----------------------------------------------

def test_dirty_feed_and_reset_over_the_api(site):
    original = site.get("/api/summary").json()
    for number in (1, 2, 3):
        answer = site.post("/api/demo/batches", json={}).json()
        assert answer["batch"] == number
        assert site.get("/api/summary").json()["total_cents"] == answer["total_after_cents"]
    assert site.post("/api/demo/batches", json={}).status_code == 429
    assert site.post("/api/demo/batches", json={"file": "mine"}).status_code == 422
    assert site.post("/api/demo/reset", json={}).status_code == 200
    assert site.get("/api/summary").json() == original


# ---- stretch 3: decisions over the API -------------------------------------------------------

def test_actions_over_the_api(site):
    url = "/api/exceptions/OVR-INV-3010"
    total = site.get("/api/summary").json()["total_cents"]
    assert site.post(f"{url}/actions", json={"action": "approve_dispute", "note": "ok"}).json()["new_status"] == "dispute_approved"
    detail = site.get(url).json()
    problem = next(p for p in detail["problems"] if p["id"] == "OVR-INV-3010")
    assert problem["status"] == "Dispute approved" and problem["allowed_actions"] == ["mark_resolved", "escalate"]
    assert detail["history"][0]["note"] == "ok"
    assert site.get("/api/summary").json()["total_cents"] == total
    assert site.post(f"{url}/actions", json={"action": "approve_dispute"}).status_code == 409
    assert site.post(f"{url}/actions", json={"action": "delete"}).status_code == 422
    assert site.post("/api/exceptions/NOPE-1/actions", json={"action": "escalate"}).status_code == 404
    site.post("/api/demo/reset", json={})
    assert site.get(url).json()["history"] == []
