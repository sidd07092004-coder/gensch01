# School Management System — Backend Implementation Handoff for Frontend Developer

**Repository reviewed:** `sidd07092004-coder/gensch01`  
**Branch reviewed:** `main`  
**Review date:** 9 December 2026  
**Purpose:** Explain the backend changes already implemented, the workflows they support, and what the existing frontend needs to update. This is a developer-to-developer handoff, not an AI coding prompt.

> **Important status note:** The backend source currently contains the Staff, Attendance, Leave, Payroll, and Holiday Calendar work described below. Holiday Calendar CRUD and employee assignment are implemented, but Phase 5C (using each employee's assigned calendar inside attendance and payroll calculations) is still pending. Do not present that integration as complete yet.

---

## 1. Why the backend was changed

The earlier application was largely teacher-centric. Employee records, attendance, leave, and salary logic were designed around teachers, which made it difficult to support operational/non-teaching employees such as accountants, librarians, office staff, and sweepers in the same HR workflow.

The backend has therefore been extended so that **teaching and non-teaching employees share one employee registry and common HR/payroll workflows**, while academic teacher features remain restricted to teaching staff.

The key design decision is:

- We did **not** create a second `staff` database table.
- The existing `teachers` table and `Teacher` SQLAlchemy model are reused as the common employee registry for backward compatibility.
- Every employee has a `staff_type`: `TEACHING` or `NON_TEACHING`.
- The `teachers.id` remains a one-to-one foreign key to `users.id`, preserving existing relationships to attendance, leave, salary, assignments, and other records.
- Parent and Student accounts remain separate and cannot be converted into employee profiles through employee onboarding.

This means the frontend should use the word **Employee/Staff** in the user interface where the feature applies to both types, but it must continue calling the existing backend paths such as `/admin/teachers` where those are the actual API contracts.

## 2. The new data model in simple terms

There are two related records for a login-enabled employee:

| Record | What it stores |
|---|---|
| `users` | Login identity: email, password hash, phone, active login state, roles |
| `teachers` | Employee profile: employee code, staff type, designation, joining/leaving dates, salary, employment status, holiday calendar assignment |

The `teachers.id` value is the same ID as the linked `users.id`.

### Employee types

| `staff_type` | Meaning | Academic teacher access |
|---|---|---|
| `TEACHING` | Teacher / instructor | Allowed only with the TEACHER role and an active employee profile |
| `NON_TEACHING` | Operational/support employee | Not allowed |

### Important status distinction

Do not mix these two fields in the frontend:

- `Teacher.status`: employment state — `ACTIVE`, `SUSPENDED`, or `LEFT`.
- `User.is_active` (exposed on the employee response as `is_active`): whether the login account is active.

A non-login non-teaching employee can have `Teacher.status = ACTIVE` while `is_active = false`. That employee is still an active employee for HR records, but cannot log in.

### Employee fields exposed by the response

The current `TeacherResponse` includes fields such as:

- `id`, `employee_code`, `staff_type`, `designation`
- `first_name`, nullable `last_name`, nullable `date_of_birth`, `gender`
- `joining_date`, `leaving_date`, `qualification`
- `base_salary`, `per_day_leave_deduction`, `unpaid_salary_balance`
- `status`, `email`, `phone_number`, `is_active`, `roles`
- profile/document URLs

Frontend TypeScript types must make `last_name`, `date_of_birth`, `designation`, `leaving_date`, `qualification`, and relevant URLs nullable/optional as defined by the API. Do not assume last name or date of birth is always present.

---

## 3. Implementation completed so far — phase-by-phase history

### Phase 1 — Common Employee Registry Foundation

**What changed**

- Added `staff_type` to the existing `teachers` table, with `TEACHING` as the default for existing rows.
- Added `designation`.
- Made `last_name` and `date_of_birth` nullable to support employees who do not have those details.
- Added database validation for `TEACHING` / `NON_TEACHING` and relevant indexes.
- Preserved the existing Teacher model and its foreign-key relationships; no new Staff table was introduced.

**Frontend impact**

- Add the `staff_type` field to employee forms, tables, filters, and profiles.
- Existing teacher records should display as `TEACHING` by default after the migration.
- Do not require last name or date of birth for every employee.

### Phase 2 — Employee Onboarding and Role-Based Access

**What changed**

- `POST /admin/teachers` now supports both employee types.
- Employee onboarding can create a login-enabled or non-login employee, subject to staff-type rules.
- Added `POST /admin/teachers/link-existing` to attach an existing eligible user account to an employee profile without creating a duplicate user.
- Added operational roles: `SCHOOL_ADMIN`, `ACCOUNTANT`, `LIBRARIAN`, and `SWEEPER`.
- Operational roles are custom/non-system roles and must not receive wildcard (`*`) permission access.
- Role assignment is validated against the permissions of the administrator performing the action.
- Parent and Student accounts cannot be converted into employees.
- Only a Super Admin can link or modify an existing Admin/Super Admin account as an employee.

**Onboarding rules**

1. **Teaching employee:** `login_enabled` must be true; a valid email and password are required. The backend ensures the TEACHER system role is present.
2. **Non-teaching employee without login:** send `login_enabled: false` and do not send email/password/portal roles. The backend creates an internal placeholder identity with login disabled; the employee profile itself remains active.
3. **Non-teaching employee with login:** send `login_enabled: true`, a valid email/password, and at least one permitted operational `role_id`.
4. A `.invalid` email is not accepted for a login-enabled account.

**Frontend impact**

- Build a single employee creation experience with a Staff Type selector.
- Show email/password and login fields conditionally.
- Load available roles from the backend; do not hardcode role IDs.
- For non-login employees, explain that they will exist in HR/attendance/payroll records but cannot sign in.

### Phase 2.1 — Staff-Type Transition and Role Synchronization

**What changed**

- Changing an employee from `TEACHING` to `NON_TEACHING`, or vice versa, is validated by the backend.
- The frontend must send an explicit `role_ids` list when changing staff type for a login-enabled employee.
- A non-teaching employee cannot be assigned the TEACHER role.
- A teaching employee must keep the TEACHER role and must have portal login enabled.
- A teaching employee with existing class, subject, or timetable assignments cannot be converted to non-teaching until those teaching assignments are addressed.
- Existing Admin/Super Admin roles are protected and cannot be casually removed through employee role updates.

**Frontend impact**

- Staff Type changes should be treated as a controlled workflow, not a simple dropdown save.
- Ask the administrator to review the new role assignment before submitting.
- Display the backend validation message if active teaching assignments prevent conversion.

### Phase 2.2 — Enable Login for a Previously Non-Login Employee

**What changed**

- A non-login employee can later be enabled for portal access.
- Enabling login requires a valid non-`.invalid` email, password, and explicit `role_ids`.
- The profile and role changes are applied atomically by the backend.
- Non-login employees cannot be assigned portal roles until login is enabled.

**Frontend impact**

- Provide an explicit **Enable Login** action in the employee profile/edit screen.
- Collect valid email, password, and role selection.
- Do not set `is_active = true` directly from the frontend; use the employee update API and let the backend validate the transition.

### Phase 3 — Common Attendance, Leave, and Staff Self-Service

**What changed**

- Existing staff attendance and leave tables/services now work with both employee types through the shared `teachers` registry.
- Added filters for staff type and designation and employee status where relevant.
- Added attendance summary support.
- Added common employee self-service routes under `/staff`.
- Existing teacher academic routes remain separate and restricted to teaching employees.
- Holiday checks exist for staff attendance using the current legacy staff-type holiday rules.

**Frontend impact**

- The attendance and leave admin screens should use one employee dataset, not separate teacher/non-teacher data models.
- Display the employee name, code, staff type, and designation alongside attendance records.
- The common employee portal should use `/staff/*` routes.

### Phase 3.1 — Leave Cancellation Through DELETE

**What changed**

- Added `DELETE /staff/leaves/{leave_id}` for an employee's own pending leave.
- Added `DELETE /admin/rstaff/leaves/{leave_id}` for an administrator to cancel a pending leave.
- These DELETE operations are **soft cancellations**: the leave row remains in the database and its status becomes `CANCELLED`.
- Existing PATCH cancellation endpoints remain supported.
- Attendance DELETE remains a real attendance-row deletion.

**Frontend impact**

- A Delete/Cancel action on a leave request must not be described as permanently deleting the record.
- Confirm before cancellation and refresh the leave list after success.
- A leave can only be cancelled while it is `PENDING`; finalized requests are rejected by the backend.

### Phase 4A — Payroll and Leave Audit Schema Foundation

**What changed**

- Added paid/unpaid classification and reviewer/cancellation audit fields to staff leave records.
- Added paid and adjusted amounts, paid timestamp, and `PARTIAL` payout status to salary history.
- Added ledger source and creator fields.
- Added the `salary_history_settlements` allocation table.
- Existing ledger entries are tagged `LEGACY` instead of being incorrectly treated as newly-created manual entries.
- Monetary storage and processing use `Decimal` rather than binary floating-point arithmetic.

**Frontend impact**

- Salary history now has settlement information, not just a single processed/unprocessed flag.
- Display `paid_amount`, `adjusted_amount`, and `payout_status` where available.
- Do not infer that an old `PROCESSED` record was actually paid in full; legacy paid amounts were deliberately not fabricated.

### Phase 4B — Paid/Unpaid Leave Classification and Audit

**What changed**

Default leave classification is resolved by the backend:

| Leave type | Default |
|---|---|
| `CASUAL` | Paid |
| `SICK` | Paid |
| `ANNUAL` | Paid |
| `EARNED` | Paid |
| `UNPAID` | Unpaid |

- The backend sets the default `is_paid` value when the request is created.
- An authorized approver can override the classification during review if the API permits it.
- Review actor/time and cancellation actor/time are stored.
- Historical backfill only classifies eligible known leave types and preserves reviewed overrides; unknown legacy values are surfaced for review.

**Frontend impact**

- Do not let employees choose or spoof `is_paid` in their leave request payload.
- Display the backend-returned `is_paid` value.
- On the admin review screen, show the paid/unpaid decision only where the reviewer is authorized to change it.

### Phase 4C — Universal Payroll Engine

**What changed**

- Payroll now processes teaching and non-teaching employees from the shared employee registry.
- Monthly compensation supports joining/leaving date proration using the actual number of calendar days in the month.
- The payroll engine considers attendance, approved leave, applicable legacy holidays, manual adjustments, and existing outstanding balances.
- Decimal arithmetic with `ROUND_HALF_UP` is used for money.
- Payroll periods are protected against concurrent duplicate execution.
- Payouts and manual deductions are allocated FIFO against salary-history periods, with partial settlements and carry-forward of unallocated amounts.

**Calculation rules implemented in the engine**

- Joining/leaving proration is based on actual calendar days; dates within the employment period are inclusive.
- Employees who leave during a period can receive the prorated final period.
- Suspended employees are excluded from a new monthly payroll run; eligible already-earned outstanding balances remain part of the settlement picture.
- Applicable holiday dates do not create absence deductions.
- Approved paid leave does not create a deduction.
- Approved unpaid leave creates a one-day deduction for each covered day and is not double-counted with an ABSENT record.
- Attendance deduction weights: `ABSENT = 1 day`, `HALF_DAY = 0.5 day`; `LATE`, `EXCUSED`, and unmarked days do not create an automatic absence deduction.
- A custom per-day deduction rate, when configured, takes priority; otherwise the rate is derived from base salary divided by the actual days in the month. Automatic deductions are capped at prorated gross salary.
- Manual `BONUS` / `CREDIT_BASE` increases the employee balance; `DEDUCTION` reduces it. The same deduction must not be applied twice.
- Payouts are allocated oldest outstanding period first (FIFO); partial payments are supported.

**Frontend impact**

- The frontend must not calculate payroll totals itself. Submit the payroll run request and display the amounts returned by the backend.
- Prevent accidental repeated payout submissions (disable the submit control while a request is in flight and refresh balances after success).
- Make partial and pending balances visible.

### Phase 4C.1 — Ledger and Settlement Integrity

**What changed**

- Added composite ownership constraints so a salary ledger row or settlement cannot reference another employee's salary history.
- Database constraints validate settlement type, ownership, and allocation capacity.
- The financial invariant verifier distinguishes legacy rows from post-cutover movements.

**Frontend impact**

- Never allow the UI to select a salary history row belonging to another employee when processing payout/adjustment.
- Use the employee's own `teacher_id` consistently in payroll API requests. In this API, `teacher_id` is the employee registry ID even for non-teaching staff.

### Phase 4D — Regression and Release-Readiness Verification

**What changed / was reported**

- Payroll/attendance/leave and migration regression checks were run against isolated PostgreSQL test fixtures.
- Concurrency and financial-invariant scenarios were included.
- Historical payroll reconciliation remained read-only/dry-run; no historical salary values or production balances were rewritten.

**Verification note**

The previous implementation report recorded 54 passing tests through Phase 5B. That test suite was not re-run as part of preparing this handoff document; run the current test suite against a disposable test database before release.

### Phase 5A — Holiday Calendar Database Foundation

**What changed**

- Added `holiday_calendars` and `holiday_calendar_entries`.
- Added nullable `teachers.holiday_calendar_id`.
- Calendar targets are `TEACHING`, `NON_TEACHING`, or `ANY`.
- Holiday applicability supports `ALL`, `STUDENT`, `TEACHER`, and `STAFF`.
- Calendar assignment is optional. Existing employees are not automatically assigned.
- Existing holidays and employee rows are preserved.

### Phase 5A.1 — Migration Re-run Safety

**What changed**

- Hardened the baseline migration's legacy holiday uniqueness/deduplication guard.
- The migration checks whether the newer uniqueness constraint already exists before attempting legacy deduplication, preventing valid holiday rows from being removed on a repeat run.

### Phase 5B — Holiday Calendar Management APIs

**What changed**

- Added calendar create/list/detail/update/deactivate endpoints.
- Added linking/unlinking of STAFF-targeted holiday entries.
- Added employee calendar assignment lookup and update endpoints.
- Assignment validates that the selected calendar is active and compatible with the employee's staff type.
- Deactivation is blocked while active employees remain assigned.
- Assigning `null` removes the assignment and restores legacy staff-type holiday fallback behavior.
- Holiday dates must be within the selected academic session.

**Frontend impact**

- Build the Holiday Calendar administration screen and employee-level assignment UI now.
- Show `assignment_status`, target staff type, assigned calendar name/code, and linked holiday count.
- Do not auto-assign a calendar from the frontend.

### Phase 5C — Still Pending

Calendar assignment is currently stored and managed, but the current source still uses the legacy staff-type holiday resolver for attendance and payroll:

- Staff attendance calls the legacy `get_blocking_holiday(...)` helper.
- Payroll currently loads legacy `ALL` / `TEACHER` holidays and chooses them by staff type.
- The common `/staff/holidays` view also uses the legacy staff-type listing.
- The current calendar assignment (`teachers.holiday_calendar_id`) and `holiday_calendar_entries` are not yet the source of truth for those calculations.

**This is the next backend integration task.** Once Phase 5C is complete, re-check the final API behaviour and update the frontend display if the employee holiday view changes.

### Phase 5D — Final Integration / Release Audit

After Phase 5C, the remaining release work is a final end-to-end regression of employee onboarding, RBAC, staff attendance, leave, payroll, holiday calendars, migration ordering, and frontend/API compatibility. It must use isolated test infrastructure. Production migrations and deployment require a separately approved release operation.

---

## 4. Main workflows to understand

### Workflow A — Create a Teaching Employee

1. Admin opens Employee Management.
2. Select `TEACHING`.
3. Enable login (mandatory for teaching employees).
4. Enter employee code, first name, optional last name/date of birth, designation, joining date, salary, valid email, and password.
5. Submit `POST /admin/teachers`.
6. Backend creates the user and employee profile, assigns the TEACHER role, and returns `TeacherResponse`.
7. Employee can use teacher academic pages only while the employee profile is `ACTIVE` and the TEACHER role is present.

### Workflow B — Create a Non-Teaching Employee Without Login

1. Admin selects `NON_TEACHING`.
2. Disable login.
3. Do not provide email/password or portal role IDs.
4. Submit `POST /admin/teachers`.
5. Backend creates an employee profile with an internal placeholder user identity, `User.is_active = false`, and no portal roles.
6. Employee remains visible in employee, attendance, leave, and payroll admin screens; they cannot sign in.

### Workflow C — Create a Login-Enabled Non-Teaching Employee

1. Admin selects `NON_TEACHING` and enables login.
2. Enter valid email/password.
3. Choose one or more permitted operational roles.
4. Submit `POST /admin/teachers` with `role_ids`.
5. Backend rejects TEACHER, Parent, Student, Admin/Super Admin, wildcard, or permissions the acting admin does not have.
6. On success, the employee may sign in and can access only modules allowed by assigned role permissions.

### Workflow D — Link an Existing User to an Employee

1. Admin searches/selects an existing user.
2. Enter employee profile details and choose staff type/role IDs.
3. Submit `POST /admin/teachers/link-existing`.
4. Backend reuses the selected user's ID; it does not create a second login account.
5. Parent/Student users or accounts already linked to an employee are rejected.
6. Linking/modifying an Admin/Super Admin profile requires Super Admin authority.

### Workflow E — Staff-Type Change

1. Open employee profile.
2. Select the new staff type and select the intended roles.
3. Send both `staff_type` and explicit `role_ids` in the update request.
4. Backend validates active academic assignments, holiday calendar compatibility, login state, and roles.
5. If validation fails, show the returned message and let the administrator correct the assignments before retrying.

### Workflow F — Daily Staff Attendance

1. Admin opens Staff Attendance.
2. Select a date and optionally filter employees by staff type/designation.
3. Mark `PRESENT`, `ABSENT`, `LATE`, `EXCUSED`, or `HALF_DAY`.
4. Submit one record using `/admin/teacher-attendance`, or a group using `/admin/teacher-attendance/bulk`.
5. Backend validates employee existence, status, joining/leaving dates, holiday rules, and duplicates.
6. Use `/admin/teacher-attendance` GET and `/admin/teacher-attendance/summary` to show records and summaries.

### Workflow G — Employee Leave and Approval

1. Employee submits leave from `/staff/leaves` with leave type, date range, and reason.
2. Backend validates employment dates and overlapping pending/approved leave, calculates the default `is_paid`, and creates a `PENDING` request.
3. Admin views `/admin/rstaff/leaves`, optionally filtering by staff type, designation, employee, status, and date range.
4. Admin reviews with `PATCH /admin/rstaff/leaves/{id}/review`, changing status to `APPROVED` or `REJECTED`; an authorized reviewer may supply `is_paid` override.
5. Employee can cancel only a pending leave. Cancellation changes status to `CANCELLED` and stores cancellation actor/time.
6. The row remains available in history; it is not physically deleted.

### Workflow H — Monthly Payroll and Payout

1. Admin checks `/admin/payroll/summary` and filters by staff type, designation, employee, or employment status.
2. Admin runs payroll using `POST /admin/payroll/run` with `{ "year": 2026, "month": 12 }` (replace with the intended period).
3. Backend calculates salary, proration, eligible attendance/leave deductions, and net amount. A period lock prevents concurrent duplicate execution; existing employee-period rows are skipped/rejected according to engine safeguards.
4. Admin reviews `/admin/payroll/history/{teacher_id}` and `/admin/payroll/ledger/{teacher_id}`.
5. Admin may post a manual adjustment at `/admin/payroll/adjustment` (types: `CREDIT_BASE`, `BONUS`, `DEDUCTION`) or a payout at `/admin/payroll/payout`.
6. Backend allocates payouts/deductions FIFO and updates the employee outstanding balance and payout status.
7. Frontend refreshes the summary/history/ledger after each financial action.

### Workflow I — Configure Holiday Calendars

1. Admin creates a calendar with code, name, description, and target staff type.
2. Admin creates a holiday with `applicable_to = STAFF` using the existing `/admin/holidays` API.
3. Admin links that holiday to a calendar.
4. Admin assigns the calendar to an employee using `/admin/teachers/{teacher_id}/holiday-calendar`.
5. If the employee is unassigned, the backend reports a null calendar assignment and legacy fallback remains in force.
6. Do not assume this assignment currently affects attendance/payroll calculations; that is Phase 5C.

---

## 5. API endpoints affected by the new work

The API paths below are taken from the current source. The router prefixes matter: admin routers use `/admin`, while staff self-service uses `/staff`.

### 5.1 Authentication

| Method | Endpoint | Use |
|---|---|---|
| `POST` | `/auth/login` | Login with `username` (email or phone) and `password`; returns `access_token`, `token_type`, and primary `role` |
| `POST` | `/auth/change-password` | Change current user's password |
| `GET` | `/auth/public-key` | RSA public key metadata used by the credential submission flow |

Protected API calls use `Authorization: Bearer <access_token>`.

The login response exposes a primary role, not a complete permission matrix. The frontend should not assume the login response alone contains all permissions.

### 5.2 Employee Management

| Method | Endpoint | Permission | Use |
|---|---|---|---|
| `POST` | `/admin/teachers` | `teacher:write` | Create teaching/non-teaching employee |
| `POST` | `/admin/teachers/link-existing` | `teacher:write` | Link an existing eligible user to an employee profile |
| `GET` | `/admin/teachers` | `teacher:read` | List employees; supports `status`, `staff_type`, `designation` |
| `GET` | `/admin/teachers/{teacher_id}` | `teacher:read` | Employee detail |
| `POST` / `PUT` | `/admin/teachers/{teacher_id}` | `teacher:write` | Update employee profile/login/roles |
| `DELETE` | `/admin/teachers/{teacher_id}` | `teacher:write` | Deactivate employee: sets employment status to `LEFT`, fills leaving date if absent, and disables user login; it is not a hard delete |

**Important contract details**

- The employee resource is still called `teacher` in the endpoint and ID fields for backward compatibility.
- Use the employee ID from the `TeacherResponse.id` field as `teacher_id` in attendance/leave/payroll requests.
- The API currently does not expose a separate `/admin/employees` resource.

### 5.3 Admin Staff Attendance

| Method | Endpoint | Permission | Use |
|---|---|---|---|
| `POST` | `/admin/teacher-attendance` | `teacher_attendance:write` | Create or update attendance for one employee/date |
| `POST` | `/admin/teacher-attendance/bulk` | `teacher_attendance:write` | Bulk attendance for mixed employee types |
| `GET` | `/admin/teacher-attendance` | `teacher_attendance:read` | List/filter attendance |
| `GET` | `/admin/teacher-attendance/summary` | `teacher_attendance:read` | Attendance summary and per-employee breakdown |
| `PUT` | `/admin/teacher-attendance/{attendance_id}` | `teacher_attendance:write` | Update attendance entry |
| `DELETE` | `/admin/teacher-attendance/{attendance_id}` | `teacher_attendance:write` | Permanently delete attendance entry |

GET filters include `teacher_id` / `employee_id`, `staff_type`, `designation`, `status` (attendance status), `employee_status` (employment status), `start_date`, and `end_date`.

Attendance statuses: `PRESENT`, `ABSENT`, `LATE`, `EXCUSED`, `HALF_DAY`.

Do not confuse the `status` filter (daily attendance) with `employee_status` (ACTIVE/SUSPENDED/LEFT). A duplicate employee/date record is handled by the backend upsert/uniqueness logic. Bulk submission validates the group before committing.

### 5.4 Common Employee Self-Service

These routes work with an active TEACHING or NON_TEACHING employee profile, subject to the backend's authentication/profile checks.

| Method | Endpoint | Use |
|---|---|---|
| `GET` | `/staff/profile` | Current employee profile |
| `GET` | `/staff/holidays` | Current legacy holiday list; optional `academic_session_id` |
| `GET` | `/staff/my-attendance` | Own attendance; optional `start_date`, `end_date` |
| `GET` | `/staff/leaves` | Own leave requests; optional `status` or `status_filter` |
| `POST` | `/staff/leaves` | Submit own leave request |
| `PATCH` | `/staff/leaves/{leave_id}/cancel` | Cancel own pending leave |
| `DELETE` | `/staff/leaves/{leave_id}` | Same soft-cancellation behaviour for own pending leave |
| `GET` | `/staff/my-salary-history` | Own salary summary, ledger transactions, and salary periods |

The employee leave request body uses `leave_type`, `start_date`, `end_date`, and `reason`. Do not send a user-selected `is_paid` value when applying for leave.

### 5.5 Admin Staff Leave Management

| Method | Endpoint | Permission | Use |
|---|---|---|---|
| `POST` | `/admin/rstaff/leaves` | `staff_leave:write` | Admin-created leave request for an employee; new requests start `PENDING` |
| `GET` | `/admin/rstaff/leaves` | `staff_leave:read` | List and filter all employee leave requests |
| `PATCH` | `/admin/rstaff/leaves/{leave_id}/review` | `staff_leave:approve` | Approve/reject pending request; optional paid/unpaid override |
| `DELETE` | `/admin/rstaff/leaves/{leave_id}` | `staff_leave:write` | Soft-cancel pending request and record cancellation audit |

Admin GET filters include `staff_type`, `designation`, `employee_id` (legacy alias `teacher_id` also accepted), `status`, `start_date`, and `end_date`.

Leave statuses: `PENDING`, `APPROVED`, `REJECTED`, `CANCELLED`.

### 5.6 Payroll

| Method | Endpoint | Permission | Use |
|---|---|---|---|
| `POST` | `/admin/payroll/run` | `payroll:write` | Run a monthly payroll period; body `{ "year": 2026, "month": 12 }` |
| `GET` | `/admin/payroll/summary` | `payroll:read` | Employee salary/outstanding summary; filters include `staff_type`, `designation`, `employee_id`, `status` |
| `GET` | `/admin/payroll/history/{teacher_id}` | `payroll:read` | Salary periods; optional `payout_status`, `start_date`, `end_date` |
| `GET` | `/admin/payroll/ledger/{teacher_id}` | `payroll:read` | Ledger entries; optional `transaction_type`, `source`, `start_date`, `end_date` |
| `POST` | `/admin/payroll/payout` | `payroll:write` | Record payout |
| `POST` | `/admin/payroll/adjustment` | `payroll:write` | Record bonus/credit/deduction adjustment |
| `PUT` | `/admin/payroll/ledger/{entry_id}` | `payroll:write` | Edit ledger metadata only (`transaction_date`, `description`) |
| `PUT` | `/admin/payroll/history/{entry_id}` | `payroll:write` | Verify/synchronize payout status against settlement amounts; inconsistent overrides are rejected |

Payout request fields: `teacher_id`, positive `amount`, `transaction_date`, optional `description`.

Adjustment request fields: `teacher_id`, `transaction_type` (`CREDIT_BASE`, `BONUS`, `DEDUCTION`), positive `amount`, `transaction_date`, optional `description`.

Payout states: `PENDING`, `PARTIAL`, `PROCESSED`. Ledger sources include `LEGACY`, `AUTO_PAYROLL`, `MANUAL`, and `PAYOUT`.

### 5.7 Holiday Management and Calendars

Existing school holiday CRUD:

| Method | Endpoint | Permission | Use |
|---|---|---|---|
| `POST` | `/admin/holidays` | `holiday:write` | Create holiday within an academic session |
| `GET` | `/admin/holidays` | `holiday:read` | List holidays |
| `PUT` | `/admin/holidays/{holiday_id}` | `holiday:write` | Update holiday |
| `DELETE` | `/admin/holidays/{holiday_id}` | `holiday:write` | Delete holiday |

Holiday applicability values: `ALL`, `STUDENT`, `TEACHER`, `STAFF`.

Holiday Calendar APIs:

| Method | Endpoint | Permission | Use |
|---|---|---|---|
| `POST` | `/admin/holiday-calendars` | `holiday:write` | Create calendar |
| `GET` | `/admin/holiday-calendars` | `holiday:read` | List calendars; filters `target_staff_type`, `is_active`, `search` |
| `GET` | `/admin/holiday-calendars/{calendar_id}` | `holiday:read` | Calendar detail and linked holidays |
| `PUT` | `/admin/holiday-calendars/{calendar_id}` | `holiday:write` | Update metadata, target, or active state |
| `DELETE` | `/admin/holiday-calendars/{calendar_id}` | `holiday:write` | Soft-deactivate calendar; may return `409` if active employees are still assigned |
| `POST` | `/admin/holiday-calendars/{calendar_id}/holidays/{holiday_id}` | `holiday:write` | Link a STAFF holiday to a calendar |
| `DELETE` | `/admin/holiday-calendars/{calendar_id}/holidays/{holiday_id}` | `holiday:write` | Unlink holiday association (does not delete the holiday itself) |
| `GET` | `/admin/holiday-calendars/{calendar_id}/holidays` | `holiday:read` | List linked holidays; optional `academic_session_id` |
| `GET` | `/admin/teachers/{teacher_id}/holiday-calendar` | `holiday:read` | View an employee's calendar assignment |
| `PUT` | `/admin/teachers/{teacher_id}/holiday-calendar` | `holiday:write` | Assign/unassign calendar; body `{ "holiday_calendar_id": 12 }` or `null` |

Calendar target values: `TEACHING`, `NON_TEACHING`, `ANY`. Only holidays whose `applicable_to` is `STAFF` can be linked to a calendar. Assignments must be compatible with employee staff type. Passing `holiday_calendar_id: null` unassigns the calendar.

### 5.8 Access Control / Roles

| Method | Endpoint | Access | Use |
|---|---|---|---|
| `GET` | `/admin/access/permissions` | Admin | Read permission catalog |
| `GET` | `/admin/access/roles` | Admin | Read roles and their permissions |
| `POST` | `/admin/access/roles` | Super Admin | Create custom role |
| `PUT` | `/admin/access/roles/{role_id}` | Super Admin | Update custom role and permission set |
| `DELETE` | `/admin/access/roles/{role_id}` | Super Admin | Delete custom role; system roles cannot be deleted |
| `GET` | `/admin/access/users` | Admin | List users and assigned roles/permissions |
| `GET` | `/admin/access/users/{user_id}` | Admin | Read one user's access details |

Operational role names are not a substitute for checking permissions. The frontend should use the permission catalog and role permission assignments when deciding which controls to show. Backend authorization is still the final authority.

---

## 6. RBAC and frontend navigation rules

The `/admin` workspace has a broad staff-access gate, but individual endpoints enforce their own permission codes. A user being able to open the admin shell does not mean they can use every module.

Key permissions introduced/used for the new employee functionality:

| Permission | What it controls |
|---|---|
| `teacher:read` / `teacher:write` | Employee records and related staff management |
| `teacher_attendance:read` / `teacher_attendance:write` | Staff attendance |
| `staff_leave:read` / `staff_leave:write` / `staff_leave:approve` | Staff leave list, create/cancel, and review |
| `payroll:read` / `payroll:write` | Payroll summaries, history, payout, adjustments |
| `holiday:read` / `holiday:write` | Holidays and Holiday Calendar management |

System `ADMIN` and `SUPER_ADMIN` roles have broad permissions. The following operational roles exist as non-wildcard custom roles:

- `SCHOOL_ADMIN`: broad school operation permissions, including staff attendance/leave, payroll, holidays, academics, fees, transport, library, and dashboard.
- `ACCOUNTANT`: fees/payroll permissions plus limited student/staff read and dashboard access.
- `LIBRARIAN`: library permissions plus limited student/staff read and dashboard access.
- `SWEEPER`: seeded with no permissions by default; additional access must be explicitly granted by an authorized administrator.

The role permission set can be customized, so the frontend must not assume a role always has the same access forever. Do not grant or assume wildcard access for operational roles.

### Portal separation

- `/teacher/*`: teaching/academic workbench; requires the TEACHER role and an active TEACHING employee profile for the academic workflows.
- `/staff/*`: common employee self-service for active TEACHING and NON_TEACHING employees.
- `/parent/*`: parent portal, restricted to the parent's linked children.
- `/student/*`: student portal.

Do not show teacher classroom, subject, grades, diary, or academic attendance screens to non-teaching staff. Do not show employee HR/payroll screens to Parent or Student users.

---

## 7. What the frontend developer should now change

This is the practical implementation checklist for the existing frontend. It is not a request to rebuild the frontend from scratch.

### Priority 1 — Update employee data types and API services

- Extend the current Teacher type to include `staff_type`, `designation`, nullable name/date fields, `status`, `is_active`, `roles`, `base_salary`, and balance fields.
- Keep the existing API URL `/admin/teachers`; change UI naming to Employee/Staff where common.
- Add service calls for link-existing and login enablement/update flows.
- Make the API client attach the Bearer token consistently and handle 401/403 distinctly.

### Priority 2 — Unify employee management screens

- Employee list should show Employee Code, Name, Staff Type, Designation, Employment Status, Login Status, and assigned roles.
- Add filters for staff type, employment status, and designation.
- Create/Edit Employee should support the conditional onboarding rules described above.
- Employee detail should show both employment state and login state separately.
- Deactivation should be presented as employee leaving/deactivation, not permanent deletion.

### Priority 3 — Unify staff attendance

- Use the common admin attendance endpoints for both staff types.
- Provide filters for `staff_type`, `designation`, attendance `status`, employee `employee_status`, and date range.
- Include both employee types in bulk attendance selection.
- Show backend validation messages for employment date and holiday restrictions.

### Priority 4 — Unify staff leave

- Employee portal must use `/staff/leaves`.
- Admin HR screen must use `/admin/rstaff/leaves` and its review endpoint.
- Show leave type, date range, reason, status, paid/unpaid classification, reviewer, and cancellation audit data where returned.
- Treat DELETE as cancellation/soft-delete, not permanent deletion.

### Priority 5 — Update payroll and salary screens

- Payroll employee selector/list must include both staff types.
- Display salary history, gross salary, deductions, net salary, paid amount, adjusted amount, payout status, outstanding balance, and ledger transactions.
- Support `CREDIT_BASE`, `BONUS`, `DEDUCTION`, and payout flows.
- Support `PENDING`, `PARTIAL`, and `PROCESSED` status display.
- Refresh payroll summary/history/ledger after successful payout/adjustment.
- Do not calculate payroll amounts in React; use the backend result.

### Priority 6 — Add Holiday Calendar administration

- Add calendar list/create/edit/deactivate.
- Add linked STAFF holiday management.
- Add employee calendar assignment view/edit in the employee profile.
- Handle `400` staff-type mismatch and `409` active-assignment/deactivation conflicts with clear messages.
- Do not assume calendar assignments affect attendance/payroll until Phase 5C is implemented and verified.

### Priority 7 — Protect navigation using permissions

- Load role/permission data from backend access-control endpoints.
- Hide or disable actions based on permission codes, not only role-name checks.
- Keep backend 403 handling in place; frontend visibility is convenience, not security.
- Keep teacher, staff, parent, and student routes separated.

### Priority 8 — End-to-end verification with Playwright

At minimum test these UI flows using isolated test accounts/data:

1. Admin login and role/permission loading.
2. Create teaching employee.
3. Create non-teaching employee without login.
4. Create login-enabled non-teaching employee.
5. Link an existing eligible user.
6. Enable login on a previously non-login employee.
7. Attempt invalid role assignment and verify readable error handling.
8. Change staff type with required role reassignment.
9. Mark individual and bulk staff attendance.
10. Filter attendance by staff type/date/status.
11. Apply, review, reject, approve, and cancel staff leave.
12. Run monthly payroll and review the results.
13. Record a manual adjustment and a partial/full payout.
14. Create a holiday calendar, link a STAFF holiday, assign/unassign it to an employee.
15. Verify non-teaching staff cannot access teacher academic screens.
16. Verify parent/student accounts cannot access staff HR/payroll screens.
17. Verify Accountant/Librarian/Sweeper see only permitted modules.

Use a disposable test database and test accounts. Never point Playwright write tests at production.

---

## 8. Existing modules that were not intended to be rewritten

The work described in this handoff is focused on common employee management, HR, payroll, RBAC, and staff holiday calendars. Existing academic and school modules should remain intact unless a tested integration gap is found:

- Academic sessions, classes, sections, subjects, class-section assignments, promotions.
- Student and enrollment management.
- Admissions workflow.
- Student attendance and student portal.
- Parent portal and parent-child access links.
- Fees, fee collection, receipts, and fee adjustments.
- Exams, grades, and teacher classroom features.
- Transport, library, timetable.
- Notices, notifications, gallery, public admission/gallery endpoints.

The teacher academic workbench remains teacher-only; the shared employee registry does not make non-teaching staff into academic teachers.

---

## 9. Migrations and deployment notes for coordination

The current repository has the following ordered migration sequence in `.gitlab-ci.yml`:

1. `db/migrations/2026-migration.sql`
2. `db/migrations/2026-phase1-staff-foundation.sql`
3. `db/migrations/2026-phase2-rbac-operational-roles.sql`
4. `db/migrations/2026-phase3-staff-attendance-leave-rbac.sql`
5. `db/migrations/2026-phase4-payroll-schema-foundation.sql`
6. `db/migrations/2026-phase4b-leave-pay-classification-backfill.sql`
7. `db/migrations/2026-phase4c-settlement-integrity.sql`
8. `db/migrations/2026-phase4c1-ledger-ownership-fk.sql`
9. `db/migrations/2026-phase5a-holiday-calendar-foundation.sql`

Phase 5B is primarily API/service behaviour using the Phase 5A schema foundation; there is no separate Phase 5B SQL migration in the current migration list.

Production migration and deployment jobs are protected/manual in GitLab. Do not trigger them as part of ordinary frontend development or local testing. The production `DATABASE_URL` must never be used by frontend tests, Playwright, seed scripts, or local migrations.

---

## 10. Source-of-truth files and where to look

| Area | Main source files |
|---|---|
| App/router registration | `main.py` |
| Employee model and user roles | `app/models/user.py` |
| Employee schemas/response | `app/schemas/user.py` |
| Authentication/JWT | `app/api/v1/auth.py`, `app/api/dependencies.py`, `app/schemas/auth.py` |
| Employee create/update/list | `app/api/v1/admin.py` |
| Common employee self-service | `app/api/v1/staff.py` |
| Teacher academic workbench | `app/api/v1/teacher.py` |
| Common attendance and leave business logic | `app/services/staff_hr.py` |
| Attendance/leave schemas | `app/schemas/attendance.py` |
| Staff leave admin endpoints | `app/api/v1/operations.py` |
| Payroll endpoints | `app/api/v1/admin.py` |
| Payroll calculations and settlements | `app/services/payroll_engine.py` |
| Payroll reconciliation | `app/services/payroll_reconciliation.py` |
| Payroll schemas/models | `app/schemas/accounting.py`, `app/models/accounting.py` |
| Holiday Calendar endpoints | `app/api/v1/holiday_calendars.py` |
| Holiday Calendar service/model/schema | `app/services/holiday_calendars.py`, `app/models/holiday.py`, `app/schemas/holiday.py` |
| Permission catalog / role defaults | `app/models/user.py`, `app/services/seed_permissions.py` |
| SQL migrations | `db/migrations/` |
| GitLab build/migration/deployment pipeline | `.gitlab-ci.yml` |

The most accurate live API contract is the OpenAPI document exposed by the running backend at `/openapi.json` and the Swagger UI at `/docs`. If this document and OpenAPI ever differ, use the current OpenAPI/source implementation and update this handoff.

---

## 11. Current completion status at handoff

| Area | Status |
|---|---|
| Common employee registry (`TEACHING` / `NON_TEACHING`) | Implemented |
| Employee onboarding and existing-user linking | Implemented |
| Role validation and staff-type transition rules | Implemented |
| Enable login for non-login employee | Implemented |
| Common staff attendance | Implemented |
| Common staff leave and cancellation audit | Implemented |
| Universal payroll engine and settlement integrity | Implemented |
| Read-only historical payroll reconciliation | Implemented as dry-run capability; production reconciliation not applied |
| Holiday Calendar schema and CRUD | Implemented |
| Employee holiday calendar assignment | Implemented |
| Assigned calendar integration into attendance resolver | **Pending — Phase 5C** |
| Assigned calendar integration into payroll resolver | **Pending — Phase 5C** |
| Final full-stack regression and release audit | **Pending — Phase 5D** |
| Frontend synchronization and Playwright E2E | To be completed by frontend developer |

---

## 12. Suggested order for the frontend work

1. First align API services and TypeScript types with the current `TeacherResponse`, attendance, leave, payroll, and holiday schemas.
2. Then update Employee Management and role-aware navigation.
3. Update common Attendance and Leave screens.
4. Update Payroll/Salaries and settlement screens.
5. Add Holiday Calendar CRUD and employee assignment screens.
6. Coordinate with backend Phase 5C before showing calendar-specific attendance/payroll results.
7. Finish with Playwright role-based end-to-end regression.

**The goal is to adapt the existing frontend to the backend's new shared employee/HR/payroll architecture—not to replace the whole frontend or rename backend routes unnecessarily.**
