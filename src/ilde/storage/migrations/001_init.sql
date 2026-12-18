-- PostgreSQL reference schema for ILDE.
-- The SQLAlchemy models in src/ilde/storage/tables.py are the source of truth
-- and create the same tables on startup. This file documents the schema for
-- DBAs and for frozen production deployments.
-- PostgreSQL 15+.

CREATE TABLE IF NOT EXISTS origins (
    id VARCHAR(64) PRIMARY KEY,
    domain VARCHAR(255) NOT NULL UNIQUE,
    registered_domain VARCHAR(255) NOT NULL DEFAULT '',
    scheme VARCHAR(8) NOT NULL DEFAULT 'https',
    tld VARCHAR(32) NOT NULL DEFAULT '',
    market VARCHAR(8),
    country_code VARCHAR(8),
    discovered_via VARCHAR(64) NOT NULL DEFAULT 'manual',
    discovered_from TEXT,
    priority DOUBLE PRECISION NOT NULL DEFAULT 0.5,
    metadata JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_origins_registered_domain ON origins (registered_domain);

CREATE TABLE IF NOT EXISTS instances (
    id VARCHAR(64) PRIMARY KEY,
    origin_id VARCHAR(64) NOT NULL REFERENCES origins(id) ON DELETE CASCADE,
    base_url TEXT NOT NULL,
    kind VARCHAR(32) NOT NULL DEFAULT 'other',
    platform VARCHAR(64) NOT NULL DEFAULT 'unknown',
    technologies JSONB NOT NULL DEFAULT '[]'::jsonb,
    title TEXT NOT NULL DEFAULT '',
    language VARCHAR(16),
    market VARCHAR(8),
    priority DOUBLE PRECISION NOT NULL DEFAULT 0.5,
    metadata JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_instances_origin_id ON instances (origin_id);

CREATE TABLE IF NOT EXISTS branches (
    id VARCHAR(64) PRIMARY KEY,
    instance_id VARCHAR(64) NOT NULL REFERENCES instances(id) ON DELETE CASCADE,
    kind VARCHAR(48) NOT NULL DEFAULT 'web_page',
    url TEXT NOT NULL,
    discovered_via VARCHAR(64) NOT NULL DEFAULT 'inspection',
    active BOOLEAN NOT NULL DEFAULT TRUE,
    priority DOUBLE PRECISION NOT NULL DEFAULT 0.5,
    metadata JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL,
    CONSTRAINT uq_branch_identity UNIQUE (instance_id, kind, url)
);

CREATE TABLE IF NOT EXISTS endpoints (
    id VARCHAR(64) PRIMARY KEY,
    branch_id VARCHAR(64) NOT NULL REFERENCES branches(id) ON DELETE CASCADE,
    connector VARCHAR(64) NOT NULL,
    url TEXT NOT NULL,
    method VARCHAR(8) NOT NULL DEFAULT 'GET',
    params JSONB NOT NULL DEFAULT '{}'::jsonb,
    cursor JSONB NOT NULL DEFAULT '{}'::jsonb,
    active BOOLEAN NOT NULL DEFAULT TRUE,
    priority DOUBLE PRECISION NOT NULL DEFAULT 0.5,
    revisit_seconds INTEGER NOT NULL DEFAULT 900,
    failure_count INTEGER NOT NULL DEFAULT 0,
    last_checked_at TIMESTAMPTZ,
    last_success_at TIMESTAMPTZ,
    next_fetch_at TIMESTAMPTZ,
    metadata JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL,
    CONSTRAINT uq_endpoint_identity UNIQUE (branch_id, connector, url)
);
CREATE INDEX IF NOT EXISTS ix_endpoints_due ON endpoints (active, next_fetch_at, priority);

CREATE TABLE IF NOT EXISTS captures (
    id VARCHAR(64) PRIMARY KEY,
    event_id VARCHAR(64) NOT NULL UNIQUE,
    endpoint_id VARCHAR(64) NOT NULL,
    origin_id VARCHAR(64) NOT NULL DEFAULT '',
    instance_id VARCHAR(64) NOT NULL DEFAULT '',
    branch_id VARCHAR(64) NOT NULL DEFAULT '',
    connector VARCHAR(64) NOT NULL DEFAULT '',
    source_url TEXT NOT NULL DEFAULT '',
    external_id VARCHAR(255) NOT NULL DEFAULT '',
    author JSONB NOT NULL DEFAULT '{}'::jsonb,
    title TEXT NOT NULL DEFAULT '',
    text TEXT NOT NULL DEFAULT '',
    published_at TIMESTAMPTZ,
    captured_at TIMESTAMPTZ,
    language VARCHAR(16),
    idempotency_key VARCHAR(128) NOT NULL UNIQUE,
    raw JSONB NOT NULL DEFAULT '{}'::jsonb,
    metadata JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL
);

CREATE TABLE IF NOT EXISTS documents (
    id VARCHAR(64) PRIMARY KEY,
    capture_id VARCHAR(64) NOT NULL UNIQUE,
    event_id VARCHAR(64) NOT NULL,
    source_url TEXT NOT NULL,
    title TEXT NOT NULL DEFAULT '',
    text TEXT NOT NULL DEFAULT '',
    author JSONB NOT NULL DEFAULT '{}'::jsonb,
    published_at TIMESTAMPTZ,
    captured_at TIMESTAMPTZ,
    language VARCHAR(16),
    structured JSONB NOT NULL DEFAULT '{}'::jsonb,
    attachments JSONB NOT NULL DEFAULT '[]'::jsonb,
    extractor VARCHAR(64) NOT NULL DEFAULT 'builtin',
    extractor_chain JSONB NOT NULL DEFAULT '[]'::jsonb,
    content_hash VARCHAR(64) NOT NULL DEFAULT '',
    metadata JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL
);

CREATE TABLE IF NOT EXISTS signals (
    id VARCHAR(64) PRIMARY KEY,
    event_id VARCHAR(64) NOT NULL,
    language VARCHAR(16),
    keywords JSONB NOT NULL DEFAULT '[]'::jsonb,
    service_scores JSONB NOT NULL DEFAULT '{}'::jsonb,
    prescreen_pass BOOLEAN NOT NULL DEFAULT FALSE,
    prescreen_score DOUBLE PRECISION NOT NULL DEFAULT 0,
    negated BOOLEAN NOT NULL DEFAULT FALSE,
    embedding_score DOUBLE PRECISION,
    rerank_score DOUBLE PRECISION,
    llm_verdict JSONB,
    tier_reached VARCHAR(32) NOT NULL DEFAULT 'none',
    tier_trace JSONB NOT NULL DEFAULT '[]'::jsonb,
    status VARCHAR(32) NOT NULL DEFAULT 'rejected',
    created_at TIMESTAMPTZ NOT NULL
);

CREATE TABLE IF NOT EXISTS opportunities (
    id VARCHAR(64) PRIMARY KEY,
    capture_id VARCHAR(64) NOT NULL,
    origin_id VARCHAR(64) NOT NULL,
    owner_name VARCHAR(255),
    business_name VARCHAR(255),
    business_type VARCHAR(128),
    country_code VARCHAR(8),
    language VARCHAR(16),
    need_summary TEXT NOT NULL DEFAULT '',
    service_id VARCHAR(48) NOT NULL,
    evidence_quote TEXT NOT NULL DEFAULT '',
    source_url TEXT NOT NULL DEFAULT '',
    published_at TIMESTAMPTZ,
    discovered_at TIMESTAMPTZ,
    relation_evidence TEXT NOT NULL DEFAULT '',
    contacts JSONB NOT NULL DEFAULT '[]'::jsonb,
    quality_score DOUBLE PRECISION NOT NULL DEFAULT 0,
    confidence DOUBLE PRECISION NOT NULL DEFAULT 0,
    reasons JSONB NOT NULL DEFAULT '[]'::jsonb,
    gaps JSONB NOT NULL DEFAULT '[]'::jsonb,
    status VARCHAR(32) NOT NULL DEFAULT 'needs_review',
    metadata JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_opportunities_status ON opportunities (status);
CREATE INDEX IF NOT EXISTS ix_opportunities_service ON opportunities (service_id);

CREATE TABLE IF NOT EXISTS source_yield (
    origin_id VARCHAR(64) NOT NULL,
    branch_id VARCHAR(64) NOT NULL DEFAULT '',
    pages_fetched INTEGER NOT NULL DEFAULT 0,
    signals_count INTEGER NOT NULL DEFAULT 0,
    unique_leads INTEGER NOT NULL DEFAULT 0,
    qualified_leads INTEGER NOT NULL DEFAULT 0,
    valid_contacts INTEGER NOT NULL DEFAULT 0,
    last_signal_at TIMESTAMPTZ,
    updated_at TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (origin_id, branch_id)
);

CREATE TABLE IF NOT EXISTS crawl_queue (
    id VARCHAR(64) PRIMARY KEY,
    url TEXT NOT NULL UNIQUE,
    origin_id VARCHAR(64) NOT NULL DEFAULT '',
    branch_id VARCHAR(64) NOT NULL DEFAULT '',
    endpoint_id VARCHAR(64) NOT NULL DEFAULT '',
    kind VARCHAR(32) NOT NULL DEFAULT 'web_page',
    priority DOUBLE PRECISION NOT NULL DEFAULT 0.5,
    status VARCHAR(16) NOT NULL DEFAULT 'queued',
    attempts INTEGER NOT NULL DEFAULT 0,
    lease_until TIMESTAMPTZ,
    next_run_at TIMESTAMPTZ NOT NULL,
    created_at TIMESTAMPTZ NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_queue_status_due ON crawl_queue (status, next_run_at, priority);

CREATE TABLE IF NOT EXISTS runs (
    id VARCHAR(64) PRIMARY KEY,
    kind VARCHAR(32) NOT NULL,
    status VARCHAR(16) NOT NULL DEFAULT 'running',
    started_at TIMESTAMPTZ NOT NULL,
    finished_at TIMESTAMPTZ,
    stats JSONB NOT NULL DEFAULT '{}'::jsonb
);
