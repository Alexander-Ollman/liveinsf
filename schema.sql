-- liveinsf Postgres schema. Idempotent: safe to run on every boot.

CREATE TABLE IF NOT EXISTS listings (
    id              BIGSERIAL PRIMARY KEY,
    title           TEXT NOT NULL,
    price           TEXT,
    price_cents     INTEGER,
    address         TEXT,
    bedrooms        INTEGER,
    bathrooms       REAL,
    sqft            INTEGER,
    source          TEXT NOT NULL,
    url             TEXT,
    link            TEXT,
    description     TEXT,
    image_url       TEXT,
    neighborhood    TEXT,
    unit            TEXT,
    duplicate_key   TEXT UNIQUE,
    status          TEXT DEFAULT 'active',
    post_date       TEXT,
    listing_age     TEXT,
    source_urls     TEXT,
    similar_addresses TEXT,
    first_seen      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    added_date      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    last_updated    TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_listings_source       ON listings (source);
CREATE INDEX IF NOT EXISTS idx_listings_status       ON listings (status);
CREATE INDEX IF NOT EXISTS idx_listings_first_seen   ON listings (first_seen DESC);
CREATE INDEX IF NOT EXISTS idx_listings_price_cents  ON listings (price_cents);

CREATE TABLE IF NOT EXISTS recently_removed (
    id              BIGSERIAL PRIMARY KEY,
    original_id     BIGINT,
    title           TEXT NOT NULL,
    price           TEXT,
    address         TEXT,
    source          TEXT,
    url             TEXT,
    link            TEXT,
    neighborhood    TEXT,
    image_url       TEXT,
    post_date       TEXT,
    listing_age     TEXT,
    removal_date    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    reason          TEXT
);

CREATE INDEX IF NOT EXISTS idx_removed_date ON recently_removed (removal_date DESC);

CREATE TABLE IF NOT EXISTS users (
    id              BIGSERIAL PRIMARY KEY,
    google_sub      TEXT UNIQUE NOT NULL,
    email           TEXT NOT NULL,
    name            TEXT,
    picture_url     TEXT,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    last_seen_at    TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_users_email ON users (email);

CREATE TABLE IF NOT EXISTS user_filters (
    id              BIGSERIAL PRIMARY KEY,
    user_id         BIGINT NOT NULL REFERENCES users (id) ON DELETE CASCADE,
    name            TEXT NOT NULL,
    max_price       INTEGER,
    min_bedrooms    INTEGER,
    min_bathrooms   REAL,
    min_sqft        INTEGER,
    sources         TEXT[] NOT NULL DEFAULT ARRAY['Craigslist','Apartments.com','Redfin','Zillow']::TEXT[],
    neighborhood    TEXT,
    is_default      BOOLEAN NOT NULL DEFAULT FALSE,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_filters_user ON user_filters (user_id);

CREATE TABLE IF NOT EXISTS saved_listings (
    user_id         BIGINT NOT NULL REFERENCES users (id) ON DELETE CASCADE,
    listing_id      BIGINT NOT NULL REFERENCES listings (id) ON DELETE CASCADE,
    status          TEXT NOT NULL DEFAULT 'saved',  -- saved | contacted | toured | rejected
    note            TEXT,
    saved_at        TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (user_id, listing_id)
);

CREATE INDEX IF NOT EXISTS idx_saved_user_status ON saved_listings (user_id, status);

CREATE TABLE IF NOT EXISTS hidden_listings (
    user_id         BIGINT NOT NULL REFERENCES users (id) ON DELETE CASCADE,
    listing_id      BIGINT NOT NULL REFERENCES listings (id) ON DELETE CASCADE,
    hidden_at       TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (user_id, listing_id)
);

CREATE TABLE IF NOT EXISTS scrape_runs (
    id              BIGSERIAL PRIMARY KEY,
    source          TEXT NOT NULL,
    started_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    finished_at     TIMESTAMPTZ,
    new_count       INTEGER NOT NULL DEFAULT 0,
    updated_count   INTEGER NOT NULL DEFAULT 0,
    error           TEXT
);

CREATE INDEX IF NOT EXISTS idx_runs_source_finished ON scrape_runs (source, finished_at DESC);
