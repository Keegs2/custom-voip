-- Read-only: reports which hand-applied migrations (22..66) are present on this database.
-- Run on the East primary: sudo -u postgres psql -d voip -f /opt/revup/scripts/db/check_migrations.sql
-- Init scripts only run on first initdb; every later migration is applied by hand, so check before assuming.
-- 43 is a one-shot data backfill (jitter units) — if MISSING, read its header before running; never re-run it.
WITH c AS (SELECT table_name t, column_name col FROM information_schema.columns WHERE table_schema='public'), chk(m, ok) AS (VALUES
('22_number_routing', to_regclass('public.number_routing') IS NOT NULL),
('23_onnet_cdr_columns', EXISTS(SELECT 1 FROM c WHERE t='cdrs' AND col='on_net')),
('37_payments_ledger', to_regclass('public.ledger_entries') IS NOT NULL),
('38_payments_demo', EXISTS(SELECT 1 FROM c WHERE t='customers' AND col='is_demo')),
('39_users_support_role', EXISTS(SELECT 1 FROM pg_constraint WHERE conname='users_role_check' AND pg_get_constraintdef(oid) LIKE '%support%')),
('40_carrier_trunks', to_regclass('public.carrier_trunks') IS NOT NULL AND EXISTS(SELECT 1 FROM c WHERE t='cdrs' AND col='inbound_carrier')),
('41_did_carrier_source', EXISTS(SELECT 1 FROM c WHERE t='did_inventory' AND col='carrier_trunk_id')),
('42_carrier_priorities', EXISTS(SELECT 1 FROM c WHERE t='carrier_trunks' AND col='priority_east')),
('43_jitter_units_backfill (DO NOT re-run)', CASE WHEN to_regclass('public.data_migrations') IS NULL THEN false ELSE (xpath('/row/n/text()', query_to_xml('SELECT count(*) AS n FROM data_migrations WHERE migration_id=''43_jitter_units_backfill''', false, true, '')))[1]::text::int > 0 END),
('44_sinch_termination', EXISTS(SELECT 1 FROM c WHERE t='carrier_trunks' AND col='traffic_class')),
('45_orig_trunk_passive_health', EXISTS(SELECT 1 FROM c WHERE t='carrier_trunk_health' AND col='health_source')),
('46_sinch_carrier_gateways', CASE WHEN to_regclass('public.carrier_gateways') IS NULL THEN false ELSE (xpath('/row/n/text()', query_to_xml('SELECT count(*) AS n FROM carrier_gateways WHERE gateway_name=''sinch_denver''', false, true, '')))[1]::text::int > 0 END),
('47_cdr_stir_outcome', EXISTS(SELECT 1 FROM c WHERE t='cdrs' AND col='stir_outcome')),
('48_cdr_call_legs', EXISTS(SELECT 1 FROM c WHERE t='cdrs' AND col='leg')),
('49_cdr_call_legs_index_cagg', to_regclass('public.idx_cdrs_call_id') IS NOT NULL),
('50_cdr_quality_accuracy', EXISTS(SELECT 1 FROM c WHERE t='cdrs' AND col='quality_status') AND EXISTS(SELECT 1 FROM pg_proc WHERE proname='cdr_refresh_call_quality')),
('51_cdr_quality_no_media', EXISTS(SELECT 1 FROM pg_proc WHERE proname='cq_leg_status' AND pronargs=5)),
('52_sinch_tf_origination', CASE WHEN to_regclass('public.carrier_trunks') IS NULL THEN false ELSE (xpath('/row/n/text()', query_to_xml('SELECT count(*) AS n FROM carrier_trunks WHERE carrier=''sinch'' AND pop IN (''atlanta-tf-orig'',''denver-tf-orig'')', false, true, '')))[1]::text::int = 2 END),
('53_sinch_redundant_termination', to_regclass('public.carrier_trunks_ingress_ip_key') IS NOT NULL AND to_regclass('public.carrier_trunks_egress_ip_key') IS NOT NULL AND NOT EXISTS(SELECT 1 FROM pg_constraint WHERE conname='carrier_trunks_source_ip_key') AND EXISTS(SELECT 1 FROM c WHERE t='carrier_trunk_health' AND col='trunk_enabled')),
('54_voicemail', to_regclass('public.voicemail_access_log') IS NOT NULL AND EXISTS(SELECT 1 FROM c WHERE t='customers' AND col='voicemail_enabled') AND EXISTS(SELECT 1 FROM pg_constraint WHERE conname='did_inventory_product_type_check' AND pg_get_constraintdef(oid) LIKE '%voicemail%') AND CASE WHEN to_regclass('public.number_routing') IS NULL THEN false ELSE pg_get_viewdef(to_regclass('public.number_routing')) LIKE '%voicemail_boxes%' END),
('55_cdr_refresh_call_quality_fix', EXISTS(SELECT 1 FROM pg_proc p JOIN pg_language l ON l.oid = p.prolang WHERE p.oid = to_regprocedure('cdr_refresh_call_quality(varchar, timestamptz)')::oid AND l.lanname = 'plpgsql' AND p.prosrc LIKE '%cq-refresh-v55%' AND 'timescaledb.enable_dml_decompression=off' = ANY (p.proconfig))),
('56_voicemail_transcription', to_regclass('public.voicemail_transcripts') IS NOT NULL AND EXISTS(SELECT 1 FROM c WHERE t='voicemail_boxes' AND col='transcription_enabled') AND EXISTS(SELECT 1 FROM pg_trigger WHERE tgname='trg_vm_messages_purge_transcript' AND NOT tgisinternal)),
('57_trunk_dids_trunk_index', to_regclass('public.idx_trunk_dids_trunk') IS NOT NULL),
('58_vm_outage_resilience', to_regclass('public.vm_fs_mailbox') IS NOT NULL),
('59_ivr', to_regclass('public.ivr_prompt_audio') IS NOT NULL AND to_regclass('public.ivr_fs_number') IS NOT NULL AND EXISTS(SELECT 1 FROM c WHERE t='customers' AND col='ivr_enabled') AND EXISTS(SELECT 1 FROM pg_constraint WHERE conname='did_inventory_product_type_check' AND pg_get_constraintdef(oid) LIKE '%''ivr''%') AND CASE WHEN to_regclass('public.number_routing') IS NULL THEN false ELSE pg_get_viewdef(to_regclass('public.number_routing')) LIKE '%ivr_numbers%' END AND EXISTS(SELECT 1 FROM pg_proc WHERE proname='rate_cdr' AND prosrc LIKE '%59_ivr.sql%')),
('60_cdr_ivr', EXISTS(SELECT 1 FROM c WHERE t='cdrs' AND col='ivr_exit') AND EXISTS(SELECT 1 FROM c WHERE t='cdrs' AND col='ivr_seconds')),
('61_ivr_assist', to_regclass('public.ivr_assist_jobs') IS NOT NULL AND EXISTS(SELECT 1 FROM c WHERE t='customers' AND col='ivr_assist_enabled') AND to_regclass('public.uq_ivr_assist_jobs_running_flow') IS NOT NULL AND EXISTS(SELECT 1 FROM pg_constraint WHERE conname='ivr_assist_jobs_flow_same_customer_fk')),
('62_verizon_trunks', CASE WHEN to_regclass('public.carrier_trunks') IS NULL THEN false ELSE (xpath('/row/n/text()', query_to_xml('SELECT count(*) AS n FROM carrier_trunks WHERE carrier=''verizon''', false, true, '')))[1]::text::int > 0 END AND CASE WHEN to_regclass('public.carrier_trunk_health') IS NULL THEN false ELSE pg_get_viewdef(to_regclass('public.carrier_trunk_health')) LIKE '%verizon-unmapped-%' END),
('63_admin_redesign', CASE WHEN to_regclass('public.live_trunk_stats') IS NULL OR NOT EXISTS(SELECT 1 FROM pg_roles WHERE rolname='api') THEN false ELSE has_table_privilege('api', 'public.live_trunk_stats', 'DELETE') END AND EXISTS(SELECT 1 FROM pg_constraint WHERE conname='customers_traffic_grade_check' AND pg_get_constraintdef(oid) LIKE '%enterprise%')),
('64_carrier_tier1', EXISTS(SELECT 1 FROM c WHERE t='carrier_trunks' AND col='tier1')),
('65_cdr_premium_fallback', EXISTS(SELECT 1 FROM c WHERE t='cdrs' AND col='term_premium_fallback')),
('66_customer_account_numbers', (SELECT count(*) FROM c WHERE t='customers' AND col IN ('macnum','parent_macnum','salesforce_account_id','connectwise_account_number','connectwise_company_id')) = 5 AND (SELECT count(*) FROM pg_constraint WHERE conrelid = to_regclass('public.customers') AND conname IN ('customers_macnum_check','customers_parent_macnum_check','customers_salesforce_account_id_check','customers_connectwise_account_number_check','customers_connectwise_company_id_check')) = 5)
) SELECT m AS migration, CASE WHEN ok THEN 'applied' ELSE '*** MISSING ***' END AS status FROM chk;
