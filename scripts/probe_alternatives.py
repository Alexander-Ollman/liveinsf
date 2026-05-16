"""Probe alternative SF rental aggregators with plain curl-equivalent.

If a site responds with a real HTML body (not Access Denied), it's worth
adding a scraper for. Listed in order of likely relevance.
"""
import requests

UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/135.0.0.0 Safari/537.36"
HEADERS = {
    "User-Agent": UA,
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
}

TARGETS = {
    "padmapper":      "https://www.padmapper.com/apartments/san-francisco-ca",
    "hotpads":        "https://hotpads.com/san-francisco-ca/apartments-for-rent",
    "trulia":         "https://www.trulia.com/for_rent/San_Francisco,CA/",
    "realtor":        "https://www.realtor.com/apartments/San-Francisco_CA",
    "rent_com":       "https://www.rent.com/california/san-francisco-apartments",
    "apartmentlist":  "https://www.apartmentlist.com/ca/san-francisco",
    "redfin":         "https://www.redfin.com/city/17151/CA/San-Francisco/apartments-for-rent",  # known to work
    "craigslist":     "https://sfbay.craigslist.org/search/sfc/apa",                              # known to work
    "rentcafe":       "https://www.rentcafe.com/apartments-for-rent/us/ca/san-francisco/",
    "zumper":         "https://www.zumper.com/apartments-for-rent/san-francisco-ca",
}

VERDICTS = ("Access Denied", "denied", "Press & Hold", "verify you", "captcha", "Cloudflare", "human", "blocked")


def short_title(html: str) -> str:
    lo, hi = html.lower().find("<title"), html.lower().find("</title>")
    if lo == -1 or hi == -1:
        return ""
    return html[lo:hi].split(">", 1)[-1].strip()[:80]


def main():
    for name, url in TARGETS.items():
        try:
            r = requests.get(url, headers=HEADERS, timeout=15, allow_redirects=True)
            t = short_title(r.text)
            block = any(s.lower() in (t.lower() + " " + r.text[:1000].lower()) for s in VERDICTS)
            tag = "BLOCKED" if (r.status_code >= 400 or block) else "OK"
            print(f"  {name:<14} HTTP {r.status_code} {tag:<7} | bytes={len(r.text):>7} | title={t!r}")
        except requests.RequestException as e:
            print(f"  {name:<14} ERROR {e!r}")


if __name__ == "__main__":
    main()
