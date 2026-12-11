-- Isolation test: run on an EMPTY scratch database after schema.sql. Never on production.
-- psql -v ON_ERROR_STOP=1 -f schema.sql -f tests/rls_test.sql
INSERT INTO onec_agent VALUES ('pc1','PC','x',NULL,'ok',NULL);
INSERT INTO onec_infobase (agent_id, ib_alias, role) VALUES ('pc1','shared','test'), ('pc1','other','test');
INSERT INTO onec_infobase_company VALUES
  (1, 10, '309601954', '00000000-0000-0000-0000-00000000000a'),
  (1, 20, '300000002', '00000000-0000-0000-0000-00000000000b'),
  (2, 30, '300000003', NULL);
INSERT INTO onec_user_access VALUES (100, 10, 'buxgalter', false, false), (200, 30, 'buxgalter', false, false);
INSERT INTO onec_admin VALUES (900);
INSERT INTO onec_object (company_id, infobase_id, entity, ref_key) VALUES
  (10, 1, 'Document_X', gen_random_uuid()), (20, 1, 'Document_X', gen_random_uuid()),
  (30, 2, 'Document_X', gen_random_uuid());
INSERT INTO onec_object_change (company_id, object_id, change_type, source)
  VALUES (10,1,'new','1c'),(20,2,'new','1c'),(30,3,'new','1c');
INSERT INTO onec_report_snapshot (company_id, infobase_id, kind, rows) VALUES (10,1,'osv','[]'),(20,1,'osv','[]');
INSERT INTO onec_ai_request (company_id, task, provider, model, cost_usd, result_status)
  VALUES (10,'t','a','m',0,'ok'),(20,'t','a','m',0,'ok');
INSERT INTO onec_ai_budget (company_id, month, limit_usd) VALUES (10,'2026-12-01',5),(20,'2026-12-01',5);
INSERT INTO onec_cost_entry (company_id, category, amount, currency, period)
  VALUES (10,'api',1,'USD','2026-12-01'),(NULL,'server',9,'USD','2026-12-01');
INSERT INTO onec_sync_job (infobase_id, company_id, mode) VALUES (1,10,'manual'),(1,NULL,'initial');
INSERT INTO onec_audit_log (company_id, actor_type, action, result, row_hash)
  VALUES (10,'agent','sync','ok','h1'),(20,'agent','sync','ok','h2');
INSERT INTO onec_inbox VALUES ('k1','pc1',1,now(),'{}');

CREATE FUNCTION pg_temp.expect(label TEXT, got BIGINT, want BIGINT) RETURNS void LANGUAGE plpgsql AS $$
BEGIN
  IF got <> want THEN RAISE EXCEPTION 'FAIL %: got %, want %', label, got, want; END IF;
  RAISE NOTICE 'ok  %', label;
END $$;

-- user 100 has company 10 only (base 1 is shared with company 20)
BEGIN; SET LOCAL ROLE onec_app; SET LOCAL app.user_id = '100';
SELECT pg_temp.expect('u100 objects',        (SELECT count(*) FROM onec_object), 1);
SELECT pg_temp.expect('u100 changes',        (SELECT count(*) FROM onec_object_change), 1);
SELECT pg_temp.expect('u100 reports',        (SELECT count(*) FROM onec_report_snapshot), 1);
SELECT pg_temp.expect('u100 ai requests',    (SELECT count(*) FROM onec_ai_request), 1);
SELECT pg_temp.expect('u100 ai budget',      (SELECT count(*) FROM onec_ai_budget), 1);
SELECT pg_temp.expect('u100 costs',          (SELECT count(*) FROM onec_cost_entry), 1);
SELECT pg_temp.expect('u100 sync jobs',      (SELECT count(*) FROM onec_sync_job), 1);
SELECT pg_temp.expect('u100 audit',          (SELECT count(*) FROM onec_audit_log), 1);
SELECT pg_temp.expect('u100 inbox',          (SELECT count(*) FROM onec_inbox), 0);
SELECT pg_temp.expect('u100 bases',          (SELECT count(*) FROM onec_infobase), 1);
SELECT pg_temp.expect('u100 base companies', (SELECT count(*) FROM onec_infobase_company), 1);
SELECT pg_temp.expect('u100 access rows',    (SELECT count(*) FROM onec_user_access), 1);
COMMIT;

-- user 100 cannot write an audit row for another company
BEGIN; SET LOCAL ROLE onec_app; SET LOCAL app.user_id = '100';
DO $$ BEGIN
  INSERT INTO onec_audit_log (company_id, actor_type, action, result, row_hash) VALUES (20,'user','x','ok','h');
  RAISE EXCEPTION 'FAIL foreign audit insert allowed';
EXCEPTION WHEN insufficient_privilege THEN RAISE NOTICE 'ok  u100 foreign audit insert refused';
END $$;
COMMIT;

-- no user set: sees nothing
BEGIN; SET LOCAL ROLE onec_app;
SELECT pg_temp.expect('anon objects', (SELECT count(*) FROM onec_object), 0);
SELECT pg_temp.expect('anon bases',   (SELECT count(*) FROM onec_infobase), 0);
COMMIT;

-- admin sees all, including shared rows
BEGIN; SET LOCAL ROLE onec_app; SET LOCAL app.user_id = '900';
SELECT pg_temp.expect('admin objects', (SELECT count(*) FROM onec_object), 3);
SELECT pg_temp.expect('admin costs',   (SELECT count(*) FROM onec_cost_entry), 2);
COMMIT;

-- site users cannot update synced data
BEGIN; SET LOCAL ROLE onec_app; SET LOCAL app.user_id = '900';
DO $$ BEGIN
  UPDATE onec_object SET posted = true;
  RAISE EXCEPTION 'FAIL update allowed';
EXCEPTION WHEN insufficient_privilege THEN RAISE NOTICE 'ok  site user update refused';
END $$;
COMMIT;
