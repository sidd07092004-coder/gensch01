-- =============================================================================
-- 2026-phase1-staff-foundation.sql
-- EkDant School Management Backend — Phase 1: Common Staff Registry Foundation
-- -----------------------------------------------------------------------------
-- Purpose:
--   Reuse the existing `teachers` table as the common employee/staff registry
--   without creating a separate Staff table or altering existing primary/foreign
--   keys. Additive and idempotent (safe to re-run).
--
-- Changes applied to `teachers`:
--   1. Add `staff_type` (VARCHAR(20), NOT NULL, DEFAULT 'TEACHING')
--   2. Add `designation` (VARCHAR(100), NULL)
--   3. Relax `last_name` and `date_of_birth` to nullable (DROP NOT NULL)
--   4. Add CHECK constraint `ck_teachers_staff_type` ('TEACHING', 'NON_TEACHING')
--   5. Create indexes `ix_teachers_staff_type` and `ix_teachers_designation`
--
-- Safety:
--   - Preserves all existing `teachers` rows (automatically assigned 'TEACHING').
--   - Preserves all 10 child FK relationships (attendance, payroll, salary,
--     leaves, library issues, timetable, diaries, class/subject assignments,
--     performance logs).
--   - No rows are deleted or converted automatically from `admins`/`students`.
-- =============================================================================
\set ON_ERROR_STOP on
\set QUIET off

\echo '=== [1/5] Add staff_type and designation columns to teachers ==='
BEGIN;

ALTER TABLE teachers
    ADD COLUMN IF NOT EXISTS staff_type VARCHAR(20) NOT NULL DEFAULT 'TEACHING',
    ADD COLUMN IF NOT EXISTS designation VARCHAR(100) NULL;

\echo '=== [2/5] Ensure any pre-existing null staff_type rows default to TEACHING ==='
UPDATE teachers
SET staff_type = 'TEACHING'
WHERE staff_type IS NULL;

\echo '=== [3/5] Relax last_name and date_of_birth nullability on teachers ==='
DO $$
BEGIN
    IF EXISTS (
        SELECT 1 FROM information_schema.columns
        WHERE table_schema = 'public'
          AND table_name   = 'teachers'
          AND column_name  = 'last_name'
          AND is_nullable  = 'NO'
    ) THEN
        ALTER TABLE teachers ALTER COLUMN last_name DROP NOT NULL;
    ELSE
        RAISE NOTICE 'teachers.last_name is already nullable; skipping.';
    END IF;

    IF EXISTS (
        SELECT 1 FROM information_schema.columns
        WHERE table_schema = 'public'
          AND table_name   = 'teachers'
          AND column_name  = 'date_of_birth'
          AND is_nullable  = 'NO'
    ) THEN
        ALTER TABLE teachers ALTER COLUMN date_of_birth DROP NOT NULL;
    ELSE
        RAISE NOTICE 'teachers.date_of_birth is already nullable; skipping.';
    END IF;
END $$;

\echo '=== [4/5] Add ck_teachers_staff_type CHECK constraint (NOT VALID -> VALIDATE) ==='
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conrelid = 'teachers'::regclass
          AND conname = 'ck_teachers_staff_type'
    ) THEN
        ALTER TABLE teachers
            ADD CONSTRAINT ck_teachers_staff_type
            CHECK (staff_type IN ('TEACHING', 'NON_TEACHING')) NOT VALID;
    ELSE
        RAISE NOTICE 'ck_teachers_staff_type already exists; skipping.';
    END IF;
END $$;

ALTER TABLE teachers VALIDATE CONSTRAINT ck_teachers_staff_type;

-- Verify columns and constraint inside transaction
SELECT column_name, data_type, is_nullable, column_default
FROM information_schema.columns
WHERE table_schema = 'public'
  AND table_name   = 'teachers'
  AND column_name IN ('staff_type', 'designation', 'last_name', 'date_of_birth')
ORDER BY column_name;

SELECT conname, pg_get_constraintdef(oid) AS definition
FROM pg_constraint
WHERE conrelid = 'teachers'::regclass
  AND conname = 'ck_teachers_staff_type';

COMMIT;

-- =============================================================================
-- Indexes MUST run outside BEGIN/COMMIT because CONCURRENTLY is disallowed
-- inside a transaction block.
-- =============================================================================
\echo '=== [5/5] Create Phase 1 staff indexes concurrently ==='
CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_teachers_staff_type ON teachers (staff_type);
CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_teachers_designation ON teachers (designation);

SELECT count(*) AS missing_phase1_indexes
FROM (VALUES ('ix_teachers_staff_type'), ('ix_teachers_designation')) AS expected(idx)
LEFT JOIN pg_indexes i ON i.schemaname = 'public' AND i.indexname = expected.idx
WHERE i.indexname IS NULL;

\echo '=== Phase 1 staff foundation migration completed ==='
