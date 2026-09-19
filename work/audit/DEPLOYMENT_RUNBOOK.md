# DEPLOYMENT RUNBOOK — EkDant / Generic School Management Backend

**Version:** 1.1 · **Date:** 2026-09-19
**Owner:** DevOps Automator
**Applies to:** Production VM + GitLab CI (`main` / `reference` branches)

---

## 0. Scope and What This Runbook Covers

This runbook documents the safe rollout of the **schema-parity + integrity migration** for the
existing production PostgreSQL database, followed by the deployment of the new backend container.

> **Production topology (authoritative facts, from `docker ps` on the prod VM, host user
> `aumble@ekdant-public-school`):** the production database is **Dockerized** — container
> `ekdant-postgres`, image `postgres:17-bookworm`, running on the **same VM** as the app
> containers with `0.0.0.0:5432->5432/tcp` published. There is **no system/separate PostgreSQL
> install** on the VM. Production DB: `generic_school_db`; role: `generic_admin`. Canonical
> access: `docker exec -it ekdant-postgres psql -U generic_admin -d generic_school_db`.

The production database currently lacks the following (all **non-destructive**, additive or
type-safe changes) — these are the changes described by **the migration SQL below**:

1. **Deduplication + UNIQUE constraint** on `holidays (academic_session_id, title, start_date)`
   (today the app happily inserts duplicate holidays — verified by the audit sweep).
2. **`ON DELETE RESTRICT`** on two of the `fee_receipts` FKs (`fee_status_id`, `student_id`);
   `enrollment_id` intentionally stays `ON DELETE CASCADE` (the old `CASCADE` silently deleted
   receipt history when fee records/students were removed).
3. **`TIMESTAMPTZ`** on `fee_receipts.created_at` (currently `TIMESTAMP WITHOUT TIME ZONE`).
4. **CHECK constraints** on status columns, added with `NOT VALID` then `VALIDATE` so they never
   block writes during the scan.
5. **CREATE INDEX** statements that exist in `db/schema.sql` but are **never created by the
   `Base.metadata.create_all` CI path** (`seed_admin.py` only creates the 2 ORM `index=True`
   indexes on `users`). The schema-parity work identified **28 indexes** from the schema.sql
   catalog that are missing on this production DB; the script below back-fills that full catalog
   so a DB that was created from an older/partial schema converges to full parity.

**Golden rule:** the migration runs **BEFORE** the new app container starts. The new code assumes
the migration SQL below has been applied (schema parity), so DB first, app second.

---

## 1. Pre-flight Checks (do these first, on the VM)

All commands run on the production VM as the host user `aumble@ekdant-public-school`. DB access
goes **through the dockerized `ekdant-postgres` container** — there is no OS-level `postgres`
user or system service on the VM.

**Containers on the VM (from `docker ps`):** `ekdant-postgres` (postgres:17-bookworm,
`0.0.0.0:5432->5432/tcp`), `ekdant-pgadmin` (dpage/pgadmin4, `0.0.0.0:5050->80`), `gitlab-runner`
(has docker-socket access — `DOCKER_HOST: unix:///var/run/docker.sock`), `cloudflare-tunnel`,
`ekdant-backend`, `ekdant-school` (frontend `1001->3000`), `generic-school-management-backend`
(uvicorn, `--network=host`, listens on 8001), `generic-school-management-frontend`
(`0.0.0.0:1002->80/tcp`).

**Access to the production DB:**

```
# Canonical (use this for psql / pg_dump / pg_isready — no password prompt inside the container):
docker exec -it ekdant-postgres psql -U generic_admin -d generic_school_db

# Host alternative for psql/libpq clients (pgAdmin etc.):
psql "postgresql://generic_admin@localhost:5432/generic_school_db"
#   ^ localhost:5432 is the dockerized container, not a system PostgreSQL.
```

**Password:** the DB password is **NOT stored in this repo**. It was set with
`POSTGRES_PASSWORD` when the `ekdant-postgres` container was created and is referenced by the
GitLab CI secret `$REF_DATABASE_URL`. Inside the container the official postgres image trusts
local socket connections, so `docker exec … psql` does not prompt for a password. Host `psql`
will prompt (or use `PGPASSWORD`).

**Gotcha:** the app's `$REF_DATABASE_URL` is an **asyncpg URL** (`postgresql+asyncpg://…`) — that
scheme is fine for the app but **invalid for psql/libpq**. Use the `docker exec` form (canonical)
or the `postgresql://` host URL above when working by hand.

### 1.1 Back up the production DB (MANDATORY — the dedupe step is destructive)

```bash
# 1. Make sure the backup dir exists and has room (backups live ON the VM)
sudo mkdir -p /home/aumble/backups
sudo chown aumble:aumble /home/aumble/backups

# 2. Confirm you have at least ~2× the DB size free
df -h /home/aumble
docker exec ekdant-postgres psql -U generic_admin -d generic_school_db \
  -c "SELECT pg_size_pretty(pg_database_size('generic_school_db')) AS db_size;"

# 3. Full binary backup (custom format — restorable, contains everything)
#    pg_dump writes to stdout, so the redirect lands on the VM filesystem.
docker exec ekdant-postgres pg_dump -U generic_admin -Fc -d generic_school_db \
  > /home/aumble/backups/generic_school_pre_migration_$(date +%Y%m%d_%H%M%S).dump

# 4. Second, plain-SQL backup (grep-able safety copy)
docker exec ekdant-postgres pg_dump -U generic_admin -d generic_school_db \
  > /home/aumble/backups/generic_school_pre_migration_$(date +%Y%m%d_%H%M%S).sql

# 5. Verify both files are non-empty and the dump is readable
ls -lh /home/aumble/backups/generic_school_pre_migration_*
pg_restore --list /home/aumble/backups/generic_school_pre_migration_*.dump | head  # no error = valid
```

**Do not skip this.** Step 1 of the migration `DELETE`s duplicate `holidays` rows — the only step
that cannot be "rolled back" by dropping a constraint. The `pg_dump` is the true rollback for it.

**Volume note (optional extra layer):** the Postgres data itself lives in a docker volume/bind
mount on the VM — inspect it with `docker inspect ekdant-postgres --format '{{ json .Mounts }}'`.
For belt-and-braces you can snapshot that directory with the container stopped
(`docker stop ekdant-postgres && tar czf /home/aumble/backups/ekdant_pgdata.tgz <volume-path> &&
docker start ekdant-postgres`), but the `pg_dump` pair above is the primary, supported backup.

### 1.2 Confirm DB privileges for ALTER / CREATE INDEX

```bash
docker exec -i ekdant-postgres psql -U generic_admin -d generic_school_db <<'SQL'
SELECT current_user, (SELECT rolname FROM pg_roles WHERE oid = current_user::regrole) AS role;
SELECT table_name, has_table_privilege(table_name, 'UPDATE')  AS upd,
                   has_table_privilege(table_name, 'TRUNCATE') AS own
FROM information_schema.tables
WHERE table_schema='public' AND table_name IN ('holidays','fee_receipts');
SQL
```

Requirements:
- `ALTER TABLE ... ADD/DROP CONSTRAINT` and `ALTER COLUMN TYPE` → **table owner** (or superuser).
- `CREATE INDEX` → `CREATE` privilege on the `public` schema (or superuser).
- `generic_admin` is created as the container's superuser (`POSTGRES_USER`) by the official
  postgres image, so **running the migration as that user is sufficient**. Do not run the
  migration with a lesser-privileged role *unless* that role owns the tables.

### 1.3 Check the current schema state (what exists vs. what the migration adds)

```bash
DEXEC="docker exec -i ekdant-postgres psql -U generic_admin -d generic_school_db"

# Current indexes (compare to the expected catalog in Section 2)
$DEXEC -c "SELECT tablename, indexname FROM pg_indexes WHERE schemaname='public' ORDER BY tablename, indexname;"

# Current FKs and their delete action on fee_receipts
$DEXEC -c "SELECT conname, pg_get_constraintdef(oid) FROM pg_constraint WHERE conrelid='fee_receipts'::regclass AND contype='f';"

# Current type of fee_receipts.created_at (expect: timestamp without time zone -> will be changed)
$DEXEC -c "SELECT data_type FROM information_schema.columns WHERE table_name='fee_receipts' AND column_name='created_at';"

# Current constraints on holidays (expect: only ck_holidays_end_ge_start, no UNIQUE)
$DEXEC -c "SELECT conname, contype FROM pg_constraint WHERE conrelid='holidays'::regclass;"

# Any existing duplicate holidays? (must return ZERO rows after the migration)
$DEXEC -c "SELECT academic_session_id, title, start_date, count(*) FROM holidays GROUP BY 1,2,3 HAVING count(*)>1;"
```

> Optional but thorough: `docker exec ekdant-postgres pg_dump -U generic_admin -d generic_school_db
> --schema-only` the DB and diff it against the UPDATED `db/schema.sql` to spot any other drift.
> The targeted queries above are the important ones.

### 1.4 Schedule a maintenance window

- Dedupe + UNIQUE on `holidays` and the FK re-adds take `ACCESS EXCLUSIVE`-class locks briefly.
- `VALIDATE CONSTRAINT` and `CREATE INDEX CONCURRENTLY` do **not** block reads/writes.
- For a small school-management DB (`holidays` is tiny, `fee_receipts` is modest) a **10–15
  minute** window at a quiet time (e.g. overnight) is plenty.
- Decide whether the old container stays up during migration (see Sections 4–5; the additive
  `NOT VALID` CHECKs and `CONCURRENTLY` indexes are safe with the old app running; only the
  `holidays` UNIQUE add has a tiny race — acceptable in the recommended CI flow).

---

## 2. Migration SQL Script

The file **`db/migrations/2026-migration.sql`** is committed to the repo (so CI can run it) and is
pulled onto the VM via `git pull`. The full file is reproduced below — this is the exact content
CI executes. It is:

- **Idempotent** — safe to re-run; everything is guarded (`IF NOT EXISTS` / `DO $$ ... $$` blocks
  / `DROP ... IF EXISTS`).
- **Ordered** — dedupe ➜ UNIQUE ➜ FK delete actions ➜ type change ➜ CHECKs (in one transaction)
  ➜ indexes (outside the transaction, because `CREATE INDEX CONCURRENTLY` cannot run inside a txn
  block).
- **Safe for an existing production DB** — no drops of tables/columns/data (except duplicate
  holiday rows, which are intended).

```sql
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

\echo '=== [1/7] Dedupe holidays (only if duplicates exist; keep lowest id) ==='
BEGIN;

DO $$
DECLARE
    removed BIGINT;
BEGIN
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
END $$;

\echo '=== [2/7] holidays UNIQUE constraint (schema name: uq_holiday_session_title_date) ==='
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_constraint
                   WHERE conname = 'uq_holiday_session_title_date') THEN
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

\echo '=== Migration finished. Expect above: missing_indexes = 0 ==='
```

> **Why `CONCURRENTLY` + `psql -f` works:** `CREATE INDEX CONCURRENTLY` manages its own internal
> transactions and therefore **cannot run inside a transaction block**
> (`ERROR: CREATE INDEX CONCURRENTLY cannot run inside a transaction block`). `psql` runs in
> autocommit mode by default, so when you execute `psql -f file.sql`, **every top-level statement
> outside an explicit `BEGIN`/`COMMIT` runs in its own implicit single-statement transaction**.
> That gives each `CREATE INDEX CONCURRENTLY` its own transaction — exactly what Postgres needs.
> The rule for this file: keep the DDL `BEGIN...COMMIT` block, and keep every
> `CREATE INDEX CONCURRENTLY` **outside** it. Do **not** add a second `BEGIN/COMMIT` around the
> index section. If any single index statement fails, the others already committed remain — which
> is fine, because `IF NOT EXISTS` makes a re-run a no-op for them.
>
> The same semantics hold when the file is piped through `docker exec -i` (psql `-f -` reads from
> stdin): only the explicit `BEGIN`/`COMMIT` in the file creates a transaction block, so the
> index section still runs in autocommit mode.

---

## 3. Applying the Migration on the VM

### 3.1 Copy the script to the VM

```bash
# On the VM, from the repo checkout (or scp from your workstation):
cd /path/to/school-management-backend
git pull origin main                  # ensure db/migrations/2026-migration.sql is present
ls -l db/migrations/2026-migration.sql
```

### 3.2 Run it (single psql invocation inside the container, auto-committed semantics as explained above)

```bash
docker exec -i ekdant-postgres psql -U generic_admin -d generic_school_db \
  -v ON_ERROR_STOP=1 \
  -f - < db/migrations/2026-migration.sql 2>&1 | tee /home/aumble/backups/migration_$(date +%Y%m%d_%H%M%S).log
```

About `-f -`: psql reads the **entire script from stdin** when given `-f -`, and `docker exec -i`
forwards the host stdin into the container — `db/migrations/2026-migration.sql` (present in the
repo checkout) is fed in via `<`. This is exactly the command the CI `db_migrate` job runs.

(Host alternative — same script, via the dockerized container's published port:)
```bash
psql "postgresql://generic_admin@localhost:5432/generic_school_db" \
  -v ON_ERROR_STOP=1 \
  -f db/migrations/2026-migration.sql 2>&1 | tee /home/aumble/backups/migration_$(date +%Y%m%d_%H%M%S).log
```

**Expected output:** stage banners (`=== [1/7] ... ===`), `DELETE n` (n = number of duplicate
holiday rows removed — **0 is fine**, more is expected if duplicates existed), an
`ALTER TABLE`-style completion per constraint/index, zero `ERROR` lines, and the two verification
queries:
- in-transaction constraint listing (12 rows expected),
- `missing_indexes = 0` as the final row.

`NOTICE` lines such as `relation "ix_..." already exists, skipping` are **expected** on re-runs and
are not errors. Any `ERROR` aborts immediately (`ON_ERROR_STOP=1`) and leaves the DDL
transaction rolled back; the indexes created so far are committed, but re-running the file fixes
them (idempotent).

### 3.3 Post-migration verification on the DB

```bash
DEXEC="docker exec -i ekdant-postgres psql -U generic_admin -d generic_school_db"

# holidays: schema + the new UNIQUE constraint
$DEXEC -c '\d holidays'

# fee_receipts: FKs (RESTRICT) + created_at type (timestamptz)
$DEXEC -c '\d fee_receipts'

# Explicit FK delete actions (expect: enrollment_id CASCADE, fee_status_id + student_id RESTRICT,
# collected_by_user_id SET NULL)
$DEXEC -c "SELECT conname, pg_get_constraintdef(oid) FROM pg_constraint
          WHERE conrelid='fee_receipts'::regclass AND contype='f' ORDER BY conname;"

# All new/changed objects in one query (schema-exact constraint names)
$DEXEC -c "SELECT conname, contype FROM pg_constraint
          WHERE connamespace='public'::regnamespace AND conname IN
          ('uq_holiday_session_title_date','ck_student_applications_status',
           'ck_student_academic_enrollments_enrollment_status','ck_student_attendance_logs_status',
           'ck_student_monthly_fee_status_status','ck_fee_ledger_adjustments_adjustment_type',
           'ck_fee_receipts_payment_mode','ck_staff_leaves_status','ck_copy_status')
          ORDER BY conname;"

# Index count now vs. catalog (expect 28, or note the ones already present)
$DEXEC -c "SELECT count(*) FROM pg_indexes WHERE schemaname='public';"
$DEXEC -c "SELECT indexname FROM pg_indexes WHERE schemaname='public'
          ORDER BY indexname;"    # compare against Section 2 catalog

# No duplicates remain
$DEXEC -c "SELECT academic_session_id, title, start_date, count(*)
          FROM holidays GROUP BY 1,2,3 HAVING count(*)>1;"
```

### 3.4 Rollback plan (only needed if the migration misbehaves)

Order matters: drop the NEW objects first, then restore the old FK/type behavior. The **dedupe
step cannot be rolled back by SQL** — restore from the `pg_dump` from Section 1.1 if you need the
duplicate rows back.

```sql
-- 1. Drop new UNIQUE constraint on holidays
ALTER TABLE holidays DROP CONSTRAINT IF EXISTS uq_holiday_session_title_date;

-- 2. Restore fee_receipts FKs to ON DELETE CASCADE (original behavior).
--    Only fee_status_id + student_id were converted by the migration; enrollment_id
--    (CASCADE) and collected_by_user_id (SET NULL) were never touched.
ALTER TABLE fee_receipts DROP CONSTRAINT IF EXISTS fee_receipts_fee_status_id_fkey;
ALTER TABLE fee_receipts ADD CONSTRAINT fee_receipts_fee_status_id_fkey
    FOREIGN KEY (fee_status_id) REFERENCES student_monthly_fee_status (id) ON DELETE CASCADE;
ALTER TABLE fee_receipts DROP CONSTRAINT IF EXISTS fee_receipts_student_id_fkey;
ALTER TABLE fee_receipts ADD CONSTRAINT fee_receipts_student_id_fkey
    FOREIGN KEY (student_id) REFERENCES students (id) ON DELETE CASCADE;

-- 3. Revert created_at to TIMESTAMP (values are UTC; interpret them as wall-clock UTC)
ALTER TABLE fee_receipts
    ALTER COLUMN created_at TYPE TIMESTAMP USING created_at AT TIME ZONE 'UTC';

-- 4. Drop new CHECK constraints (schema-exact names)
ALTER TABLE student_applications            DROP CONSTRAINT IF EXISTS ck_student_applications_status;
ALTER TABLE student_academic_enrollments    DROP CONSTRAINT IF EXISTS ck_student_academic_enrollments_enrollment_status;
ALTER TABLE student_attendance_logs         DROP CONSTRAINT IF EXISTS ck_student_attendance_logs_status;
ALTER TABLE student_monthly_fee_status      DROP CONSTRAINT IF EXISTS ck_student_monthly_fee_status_status;
ALTER TABLE fee_ledger_adjustments          DROP CONSTRAINT IF EXISTS ck_fee_ledger_adjustments_adjustment_type;
ALTER TABLE fee_receipts                    DROP CONSTRAINT IF EXISTS ck_fee_receipts_payment_mode;
ALTER TABLE staff_leaves                    DROP CONSTRAINT IF EXISTS ck_staff_leaves_status;
ALTER TABLE library_book_copies             DROP CONSTRAINT IF EXISTS ck_copy_status;

-- 5. Drop the newly created indexes (CONCURRENTLY outside txn, one per line) —
--    all 28 schema.sql catalog indexes from step 7; IF EXISTS makes re-runs safe.
DROP INDEX CONCURRENTLY IF EXISTS ix_users_email;
DROP INDEX CONCURRENTLY IF EXISTS ix_users_phone_number;
DROP INDEX CONCURRENTLY IF EXISTS ix_teachers_employee_code;
DROP INDEX CONCURRENTLY IF EXISTS ix_students_admission_number;
DROP INDEX CONCURRENTLY IF EXISTS ix_class_sections_class_id;
DROP INDEX CONCURRENTLY IF EXISTS ix_class_subjects_subject_id;
DROP INDEX CONCURRENTLY IF EXISTS ix_student_academic_enrollments_student_id;
DROP INDEX CONCURRENTLY IF EXISTS ix_student_parent_links_student_id;
DROP INDEX CONCURRENTLY IF EXISTS ix_student_attendance_logs_enrollment_id;
DROP INDEX CONCURRENTLY IF EXISTS ix_academic_grades_enrollment_id;
DROP INDEX CONCURRENTLY IF EXISTS ix_student_performance_logs_enrollment_id;
DROP INDEX CONCURRENTLY IF EXISTS ix_teacher_class_assignments_teacher_id;
DROP INDEX CONCURRENTLY IF EXISTS ix_teacher_subject_assignments_teacher_id;
DROP INDEX CONCURRENTLY IF EXISTS ix_teacher_diaries_teacher_id;
DROP INDEX CONCURRENTLY IF EXISTS ix_student_monthly_fee_status_enrollment_id;
DROP INDEX CONCURRENTLY IF EXISTS ix_fee_ledger_adjustments_enrollment_id;
DROP INDEX CONCURRENTLY IF EXISTS ix_fee_receipts_enrollment_id;
DROP INDEX CONCURRENTLY IF EXISTS ix_fee_receipts_student_id;
DROP INDEX CONCURRENTLY IF EXISTS ix_teacher_salary_ledger_teacher_id;
DROP INDEX CONCURRENTLY IF EXISTS ix_salary_history_teacher_id;
DROP INDEX CONCURRENTLY IF EXISTS ix_holidays_academic_session_id;
DROP INDEX CONCURRENTLY IF EXISTS ix_gallery_assets_album_id;
DROP INDEX CONCURRENTLY IF EXISTS ix_transport_alloc_student;
DROP INDEX CONCURRENTLY IF EXISTS ix_transport_alloc_route;
DROP INDEX CONCURRENTLY IF EXISTS ix_library_copies_book;
DROP INDEX CONCURRENTLY IF EXISTS ix_library_issues_copy;
DROP INDEX CONCURRENTLY IF EXISTS ix_timetable_slots_class;
DROP INDEX CONCURRENTLY IF EXISTS ix_staff_leaves_teacher;
```

Run the rollback the same way as the migration:
`docker exec -i ekdant-postgres psql -U generic_admin -d generic_school_db -v ON_ERROR_STOP=1 -f - < rollback.sql`
(`CREATE/DROP INDEX CONCURRENTLY` must stay outside any `BEGIN`/`COMMIT` — same rule as Section 2).

---

## 4. App Deploy Flow (after DB migration)

### 4.1 Order: migration MUST run BEFORE the app container starts

The new application code ships schema assumptions that only exist after the migration SQL below is
applied (holidays uniqueness, RESTRICT FKs, `timestamptz` receipts, status CHECKs, missing
indexes). Deploying the container first risks:

- write paths inserting duplicate holidays / relying on RESTRICT semantics that the DB rejects;
- queries that expect the new indexes (performance regression at worst — the DB still works);
- the `fee_receipts.created_at` type mismatch only matters to code that assumes `timestamptz`
  (SQLAlchemy maps both to `datetime`; the change is safe, but DB-first is still the rule).

**Therefore: DB migration first, container second.** In practice the migration is additive enough
that the old container may stay running during the migration window; the only race is the
`holidays` UNIQUE add (tiny). If you want a zero-race window, stop the old container first:

```bash
docker stop generic-school-management-backend && docker rm generic-school-management-backend
```

…then run Section 3, then let CI deploy the new container. Since the migration file is committed
to the repo, the cleanest option is the CI job below.

### 4.2 Recommended: the `db-migrate` stage in `.gitlab-ci.yml`

A stage that runs **before** `build-and-deploy`. Prod Postgres is the **dockerized** container
`ekdant-postgres` on the same VM as the runner, and the runner has docker-socket access
(`DOCKER_HOST: unix:///var/run/docker.sock`), so the job uses the same `docker:29.3.1` image as
the deploy job and applies the migration **inside the container** via `docker exec -i` — no
psql-client image, no host networking, no asyncpg-scheme URL parsing.

```yaml
stages:
  - db-migrate
  - build-and-deploy

variables:
  CONTAINER_NAME: "generic-school-management-backend"
  IMAGE_NAME: "generic-school-management-backend"
  CONTAINER_PORT: "8001"
  DOCKER_HOST: "unix:///var/run/docker.sock"

# -----------------------------------------------------------------------------
# db-migrate: applies db/migrations/2026-migration.sql BEFORE the app container
# starts. The new backend code assumes schema parity with db/schema.sql, so the
# migration MUST succeed first; a failed migration here BLOCKS the deploy.
# The job is a no-op on a fresh schema.sql database (guards make it idempotent).
#
# Prod PostgreSQL is the DOCKERIZED container `ekdant-postgres` (image
# postgres:17-bookworm) running on the SAME VM as the app containers, publishing
# 0.0.0.0:5432->5432/tcp — there is NO system/separate PostgreSQL to talk to.
# This job uses the same docker:29.3.1 image as build_and_deploy; the runner
# supplies the docker socket (DOCKER_HOST: unix:///var/run/docker.sock), so the
# migration is applied INSIDE the container via `docker exec -i`.
# -----------------------------------------------------------------------------
db_migrate:
  stage: db-migrate
  image: docker:29.3.1        # docker CLI only; the runner supplies the socket
  only:
    - main
    - reference
  tags:
    - docker-EPS              # same runner as build_and_deploy (has docker-socket access)
  script:
    - echo "Applying DB migration (db/migrations/2026-migration.sql)..."
    - docker exec -i ekdant-postgres psql -U generic_admin -d generic_school_db -v ON_ERROR_STOP=1 -f - < db/migrations/2026-migration.sql
    - echo "DB migration applied successfully."

build_and_deploy:
  stage: build-and-deploy
  image: docker:29.3.1
  only:
    - main
    - reference
  tags:
    - docker-EPS
  script:
    - echo "Starting backend build and deployment process..."
    - docker build -t $IMAGE_NAME:$CI_COMMIT_REF_SLUG -t $IMAGE_NAME:latest .
    - docker stop $CONTAINER_NAME || true
    - docker rm $CONTAINER_NAME || true
    - |
      docker run -d \
        --name $CONTAINER_NAME \
        --restart unless-stopped \
        --network=host \
        -v /home/aumble/ekdant_storage:/app/storage \
        -e DATABASE_URL="$REF_DATABASE_URL" \
        -e SECRET_KEY="$SECRET_KEY" \
        -e ALGORITHM="HS256" \
        -e ACCESS_TOKEN_EXPIRE_MINUTES="30" \
        -e JWT_EXPIRY_HOURS="8" \
        -e CORS_ORIGINS="$CORS_ORIGINS" \
        -e SEED_ADMIN_EMAIL="$SEED_ADMIN_EMAIL" \
        -e SEED_ADMIN_PASSWORD="$SEED_ADMIN_PASSWORD" \
        -e SEED_ADMIN_PHONE="$SEED_ADMIN_PHONE" \
        $IMAGE_NAME:latest
    - echo "Running database seed and schema creation..."
    - docker exec $CONTAINER_NAME python seed_admin.py
    - echo "Verifying backend deployment..."
    - sleep 5
    - docker ps | grep $CONTAINER_NAME
    - curl -fsS http://localhost:8001/health
    - echo "Backend deployment completed successfully."
```

Notes on the YAML:
- `docker:29.3.1` is the same image as `build_and_deploy`; no `entrypoint` override is needed
  (this is the docker CLI image, not a Postgres server image).
- The runner's docker socket (`DOCKER_HOST: unix:///var/run/docker.sock`, set at the pipeline
  `variables` level) reaches the `ekdant-postgres` container, which lives on the **same VM** — so
  `docker exec` is a direct, no-network-mode-required connection. `network_mode: host` is NOT
  used (there is no host Postgres to reach, and an asyncpg URL would break `psql` anyway).
- `psql` inside the container reads the migration from **stdin** (`-f -`); `docker exec -i`
  forwards the job checkout's `db/migrations/2026-migration.sql` via `<`.
- GitLab runs stages in order, so `build_and_deploy` waits for `db_migrate` to succeed. A failed
  migration **blocks the deploy** — exactly what we want (no app without schema parity).

### 4.3 Manual alternative (no CI change)

Run the migration by hand on the VM *before* pushing/merging to `main`/`reference`:

```bash
# On the VM
cd /path/to/school-management-backend
docker exec -i ekdant-postgres psql -U generic_admin -d generic_school_db \
  -v ON_ERROR_STOP=1 -f - < db/migrations/2026-migration.sql
git push origin main          # now safe: CI only deploys the app
```

---

## 5. Post-Deploy Verification (after the new container is up)

```bash
API=http://<VM_PUBLIC_IP_OR_DOMAIN>:8001   # adjust to the VM's public URL

# 1. Liveness + DB readiness (expect 200 + "database":"connected")
curl -si $API/health
# Healthy:   {"status":"healthy","database":"connected","system":"Generic School Management Backend"}
# Unhealthy: HTTP 503 {"status":"unavailable","database":"disconnected",...}  -> DB unreachable

# 2. Docs UI reachable (expect HTTP 200)
curl -s -o /dev/null -w "docs http_code=%{http_code}\n" $API/docs

# 3. OpenAPI spec is served (expect HTTP 200 and /health + /auth/login in the paths)
curl -s $API/openapi.json | python3 -c "
import json,sys; d=json.load(sys.stdin)
print('title:', d['info']['title'])
print('has /health:', '/health' in d['paths'])
print('has /auth/login:', '/auth/login' in d['paths'])
"
# or simply: curl -s $API/openapi.json | head -c 400

# 4. Login as the seeded admin (JSON body; role resolves to ADMIN for ADMIN/SUPER_ADMIN)
curl -s -X POST $API/auth/login \
  -H "Content-Type: application/json" \
  -d "{\"username\":\"admin@ekdant.edu\",\"password\":\"$SEED_ADMIN_PASSWORD\"}"
# Expect: {"access_token":"<jwt>","token_type":"bearer","role":"ADMIN"}

# 5. Exercise a permission-gated call with the token (optional but recommended)
TOKEN=$(curl -s -X POST $API/auth/login -H "Content-Type: application/json" \
  -d "{\"username\":\"admin@ekdant.edu\",\"password\":\"$SEED_ADMIN_PASSWORD\"}" | python3 -c "import sys,json;print(json.load(sys.stdin)['access_token'])")
curl -s -H "Authorization: Bearer $TOKEN" $API/admin/dashboard/summary | head -c 300   # adjust path as needed

# 6. Container logs (uvicorn + the app's global exception handler writes [ERROR] lines here)
docker logs --tail 100 generic-school-management-backend
# Look for: "Uvicorn running on http://0.0.0.0:8001", "Application startup complete.",
#           ABSENCE of "[ERROR] ..." lines. 500s with a generic body are normal app behavior
#           when something is wrong server-side; the real exception is in these logs.
```

If `/health` returns `503`, check the **dockerized DB** first:

```bash
docker ps | grep ekdant-postgres                       # container Up?
docker exec ekdant-postgres pg_isready -U generic_admin -d generic_school_db
```

then confirm `DATABASE_URL` is correct in the app container
(`docker exec generic-school-management-backend env | grep DATABASE_URL` — it is an asyncpg URL:
fine for the app, but do NOT try to use it with `psql`; use the `docker exec` form instead), and
that the migration didn't leave the DB in a weird state (Section 3.3).

---

## 6. Operational Gotchas Specific to This App

1. **Storage volume must persist (and pre-exist).** CI mounts `-v /home/aumble/ekdant_storage:/app/storage`.
   Docker creates missing bind-mount dirs **as root**, which can make the app unable to write
   gallery uploads. Ensure `/home/aumble/ekdant_storage` exists with correct ownership before any
   deploy. Back it up alongside the DB.

2. **`--network=host` ⇒ port 8001 is a host port.** The container binds `0.0.0.0:8001` directly on
   the VM. If anything else occupies 8001 (e.g. a stray dev uvicorn on 8000 is fine, but another
   8001 listener is not), the container exits immediately. Check first:
   `ss -ltnp | grep 8001`. Dev runs on 8000, prod on 8001 — keep them apart. With host networking
   there is no port mapping to configure, but also no isolation.

3. **CORS origins must include the VM's public URL.** `config/settings.py` reads `CORS_ORIGINS`
   (comma-separated) with dev defaults; the production dashboard sits at the VM's public origin.
   If you do not set `CORS_ORIGINS` in the pipeline, browser calls from that origin will be
   rejected. Add e.g. `CORS_ORIGINS="https://school.example.com,http://<VM_PUBLIC_IP>:<FE_PORT>"`.

4. **`SECRET_KEY` must be stable across deploys.** JWTs are signed with `SECRET_KEY` (HS256).
   Rotating it invalidates **every outstanding token** — all staff/parents/students get logged out.
   Keep the same `SECRET_KEY` CI variable; rotate deliberately (planned cutover), never
   incidentally.

5. **`seed_admin.py` is idempotent — safe to re-run every deploy.** It runs
   `Base.metadata.create_all` (safe no-op), seeds roles/permissions, and skips the admin if the
   email already exists. It will NOT recreate tables/indexes that `schema.sql` declares — that is
   why the 28 schema.sql indexes must come from the migration SQL, never from `create_all`.

6. **In-memory rate limiter resets on every container restart** (`app/api/rate_limit.py`). With a
   single instance behind `--network=host` this is fine (login: 10 req/60s per IP is enforced until
   the container restarts). Do not scale to multiple containers without moving the limiter to a
   shared store (Redis), otherwise the limit is per-instance.

7. **`ACCESS_TOKEN_EXPIRE_MINUTES` is a DEAD env var.** CI passes it, but `settings.py` reads
   `JWT_EXPIRY_HOURS` (default `8`). Token lifetime is in **hours**, not minutes. If you want
   30-minute tokens you must change `config/settings.py` — the CI var does nothing today. The
   runbook adds `JWT_EXPIRY_HOURS="8"` explicitly so intent is visible.

8. **Two JWT libraries.** Tokens are issued with PyJWT (`auth.py`) and verified with python-jose
   (`dependencies.py`). Both use HS256 + the same `SECRET_KEY`, so it works — but if you ever
   change algorithms/keys, change **both** files.

9. **`config/database.py` reads `DATABASE_URL` from `os.environ` directly.** It relies on
   `main.py` importing `config.settings` first. Never reorder imports in `main.py`, and always
   pass `DATABASE_URL` to the container (CI does).

10. **Global exception handler hides 500 details.** `main.py` returns a generic 500 body for all
    uncaught errors; the real error only goes to uvicorn **stderr** →
    `docker logs generic-school-management-backend`. When debugging a 500, always read the
    container logs (dev: `/tmp/opencode/uvicorn.log`).

11. **Logins accept email OR phone in `username`.** The seeded admin logs in with
    `admin@ekdant.edu` (or `SEED_ADMIN_PHONE`). Body is JSON
    (`{"username": "...", "password": "..."}`), **not** OAuth2 form data.

12. **No Alembic / migrations framework exists.** This runbook's SQL file is the first migration.
    Going forward, every schema change should get a numbered file under `db/migrations/`
    **plus** a matching edit in `db/schema.sql` (fresh installs). Keep them in sync.

---

## 7. Fresh Install from Scratch (new VM)

On a brand-new VM the migration is **unnecessary**: the UPDATED `db/schema.sql` (with the same
changes as the migration SQL below — holidays UNIQUE, RESTRICT FKs, `TIMESTAMPTZ`, status CHECKs,
all indexes) creates the final schema in one shot.

```bash
# 0. (Dev machine/CI) Make sure the UPDATED schema.sql is committed:
#    it must contain uq_holiday_session_title_date, RESTRICT FKs, TIMESTAMPTZ created_at,
#    the status CHECK constraints, and all 28 CREATE INDEX statements.

# 1. Bootstrap the dockerized PostgreSQL (container: ekdant-postgres, same as prod topology)
#    <secret> MUST match the password inside the CI $REF_DATABASE_URL.
docker run -d --name ekdant-postgres --restart unless-stopped \
  -p 5432:5432 \
  -e POSTGRES_DB=generic_school_db \
  -e POSTGRES_USER=generic_admin \
  -e POSTGRES_PASSWORD=<secret> \
  -v /home/aumble/ekdant_pgdata:/var/lib/postgresql/data \
  postgres:17-bookworm

# 2. Load the schema from the UPDATED db/schema.sql
docker exec -i ekdant-postgres psql -U generic_admin -d generic_school_db \
  -v ON_ERROR_STOP=1 -f - < db/schema.sql

# 3. Sanity checks
docker exec ekdant-postgres psql -U generic_admin -d generic_school_db \
  -c "SELECT count(*) FROM pg_tables WHERE schemaname='public';"      # expect 44
docker exec ekdant-postgres psql -U generic_admin -d generic_school_db \
  -c "SELECT count(*) FROM pg_indexes WHERE schemaname='public';"      # expect 28+

# 4. Storage volume for gallery uploads (bind-mounted into the app container)
sudo mkdir -p /home/aumble/ekdant_storage
sudo chown -R "$(id -u)":"$(id -g)" /home/aumble/ekdant_storage   # match container UID if needed

# 5. (Optional) pgAdmin for GUI access — port 5050 on the VM
docker run -d --name ekdant-pgadmin --restart unless-stopped \
  -p 5050:80 \
  -e PGADMIN_DEFAULT_EMAIL=admin@ekdant.edu \
  -e PGADMIN_DEFAULT_PASSWORD=<pgadmin-secret> \
  dpage/pgadmin4
#    Register the server with host "localhost" (or the VM IP) and port 5432;
#    DB generic_school_db, user generic_admin.

# 6. Deploy the app via GitLab CI (main/reference) — CI builds, runs the container,
#    and docker exec seed_admin.py provisions roles/permissions + the master admin.
#    No db-migrate is needed on a fresh DB, but keeping the job is harmless: once the
#    schema is created from the UPDATED schema.sql, 2026-migration.sql is a NO-OP
#    (every statement is guarded / IF NOT EXISTS).

# 7. Post-deploy verification (Section 5): /health, /docs, /openapi.json, /auth/login
```

Notes:
- `schema.sql` already seeds the base `roles` (`ON CONFLICT DO NOTHING`), so the CI
  `seed_admin.py` step is what actually creates `permissions` + the master admin + system role
  grants. It is idempotent and safe to run repeatedly.
- If you deployed with a fresh DB **and** later run `2026-migration.sql`, every step is a guarded
  no-op — the script is safe both ways.
- Do **not** use `./rebuild_db.sh` in production: it drops the `public` schema (destroys all data).

---

## 8. Summary — Step-by-Step Cheat Sheet

### (a) Existing VM upgrade (the common case)

1. **Back up** the DB: `docker exec ekdant-postgres pg_dump -U generic_admin -Fc -d
   generic_school_db` (+ plain `pg_dump`) to `/home/aumble/backups/` (Section 1.1); confirm disk
   has 2× DB size.
2. **Pre-flight**: confirm privileges (superuser ok), snapshot current schema state with the
   Section 1.3 queries (FKs, types, constraints, duplicates, index catalog).
3. **Commit** `db/migrations/2026-migration.sql` to the repo (Section 2 content); pull it on the VM.
4. **Run the migration**: `docker exec -i ekdant-postgres psql -U generic_admin -d
   generic_school_db -v ON_ERROR_STOP=1 -f - < db/migrations/2026-migration.sql` (Section 3.2).
   Expect `missing_indexes = 0` and the constraint listing. Log the output.
5. **Verify the DB** (Section 3.3): `\d holidays`, `\d fee_receipts`, FK/type/CHECK/index queries.
6. **Deploy the app**: either push to `main`/`reference` (with the fixed `db-migrate` stage in
   `.gitlab-ci.yml`, Section 4.2) or manually run the migration then push (Section 4.3). The DB
   migration ran BEFORE the new container started.
7. **Post-deploy verify** (Section 5): `GET /health` = healthy+connected, `/docs` = 200,
   `/openapi.json` contains `/health` + `/auth/login`, seeded admin login returns a token,
   `docker logs` clean (no `[ERROR]`), container listed in `docker ps`.
8. **Keep the backup** for at least one full cycle (the dedupe step permanently removed duplicate
   holidays — the dump is the only way back if that was wrong).

### (b) Fresh VM install

1. **Bootstrap the dockerized Postgres**: run `ekdant-postgres` (postgres:17-bookworm) with
   `POSTGRES_DB=generic_school_db`, `POSTGRES_USER=generic_admin`, `-p 5432:5432`, and a
   persistent `-v /home/aumble/ekdant_pgdata:/var/lib/postgresql/data` volume (Section 7).
2. **Load the UPDATED `db/schema.sql`** (`docker exec -i … -f - < db/schema.sql`) — the new
   schema is already migrated; expect 44 tables and 28+ indexes.
3. **Create the storage volume** `/home/aumble/ekdant_storage` with sane ownership.
4. **Deploy via GitLab CI** (main/reference) — builds image, runs container with env vars
   (`DATABASE_URL`, stable `SECRET_KEY`, `SEED_ADMIN_*`, `CORS_ORIGINS`), `docker exec seed_admin.py`
   seeds permissions + master admin. `db-migrate` is a harmless no-op on this fresh DB.
5. **Post-deploy verify** (Section 5): `/health`, `/docs`, `/openapi.json`, admin login,
   `docker logs`.

---

*End of runbook. For questions: DevOps Automator — infrastructure automation, CI/CD, and
reliability for the EkDant school-management platform.*