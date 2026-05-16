"""Google OAuth via Authlib + login_required decorator.

Exposes an `auth` Flask blueprint with /login, /auth/google/callback, /logout.
On callback, upserts a row into `users` keyed on the Google `sub` claim and
stores the local user id in the session.
"""
from __future__ import annotations

import os
from functools import wraps

from authlib.integrations.flask_client import OAuth
from flask import Blueprint, current_app, g, redirect, request, session, url_for

from db import get_cursor

bp = Blueprint("auth", __name__)
oauth = OAuth()


def init_oauth(app) -> None:
    """Register the Google provider against the given Flask app."""
    oauth.init_app(app)
    oauth.register(
        name="google",
        client_id=os.environ["GOOGLE_CLIENT_ID"],
        client_secret=os.environ["GOOGLE_CLIENT_SECRET"],
        server_metadata_url="https://accounts.google.com/.well-known/openid-configuration",
        client_kwargs={"scope": "openid email profile"},
    )


def _upsert_user(google_sub: str, email: str, name: str | None, picture: str | None) -> int:
    """Insert or update a user, returning the local id."""
    with get_cursor(commit=True) as cur:
        cur.execute(
            """
            INSERT INTO users (google_sub, email, name, picture_url)
            VALUES (%s, %s, %s, %s)
            ON CONFLICT (google_sub) DO UPDATE
              SET email = EXCLUDED.email,
                  name = EXCLUDED.name,
                  picture_url = EXCLUDED.picture_url,
                  last_seen_at = NOW()
            RETURNING id
            """,
            (google_sub, email, name, picture),
        )
        return cur.fetchone()[0]


@bp.route("/login")
def login():
    """Kick off the Google OAuth flow.

    `next` query param is preserved through state so we can redirect back to
    the originally-requested URL after callback.
    """
    next_url = request.args.get("next") or "/"
    session["oauth_next"] = next_url
    redirect_uri = url_for("auth.callback", _external=True)
    base = os.environ.get("OAUTH_REDIRECT_BASE_URL")
    if base:
        # Pin scheme/host for environments behind a reverse proxy where
        # url_for picks up the wrong scheme.
        from urllib.parse import urlparse, urlunparse
        parsed = urlparse(redirect_uri)
        base_parsed = urlparse(base)
        redirect_uri = urlunparse((
            base_parsed.scheme,
            base_parsed.netloc,
            parsed.path,
            parsed.params,
            parsed.query,
            parsed.fragment,
        ))
    return oauth.google.authorize_redirect(redirect_uri)


@bp.route("/auth/google/callback")
def callback():
    token = oauth.google.authorize_access_token()
    userinfo = token.get("userinfo") or oauth.google.parse_id_token(token, None)
    if not userinfo or not userinfo.get("sub"):
        current_app.logger.warning("OAuth callback missing userinfo")
        return redirect(url_for("auth.login"))
    user_id = _upsert_user(
        google_sub=userinfo["sub"],
        email=userinfo.get("email", ""),
        name=userinfo.get("name"),
        picture=userinfo.get("picture"),
    )
    session["user_id"] = user_id
    session.permanent = True
    next_url = session.pop("oauth_next", "/")
    return redirect(next_url)


@bp.route("/logout")
def logout():
    session.clear()
    return redirect("/")


@bp.route("/dev-login")
def dev_login():
    """Bypass Google OAuth for local testing.

    Only active when DEV_LOGIN_AS_EMAIL is set in the environment. Upserts a
    synthetic user keyed on the email and signs the session in as them.
    """
    email = os.environ.get("DEV_LOGIN_AS_EMAIL")
    if not email:
        return "dev login disabled", 404
    user_id = _upsert_user(
        google_sub=f"dev:{email}",
        email=email,
        name=email.split("@")[0],
        picture=None,
    )
    session["user_id"] = user_id
    session.permanent = True
    return redirect("/listings")


def current_user_id() -> int | None:
    return session.get("user_id")


def load_current_user():
    """Populate g.user with the row for the logged-in user (or None)."""
    uid = current_user_id()
    if uid is None:
        g.user = None
        return
    with get_cursor() as cur:
        cur.execute("SELECT id, email, name, picture_url FROM users WHERE id = %s", (uid,))
        row = cur.fetchone()
        g.user = dict(row) if row else None


def login_required(view):
    @wraps(view)
    def wrapper(*args, **kwargs):
        if current_user_id() is None:
            return redirect(url_for("auth.login", next=request.path))
        return view(*args, **kwargs)
    return wrapper
