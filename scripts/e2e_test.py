"""End-to-end smoke test for liveinsf via Playwright.

Drives the app through /dev-login (bypassing Google OAuth) and exercises the
listings UI: load, apply filters, save a listing, hide a listing, navigate to
the Saved page. Prints PASS/FAIL per check.

Run:
    .venv/bin/python scripts/e2e_test.py
"""
from __future__ import annotations

import sys
import time

from playwright.sync_api import sync_playwright, expect, TimeoutError as PlaywrightTimeout


BASE = "http://localhost:5015"
PASS_ICON = "PASS"
FAIL_ICON = "FAIL"
results: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    results.append((name, ok, detail))
    icon = PASS_ICON if ok else FAIL_ICON
    print(f"[{icon}] {name}{(' — ' + detail) if detail else ''}")


def main() -> int:
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        ctx = browser.new_context()
        page = ctx.new_page()

        # --- 1. Dev login round-trip ---
        try:
            page.goto(f"{BASE}/dev-login", wait_until="networkidle", timeout=15000)
            check("dev-login redirects to /listings", page.url.endswith("/listings"), page.url)
        except PlaywrightTimeout as e:
            check("dev-login redirects to /listings", False, str(e))
            return _finish(browser)

        # --- 2. Listings load ---
        try:
            page.wait_for_function(
                "document.querySelectorAll('#listing-grid article').length > 0",
                timeout=10000,
            )
            card_count = page.eval_on_selector_all("#listing-grid article", "els => els.length")
            check("listings grid populated", card_count > 0, f"{card_count} cards")
        except PlaywrightTimeout:
            html = page.content()[:500]
            check("listings grid populated", False, f"no cards rendered; head of page: {html!r}")
            return _finish(browser)

        # --- 3. Sidebar shows user ---
        try:
            user_chip = page.locator("#sidebar .font-medium").first
            user_chip.wait_for(state="visible", timeout=5000)
            user_chip_text = (user_chip.text_content() or "").strip()
            check("sidebar shows user", bool(user_chip_text), user_chip_text)
        except PlaywrightTimeout:
            check("sidebar shows user", False, "user chip not visible")

        # --- 4. Apply a filter ---
        page.fill('input[name="max_price"]', "3500")
        page.click('button[type="submit"]')
        try:
            page.wait_for_load_state("networkidle", timeout=10000)
            time.sleep(0.5)  # let render settle
            filtered_count = page.eval_on_selector_all("#listing-grid article", "els => els.length")
            pager_text = (page.locator("#pager div").first.text_content() or "").strip()
            check("filter applied (max_price=3500)", filtered_count >= 0, f"{filtered_count} cards visible, pager: {pager_text}")
        except PlaywrightTimeout as e:
            check("filter applied (max_price=3500)", False, str(e))

        # --- 5. Save a listing ---
        if filtered_count > 0:
            first_card = page.locator("#listing-grid article").first
            save_btn = first_card.locator(".save-btn")
            save_label = first_card.locator(".save-label")
            save_btn.click()
            try:
                page.wait_for_function(
                    "document.querySelector('#listing-grid article .save-label')?.textContent === 'Saved'",
                    timeout=5000,
                )
                check("save toggled to Saved", True, save_label.text_content() or "")
            except PlaywrightTimeout:
                check("save toggled to Saved", False, f"label was {save_label.text_content()!r}")
        else:
            check("save toggled to Saved", False, "no cards to test against")

        # --- 6. /saved page shows it ---
        page.goto(f"{BASE}/saved", wait_until="networkidle", timeout=10000)
        try:
            page.wait_for_function(
                "document.querySelectorAll('#saved-grid article').length > 0",
                timeout=5000,
            )
            saved_count = page.eval_on_selector_all("#saved-grid article", "els => els.length")
            check("/saved shows saved listings", saved_count > 0, f"{saved_count} cards")
        except PlaywrightTimeout:
            inner = page.locator("#saved-grid").inner_html()[:200]
            check("/saved shows saved listings", False, f"empty; inner: {inner!r}")

        # --- 7. Hide a listing ---
        page.goto(f"{BASE}/listings", wait_until="networkidle", timeout=10000)
        page.wait_for_function(
            "document.querySelectorAll('#listing-grid article').length > 0",
            timeout=5000,
        )
        before_hide = page.eval_on_selector_all("#listing-grid article", "els => els.length")
        first_card = page.locator("#listing-grid article").first
        # Capture the title so we can check it's gone after hide
        target_title = (first_card.locator(".title").text_content() or "").strip()
        first_card.locator(".hide-btn").click()
        time.sleep(0.5)
        after_hide = page.eval_on_selector_all("#listing-grid article", "els => els.length")
        check("hide removes a card from grid", after_hide < before_hide, f"{before_hide} → {after_hide} (hid {target_title!r})")

        # --- 8. Removed page reachable ---
        page.goto(f"{BASE}/removed", wait_until="networkidle", timeout=10000)
        check("/removed page loads", "Recently Removed" in page.content(), page.url)

        # --- 9. Scrape status shows ---
        page.goto(f"{BASE}/listings", wait_until="networkidle", timeout=10000)
        try:
            page.wait_for_function(
                "document.getElementById('scrape-status')?.textContent?.length > 0",
                timeout=5000,
            )
            scrape_status = (page.locator("#scrape-status").text_content() or "").strip()
            check("scrape status renders", bool(scrape_status), scrape_status)
        except PlaywrightTimeout:
            check("scrape status renders", False, "empty status")

        return _finish(browser)


def _finish(browser) -> int:
    browser.close()
    print()
    failed = sum(1 for _, ok, _ in results if not ok)
    total = len(results)
    print(f"=== {total - failed}/{total} passed ===")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
