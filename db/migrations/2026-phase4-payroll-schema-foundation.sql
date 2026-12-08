-- =============================================================================
-- 2026-phase4-payroll-schema-foundation.sql
-- EkDant School Management Backend — Phase 4A: Payroll & Leave Audit Schema Foundation
-- -----------------------------------------------------------------------------
-- Purpose:
--   1. Add paid/unpaid classification and review/cancellation audit fields to `staff_leaves`.
--   2. Add `paid_amount`, `adjusted_amount`, `paid_at`, `created_at`, `PARTIAL` status,
--      and future `'PENDING'` default to `salary_history`.
--   3. Add `source`, `salary_history_id`, `created_by_user_id`, `created_at` to
--      `teacher_salary_ledger`, tagging pre-existing rows `source='LEGACY'`.
--   4. Create normalized `salary_history_settlements` allocation table.
--
-- Safety:
--   - Strictly additive and idempotent (safe to re-run).
--   - Preserves all existing `teachers.unpaid_salary_balance` opening balances.
--   - Preserves all historical `salary_history.gross_salary`, `total_deductions`,
--     `net_salary`, and `payout_status` values without assuming legacy `PROCESSED`
--     rows were actually paid. Never auto-backfills `paid_amount = net_salary`.
--   - Tags pre-existing `teacher_salary_ledger` rows as `source = 'LEGACY'`, not
--     `'MANUAL'`, while setting future default to `'MANUAL'`.
-- =============================================================================
\set ON_ERROR_STOP on
\set QUIET off

BEGIN;

\echo '=== [1/5] Add audit & paid classification fields to staff_leaves ==='
ALTER TABLE staff_leaves
    ADD COLUMN IF NOT EXISTS is_paid BOOLEAN NOT NULL DEFAULT TRUE,
    ADD COLUMN IF NOT EXISTS reviewed_by_user_id UUID NULL REFERENCES users (id) ON DELETE SET NULL,
    ADD COLUMN IF NOT EXISTS reviewed_at TIMESTAMPTZ NULL,
    ADD COLUMN IF NOT EXISTS cancelled_by_user_id UUID NULL REFERENCES users (id) ON DELETE SET NULL,
    ADD COLUMN IF NOT EXISTS cancelled_at TIMESTAMPTZ NULL;

\echo '=== [2/5] Add settlement tracking columns to salary_history ==='
ALTER TABLE salary_history
    ADD COLUMN IF NOT EXISTS paid_amount NUMERIC(12,2) NOT NULL DEFAULT 0.00,
    ADD COLUMN IF NOT EXISTS adjusted_amount NUMERIC(12,2) NOT NULL DEFAULT 0.00,
    ADD COLUMN IF NOT EXISTS paid_at TIMESTAMPTZ NULL,
    ADD COLUMN IF NOT EXISTS created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP;

ALTER TABLE salary_history
    ALTER COLUMN payout_status SET DEFAULT 'PENDING';

DO $$ BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conrelid = 'salary_history'::regclass AND conname = 'ck_salary_history_payout_status'
    ) THEN
        ALTER TABLE salary_history
            ADD CONSTRAINT ck_salary_history_payout_status
            CHECK (payout_status IN ('PENDING', 'PARTIAL', 'PROCESSED')) NOT VALID;
    END IF;
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conrelid = 'salary_history'::regclass AND conname = 'ck_salary_history_paid_amount_ge_0'
    ) THEN
        ALTER TABLE salary_history
            ADD CONSTRAINT ck_salary_history_paid_amount_ge_0
            CHECK (paid_amount >= 0) NOT VALID;
    END IF;
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conrelid = 'salary_history'::regclass AND conname = 'ck_salary_history_adjusted_amount_ge_0'
    ) THEN
        ALTER TABLE salary_history
            ADD CONSTRAINT ck_salary_history_adjusted_amount_ge_0
            CHECK (adjusted_amount >= 0) NOT VALID;
    END IF;
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conrelid = 'salary_history'::regclass AND conname = 'ck_salary_history_settled_le_net'
    ) THEN
        ALTER TABLE salary_history
            ADD CONSTRAINT ck_salary_history_settled_le_net
            CHECK (paid_amount + adjusted_amount <= GREATEST(net_salary, 0)) NOT VALID;
    END IF;
END $$;

ALTER TABLE salary_history VALIDATE CONSTRAINT ck_salary_history_payout_status;
ALTER TABLE salary_history VALIDATE CONSTRAINT ck_salary_history_paid_amount_ge_0;
ALTER TABLE salary_history VALIDATE CONSTRAINT ck_salary_history_adjusted_amount_ge_0;
ALTER TABLE salary_history VALIDATE CONSTRAINT ck_salary_history_settled_le_net;

\echo '=== [3/5] Add source/FK/audit columns to teacher_salary_ledger (tag existing LEGACY) ==='
DO $$ BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM information_schema.columns
        WHERE table_schema = 'public'
          AND table_name = 'teacher_salary_ledger'
          AND column_name = 'source'
    ) THEN
        ALTER TABLE teacher_salary_ledger
            ADD COLUMN source VARCHAR(20) NOT NULL DEFAULT 'LEGACY';
        ALTER TABLE teacher_salary_ledger
            ALTER COLUMN source SET DEFAULT 'MANUAL';
    ELSE
        RAISE NOTICE 'teacher_salary_ledger.source already exists; preserving existing values.';
    END IF;
END $$;

ALTER TABLE teacher_salary_ledger
    ADD COLUMN IF NOT EXISTS salary_history_id BIGINT NULL REFERENCES salary_history (id) ON DELETE SET NULL,
    ADD COLUMN IF NOT EXISTS created_by_user_id UUID NULL REFERENCES users (id) ON DELETE SET NULL,
    ADD COLUMN IF NOT EXISTS created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP;

DO $$ BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conrelid = 'teacher_salary_ledger'::regclass AND conname = 'ck_teacher_salary_ledger_type'
    ) THEN
        ALTER TABLE teacher_salary_ledger
            ADD CONSTRAINT ck_teacher_salary_ledger_type
            CHECK (transaction_type IN ('CREDIT_BASE', 'BONUS', 'DEDUCTION', 'PAYOUT')) NOT VALID;
    END IF;
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conrelid = 'teacher_salary_ledger'::regclass AND conname = 'ck_teacher_salary_ledger_source'
    ) THEN
        ALTER TABLE teacher_salary_ledger
            ADD CONSTRAINT ck_teacher_salary_ledger_source
            CHECK (source IN ('LEGACY', 'AUTO_PAYROLL', 'MANUAL', 'PAYOUT')) NOT VALID;
    END IF;
END $$;

ALTER TABLE teacher_salary_ledger VALIDATE CONSTRAINT ck_teacher_salary_ledger_type;
ALTER TABLE teacher_salary_ledger VALIDATE CONSTRAINT ck_teacher_salary_ledger_source;

\echo '=== [4/5] Create salary_history_settlements table ==='
CREATE TABLE IF NOT EXISTS salary_history_settlements (
    id                BIGSERIAL PRIMARY KEY,
    teacher_id        UUID        NOT NULL REFERENCES teachers (id) ON DELETE CASCADE,
    salary_history_id BIGINT      NOT NULL REFERENCES salary_history (id) ON DELETE CASCADE,
    ledger_entry_id   BIGINT      NOT NULL REFERENCES teacher_salary_ledger (id) ON DELETE CASCADE,
    settlement_type   VARCHAR(20) NOT NULL,
    amount            NUMERIC(12,2) NOT NULL,
    created_at        TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT ck_salary_settlement_type CHECK (
        settlement_type IN ('PAYOUT', 'MANUAL_DEDUCTION')
    ),
    CONSTRAINT ck_salary_settlement_amount_gt_0 CHECK (amount > 0),
    CONSTRAINT uq_salary_settlement_history_ledger UNIQUE (salary_history_id, ledger_entry_id)
);

COMMIT;

\echo '=== [5/5] Create concurrent Phase 4A indexes ==='
CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_staff_leaves_reviewed_by
    ON staff_leaves (reviewed_by_user_id);
CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_teacher_salary_ledger_salary_history_id
    ON teacher_salary_ledger (salary_history_id);
CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_teacher_salary_ledger_source
    ON teacher_salary_ledger (source);
CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_salary_settlements_teacher_id
    ON salary_history_settlements (teacher_id);
CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_salary_settlements_history_id
    ON salary_history_settlements (salary_history_id);
CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_salary_settlements_ledger_id
    ON salary_history_settlements (ledger_entry_id);
