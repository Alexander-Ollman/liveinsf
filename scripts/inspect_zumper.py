"""Capture Zumper /listables/maplist/pins request shape + response sample."""
import json
from playwright.sync_api import sync_playwright

URL = "https://www.zumper.com/apartments-for-rent/san-francisco-ca?price-max=6000&beds-min=1"

with sync_playwright() as p:
    browser = p.chromium.launch(headless=True)
    ctx = browser.new_context(
        user_agent="Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 Chrome/135.0.0.0 Safari/537.36",
        viewport={"width": 1400, "height": 900},
    )
    page = ctx.new_page()

    captured = []

    def on_response(resp):
        if "listables/maplist/pins" in resp.url:
            req = resp.request
            try:
                body = resp.text()
                req_body = req.post_data
                captured.append({
                    "url": resp.url,
                    "method": req.method,
                    "request_headers": {k: v for k, v in req.headers.items() if k.lower() in ("content-type", "accept", "x-zumper-client-version")},
                    "request_body": req_body[:2000] if req_body else None,
                    "response_head": body[:2500],
                    "response_bytes": len(body),
                })
            except Exception as e:
                captured.append({"err": repr(e)})

    page.on("response", on_response)

    page.goto(URL, wait_until="domcontentloaded", timeout=30000)
    page.wait_for_timeout(7000)
    browser.close()

print(f"Captured {len(captured)} pins requests")
if captured:
    print(json.dumps(captured[0], indent=2)[:4000])
