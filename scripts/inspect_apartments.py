"""Open apartments.com SF and probe for listing selectors."""
from playwright.sync_api import sync_playwright

URL = "https://www.apartments.com/san-francisco-ca/1-bedrooms/under-6000/"

with sync_playwright() as p:
    browser = p.chromium.launch(headless=True)
    ctx = browser.new_context(
        user_agent="Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/135.0.0.0 Safari/537.36"
    )
    page = ctx.new_page()
    page.goto(URL, wait_until="networkidle", timeout=30000)
    print("Title:", page.title())
    print("URL:", page.url)

    for sel in [
        "article.placard",
        ".property-info",
        "li.mortar-wrapper",
        "article",
        "[data-listingid]",
        "[data-listing-id]",
        "[data-listingkey]",
        ".placard",
        ".propertyCard",
        ".property-card",
        "div.placard-content",
        "section.property",
        "li[data-listing-id]",
        "a[href*='/san-francisco-ca/']",
    ]:
        count = page.locator(sel).count()
        print(f"  {sel!r}: {count}")

    # Take a screenshot for visual inspection
    page.screenshot(path="/tmp/apartments.png", full_page=False)
    print("Screenshot saved to /tmp/apartments.png")

    # Dump a snippet of the HTML around the first article to learn the structure
    article_html = page.evaluate("document.querySelector('article')?.outerHTML?.slice(0, 800)") or "no <article>"
    print("\nFirst <article> snippet:")
    print(article_html)

    browser.close()
