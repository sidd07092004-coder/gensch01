# Security Audit Findings — EkDant School Management Backend (Workstream A)

**Auditor**: Security Architect  |  **Scope**: READ-ONLY code audit  |  **Date**: 2026-09-17
**Method**: Verified = directly read/reproduced in source; Inferred = pattern-based, no direct code quote possible.

## Summary

| Severity | Count | IDs |
|---|---|---|
| Critical | 0 | — |
| High | 3 | A-2, A-3, A-7 |
| Medium | 5 | A-1, A-6, A-8, A-9, A-13 |
| Low | 5 | A-10, A-11, A-12, A-14, A-15 |
| Informational / Known | 1 | A-16 |
| **Total** | **14** | |

Checked-negative (no finding, controls present): parent portal `student_parent_links` scoping (A-4), student portal self-scoping (A-5), SQL injection (A-9-check), global 500 masking (A-10-check), Pydantic response filtering on login/portal responses, `algorithms=[HS256]` pinning in `dependencies.py`.

---

## A-1 | Medium | Dual JWT libraries sign and verify tokens (PyJWT vs python-jose), sharing one HS256 SECRET_KEY
**Location**: `app/api/v1/auth.py:8,20` / `app/api/dependencies.py:3,30` / `requirements.txt:7-8`
**Status**: Verified
**Evidence**:
```python
# auth.py
import jwt                                    # PyJWT
...
return jwt.encode(to_encode, SECRET_KEY, algorithm=JWT_ALGORITHM)

# dependencies.py
from jose import jwt, JWTError                # python-jose
...
payload = jwt.decode(token, SECRET_KEY, algorithms=[JWT_ALGORITHM])
```
**Impact**: Confirmed two independent JWT implementations in the trust path. Both currently pin `HS256` with the same `SECRET_KEY`, so there is *no active alg-confusion* (e.g. `alg=none` is rejected by both), but python-jose `3.3.0` is unmaintained (last release 2021) with a history of JWT CVEs, and the sign/verify paths can silently diverge on claim/clock semantics (e.g. `iat`, `nbf`, allowed headers) if either side is updated. AGENTS.md itself flags this: "Two different JWT libraries — this is a known issue."
**Fix**: Standardize on maintained PyJWT (already at 2.8.0) for both encode and decode; remove `python-jose`. Add explicit `issuer`/`audience` validation and a `kid` header + key ID for future key rotation.

---

## A-2 | High | Privilege escalation: any ADMIN (not just SUPER_ADMIN) can create administrators and assign the SUPER_ADMIN role
**Location**: `app/api/v1/access_control.py:35,228-260,263-290` / `app/api/dependencies.py:124-130` / `app/api/v1/admin.py:317`
**Status**: Verified
**Evidence**:
```python
# access_control.py — router-level gate is require_admin (ADMIN OR SUPER_ADMIN)
router = APIRouter(
    prefix="/admin/access",
    tags=["Access Control (Super Admin)"],
    dependencies=[Depends(require_admin)],
)
# dependencies.py — require_admin makes NO distinction between the two roles
async def require_admin(user: User = Depends(get_current_user)):
    if not (_has_role(user, RoleNameEnum.ADMIN) or _has_role(user, RoleNameEnum.SUPER_ADMIN)):
```
`async def assign_roles(...)`: `unique_role_ids = list(dict.fromkeys(payload.role_ids))` → `if not role: raise 404` → `user.roles.append(role)` — any `role_id` is accepted, including the `SUPER_ADMIN` system role and the `*`-wildcard `ADMIN` role; nothing excludes `is_system` roles from *assignment* (only `update_role`/`delete_role` at lines 173/192 block system roles). The same unrestricted `role_ids` list is accepted by `create_user_with_roles` (line 117, 248-255). Additionally `/admin/admins` (`onboard_admin`, admin.py:317) lets any ADMIN mint new ADMIN accounts (`dependencies=[Depends(require_admin)]`).
**Impact**: Any `ADMIN`-role account holder can escalate to `SUPER_ADMIN`, create unlimited admin accounts, and assign any role to any user — persistent backdoors and full tenant takeover. `ADMIN` and `SUPER_ADMIN` also implicitly hold every permission per `dependencies.py:65-66`, so this is pure privilege escalation.
**Fix**: Add a `require_super_admin` dependency (checks `SUPER_ADMIN` only, no implicit `*` grant path) and gate all access-control endpoints plus `onboard_admin` with it. In `assign_roles`/`create_user_with_roles`, reject `role_ids` referencing `is_system` roles; never allow `role_ids` to include `SUPER_ADMIN`/`ADMIN`.

---

## A-3 | High | Teacher IDOR: grades, report cards and performance logs operate on arbitrary enrollment_id with no class-section ownership check
**Location**: `app/api/v1/teacher.py:351-394 (submit_grade)`, `397-474 (get_student_report_card)`, `516-536 (create_performance_log)`, `539-547 (performance_history)`; contrast `147-156 (my_classroom)`, `188-195 (submit_daily_attendance)`
**Status**: Verified
**Evidence** — grade submission has only "enrollment exists", no assignment check:
```python
@router.post("/grades", response_model=GradeResponse, status_code=201)
async def submit_grade(
    enrollment_id: int,
    payload: GradeSubmit,
    db: AsyncSession = Depends(get_async_db),
    user: User = Depends(require_teacher),
):
    teacher = await _teacher_or_403(db, user)
    enroll = await db.get(StudentAcademicEnrollment, enrollment_id)
    if not enroll:
        raise HTTPException(status_code=404, detail="Enrollment not found")
```
`get_student_report_card` and `performance_history` call `_teacher_or_403(db, user)` and then resolve `enrollment_id` **with no check that the enrollment's `class_section_id` is among the teacher's `TeacherClassAssignment` rows**. Contrast the pattern that DOES exist elsewhere in the same file:
```python
# submit_daily_attendance — the one endpoint that enforces ownership
assignment = await db.execute(
    select(TeacherClassAssignment).where(
        TeacherClassAssignment.teacher_id == str(teacher.id),
        TeacherClassAssignment.class_section_id == payload.class_section_id,
    )
)
if not assignment.scalar_one_or_none():
    raise HTTPException(status_code=403, detail="Access Denied. Section not assigned.")
```
**Impact**: Any authenticated teacher can read any student's report card and performance history, and **write** grades/marks/behavior notes for any enrollment in the school — data integrity loss and mass exposure of student academic/PII data. `exam_schedules` (line 299-332) similarly accepts an arbitrary `class_section_id` filter with no assignment check (Low info-disclosure component).
**Fix**: Add a shared `_assert_teacher_owns_enrollment(db, teacher, enrollment)` helper that joins `enrollment.class_section_id` against the teacher's `TeacherClassAssignment` (and/or `TeacherSubjectAssignment` scoping), and enforce it in `submit_grade`, `get_student_report_card`, `create_performance_log`, `performance_history`, and the `exam_schedules` filter.

---

## A-4 | Checked-negative | Parent portal scoping via `student_parent_links` is present
**Location**: `app/api/v1/parent.py:47-62`
**Status**: Verified (control present — no finding)
```python
async def _own_student(db: AsyncSession, user: User, student_id: str) -> Student:
    link = (await db.execute(
        select(StudentParentLink).where(
            StudentParentLink.parent_user_id == str(user.id),
            StudentParentLink.student_id == student_id,
        )
    )).scalar_one_or_none()
    if not link:
        raise HTTPException(status_code=403, detail="Not authorized to view this child")
```
`_own_student` is called by every `/parent/portal/child/{student_id}/...` endpoint (profile, attendance, report-card, fees, timetable, transport, notices). Scoping is enforced.

## A-5 | Checked-negative | Student portal is scoped to the logged-in student
**Location**: `app/api/v1/student.py:25-31, 62-69, 95-104, 256-261`
**Status**: Verified (control present — no finding)
`_get_student_for_user` resolves the profile from `Student.user_id == str(user.id)`, and every data query filters by that student's id/enrollment ids (`StudentAcademicEnrollment.student_id == str(student.id)`, `... .in_(enrollments)`). No per-student IDOR found in the student portal.

---

## A-6 | High | No rate limiting on `/auth/login` or any public endpoint; timing-based username enumeration
**Location**: `app/api/v1/auth.py:51-70`; repo-wide grep for `limiter|slowapi|ratelimit|RateLimit` → **no matches**
**Status**: Verified
**Evidence**:
```python
@router.post("/login", response_model=TokenResponse)
async def login(payload: LoginRequest, db: AsyncSession = Depends(get_async_db)):
    username = payload.username.strip()
    user_query = select(User).where(or_(User.email == username, User.phone_number == username))
    user = (await db.execute(user_query)).scalar_one_or_none()
    if not user or not user.is_active:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid credentials")
    if not verify_password(payload.password, user.password_hash):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid credentials")
```
Both branches return the identical `"Invalid credentials"` (no message-based enumeration), but the *timing* differs sharply: the `not user` path short-circuits before `verify_password`, while a valid username triggers a full bcrypt computation (`config/security.py` → passlib `bcrypt`, ~100 ms+). An attacker can distinguish valid emails/phones via response latency, then brute-force the password — no lockout, no throttling exists anywhere (`grep` confirms zero rate-limit code), including on the public `/gallery/public`, `/public/admissions/apply`, and `/notifications/*` endpoints.
**Impact**: Credential-stuffing/brute-force on the master admin and all staff accounts; account-takeover of the highest-privilege account in the system. Public endpoints are also trivially spammable (DB DoS).
**Fix**: Add per-IP + per-credential rate limiting (e.g., `slowapi`, or a reverse-proxy/WAF `limit_req_zone`) on `/auth/login` (and all public endpoints), add exponential lockout/backoff, and make the not-found path perform a dummy bcrypt verify to equalize timing.

---

## A-7 | High | Gallery file upload: no MIME/size/magic-byte validation; extension taken from client filename; served unauthenticated, enabling stored XSS
**Location**: `app/api/v1/admin.py:1743-1761` / `main.py:61-64`
**Status**: Verified
**Evidence**:
```python
@router.post("/gallery/album/{album_id}/image", status_code=201, dependencies=[Depends(require_permission("gallery:write"))])
async def upload_album_image(album_id: int, file: UploadFile = File(...), db: AsyncSession = Depends(get_async_db)):
    album = await db.get(GalleryAlbum, album_id)
    if not album:
        raise HTTPException(status_code=404, detail="Album not found")
    file_extension = os.path.splitext(file.filename or "")[1]
    os.makedirs(GALLERY_STORAGE_DIR, exist_ok=True)
    saved_path = os.path.join(GALLERY_STORAGE_DIR, f"{uuid.uuid4().hex}{file_extension}")
    with open(saved_path, "wb") as buffer:
        buffer.write(await file.read())
```
```python
# main.py — storage mounted WITHOUT authentication
app.mount("/storage", StaticFiles(directory="storage"), name="storage")
```
`file.content_type` is never read; there is no size limit; no magic-byte check; the extension is derived only from the attacker-controlled `file.filename`. Path traversal is **not** possible through the filename (only `os.path.splitext(...)[1]` survives into the path), but an attacker with `gallery:write` (or a compromised admin) can upload `shell.html`/`.svg`/`.jpeg`-content-disguised files that are then served from the API origin at `/storage/gallery/public/<uuid>.html`. The `media_url` (a filesystem-relative path) is returned to the unauthenticated `/gallery/public` feed (`public_gallery.py:28,32`), so the payload is reachable by any site visitor.
**Impact**: Stored XSS on the school's public site served from the API origin (token/session theft, phishing of parents/students), plus disk-exhaustion DoS via unbounded upload size.
**Fix**: Validate `Content-Type` AND content magic bytes (e.g., `imghdr`/`filetype`), enforce a max size (stream with a cap and 413), store the original bytes behind an allow-listed extension map (never trust client filename), force `Content-Disposition: attachment` / `X-Content-Type-Options: nosniff` headers for `/storage/*`, and move `/storage` behind auth (with a signed-URL proxy for the public gallery).

---

## A-8 | Medium | CORS: `allow_credentials=True` with wildcard methods/headers and a hardcoded LAN IP origin
**Location**: `main.py:20-26` / `config/settings.py:61-66`
**Status**: Verified
**Evidence**:
```python
app.add_middleware(
    CORSMiddleware,
    allow_origins=CORS_ORIGINS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)
```
```python
_raw_origins: str = _optional(
    "CORS_ORIGINS",
    # Dev-safe default: allow local dev servers
    "http://localhost:3000,http://localhost:5173,http://127.0.0.1:3000,http://127.0.0.1:5173,http://10.2.22.108:1002",
)
```
Origins are exact-match validated by `CORSMiddleware` (no wildcard entries), but credentials are allowed from every listed origin with any method/header, and the default ships with a fixed LAN IP (`10.2.22.108:1002`) that is likely attacker-reachable on the school network. Any XSS on those origins can issue credentialed cross-origin API calls.
**Impact**: Cross-origin credential-bearing requests allowed from all listed origins including a hardcoded dev LAN IP; policy relies entirely on the origin list staying accurate and on every listed dev origin being trustworthy.
**Fix**: Reduce to explicit production origins only (remove the LAN IP), set `allow_methods`/`allow_headers` to the minimal required set, and since auth is header-bearer (not cookie), consider `allow_credentials=False`.

---

## A-9 | Medium | Secrets & env drift: guessable default SECRET_KEY documented, DB password in repo, dead CI env vars, JWT expiry mismatch
**Location**: `.env.example:10,7,19` / `config/settings.py:48-49` / `.gitlab-ci.yml:36-37` / `start_dev.sh:60` / `seed_demo.py:156,169,177,179,251,255`
**Status**: Verified
**Evidence**:
```bash
# .env.example
SECRET_KEY=replace-me-with-a-random-64-char-string
DATABASE_URL=postgresql+asyncpg://postgres:qwerty@localhost:5432/ekdant_school_db
JWT_EXPIRY_HOURS=24
# config/settings.py
JWT_ALGORITHM: str = "HS256"
JWT_EXPIRY_HOURS: int = int(_optional("JWT_EXPIRY_HOURS", "8"))
# .gitlab-ci.yml — values the code never reads
-e ALGORITHM="HS256" \
-e ACCESS_TOKEN_EXPIRE_MINUTES="30" \
```
Settings hardcode `JWT_ALGORITHM="HS256"` (env `ALGORITHM` ignored); no code reads `ACCESS_TOKEN_EXPIRE_MINUTES`; `.env.example` advertises 24 h while the code defaults to 8 h (AGENTS.md confirms the drift). The DB password `qwerty` is committed in `.env.example` and `start_dev.sh`. `seed_demo.py` embeds well-known plaintext demo credentials (`teacher123`, `parent123`, `student123`, `fee123`, `lib123`) that would be live accounts if demo seeding is run against a staging/prod DB.
**Impact**: If `.env.example` is copied to production unmodified, JWT signing key is trivial to guess (token forgery = full auth bypass). Environment/policy drift means operators believe expiry is 24 h / 30 min while it is 8 h, and a separate `ALGORITHM`/`ACCESS_TOKEN_EXPIRE_MINUTES` config surface that does nothing. Known-credential demo accounts in any non-dev DB are an instant backdoor.
**Fix**: Remove the placeholder secret guidance (fail fast if `SECRET_KEY` is the placeholder), generate `SECRET_KEY` at deploy time, rotate the committed DB password, delete `ACCESS_TOKEN_EXPIRE_MINUTES`/`ALGORITHM` from CI, align `.env.example` with `settings.py` (single source of truth), and never ship seed users except in an explicitly dev-only path.

---

## A-10 | Low | Global 500 masking is present but logging is unstructured; exception reprs printed to stderr
**Location**: `main.py:29-37` / `app/api/v1/admin.py:1367,1407,1805`
**Status**: Verified
**Evidence**:
```python
@app.exception_handler(Exception)
async def global_exception_handler(request: Request, exc: Exception):
    """Catch-all: return a safe 500 without exposing stack traces or DB errors."""
    print(f"[ERROR] {request.method} {request.url.path}: {exc!r}")
    return JSONResponse(
        status_code=500,
        content={"detail": "An internal server error occurred. Please try again later."},
    )
```
Client responses are masked (good) — no stack traces, paths, or DB errors leak to clients. However, the server-side error path is `print(... repr(exc))` scattered across handlers (`print(f"[ERROR] run_payroll: {e!r}")`, `trigger_monthly_fees`, `maintenance_cron`), which can print exception reprs containing SQL/connection detail into container stdout with no structured log pipeline, retention, or correlation.
**Fix**: Keep the generic-500 masking; replace `print` with structured logging (`logging`/structlog), log `exc_info` at ERROR, add request-id correlation, and treat logs as sensitive data.

---

## A-11 | Low | Auth header parsing: `APIKeyHeader` accepts a bare token, no Bearer enforcement; naive `datetime.utcnow()` expiry
**Location**: `app/api/dependencies.py:12,26-27` / `app/api/v1/auth.py:18`
**Status**: Verified
**Evidence**:
```python
oauth2_scheme = APIKeyHeader(name="Authorization", auto_error=False)
...
if token.lower().startswith("bearer "):
    token = token[7:]
```
```python
def create_access_token(data: dict, expires_delta: timedelta) -> str:
    to_encode = data.copy()
    expire = datetime.utcnow() + expires_delta
    to_encode.update({"exp": expire})
    return jwt.encode(to_encode, SECRET_KEY, algorithm=JWT_ALGORITHM)
```
`Authorization: <raw-jwt>` (no `Bearer ` prefix) is accepted — the scheme is optional. The JWT `role` claim is *not* trusted for authorization (only `sub` is decoded and DB roles are loaded in `get_current_user`), which is correct, but the token also lacks `iat`/`jti`/`nbf` (no revocation, no issuance-time tracking), and `exp` is built from naive `datetime.utcnow()` (PyJWT ≥2.10 rejects naive datetimes; today it only warns, but the code will break on the next PyJWT minor). `exp` is verified by python-jose on decode.
**Fix**: Enforce the `Bearer` scheme strictly (strip prefix or reject); add `iat`/`jti`/`nbf` claims; switch to `datetime.now(timezone.utc)`; add a session/revocation layer or keep token TTL short with rotation.

---

## A-12 | Low | Permission catalog drift: seeded-but-unused codes; no used-but-unseeded codes
**Location**: `app/models/user.py:47-104` / `app/services/seed_permissions.py:11-43` vs all `require_permission("...")` call sites (29 unique codes)
**Status**: Verified
**Evidence**: Unique permission strings used across routers: `academic:*` (read/write/session:activate/promote), `admission:read/review`, `dashboard:read`, `exam:*`, `fee:*`, `gallery:*`, `holiday:*`, `library:*`, `notice:*`, `payroll:*`, `student:*`, `teacher:*`, `timetable:*`, `transport:*` — all 29 resolve to `PermissionCode` members (model/user.py:55-101). Conversely, the enum plus `seed_permissions` define and seed `inventory:read`/`inventory:write` (`models/user.py:97-98`, `seed_permissions.py:40-41`) that **no router checks** (grep confirms zero `require_permission("inventory:...")`, zero inventory routes in `operations.py`/`admin.py`).
**Impact**: Currently benign — no endpoint is gated by a permission that is never seeded (`_set_role_permissions` in `access_control.py:317-319` would reject unknown codes), so the drift is dead catalog surface: an admin UI could grant `inventory:read` with no effect, and future developers may assume coverage exists.
**Fix**: Remove unused enum members (or implement the inventory module), and add a startup/CI assertion that the set of `require_permission(...)` strings is a subset of `PermissionCode` values so drift fails the build.

---

## A-13 | Medium | Unauthenticated notice endpoints leak role-targeted notices; role filter is client-controlled
**Location**: `app/api/v1/notifications.py:12-31`
**Status**: Verified
**Evidence**:
```python
@router.get("/active", response_model=list[NoticeResponse])
async def get_active_notices(target_role: str = "ALL", db: AsyncSession = Depends(get_async_db)):
    query = select(SystemNotice)
    if target_role:
        query = query.where(SystemNotice.target_role.in_([target_role, NoticeTargetEnum.ALL.value]))

@router.get("/role/{role}", response_model=list[NoticeResponse])
async def get_notices_for_role(role: str, db: AsyncSession = Depends(get_async_db)):
    query = select(SystemNotice).where(SystemNotice.target_role.in_([role.upper(), NoticeTargetEnum.ALL.value]))
```
No auth dependency on either endpoint (`SystemNotice` model has no `is_published`/draft or visibility flag — `app/models/notification.py:20-28`). Any anonymous client can pass `target_role=ADMIN` or `TEACHER` and read every notice regardless of intended audience. Notice content is created admin-side and may contain board/staff-sensitive announcements.
**Impact**: Confidential role-scoped announcements readable by anyone; content disclosure + a trivial enumeration surface.
**Fix**: Either make these endpoints auth-gated (student/parent/teacher portals already have authenticated notice views), or enforce that anonymous callers may only receive `target_role=ALL` notices (reject non-`ALL` roles for unauthenticated sessions).

---

## A-14 | Low | Public admission form: unauthenticated, unthrottled, accepts arbitrary rows with minimal validation
**Location**: `app/api/v1/public_admission_form.py:16-52`
**Status**: Verified
**Evidence**:
```python
@router.post("/apply", response_model=StudentApplicationResponse, status_code=status.HTTP_201_CREATED)
async def submit_public_admission_form(payload: AdmissionApplicationPayload, db: AsyncSession = Depends(get_async_db)):
    applied_class = await db.get(Class, payload.applied_class_id)
    if not applied_class:
        raise HTTPException(status_code=400, detail="Invalid class selected")
    application = StudentApplication(...)
    db.add(application)
    await db.commit()
```
No captcha, no rate limit (see A-6), no email format validation (`email: Optional[str]` — plain string; `email-validator` is installed but unused), no per-IP throttling.
**Impact**: DB row flooding / DoS via bulk submissions; junk admission applications poisoning the admin review queue; unvalidated email stored.
**Fix**: Add rate limiting + captcha/anti-bot, validate `email` with `EmailStr`, enforce `applied_class_id` against active sessions, and consider an abuse threshold per IP/phone.

---

## A-15 | Low | Grade input has no upper bound; marks can exceed a schedule's max marks
**Location**: `app/schemas/grade.py:81-84` / `app/api/v1/teacher.py:374-376`
**Status**: Verified
**Evidence**:
```python
class GradeSubmit(BaseModel):
    exam_schedule_id: int
    marks_obtained: float = Field(..., ge=0)
    remarks: Optional[str] = None
```
```python
max_marks = float(schedule.max_marks)
pct = (payload.marks_obtained / max_marks) * 100.0 if max_marks else 0.0
letter = _letter_grade(pct)
```
`marks_obtained` has only `ge=0`; a teacher (already able to target any enrollment via A-3) can submit e.g. `1000` against a `max_marks=100`, producing `percentage > 100` and an `A+` letter grade that is persisted into report cards.
**Impact**: Academic-record integrity: inflated grades across students; compounding effect with the A-3 IDOR makes this a cross-student grading attack.
**Fix**: Validate `marks_obtained <= max_marks` server-side in `submit_grade` (and cap in the schema once schedule is loaded — Pydantic can't see the schedule, so enforce in the endpoint) and reject out-of-range submissions with a 422.

---

## A-16 | Informational/Known | Fee collection race condition (TOCTOU) — no row locking
**Location**: `app/api/v1/admin.py:1167-1247` (collect_student_fee)
**Status**: Verified
**Evidence**:
```python
fee_query = select(StudentMonthlyFeeStatus).where(
    StudentMonthlyFeeStatus.enrollment_id == enrollment.id,
    StudentMonthlyFeeStatus.month_year == target_month,
)
fee = (await db.execute(fee_query)).scalar_one_or_none()
...
outstanding = float(fee.total_due or 0) - float(fee.total_paid or 0)
if payload.amount_paid > outstanding:
    raise HTTPException(status_code=400, ...)
fee.total_paid = float(fee.total_paid or 0) + payload.amount_paid
```
`fee` is read without `SELECT ... FOR UPDATE`; two concurrent collection requests can both pass the over-payment guard and double-apply payments toward the same fee row (overflow into duplicate receipts / negative outstanding). Also documented as known issue #4 in AGENTS.md.
**Impact**: Financial integrity — concurrent double-collection under the same invoice; receipt/ledger inconsistencies that are hard to reconcile.
**Fix**: Add `with_for_update()` on the fee row (and the `structure`/`enrollment` read), or apply payments via a single guarded SQL update (`UPDATE ... SET total_paid = total_paid + :amt WHERE total_paid + :amt <= total_due RETURNING ...`).

---

## Checked-negative notes (per audit checklist, no finding)
- **SQL injection (check 9)**: No `text(` in `app/` (only seed scripts use `CREATE EXTENSION IF NOT EXISTS`), no string-concatenated SQL; all queries use SQLAlchemy core/ORM parameter binding. `receipt_number.ilike(f"%{receipt_number}%")` (`admin.py:1299`) is parameterized (no injection) but allows pattern-based `%`/`_` DoS on a list endpoint — consider escaping wildcards.
- **Pydantic response filtering (check 8)**: `response_model` is used on user-facing endpoints; no `password_hash` exposure observed. `extra` fields default to ignored (no `extra="forbid"` anywhere) — request-side unknown fields are silently dropped; no concrete mass-assignment path found since updates go through declared schema fields (`model_dump(exclude_unset=True)`).
- **Login response (check 12)**: `get_current_user` authorizes from **DB roles/permissions**, never from the token's `role` claim (verified `dependencies.py:29-45`); `is_active` is re-checked per request (present control).
- **Global 500 masking (check 8)**: present and functional (see A-10).