"""Use the dashboard in a real browser, the way a person would, and compare it with the database.

    python tools/browser_check.py

Starts the app on a free port with a temporary database. Checks a laptop (1440px) and a
phone (390px). Screenshots go to private/screenshots/, which is not committed.
"""

import os
import re
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from playwright.sync_api import Browser, Page, Playwright, expect, sync_playwright  # noqa: E402

import config  # noqa: E402
from pipeline import db  # noqa: E402
from pipeline.normalize import money  # noqa: E402
from pipeline.summary import TYPES, summarize  # noqa: E402

SHOTS = config.ROOT / "private" / "screenshots"
SIZES = {"laptop": (1440, 1060), "phone": (390, 844)}
LINUX_CHROMIUM = "/opt/pw-browsers/chromium"


def check(condition: bool, message: str) -> None:
    """Like assert, but it also works when Python runs with -O."""
    if not condition:
        raise AssertionError(message)


def open_browser(playwright: Playwright) -> Browser:
    """Prefer Edge, which Windows already has. Then try the others."""
    attempts = [{"channel": "msedge"}, {"channel": "chrome"}, {}]
    if Path(LINUX_CHROMIUM).exists():
        attempts.insert(0, {"executable_path": LINUX_CHROMIUM})
    for options in attempts:
        try:
            return playwright.chromium.launch(**options)
        except Exception as error:
            last = error
    raise RuntimeError(f"No browser could be started. Install Microsoft Edge or Chrome. {last}")


def start_app(database: Path) -> tuple[subprocess.Popen, str]:
    with socket.socket() as probe:   # ask the system for a free port
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    server = subprocess.Popen([sys.executable, "-m", "uvicorn", "app.main:app", "--port", str(port), "--log-level", "warning"],
                              cwd=config.ROOT, env={**os.environ, "SWIFTSHIP_DB": str(database)})
    address = f"http://127.0.0.1:{port}"
    for _ in range(100):
        try:
            urllib.request.urlopen(address + "/health", timeout=1)
            return server, address
        except OSError:
            time.sleep(0.1)
    server.terminate()
    raise RuntimeError("The app did not start")


def watch_for_errors(page: Page) -> list[str]:
    """Collect console errors. A blocked web font is only reported: the page has fallback fonts."""
    problems: list[str] = []

    def on_console(message) -> None:
        if message.type == "error":
            if "fonts.g" in (message.location or {}).get("url", ""):
                print("  note: the web font did not load, so fallback fonts were used")
            else:
                problems.append(message.text)
    page.on("console", on_console)
    page.on("pageerror", lambda error: problems.append(str(error)))
    return problems


def wait_until_ready(page: Page) -> None:
    page.wait_for_selector("main[aria-busy=false]")


def set_filters(page: Page, carrier: str = "", tier: str = "", kind: str = "") -> None:
    for name, value in (("carrier", carrier), ("tier", tier), ("type", kind)):
        page.select_option(f"select[name={name}]", value)
    wait_until_ready(page)


def check_totals(page: Page, conn: sqlite3.Connection, carrier: str = "", tier: str = "", kind: str = "") -> None:
    """The page must show exactly what the database holds for these filters."""
    set_filters(page, carrier, tier, kind)
    expected = summarize(conn, carrier or None, tier or None, kind or None)
    label = f"{carrier or 'all'}, {tier or 'all'}, {kind or 'all'}"
    check(page.inner_text("#total") == money(expected["total_cents"]), f"total is wrong for {label}")
    cards = page.locator(".card .value").all_inner_texts()
    check(cards == [money(expected["by_type"][t]["amount_cents"]) if kind in ("", t) else "Hidden" for t in TYPES],
          f"cards are wrong for {label}")
    groups = " ".join(page.locator("#groups dd").all_inner_texts())
    for name in ("lost", "claim_back", "prevent"):
        check(money(expected["by_group"][name]["amount_cents"]) in groups, f"{name} is wrong for {label}")
    late = expected["late"]
    if not kind:
        check(f"{late['late']} of {late['orders']} orders late ({late['percent']}%)" in page.inner_text("#cards"), f"late rate, {label}")
    if page.locator("#show-all").is_visible():
        page.click("#show-all")
    shown = sum(round(float(re.sub(r"[$,]", "", text)) * 100) for text in page.locator("#rows .amount").all_inner_texts()
                if text.startswith("$"))
    check(shown == expected["total_cents"], f"the list does not add up for {label}")
    check(page.locator("#clear-filters").is_visible() == bool(carrier or tier or kind), "Clear filters button")


def no_sideways_scroll(page: Page, where: str) -> None:
    width = page.evaluate("[document.documentElement.scrollWidth, window.innerWidth]")
    check(width[0] <= width[1], f"{where}: the page scrolls sideways ({width[0]} > {width[1]})")


def open_order(page: Page, order_id: str) -> None:
    if page.locator("#show-all").inner_text().startswith("Show all"):
        page.click("#show-all")
    page.get_by_role("button", name=re.compile(f"^{order_id},")).click()
    expect(page.locator("#panel h2")).to_contain_text(order_id)


def check_size(browser: Browser, address: str, conn: sqlite3.Connection, name: str) -> None:
    width, height = SIZES[name]
    page = browser.new_page(viewport={"width": width, "height": height})
    problems = watch_for_errors(page)
    page.goto(address)
    page.wait_for_selector(".at-risk")
    page.wait_for_timeout(800)   # let the short fade finish
    page.screenshot(path=SHOTS / f"{name}_{width}.png", full_page=True)
    page.screenshot(path=SHOTS / f"{name}_{width}_first_screen.png")
    no_sideways_scroll(page, name)
    summary = summarize(conn)
    check(page.locator(".row-button[aria-pressed=true]").count() == 1, "the first row is selected on load")
    check(f"{summary['quarantined']} records set aside" in page.inner_text(".set-aside"), "set-aside count")
    for fix in summary["top_fixes"]:
        check(money(fix["amount_cents"]) in page.inner_text("#fixes"), "top fixes")

    # One order of each type
    for kind in TYPES:
        row = conn.execute("SELECT * FROM exceptions WHERE type = ? ORDER BY amount_cents DESC, id", (kind,)).fetchone()
        open_order(page, row["order_id"])
        panel = page.inner_text("#panel")
        check(money(row["amount_cents"]) in panel and row["problem"] in panel, f"{row['id']} shows its amount and problem")
        disputes = conn.execute("SELECT COUNT(*) FROM exceptions WHERE order_id = ? AND type = 'billing_overcharge'",
                                (row["order_id"],)).fetchone()[0]
        check(page.locator("[data-dispute]").count() == disputes, f"dispute buttons on {row['order_id']}")
        if name == "laptop":
            check(page.locator("#panel h2").bounding_box()["y"] >= 0, "the panel stays in view after choosing a low row")
        else:
            page.wait_for_timeout(700)
            top = page.locator("#panel").bounding_box()["y"]
            check(0 <= top < height / 2, "choosing a row brings the panel into view")
        page.click("#raw-toggle")
        check(page.locator("#raw-records pre").first.is_visible(), "raw records open")
        no_sideways_scroll(page, f"{name}, {row['id']}")

    # An order with no match, and an order with two problems
    orphan = conn.execute("SELECT order_id FROM exceptions WHERE rule = 'charge_without_order'").fetchone()[0]
    open_order(page, orphan)
    check("No matching order" in page.inner_text("#panel"), "an orphan explains itself")
    both = conn.execute("SELECT order_id, SUM(amount_cents) AS cents FROM exceptions WHERE type IN ('sla_breach', 'billing_overcharge') "
                        "GROUP BY order_id HAVING COUNT(DISTINCT type) = 2").fetchone()
    open_order(page, both["order_id"])
    check(money(both["cents"]) in page.inner_text(".at-risk"), "two problems are added together")
    bill = conn.execute("SELECT * FROM exceptions WHERE order_id = ? AND type = 'billing_overcharge'", (both["order_id"],)).fetchone()
    check(page.inner_text("[data-dispute]") == f"Dispute {money(bill['amount_cents'])} overcharge", "the button names the overcharge alone")
    page.locator("#panel").screenshot(path=SHOTS / f"{name}_two_problems.png")

    # Dispute email
    page.click("[data-dispute]")
    page.wait_for_selector("#email-dialog[open]")
    check(both["order_id"] in page.inner_text("#email-body"), "the email is about this order")
    check("Nothing is sent" in page.inner_text("#email-dialog"), "the email says nothing is sent")
    page.click("#copy-email")
    expect(page.locator("#copy-result")).not_to_be_empty()
    page.screenshot(path=SHOTS / f"{name}_email.png")
    page.keyboard.press("Escape")

    # Set-aside view
    page.click("#open-quarantine")
    page.wait_for_selector("#quarantine-dialog[open]")
    text = page.inner_text("#quarantine-list")
    for row in conn.execute("SELECT * FROM quarantine"):
        check(row["reason"] in text and row["content"][:60] in text, f"set-aside record {row['id']}")
    page.screenshot(path=SHOTS / f"{name}_set_aside.png")
    no_sideways_scroll(page, f"{name}, set aside")
    page.keyboard.press("Escape")

    # Every filter, alone and combined
    carriers = ["", *summary["by_carrier"]]
    for carrier in carriers:
        check_totals(page, conn, carrier=carrier)
    for tier in ("Enterprise", "Standard"):
        check_totals(page, conn, tier=tier)
    for kind in TYPES:
        check_totals(page, conn, kind=kind)
    check_totals(page, conn, "NORTHLINE", "Enterprise", "sla_breach")
    page.evaluate("window.scrollTo(0, 0)")
    page.screenshot(path=SHOTS / f"{name}_filtered.png")
    no_sideways_scroll(page, f"{name}, filtered")
    check_totals(page, conn, "UNKNOWN", "Enterprise", "sla_breach")
    check("No problems match" in page.inner_text("#list-note"), "the empty state")
    page.click("#clear-filters")
    wait_until_ready(page)
    check(page.inner_text("#total") == money(summary["total_cents"]), "clearing the filters restores the total")

    # The cards filter too
    page.locator(".card").nth(1).click()
    wait_until_ready(page)
    check(page.input_value("select[name=type]") == "billing_overcharge", "a card sets the filter")
    page.locator(".card").nth(1).click()
    wait_until_ready(page)
    check(page.input_value("select[name=type]") == "", "the same card clears it")

    # Keyboard only
    second = page.locator(".row-button").nth(1)
    second.focus()
    page.keyboard.press("Enter")
    expect(page.locator("#panel h2")).to_contain_text(second.inner_text())
    check(second.get_attribute("aria-pressed") == "true", "a row works with the keyboard")

    check(problems == [], f"browser console errors: {problems}")
    page.close()


def check_replay(browser: Browser, address: str, conn: sqlite3.Connection) -> None:
    """Fix a set-aside bill on the page and watch the total change."""
    page = browser.new_page(viewport={"width": 390, "height": 844})
    problems = watch_for_errors(page)
    page.goto(address)
    wait_until_ready(page)
    before = summarize(conn)
    page.click("#open-quarantine")
    record = page.locator("#quarantine-list article").filter(has_text="INV-3901")
    record.get_by_role("button", name="Fix and replay").click()
    box = record.get_by_label("amount")
    check(box.input_value() == "one hundred", "each field has its own box")
    box.fill("ten")
    record.get_by_role("button", name="Replay this record").click()
    expect(record).to_contain_text("Still not usable")
    record.get_by_label("amount").fill("100.00")
    record.get_by_role("button", name="Replay this record").click()
    expect(page.locator("#quarantine-result")).to_contain_text("The record was loaded")
    page.screenshot(path=SHOTS / "phone_replay.png")
    no_sideways_scroll(page, "replay")
    after = summarize(conn)
    check(after["quarantined"] == before["quarantined"] - 1, "one record fewer is set aside")
    check(page.inner_text("#total") == money(after["total_cents"]) != money(before["total_cents"]), "the total follows")
    check(problems == [], f"browser console errors: {problems}")
    page.close()


def check_actions(browser: Browser, address: str, conn: sqlite3.Connection) -> None:
    """Approve a dispute, then mark it resolved. The total must stay the same."""
    page = browser.new_page(viewport={"width": 1440, "height": 1060})
    problems = watch_for_errors(page)
    page.goto(address)
    wait_until_ready(page)
    row = conn.execute("SELECT * FROM exceptions WHERE type = 'billing_overcharge' ORDER BY amount_cents DESC").fetchone()
    total = page.inner_text("#total")
    open_order(page, row["order_id"])
    decision = page.locator(f"[data-problem='{row['id']}']")
    page.fill("#action-note", "<b>checked with finance</b>")
    decision.get_by_role("button", name="Approve dispute").click()
    expect(decision).to_contain_text("Dispute approved")
    check("<b>checked with finance</b>" in page.inner_text(".history"), "the note is shown as plain text")
    decision.get_by_role("button", name="Mark resolved").click()
    expect(decision.locator("strong")).to_have_text("Resolved")
    check(decision.get_by_role("button").all_inner_texts() == ["Reopen"], "a resolved problem can only be reopened")
    check(page.locator(f"[data-dispute='{row['id']}']").count() == 0, "no dispute button once it is resolved")
    check("(resolved)" in page.inner_text("#rows tr.selected"), "the list shows that it is resolved")
    check(page.locator(".history li").count() == 2, "the history has both steps")
    check(page.inner_text("#total") == total, "the total does not change")
    check(f"Resolved: {money(row['amount_cents'])}" in page.inner_text("#decisions"), "resolved money is shown separately")
    page.locator("#panel").screenshot(path=SHOTS / "laptop_actions.png")
    check(problems == [], f"browser console errors: {problems}")
    page.close()


def check_dirty_feed(browser: Browser, address: str, conn: sqlite3.Connection, original_total: int) -> None:
    """Push every batch, then reset."""
    page = browser.new_page(viewport={"width": 1440, "height": 1060})
    problems = watch_for_errors(page)
    page.goto(address)
    wait_until_ready(page)
    for number in (1, 2, 3):
        page.click("#simulate")
        expect(page.locator("#demo-result")).to_contain_text(f"Batch {number} of 3")
        check(page.inner_text("#total") == money(summarize(conn)["total_cents"]), f"the total after batch {number}")
        if number == 1:
            check('"delivery_promise" was read as "promised_date"' in page.inner_text("#demo-result"), "the renamed column is explained")
            page.locator("#demo").screenshot(path=SHOTS / "laptop_dirty_feed.png")
    check(page.locator("#simulate").is_disabled(), "no fourth batch")
    check("demo data has changed" in page.inner_text("#changed"), "the page says the data has changed")
    page.screenshot(path=SHOTS / "laptop_changed.png")
    page.click("#open-reset")
    page.click("#confirm-reset")
    expect(page.locator("#demo-result")).to_contain_text("original sample data is back")
    check(page.inner_text("#total") == money(original_total), "reset restores the total")
    check(page.locator("#changed").is_hidden(), "the change notice is gone")
    check(problems == [], f"browser console errors: {problems}")
    page.close()


def check_failure_states(browser: Browser, address: str) -> None:
    """A broken connection must give a message, not a blank page."""
    page = browser.new_page()
    page.route("**/api/**", lambda route: route.abort())
    page.goto(address)
    page.wait_for_selector("#page-error:not([hidden])")
    check("did not answer" in page.inner_text("#page-error"), "the error state")
    page.close()


def main() -> int:
    SHOTS.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        database = Path(folder) / "check.db"
        server, address = start_app(database)
        conn = db.connect(database)
        try:
            with sync_playwright() as playwright:
                browser = open_browser(playwright)
                for name in SIZES:
                    check_size(browser, address, conn, name)
                    print(f"OK    {name}, {SIZES[name][0]}px wide")
                original_total = summarize(conn)["total_cents"]
                check_replay(browser, address, conn)
                print("OK    fix and replay")
                check_actions(browser, address, conn)
                print("OK    actions and history")
                check_dirty_feed(browser, address, conn, original_total)
                print("OK    dirty feed and reset")
                check_failure_states(browser, address)
                print("OK    error state")
                browser.close()
        except Exception as error:
            print(f"FAIL  {error}")
            return 1
        finally:
            conn.close()
            server.terminate()
            server.wait(timeout=10)
    return 0


if __name__ == "__main__":
    sys.exit(main())
