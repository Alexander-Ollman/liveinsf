"""Probe whether patchright (patched Playwright) bypasses Apartments + Zillow bot detection.

We test both sites in both vanilla Playwright and patchright, with both headless
and headful Chromium. Outputs page title + first 200 chars of body so we can
tell "Access Denied" from real content.
"""
from __future__ import annotations

import sys

TARGETS = {
    "apartments": "https://www.apartments.com/san-francisco-ca/1-bedrooms/under-6000/",
    "zillow": (
        "https://www.zillow.com/homes/for_rent/?searchQueryState=%7B%22pagination%22%3A%7B%7D%2C"
        "%22isMapVisible%22%3Atrue%2C%22mapBounds%22%3A%7B%22west%22%3A-122.5158%2C"
        "%22east%22%3A-122.3551%2C%22south%22%3A37.7077%2C%22north%22%3A37.8324%7D%2C"
        "%22mapZoom%22%3A12%2C%22filterState%22%3A%7B%22price%22%3A%7B%22max%22%3A6000%7D%2C"
        "%22beds%22%3A%7B%22min%22%3A1%7D%2C%22mp%22%3A%7B%22max%22%3A6000%7D%7D%2C"
        "%22isListVisible%22%3Atrue%7D"
    ),
}


def probe(library_name, sync_playwright_factory, headless=True, persistent=False):
    print(f"\n=== {library_name} headless={headless} persistent={persistent} ===")
    try:
        with sync_playwright_factory() as p:
            if persistent:
                ctx = p.chromium.launch_persistent_context(
                    user_data_dir="/tmp/probe_profile",
                    headless=headless,
                    no_viewport=True,
                )
                page = ctx.pages[0] if ctx.pages else ctx.new_page()
            else:
                browser = p.chromium.launch(headless=headless)
                ctx = browser.new_context(
                    user_agent="Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/135.0.0.0 Safari/537.36",
                    viewport={"width": 1280, "height": 800},
                )
                page = ctx.new_page()

            for name, url in TARGETS.items():
                try:
                    page.goto(url, wait_until="domcontentloaded", timeout=30000)
                    page.wait_for_timeout(3000)  # let any client checks fire
                    title = page.title()
                    body_start = (page.evaluate("document.body.innerText.slice(0, 240)") or "").strip().replace("\n", " | ")
                    verdict = "BLOCKED" if any(s in title or s in body_start for s in ("Access Denied", "denied", "Are you a human", "Press & Hold", "verify you are a human", "captcha")) else "??"
                    print(f"  {name}: title={title!r}")
                    print(f"    body: {body_start[:200]!r}")
                    print(f"    verdict: {verdict}")
                except Exception as e:
                    print(f"  {name}: error {e!r}")

            if persistent:
                ctx.close()
            else:
                browser.close()
    except Exception as e:
        print(f"  fatal: {e!r}")


def main():
    from playwright.sync_api import sync_playwright as vanilla
    from patchright.sync_api import sync_playwright as patched

    probe("vanilla playwright", vanilla, headless=True)
    probe("patchright",        patched, headless=True)
    probe("patchright persistent ctx", patched, headless=True, persistent=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
