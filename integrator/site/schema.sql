-- BUXOUT SPACE "1С интегратор": draft PostgreSQL schema (phase 1 + tables reserved for later phases).
-- DRAFT: table and column names of the existing site (companies, users) are placeholders until the
-- site repository is audited. Do NOT run on production; apply through the site's migration tool.

CREATE TABLE onec_agent (
    id              TEXT PRIMARY KEY,
    name            TEXT NOT NULL,
    token_hash      TEXT NOT NULL,              -- sha256 of the bearer token, never the token
    version         TEXT,
    status          TEXT NOT NULL DEFAULT 'unknown',
    last_seen_at    TIMESTAMPTZ
);

CREATE TABLE onec_infobase (
    id                  BIGSERIAL PRIMARY KEY,
    company_id          BIGINT NOT NULL,        -- FK to the site's existing companies table
    agent_id            TEXT NOT NULL REFERENCES onec_agent (id),
    ib_alias            TEXT NOT NULL,
    stir                CHAR(9) NOT NULL CHECK (stir ~ '^[0-9]{9}$'),
    org_ref_key         UUID,
    config_name         TEXT,
    config_version      TEXT,
    platform_version    TEXT,
    odata_status        TEXT NOT NULL DEFAULT 'unknown',
    last_sync_ok_at     TIMESTAMPTZ,
    last_1c_change_at   TIMESTAMPTZ,
    UNIQUE (agent_id, ib_alias)
);

CREATE TABLE onec_user_access (
    user_id         BIGINT NOT NULL,            -- FK to the site's users table
    company_id      BIGINT NOT NULL,
    role            TEXT NOT NULL CHECK (role IN ('rahbar','bosh_buxgalter','buxgalter','yordamchi')),
    can_payroll     BOOLEAN NOT NULL DEFAULT FALSE,
    can_personal    BOOLEAN NOT NULL DEFAULT FALSE,
    PRIMARY KEY (user_id, company_id)
);

CREATE TABLE onec_sync_job (
    id              BIGSERIAL PRIMARY KEY,
    infobase_id     BIGINT NOT NULL REFERENCES onec_infobase (id),
    mode            TEXT NOT NULL CHECK (mode IN ('initial','delta','manual','scheduled','period')),
    entity          TEXT,
    period_from     DATE,
    period_to       DATE,
    status          TEXT NOT NULL DEFAULT 'queued',
    requested_by    BIGINT,
    started_at      TIMESTAMPTZ,
    finished_at     TIMESTAMPTZ,
    rows_in         INTEGER NOT NULL DEFAULT 0,
    rows_changed    INTEGER NOT NULL DEFAULT 0,
    error           TEXT
);

CREATE TABLE onec_inbox (                       -- raw agent messages, idempotent by key
    idempotency_key TEXT PRIMARY KEY,
    agent_id        TEXT NOT NULL REFERENCES onec_agent (id),
    infobase_id     BIGINT NOT NULL REFERENCES onec_infobase (id),
    received_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    payload         JSONB NOT NULL
);

CREATE TABLE onec_object (
    id              BIGSERIAL PRIMARY KEY,
    company_id      BIGINT NOT NULL,
    infobase_id     BIGINT NOT NULL REFERENCES onec_infobase (id),
    entity          TEXT NOT NULL,
    ref_key         UUID NOT NULL,
    number          TEXT,
    doc_date        TIMESTAMP,
    posted          BOOLEAN,
    deletion_mark   BOOLEAN,
    data_version    TEXT,
    payload         JSONB,
    content_hash    TEXT,
    first_seen_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_seen_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    deleted_at      TIMESTAMPTZ,
    UNIQUE (infobase_id, entity, ref_key)        -- no duplicates from re-syncs
);

CREATE TABLE onec_object_change (
    id              BIGSERIAL PRIMARY KEY,
    company_id      BIGINT NOT NULL,
    object_id       BIGINT NOT NULL REFERENCES onec_object (id),
    change_type     TEXT NOT NULL CHECK (change_type IN
                    ('new','changed','posted','unposted','marked','unmarked','deleted')),
    source          TEXT NOT NULL CHECK (source IN ('site','1c','unknown')),
    data_version    TEXT,
    detected_at     TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE onec_report_snapshot (
    id              BIGSERIAL PRIMARY KEY,
    company_id      BIGINT NOT NULL,
    infobase_id     BIGINT NOT NULL REFERENCES onec_infobase (id),
    kind            TEXT NOT NULL,              -- osv / debts / balances
    period_from     DATE,
    period_to       DATE,
    params          JSONB,
    rows            JSONB NOT NULL,
    totals          JSONB,
    taken_at        TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE onec_audit_log (                   -- append-only, hash chained
    id              BIGSERIAL PRIMARY KEY,
    ts              TIMESTAMPTZ NOT NULL DEFAULT now(),
    company_id      BIGINT,
    actor_type      TEXT NOT NULL CHECK (actor_type IN ('user','agent','ai','system')),
    actor_id        TEXT,
    infobase_id     BIGINT,
    entity          TEXT,
    ref_key         UUID,
    action          TEXT NOT NULL,
    before          JSONB,
    after           JSONB,
    approved_by     BIGINT,
    result          TEXT NOT NULL,
    error           TEXT,
    cost_id         BIGINT,
    prev_hash       TEXT,
    row_hash        TEXT NOT NULL
);

CREATE FUNCTION onec_audit_log_immutable() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'onec_audit_log is append-only';
END $$;
CREATE TRIGGER onec_audit_log_no_update BEFORE UPDATE OR DELETE ON onec_audit_log
    FOR EACH ROW EXECUTE FUNCTION onec_audit_log_immutable();

CREATE TABLE onec_tariff (
    id              BIGSERIAL PRIMARY KEY,
    provider        TEXT NOT NULL,
    model           TEXT NOT NULL,
    unit            TEXT NOT NULL,              -- input_mtok / output_mtok / cache_read_mtok ...
    price_usd       NUMERIC(12,6) NOT NULL,
    valid_from      DATE NOT NULL,
    valid_to        DATE,
    source_url      TEXT NOT NULL
);

CREATE TABLE onec_ai_request (
    id                  BIGSERIAL PRIMARY KEY,
    company_id          BIGINT NOT NULL,
    user_id             BIGINT,
    task                TEXT NOT NULL,
    provider            TEXT NOT NULL,
    model               TEXT NOT NULL,
    input_tokens        INTEGER NOT NULL DEFAULT 0,
    output_tokens       INTEGER NOT NULL DEFAULT 0,
    cache_read_tokens   INTEGER NOT NULL DEFAULT 0,
    cache_write_tokens  INTEGER NOT NULL DEFAULT 0,
    cost_usd            NUMERIC(12,6) NOT NULL,
    is_estimate         BOOLEAN NOT NULL DEFAULT FALSE,
    tariff_valid_from   DATE,
    result_status       TEXT NOT NULL,
    created_at          TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE onec_ai_budget (
    company_id      BIGINT NOT NULL,
    month           DATE NOT NULL,
    limit_usd       NUMERIC(12,2) NOT NULL,
    spent_usd       NUMERIC(12,6) NOT NULL DEFAULT 0,
    notified_50     BOOLEAN NOT NULL DEFAULT FALSE,
    notified_80     BOOLEAN NOT NULL DEFAULT FALSE,
    notified_100    BOOLEAN NOT NULL DEFAULT FALSE,
    PRIMARY KEY (company_id, month)
);

CREATE TABLE onec_cost_entry (
    id              BIGSERIAL PRIMARY KEY,
    company_id      BIGINT,                     -- NULL = shared cost, allocated by rule
    category        TEXT NOT NULL CHECK (category IN
                    ('server','storage','backup','license','power','support','ocr','api')),
    amount          NUMERIC(14,2) NOT NULL,
    currency        CHAR(3) NOT NULL,
    period          DATE NOT NULL,
    allocation_rule TEXT,
    note            TEXT
);

-- Row level security: a user sees only companies assigned in onec_user_access.
-- The application sets: SET LOCAL app.user_id = '<id>';
ALTER TABLE onec_object ENABLE ROW LEVEL SECURITY;
CREATE POLICY onec_object_by_company ON onec_object
    USING (company_id IN (SELECT company_id FROM onec_user_access
                          WHERE user_id = current_setting('app.user_id')::BIGINT));
ALTER TABLE onec_report_snapshot ENABLE ROW LEVEL SECURITY;
CREATE POLICY onec_report_by_company ON onec_report_snapshot
    USING (company_id IN (SELECT company_id FROM onec_user_access
                          WHERE user_id = current_setting('app.user_id')::BIGINT));
ALTER TABLE onec_object_change ENABLE ROW LEVEL SECURITY;
CREATE POLICY onec_change_by_company ON onec_object_change
    USING (company_id IN (SELECT company_id FROM onec_user_access
                          WHERE user_id = current_setting('app.user_id')::BIGINT));
