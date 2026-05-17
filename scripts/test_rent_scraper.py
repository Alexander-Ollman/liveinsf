"""Standalone smoke test of scrape_rent_com — no docker, no DB needed."""
import os, sys
os.environ.setdefault("DATABASE_URL", "postgresql://stub/stub")
sys.path.insert(0, ".")

import scraper

class FakeConn:
    def cursor(self):
        class C:
            def execute(self, *a, **kw): pass
            def fetchone(self): return None
        return C()
    def commit(self): pass
    def rollback(self): pass

new_count = [0]
def fake_save(conn, listing, log_callback=None):
    new_count[0] += 1
    title = (listing["Title"] or "")[:48]
    addr = (listing.get("Address") or "")[:38]
    print(f"  + {listing.get('Price', '?'):<18} beds={listing.get('Bedrooms', '-')!s:<3} baths={listing.get('Bathrooms', '-')!s:<4} {title:<48} {addr}")
    return True

scraper.save_listing = fake_save
scraper.is_duplicate_listing = lambda c, l, log_callback=None: (False, None)

# Cap to 1 page for the smoke test
os.environ["RENT_COM_MAX_PAGES"] = "1"

scraper.scrape_rent_com(FakeConn(), log_callback=lambda m: print(f"[log] {m}"))
print(f"\n=== {new_count[0]} listings parsed ===")
