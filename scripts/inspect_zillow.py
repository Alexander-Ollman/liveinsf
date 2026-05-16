"""Open zillow.com SF rentals and probe."""
from playwright.sync_api import sync_playwright

URL = ("https://www.zillow.com/homes/for_rent/?searchQueryState=%7B%22pagination%22%3A%7B%7D%2C"
       "%22isMapVisible%22%3Atrue%2C%22mapBounds%22%3A%7B%22west%22%3A-122.5158%2C"
       "%22east%22%3A-122.3551%2C%22south%22%3A37.7077%2C%22north%22%3A37.8324%7D%2C"
       "%22mapZoom%22%3A12%2C%22filterState%22%3A%7B%22price%22%3A%7B%22max%22%3A6000%7D%2C"
       "%22beds%22%3A%7B%22min%22%3A1%7D%2C%22mp%22%3A%7B%22max%22%3A6000%7D%7D%2C"
       "%22isListVisible%22%3Atrue%7D")

with sync_playwright() as p:
    browser = p.chromium.launch(headless=True)
    ctx = browser.new_context(
        user_agent="Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/135.0.0.0 Safari/537.36"
    )
    page = ctx.new_page()
    page.goto(URL, wait_until="domcontentloaded", timeout=30000)
    print("Title:", page.title())
    print("URL:", page.url)
    body_text_start = (page.evaluate("document.body.innerText.slice(0, 300)") or "").strip()
    print("\nBody text head:")
    print(body_text_start)

    for sel in [
        "article",
        "[data-test='property-card']",
        "[data-test='search-result-list-container']",
        ".StyledPropertyCardDataWrapper",
        ".list-card",
        ".PropertyCardWrapper",
        ".ListItem-c11n-8-86-1__sc-13rwu5a-0",
        "ul li article",
    ]:
        count = page.locator(sel).count()
        print(f"  {sel!r}: {count}")
    browser.close()
