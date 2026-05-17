"""Sniff ApartmentList XHRs to find its listings API."""
from playwright.sync_api import sync_playwright

URL = "https://www.apartmentlist.com/ca/san-francisco"

captured = []

with sync_playwright() as p:
    browser = p.chromium.launch(headless=True)
    ctx = browser.new_context(
        user_agent="Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 Chrome/135.0.0.0 Safari/537.36",
        viewport={"width": 1400, "height": 900},
    )
    page = ctx.new_page()

    def on_response(resp):
        url = resp.url
        ct = (resp.headers.get("content-type") or "").lower()
        rt = resp.request.resource_type
        if rt in ("xhr", "fetch") and ("json" in ct or "graphql" in url.lower()) and "apartmentlist" in url:
            try:
                body = resp.text()
            except Exception:
                body = ""
            if len(body) > 500:
                captured.append({
                    "url": url, "method": resp.request.method,
                    "bytes": len(body),
                    "request_body": (resp.request.post_data or "")[:400],
                    "response_head": body[:600],
                })

    page.on("response", on_response)
    page.goto(URL, wait_until="domcontentloaded", timeout=45000)
    page.wait_for_timeout(10000)
    next_data_size = page.evaluate("document.getElementById('__NEXT_DATA__')?.textContent?.length || 0")
    print(f"__NEXT_DATA__ size: {next_data_size}")
    if next_data_size > 0:
        snippet = page.evaluate("document.getElementById('__NEXT_DATA__').textContent.slice(0, 800)")
        print(snippet)
    browser.close()

print(f"\nCaptured {len(captured)} apartmentlist JSON XHRs:")
for c in captured[:6]:
    print()
    print(f"URL: {c['url']}")
    print(f"  method={c['method']} bytes={c['bytes']}")
    print(f"  request_body: {c['request_body']!r}")
    print(f"  response_head: {c['response_head']!r}")
