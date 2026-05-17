"""Scraper worker process.

Runs as a separate container alongside the web app. On a schedule, iterates
the 4 sources sequentially (one Selenium Chrome at a time to keep RAM under
control), records a row in scrape_runs per source, and — when SCRAPER_ENABLED
is set — invokes the actual scraping functions from scraper.py.

The scraper functions still target SQLite and are ported to Postgres in a
follow-up commit. Until then, SCRAPER_ENABLED defaults to "false" so this
worker simply exercises the schedule + scrape_runs plumbing.
"""
from __future__ import annotations

import logging
import os
import signal
import sys
from datetime import datetime
from typing import Callable

from apscheduler.schedulers.blocking import BlockingScheduler

from db import bootstrap_schema, get_cursor, init_pool

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
log = logging.getLogger("worker")


ALL_SOURCES = ("Craigslist", "Apartments.com", "Redfin", "Zillow", "Zumper", "Rent.com")


def _enabled_sources() -> tuple[str, ...]:
    """Read SCRAPER_SOURCES env (comma-separated). Defaults to the four that
    work without residential proxies. Apartments.com and Zillow both serve
    "Access Denied" pages to headless Chromium from datacenter IPs; enabling
    them needs stealth tooling or residential proxies first.
    """
    raw = os.environ.get("SCRAPER_SOURCES", "").strip()
    if not raw:
        return ("Craigslist", "Redfin", "Zumper", "Rent.com")
    requested = [s.strip() for s in raw.split(",") if s.strip()]
    return tuple(s for s in ALL_SOURCES if s in requested)

URL_ENV = {
    "Craigslist": "CRAIGSLIST_URL",
    "Apartments.com": "APARTMENTS_URL",
    "Redfin": "REDFIN_URL",
    "Zillow": "ZILLOW_URL",
}


def _scraper_enabled() -> bool:
    return os.environ.get("SCRAPER_ENABLED", "false").lower() in ("1", "true", "yes")


def _open_run(source: str) -> int:
    with get_cursor(commit=True) as cur:
        cur.execute(
            "INSERT INTO scrape_runs (source) VALUES (%s) RETURNING id",
            (source,),
        )
        return cur.fetchone()[0]


def _close_run(run_id: int, new_count: int, updated_count: int, error: str | None) -> None:
    with get_cursor(commit=True) as cur:
        cur.execute(
            """
            UPDATE scrape_runs
               SET finished_at = NOW(),
                   new_count = %s,
                   updated_count = %s,
                   error = %s
             WHERE id = %s
            """,
            (new_count, updated_count, error, run_id),
        )


def _resolve_scrape_fn(source: str) -> Callable | None:
    """Lazy-import scraper.py so import errors don't kill the worker boot.

    Returns None if scraper.py can't be imported (e.g. while it's still
    SQLite-only, before the port lands).
    """
    try:
        import scraper  # noqa: PLC0415
    except Exception as exc:  # noqa: BLE001
        log.warning("scraper module not importable yet: %s", exc)
        return None
    return {
        "Craigslist": getattr(scraper, "scrape_craigslist", None),
        "Apartments.com": getattr(scraper, "scrape_apartments_com", None),
        "Redfin": getattr(scraper, "scrape_redfin", None),
        "Zillow": getattr(scraper, "scrape_zillow", None),
        "Zumper": getattr(scraper, "scrape_zumper", None),
        "Rent.com": getattr(scraper, "scrape_rent_com", None),
    }.get(source)


def _scrape_with_counter(fn, db_conn) -> tuple[int, int]:
    """Invoke a scraper function and capture new vs updated counts.

    The scraper functions take (db_conn, thread_id, log_callback, progress_callback)
    and emit progress via the callback as (total, processed, new_added). We grab
    the final new_added value as new_count; updated_count is best-effort
    (computed as processed - new_added).
    """
    counters = {"total": 0, "processed": 0, "new": 0}

    def log_cb(msg: str) -> None:
        log.info("   %s", msg)

    def progress_cb(total: int, processed: int, new_added: int) -> None:
        counters["total"] = total
        counters["processed"] = processed
        counters["new"] = new_added

    fn(db_conn, 1, log_cb, progress_cb)
    new = counters["new"]
    updated = max(0, counters["processed"] - new)
    return new, updated


def scrape_source(source: str) -> None:
    """Run a single source end-to-end, recording its scrape_runs row."""
    log.info("→ %s starting", source)
    run_id = _open_run(source)
    new_count = updated_count = 0
    error: str | None = None
    try:
        if not _scraper_enabled():
            error = "SCRAPER_ENABLED=false (plumbing-only run)"
            log.info("   skipped (%s)", error)
        else:
            fn = _resolve_scrape_fn(source)
            if fn is None:
                error = f"scraper function for {source} not available"
                log.warning("   %s", error)
            else:
                import scraper  # noqa: PLC0415
                db_conn = scraper.setup_database()
                try:
                    new_count, updated_count = _scrape_with_counter(fn, db_conn)
                finally:
                    db_conn.close()
    except Exception as exc:  # noqa: BLE001
        error = repr(exc)
        log.exception("   %s failed", source)
    finally:
        _close_run(run_id, new_count, updated_count, error)
        log.info("← %s finished (new=%d updated=%d err=%s)", source, new_count, updated_count, error or "none")


def run_cycle() -> None:
    sources = _enabled_sources()
    log.info("=== scrape cycle %s — sources=%s ===",
             datetime.utcnow().isoformat(timespec="seconds"), ",".join(sources))
    for source in sources:
        try:
            scrape_source(source)
        except Exception:
            log.exception("source %s wrapper failed", source)


def main() -> None:
    log.info("worker boot — scraper_enabled=%s", _scraper_enabled())
    init_pool(minconn=1, maxconn=3)
    bootstrap_schema()

    interval_min = int(os.environ.get("SCRAPE_INTERVAL_MINUTES", "60"))
    scheduler = BlockingScheduler(timezone="UTC")
    scheduler.add_job(run_cycle, "interval", minutes=interval_min, next_run_time=datetime.utcnow())

    def _shutdown(signum, frame):  # noqa: ARG001
        log.info("signal %s — shutting down", signum)
        scheduler.shutdown(wait=False)
        sys.exit(0)

    signal.signal(signal.SIGTERM, _shutdown)
    signal.signal(signal.SIGINT, _shutdown)

    log.info("scheduler started — interval=%d min", interval_min)
    scheduler.start()


if __name__ == "__main__":
    main()
