"""liveinsf web app.

Multi-user Flask app: Google OAuth, browse shared scraped listings, save/hide
per user. The scraper itself runs in a separate worker process (see worker.py);
this app is read-mostly for the listings table.
"""
from __future__ import annotations

import os
from datetime import timedelta

from flask import Flask, g, jsonify, redirect, render_template, request, url_for

from auth import bp as auth_bp, init_oauth, load_current_user, login_required
from db import bootstrap_schema, get_cursor, init_pool


def create_app() -> Flask:
    app = Flask(__name__)
    app.config.update(
        SECRET_KEY=os.environ["FLASK_SECRET_KEY"],
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        SESSION_COOKIE_SECURE=os.environ.get("FLASK_COOKIE_SECURE", "0") == "1",
        PERMANENT_SESSION_LIFETIME=timedelta(days=30),
    )

    init_pool()
    bootstrap_schema()
    init_oauth(app)
    app.register_blueprint(auth_bp)

    @app.before_request
    def _load_user():
        load_current_user()

    @app.context_processor
    def _inject_user():
        return {"current_user": getattr(g, "user", None)}

    register_routes(app)
    return app


# --- Listing queries ------------------------------------------------------

# Table-qualified to avoid `status` ambiguity vs saved_listings.status when joined.
LISTING_COLS = ", ".join(
    f"l.{c}" for c in (
        "id title price price_cents address bedrooms bathrooms sqft "
        "source url link image_url neighborhood unit status "
        "post_date listing_age first_seen last_updated"
    ).split()
)

VALID_SORTS = {
    "date": "first_seen",
    "price": "price_cents",
    "bedrooms": "bedrooms",
    "bathrooms": "bathrooms",
    "source": "source",
}


def _query_listings(user_id: int, *, page: int, per_page: int, filters: dict):
    """Return (rows, total_count). Hidden-by-user listings excluded."""
    # Scrapers tag listings with various status strings ("New!", source-specific,
    # etc.). We only want to hide explicitly-removed ones; everything else is
    # browsable. recently_removed has its own table for the "Removed" page.
    where = ["(l.status IS NULL OR l.status NOT IN ('removed', 'deleted'))"]
    params: list = []

    if filters.get("source"):
        where.append("l.source = %s")
        params.append(filters["source"])
    if filters.get("max_price"):
        where.append("l.price_cents IS NOT NULL AND l.price_cents <= %s")
        params.append(int(filters["max_price"]) * 100)
    if filters.get("min_bedrooms"):
        where.append("l.bedrooms >= %s")
        params.append(int(filters["min_bedrooms"]))
    if filters.get("min_bathrooms"):
        where.append("l.bathrooms >= %s")
        params.append(float(filters["min_bathrooms"]))
    if filters.get("neighborhood"):
        where.append("l.neighborhood ILIKE %s")
        params.append(f"%{filters['neighborhood']}%")

    # Hide listings the user has dismissed (unless they opted in).
    if not filters.get("include_hidden"):
        where.append(
            "NOT EXISTS (SELECT 1 FROM hidden_listings h "
            "WHERE h.user_id = %s AND h.listing_id = l.id)"
        )
        params.append(user_id)

    sort_field = VALID_SORTS.get(filters.get("sort_by") or "date", "first_seen")
    sort_dir = "ASC" if filters.get("sort_dir") == "asc" else "DESC"

    sql = f"""
        SELECT {LISTING_COLS},
               CASE WHEN s.user_id IS NULL THEN FALSE ELSE TRUE END AS is_saved,
               s.status AS saved_status
        FROM listings l
        LEFT JOIN saved_listings s
          ON s.user_id = %s AND s.listing_id = l.id
        WHERE {' AND '.join(where)}
        ORDER BY {sort_field} {sort_dir} NULLS LAST
        LIMIT %s OFFSET %s
    """
    count_sql = f"SELECT COUNT(*) FROM listings l WHERE {' AND '.join(where)}"

    offset = (page - 1) * per_page
    with get_cursor() as cur:
        cur.execute(sql, [user_id, *params, per_page, offset])
        rows = [dict(r) for r in cur.fetchall()]
        cur.execute(count_sql, params)
        total = cur.fetchone()[0]
    return rows, total


# --- Routes ---------------------------------------------------------------

def register_routes(app: Flask) -> None:

    @app.route("/healthz")
    def healthz():
        try:
            with get_cursor() as cur:
                cur.execute("SELECT 1")
            return {"ok": True}, 200
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": str(exc)}, 500

    @app.route("/")
    def index():
        if g.user is not None:
            return redirect(url_for("listings_page"))
        return render_template("login.html")

    @app.route("/listings")
    @login_required
    def listings_page():
        return render_template("listings.html")

    @app.route("/saved")
    @login_required
    def saved_page():
        return render_template("saved.html")

    @app.route("/removed")
    @login_required
    def removed_page():
        return render_template("removed.html")

    @app.route("/api/listings")
    @login_required
    def api_listings():
        try:
            page = max(1, int(request.args.get("page", 1)))
            per_page = min(100, max(1, int(request.args.get("per_page", 20))))
        except ValueError:
            return {"error": "page and per_page must be integers"}, 400

        filters = {
            "source": request.args.get("source") or None,
            "max_price": request.args.get("max_price") or None,
            "min_bedrooms": request.args.get("min_bedrooms") or None,
            "min_bathrooms": request.args.get("min_bathrooms") or None,
            "neighborhood": request.args.get("neighborhood") or None,
            "sort_by": request.args.get("sort_by") or None,
            "sort_dir": request.args.get("sort_dir") or None,
            "include_hidden": request.args.get("include_hidden") == "1",
        }
        rows, total = _query_listings(g.user["id"], page=page, per_page=per_page, filters=filters)
        return jsonify({
            "listings": rows,
            "total": total,
            "page": page,
            "per_page": per_page,
        })

    @app.route("/api/listings/<int:listing_id>/save", methods=["POST"])
    @login_required
    def api_save_listing(listing_id: int):
        body = request.get_json(silent=True) or {}
        status = body.get("status", "saved")
        if status not in ("saved", "contacted", "toured", "rejected"):
            return {"error": "invalid status"}, 400
        with get_cursor(commit=True) as cur:
            cur.execute(
                """
                INSERT INTO saved_listings (user_id, listing_id, status)
                VALUES (%s, %s, %s)
                ON CONFLICT (user_id, listing_id) DO UPDATE
                  SET status = EXCLUDED.status,
                      updated_at = NOW()
                """,
                (g.user["id"], listing_id, status),
            )
        return {"ok": True, "status": status}

    @app.route("/api/listings/<int:listing_id>/save", methods=["DELETE"])
    @login_required
    def api_unsave_listing(listing_id: int):
        with get_cursor(commit=True) as cur:
            cur.execute(
                "DELETE FROM saved_listings WHERE user_id = %s AND listing_id = %s",
                (g.user["id"], listing_id),
            )
        return {"ok": True}

    @app.route("/api/listings/<int:listing_id>/hide", methods=["POST"])
    @login_required
    def api_hide_listing(listing_id: int):
        with get_cursor(commit=True) as cur:
            cur.execute(
                """
                INSERT INTO hidden_listings (user_id, listing_id)
                VALUES (%s, %s)
                ON CONFLICT DO NOTHING
                """,
                (g.user["id"], listing_id),
            )
        return {"ok": True}

    @app.route("/api/listings/<int:listing_id>/hide", methods=["DELETE"])
    @login_required
    def api_unhide_listing(listing_id: int):
        with get_cursor(commit=True) as cur:
            cur.execute(
                "DELETE FROM hidden_listings WHERE user_id = %s AND listing_id = %s",
                (g.user["id"], listing_id),
            )
        return {"ok": True}

    @app.route("/api/saved")
    @login_required
    def api_saved():
        with get_cursor() as cur:
            cur.execute(
                f"""
                SELECT {LISTING_COLS}, s.status AS saved_status, s.note, s.saved_at
                FROM saved_listings s
                JOIN listings l ON l.id = s.listing_id
                WHERE s.user_id = %s
                ORDER BY s.saved_at DESC
                """,
                (g.user["id"],),
            )
            return jsonify({"listings": [dict(r) for r in cur.fetchall()]})

    @app.route("/api/removed")
    @login_required
    def api_removed():
        with get_cursor() as cur:
            cur.execute(
                """
                SELECT id, title, price, address, source, url, link, neighborhood,
                       image_url, post_date, listing_age, removal_date, reason
                FROM recently_removed
                ORDER BY removal_date DESC
                LIMIT 200
                """
            )
            return jsonify({"listings": [dict(r) for r in cur.fetchall()]})

    @app.route("/api/scrape-status")
    @login_required
    def api_scrape_status():
        with get_cursor() as cur:
            cur.execute(
                """
                SELECT DISTINCT ON (source)
                       source, started_at, finished_at, new_count, updated_count, error
                FROM scrape_runs
                ORDER BY source, started_at DESC
                """
            )
            return jsonify({"runs": [dict(r) for r in cur.fetchall()]})


app = create_app()


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("FLASK_RUN_PORT", "5015")))
