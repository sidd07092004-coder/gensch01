-- =============================================================================
-- 2026-phase4b-leave-pay-classification-backfill.sql
-- EkDant School Management Backend — Phase 4B: Leave Pay Classification Backfill
-- -----------------------------------------------------------------------------
-- Prerequisite:
--   `db/migrations/2026-phase4-payroll-schema-foundation.sql` must be applied
--   first (adds `is_paid`, `reviewed_by_user_id`, `reviewed_at`,
--   `cancelled_by_user_id`, `cancelled_at` to `staff_leaves`).
--
-- Policy (normalized via UPPER(TRIM(leave_type))):
--   CASUAL -> TRUE
--   SICK   -> TRUE
--   ANNUAL -> TRUE
--   EARNED -> TRUE
--   UNPAID -> FALSE
--
-- Safety:
--   - Idempotent and transaction-wrapped (`BEGIN` / `COMMIT`).
--   - Only updates unreviewed legacy rows (`reviewed_by_user_id IS NULL AND
--     reviewed_at IS NULL`) so later approver `is_paid` overrides are preserved.
--   - Never modifies statuses, dates, reasons, IDs, `leave_type` text,
--     `reviewed_*`, `cancelled_*`, `salary_history`, or `teacher_salary_ledger`.
--   - Never silently reclassifies unknown `leave_type` rows; prints before/after
--     counts and lists unknown `leave_type` rows for explicit operator review.
-- =============================================================================
\set ON_ERROR_STOP on
\set QUIET off

BEGIN;

\echo '=== [1/4] Pre-backfill staff_leaves classification counts ==='
SELECT
    UPPER(TRIM(leave_type)) AS normalized_leave_type,
    CASE
        WHEN UPPER(TRIM(leave_type)) IN ('CASUAL', 'SICK', 'ANNUAL', 'EARNED', 'UNPAID') THEN 'KNOWN'
        ELSE 'UNKNOWN'
    END AS type_classification,
    COUNT(*) AS total_rows,
    COUNT(*) FILTER (WHERE is_paid IS TRUE) AS paid_rows,
    COUNT(*) FILTER (WHERE is_paid IS FALSE) AS unpaid_rows
FROM staff_leaves
GROUP BY 1, 2
ORDER BY 2, 1;

\echo '=== [2/4] Backfill known UNPAID leaves -> is_paid = FALSE (unreviewed rows only) ==='
UPDATE staff_leaves
SET is_paid = FALSE
WHERE UPPER(TRIM(leave_type)) = 'UNPAID'
  AND reviewed_by_user_id IS NULL
  AND reviewed_at IS NULL
  AND is_paid IS DISTINCT FROM FALSE;

\echo '=== [3/4] Backfill known paid leaves (CASUAL/SICK/ANNUAL/EARNED) -> is_paid = TRUE ==='
UPDATE staff_leaves
SET is_paid = TRUE
WHERE UPPER(TRIM(leave_type)) IN ('CASUAL', 'SICK', 'ANNUAL', 'EARNED')
  AND reviewed_by_user_id IS NULL
  AND reviewed_at IS NULL
  AND is_paid IS DISTINCT FROM TRUE;

\echo '=== [4/4] Post-backfill staff_leaves classification counts & unknown type review ==='
SELECT
    UPPER(TRIM(leave_type)) AS normalized_leave_type,
    CASE
        WHEN UPPER(TRIM(leave_type)) IN ('CASUAL', 'SICK', 'ANNUAL', 'EARNED', 'UNPAID') THEN 'KNOWN'
        ELSE 'UNKNOWN'
    END AS type_classification,
    COUNT(*) AS total_rows,
    COUNT(*) FILTER (WHERE is_paid IS TRUE) AS paid_rows,
    COUNT(*) FILTER (WHERE is_paid IS FALSE) AS unpaid_rows
FROM staff_leaves
GROUP BY 1, 2
ORDER BY 2, 1;

SELECT
    id,
    teacher_id,
    leave_type,
    status,
    start_date,
    end_date,
    is_paid
FROM staff_leaves
WHERE UPPER(TRIM(leave_type)) NOT IN ('CASUAL', 'SICK', 'ANNUAL', 'EARNED', 'UNPAID')
ORDER BY id;

COMMIT;
