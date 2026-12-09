-- =============================================================================
-- 2026-phase4c1-ledger-ownership-fk.sql
-- EkDant School Management Backend — Phase 4C.1: Direct Ledger-to-History FK
-- -----------------------------------------------------------------------------
-- Prerequisite:
--   `db/migrations/2026-phase4c-settlement-integrity.sql` (or creates
--   `uq_salary_history_id_teacher` idempotently if not yet present).
--
-- Purpose:
--   Enforce same-employee ownership on `teacher_salary_ledger.salary_history_id`
--   at the PostgreSQL foreign key level using a composite FK:
--     (salary_history_id, teacher_id) REFERENCES salary_history (id, teacher_id)
--     ON DELETE SET NULL (salary_history_id)
--
--   - Nullable `salary_history_id` continues working via SQL `MATCH SIMPLE`.
--   - Deleting a referenced `salary_history` row clears ONLY `salary_history_id`
--     without touching `teacher_id`.
--   - Cross-employee direct `salary_history_id` references fail with FK violation.
-- =============================================================================
\set ON_ERROR_STOP on
\set QUIET off

BEGIN;

\echo '=== [1/2] Ensure salary_history composite unique key (id, teacher_id) ==='
DO $$ BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conrelid = 'salary_history'::regclass
          AND conname = 'uq_salary_history_id_teacher'
    ) THEN
        ALTER TABLE salary_history
            ADD CONSTRAINT uq_salary_history_id_teacher UNIQUE (id, teacher_id);
    END IF;
END $$;

\echo '=== [2/2] Add composite FK fk_teacher_salary_ledger_history_teacher ==='
DO $$ BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conrelid = 'teacher_salary_ledger'::regclass
          AND conname = 'fk_teacher_salary_ledger_history_teacher'
    ) THEN
        ALTER TABLE teacher_salary_ledger
            ADD CONSTRAINT fk_teacher_salary_ledger_history_teacher
            FOREIGN KEY (salary_history_id, teacher_id)
            REFERENCES salary_history (id, teacher_id)
            ON DELETE SET NULL (salary_history_id) NOT VALID;
    END IF;
END $$;

ALTER TABLE teacher_salary_ledger
    VALIDATE CONSTRAINT fk_teacher_salary_ledger_history_teacher;

COMMIT;
