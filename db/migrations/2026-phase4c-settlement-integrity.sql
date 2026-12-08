-- =============================================================================
-- 2026-phase4c-settlement-integrity.sql
-- EkDant School Management Backend — Phase 4C: Settlement Cross-Employee FK Guard
-- -----------------------------------------------------------------------------
-- Prerequisite:
--   `db/migrations/2026-phase4-payroll-schema-foundation.sql` must be applied.
--
-- Purpose:
--   Add composite unique constraints `(id, teacher_id)` on `salary_history` and
--   `teacher_salary_ledger` and composite foreign keys on
--   `salary_history_settlements` so cross-employee settlement references are
--   rejected at the database constraint layer in addition to service validation.
--
-- Safety:
--   - Strictly additive and idempotent (`BEGIN` / `COMMIT`, safe to re-run).
--   - Validates before committing that zero cross-employee rows exist.
-- =============================================================================
\set ON_ERROR_STOP on
\set QUIET off

BEGIN;

\echo '=== [1/2] Add composite unique constraints on salary_history and teacher_salary_ledger ==='
DO $$ BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conrelid = 'salary_history'::regclass
          AND conname = 'uq_salary_history_id_teacher'
    ) THEN
        ALTER TABLE salary_history
            ADD CONSTRAINT uq_salary_history_id_teacher UNIQUE (id, teacher_id);
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conrelid = 'teacher_salary_ledger'::regclass
          AND conname = 'uq_teacher_salary_ledger_id_teacher'
    ) THEN
        ALTER TABLE teacher_salary_ledger
            ADD CONSTRAINT uq_teacher_salary_ledger_id_teacher UNIQUE (id, teacher_id);
    END IF;
END $$;

\echo '=== [2/2] Add composite FKs on salary_history_settlements preventing cross-employee links ==='
DO $$ BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conrelid = 'salary_history_settlements'::regclass
          AND conname = 'fk_salary_settlement_history_teacher'
    ) THEN
        ALTER TABLE salary_history_settlements
            ADD CONSTRAINT fk_salary_settlement_history_teacher
            FOREIGN KEY (salary_history_id, teacher_id)
            REFERENCES salary_history (id, teacher_id)
            ON DELETE CASCADE NOT VALID;
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conrelid = 'salary_history_settlements'::regclass
          AND conname = 'fk_salary_settlement_ledger_teacher'
    ) THEN
        ALTER TABLE salary_history_settlements
            ADD CONSTRAINT fk_salary_settlement_ledger_teacher
            FOREIGN KEY (ledger_entry_id, teacher_id)
            REFERENCES teacher_salary_ledger (id, teacher_id)
            ON DELETE CASCADE NOT VALID;
    END IF;
END $$;

ALTER TABLE salary_history_settlements
    VALIDATE CONSTRAINT fk_salary_settlement_history_teacher;
ALTER TABLE salary_history_settlements
    VALIDATE CONSTRAINT fk_salary_settlement_ledger_teacher;

COMMIT;
