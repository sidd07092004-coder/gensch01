# API Test Sweep Report — EkDant School Management Backend

**Date:** 2026-09-18
**Tester:** API Tester (automated live sweep)
**Target:** `http://127.0.0.1:8001` (own checkout, uvicorn, no reload)
**Scope:** Functional, RBAC/security edge-cases, rate limiting, fee-flow, public endpoints
**Method:** live HTTP probes via `/tmp/opencode/testing/test_sweep.py`; in-memory rate limiter reset by restarting uvicorn between suites.

---

## 1. Environment Setup (Result: SUCCESS)

| Item | Result | Notes |
|---|---|---|
| PostgreSQL 16 (userspace) | OK | built from debs into `.pg16/`, `./start_dev.sh db` |
| Schema + seed (`./rebuild_db.sh`) | OK | schema.sql -> seed_admin -> seed_demo |
| API on `:8001`, `/health` | 200 | launched detached; logs `/tmp/opencode/audit_uvicorn.log` |
| Admin login (actual) | OK | `admin@ekdant.edu` / **`change-me`** (role ADMIN) |
| SUPER_ADMIN test user | created | `root.super@ekdant.edu` / `root12345` (for super-admin-gated tests) |
| Inactive SUPER_ADMIN target | created | `inactive.super@ekdant.edu` (is_active=false; for last-super-admin test, ultimately **not exercised** — see §5) |

### Documentation mismatches found during setup
- **README/seed brief** say `admin@ekdant.edu/qwerty` with SUPER_ADMIN role; **reality**: `.env` has `SEED_ADMIN_PASSWORD=change-me`, and seed_admin grants only the ADMIN role. `qwerty` -> 401, `change-me` -> 200.
- **AGENTS.md Known Issue #2** ("Any ADMIN can grant SUPER_ADMIN") is **stale/fixed**: every role/user mutation route is now gated by `require_super_admin` (verified live: plain ADMIN -> 403). See F-02 note and §4 positives.
- `config/settings.py` defaults `JWT_EXPIRY_HOURS=8`; `.env.example` says 24; CI passes `ACCESS_TOKEN_EXPIRE_MINUTES` which the code never reads. Confirmed `settings.py` is source of truth.

---

## 2. Test Summary

Run total: **205 assertions / 186 passed / 19 failed**. After triage: **7 genuine product defects**, **12 harness/assumption artifacts** (assertion or test-order errors; product behavior correct).

| Area | Cases run | Passed | Failed | Notes |
|---|---:|---:|---:|---|
| AUTH | 13 | 12 | 1 | failure is a harness-assertion bug (rate limit works) |
| ADM (admin CRUD/RBAC) | 127 | 114 | 13 | 6 genuine findings, 7 artifacts |
| TCH (teacher) | 18 | 14 | 4 | all 4 = seed bug (teacher has no assignments) |
| STD / PRT (portals) | 22 | 22 | 0 | — |
| XR (cross-role) | 4 | 4 | 0 | — |
| FEE | 9 | 9 | 0 | — |
| PUB (public + gallery) | 12 | 11 | 1 | application cancel inconsistency |
| **Total** | **205** | **186** | **19** | **7 findings, 12 artifacts** |

### 2.1 Failed cases (triaged)

| Case | Request | Expected | Actual | Root cause |
|---|---|---|---|---|
| AUTH-11 | 15 rapid logins | last not-429 (harness bug) | 429 | **Artifact** — rate limiter (10/min) works; 429 is correct |
| ADM-02 | POST session `2026-27` | 400 | 201 | **Artifact** — not a duplicate (seed: `2025-2026`,`2026-2027`). Real duplicate verified -> 400 "Academic session already exists" |
| ADM-04/05 | DELETE session (new / current) | 200 / 400 | 405 | **Finding F-05** — no DELETE endpoint for sessions |
| ADM-13 | POST subject code `MATHS` | 400 | 201 | **Artifact** — seed codes are MAT/SCI/ENG/HIN. Real duplicate verified -> 400 "Subject code already exists" |
| ADM-37 | duplicate `assign-subject` | 400 | **500** | **Finding F-02** — unhandled `IntegrityError` (uq_teacher_subject) -> generic 500 |
| ADM-89/89b | SUPER_ADMIN PUT own admin profile | 200 | 400 | **Artifact** — self-modification guard: 400 "You cannot modify your own admin account" (correct) |
| ADM-101 | POST route `Route 1` | 400 | 201 | **Artifact** — not a duplicate; but real duplicate verified -> **500** (part of F-02) |
| ADM-103 | DELETE route id=1 | 400 | 200 | **Finding F-04** — seed has no allocations; route delete succeeds and **cascades its stop** |
| ADM-105 | POST stop w/ deleted route id | 201 | 404 | **Artifact** — test-order cascade after ADM-103 removed route 1 |
| ADM-106 | duplicate transport allocation | 400 | 404 | **Artifact** — route 1 already gone (same cascade) |
| ADM-124b | duplicate holiday | 400 | 201 | **Finding F-06** — holidays have no unique constraint / no guard |
| ADM-137 | PUT payroll history `payout_status=PAID` | 200 | 422 | **Artifact** — valid values are `PENDING|PROCESSED` (pattern enforced) |
| TCH-05/10/13/14 | teacher attendance/diary/report-card | 200 | 403 | **Finding F-01** — seed never assigns teacher to class-sections; all section-gated actions 403 |
| PUB-07 | cancel ACCEPTED application | 200 | 400 | **Finding F-07** — cancel endpoint allows only APPLIED/WAITLISTED while review state-table allows ACCEPTED->WITHDRAWN |

---

## 3. Findings (with evidence)

### F-01 — [HIGH] Fresh seed leaves teacher workbench completely unusable
Demo teacher `sunitaw@ekdant.edu` is created with **no** `teacher_class_assignments` / `teacher_subject_assignments` rows (`seed_demo.py` `_seed_teacher` never inserts them). Every section-gated action returns 403 "Access Denied. Section not assigned.":
- `POST /teacher/attendance` -> 403 (TCH-05)
- `POST /teacher/diary` -> 403 (TCH-10)
- `GET /teacher/students/{id}/report-card`, `/performance-history` -> 403 (TCH-13/14)
- `GET /teacher/my-class-sections` -> `[]` (live-verified)

**Evidence:** `teacher_class_assignments` empty post-seed; no `TeacherClassAssignment`/`TeacherSubjectAssignment` inserts anywhere in `seed_demo.py`; `teacher.py` `_ensure_class_section_access()` rejects.
**Fix:** seed at least one class-section + subject assignment for the demo teacher (and/or allow unassigned teachers read-only fallback).

### F-02 — [MEDIUM] Unhandled IntegrityError -> HTTP 500 instead of 4xx on duplicate creates
Duplicate handling is inconsistent across create endpoints:
- `POST /admin/teachers/{id}/assign-subject` duplicate -> **500** (log: `UniqueViolationError` on `uq_teacher_subject`) — ADM-37
- `POST /admin/transport/routes` duplicate name -> **500** (`create_bus_route` has no existence check; `app/api/v1/operations.py:299-305`) — live probe confirmed
While others guard properly (400):
- sessions: "Academic session already exists"; subjects: "Subject code already exists"; classes: "Class name already exists"; sections: "Section already exists" (all live-verified)

The global exception handler in `main.py` masks the real exception as a generic 500, so operators only see the true error in uvicorn stderr.
**Fix:** pre-check business keys (or map IntegrityError -> 400/409) in `assign-subject` and `transport/routes`; consider a global IntegrityError handler for consistency.

### F-03 — [MEDIUM] ADMIN-role users with a teacher profile bypass section access (privilege escalation)
Live test: granting the ADMIN role to the teacher user (TCH-17) allowed reading **another section's** report-card via `/teacher/students/{enr}/report-card` -> **200** (was 403 without the grant).
- The guard chain `require_teacher` -> `_teacher_or_403` -> `_ensure_class_section_access` is short-circuited when the caller holds the ADMIN role (admin implies `*` permissions and skips the section check).
- Mitigated: role grants now require `require_super_admin` (see §4), so this needs a super-admin misconfiguration — but any ADMIN (non-teacher) account that also has a Teacher profile row inherits full cross-section read/write.
- Residual risk: same vector would allow attendance/diary writes for any class.

### F-04 — [LOW] `DELETE /admin/transport/routes/{id}` silently cascades stops
Deleting the seeded route (which had a seeded stop, no allocations) returned 200 and **removed the stop row** (cascade) with no confirmation (`transport_bus_stops` became empty; `app/api/v1/operations.py` delete route). Deleting masters of dependent children should either block (400) or surface consequences — especially since `students`/`enrollments` deletes elsewhere are soft.

### F-05 — [LOW] No way to delete academic sessions via API
`DELETE /admin/academic-sessions/{id}` -> **405** (route not registered; only GET/POST/PUT + activate/enrollments exist). Miscreated sessions can only be removed via SQL. Consider adding DELETE (blocked when current / when enrollments exist) or documenting the limitation.

### F-06 — [LOW] Duplicate holidays allowed
`POST /admin/holidays` with identical title+date twice -> both rows created (schema.sql has no unique index on holidays, and no code guard). Duplicates propagate to attendance-block logic and teacher calendars.

### F-07 — [LOW] Application cancel endpoint inconsistent with review state machine
`_APP_TRANSITIONS` (`admin.py:2209`) allows `ACCEPTED -> WITHDRAWN` via `PATCH .../review {"status_action":"WITHDRAWN"}`, but `cancel_application` (`admin.py:2377`) only permits APPLIED/WAITLISTED -> `PATCH .../cancel` on ACCEPTED -> 400. Schools cannot withdraw accepted applications via the cancel endpoint (workaround: review->WITHDRAWN works). Align the two paths.

---

## 4. Verified positives (key security/robustness checks that PASSED)

- **Auth negatives:** expired token, wrong signing key, unknown user sub, malformed bearer, no token -> all 401 (PyJWT issue / python-jose verify interop works). Phone login works.
- **Inactive user login -> 401**; soft-deleted student's login -> 401 (ADM-58).
- **RBAC:** FEE_ADMIN/LIB_ADMIN cannot list students (403); no-permission custom role -> 403 on admin routes; granting SUPER_ADMIN role then reaches admin routes (200) — grant path works.
- **Known Issue #2 FIXED:** plain ADMIN -> 403 on role/user/parent-link mutation and on `PUT/DELETE /admin/admins` (require_super_admin gate live-verified; AGENTS.md is stale).
- **Admin self-modification guard:** PUT own admin profile -> 400 "You cannot modify your own admin account".
- **Rate limiting:** login 10/min -> 429 on burst; public admissions 5/min -> 429 on burst (in-memory per-process store; resets on restart — ok for dev, note for prod: multi-worker bypass + X-Forwarded-For spoofing risk per `rate_limit.py` docstring).
- **Fee flow:** full pay -> receipt, duplicate full pay -> 400, partial pay ok, overpay -> 400, receipts listed, FEE_ADMIN custom role can collect (fee:write), nonexistent student -> 404.
- **Application state machine:** APPLIED->UNDER_REVIEW->ACCEPTED->ENROLLED (+login created for enrolled student); cancel ENROLLED -> 400.
- **Grades:** marks above max_marks -> 400 (validation exists).
- **Gallery upload validations:** SVG -> 400, >10MB -> 413, fake PNG magic -> 400, valid PNG -> 201; public feed 200.
- **Payroll:** run -> history; payout + BONUS adjustment -> ledger entries; PUT history/ledger works; DELETE history/ledger -> 405 (endpoints intentionally absent).
- **Soft deletes:** student DELETE -> login deactivated; enrollment DELETE -> status CANCELLED (not hard delete).
- **IDOR guard (teacher, non-admin):** other-section enrollment report-card/performance-history -> 403 (TCH-15/16) — section check works when user is NOT an admin.
- **Duplicate guards present** on sessions/subjects/classes/sections (400 "already exists").

---

## 5. Untested / not covered (candidate for next pass)

- Teacher grades/diary/attendance *write success paths* — blocked by F-01 (403 before logic). Diary/grades endpoints exercised only to the permission gate.
- IDOR for teacher **writes** (attendance/diary/grades on another section) — same F-01 blocker.
- "Last active SUPER_ADMIN" protection — no API path to delete/deactivate users exists (`/admin/access/users` has no PUT/DELETE), so the inactive.super scenario was not live-testable.
- Successful `PUT /admin/admins/{id}` by a *different* super-admin — blocked by self-modification guard by design (only 400 and 403 paths verified).
- `POST /admin/rstaff/departments` — request schema empty in OpenAPI (payload shape ambiguous); skipped.
- `POST /admin/promotions`, `POST /admin/notifications/maintenance`, `GET /admin/academic-sessions/{id}/enrollments`, fee receipt detail GET — not exercised.
- Gallery video upload, library borrower flows beyond one issue, X-Forwarded-For spoofing of the rate limiter, multi-worker rate-limit behaviour.

## 6. Teardown / Environment state

- API on `:8001` was **stopped** after the sweep (`pkill -f "uvicorn main:app --host 127.0.0.1 --port 8001"`).
- PostgreSQL left **running** (userspace `.pg16/`, port 5432) for follow-up work.
- DB restored to seed state (QA artifacts removed via SQL): 1 student (Priya), 1 active enrollment, 2 sessions, 4 subjects, 1 route + stop, 8 user_roles rows.
- Retained by design: `root.super@ekdant.edu` + `inactive.super@ekdant.edu` test users (created for super-admin gating tests); a pre-seeded exam term + schedule added by the sweep (session 2026-2027, class_subject 1, 2026-10-15).
- Harness + raw results: `/tmp/opencode/testing/test_sweep.py`, `/tmp/opencode/testing/results_*.json`, `/tmp/opencode/testing/full_results.json`; API logs `/tmp/opencode/audit_uvicorn.log`.

## 7. Overall Assessment

**Quality status: FAIL** (release-blocking items exist)
- F-01 (teacher workbench dead on fresh seed) and F-02 (unhandled IntegrityError -> 500) block normal demo/training use and correct API error semantics.
- F-03 is a privilege-escalation vector that needs a super-admin misconfiguration to trigger, but the bypass itself is unconditional once ADMIN+teacher profile co-exists.
- F-04..F-07 are low-severity data-integrity/UX inconsistencies.
- The RBAC layer (require_super_admin gates), auth negatives, rate limiting, fee-flow guards, and gallery validation are healthy — strong evidence the Wave-2 hardening is largely in place.

**Recommendation:** fix F-01/F-02 before next deploy; schedule F-03 for a security review (or re-check `_ensure_class_section_access` when caller is ADMIN); fold F-04..F-07 into a hardening sprint. Re-run this sweep after fixes to confirm 100% closure.
