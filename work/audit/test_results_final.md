# Final Regression Re-Sweep Report — EkDant School Management Backend

**Round:** 2 (final full regression re-sweep, after F-01..F-07 remediation)
**Date:** 2026-09-18
**Tester:** API Tester (automated live sweep + supplemental probes)
**Target:** `http://127.0.0.1:8001` (own checkout, uvicorn, no reload) — port 8000 (stale checkout) never used
**DB:** User-space PostgreSQL 16 (`.pg16/`, left RUNNING). Fresh seed via `./rebuild_db.sh` before the sweep; test fixtures (`root.super@ekdant.edu`, `inactive.super@ekdant.edu`) re-created after rebuild.
**Logs:** `/tmp/opencode/audit_final_uvicorn.log` (full uvicorn log), `/tmp/opencode/testing/full_results.json` (assertion-level results), `/tmp/opencode/testing/extra_probes.json`
**Method:** live HTTP probes (httpx) via `/tmp/opencode/testing/test_sweep.py`; in-memory rate limiter reset by restarting uvicorn between suites; no app code modified.

---

## 1. SUMMARY

**Verdict: PASS-WITH-FINDINGS**

**Assertions run: 257 | passed: 256 | failed: 1** (99.6%)

| Suite | Ran | Passed | Failed |
|---|---|---:|---:|---:|
| S1 AUTH (login/401/422/tokens/rate-limit) | 13 | 13 | 0 |
| S2 ADM (admin CRUD + RBAC + guards) | 158 | 158 | 0 |
| S3 TCH (teacher workbench + IDOR/F-03) | 24 | 23 | 1 |
| S4 STD/PRT portals + cross-role | 26 | 26 | 0 |
| S5 FEE flow | 9 | 9 | 0 |
| S5 PUB + gallery + admissions | 16 | 16 | 0 |
| XR cross-role | 4 | 4 | 0 |
| Supplemental probes (login 422, receipt get, non-linked child, etc.) | 11 | 11 | 0 |

**Server health during sweep:** `/health` 200; **zero 5xx responses and zero tracebacks** in the final uvicorn log (status distribution: 200×153, 201×42, 400×33, 403×17, 429×12, 401×12, 404×7, 422×6, 405×2 — all intended).

The single failed assertion is a **newly-exercised validation gap** (grade above `max_marks` accepted) — see §3. All seven previously-reported defects F-01..F-07 are verified fixed (§2).

---

## 2. FIX VERIFICATION (F-01 .. F-07)

| # | Fix | Verification | Result | Evidence |
|---|---|---|---|---|
| F-01 | `seed_demo.py` now seeds `teacher_class_assignments` + `teacher_subject_assignments` | Teacher `sunitaw@ekdant.edu` on a **fresh seed** has assigned section + subject; teacher workbench fully operational | ✅ **PASS** | TCH-02 `my-class-sections` → 200 len=1; TCH-03 `my-classroom` → 200; TCH-04 `my-subjects` → 200; TCH-05 attendance POST → 201; TCH-08 grade POST → 201; TCH-10 diary → 201; TCH-13 report-card → 200; TCH-14 performance-history → 200. (Round-1: 403 everywhere.) |
| F-02 | Duplicate create guards return 400 (was 500/201) | Duplicate assign-subject, transport route, bus stop, transport allocation, departments, timetable slots all → 400; rename guards on routes/stops/departments → 400; duplicate subject code/session → 400 | ✅ **PASS** | ADM-37 assign-subject dup → 400; ADM-101 route dup → 400; ADM-105f/105k stop dup → 400; ADM-106b allocation dup → 400; ADM-118 timetable slot dup → 400; ADM-120c/120d dept dup + rename → 400; ADM-105d route rename → 400; ADM-105h stop rename → 400; ADM-13 subject dup → 400; ADM-02 session dup → 400. |
| F-03 | ADMIN role on a teacher-profile user no longer bypasses section ownership | Teacher granted ADMIN role reads OTHER-section enrollment → 403; SUPER_ADMIN (explicit bypass) → 200; plain teacher IDOR (report-card/perf/grades) → 403 | ✅ **PASS** | TCH-17: admin-granted teacher other-section report-card → **403** (role=ADMIN, got 403); TCH-15/16/16b plain teacher IDOR → 403; TCH-18 super-admin-granted → 200 (bypass by design). |
| F-04 | DELETE transport route blocked while stops exist | DELETE `/admin/transport/routes/1` (seed route with stop) → 400 "Route has stops"; fresh route deletion works after stops removed | ✅ **PASS** | ADM-103 → 400; ADM-102b/105j fresh route delete → 200. |
| F-05 | DELETE `/admin/academic-sessions/{id}` | 404 missing; 200 fresh session; 400 current/in-use | ✅ **PASS** | ADM-04 new session delete → 200 (round-1: 405); ADM-05 current session → 400; ADM-05b nonexistent → 404. |
| F-06 | Duplicate holiday guard (session,title,start_date) on create AND update | POST duplicate → 400; PUT colliding title+date → 400 | ✅ **PASS** | ADM-124b → 400; ADM-124e (PUT collision) → 400. |
| F-07 | Application cancel allowed from APPLIED/UNDER_REVIEW/WAITLISTED/ACCEPTED → WITHDRAWN; ENROLLED still 400 | ACCEPTED → WITHDRAWN 200 (round-1: 400); APPLIED/UNDER_REVIEW/WAITLISTED → WITHDRAWN 200; ENROLLED → 400; nonexistent → 404 | ✅ **PASS** | PUB-07 → 200; PUB-15a/15b/15c → 200; PUB-06 → 400; PUB-15d → 404. |

---

## 3. NEW / REMAINING FAILURES

| ID | Area | Request | Expected | Actual | Evidence | Severity |
|---|---|---|---|---|---|---|
| F-08 (NEW) | TEACHER grades validation | `POST /teacher/grades?enrollment_id=1` body `{"exam_schedule_id":1,"marks_obtained":150}` (schedule `max_marks=100`) | 400 (grade cannot exceed max_marks) | **201 — accepted and persisted** | `academic_grades` row stored `marks_obtained=150.00, grade_letter='A+'` against `exam_schedules.max_marks=100`; `submit_grade()` computes pct but has no upper-bound check | Medium (business/validation; data-integrity risk on report cards — no security impact; only section/subject-authorized teachers can reach it) |

**No regressions observed.** All other 256 assertions pass; no 5xx anywhere in the sweep log; previously-passing areas (AUTH, portals, RBAC, fee flow, public) remain green.

---

## 4. PREVIOUSLY-UNTESTED CASES NOW COVERED (esp. teacher write paths)

Round-1 could not exercise teacher write paths (F-01 blocked them with 403). Round-2 added full coverage:

1. **Teacher write paths (all previously 403-blocked):** attendance POST 201 + duplicate-row upsert 200; grade POST within max 201 + duplicate-row upsert 200 + **grade-above-max 201 (defect F-08)**; diary POST 201 + history 200; report-card/performance-history own-section 200.
2. **Teacher IDOR matrix:** report-card, performance-history, and grades against other-section enrollment → 403 (TCH-15/16/16b).
3. **F-03 escalation matrix:** teacher user granted ADMIN role → other-section still 403 (TCH-17); granted SUPER_ADMIN → 200 super-admin bypass (TCH-18).
4. **F-02 guard extensions:** duplicate transport route/stop/allocation, route rename collision, stop rename collision, department duplicate + rename, holiday PUT collision, duplicate subject code, duplicate academic session, exam-schedule duplicate, timetable slot duplicate.
5. **F-05 session delete** (404/400-current/400-enrollments/200-fresh paths).
6. **F-07 cancel state machine:** cancel from APPLIED, UNDER_REVIEW, WAITLISTED (added) in addition to ACCEPTED→WITHDRAWN and ENROLLED→400.
7. **Admin governance surface:** admins list/get; SUPER_ADMIN PUT other admin 200; SUPER_ADMIN PUT/DELETE own admin → 400 (self-guard); plain ADMIN PUT/DELETE admin → 403; POST create admin 201; weak password → 422; duplicate email → 400.
8. **Payroll:** PUT history with valid status (PROCESSED) 200 + invalid status (PAID) 422; DELETE history/ledger → 405 (no endpoint).
9. **Supplemental probes (11/11):** login empty/missing-field 422s; receipt get by id 200 + no-token 401; non-linked child → 403 "Not authorized to view this child"; student token on parent child endpoints → 403; public `/holidays` 200; gallery GET not rate-limit-false-triggered.

---

## 5. RELEASE READINESS

**Recommendation: GO** (with one minor item). All seven previously-found defects are resolved and regression-free; the only open item is F-08 (no `max_marks` upper-bound on teacher grade submission) — a non-blocking business-validation fix recommended before next release.

**API Tester:** API Tester agent (automated live sweep)
**Testing Date:** 2026-09-18
**Quality Status:** PASS-WITH-FINDINGS (256/257 assertions; zero 5xx; no regressions)
**Release Readiness:** GO — address F-08 (grade max_marks validation) opportunistically