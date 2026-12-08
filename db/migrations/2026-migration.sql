-- =============================================================================
-- 2026-migration.sql — EkDant school backend: schema-parity + integrity migration
-- -----------------------------------------------------------------------------
-- Target : existing production PostgreSQL (created from an older db/schema.sql)
--          that has NEVER seen the new constraints/indexes below.
--          Prod Postgres is the DOCKERIZED container `ekdant-postgres`
--          (postgres:17-bookworm) on the same VM as the app containers;
--          DB `generic_school_db`, role `generic_admin`.
-- Purpose: converge an existing prod DB to EXACT parity with the CURRENT
--          canonical db/schema.sql (constraint names, values, FK decisions,
--          index catalog are copied VERBATIM from that file).
--
-- Run    : docker exec -i ekdant-postgres psql -U generic_admin \
--             -d generic_school_db -v ON_ERROR_STOP=1 -f - \
--             < db/migrations/2026-migration.sql
--          (psql `-f -` reads the whole script from stdin; `docker exec -i`
--          forwards the host stdin into the container — same command CI runs.)
--
--          Host alternative for psql/libpq clients:
--          psql "postgresql://generic_admin@localhost:5432/generic_school_db" \
--             -v ON_ERROR_STOP=1 -f db/migrations/2026-migration.sql
--          NOTE: localhost:5432 IS the dockerized container `ekdant-postgres`.
--          The app's asyncpg URL (postgresql+asyncpg://...) is NOT valid here.
--
-- Idempotent : safe to re-run (every DDL is guarded with IF NOT EXISTS /
--              DO $$ blocks / DROP IF EXISTS).  On a fresh schema.sql DB every
--              statement is a no-op (NOTICE + skip).
--
-- Transaction rules:
--   1) Steps 1-6 run inside ONE BEGIN/COMMIT (rollback-safe DDL).
--   2) ALL CREATE INDEX CONCURRENTLY statements (step 7) live OUTSIDE the
--      transaction block — see the loud comment before step 7.
-- =============================================================================
\set ON_ERROR_STOP on
\set QUIET off

\echo '=== [1/7] Dedupe holidays (only if Phase 5A+ uniqueness model is NOT active) ==='
BEGIN;

DO $$
DECLARE
    removed BIGINT;
    has_phase5a_uq BOOLEAN;
BEGIN
    SELECT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conrelid = 'holidays'::regclass
          AND conname = 'uq_holiday_session_title_dates_target'
    ) INTO has_phase5a_uq;

    IF has_phase5a_uq THEN
        RAISE NOTICE 'uq_holiday_session_title_dates_target exists (Phase 5A+ active); skipping legacy holiday deduplication.';
    ELSE
        DELETE FROM holidays a
        USING holidays b
        WHERE a.id > b.id
          AND a.academic_session_id = b.academic_session_id
          AND a.title = b.title
          AND a.start_date = b.start_date;
        GET DIAGNOSTICS removed = ROW_COUNT;
        IF removed > 0 THEN
            RAISE NOTICE 'Deduplicated holidays: % duplicate rows removed (kept lowest id per session+title+start_date).', removed;
        ELSE
            RAISE NOTICE 'No duplicate holidays found; dedupe skipped.';
        END IF;
    END IF;
END $$;

\echo '=== [2/7] holidays UNIQUE constraint (legacy uq_holiday_session_title_date only pre-Phase 5A) ==='
DO $$
BEGIN
    IF EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conrelid = 'holidays'::regclass
          AND conname = 'uq_holiday_session_title_dates_target'
    ) THEN
        RAISE NOTICE 'uq_holiday_session_title_dates_target enforces Phase 5A+ uniqueness; skipping legacy uq_holiday_session_title_date.';
    ELSIF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conrelid = 'holidays'::regclass
          AND conname = 'uq_holiday_session_title_date'
    ) THEN
        ALTER TABLE holidays
            ADD CONSTRAINT uq_holiday_session_title_date
            UNIQUE (academic_session_id, title, start_date);
    ELSE
        RAISE NOTICE 'uq_holiday_session_title_date already exists; skipping.';
    END IF;
END $$;

\echo '=== [3/7] fee_receipts FKs -> ON DELETE RESTRICT (schema L341,L342) ==='
-- enrollment_id FK (schema L340) stays ON DELETE CASCADE  -> NOT touched.
-- collected_by_user_id FK (schema L347) stays ON DELETE SET NULL -> NOT touched.
-- Only fee_status_id and student_id are converted to RESTRICT (schema parity),
-- keeping the exact Postgres auto-names so prod equals a fresh install.

DO $$
BEGIN
    IF EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conrelid = 'fee_receipts'::regclass
          AND conname = 'fee_receipts_fee_status_id_fkey'
          AND confdeltype <> 'r'
    ) THEN
        ALTER TABLE fee_receipts DROP CONSTRAINT fee_receipts_fee_status_id_fkey;
        ALTER TABLE fee_receipts
            ADD CONSTRAINT fee_receipts_fee_status_id_fkey
            FOREIGN KEY (fee_status_id) REFERENCES student_monthly_fee_status (id)
            ON DELETE RESTRICT;
    ELSE
        RAISE NOTICE 'fee_receipts_fee_status_id_fkey already ON DELETE RESTRICT; skipping.';
    END IF;
END $$;

DO $$
BEGIN
    IF EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conrelid = 'fee_receipts'::regclass
          AND conname = 'fee_receipts_student_id_fkey'
          AND confdeltype <> 'r'
    ) THEN
        ALTER TABLE fee_receipts DROP CONSTRAINT fee_receipts_student_id_fkey;
        ALTER TABLE fee_receipts
            ADD CONSTRAINT fee_receipts_student_id_fkey
            FOREIGN KEY (student_id) REFERENCES students (id)
            ON DELETE RESTRICT;
    ELSE
        RAISE NOTICE 'fee_receipts_student_id_fkey already ON DELETE RESTRICT; skipping.';
    END IF;
END $$;

\echo '=== [4/7] fee_receipts.created_at -> TIMESTAMPTZ (schema L349, UTC conversion) ==='
DO $$
BEGIN
    IF EXISTS (
        SELECT 1 FROM information_schema.columns
        WHERE table_schema = 'public'
          AND table_name   = 'fee_receipts'
          AND column_name  = 'created_at'
          AND data_type    = 'timestamp without time zone'
    ) THEN
        -- Interpret the stored wall-clock values as UTC, then convert to timestamptz.
        ALTER TABLE fee_receipts
            ALTER COLUMN created_at TYPE TIMESTAMPTZ
            USING created_at AT TIME ZONE 'UTC';
    ELSE
        RAISE NOTICE 'fee_receipts.created_at is already TIMESTAMPTZ; skipping.';
    END IF;
END $$;

\echo '=== [5/7] Status CHECK constraints (NOT VALID -> VALIDATE, no long locks) ==='
-- Constraint names and value lists are copied VERBATIM from db/schema.sql.

-- ck_student_applications_status (schema L179-182)
DO $$ BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'ck_student_applications_status') THEN
        ALTER TABLE student_applications
            ADD CONSTRAINT ck_student_applications_status
            CHECK (status IN ('APPLIED','UNDER_REVIEW','ACCEPTED','REJECTED','WAITLISTED','WITHDRAWN','ENROLLED')) NOT VALID;
    END IF;
END $$;
ALTER TABLE student_applications VALIDATE CONSTRAINT ck_student_applications_status;

-- ck_student_academic_enrollments_enrollment_status (schema L190-192)
DO $$ BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'ck_student_academic_enrollments_enrollment_status') THEN
        ALTER TABLE student_academic_enrollments
            ADD CONSTRAINT ck_student_academic_enrollments_enrollment_status
            CHECK (enrollment_status IN ('ACTIVE','PROMOTED','DETAINED','PASSED_OUT','LEFT','CANCELLED')) NOT VALID;
    END IF;
END $$;
ALTER TABLE student_academic_enrollments VALIDATE CONSTRAINT ck_student_academic_enrollments_enrollment_status;

-- ck_student_attendance_logs_status (schema L212-214)
DO $$ BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'ck_student_attendance_logs_status') THEN
        ALTER TABLE student_attendance_logs
            ADD CONSTRAINT ck_student_attendance_logs_status
            CHECK (status IN ('PRESENT','ABSENT','LATE','EXCUSED')) NOT VALID;
    END IF;
END $$;
ALTER TABLE student_attendance_logs VALIDATE CONSTRAINT ck_student_attendance_logs_status;

-- ck_student_monthly_fee_status_status (schema L319-321)
DO $$ BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'ck_student_monthly_fee_status_status') THEN
        ALTER TABLE student_monthly_fee_status
            ADD CONSTRAINT ck_student_monthly_fee_status_status
            CHECK (status IN ('UNPAID','PARTIAL','PAID')) NOT VALID;
    END IF;
END $$;
ALTER TABLE student_monthly_fee_status VALIDATE CONSTRAINT ck_student_monthly_fee_status_status;

-- ck_fee_ledger_adjustments_adjustment_type (schema L332-334)
DO $$ BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'ck_fee_ledger_adjustments_adjustment_type') THEN
        ALTER TABLE fee_ledger_adjustments
            ADD CONSTRAINT ck_fee_ledger_adjustments_adjustment_type
            CHECK (adjustment_type IN ('CONCESSION','FINE','DISCOUNT')) NOT VALID;
    END IF;
END $$;
ALTER TABLE fee_ledger_adjustments VALIDATE CONSTRAINT ck_fee_ledger_adjustments_adjustment_type;

-- ck_fee_receipts_payment_mode (schema L350-352)
DO $$ BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'ck_fee_receipts_payment_mode') THEN
        ALTER TABLE fee_receipts
            ADD CONSTRAINT ck_fee_receipts_payment_mode
            CHECK (payment_mode IN ('CASH','UPI','CARD','BANK_TRANSFER','CHEQUE')) NOT VALID;
    END IF;
END $$;
ALTER TABLE fee_receipts VALIDATE CONSTRAINT ck_fee_receipts_payment_mode;

-- ck_staff_leaves_status (schema L514-516)
DO $$ BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'ck_staff_leaves_status') THEN
        ALTER TABLE staff_leaves
            ADD CONSTRAINT ck_staff_leaves_status
            CHECK (status IN ('PENDING','APPROVED','REJECTED','CANCELLED')) NOT VALID;
    END IF;
END $$;
ALTER TABLE staff_leaves VALIDATE CONSTRAINT ck_staff_leaves_status;

-- ck_copy_status (schema L468 — library_book_copies). GUARDED: already defined
-- inline in schema.sql, but may be missing on an older prod DB; DO block makes
-- this a safe no-op on fresh/re-run.
DO $$ BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'ck_copy_status') THEN
        ALTER TABLE library_book_copies
            ADD CONSTRAINT ck_copy_status
            CHECK (status IN ('AVAILABLE','ISSUED','MAINTENANCE','LOST')) NOT VALID;
    END IF;
END $$;
ALTER TABLE library_book_copies VALIDATE CONSTRAINT ck_copy_status;

\echo '=== [6/7] Verification inside transaction ==='
-- Migration-relevant constraints (schema-exact names).
SELECT conname, contype
FROM pg_constraint
WHERE connamespace = 'public'::regnamespace
  AND conname IN (
        'uq_holiday_session_title_date',
        'uq_holiday_session_title_dates_target',
        'fee_receipts_enrollment_id_fkey',
        'fee_receipts_fee_status_id_fkey',
        'fee_receipts_student_id_fkey',
        'ck_student_applications_status',
        'ck_student_academic_enrollments_enrollment_status',
        'ck_student_attendance_logs_status',
        'ck_student_monthly_fee_status_status',
        'ck_fee_ledger_adjustments_adjustment_type',
        'ck_fee_receipts_payment_mode',
        'ck_staff_leaves_status',
        'ck_copy_status')
ORDER BY conname;

-- Forever: fee_receipts FK delete actions — enrollment_id CASCADE (untouched),
-- fee_status_id + student_id RESTRICT (converted), collected_by_user_id SET NULL.
SELECT conname, pg_get_constraintdef(oid) AS definition
FROM pg_constraint
WHERE conrelid = 'fee_receipts'::regclass
  AND contype = 'f'
ORDER BY conname;

COMMIT;

-- =============================================================================
-- IMPORTANT — CREATE INDEX CONCURRENTLY MUST STAY OUTSIDE ANY TRANSACTION BLOCK
-- -----------------------------------------------------------------------------
-- CREATE INDEX CONCURRENTLY cannot run inside a transaction block:
--     ERROR: CREATE INDEX CONCURRENTLY cannot run inside a transaction block
-- `psql -f` runs in autocommit mode, so EVERY top-level statement below
-- executes in its OWN implicit single-statement transaction. That is exactly
-- what CONCURRENTLY requires (it manages its own internal transactions).
-- → Do NOT wrap the index section below in a second BEGIN/COMMIT.
-- → If one index statement fails, earlier ones remain committed; a re-run is
--   a no-op for them thanks to IF NOT EXISTS / CONCURRENTLY.
-- =============================================================================

\echo '=== [7/7] Indexes (28 CREATE INDEX CONCURRENTLY IF NOT EXISTS, schema.sql catalog) ==='

CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_users_email ON users (email);
CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_users_phone_number ON users (phone_number);
CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_teachers_employee_code ON teachers (employee_code);
CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_students_admission_number ON students (admission_number);
CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_class_sections_class_id ON class_sections (class_id);
CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_class_subjects_subject_id ON class_subjects (subject_id);
CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_student_academic_enrollments_student_id ON student_academic_enrollments (student_id);
CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_student_parent_links_student_id ON student_parent_links (student_id);
CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_student_attendance_logs_enrollment_id ON student_attendance_logs (enrollment_id);
CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_academic_grades_enrollment_id ON academic_grades (enrollment_id);
CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_student_performance_logs_enrollment_id ON student_performance_logs (enrollment_id);
CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_teacher_class_assignments_teacher_id ON teacher_class_assignments (teacher_id);
CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_teacher_subject_assignments_teacher_id ON teacher_subject_assignments (teacher_id);
CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_teacher_diaries_teacher_id ON teacher_diaries (teacher_id);
CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_student_monthly_fee_status_enrollment_id ON student_monthly_fee_status (enrollment_id);
CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_fee_ledger_adjustments_enrollment_id ON fee_ledger_adjustments (enrollment_id);
CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_fee_receipts_enrollment_id ON fee_receipts (enrollment_id);
CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_fee_receipts_student_id ON fee_receipts (student_id);
CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_teacher_salary_ledger_teacher_id ON teacher_salary_ledger (teacher_id);
CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_salary_history_teacher_id ON salary_history (teacher_id);
CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_holidays_academic_session_id ON holidays (academic_session_id);
CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_gallery_assets_album_id ON gallery_assets (album_id);
CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_transport_alloc_student ON student_transport_allocations (student_id);
CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_transport_alloc_route ON student_transport_allocations (route_id);
CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_library_copies_book ON library_book_copies (book_id);
CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_library_issues_copy ON library_issues (book_copy_id);
CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_timetable_slots_class ON timetable_slots (class_section_id);
CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_staff_leaves_teacher ON staff_leaves (teacher_id);

\echo '=== Final index-parity verification (expect: missing_indexes = 0) ==='
SELECT count(*) AS missing_indexes
FROM (VALUES
    ('ix_users_email'),('ix_users_phone_number'),
    ('ix_teachers_employee_code'),('ix_students_admission_number'),
    ('ix_class_sections_class_id'),('ix_class_subjects_subject_id'),
    ('ix_student_academic_enrollments_student_id'),('ix_student_parent_links_student_id'),
    ('ix_student_attendance_logs_enrollment_id'),('ix_academic_grades_enrollment_id'),
    ('ix_student_performance_logs_enrollment_id'),
    ('ix_teacher_class_assignments_teacher_id'),('ix_teacher_subject_assignments_teacher_id'),
    ('ix_teacher_diaries_teacher_id'),
    ('ix_student_monthly_fee_status_enrollment_id'),('ix_fee_ledger_adjustments_enrollment_id'),
    ('ix_fee_receipts_enrollment_id'),('ix_fee_receipts_student_id'),
    ('ix_teacher_salary_ledger_teacher_id'),('ix_salary_history_teacher_id'),
    ('ix_holidays_academic_session_id'),('ix_gallery_assets_album_id'),
    ('ix_transport_alloc_student'),('ix_transport_alloc_route'),
    ('ix_library_copies_book'),('ix_library_issues_copy'),
    ('ix_timetable_slots_class'),('ix_staff_leaves_teacher')
) AS expected(idx)
LEFT JOIN pg_indexes i ON i.schemaname='public' AND i.indexname = expected.idx
WHERE i.indexname IS NULL;
ALTER TABLE teachers
ADD COLUMN IF NOT EXISTS per_day_leave_deduction NUMERIC(10,2) DEFAULT NULL;
ALTER TABLE students
    ALTER COLUMN last_name DROP NOT NULL,
    ALTER COLUMN father_name DROP NOT NULL,
    ALTER COLUMN mother_name DROP NOT NULL,
    ADD COLUMN IF NOT EXISTS secondary_phone VARCHAR(20),
    ADD COLUMN IF NOT EXISTS email VARCHAR(255);

ALTER TABLE system_notices
    ADD COLUMN IF NOT EXISTS deactivation_date DATE DEFAULT NULL;
    
ALTER TABLE teachers
    ADD COLUMN IF NOT EXISTS leaving_date DATE NULL;

ALTER TABLE users
    ADD COLUMN IF NOT EXISTS profile_photo_url TEXT NULL,
    ADD COLUMN IF NOT EXISTS id_document_url TEXT NULL;

ALTER TABLE teachers
    ADD COLUMN IF NOT EXISTS profile_photo_url TEXT NULL,
    ADD COLUMN IF NOT EXISTS id_document_url TEXT NULL,
    ADD COLUMN IF NOT EXISTS qualification_document_url TEXT NULL;

ALTER TABLE students
    ADD COLUMN IF NOT EXISTS profile_photo_url TEXT NULL,
    ADD COLUMN IF NOT EXISTS id_document_url TEXT NULL,
    ADD COLUMN IF NOT EXISTS birth_certificate_url TEXT NULL;
    
\echo '=== Migration finished. Expect above: missing_indexes = 0 ==='
-- Holiday audience targeting (ALL, STUDENT, TEACHER)
ALTER TABLE holidays
    ADD COLUMN IF NOT EXISTS applicable_to VARCHAR(20) NOT NULL DEFAULT 'ALL';

-- User & document RBAC permissions (ADMIN, SUPER_ADMIN, and custom roles only)
INSERT INTO permissions (permission_code, permission_name, category)
VALUES
    ('user:read', 'View user accounts and user documents', 'USERS'),
    ('user:write', 'Create, update, and delete user accounts and user documents', 'USERS')
ON CONFLICT (permission_code) DO NOTHING;

INSERT INTO role_permissions (role_id, permission_id)
SELECT r.id, p.id
FROM roles r
CROSS JOIN permissions p
WHERE r.role_name IN ('ADMIN', 'SUPER_ADMIN')
  AND p.permission_code IN ('user:read', 'user:write')
ON CONFLICT DO NOTHING;
