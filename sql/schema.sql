-- ============================================================
-- SCHEMA COMPLETO — AGENTE INMOBILIARIO
-- Ejecutar en Supabase SQL Editor
-- ============================================================

-- Extensión para UUIDs
CREATE EXTENSION IF NOT EXISTS "pgcrypto";

-- ============================================================
-- listings — estado actual de cada anuncio
-- ============================================================
CREATE TABLE listings (
    id                  UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    external_id         TEXT NOT NULL,
    source              TEXT NOT NULL,           -- 'idealista' | 'fotocasa'
    url                 TEXT NOT NULL,
    title               TEXT,
    description         TEXT,

    -- Ubicación
    municipality        TEXT NOT NULL,           -- 'majadahonda' | 'pozuelo' | 'las_rozas'
    district            TEXT,
    neighborhood        TEXT,
    address             TEXT,
    latitude            NUMERIC(10,7),
    longitude           NUMERIC(10,7),

    -- Inmueble
    property_type       TEXT,                    -- 'apartment' | 'house' | 'penthouse' | 'duplex'
    bedrooms            INTEGER,
    bathrooms           INTEGER,
    size_m2             NUMERIC(8,2),
    plot_size_m2        NUMERIC(8,2),
    floor               TEXT,
    has_elevator        BOOLEAN,
    has_garage          BOOLEAN,
    has_storage         BOOLEAN,
    has_terrace         BOOLEAN,
    condition           TEXT,                    -- 'new' | 'good' | 'needs_renovation'
    construction_year   INTEGER,

    -- Precio
    price               NUMERIC(12,2) NOT NULL,
    price_per_m2        NUMERIC(8,2),

    -- Estado
    status              TEXT NOT NULL DEFAULT 'active', -- 'active' | 'sold' | 'removed'
    first_seen_at       TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    last_seen_at        TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    last_checked_at     TIMESTAMPTZ NOT NULL DEFAULT NOW(),

    -- Dedup
    content_hash        TEXT,

    UNIQUE (external_id, source)
);

CREATE INDEX idx_listings_municipality  ON listings(municipality);
CREATE INDEX idx_listings_price         ON listings(price);
CREATE INDEX idx_listings_status        ON listings(status);
CREATE INDEX idx_listings_first_seen    ON listings(first_seen_at DESC);
CREATE INDEX idx_listings_content_hash  ON listings(content_hash);

-- ============================================================
-- listing_history — snapshot de cada vez que vemos el anuncio
-- ============================================================
CREATE TABLE listing_history (
    id          UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    listing_id  UUID NOT NULL REFERENCES listings(id) ON DELETE CASCADE,
    snapshot_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    price       NUMERIC(12,2) NOT NULL,
    price_per_m2 NUMERIC(8,2),
    status      TEXT,
    raw_data    JSONB
);

CREATE INDEX idx_lh_listing_id  ON listing_history(listing_id);
CREATE INDEX idx_lh_snapshot_at ON listing_history(snapshot_at DESC);

-- ============================================================
-- price_changes — cambios de precio explícitos
-- ============================================================
CREATE TABLE price_changes (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    listing_id      UUID NOT NULL REFERENCES listings(id) ON DELETE CASCADE,
    changed_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    price_before    NUMERIC(12,2) NOT NULL,
    price_after     NUMERIC(12,2) NOT NULL,
    change_amount   NUMERIC(12,2) GENERATED ALWAYS AS (price_after - price_before) STORED,
    change_pct      NUMERIC(6,2) GENERATED ALWAYS AS (
                        ROUND(((price_after - price_before) / price_before) * 100, 2)
                    ) STORED,
    direction       TEXT GENERATED ALWAYS AS (
                        CASE WHEN price_after < price_before THEN 'down' ELSE 'up' END
                    ) STORED
);

CREATE INDEX idx_pc_listing_id ON price_changes(listing_id);
CREATE INDEX idx_pc_changed_at ON price_changes(changed_at DESC);
CREATE INDEX idx_pc_direction  ON price_changes(direction);

-- ============================================================
-- market_data — precios medios por zona y periodo
-- ============================================================
CREATE TABLE market_data (
    id                      UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    municipality            TEXT NOT NULL,
    district                TEXT,
    property_type           TEXT,
    period_start            DATE NOT NULL,
    period_end              DATE NOT NULL,
    source                  TEXT NOT NULL,       -- 'mitma' | 'ine' | 'manual'
    avg_price_per_m2        NUMERIC(8,2),
    median_price_per_m2     NUMERIC(8,2),
    avg_total_price         NUMERIC(12,2),
    sample_size             INTEGER,
    price_yoy_change_pct    NUMERIC(6,2),
    raw_data                JSONB,
    fetched_at              TIMESTAMPTZ NOT NULL DEFAULT NOW(),

    UNIQUE (municipality, district, property_type, period_start, source)
);

CREATE INDEX idx_md_municipality ON market_data(municipality);
CREATE INDEX idx_md_period       ON market_data(period_start DESC);

-- ============================================================
-- news_context — noticias relevantes por zona
-- ============================================================
CREATE TABLE news_context (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    municipality    TEXT,                        -- NULL = macro/nacional
    topic           TEXT,                        -- 'urbanismo' | 'infraestructuras' | 'mercado' | 'tipos'
    title           TEXT NOT NULL,
    summary         TEXT,
    url             TEXT UNIQUE,
    published_at    TIMESTAMPTZ,
    source          TEXT,
    sentiment       TEXT,                        -- 'positive' | 'negative' | 'neutral'
    relevance_score NUMERIC(4,2),               -- 0.0 - 1.0
    fetched_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX idx_nc_municipality ON news_context(municipality);
CREATE INDEX idx_nc_published    ON news_context(published_at DESC);
CREATE INDEX idx_nc_relevance    ON news_context(relevance_score DESC);

-- ============================================================
-- interest_rates — euribor e hipotecas
-- ============================================================
CREATE TABLE interest_rates (
    id                  UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    date                DATE NOT NULL UNIQUE,
    euribor_12m         NUMERIC(6,4),
    ecb_rate            NUMERIC(6,4),
    avg_mortgage_rate   NUMERIC(6,4),
    source              TEXT,
    fetched_at          TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX idx_ir_date ON interest_rates(date DESC);

-- ============================================================
-- user_actions — acciones del usuario desde Telegram
-- ============================================================
CREATE TABLE user_actions (
    id                  UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    listing_id          UUID NOT NULL REFERENCES listings(id),
    action              TEXT NOT NULL,           -- 'interested' | 'discarded' | 'remind_later' | 'contacted'
    performed_at        TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    notes               TEXT,
    telegram_message_id TEXT,
    remind_at           TIMESTAMPTZ              -- para remind_later
);

CREATE INDEX idx_ua_listing_id   ON user_actions(listing_id);
CREATE INDEX idx_ua_action       ON user_actions(action);
CREATE INDEX idx_ua_remind_at    ON user_actions(remind_at) WHERE remind_at IS NOT NULL;

-- ============================================================
-- alerts — registro de alertas enviadas
-- ============================================================
CREATE TABLE alerts (
    id                  UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    listing_id          UUID NOT NULL REFERENCES listings(id),
    alert_type          TEXT NOT NULL,           -- 'new_listing' | 'price_drop' | 'price_increase' | 'relisted' | 'remind'
    sent_at             TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    telegram_message_id TEXT,
    telegram_chat_id    TEXT,
    delivered           BOOLEAN NOT NULL DEFAULT FALSE
);

CREATE INDEX idx_alerts_listing_id ON alerts(listing_id);
CREATE INDEX idx_alerts_sent_at    ON alerts(sent_at DESC);

-- ============================================================
-- analysis_outputs — resultado completo del análisis
-- ============================================================
CREATE TABLE analysis_outputs (
    id                      UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    listing_id              UUID NOT NULL REFERENCES listings(id),
    analyzed_at             TIMESTAMPTZ NOT NULL DEFAULT NOW(),

    -- Scoring
    score                   NUMERIC(5,2),
    score_label             TEXT,                -- 'opportunity' | 'interesting' | 'fair' | 'expensive'
    score_breakdown         JSONB,

    -- Mercado
    market_avg_price_m2     NUMERIC(8,2),
    market_sample_size      INTEGER,
    price_vs_market_pct     NUMERIC(6,2),
    comparables             JSONB,

    -- Macro
    euribor_at_analysis     NUMERIC(6,4),
    mortgage_monthly_est    NUMERIC(8,2),

    -- OpenAI
    openai_model            TEXT,
    prompt_version          TEXT,
    short_summary           TEXT,
    full_analysis           TEXT,
    telegram_text           TEXT,
    opportunity_reasons     TEXT[],
    risk_reasons            TEXT[],

    -- Costes
    openai_tokens_used      INTEGER,
    openai_cost_usd         NUMERIC(8,6),

    -- Reanalisis
    context_version         TEXT,
    is_stale                BOOLEAN NOT NULL DEFAULT FALSE
);

CREATE INDEX idx_ao_listing_id  ON analysis_outputs(listing_id);
CREATE INDEX idx_ao_analyzed_at ON analysis_outputs(analyzed_at DESC);
CREATE INDEX idx_ao_score       ON analysis_outputs(score DESC);
CREATE INDEX idx_ao_is_stale    ON analysis_outputs(is_stale) WHERE is_stale = TRUE;

-- ============================================================
-- system_metrics — métricas operativas diarias
-- ============================================================
CREATE TABLE system_metrics (
    id                      UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    date                    DATE NOT NULL UNIQUE,
    listings_ingested       INTEGER DEFAULT 0,
    listings_new            INTEGER DEFAULT 0,
    price_changes_detected  INTEGER DEFAULT 0,
    alerts_sent             INTEGER DEFAULT 0,
    analyses_run            INTEGER DEFAULT 0,
    openai_tokens_total     INTEGER DEFAULT 0,
    openai_cost_usd_total   NUMERIC(8,6) DEFAULT 0,
    errors                  INTEGER DEFAULT 0,
    updated_at              TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
