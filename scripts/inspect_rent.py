"""Parse Rent.com __NEXT_DATA__ to find listings array."""
import json
from playwright.sync_api import sync_playwright

URL = "https://www.rent.com/california/san-francisco-apartments"

with sync_playwright() as p:
    browser = p.chromium.launch(headless=True)
    ctx = browser.new_context(
        user_agent="Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 Chrome/135.0.0.0 Safari/537.36",
        viewport={"width": 1400, "height": 900},
    )
    page = ctx.new_page()
    page.goto(URL, wait_until="domcontentloaded", timeout=30000)
    page.wait_for_timeout(4000)
    raw = page.evaluate("document.getElementById('__NEXT_DATA__').textContent")
    browser.close()

data = json.loads(raw)


def walk(obj, path="", depth=0):
    """Find any list of dicts that look like listings (have 'price' + ('address' or 'name'))."""
    if depth > 10:
        return
    if isinstance(obj, list):
        if obj and isinstance(obj[0], dict):
            keys = set(obj[0].keys())
            if "price" in keys and ("address" in keys or "name" in keys or "urlPathname" in keys):
                yield path, len(obj), sorted(keys)
        for i, v in enumerate(obj[:3]):
            yield from walk(v, f"{path}[{i}]", depth + 1)
    elif isinstance(obj, dict):
        for k, v in obj.items():
            yield from walk(v, f"{path}.{k}", depth + 1)


print("Listing-shaped arrays in __NEXT_DATA__:")
for path, n, keys in walk(data):
    print(f"  {path} — {n} entries")
    print(f"    keys: {keys}")

# Try common Rent.com schema location
try:
    initial = data["props"]["pageProps"]
    print("\npageProps top-level keys:", list(initial.keys())[:20])
except Exception:
    pass
