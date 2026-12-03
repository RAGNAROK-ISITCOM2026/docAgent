-- Synthetic seed 004: one finished OCR job with its run and journal, one queued job for the
-- worker-claim query, one dead-lettered job. Codes and counters only - the journal carries no
-- message body by construction.
--
-- Spellings follow the chain's FINAL state, which since 0015_state_vocabulary is the contract's:
-- `jobs.state` uses `dead_lettered` and `runs.state` uses `completed`. A run that timed out is
-- `state = 'failed'` carrying `error_code = 'ocr.page_timeout'` - the timeout is preserved as the
-- cause rather than as a state, which is what 0015 moved. `run_events.event_type` is a separate
-- vocabulary that keeps its own `timed_out` and `succeeded` members; those are untouched here.
BEGIN;

SET LOCAL docagent.tenant_id = '00000000-0000-4000-8000-0000000000a1';

INSERT INTO jobs (job_id, tenant_id, job_type, state, document_id, version_no,
                  idempotency_key, created_by_user_id, correlation_id, priority, attempts,
                  max_attempts, timeout_seconds, queued_at, started_at, finished_at,
                  error_code, dead_lettered_at)
VALUES
  ('00000000-0000-4000-8000-00000000e101', '00000000-0000-4000-8000-0000000000a1',
   'ocr', 'succeeded', '00000000-0000-4000-8000-0000000f0a01', 1,
   'seed-ocr-alpha-0001', '00000000-0000-4000-8000-00000000a102',
   '00000000-0000-4000-8000-0000000e1002', 5, 1, 3, 600,
   TIMESTAMPTZ '2026-02-01 09:01:00+00', TIMESTAMPTZ '2026-02-01 09:01:05+00',
   TIMESTAMPTZ '2026-02-01 09:02:10+00', NULL, NULL),
  ('00000000-0000-4000-8000-00000000e102', '00000000-0000-4000-8000-0000000000a1',
   'av_scan', 'queued', '00000000-0000-4000-8000-0000000f0a03', NULL,
   'seed-av-alpha-0001', '00000000-0000-4000-8000-00000000a102',
   '00000000-0000-4000-8000-0000000e1003', 8, 0, 3, 120,
   TIMESTAMPTZ '2026-02-03 10:00:00+00', NULL, NULL, NULL, NULL),
  ('00000000-0000-4000-8000-00000000e103', '00000000-0000-4000-8000-0000000000a1',
   'ocr', 'dead_lettered', '00000000-0000-4000-8000-0000000f0a02', 1,
   'seed-ocr-alpha-0002', '00000000-0000-4000-8000-00000000a102',
   '00000000-0000-4000-8000-0000000e1004', 5, 3, 3, 600,
   TIMESTAMPTZ '2026-02-02 09:01:00+00', TIMESTAMPTZ '2026-02-02 09:01:05+00',
   TIMESTAMPTZ '2026-02-02 09:31:00+00', 'ocr.page_timeout',
   TIMESTAMPTZ '2026-02-02 09:31:00+00');

INSERT INTO runs (tenant_id, run_id, job_id, attempt, state, worker_kind, worker_instance,
                  started_at, finished_at, duration_ms, peak_rss_bytes, cpu_ms,
                  pages_processed, error_code)
VALUES
  ('00000000-0000-4000-8000-0000000000a1', '00000000-0000-4000-8000-00000000e901',
   '00000000-0000-4000-8000-00000000e101', 1, 'completed', 'worker_ocr', 'ocr-1',
   TIMESTAMPTZ '2026-02-01 09:01:05+00', TIMESTAMPTZ '2026-02-01 09:02:10+00',
   65000, 713031680, 58000, 3, NULL),
  ('00000000-0000-4000-8000-0000000000a1', '00000000-0000-4000-8000-00000000e902',
   '00000000-0000-4000-8000-00000000e103', 3, 'failed', 'worker_ocr', 'ocr-1',
   TIMESTAMPTZ '2026-02-02 09:21:00+00', TIMESTAMPTZ '2026-02-02 09:31:00+00',
   600000, 802455552, 580000, 2, 'ocr.page_timeout');

INSERT INTO run_events (tenant_id, run_id, seq, event_type, detail_code, progress_pct,
                        payload_ref, occurred_at)
VALUES
  ('00000000-0000-4000-8000-0000000000a1', '00000000-0000-4000-8000-00000000e901', 0,
   'accepted', NULL, 0, NULL, TIMESTAMPTZ '2026-02-01 09:01:05+00'),
  ('00000000-0000-4000-8000-0000000000a1', '00000000-0000-4000-8000-00000000e901', 1,
   'started', 'ocr.engine.tesseract', 0, NULL, TIMESTAMPTZ '2026-02-01 09:01:06+00'),
  ('00000000-0000-4000-8000-0000000000a1', '00000000-0000-4000-8000-00000000e901', 2,
   'progress', 'ocr.page.done', 33, NULL, TIMESTAMPTZ '2026-02-01 09:01:30+00'),
  ('00000000-0000-4000-8000-0000000000a1', '00000000-0000-4000-8000-00000000e901', 3,
   'progress', 'ocr.page.done', 66, NULL, TIMESTAMPTZ '2026-02-01 09:01:55+00'),
  ('00000000-0000-4000-8000-0000000000a1', '00000000-0000-4000-8000-00000000e901', 4,
   'succeeded', 'ocr.ir.written', 100, 'alpha/ir/contrat-fictif-001/v1.json',
   TIMESTAMPTZ '2026-02-01 09:02:10+00'),
  ('00000000-0000-4000-8000-0000000000a1', '00000000-0000-4000-8000-00000000e902', 0,
   'started', 'ocr.engine.tesseract', 0, NULL, TIMESTAMPTZ '2026-02-02 09:21:00+00'),
  ('00000000-0000-4000-8000-0000000000a1', '00000000-0000-4000-8000-00000000e902', 1,
   'timed_out', 'ocr.page_timeout', 25, NULL, TIMESTAMPTZ '2026-02-02 09:31:00+00');

COMMIT;
