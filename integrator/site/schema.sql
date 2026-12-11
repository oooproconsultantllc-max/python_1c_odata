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

CREATE TABLE onec_infobase (                   -- one 1C base; may hold several companies
    id                  BIGSERIAL PRIMARY KEY,
    agent_id            TEXT NOT NULL REFERENCES onec_agent (id),
    ib_alias            TEXT NOT NULL,
    role                TEXT NOT NULL DEFAULT 'test' CHECK (role IN ('test','work','archive')),
    config_name         TEXT,
    config_version      TEXT,
    platform_version    TEXT,
    odata_status        TEXT NOT NULL DEFAULT 'unknown',
    base_file_mtime     TIMESTAMPTZ,            -- 1Cv8.1CD mtime: "last opened", not "last document"
    latest_doc_date     TIMESTAMP,              -- newest document date seen by the agent
    last_sync_ok_at     TIMESTAMPTZ,
    last_full_scan_at   TIMESTAMPTZ,            -- deletions are trusted only after a full scan
    last_1c_change_at   TIMESTAMPTZ,
    UNIQUE (agent_id, ib_alias)
);

CREATE TABLE onec_infobase_company (            -- several companies can share one base
    infobase_id     BIGINT NOT NULL REFERENCES onec_infobase (id),
    company_id      BIGINT NOT NULL,            -- FK to the site's existing companies table
    stir            CHAR(9) NOT NULL CHECK (stir ~ '^[0-9]{9}$'),
    org_ref_key     UUID,                       -- Catalog_Организации key; NULL only if the base has one company
    PRIMARY KEY (infobase_id, company_id),
    UNIQUE (infobase_id, org_ref_key)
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
    company_id      BIGINT,                     -- NULL = whole base (admin only)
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

-- Row level security on EVERY table that holds company data.
-- The site connects as role onec_app and runs, per request: SET LOCAL app.user_id = '<id>';
-- The agent gateway connects as onec_gateway (writes agent data, never serves users).
-- Rows with company_id NULL (shared costs, whole-base jobs) are visible to admins only.
DO $$ BEGIN
    CREATE ROLE onec_app NOLOGIN;
EXCEPTION WHEN duplicate_object THEN NULL; END $$;
DO $$ BEGIN
    CREATE ROLE onec_gateway NOLOGIN;
EXCEPTION WHEN duplicate_object THEN NULL; END $$;

CREATE TABLE onec_admin (user_id BIGINT PRIMARY KEY);

CREATE FUNCTION onec_current_user() RETURNS BIGINT LANGUAGE sql STABLE AS
$$ SELECT NULLIF(current_setting('app.user_id', true), '')::BIGINT $$;

-- SECURITY DEFINER so the policy can read onec_user_access without recursion; empty when no user is set.
CREATE FUNCTION onec_my_companies() RETURNS SETOF BIGINT LANGUAGE sql STABLE SECURITY DEFINER
SET search_path = pg_catalog, public AS
$$ SELECT company_id FROM public.onec_user_access WHERE user_id = public.onec_current_user() $$;

CREATE FUNCTION onec_is_admin() RETURNS BOOLEAN LANGUAGE sql STABLE SECURITY DEFINER
SET search_path = pg_catalog, public AS
$$ SELECT EXISTS (SELECT 1 FROM public.onec_admin WHERE user_id = public.onec_current_user()) $$;

DO $$
DECLARE t TEXT;
BEGIN
    FOREACH t IN ARRAY ARRAY['onec_object','onec_object_change','onec_report_snapshot','onec_audit_log',
                             'onec_ai_request','onec_ai_budget','onec_cost_entry','onec_sync_job',
                             'onec_infobase_company']
    LOOP
        EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY', t);
        EXECUTE format('ALTER TABLE %I FORCE ROW LEVEL SECURITY', t);
        EXECUTE format('CREATE POLICY %I ON %I FOR SELECT TO onec_app USING '
                       '(company_id IN (SELECT onec_my_companies()) OR onec_is_admin())',
                       t || '_read', t);
        EXECUTE format('CREATE POLICY %I ON %I TO onec_gateway USING (true) WITH CHECK (true)',
                       t || '_gateway', t);
    END LOOP;
END $$;

-- A base is visible when the user has access to at least one of its companies.
ALTER TABLE onec_infobase ENABLE ROW LEVEL SECURITY;
ALTER TABLE onec_infobase FORCE ROW LEVEL SECURITY;
CREATE POLICY onec_infobase_read ON onec_infobase FOR SELECT TO onec_app
    USING (onec_is_admin() OR id IN (SELECT infobase_id FROM onec_infobase_company
                                     WHERE company_id IN (SELECT onec_my_companies())));
CREATE POLICY onec_infobase_gateway ON onec_infobase TO onec_gateway USING (true) WITH CHECK (true);

-- Raw agent messages are never readable by site users.
ALTER TABLE onec_inbox ENABLE ROW LEVEL SECURITY;
ALTER TABLE onec_inbox FORCE ROW LEVEL SECURITY;
CREATE POLICY onec_inbox_gateway ON onec_inbox TO onec_gateway USING (true) WITH CHECK (true);

-- A user sees only their own access rows (admins see all).
ALTER TABLE onec_user_access ENABLE ROW LEVEL SECURITY;
CREATE POLICY onec_user_access_read ON onec_user_access FOR SELECT TO onec_app
    USING (user_id = onec_current_user() OR onec_is_admin());

-- Site users write audit entries (append-only trigger still applies) and AI request rows
-- only for their own companies.
CREATE POLICY onec_audit_log_write ON onec_audit_log FOR INSERT TO onec_app
    WITH CHECK (company_id IN (SELECT onec_my_companies()));
CREATE POLICY onec_ai_request_write ON onec_ai_request FOR INSERT TO onec_app
    WITH CHECK (company_id IN (SELECT onec_my_companies()) AND user_id = onec_current_user());

GRANT USAGE ON SCHEMA public TO onec_app, onec_gateway;
GRANT SELECT ON ALL TABLES IN SCHEMA public TO onec_app;
GRANT INSERT ON onec_audit_log, onec_ai_request TO onec_app;
GRANT SELECT, INSERT, UPDATE ON ALL TABLES IN SCHEMA public TO onec_gateway;
GRANT USAGE ON ALL SEQUENCES IN SCHEMA public TO onec_app, onec_gateway;
