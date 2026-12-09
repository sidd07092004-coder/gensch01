-- =============================================================================
-- EkDant Public School - PostgreSQL Database Schema
-- -----------------------------------------------------------------------------
-- Standalone DDL mirroring app/models/*.py (SQLAlchemy 2.x ORM definitions).
-- Target: PostgreSQL 13+ (uuid_generate_v4 from the uuid-ossp extension).
--
-- Run once to create the whole structure:
--     psql -U <user> -d <database> -f db/schema.sql
--
-- NOTE: The same DDL is also produced at runtime by
--     python seed_admin.py   (Base.metadata.create_all)
-- so you only need this file if you want to create the database outside the app
-- (e.g. managed schema deployments, migrations, visualisation tools).
-- =============================================================================

-- Required for uuid_generate_v4()
CREATE EXTENSION IF NOT EXISTS "uuid-ossp";

-- =============================================================================
-- 1. CORE IDENTITY & USER-ACCESS (RBAC)
--    users -> roles <-> user_roles, plus 1:1 profile tables
-- =============================================================================

CREATE TABLE users (
    id            UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    email         VARCHAR(255) NOT NULL UNIQUE,
    password_hash VARCHAR(255) NOT NULL,
    phone_number  VARCHAR(20)  UNIQUE,
    profile_photo_url  TEXT NULL,
    id_document_url    TEXT NULL,
    is_active     BOOLEAN      NOT NULL DEFAULT TRUE,
    created_at    TIMESTAMPTZ  NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at    TIMESTAMPTZ  NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX ix_users_email ON users (email);
CREATE INDEX ix_users_phone_number ON users (phone_number);

CREATE TABLE roles (
    id         SERIAL PRIMARY KEY,
    role_name  VARCHAR(50) NOT NULL UNIQUE,
    role_label VARCHAR(120),
    is_system  BOOLEAN NOT NULL DEFAULT FALSE
);

CREATE TABLE permissions (
    id              SERIAL PRIMARY KEY,
    permission_code VARCHAR(80) NOT NULL UNIQUE,
    permission_name VARCHAR(150) NOT NULL,
    category        VARCHAR(60)
);

CREATE TABLE role_permissions (
    role_id       INTEGER NOT NULL REFERENCES roles (id) ON DELETE CASCADE,
    permission_id INTEGER NOT NULL REFERENCES permissions (id) ON DELETE CASCADE,
    PRIMARY KEY (role_id, permission_id)
);

CREATE TABLE user_roles (
    user_id UUID  NOT NULL REFERENCES users (id) ON DELETE CASCADE,
    role_id INTEGER NOT NULL REFERENCES roles (id) ON DELETE CASCADE,
    PRIMARY KEY (user_id, role_id)
);

CREATE TABLE admins (
    id          UUID PRIMARY KEY REFERENCES users (id) ON DELETE CASCADE,
    first_name  VARCHAR(100) NOT NULL,
    last_name   VARCHAR(100) NOT NULL,
    designation VARCHAR(100)
);

CREATE TABLE holiday_calendars (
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

CREATE INDEX ix_holiday_calendars_target_staff_type ON holiday_calendars (target_staff_type);
CREATE INDEX ix_holiday_calendars_is_active ON holiday_calendars (is_active);

-- Native PostgreSQL enum that backs the Teacher.status column.
CREATE TYPE teacher_status AS ENUM ('ACTIVE', 'SUSPENDED', 'LEFT');

CREATE TABLE teachers (
    id                   UUID PRIMARY KEY REFERENCES users (id) ON DELETE CASCADE,
    employee_code        VARCHAR(50) NOT NULL UNIQUE,
    staff_type           VARCHAR(20) NOT NULL DEFAULT 'TEACHING',
    designation          VARCHAR(100) NULL,
    first_name           VARCHAR(100) NOT NULL,
    last_name            VARCHAR(100) NULL,
    gender               VARCHAR(15),
    date_of_birth        DATE NULL,
    joining_date         DATE NOT NULL,
    leaving_date         DATE NULL,
    profile_photo_url          TEXT NULL,
    id_document_url            TEXT NULL,
    qualification_document_url TEXT NULL,
    qualification        VARCHAR(150),
    base_salary          NUMERIC(12,2) NOT NULL,
    status               teacher_status NOT NULL DEFAULT 'ACTIVE',
    unpaid_salary_balance NUMERIC(12,2) NOT NULL DEFAULT 0.00,
    holiday_calendar_id  INTEGER NULL REFERENCES holiday_calendars (id) ON DELETE SET NULL,
    CONSTRAINT ck_teachers_base_salary_ge_0 CHECK (base_salary >= 0),
    CONSTRAINT ck_teachers_staff_type CHECK (staff_type IN ('TEACHING','NON_TEACHING'))
);

CREATE TABLE students (
    id               UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    admission_number VARCHAR(50) NOT NULL UNIQUE,
    first_name       VARCHAR(100) NOT NULL,
    last_name        VARCHAR(100) NOT NULL,
    date_of_birth    DATE NOT NULL,
    gender           VARCHAR(15),
    father_name      VARCHAR(100) NOT NULL,
    mother_name      VARCHAR(100) NOT NULL,
    guardian_phone   VARCHAR(20) NOT NULL,
    profile_photo_url     TEXT NULL,
    id_document_url       TEXT NULL,
    birth_certificate_url TEXT NULL,
    address          TEXT NOT NULL,
    admission_date   DATE NOT NULL,
    user_id          UUID UNIQUE REFERENCES users (id) ON DELETE SET NULL
);
ALTER TABLE students
    ALTER COLUMN last_name DROP NOT NULL,
    ALTER COLUMN father_name DROP NOT NULL,
    ALTER COLUMN mother_name DROP NOT NULL,
    ADD COLUMN IF NOT EXISTS secondary_phone VARCHAR(20),
    ADD COLUMN IF NOT EXISTS email VARCHAR(255);
    
CREATE INDEX ix_teachers_employee_code ON teachers (employee_code);
CREATE INDEX ix_teachers_staff_type ON teachers (staff_type);
CREATE INDEX ix_teachers_designation ON teachers (designation);
CREATE INDEX ix_teachers_holiday_calendar_id ON teachers (holiday_calendar_id);
CREATE INDEX ix_students_admission_number ON students (admission_number);

-- =============================================================================
-- 2. ACADEMIC STRUCTURE (normalized taxonomy)
--    academic_sessions -> class_sections <- (classes, sections)
--        -> class_subjects <- subjects
-- =============================================================================

CREATE TABLE academic_sessions (
    id           SERIAL PRIMARY KEY,
    session_name VARCHAR(20) NOT NULL UNIQUE,
    start_date   DATE NOT NULL,
    end_date     DATE NOT NULL,
    is_current   BOOLEAN NOT NULL DEFAULT FALSE,
    CONSTRAINT ck_sessions_end_gt_start CHECK (end_date > start_date)
);

CREATE TABLE classes (
    id         SERIAL PRIMARY KEY,
    class_name VARCHAR(50) NOT NULL UNIQUE
);

CREATE TABLE sections (
    id           SERIAL PRIMARY KEY,
    section_name VARCHAR(10) NOT NULL UNIQUE
);

CREATE TABLE class_sections (
    id                  SERIAL PRIMARY KEY,
    academic_session_id INTEGER NOT NULL REFERENCES academic_sessions (id) ON DELETE CASCADE,
    class_id            INTEGER NOT NULL REFERENCES classes (id) ON DELETE CASCADE,
    section_id          INTEGER NOT NULL REFERENCES sections (id) ON DELETE CASCADE,
    CONSTRAINT uq_class_section_session UNIQUE (academic_session_id, class_id, section_id)
);

CREATE TABLE subjects (
    id           SERIAL PRIMARY KEY,
    subject_code VARCHAR(20) NOT NULL UNIQUE,
    subject_name VARCHAR(100) NOT NULL
);

CREATE TABLE class_subjects (
    id               SERIAL PRIMARY KEY,
    class_section_id INTEGER NOT NULL REFERENCES class_sections (id) ON DELETE CASCADE,
    subject_id       INTEGER NOT NULL REFERENCES subjects (id) ON DELETE CASCADE,
    CONSTRAINT uq_class_subject UNIQUE (class_section_id, subject_id)
);

CREATE INDEX ix_class_sections_class_id ON class_sections (class_id);
CREATE INDEX ix_class_subjects_subject_id ON class_subjects (subject_id);

-- =============================================================================
-- 3. STUDENT ENROLMENT / ATTENDANCE / GRADES
-- =============================================================================

CREATE TABLE student_applications (
    id                 UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    applicant_name     VARCHAR(150) NOT NULL,
    parent_phone       VARCHAR(20)  NOT NULL,
    applied_class_id   INTEGER NOT NULL REFERENCES classes (id),
    date_of_birth      DATE,
    gender             VARCHAR(15),
    father_name        VARCHAR(100),
    mother_name        VARCHAR(100),
    guardian_phone     VARCHAR(20),
    address            TEXT,
    email              VARCHAR(255),
    class_section_id   INTEGER REFERENCES class_sections (id) ON DELETE SET NULL,
    roll_number        INTEGER,
    academic_session_id INTEGER REFERENCES academic_sessions (id) ON DELETE SET NULL,
    review_notes       TEXT,
    admitted_student_id UUID REFERENCES students (id) ON DELETE SET NULL,
    status             VARCHAR(20) NOT NULL DEFAULT 'APPLIED',
    applied_at         TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at         TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT ck_student_applications_status CHECK (
        status IN ('APPLIED','UNDER_REVIEW','ACCEPTED','REJECTED','WAITLISTED','WITHDRAWN','ENROLLED')
    )
);

CREATE TABLE student_academic_enrollments (
    id                SERIAL PRIMARY KEY,
    student_id        UUID        NOT NULL REFERENCES students (id) ON DELETE CASCADE,
    class_section_id  INTEGER     NOT NULL REFERENCES class_sections (id) ON DELETE CASCADE,
    roll_number       INTEGER     NOT NULL,
    enrollment_status VARCHAR(20) NOT NULL DEFAULT 'ACTIVE',
    CONSTRAINT ck_student_academic_enrollments_enrollment_status CHECK (
        enrollment_status IN ('ACTIVE','PROMOTED','DETAINED','PASSED_OUT','LEFT','CANCELLED')
    ),
    CONSTRAINT uq_enrollment_student_section UNIQUE (student_id, class_section_id),
    CONSTRAINT uq_enrollment_section_roll   UNIQUE (class_section_id, roll_number)
);

CREATE TABLE student_parent_links (
    id               SERIAL PRIMARY KEY,
    parent_user_id   UUID    NOT NULL REFERENCES users (id) ON DELETE CASCADE,
    student_id       UUID    NOT NULL REFERENCES students (id) ON DELETE CASCADE,
    relationship_type VARCHAR(20) NOT NULL DEFAULT 'GUARDIAN',
    created_at       TIMESTAMPTZ NOT NULL DEFAULT current_timestamp,
    CONSTRAINT uq_student_parent_link UNIQUE (parent_user_id, student_id)
);

CREATE TABLE student_attendance_logs (
    id              BIGSERIAL PRIMARY KEY,
    enrollment_id   INTEGER NOT NULL REFERENCES student_academic_enrollments (id) ON DELETE CASCADE,
    attendance_date DATE    NOT NULL,
    status          VARCHAR(10) NOT NULL,
    remarks         VARCHAR(255),
    CONSTRAINT ck_student_attendance_logs_status CHECK (
        status IN ('PRESENT','ABSENT','LATE','EXCUSED')
    ),
    CONSTRAINT uq_attendance_enrollment_date UNIQUE (enrollment_id, attendance_date)
);

CREATE TABLE exam_terms (
    id                  SERIAL PRIMARY KEY,
    academic_session_id INTEGER NOT NULL REFERENCES academic_sessions (id) ON DELETE CASCADE,
    term_name           VARCHAR(100) NOT NULL,
    start_date          DATE NOT NULL,
    end_date            DATE NOT NULL,
    CONSTRAINT ck_exam_terms_dates CHECK (end_date >= start_date)
);

CREATE TABLE exam_schedules (
    id              SERIAL PRIMARY KEY,
    exam_term_id    INTEGER NOT NULL REFERENCES exam_terms (id) ON DELETE CASCADE,
    class_subject_id INTEGER NOT NULL REFERENCES class_subjects (id) ON DELETE CASCADE,
    exam_date       DATE    NOT NULL,
    max_marks       NUMERIC(5,2) NOT NULL,
    pass_marks      NUMERIC(5,2) NOT NULL,
    CONSTRAINT uq_exam_schedule_term_subject UNIQUE (exam_term_id, class_subject_id),
    CONSTRAINT ck_exam_schedule_max_marks_gt_0 CHECK (max_marks > 0),
    CONSTRAINT ck_exam_schedule_pass_le_max   CHECK (pass_marks <= max_marks)
);

CREATE TABLE academic_grades (
    id               BIGSERIAL PRIMARY KEY,
    enrollment_id    INTEGER NOT NULL REFERENCES student_academic_enrollments (id) ON DELETE CASCADE,
    exam_schedule_id INTEGER NOT NULL REFERENCES exam_schedules (id) ON DELETE CASCADE,
    marks_obtained   NUMERIC(5,2),
    grade_letter     VARCHAR(5),
    remarks          VARCHAR(255),
    CONSTRAINT uq_grade_enrollment_schedule UNIQUE (enrollment_id, exam_schedule_id),
    CONSTRAINT ck_grade_marks_ge_0 CHECK (marks_obtained >= 0)
);

CREATE TABLE student_performance_logs (
    id                       BIGSERIAL PRIMARY KEY,
    enrollment_id            INTEGER NOT NULL REFERENCES student_academic_enrollments (id) ON DELETE CASCADE,
    evaluated_by_teacher_id  UUID   NOT NULL REFERENCES teachers (id),
    evaluation_date          DATE   NOT NULL,
    behavior_score           INTEGER,
    academic_progress_notes  TEXT   NOT NULL,
    CONSTRAINT ck_perf_behavior_score_range CHECK (behavior_score BETWEEN 1 AND 5)
);

CREATE INDEX ix_student_academic_enrollments_student_id ON student_academic_enrollments (student_id);
CREATE INDEX ix_student_parent_links_student_id         ON student_parent_links (student_id);
CREATE INDEX ix_student_attendance_logs_enrollment_id   ON student_attendance_logs (enrollment_id);
CREATE INDEX ix_academic_grades_enrollment_id           ON academic_grades (enrollment_id);
CREATE INDEX ix_student_performance_logs_enrollment_id  ON student_performance_logs (enrollment_id);

-- =============================================================================
-- 4. TEACHER ALLOCATIONS & DAILY DIARIES
-- =============================================================================

CREATE TABLE teacher_class_assignments (
    id                       SERIAL PRIMARY KEY,
    teacher_id               UUID    NOT NULL REFERENCES teachers (id) ON DELETE CASCADE,
    class_section_id         INTEGER NOT NULL REFERENCES class_sections (id) ON DELETE CASCADE,
    is_primary_class_teacher BOOLEAN NOT NULL DEFAULT TRUE,
    CONSTRAINT uq_primary_class_teacher_section UNIQUE (class_section_id)
);

CREATE TABLE teacher_subject_assignments (
    id               SERIAL PRIMARY KEY,
    teacher_id       UUID    NOT NULL REFERENCES teachers (id) ON DELETE CASCADE,
    class_subject_id INTEGER NOT NULL REFERENCES class_subjects (id) ON DELETE CASCADE,
    CONSTRAINT uq_teacher_subject UNIQUE (teacher_id, class_subject_id)
);

CREATE TABLE teacher_diaries (
    id               BIGSERIAL PRIMARY KEY,
    teacher_id       UUID    NOT NULL REFERENCES teachers (id) ON DELETE CASCADE,
    class_subject_id INTEGER NOT NULL REFERENCES class_subjects (id) ON DELETE CASCADE,
    entry_date       DATE    NOT NULL,
    topics_covered   TEXT    NOT NULL,
    homework_assigned TEXT,
    remarks          TEXT
);

CREATE INDEX ix_teacher_class_assignments_teacher_id  ON teacher_class_assignments (teacher_id);
CREATE INDEX ix_teacher_subject_assignments_teacher_id ON teacher_subject_assignments (teacher_id);
CREATE INDEX ix_teacher_diaries_teacher_id            ON teacher_diaries (teacher_id);

-- =============================================================================
-- 5. FINANCIAL & SALARY LEDGERS
-- =============================================================================

CREATE TABLE student_fee_structures (
    id               SERIAL PRIMARY KEY,
    class_section_id INTEGER NOT NULL REFERENCES class_sections (id) ON DELETE CASCADE,
    tuition_fee      NUMERIC(10,2) NOT NULL DEFAULT 0.00,
    development_fee  NUMERIC(10,2) NOT NULL DEFAULT 0.00,
    other_charges    NUMERIC(10,2) NOT NULL DEFAULT 0.00,
    CONSTRAINT uq_fee_structure_class_section UNIQUE (class_section_id)
);

CREATE TABLE student_monthly_fee_status (
    id            BIGSERIAL PRIMARY KEY,
    enrollment_id INTEGER NOT NULL REFERENCES student_academic_enrollments (id) ON DELETE CASCADE,
    month_year    DATE    NOT NULL,
    total_due     NUMERIC(10,2) NOT NULL,
    total_paid    NUMERIC(10,2) NOT NULL DEFAULT 0.00,
    status        VARCHAR(15) NOT NULL DEFAULT 'UNPAID',
    CONSTRAINT ck_student_monthly_fee_status_status CHECK (
        status IN ('UNPAID','PARTIAL','PAID')
    ),
    CONSTRAINT uq_monthly_fee_enrollment_month UNIQUE (enrollment_id, month_year)
);

CREATE TABLE fee_ledger_adjustments (
    id              BIGSERIAL PRIMARY KEY,
    enrollment_id   INTEGER NOT NULL REFERENCES student_academic_enrollments (id) ON DELETE CASCADE,
    adjustment_type VARCHAR(15) NOT NULL,
    amount          NUMERIC(10,2) NOT NULL,
    reason          TEXT NOT NULL,
    applied_date    DATE NOT NULL,
    CONSTRAINT ck_fee_ledger_adjustments_adjustment_type CHECK (
        adjustment_type IN ('CONCESSION','FINE','DISCOUNT')
    )
);

CREATE TABLE fee_receipts (
    id                  BIGSERIAL PRIMARY KEY,
    receipt_number      VARCHAR(30) NOT NULL UNIQUE,
    enrollment_id       INTEGER NOT NULL REFERENCES student_academic_enrollments (id) ON DELETE CASCADE,
    fee_status_id       BIGINT  NOT NULL REFERENCES student_monthly_fee_status (id) ON DELETE RESTRICT,
    student_id          UUID    NOT NULL REFERENCES students (id) ON DELETE RESTRICT,
    month_year          DATE NOT NULL,
    amount_paid         NUMERIC(10,2) NOT NULL,
    payment_mode        VARCHAR(20) NOT NULL DEFAULT 'CASH',
    remarks             TEXT,
    collected_by_user_id UUID REFERENCES users (id) ON DELETE SET NULL,
    payment_date        DATE NOT NULL DEFAULT CURRENT_DATE,
    created_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT ck_fee_receipts_payment_mode CHECK (
        payment_mode IN ('CASH','UPI','CARD','BANK_TRANSFER','CHEQUE')
    )
);

CREATE TABLE teacher_salary_ledger (
    id                 BIGSERIAL PRIMARY KEY,
    teacher_id         UUID        NOT NULL REFERENCES teachers (id) ON DELETE CASCADE,
    transaction_type   VARCHAR(15) NOT NULL,
    amount             NUMERIC(12,2) NOT NULL,
    transaction_date   DATE        NOT NULL,
    description        TEXT,
    salary_history_id  BIGINT      NULL,
    source             VARCHAR(20) NOT NULL DEFAULT 'MANUAL',
    created_by_user_id UUID        NULL REFERENCES users (id) ON DELETE SET NULL,
    created_at         TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT uq_teacher_salary_ledger_id_teacher UNIQUE (id, teacher_id),
    CONSTRAINT ck_teacher_salary_ledger_type CHECK (
        transaction_type IN ('CREDIT_BASE','BONUS','DEDUCTION','PAYOUT')
    ),
    CONSTRAINT ck_teacher_salary_ledger_source CHECK (
        source IN ('LEGACY','AUTO_PAYROLL','MANUAL','PAYOUT')
    )
);

CREATE TABLE salary_history (
    id               BIGSERIAL PRIMARY KEY,
    teacher_id       UUID        NOT NULL REFERENCES teachers (id) ON DELETE CASCADE,
    pay_period_end   DATE        NOT NULL,
    gross_salary     NUMERIC(12,2) NOT NULL,
    total_deductions NUMERIC(12,2) NOT NULL,
    net_salary       NUMERIC(12,2) NOT NULL,
    paid_amount      NUMERIC(12,2) NOT NULL DEFAULT 0.00,
    adjusted_amount  NUMERIC(12,2) NOT NULL DEFAULT 0.00,
    payout_status    VARCHAR(15) NOT NULL DEFAULT 'PENDING',
    paid_at          TIMESTAMPTZ NULL,
    created_at       TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT uq_salary_teacher_period UNIQUE (teacher_id, pay_period_end),
    CONSTRAINT uq_salary_history_id_teacher UNIQUE (id, teacher_id),
    CONSTRAINT ck_salary_history_payout_status CHECK (
        payout_status IN ('PENDING','PARTIAL','PROCESSED')
    ),
    CONSTRAINT ck_salary_history_paid_amount_ge_0 CHECK (paid_amount >= 0),
    CONSTRAINT ck_salary_history_adjusted_amount_ge_0 CHECK (adjusted_amount >= 0),
    CONSTRAINT ck_salary_history_settled_le_net CHECK (
        paid_amount + adjusted_amount <= GREATEST(net_salary, 0)
    )
);

ALTER TABLE teacher_salary_ledger
    ADD CONSTRAINT fk_teacher_salary_ledger_history
    FOREIGN KEY (salary_history_id) REFERENCES salary_history (id) ON DELETE SET NULL;

ALTER TABLE teacher_salary_ledger
    ADD CONSTRAINT fk_teacher_salary_ledger_history_teacher
    FOREIGN KEY (salary_history_id, teacher_id)
    REFERENCES salary_history (id, teacher_id)
    ON DELETE SET NULL (salary_history_id);

CREATE TABLE salary_history_settlements (
    id                BIGSERIAL PRIMARY KEY,
    teacher_id        UUID        NOT NULL REFERENCES teachers (id) ON DELETE CASCADE,
    salary_history_id BIGINT      NOT NULL REFERENCES salary_history (id) ON DELETE CASCADE,
    ledger_entry_id   BIGINT      NOT NULL REFERENCES teacher_salary_ledger (id) ON DELETE CASCADE,
    settlement_type   VARCHAR(20) NOT NULL,
    amount            NUMERIC(12,2) NOT NULL,
    created_at        TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT ck_salary_settlement_type CHECK (
        settlement_type IN ('PAYOUT','MANUAL_DEDUCTION')
    ),
    CONSTRAINT ck_salary_settlement_amount_gt_0 CHECK (amount > 0),
    CONSTRAINT uq_salary_settlement_history_ledger UNIQUE (salary_history_id, ledger_entry_id),
    CONSTRAINT fk_salary_settlement_history_teacher FOREIGN KEY (salary_history_id, teacher_id)
        REFERENCES salary_history (id, teacher_id) ON DELETE CASCADE,
    CONSTRAINT fk_salary_settlement_ledger_teacher FOREIGN KEY (ledger_entry_id, teacher_id)
        REFERENCES teacher_salary_ledger (id, teacher_id) ON DELETE CASCADE
);

CREATE INDEX ix_student_monthly_fee_status_enrollment_id ON student_monthly_fee_status (enrollment_id);
CREATE INDEX ix_fee_ledger_adjustments_enrollment_id     ON fee_ledger_adjustments (enrollment_id);
CREATE INDEX ix_fee_receipts_enrollment_id               ON fee_receipts (enrollment_id);
CREATE INDEX ix_fee_receipts_student_id                  ON fee_receipts (student_id);
CREATE INDEX ix_teacher_salary_ledger_teacher_id         ON teacher_salary_ledger (teacher_id);
CREATE INDEX ix_teacher_salary_ledger_salary_history_id  ON teacher_salary_ledger (salary_history_id);
CREATE INDEX ix_teacher_salary_ledger_source             ON teacher_salary_ledger (source);
CREATE INDEX ix_salary_history_teacher_id                ON salary_history (teacher_id);
CREATE INDEX ix_salary_settlements_teacher_id            ON salary_history_settlements (teacher_id);
CREATE INDEX ix_salary_settlements_history_id            ON salary_history_settlements (salary_history_id);
CREATE INDEX ix_salary_settlements_ledger_id             ON salary_history_settlements (ledger_entry_id);

-- =============================================================================
-- 6. SCHOOL OPERATIONS / MEDIA
--    notices (role-targeted), holidays (session-scoped), gallery
-- =============================================================================

CREATE TABLE system_notices (
    id           SERIAL PRIMARY KEY,
    title        VARCHAR(200) NOT NULL,
    content      TEXT NOT NULL,
    target_role  VARCHAR(20),
    published_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    deactivation_date DATE
);

CREATE TABLE holidays (
    id                  SERIAL PRIMARY KEY,
    academic_session_id INTEGER NOT NULL REFERENCES academic_sessions (id) ON DELETE CASCADE,
    title               VARCHAR(150) NOT NULL,
    start_date          DATE NOT NULL,
    end_date            DATE NOT NULL,
    applicable_to       VARCHAR(20) NOT NULL DEFAULT 'ALL',
    CONSTRAINT ck_holidays_end_ge_start CHECK (end_date >= start_date),
    CONSTRAINT ck_holidays_applicable_to CHECK (
        applicable_to IN ('ALL','STUDENT','TEACHER','STAFF')
    ),
    CONSTRAINT uq_holiday_session_title_dates_target UNIQUE (
        academic_session_id, title, start_date, end_date, applicable_to
    )
);

CREATE TABLE holiday_calendar_entries (
    calendar_id INTEGER NOT NULL REFERENCES holiday_calendars (id) ON DELETE CASCADE,
    holiday_id  INTEGER NOT NULL REFERENCES holidays (id) ON DELETE CASCADE,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (calendar_id, holiday_id)
);

CREATE INDEX ix_holiday_calendar_entries_holiday_id ON holiday_calendar_entries (holiday_id);

CREATE TABLE gallery_albums (
    id          SERIAL PRIMARY KEY,
    title       VARCHAR(150) NOT NULL,
    description TEXT,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE gallery_assets (
    id          SERIAL PRIMARY KEY,
    album_id    INTEGER NOT NULL REFERENCES gallery_albums (id) ON DELETE CASCADE,
    media_url   TEXT NOT NULL,
    media_type  VARCHAR(20) NOT NULL,
    uploaded_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX ix_holidays_academic_session_id ON holidays (academic_session_id);
CREATE INDEX ix_gallery_assets_album_id      ON gallery_assets (album_id);

-- =============================================================================
-- Operational modules: Transport / Library / Timetable / Staff (HR)
-- =============================================================================
CREATE TABLE transport_bus_routes (
    id            SERIAL PRIMARY KEY,
    route_name    VARCHAR(100) NOT NULL UNIQUE,
    vehicle_number VARCHAR(20),
    driver_name   VARCHAR(100),
    driver_phone  VARCHAR(20),
    monthly_fee   NUMERIC(10,2) NOT NULL DEFAULT 0.00
);

CREATE TABLE transport_bus_stops (
    id         SERIAL PRIMARY KEY,
    route_id   INTEGER NOT NULL REFERENCES transport_bus_routes (id) ON DELETE CASCADE,
    stop_name  VARCHAR(150) NOT NULL,
    sequence   INTEGER NOT NULL DEFAULT 1,
    CONSTRAINT uq_busstop_route_name UNIQUE (route_id, stop_name)
);

CREATE TABLE student_transport_allocations (
    id                  SERIAL PRIMARY KEY,
    student_id          UUID NOT NULL REFERENCES students (id) ON DELETE CASCADE,
    academic_session_id INTEGER NOT NULL REFERENCES academic_sessions (id) ON DELETE CASCADE,
    route_id            INTEGER NOT NULL REFERENCES transport_bus_routes (id) ON DELETE CASCADE,
    stop_id             INTEGER REFERENCES transport_bus_stops (id) ON DELETE SET NULL,
    is_active           BOOLEAN NOT NULL DEFAULT TRUE,
    CONSTRAINT uq_transport_student_session UNIQUE (student_id, academic_session_id),
    CONSTRAINT ck_transport_session_positive CHECK (academic_session_id > 0)
);

CREATE TABLE library_books (
    id        SERIAL PRIMARY KEY,
    title     VARCHAR(255) NOT NULL,
    author    VARCHAR(150),
    isbn      VARCHAR(20) UNIQUE,
    publisher VARCHAR(150),
    edition   VARCHAR(50)
);

CREATE TABLE library_book_copies (
    id               SERIAL PRIMARY KEY,
    book_id          INTEGER NOT NULL REFERENCES library_books (id) ON DELETE CASCADE,
    accession_number VARCHAR(50) NOT NULL UNIQUE,
    status           VARCHAR(20) NOT NULL DEFAULT 'AVAILABLE',
    CONSTRAINT ck_copy_status CHECK (status IN ('AVAILABLE','ISSUED','MAINTENANCE','LOST'))
);

CREATE TABLE library_issues (
    id            SERIAL PRIMARY KEY,
    book_copy_id  INTEGER NOT NULL REFERENCES library_book_copies (id) ON DELETE CASCADE,
    borrower_type VARCHAR(20) NOT NULL,
    student_id    UUID REFERENCES students (id) ON DELETE SET NULL,
    teacher_id    UUID REFERENCES teachers (id) ON DELETE SET NULL,
    issue_date    DATE NOT NULL,
    due_date      DATE NOT NULL,
    return_date   DATE,
    fine          NUMERIC(8,2) NOT NULL DEFAULT 0.00,
    CONSTRAINT ck_issue_borrower CHECK (
        (borrower_type='STUDENT' AND student_id IS NOT NULL) OR
        (borrower_type='TEACHER' AND teacher_id IS NOT NULL)
    )
);

CREATE TABLE timetable_slots (
    id               SERIAL PRIMARY KEY,
    class_section_id INTEGER NOT NULL REFERENCES class_sections (id) ON DELETE CASCADE,
    day_of_week      INTEGER NOT NULL,
    period_number    INTEGER NOT NULL,
    start_time       TIME,
    end_time         TIME,
    class_subject_id INTEGER REFERENCES class_subjects (id) ON DELETE SET NULL,
    teacher_id       UUID REFERENCES teachers (id) ON DELETE SET NULL,
    CONSTRAINT uq_timetable_slot UNIQUE (class_section_id, day_of_week, period_number),
    CONSTRAINT ck_timetable_day CHECK (day_of_week BETWEEN 1 AND 6)
);

CREATE TABLE staff_departments (
    id              SERIAL PRIMARY KEY,
    department_name VARCHAR(100) NOT NULL UNIQUE,
    description     TEXT
);

CREATE TABLE staff_leaves (
    id                   SERIAL PRIMARY KEY,
    teacher_id           UUID NOT NULL REFERENCES teachers (id) ON DELETE CASCADE,
    leave_type           VARCHAR(30) NOT NULL,
    start_date           DATE NOT NULL,
    end_date             DATE NOT NULL,
    status               VARCHAR(20) NOT NULL DEFAULT 'PENDING',
    reason               TEXT,
    is_paid              BOOLEAN NOT NULL DEFAULT TRUE,
    reviewed_by_user_id  UUID NULL REFERENCES users (id) ON DELETE SET NULL,
    reviewed_at          TIMESTAMPTZ NULL,
    cancelled_by_user_id UUID NULL REFERENCES users (id) ON DELETE SET NULL,
    cancelled_at         TIMESTAMPTZ NULL,
    CONSTRAINT ck_staff_leaves_status CHECK (
        status IN ('PENDING','APPROVED','REJECTED','CANCELLED')
    ),
    CONSTRAINT ck_leave_end_ge_start CHECK (end_date >= start_date)
);

CREATE TABLE IF NOT EXISTS teacher_attendance_logs (
    id              BIGSERIAL PRIMARY KEY,
    teacher_id      UUID NOT NULL REFERENCES teachers (id) ON DELETE CASCADE,
    attendance_date DATE NOT NULL,
    status          VARCHAR(15) NOT NULL,
    remarks         VARCHAR(255),
    CONSTRAINT ck_teacher_attendance_logs_status CHECK (
        status IN ('PRESENT','ABSENT','LATE','EXCUSED','HALF_DAY')
    ),
    CONSTRAINT uq_teacher_attendance_date UNIQUE (teacher_id, attendance_date)
);

CREATE INDEX IF NOT EXISTS ix_teacher_attendance_logs_teacher_id ON teacher_attendance_logs (teacher_id);
CREATE INDEX IF NOT EXISTS ix_teacher_attendance_logs_date ON teacher_attendance_logs (attendance_date);
CREATE INDEX ix_transport_alloc_student   ON student_transport_allocations (student_id);
CREATE INDEX ix_transport_alloc_route     ON student_transport_allocations (route_id);
CREATE INDEX ix_library_copies_book       ON library_book_copies (book_id);
CREATE INDEX ix_library_issues_copy       ON library_issues (book_copy_id);
CREATE INDEX ix_timetable_slots_class     ON timetable_slots (class_section_id);
CREATE INDEX ix_staff_leaves_teacher      ON staff_leaves (teacher_id);
CREATE INDEX ix_staff_leaves_reviewed_by  ON staff_leaves (reviewed_by_user_id);

-- =============================================================================
-- Optional seed: base roles used by the RBAC layer.
-- (seed_admin.py also inserts these on startup, and seeds the permission
--  catalog + grants every permission to the system ADMIN/SUPER_ADMIN roles.)
-- =============================================================================

INSERT INTO roles (role_name, role_label, is_system) VALUES
    ('SUPER_ADMIN', 'Super Administrator', TRUE),
    ('ADMIN',       'System Administrator', TRUE),
    ('TEACHER',     'Teacher', TRUE),
    ('STUDENT',     'Student', TRUE),
    ('PARENT',      'Parent', TRUE)
ON CONFLICT (role_name) DO NOTHING;

-- Example custom staff roles that can ONLY manage specific modules.
-- Custom roles are normally created by the super admin at runtime
-- via /admin/access/roles; these are just convenient bootstrap examples.
INSERT INTO roles (role_name, role_label, is_system) VALUES
    ('FEE_ADMIN',    'Fee Management Admin',     FALSE),
    ('LIB_ADMIN',    'Library Management Admin', FALSE),
    ('SCHOOL_ADMIN', 'School Administrator',     FALSE),
    ('ACCOUNTANT',   'Accountant',               FALSE),
    ('LIBRARIAN',    'Librarian',                FALSE),
    ('SWEEPER',      'Sweeper / Support Staff',  FALSE)
ON CONFLICT (role_name) DO NOTHING;

ALTER TABLE teachers
ADD COLUMN IF NOT EXISTS per_day_leave_deduction NUMERIC(10,2) DEFAULT NULL;
-- User & document RBAC permissions (ADMIN, SUPER_ADMIN, and custom roles only)
INSERT INTO permissions (permission_code, permission_name, category)
VALUES
    ('user:read', 'View user accounts and user documents', 'Users'),
    ('user:write', 'Create, update, and delete user accounts and user documents', 'Users')
ON CONFLICT (permission_code) DO NOTHING;

INSERT INTO role_permissions (role_id, permission_id)
SELECT r.id, p.id
FROM roles r
CROSS JOIN permissions p
WHERE r.role_name IN ('ADMIN', 'SUPER_ADMIN')
  AND p.permission_code IN ('user:read', 'user:write')
ON CONFLICT DO NOTHING;
