"""Probe whether Camoufox (Firefox-based stealth) bypasses Apartments + Zillow."""
from camoufox.sync_api import Camoufox

TARGETS = {
    "apartments": "https://www.apartments.com/san-francisco-ca/1-bedrooms/under-6000/",
    "zillow": "https://www.zillow.com/san-francisco-ca/rentals/",
}

with Camoufox(headless=True, humanize=True) as browser:
    page = browser.new_page()
    for name, url in TARGETS.items():
        try:
            page.goto(url, wait_until="domcontentloaded", timeout=45000)
            page.wait_for_timeout(6000)
            title = page.title()
            body = (page.evaluate("document.body.innerText.slice(0, 300)") or "").strip().replace("\n", " | ")
            blocked = any(s in (title.lower() + " " + body.lower()) for s in (
                "access denied", "denied", "press & hold", "human", "captcha", "cloudflare", "blocked"
            ))
            print(f"{name}:")
            print(f"  title: {title!r}")
            print(f"  body : {body[:240]!r}")
            print(f"  verdict: {'BLOCKED' if blocked else 'POSSIBLY OK'}")
        except Exception as e:
            print(f"{name}: error {e!r}")
