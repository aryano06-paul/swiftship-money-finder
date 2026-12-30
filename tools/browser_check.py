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
SIZES = {"laptop": (1440, 900), "phone": (390, 844)}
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


def go(page: Page, link: str) -> None:
    """Use the menu, like a person."""
    page.get_by_role("navigation").get_by_role("link", name=link).click()
    page.wait_for_selector(f"nav a[aria-current=page]:text-is('{link}')")
    wait_until_ready(page)


def no_sideways_scroll(page: Page, where: str) -> None:
    width = page.evaluate("[document.documentElement.scrollWidth, window.innerWidth]")
    check(width[0] <= width[1], f"{where}: the page scrolls sideways ({width[0]} > {width[1]})")


def show_every_row(page: Page) -> None:
    more = page.locator("#show-all")
    if more.is_visible() and more.inner_text().startswith("Show all"):
        more.click()
        wait_until_ready(page)


def cents(text: str) -> int:
    return round(float(re.sub(r"[$,]", "", text)) * 100)


def check_filter(page: Page, conn: sqlite3.Connection, carrier: str = "", tier: str = "", kind: str = "") -> None:
    """The list must show exactly what the database holds for these filters."""
    for name, value in (("carrier", carrier), ("tier", tier), ("type", kind)):
        page.select_option(f"select[name={name}]", value)
    wait_until_ready(page)
    expected = summarize(conn, carrier or None, tier or None, kind or None)
    label = f"{carrier or 'all'}, {tier or 'all'}, {kind or 'all'}"
    check(page.locator("#clear-filters").is_visible() == bool(carrier or tier or kind), "Clear filters button")
    if expected["exception_count"] == 0:
        check("No problems match" in page.inner_text("#list-note"), "the empty state")
        return
    check(f"{money(expected['total_cents'])} at risk" in page.inner_text("#list-note"), f"total is wrong for {label}")
    show_every_row(page)
    shown = sum(cents(text) for text in page.locator("#rows .amount").all_inner_texts() if text.startswith("$"))
    check(shown == expected["total_cents"], f"the list does not add up for {label}")


def open_order(page: Page, order_id: str) -> None:
    """From the list to one order."""
    go(page, "Problems")
    show_every_row(page)
    page.locator(f"#rows a[href='#order/{order_id}']").click()
    expect(page.locator("#order h1")).to_have_text(order_id)
    wait_until_ready(page)


def check_overview(page: Page, summary: dict) -> None:
    """All the headline figures, against the database."""
    check(page.inner_text(".brand") == "SwiftShip", "the name")
    check(page.inner_text("#total") == money(summary["total_cents"]), "total at risk")
    groups = page.inner_text("#groups")
    for name in ("lost", "claim_back", "prevent"):
        check(money(summary["by_group"][name]["amount_cents"]) in groups, f"overview: {name}")
    tiles = page.inner_text("#tiles")
    late = summary["late"]
    for text in (f"{late['percent']}%", f"{late['late']} of {late['orders']} orders", money(summary["overcharges_cents"]),
                 str(summary["quarantined"])):
        check(text in tiles, f"overview tiles: {text}")
    for fix in summary["top_fixes"]:
        check(money(fix["amount_cents"]) in page.inner_text("#fixes"), "the three fixes")
    for title in ("See the breakdown", "How sure are we?"):
        page.get_by_text(title).click()
    for part in summary["by_type"].values():
        check(money(part["amount_cents"]) in page.inner_text("#by-type"), "breakdown by problem")
    for code, part in summary["by_carrier"].items():
        check(code == "UNKNOWN" or money(part["amount_cents"]) in page.inner_text("#by-carrier"), "breakdown by carrier")
    check(money(summary["assumed_cents"]) in page.inner_text("#notes"), "the note about assumed rates")


def check_size(browser: Browser, address: str, conn: sqlite3.Connection, name: str) -> None:
    width, height = SIZES[name]
    page = browser.new_page(viewport={"width": width, "height": height})
    problems = watch_for_errors(page)
    page.goto(address)
    wait_until_ready(page)
    page.wait_for_timeout(800)   # let the short fade finish
    page.screenshot(path=SHOTS / f"{name}_1_overview.png", full_page=True)
    summary = summarize(conn)
    check_overview(page, summary)
    no_sideways_scroll(page, f"{name}, overview")

    # The tiles lead to the right place
    page.locator(".tile").nth(1).click()
    wait_until_ready(page)
    check(page.input_value("select[name=type]") == "billing_overcharge", "a tile opens the filtered list")
    page.click("#clear-filters")
    wait_until_ready(page)
    page.screenshot(path=SHOTS / f"{name}_2_problems.png", full_page=True)
    no_sideways_scroll(page, f"{name}, problems")

    # Every filter, alone and combined
    for carrier in ["", *summary["by_carrier"]]:
        check_filter(page, conn, carrier=carrier)
    for tier in ("Enterprise", "Standard"):
        check_filter(page, conn, tier=tier)
    for kind in TYPES:
        check_filter(page, conn, kind=kind)
    check_filter(page, conn, "UNKNOWN", "Enterprise", "sla_breach")
    check_filter(page, conn, "NORTHLINE", "Enterprise", "sla_breach")
    # Opening an order and going back keeps the filters
    page.locator("#rows a").first.click()
    page.wait_for_selector("#order h1")
    page.go_back()
    page.wait_for_selector("#problems:not([hidden])")
    wait_until_ready(page)
    check(page.input_value("select[name=carrier]") == "NORTHLINE", "Back keeps the filters")
    page.click("#clear-filters")
    wait_until_ready(page)

    # An order that is late and overcharged holds two kinds of money
    show_every_row(page)
    mixed = page.locator("#rows a").filter(has_text="Late and overcharged").first
    check(mixed.locator(".kind").all_text_contents() == ["Lost", "Claim back"], "both kinds of money are named")

    # One order of each type
    for kind in TYPES:
        row = conn.execute("SELECT * FROM exceptions WHERE type = ? ORDER BY amount_cents DESC, id", (kind,)).fetchone()
        open_order(page, row["order_id"])
        text = page.inner_text("#order")
        check(money(row["amount_cents"]) in text and row["problem"] in text, f"{row['id']} shows its amount and problem")
        check(all(word in page.inner_text(".compare thead") for word in ("Order", "Tracking", "Bill")), "side by side")
        disputes = conn.execute("SELECT COUNT(*) FROM exceptions WHERE order_id = ? AND type = 'billing_overcharge'",
                                (row["order_id"],)).fetchone()[0]
        check(page.locator("[data-dispute]").count() == disputes, f"dispute buttons on {row['order_id']}")
        page.get_by_text("Raw records").click()
        check(page.locator("#order .raw pre").first.is_visible(), "raw records open")
        no_sideways_scroll(page, f"{name}, {row['id']}")

    # An order with no match, and an order with two problems
    orphan = conn.execute("SELECT order_id FROM exceptions WHERE rule = 'charge_without_order'").fetchone()[0]
    open_order(page, orphan)
    check("No matching order" in page.inner_text("#order"), "an orphan explains itself")
    both = conn.execute("SELECT order_id, SUM(amount_cents) AS cents FROM exceptions WHERE type IN ('sla_breach', 'billing_overcharge') "
                        "GROUP BY order_id HAVING COUNT(DISTINCT type) = 2").fetchone()
    open_order(page, both["order_id"])
    check(page.inner_text(".order-head .amount") == money(both["cents"]), "two problems are added together")
    bill = conn.execute("SELECT * FROM exceptions WHERE order_id = ? AND type = 'billing_overcharge'", (both["order_id"],)).fetchone()
    check(page.inner_text("[data-dispute]") == f"Dispute {money(bill['amount_cents'])} overcharge", "the button names the overcharge alone")
    page.screenshot(path=SHOTS / f"{name}_3_order.png", full_page=True)

    # Dispute email
    page.click("[data-dispute]")
    page.wait_for_selector("#email-dialog[open]")
    check(both["order_id"] in page.inner_text("#email-body"), "the email is about this order")
    check("Nothing is sent" in page.inner_text("#email-dialog"), "the email says nothing is sent")
    page.click("#copy-email")
    expect(page.locator("#copy-result")).not_to_be_empty()
    page.screenshot(path=SHOTS / f"{name}_4_email.png")
    page.keyboard.press("Escape")

    # Records to fix: the exact reason and the original are one click away
    go(page, "Records to fix")
    page.screenshot(path=SHOTS / f"{name}_5_records_to_fix.png", full_page=True)
    for row in conn.execute("SELECT * FROM quarantine").fetchall():
        item = page.locator(f"[data-record='{row['id']}']")
        item.get_by_role("button", name="Fix and replay").click()
        check(row["reason"] in item.inner_text() and row["content"][:60] in item.inner_text(), f"set-aside record {row['id']}")
    no_sideways_scroll(page, f"{name}, records to fix")

    # Keyboard only
    go(page, "Problems")
    second = page.locator("#rows a").nth(1)
    order_id = second.get_attribute("href").split("/")[1]
    second.focus()
    page.keyboard.press("Enter")
    expect(page.locator("#order h1")).to_have_text(order_id)

    # An order that does not exist gives a message, not a blank page
    page.goto(f"{address}/#order/NOPE-1")
    expect(page.locator("#order")).to_contain_text("no open problem")
    check(problems == [], f"browser console errors: {problems}")
    page.close()


def check_replay(browser: Browser, address: str, conn: sqlite3.Connection) -> None:
    """Fix a set-aside bill on the page and watch the total change."""
    page = browser.new_page(viewport={"width": 390, "height": 844})
    problems = watch_for_errors(page)
    page.goto(address)
    go(page, "Records to fix")
    before = summarize(conn)
    record = page.locator("#fix-list li").filter(has_text="INV-3901")
    record.get_by_role("button", name="Fix and replay").click()
    box = record.get_by_label("amount")
    check(box.input_value() == "one hundred", "each field has its own box")
    box.fill("ten")
    record.get_by_role("button", name="Replay this record").click()
    expect(record).to_contain_text("Still not usable")
    record.get_by_label("amount").fill("100.00")
    record.get_by_role("button", name="Replay this record").click()
    expect(page.locator("#fix-result")).to_contain_text("The record was loaded")
    page.screenshot(path=SHOTS / "phone_6_fixed.png")
    no_sideways_scroll(page, "replay")
    after = summarize(conn)
    check(after["quarantined"] == before["quarantined"] - 1, "one record fewer is set aside")
    go(page, "Overview")
    check(page.inner_text("#total") == money(after["total_cents"]) != money(before["total_cents"]), "the total follows")
    check(problems == [], f"browser console errors: {problems}")
    page.close()


def check_actions(browser: Browser, address: str, conn: sqlite3.Connection) -> None:
    """Approve a dispute, then mark it resolved. The total must stay the same."""
    page = browser.new_page(viewport={"width": 1440, "height": 900})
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
    check(page.locator(".history li").count() == 2, "the history has both steps")
    page.screenshot(path=SHOTS / "laptop_6_decision.png", full_page=True)
    go(page, "Problems")
    show_every_row(page)
    check("(resolved)" in page.inner_text(f"#rows a[href='#order/{row['order_id']}']"), "the list shows that it is resolved")
    go(page, "Overview")
    check(page.inner_text("#total") == total, "the total does not change")
    page.get_by_text("How sure are we?").click()
    check(f"{money(row['amount_cents'])} is marked resolved" in page.inner_text("#notes"), "resolved money is shown separately")
    check(problems == [], f"browser console errors: {problems}")
    page.close()


def check_dirty_feed(browser: Browser, address: str, conn: sqlite3.Connection, original_total: int) -> None:
    """Push every batch, then reset."""
    page = browser.new_page(viewport={"width": 1440, "height": 900})
    problems = watch_for_errors(page)
    page.goto(address)
    go(page, "Records to fix")
    for number in (1, 2, 3):
        page.click("#simulate")
        expect(page.locator("#demo-result")).to_contain_text(f"Batch {number} of 3")
        check(money(summarize(conn)["total_cents"]) in page.inner_text("#demo-result"), f"the total after batch {number}")
        if number == 1:
            check('"delivery_promise" was read as "promised_date"' in page.inner_text("#demo-result"), "the renamed column is explained")
            page.locator(".demo").screenshot(path=SHOTS / "laptop_7_dirty_feed.png")
    check(page.locator("#simulate").is_disabled(), "no fourth batch")
    check("demo data has changed" in page.inner_text("#changed"), "the page says the data has changed")
    page.click("#open-reset")
    page.click("#confirm-reset")
    expect(page.locator("#demo-result")).to_contain_text("original sample data is back")
    check(page.locator("#changed").is_hidden(), "the change notice is gone")
    go(page, "Overview")
    check(page.inner_text("#total") == money(original_total), "reset restores the total")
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
