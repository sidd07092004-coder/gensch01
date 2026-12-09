# EkDant Public School — Backend

Production-style FastAPI (Python 3.12, async SQLAlchemy 2.0, asyncpg) backend for the
EkDant Public School management system. The data model is normalized to BCNF/4NF over a
PostgreSQL database (44 tables) and exposed through a granular **permission-based RBAC**
REST API covering academics, admissions, fees, payroll, transport, library, timetable,
HR leave, notices, gallery, and a read-only parent/student portal.

> Frontend repo is separate; this repository is the API only.

---

## Table of contents

- [Features](#features)
- [Tech stack](#tech-stack)
- [Project layout](#project-layout)
- [Quick start (development)](#quick-start-development)
- [Fresh database rebuild](#fresh-database-rebuild)
- [Configuration (`.env`)](#configuration-env)
- [Authentication](#authentication)
- [Roles & permissions (RBAC)](#roles--permissions-rbac)
- [Demo accounts](#demo-accounts)
- [API reference](#api-reference)
- [Admissions pipeline](#admissions-pipeline)
- [Academic session lifecycle](#academic-session-lifecycle)
- [Fees & receipts](#fees--receipts)

---

## Features

- **Granular RBAC** — super admin creates custom roles and grants *specific* permission
  codes (e.g. a `FEE_ADMIN` that can only manage fees). System `ADMIN`/`SUPER_ADMIN` roles
  implicitly hold every permission (`*`).
- **Academic sessions** — session activation and data-preserving promotion between sessions.
- **Admissions pipeline** — public application intake with a state machine
  (`APPLIED → UNDER_REVIEW → ACCEPTED → ENROLLED`) and one-click enrollment that auto-creates
  the student + enrollment + login.
- **Parent/student portal** — read-only, permission-guarded views of attendance, report
  cards, fees, timetable, transport, and notices.
- **Fees & receipts** — monthly fee generation, collection against a month, numbered
  receipts (`RCP-YYYY-XXXXXX`) with payment mode and collector tracking.
- **Operational modules** — transport, library, timetable, staff/HR leave, gallery, notices,
  holidays, payroll engine, inventory-ready schema.
- **Security hardening** — JWT auth, fail-fast validated settings (no hardcoded secrets),
  restricted CORS, sanitized error responses (no internal detail leakage).

## Tech stack

| Layer      | Choice                                                     |
|------------|------------------------------------------------------------|
| Framework  | FastAPI + Uvicorn                                          |
| ORM        | SQLAlchemy 2.0 (async) + asyncpg                           |
| Validation | Pydantic v2                                                |
| Database   | PostgreSQL 16 (user-space portable install — no root)      |
| Auth       | JWT (python-jose / pyjwt) + bcrypt-style password hashing  |

## Project layout

```
app/
  api/v1/          # FastAPI routers (admin, auth, parent, student, teacher,
                   #   public_admission_form, notifications, access_control)
  models/          # SQLAlchemy models (44 tables, 1:1 with db/schema.sql)
  schemas/         # Pydantic request/response models
  services/        # fee_cron, payroll_engine, notification_cron, seed_permissions
config/
  settings.py      # validated settings (SECRET_KEY, DATABASE_URL, ...)
  database.py      # async engine/session (reads DATABASE_URL)
  security.py      # hashing + JWT helpers
db/schema.sql      # canonical BCNF/4NF DDL (single source of truth)
main.py            # FastAPI app, CORS, global exception handler
seed_admin.py      # roles + permission catalog + master admin (idempotent)
seed_demo.py       # reference demo data (sessions, classes, users, ...)
rebuild_db.sh      # reproducible DB rebuild from scratch
start_dev.sh       # start user-space PostgreSQL + API
launch_api.sh      # start API only (no --reload)
.env               # secrets / config (see Configuration)
```

## Quick start (development)

Run entirely in your user space — no `sudo`, no system Postgres.

```bash
# 1. Python virtualenv + deps
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt

# 2. Configure secrets (edit .env: SECRET_KEY, SEED_ADMIN_EMAIL, SEED_ADMIN_PASSWORD)
cp .env.example .env 2>/dev/null || edit .env

# 3. Start user-space PostgreSQL (first run initdb's the data dir)
./start_dev.sh db

# 4. Build schema + seed admin + demo data
./rebuild_db.sh

# 5. Run the API (foreground, with reload)
./start_dev.sh api
# or backgrounded without reload:
bash launch_api.sh
```

API is served at `http://127.0.0.1:8000`. Interactive docs at
[http://127.0.0.1:8000/docs](http://127.0.0.1:8000/docs) and
[http://127.0.0.1:8000/redoc](http://127.0.0.1:8000/redoc). OpenAPI spec at
`/openapi.json`.

## Fresh database rebuild

`./rebuild_db.sh` reproducibly resets the entire database:

1. Drops and recreates the `public` schema (removes **all** data).
2. Loads `db/schema.sql` (tables, extension, base roles, example custom roles).
3. Runs `seed_admin.py` (permission catalog + master admin).
4. Runs `seed_demo.py` (reference demo data).

```bash
./rebuild_db.sh
```

## Configuration (`.env`)

The app **fails fast** at import if required variables are missing.

| Variable                   | Required | Description                                  |
|----------------------------|----------|----------------------------------------------|
| `DATABASE_URL`             | yes      | e.g. `postgresql+asyncpg://postgres:qwerty@localhost:5432/ekdant_school_db` |
| `SECRET_KEY`               | yes      | 64+ char random string for JWT signing       |
| `SEED_ADMIN_EMAIL`         | no       | default `admin@ekdant.edu`                    |
| `SEED_ADMIN_PASSWORD`      | yes      | master admin password                        |
| `SEED_ADMIN_PHONE`         | no       | master admin phone                           |
| `JWT_ALGORITHM`            | no       | default `HS256`                              |
| `JWT_EXPIRY_HOURS`         | no       | default `24`                                 |
| `CORS_ORIGINS`             | no       | comma-separated allowed origins              |

## Authentication

`POST /auth/login` with `{"username": "<email>", "password": "..."}` returns a JWT
`access_token` plus the caller's `roles` and `permissions`.

Attach it to protected requests as:

```
Authorization: Bearer <access_token>
```

## Roles & permissions (RBAC)

The system ships these roles:

| Role          | System | Description                                   |
|---------------|--------|-----------------------------------------------|
| `SUPER_ADMIN` | yes    | Everything (`*`); can manage roles/users      |
| `ADMIN`       | yes    | Everything (`*`)                              |
| `TEACHER`     | yes    | Teacher academic workbench + own `/teacher/*` & `/staff/*` |
| `STUDENT`     | yes    | Student portal (read-only)                    |
| `PARENT`      | yes    | Parent portal (read-only, own-child only)     |
| `SCHOOL_ADMIN`| operational | School administration (`holiday:*`, `teacher*`, `student*`, `fee*`, `payroll*`, `staff_leave:*`, no `*`) |
| `ACCOUNTANT`  | operational | `fee:read/:write`, `payroll:read/:write`, `student:read`, `teacher:read`, `dashboard:read` |
| `LIBRARIAN`   | operational | `library:read/:write`, `student:read`, `teacher:read`, `dashboard:read` |
| `SWEEPER`     | operational | Self-service `/staff/*` profile, holidays, attendance, leaves, salary (when login enabled; 0 admin permissions) |
| `FEE_ADMIN`   | custom | `fee:read`, `fee:write`, `dashboard:read`     |
| `LIB_ADMIN`   | custom | `library:read`, `library:write`, `dashboard:read` |

The **super admin** can create arbitrary custom roles and grant any subset of the
permission catalog at runtime via `/admin/access/roles` (custom/operational roles never receive `*` wildcard grants).

### Permission catalog

Each admin endpoint is gated by a specific permission code:

| Code                          | Scope                                       |
|-------------------------------|---------------------------------------------|
| `user:read` / `:write`        | User accounts & user documents              |
| `academic:read` / `:write`    | Classes, sections, class-sections, subjects |
| `academic:session:activate`   | Activate/switch academic session            |
| `academic:promote`            | Promote students between sessions           |
| `timetable:read` / `:write`   | Timetable slots                             |
| `student:read` / `:write`     | Student records & enrollments               |
| `admission:read` / `:review`  | Application listing / review & enroll       |
| `teacher:read` / `:write`     | Staff registry, assignments & departments   |
| `teacher_attendance:read` / `:write` | Common staff attendance logs & bulk submission |
| `staff_leave:read` / `:write` / `:approve` | Common staff leave requests, cancellation & paid/unpaid review |
| `exam:read` / `:write`        | Exam terms & schedules                      |
| `fee:read` / `:write`         | Fee structures, collections, receipts       |
| `payroll:read` / `:write`     | Payroll runs, payouts, adjustments & ledgers |
| `notice:read` / `:write`      | Notices                                     |
| `holiday:read` / `:write`     | Holidays & role-based holiday calendars     |
| `gallery:read` / `:write`     | Gallery albums & media                      |
| `transport:read` / `:write`   | Transport routes & allocations              |
| `library:read` / `:write`     | Library books & issues                      |
| `inventory:read` / `:write`   | Inventory                                   |
| `dashboard:read`              | Dashboard & reports                         |

## Demo accounts

Recreated by `./rebuild_db.sh`.

| Account                  | Role        | Password      |
|--------------------------|-------------|---------------|
| `admin@ekdant.edu`       | SUPER_ADMIN | `qwerty`      |
| `sunitaw@ekdant.edu`     | TEACHER     | `teacher123`  |
| `parent@ekdant.edu`      | PARENT      | `parent123`   |
| `priya.student@ekdant.edu`| STUDENT    | `student123`  |
| `feeadmin@ekdant.edu`    | FEE_ADMIN   | `fee123`      |
| `libadmin@ekdant.edu`    | LIB_ADMIN   | `lib123`      |

Demo student: **Priya Singh** — enrolled in *Class 1-A, session 2026-2027, roll 1*.

## API reference

All endpoints are exposed in `/docs` and `/openapi.json`. Summary by router:

#### Public
| Method | Path                     | Description                   |
|--------|--------------------------|-------------------------------|
| POST   | `/public/admissions/apply`| Submit an admission application |

#### Auth
| Method | Path | Description             |
|--------|------|-------------------------|
| POST   | `/auth/login` | Authenticate, get JWT   |

#### Admin workspace (`/admin`)
- **Academic**: `classes`, `sections`, `class-sections`, `subjects`, `class-subjects`,
  `academic-sessions` (+ activate, enrollments), `promotions`
- **Students**: `students` (+ collect-fee, documents), `enrollments`, `student-attendance`
- **Admissions**: `applications` (+ review, enroll, cancel)
- **Employees & Admins**: `teachers` (+ `link-existing`, assign-class, assign-subject, `holiday-calendar`, documents), `admins` (+ activate)
- **Staff Attendance**: `teacher-attendance` (+ `bulk`, `summary`, optional `limit`/`offset` pagination, per-employee holiday calendar validation)
- **Exams**: `exam-terms`, `exam-schedules`
- **Fees**: `fee-structures`, `fee-adjustments`, `fees/status-dashboard`, `fees/receipts`
- **Payroll**: `payroll/run`, `payroll/summary` (filterable by `staff_type`/`designation`/`employee_id`/`status`), `payroll/ledger/{id}`, `payroll/payout`, `payroll/adjustment`, `payroll/history/{id}`
- **Dashboard**: `dashboard/stats`, `dashboard/attendance-report`, `dashboard/fee-collection-report`
- **Transport**: `transport/routes`, `transport/stops`, `transport/allocations`
- **Library**: `library/books`, `library/copies`, `library/issues` (+ return)
- **Timetable**: `timetable/slots`
- **HR/Staff**: `rstaff/departments`, `rstaff/leaves` (+ `review`, `DELETE` soft cancellation)
- **Notices**: `publish`, `notices`, `notifications/maintenance`
- **Holidays & Holiday Calendars**: `holidays` (validated against `AcademicSession.start_date..end_date`), `holiday-calendars` (+ `/{id}/holidays/{holiday_id}`, `/{id}/holidays`)
- **Gallery**: `gallery/albums`, `gallery/album`, `gallery/album/{id}/image`, `.../video`, `gallery/assets/{id}`
- **Access control**: `access/roles`, `access/permissions`, `access/users` (+ roles), `access/parent-links`
- **Accounting**: `accounting/trigger-monthly-fees`

#### Common Staff Self-Service (`/staff`) — active `TEACHING` and `NON_TEACHING` employees
`profile`, `holidays` (resolved from active compatible calendar or legacy fallback), `my-attendance`, `leaves` (`GET`/`POST`/`PATCH /{id}/cancel`/`DELETE /{id}`), `my-salary-history`.

See [docs/frontend-backend-handoff.md](docs/frontend-backend-handoff.md) for the complete 249-operation API contract, request/response schemas, RBAC matrix, and business rules.

#### Parent portal (`/parent/portal`) — read-only, own-child only
`my-children`, `child/{student_id}/profile`, `/attendance`, `/report-card`, `/fees`,
`/timetable`, `/transport`, `/notices`.

#### Student portal (`/student/portal`) — read-only
`profile`, `my-enrollments`, `attendance`, `attendance/history`, `fees/statement`,
`fees/ledger`, `report-card`, `my-performance-logs`.

#### Teacher workbench (`/teacher`)
`profile`, `my-class-sections`, `my-classroom`, `my-subjects`, `attendance`,
`classroom-attendance-history`, `diary`, `grades`, `performance-logs`, `exam-terms`,
`exam-schedules`, `students/{enrollment_id}/performance-history`, `students/{enrollment_id}/report-card`.

#### Notifications / misc
`/notifications/active`, `/notifications/role/{role}`, `/holidays`, `/gallery/public`.

## Admissions pipeline

1. **Public** `POST /public/admissions/apply` → status `APPLIED`.
2. **Admin** `PATCH /admin/applications/{id}/review` drives transitions through a strict
   state machine:
   ```
   APPLIED ──► UNDER_REVIEW ──► ACCEPTED ──► ENROLLED
                    │  │            │
                    │  └──► WAITLISTED ──► ACCEPTED / REJECTED / WITHDRAWN
                    └────► REJECTED / WITHDRAWN
   ```
   Invalid jumps are rejected with a `400` listing the allowed transitions.
3. **Enroll** `POST /admin/applications/{id}/enroll` (only from `ACCEPTED`) auto-creates the
   `Student`, an `ACTIVE` enrollment in the requested class-section (roll uniqueness
   enforced), links `admitted_student_id`, and flips status to `ENROLLED`. It can also
   provision a login account for the new student.

## Academic session lifecycle

- Sessions are created via `/admin/academic-sessions`.
- `POST /admin/academic-sessions/{id}/activate` sets `is_current` and **preserves** existing
  data (data-preserving switch, not a wipe).
- `POST /admin/promotions` moves students between sessions: old enrollment becomes
  `PROMOTED`, a new `ACTIVE` enrollment is created in the target class-section.
- The schema stores class-sections per session, so the same class+section can exist in
  multiple academic years.

## Fees & receipts

- `POST /admin/accounting/trigger-monthly-fees` generates a `student_monthly_fee_status` row
  per active enrollment for a given month (optional `?month=YYYY-MM`).
- `PUT /admin/students/{student_id}/collect-fee` collects a payment for a month
  (`?month=YYYY-MM`), guarding against over-payment, and creates a `FeeReceipt`
  (`RCP-YYYY-XXXXXX`) recording `payment_mode` (`CASH|UPI|CARD|BANK_TRANSFER|CHEQUE`),
  amount, collector, and remarks. It also writes a fee-ledger adjustment.
- `GET /admin/fees/receipts` and `GET /admin/fees/receipts/{id}` list/retrieve receipts,
  filterable by `student_id`, `receipt_number`, `month_year`.

---

## API Testing

Run automated unit and PostgreSQL 17 integration tests **only against isolated disposable test databases** (never point `TEST_DATABASE_URL` at production):

```bash
export TEST_DATABASE_URL="postgresql+asyncpg://postgres:postgres@localhost:5432/ekdant_test"
python3 -m unittest discover -s tests -v
```

Targeted suites in `tests/`:
- `test_phase1_staff_foundation.py` — Unified `teachers` staff registry & constraints
- `test_phase2_onboarding_rbac.py` — Teaching/non-teaching onboarding, non-login activation, operational RBAC
- `test_phase3_attendance_leave_self_service.py` — Staff attendance, leaves, `/staff/*`, soft `DELETE` cancellation
- `test_phase4a_schema_foundation.py` / `test_phase4b_leave_pay_audit.py` / `test_phase4c_universal_payroll.py` / `test_phase4d_release_verification.py` — Decimal payroll engine, FIFO settlements, ledger composite FKs, concurrency, reconciliation
- `test_phase5a_holiday_calendar_foundation.py` / `test_phase5b_holiday_calendars_and_migration_safety.py` / `test_phase5c_holiday_calendar_integration.py` — Role-based holiday calendars, migration safety, attendance/payroll/self-service resolution

## Support

This is a reference/demo backend. For questions, open an issue in this repository.

## License

Provided as reference material; no explicit license is applied.
