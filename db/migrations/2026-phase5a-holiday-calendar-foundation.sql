-- =============================================================================
-- 2026-phase5a-holiday-calendar-foundation.sql
-- EkDant School Management Backend — Phase 5A: Role-Based Holiday Calendars
-- -----------------------------------------------------------------------------
-- Purpose:
--   1. Create `holiday_calendars` table (reusable across academic sessions;
--      supports TEACHING, NON_TEACHING, ANY without forcing one default per
--      NON_TEACHING category).
--   2. Add nullable `teachers.holiday_calendar_id` FK (`ON DELETE SET NULL`)
--      preserving existing NULL values (no automatic calendar assignment).
--   3. Add CHECK constraint `ck_holidays_applicable_to` supporting
--      ('ALL','STUDENT','TEACHER','STAFF').
--   4. Safely replace `uq_holiday_session_title_date` with
--      `uq_holiday_session_title_dates_target` on
--      `(academic_session_id, title, start_date, end_date, applicable_to)` only
--      after verifying the replacement constraint exists and is validated.
--   5. Create `holiday_calendar_entries` M:N association table with composite PK
--      `(calendar_id, holiday_id)` so historical holidays & employees survive
--      calendar deletion.
--
-- Safety:
--   - Strictly additive / idempotent (safe to re-run multiple times).
--   - Preserves all existing holiday rows, attendance logs, and teacher rows.
-- =============================================================================
\set ON_ERROR_STOP on
\set QUIET off

BEGIN;

\echo '=== [1/6] Create holiday_calendars table ==='
CREATE TABLE IF NOT EXISTS holiday_calendars (
    id                SERIAL PRIMARY KEY,
    code              VARCHAR(50) NOT NULL UNIQUE,
    name              VARCHAR(120) NOT NULL,
    description       TEXT,
    target_staff_type VARCHAR(20) NOT NULL DEFAULT 'ANY',
    is_active         BOOLEAN NOT NULL DEFAULT TRUE,
    created_at        TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at        TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT ck_holiday_calendars_target_staff_type CHECK (
        target_staff_type IN ('TEACHING','NON_TEACHING','ANY')
    )
);

\echo '=== [2/6] Add nullable holiday_calendar_id FK to teachers (preserve NULLs) ==='
ALTER TABLE teachers
    ADD COLUMN IF NOT EXISTS holiday_calendar_id INTEGER NULL REFERENCES holiday_calendars (id) ON DELETE SET NULL;

\echo '=== [3/6] Add ck_holidays_applicable_to supporting STAFF target ==='
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conrelid = 'holidays'::regclass
          AND conname = 'ck_holidays_applicable_to'
    ) THEN
        ALTER TABLE holidays
            ADD CONSTRAINT ck_holidays_applicable_to
            CHECK (applicable_to IN ('ALL','STUDENT','TEACHER','STAFF')) NOT VALID;
    ELSE
        RAISE NOTICE 'ck_holidays_applicable_to already exists; skipping.';
    END IF;
END $$;

ALTER TABLE holidays VALIDATE CONSTRAINT ck_holidays_applicable_to;

\echo '=== [4/6] Add replacement uniqueness uq_holiday_session_title_dates_target ==='
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conrelid = 'holidays'::regclass
          AND conname = 'uq_holiday_session_title_dates_target'
    ) THEN
        ALTER TABLE holidays
            ADD CONSTRAINT uq_holiday_session_title_dates_target
            UNIQUE (academic_session_id, title, start_date, end_date, applicable_to);
    ELSE
        RAISE NOTICE 'uq_holiday_session_title_dates_target already exists; skipping.';
    END IF;
END $$;

\echo '=== [5/6] Verify replacement constraint before dropping uq_holiday_session_title_date ==='
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conrelid = 'holidays'::regclass
          AND conname = 'uq_holiday_session_title_dates_target'
          AND contype = 'u'
          AND convalidated IS TRUE
    ) THEN
        RAISE EXCEPTION 'Replacement uniqueness constraint uq_holiday_session_title_dates_target is missing or invalid; aborting.';
    END IF;

    IF EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conrelid = 'holidays'::regclass
          AND conname = 'uq_holiday_session_title_date'
    ) THEN
        ALTER TABLE holidays DROP CONSTRAINT uq_holiday_session_title_date;
    ELSE
        RAISE NOTICE 'uq_holiday_session_title_date already removed; skipping.';
    END IF;
END $$;

\echo '=== [6/6] Create holiday_calendar_entries association table ==='
CREATE TABLE IF NOT EXISTS holiday_calendar_entries (
    calendar_id INTEGER NOT NULL REFERENCES holiday_calendars (id) ON DELETE CASCADE,
    holiday_id  INTEGER NOT NULL REFERENCES holidays (id) ON DELETE CASCADE,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (calendar_id, holiday_id)
);

COMMIT;

\echo '=== Create Phase 5A indexes concurrently ==='
CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_holiday_calendars_target_staff_type
    ON holiday_calendars (target_staff_type);
CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_holiday_calendars_is_active
    ON holiday_calendars (is_active);
CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_teachers_holiday_calendar_id
    ON teachers (holiday_calendar_id);
CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_holiday_calendar_entries_holiday_id
    ON holiday_calendar_entries (holiday_id);
