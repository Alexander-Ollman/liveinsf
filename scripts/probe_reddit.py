"""Probe Reddit's public JSON API for SF rental subreddits.

Reddit JSON works with no auth for read-only listing browsing — just append
.json to any URL. Volume is low compared to Craigslist but bot-detection-free.
"""
import json, time
import requests

UA = "liveinsf-research/0.1 (contact: admin@era.computer)"
SUBS = [
    "sanfranciscohousing",
    "AskSF",
    "sfbay",
    "sanfrancisco",
    "BayAreaRealEstate",
]

KEYWORDS = ("rent", "rental", "$", "/mo", "apartment", "bedroom", "bdrm", "studio", "br/", "/ba")


def probe(sub: str):
    url = f"https://www.reddit.com/r/{sub}/new.json?limit=50"
    try:
        r = requests.get(url, headers={"User-Agent": UA}, timeout=15)
    except requests.RequestException as e:
        return {"sub": sub, "error": repr(e)}
    if r.status_code != 200:
        return {"sub": sub, "status": r.status_code}
    posts = r.json().get("data", {}).get("children", [])
    rental_posts = []
    for p in posts:
        d = p["data"]
        text = (d.get("title", "") + " " + d.get("selftext", "")).lower()
        if any(k in text for k in KEYWORDS):
            rental_posts.append({
                "title": d["title"][:80],
                "created": time.strftime("%Y-%m-%d", time.gmtime(d["created_utc"])),
                "url": "https://reddit.com" + d["permalink"],
                "score": d.get("score", 0),
                "comments": d.get("num_comments", 0),
            })
    return {
        "sub": sub,
        "total_posts": len(posts),
        "rental_signal": len(rental_posts),
        "sample": rental_posts[:5],
    }


print("Reddit JSON probe (no auth, just User-Agent):\n")
for sub in SUBS:
    res = probe(sub)
    print(f"r/{res['sub']:<25} {res.get('total_posts', '?'):>3} posts, {res.get('rental_signal', '?'):>3} rental-signal")
    for s in res.get("sample", [])[:3]:
        print(f"  - {s['created']}  ▲{s['score']:>3}  💬{s['comments']:>2}  {s['title']}")
        print(f"    {s['url']}")
    print()
