"""Phase 2 tests: Employee onboarding, existing user linking, non-login staff,
operational RBAC roles, academic TEACHING enforcement, and user/employee sync.

Requires `TEST_DATABASE_URL` (asyncpg URL) pointing to an isolated test DB
initialized with db/schema.sql + seed_admin.py + seed_demo.py.
"""
import json
import os
import secrets
import unittest
from datetime import date
from urllib.parse import urlencode

from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.api.rate_limit import _limiter
from app.models import (
    Admin,
    AcademicSession,
    ClassSection,
    ClassSubject,
    Permission,
    Role,
    RolePermission,
    StaffTypeEnum,
    Student,
    Teacher,
    TeacherClassAssignment,
    TeacherSubjectAssignment,
    TeacherStatusEnum,
    User,
    UserRole,
)
from app.models.operations import TimetableSlot
from app.services.seed_permissions import OPERATIONAL_ROLE_DEFAULTS, seed_permissions
from config.database import get_async_db
from main import app


TEST_DATABASE_URL = os.environ.get("TEST_DATABASE_URL")


async def asgi_request(
    method: str,
    path: str,
    *,
    json_body: dict | None = None,
    form_body: dict | None = None,
    query: dict | None = None,
    token: str | None = None,
    client_ip: str = "127.0.0.10",
) -> tuple[int, dict | list | str | None]:
    """Invoke the FastAPI ASGI app in-process without external HTTP packages."""
    headers: list[tuple[bytes, bytes]] = [(b"x-forwarded-for", client_ip.encode("ascii"))]
    body_bytes = b""
    if json_body is not None:
        body_bytes = json.dumps(json_body).encode("utf-8")
        headers.append((b"content-type", b"application/json"))
    elif form_body is not None:
        body_bytes = urlencode(form_body).encode("utf-8")
        headers.append((b"content-type", b"application/x-www-form-urlencoded"))
    if token:
        headers.append((b"authorization", f"Bearer {token}".encode("utf-8")))

    qs = urlencode({k: v for k, v in (query or {}).items() if v is not None}).encode("utf-8")
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": method.upper(),
        "scheme": "http",
        "path": path,
        "raw_path": path.encode("utf-8"),
        "query_string": qs,
        "headers": headers,
        "client": (client_ip, 50000),
        "server": ("testserver", 80),
    }

    sent = False

    async def receive():
        nonlocal sent
        if not sent:
            sent = True
            return {"type": "http.request", "body": body_bytes, "more_body": False}
        return {"type": "http.disconnect"}

    status_code = 500
    resp_chunks: list[bytes] = []

    async def send(message):
        nonlocal status_code
        if message["type"] == "http.response.start":
            status_code = message["status"]
        elif message["type"] == "http.response.body":
            resp_chunks.append(message.get("body", b""))

    await app(scope, receive, send)
    raw = b"".join(resp_chunks).decode("utf-8")
    if not raw:
        return status_code, None
    try:
        return status_code, json.loads(raw)
    except json.JSONDecodeError:
        return status_code, raw


@unittest.skipUnless(TEST_DATABASE_URL, "TEST_DATABASE_URL not set; skipping Phase 2 API tests")
class Phase2OnboardingAndRbacTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        _limiter.reset()
        self.engine = create_async_engine(TEST_DATABASE_URL, echo=False)
        self.session_factory = async_sessionmaker(
            bind=self.engine, class_=AsyncSession, expire_on_commit=False
        )

        async def _override_get_async_db():
            async with self.session_factory() as session:
                yield session

        app.dependency_overrides[get_async_db] = _override_get_async_db
        # Ensure at least one SUPER_ADMIN exists for super-admin governance tests
        async with self.session_factory() as db:
            super_role = (
                await db.execute(select(Role).where(Role.role_name == "SUPER_ADMIN"))
            ).scalar_one()
            existing_super = (
                await db.execute(
                    select(User)
                    .join(UserRole, UserRole.user_id == User.id)
                    .where(UserRole.role_id == super_role.id)
                    .limit(1)
                )
            ).scalar_one_or_none()
            if not existing_super:
                from config.security import hash_password

                su = User(
                    email="superadmin.phase2@ekdant.edu",
                    phone_number="9000090001",
                    password_hash=hash_password("SuperPass123!"),
                    is_active=True,
                )
                db.add(su)
                await db.flush()
                db.add(UserRole(user_id=str(su.id), role_id=super_role.id))
                db.add(Admin(id=str(su.id), first_name="Super", last_name="Admin", designation="Director"))
                await db.commit()
                self.super_email = "superadmin.phase2@ekdant.edu"
                self.super_pass = "SuperPass123!"
            else:
                from config.security import hash_password

                existing_super.password_hash = hash_password("SuperPass123!")
                existing_super.is_active = True
                await db.commit()
                self.super_email = existing_super.email
                self.super_pass = "SuperPass123!"

            roles = (await db.execute(select(Role))).scalars().all()
            self.role_id_by_name = {r.role_name: r.id for r in roles}

        self.super_token, _ = await self._login(self.super_email, self.super_pass)
        self.admin_token, _ = await self._login("admin@test.edu", "TestPassword123!")

    async def asyncTearDown(self):
        app.dependency_overrides.pop(get_async_db, None)
        await self.engine.dispose()

    async def _login(self, username: str, password: str) -> tuple[str, str]:
        _limiter.reset()
        code, body = await asgi_request(
            "POST",
            "/auth/login",
            json_body={"username": username, "password": password},
        )
        self.assertEqual(code, 200, f"Login failed for {username}: {body}")
        return body["access_token"], body["role"]

    async def test_operational_roles_seeded_non_wildcard_and_idempotent(self):
        code, roles = await asgi_request("GET", "/admin/access/roles", token=self.admin_token)
        self.assertEqual(code, 200)
        by_name = {r["role_name"]: r for r in roles}

        for role_name, (_, expected_codes) in OPERATIONAL_ROLE_DEFAULTS.items():
            self.assertIn(role_name, by_name)
            role = by_name[role_name]
            self.assertFalse(role["is_system"])
            granted = {p["permission_code"] for p in role["permissions"]}
            self.assertNotIn("*", granted)
            self.assertEqual(granted, {c.value for c in expected_codes})

        # Custom role creation must reject '*' wildcard
        code, bad_resp = await asgi_request(
            "POST",
            "/admin/access/roles",
            json_body={
                "role_name": f"BAD_ROLE_{secrets.token_hex(3)}",
                "role_label": "Bad",
                "permission_codes": ["*"],
            },
            token=self.super_token,
        )
        self.assertEqual(code, 400, bad_resp)

        # Re-running seed_permissions preserves existing custom role edits
        async with self.session_factory() as db:
            sweeper = (await db.execute(select(Role).where(Role.role_name == "SWEEPER"))).scalar_one()
            dash_perm = (
                await db.execute(select(Permission).where(Permission.permission_code == "dashboard:read"))
            ).scalar_one()
            db.add(RolePermission(role_id=sweeper.id, permission_id=dash_perm.id))
            await db.commit()

            await seed_permissions(db)
            sweeper_perms = (
                await db.execute(select(RolePermission).where(RolePermission.role_id == sweeper.id))
            ).scalars().all()
            self.assertEqual(len(sweeper_perms), 1)

            # Restore SWEEPER back to 0 permissions
            await db.delete(sweeper_perms[0])
            await db.commit()

    async def test_onboard_teaching_employee_defaults_and_backward_compatibility(self):
        suf = secrets.token_hex(4)
        # Legacy payload (omits staff_type, designation, login_enabled, role_ids)
        code, body = await asgi_request(
            "POST",
            "/admin/teachers",
            json_body={
                "email": f"rahul.{suf}@ekdant.edu",
                "password": "Password123!",
                "employee_code": f"EMP-TCH-{suf}",
                "first_name": "Rahul",
                "last_name": "Sharma",
                "date_of_birth": "1991-02-14",
                "joining_date": "2024-04-01",
                "base_salary": 42000.0,
            },
            token=self.admin_token,
        )
        self.assertEqual(code, 201, body)
        self.assertEqual(body["staff_type"], "TEACHING")
        self.assertEqual(body["roles"], ["TEACHER"])
        self.assertTrue(body["is_active"])

        tch_token, role = await self._login(f"rahul.{suf}@ekdant.edu", "Password123!")
        self.assertEqual(role, "TEACHER")
        code, secs = await asgi_request("GET", "/teacher/my-class-sections", token=tch_token)
        self.assertEqual(code, 200, secs)

    async def test_onboard_non_teaching_operational_roles_and_rbac_boundaries(self):
        suf = secrets.token_hex(4)

        # Reject NON_TEACHING without role_ids
        code, err = await asgi_request(
            "POST",
            "/admin/teachers",
            json_body={
                "email": f"norole.{suf}@ekdant.edu",
                "password": "Password123!",
                "employee_code": f"EMP-NR-{suf}",
                "staff_type": "NON_TEACHING",
                "designation": "Accountant",
                "first_name": "Raj",
                "joining_date": "2024-04-01",
                "base_salary": 30000.0,
            },
            token=self.admin_token,
        )
        self.assertEqual(code, 400, err)

        # Reject assigning TEACHER role to NON_TEACHING
        code, err = await asgi_request(
            "POST",
            "/admin/teachers",
            json_body={
                "email": f"badrole.{suf}@ekdant.edu",
                "password": "Password123!",
                "employee_code": f"EMP-BR-{suf}",
                "staff_type": "NON_TEACHING",
                "designation": "School Admin",
                "first_name": "Amit",
                "joining_date": "2024-04-01",
                "base_salary": 38000.0,
                "role_ids": [self.role_id_by_name["TEACHER"]],
            },
            token=self.admin_token,
        )
        self.assertEqual(code, 400, err)

        # Create School Admin (SCHOOL_ADMIN) & Accountant (ACCOUNTANT) & Librarian (LIBRARIAN)
        for emp_key, role_name, designation, expected_login_role in [
            ("amit", "SCHOOL_ADMIN", "School Admin", "SCHOOL_ADMIN"),
            ("raj", "ACCOUNTANT", "Accountant", "ACCOUNTANT"),
            ("neha", "LIBRARIAN", "Librarian", "LIBRARIAN"),
        ]:
            code, resp = await asgi_request(
                "POST",
                "/admin/teachers",
                json_body={
                    "email": f"{emp_key}.{suf}@ekdant.edu",
                    "password": "Password123!",
                    "employee_code": f"EMP-{emp_key.upper()}-{suf}",
                    "staff_type": "NON_TEACHING",
                    "designation": designation,
                    "first_name": emp_key.capitalize(),
                    "last_name": None,
                    "date_of_birth": None,
                    "joining_date": "2024-04-01",
                    "base_salary": 35000.0,
                    "role_ids": [self.role_id_by_name[role_name]],
                },
                token=self.admin_token,
            )
            self.assertEqual(code, 201, resp)
            self.assertEqual(resp["staff_type"], "NON_TEACHING")
            self.assertEqual(resp["designation"], designation)
            self.assertEqual(resp["roles"], [role_name])
            self.assertNotIn("TEACHER", resp["roles"])

            emp_token, login_role = await self._login(f"{emp_key}.{suf}@ekdant.edu", "Password123!")
            self.assertEqual(login_role, expected_login_role)

            code, perm_info = await asgi_request("GET", "/auth/me/permissions", token=emp_token)
            self.assertEqual(code, 200)
            self.assertFalse(perm_info["has_all_permissions"])
            self.assertNotIn("*", perm_info["permissions"])

            # Blocked from academic teacher endpoints and super-admin governance
            for academic_path in ("/teacher/my-class-sections", "/teacher/my-classroom", "/teacher/diary/history"):
                c, _ = await asgi_request("GET", academic_path, token=emp_token)
                self.assertEqual(c, 403, f"{role_name} should be blocked from {academic_path}")

            c_roles, _ = await asgi_request("GET", "/admin/access/roles", token=emp_token)
            self.assertEqual(c_roles, 403, f"{role_name} must not pass require_admin on /admin/access/roles")

        # Privilege escalation check: SCHOOL_ADMIN lacks user:write, cannot assign a role granting user:write
        code, priv_role = await asgi_request(
            "POST",
            "/admin/access/roles",
            json_body={
                "role_name": f"USER_MGR_{suf.upper()}",
                "role_label": "User Manager",
                "permission_codes": ["user:write"],
            },
            token=self.super_token,
        )
        self.assertEqual(code, 201, priv_role)

        school_admin_token, _ = await self._login(f"amit.{suf}@ekdant.edu", "Password123!")
        c_sa_ok, _ = await asgi_request("GET", "/admin/teachers", token=school_admin_token)
        self.assertEqual(c_sa_ok, 200)
        code, esc_err = await asgi_request(
            "POST",
            "/admin/teachers",
            json_body={
                "email": f"esc.{suf}@ekdant.edu",
                "password": "Password123!",
                "employee_code": f"EMP-ESC-{suf}",
                "staff_type": "NON_TEACHING",
                "designation": "Sub User Admin",
                "first_name": "Esc",
                "joining_date": "2024-04-01",
                "base_salary": 20000.0,
                "role_ids": [priv_role["id"]],
            },
            token=school_admin_token,
        )
        self.assertEqual(code, 403, esc_err)

    async def test_non_login_sweeper_onboarding_auth_and_eligibility(self):
        suf = secrets.token_hex(4)
        code, body = await asgi_request(
            "POST",
            "/admin/teachers",
            json_body={
                "employee_code": f"EMP-SWP-{suf}",
                "staff_type": "NON_TEACHING",
                "designation": "Sweeper",
                "login_enabled": False,
                "first_name": "Suman",
                "last_name": None,
                "date_of_birth": None,
                "joining_date": "2024-04-01",
                "base_salary": 14000.0,
            },
            token=self.admin_token,
        )
        self.assertEqual(code, 201, body)
        self.assertEqual(body["staff_type"], "NON_TEACHING")
        self.assertEqual(body["designation"], "Sweeper")
        self.assertEqual(body["status"], "ACTIVE")
        self.assertFalse(body["is_active"])
        self.assertEqual(body["roles"], [])
        self.assertTrue(body["email"].endswith(".invalid"))

        # Cannot log in
        _limiter.reset()
        c_login, _ = await asgi_request(
            "POST",
            "/auth/login",
            json_body={"username": body["email"], "password": "any-password"},
        )
        self.assertEqual(c_login, 401)

        # Eligible for attendance, leave, and payroll
        c_att, _ = await asgi_request(
            "POST",
            "/admin/teacher-attendance",
            json_body={
                "teacher_id": body["id"],
                "attendance_date": "2026-04-10",
                "status": "PRESENT",
            },
            token=self.admin_token,
        )
        self.assertEqual(c_att, 201)

        c_leave, _ = await asgi_request(
            "POST",
            "/admin/rstaff/leaves",
            json_body={
                "teacher_id": body["id"],
                "leave_type": "CASUAL",
                "start_date": "2026-04-11",
                "end_date": "2026-04-11",
                "reason": "Family event",
            },
            token=self.admin_token,
        )
        self.assertEqual(c_leave, 201)

        c_pay, pay_body = await asgi_request(
            "POST",
            "/admin/payroll/run",
            json_body={"year": 2026, "month": 4},
            token=self.admin_token,
        )
        self.assertEqual(c_pay, 200, pay_body)
        c_hist, hist = await asgi_request(
            "GET",
            f"/admin/payroll/history/{body['id']}",
            token=self.admin_token,
        )
        self.assertEqual(c_hist, 200)
        self.assertEqual(len(hist), 1)
        self.assertEqual(hist[0]["net_salary"], 14000.0)

        # Filter listing by staff_type & designation
        c_list, listed = await asgi_request(
            "GET",
            "/admin/teachers",
            query={"staff_type": "NON_TEACHING", "designation": "Sweeper"},
            token=self.admin_token,
        )
        self.assertEqual(c_list, 200)
        self.assertTrue(any(r["id"] == body["id"] for r in listed))

    async def test_link_existing_fee_admin_lib_admin_and_admin_without_duplicate_users(self):
        async with self.session_factory() as db:
            users_before = (await db.execute(select(func.count(User.id)))).scalar_one()
            fee_user = (
                await db.execute(select(User).where(User.email == "feeadmin@ekdant.edu"))
            ).scalar_one()
            parent_user = (
                await db.execute(select(User).where(User.email == "parent@ekdant.edu"))
            ).scalar_one()
            stu_user = (
                await db.execute(select(User).where(User.email == "priya.student@ekdant.edu"))
            ).scalar_one()

        suf = secrets.token_hex(3)
        # Link existing FEE_ADMIN user (preserves Admin profile & FEE_ADMIN role, no duplicate User)
        code, linked = await asgi_request(
            "POST",
            "/admin/teachers/link-existing",
            json_body={
                "user_id": str(fee_user.id),
                "employee_code": f"EMP-FEE-{suf}",
                "staff_type": "NON_TEACHING",
                "designation": "Fee Accountant",
                "first_name": "Fee",
                "last_name": "Admin",
                "joining_date": "2023-04-01",
                "base_salary": 36000.0,
            },
            token=self.admin_token,
        )
        self.assertEqual(code, 201, linked)
        self.assertEqual(linked["id"], str(fee_user.id))
        self.assertEqual(linked["roles"], ["FEE_ADMIN"])
        self.assertNotIn("TEACHER", linked["roles"])

        async with self.session_factory() as db:
            users_after = (await db.execute(select(func.count(User.id)))).scalar_one()
            admin_row = await db.get(Admin, str(fee_user.id))
            self.assertEqual(users_before, users_after)
            self.assertIsNotNone(admin_row)

        # Duplicate link rejected
        c_dup, _ = await asgi_request(
            "POST",
            "/admin/teachers/link-existing",
            json_body={
                "user_id": str(fee_user.id),
                "employee_code": f"EMP-FEE2-{suf}",
                "staff_type": "NON_TEACHING",
                "first_name": "Fee",
                "joining_date": "2023-04-01",
                "base_salary": 36000.0,
            },
            token=self.admin_token,
        )
        self.assertEqual(c_dup, 400)

        # Parent and Student accounts MUST be rejected even if Parent has a legacy Admin row
        for forbidden_user, label in [(parent_user, "parent"), (stu_user, "student")]:
            c_bad, err_bad = await asgi_request(
                "POST",
                "/admin/teachers/link-existing",
                json_body={
                    "user_id": str(forbidden_user.id),
                    "employee_code": f"EMP-BAD-{label}-{suf}",
                    "staff_type": "NON_TEACHING",
                    "first_name": "Forbidden",
                    "joining_date": "2023-04-01",
                    "base_salary": 10000.0,
                },
                token=self.super_token,
            )
            self.assertEqual(c_bad, 400, f"{label} should not link as employee: {err_bad}")

        # Verify Parent & Student portals still work independently
        parent_token, p_role = await self._login("parent@ekdant.edu", "parent123")
        self.assertEqual(p_role, "PARENT")
        c_p, children = await asgi_request("GET", "/parent/portal/my-children", token=parent_token)
        self.assertEqual(c_p, 200, children)
        self.assertGreaterEqual(len(children), 1)
        c_p_adm, _ = await asgi_request("GET", "/admin/teachers", token=parent_token)
        self.assertEqual(c_p_adm, 403)

        stu_token, s_role = await self._login("priya.student@ekdant.edu", "student123")
        self.assertEqual(s_role, "STUDENT")
        c_s, stu_prof = await asgi_request("GET", "/student/portal/profile", token=stu_token)
        self.assertEqual(c_s, 200, stu_prof)

        # Linking an ADMIN user: non-super-admin blocked (403), SUPER_ADMIN succeeds (201)
        code, sa_emp = await asgi_request(
            "POST",
            "/admin/teachers",
            json_body={
                "email": f"sa.caller.{suf}@ekdant.edu",
                "password": "Password123!",
                "employee_code": f"EMP-SA-{suf}",
                "staff_type": "NON_TEACHING",
                "designation": "School Admin",
                "first_name": "Caller",
                "joining_date": "2024-04-01",
                "base_salary": 35000.0,
                "role_ids": [self.role_id_by_name["SCHOOL_ADMIN"]],
            },
            token=self.super_token,
        )
        self.assertEqual(code, 201, sa_emp)
        sa_caller_token, _ = await self._login(f"sa.caller.{suf}@ekdant.edu", "Password123!")

        async with self.session_factory() as db:
            plain_admin_user = (
                await db.execute(select(User).where(User.email == "admin@test.edu"))
            ).scalar_one()

        c_forbidden_admin, _ = await asgi_request(
            "POST",
            "/admin/teachers/link-existing",
            json_body={
                "user_id": str(plain_admin_user.id),
                "employee_code": f"EMP-ADM-{suf}",
                "staff_type": "NON_TEACHING",
                "first_name": "System",
                "joining_date": "2020-01-01",
                "base_salary": 50000.0,
            },
            token=sa_caller_token,
        )
        self.assertEqual(c_forbidden_admin, 403)

        c_ok_admin, adm_linked = await asgi_request(
            "POST",
            "/admin/teachers/link-existing",
            json_body={
                "user_id": str(plain_admin_user.id),
                "employee_code": f"EMP-ADM-{suf}",
                "staff_type": "NON_TEACHING",
                "first_name": "System",
                "last_name": "Root",
                "joining_date": "2020-01-01",
                "base_salary": 50000.0,
            },
            token=self.super_token,
        )
        self.assertEqual(c_ok_admin, 201, adm_linked)
        self.assertEqual(adm_linked["designation"], "Primary Administrator")

    async def test_academic_restrictions_on_non_teaching_and_staff_type_change_guard(self):
        suf = secrets.token_hex(4)
        # Create a NON_TEACHING employee
        code, nt = await asgi_request(
            "POST",
            "/admin/teachers",
            json_body={
                "email": f"nt.acad.{suf}@ekdant.edu",
                "password": "Password123!",
                "employee_code": f"EMP-NTA-{suf}",
                "staff_type": "NON_TEACHING",
                "designation": "Accountant",
                "first_name": "Nitin",
                "joining_date": "2024-04-01",
                "base_salary": 30000.0,
                "role_ids": [self.role_id_by_name["ACCOUNTANT"]],
            },
            token=self.admin_token,
        )
        self.assertEqual(code, 201, nt)
        nt_id = nt["id"]

        async with self.session_factory() as db:
            cs = (await db.execute(select(ClassSection).limit(1))).scalar_one()
            csub = (await db.execute(select(ClassSubject).limit(1))).scalar_one()

        # Class assignment, subject assignment, timetable must reject NON_TEACHING
        c_cls, _ = await asgi_request(
            "POST",
            f"/admin/teachers/{nt_id}/assign-class",
            form_body={"class_section_id": str(cs.id)},
            token=self.admin_token,
        )
        self.assertEqual(c_cls, 400)

        c_sub, _ = await asgi_request(
            "POST",
            f"/admin/teachers/{nt_id}/assign-subject",
            form_body={"class_subject_id": str(csub.id)},
            token=self.admin_token,
        )
        self.assertEqual(c_sub, 400)

        c_tt, _ = await asgi_request(
            "POST",
            "/admin/timetable/slots",
            json_body={
                "class_section_id": cs.id,
                "day_of_week": 1,
                "period_number": 9,
                "class_subject_id": csub.id,
                "teacher_id": nt_id,
            },
            token=self.admin_token,
        )
        self.assertEqual(c_tt, 400)

        # Even if TEACHER role is manually attached in DB, academic /teacher/* routes enforce staff_type == TEACHING
        async with self.session_factory() as db:
            db.add(UserRole(user_id=nt_id, role_id=self.role_id_by_name["TEACHER"]))
            await db.commit()

        nt_token, _ = await self._login(f"nt.acad.{suf}@ekdant.edu", "Password123!")
        for method, path, body in [
            ("GET", "/teacher/my-class-sections", None),
            ("GET", "/teacher/my-subjects", None),
            ("GET", "/teacher/my-classroom", None),
            ("GET", "/teacher/exam-terms", None),
            ("GET", "/teacher/exam-schedules", None),
            ("GET", "/teacher/diary/history", None),
            (
                "POST",
                "/teacher/diary",
                {"class_subject_id": csub.id, "entry_date": "2026-04-10", "topics_covered": "Test"},
            ),
            (
                "POST",
                "/teacher/performance-logs",
                {"enrollment_id": 1, "behavior_score": 5, "academic_progress_notes": "Good progress"},
            ),
        ]:
            c_acad, acad_body = await asgi_request(method, path, json_body=body, token=nt_token)
            self.assertEqual(c_acad, 403, f"Expected 403 for {method} {path}, got {c_acad}: {acad_body}")

        # Seeded demo teacher (sunitaw@ekdant.edu) has active assignments -> cannot switch TEACHING -> NON_TEACHING
        async with self.session_factory() as db:
            sunita = (
                await db.execute(select(User).where(User.email == "sunitaw@ekdant.edu"))
            ).scalar_one()
        c_chg, chg_err = await asgi_request(
            "PUT",
            f"/admin/teachers/{sunita.id}",
            json_body={"staff_type": "NON_TEACHING"},
            token=self.admin_token,
        )
        self.assertEqual(c_chg, 400, chg_err)

        # Existing Teacher academic workflow continues working
        sunita_token, sunita_role = await self._login("sunitaw@ekdant.edu", "teacher123")
        self.assertEqual(sunita_role, "TEACHER")
        c_my_cls, my_cls = await asgi_request("GET", "/teacher/my-class-sections", token=sunita_token)
        self.assertEqual(c_my_cls, 200, my_cls)
        self.assertGreaterEqual(len(my_cls), 1)
        c_diary, diary_resp = await asgi_request(
            "POST",
            "/teacher/diary",
            json_body={
                "class_subject_id": csub.id,
                "entry_date": "2026-04-12",
                "topics_covered": "Algebra basics",
            },
            token=sunita_token,
        )
        self.assertEqual(c_diary, 201, diary_resp)

    async def test_user_and_employee_sync_suspend_leave_reactivate_and_enable_login(self):
        suf = secrets.token_hex(4)
        code, emp = await asgi_request(
            "POST",
            "/admin/teachers",
            json_body={
                "email": f"sync.{suf}@ekdant.edu",
                "password": "Password123!",
                "employee_code": f"EMP-SYNC-{suf}",
                "staff_type": "TEACHING",
                "designation": "Science Teacher",
                "first_name": "Meera",
                "last_name": "Das",
                "joining_date": "2024-04-01",
                "base_salary": 41000.0,
            },
            token=self.admin_token,
        )
        self.assertEqual(code, 201, emp)
        emp_id = emp["id"]

        # Suspend -> Teacher.status=SUSPENDED, User.is_active=False, login blocked
        c_susp, susp = await asgi_request(
            "PUT",
            f"/admin/teachers/{emp_id}",
            json_body={"status": "SUSPENDED"},
            token=self.admin_token,
        )
        self.assertEqual(c_susp, 200, susp)
        self.assertEqual(susp["status"], "SUSPENDED")
        self.assertFalse(susp["is_active"])
        self.assertIsNone(susp["leaving_date"])

        _limiter.reset()
        c_login, _ = await asgi_request(
            "POST", "/auth/login", json_body={"username": f"sync.{suf}@ekdant.edu", "password": "Password123!"}
        )
        self.assertEqual(c_login, 401)

        # Reactivate -> Teacher.status=ACTIVE, User.is_active=True, login works again
        c_act, act = await asgi_request(
            "PUT",
            f"/admin/teachers/{emp_id}",
            json_body={"status": "ACTIVE"},
            token=self.admin_token,
        )
        self.assertEqual(c_act, 200, act)
        self.assertEqual(act["status"], "ACTIVE")
        self.assertTrue(act["is_active"])
        await self._login(f"sync.{suf}@ekdant.edu", "Password123!")

        # Soft delete -> Teacher.status=LEFT, leaving_date set, User.is_active=False
        c_del, d_resp = await asgi_request("DELETE", f"/admin/teachers/{emp_id}", token=self.admin_token)
        self.assertEqual(c_del, 200, d_resp)
        self.assertEqual(d_resp["status"], "LEFT")
        self.assertFalse(d_resp["is_active"])
        self.assertIsNotNone(d_resp["leaving_date"])

        _limiter.reset()
        c_login2, _ = await asgi_request(
            "POST", "/auth/login", json_body={"username": f"sync.{suf}@ekdant.edu", "password": "Password123!"}
        )
        self.assertEqual(c_login2, 401)

        # Non-login employee remains is_active=False even on ACTIVE profile update
        c_nl, nl = await asgi_request(
            "POST",
            "/admin/teachers",
            json_body={
                "employee_code": f"EMP-NL2-{suf}",
                "staff_type": "NON_TEACHING",
                "designation": "Sweeper",
                "login_enabled": False,
                "first_name": "Kiran",
                "joining_date": "2024-04-01",
                "base_salary": 12000.0,
            },
            token=self.admin_token,
        )
        self.assertEqual(c_nl, 201, nl)
        c_upd_nl, upd_nl = await asgi_request(
            "PUT",
            f"/admin/teachers/{nl['id']}",
            json_body={"status": "ACTIVE", "base_salary": 13500.0},
            token=self.admin_token,
        )
        self.assertEqual(c_upd_nl, 200, upd_nl)
        self.assertEqual(upd_nl["status"], "ACTIVE")
        self.assertFalse(upd_nl["is_active"])

        # Enabling login requires valid non-.invalid email & password
        c_bad_en, _ = await asgi_request(
            "PUT",
            f"/admin/teachers/{nl['id']}",
            json_body={"login_enabled": True},
            token=self.admin_token,
        )
        self.assertEqual(c_bad_en, 400)

    async def _db_role_names_for_user(self, user_id: str) -> set[str]:
        async with self.session_factory() as db:
            rows = (
                await db.execute(
                    select(Role.role_name)
                    .join(UserRole, UserRole.role_id == Role.id)
                    .where(UserRole.user_id == user_id)
                )
            ).scalars().all()
            return set(rows)

    async def test_phase21_staff_type_transition_role_sync_and_atomicity(self):
        suf = secrets.token_hex(4)

        # Create a wildcard role in DB to verify wildcard rejection on staff transitions
        async with self.session_factory() as db:
            star_perm = (
                await db.execute(select(Permission).where(Permission.permission_code == "*"))
            ).scalar_one_or_none()
            if not star_perm:
                star_perm = Permission(
                    permission_code="*",
                    permission_name="Wildcard All Permissions",
                    category="SYSTEM",
                )
                db.add(star_perm)
                await db.flush()
            wildcard_role = Role(
                role_name=f"WILDCARD_TEST_{suf}",
                role_label="Wildcard Test",
                is_system=False,
            )
            db.add(wildcard_role)
            await db.flush()
            db.add(RolePermission(role_id=wildcard_role.id, permission_id=star_perm.id))
            await db.commit()
            wildcard_role_id = wildcard_role.id

        # 1. Create TEACHING employee (no active class/subject/timetable assignments)
        c_t, t_emp = await asgi_request(
            "POST",
            "/admin/teachers",
            json_body={
                "email": f"trans.teach.{suf}@ekdant.edu",
                "password": "Password123!",
                "employee_code": f"EMP-TT-{suf}",
                "staff_type": "TEACHING",
                "designation": "Mathematics Teacher",
                "first_name": "Rohan",
                "last_name": "Verma",
                "joining_date": "2024-04-01",
                "base_salary": 35000.0,
            },
            token=self.admin_token,
        )
        self.assertEqual(c_t, 201, t_emp)
        t_id = t_emp["id"]
        t_uid = t_id
        self.assertEqual(await self._db_role_names_for_user(t_uid), {"TEACHER"})

        # TEACHING -> NON_TEACHING without role_ids (omitted, None, []) must fail 400
        for bad_payload in (
            {"staff_type": "NON_TEACHING"},
            {"staff_type": "NON_TEACHING", "role_ids": None},
            {"staff_type": "NON_TEACHING", "role_ids": []},
        ):
            code, err = await asgi_request(
                "PUT", f"/admin/teachers/{t_id}", json_body=bad_payload, token=self.admin_token
            )
            self.assertEqual(code, 400, f"Expected 400 for {bad_payload}, got {code}: {err}")

        # TEACHING -> NON_TEACHING with invalid roles returns 400 and leaves classification/roles/profile unchanged
        for invalid_role_name in ("TEACHER", "ADMIN", "SUPER_ADMIN", "PARENT", "STUDENT"):
            bad_rid = self.role_id_by_name[invalid_role_name]
            code, err = await asgi_request(
                "PUT",
                f"/admin/teachers/{t_id}",
                json_body={
                    "staff_type": "NON_TEACHING",
                    "designation": "Rollback Designation",
                    "first_name": "RollbackName",
                    "email": f"rollback.{suf}@ekdant.edu",
                    "role_ids": [bad_rid],
                },
                token=self.admin_token,
            )
            self.assertEqual(code, 400, f"Expected 400 for {invalid_role_name}, got {code}: {err}")

        code_wc, err_wc = await asgi_request(
            "PUT",
            f"/admin/teachers/{t_id}",
            json_body={
                "staff_type": "NON_TEACHING",
                "designation": "Rollback Wildcard",
                "role_ids": [wildcard_role_id],
            },
            token=self.admin_token,
        )
        self.assertEqual(code_wc, 400, err_wc)

        # Verify atomic rollback preserved original state completely
        c_chk, chk = await asgi_request("GET", f"/admin/teachers/{t_id}", token=self.admin_token)
        self.assertEqual(c_chk, 200)
        self.assertEqual(chk["staff_type"], "TEACHING")
        self.assertEqual(chk["designation"], "Mathematics Teacher")
        self.assertEqual(chk["first_name"], "Rohan")
        self.assertEqual(chk["email"], f"trans.teach.{suf}@ekdant.edu")
        self.assertEqual(await self._db_role_names_for_user(t_uid), {"TEACHER"})

        # TEACHING employee cannot disable portal login
        c_nl_t, err_nl_t = await asgi_request(
            "PUT",
            f"/admin/teachers/{t_id}",
            json_body={"login_enabled": False},
            token=self.admin_token,
        )
        self.assertEqual(c_nl_t, 400, err_nl_t)

        # 2. TEACHING -> NON_TEACHING with SWEEPER role removes TEACHER and assigns SWEEPER
        c_sw, sw = await asgi_request(
            "PUT",
            f"/admin/teachers/{t_id}",
            json_body={
                "staff_type": "NON_TEACHING",
                "designation": "Campus Sweeper",
                "role_ids": [self.role_id_by_name["SWEEPER"]],
            },
            token=self.admin_token,
        )
        self.assertEqual(c_sw, 200, sw)
        self.assertEqual(sw["staff_type"], "NON_TEACHING")
        self.assertEqual(sw["designation"], "Campus Sweeper")
        self.assertEqual(set(sw["roles"]), {"SWEEPER"})
        self.assertEqual(await self._db_role_names_for_user(t_uid), {"SWEEPER"})

        # Academic endpoint now blocks converted NON_TEACHING employee
        sw_token, _ = await self._login(f"trans.teach.{suf}@ekdant.edu", "Password123!")
        c_acad, _ = await asgi_request("GET", "/teacher/my-class-sections", token=sw_token)
        self.assertEqual(c_acad, 403)

        # 3. NON_TEACHING ACCOUNTANT -> TEACHING removes ACCOUNTANT and assigns TEACHER
        c_acc, acc = await asgi_request(
            "POST",
            "/admin/teachers",
            json_body={
                "email": f"trans.acc.{suf}@ekdant.edu",
                "password": "Password123!",
                "employee_code": f"EMP-AC-{suf}",
                "staff_type": "NON_TEACHING",
                "designation": "Accountant",
                "role_ids": [self.role_id_by_name["ACCOUNTANT"]],
                "first_name": "Nitin",
                "joining_date": "2024-04-01",
                "base_salary": 28000.0,
            },
            token=self.admin_token,
        )
        self.assertEqual(c_acc, 201, acc)
        acc_id = acc["id"]
        acc_uid = acc_id
        self.assertEqual(await self._db_role_names_for_user(acc_uid), {"ACCOUNTANT"})

        # Switching NON_TEACHING -> TEACHING without role_ids or with invalid roles must return 400 & stay unchanged
        c_missing, err_missing = await asgi_request(
            "PUT",
            f"/admin/teachers/{acc_id}",
            json_body={"staff_type": "TEACHING"},
            token=self.admin_token,
        )
        self.assertEqual(c_missing, 400, err_missing)
        for bad_name in ("ADMIN", "SUPER_ADMIN", "PARENT", "STUDENT"):
            code_bad, _ = await asgi_request(
                "PUT",
                f"/admin/teachers/{acc_id}",
                json_body={
                    "staff_type": "TEACHING",
                    "designation": "BadPromote",
                    "role_ids": [self.role_id_by_name[bad_name]],
                },
                token=self.admin_token,
            )
            self.assertEqual(code_bad, 400)
        code_bad_wc, _ = await asgi_request(
            "PUT",
            f"/admin/teachers/{acc_id}",
            json_body={"staff_type": "TEACHING", "role_ids": [wildcard_role_id]},
            token=self.admin_token,
        )
        self.assertEqual(code_bad_wc, 400)
        self.assertEqual(await self._db_role_names_for_user(acc_uid), {"ACCOUNTANT"})

        # Valid transition with TEACHER role replaces ACCOUNTANT completely with TEACHER
        c_prom, prom = await asgi_request(
            "PUT",
            f"/admin/teachers/{acc_id}",
            json_body={
                "staff_type": "TEACHING",
                "designation": "Commerce Teacher",
                "role_ids": [self.role_id_by_name["TEACHER"]],
            },
            token=self.admin_token,
        )
        self.assertEqual(c_prom, 200, prom)
        self.assertEqual(prom["staff_type"], "TEACHING")
        self.assertEqual(prom["designation"], "Commerce Teacher")
        self.assertEqual(set(prom["roles"]), {"TEACHER"})
        self.assertEqual(await self._db_role_names_for_user(acc_uid), {"TEACHER"})

        prom_token, prom_role = await self._login(f"trans.acc.{suf}@ekdant.edu", "Password123!")
        self.assertEqual(prom_role, "TEACHER")
        c_prom_acad, _ = await asgi_request("GET", "/teacher/my-class-sections", token=prom_token)
        self.assertEqual(c_prom_acad, 200)

        # 4. Non-login employee cannot become TEACHING without enabling login and cannot take portal roles
        c_nl3, nl3 = await asgi_request(
            "POST",
            "/admin/teachers",
            json_body={
                "employee_code": f"EMP-NL3-{suf}",
                "staff_type": "NON_TEACHING",
                "designation": "Guard",
                "login_enabled": False,
                "first_name": "Bhim",
                "joining_date": "2024-04-01",
                "base_salary": 11000.0,
            },
            token=self.admin_token,
        )
        self.assertEqual(c_nl3, 201, nl3)
        c_nl_t, _ = await asgi_request(
            "PUT",
            f"/admin/teachers/{nl3['id']}",
            json_body={"staff_type": "TEACHING"},
            token=self.admin_token,
        )
        self.assertEqual(c_nl_t, 400)
        c_nl_r, _ = await asgi_request(
            "PUT",
            f"/admin/teachers/{nl3['id']}",
            json_body={"role_ids": [self.role_id_by_name["SWEEPER"]]},
            token=self.admin_token,
        )
        self.assertEqual(c_nl_r, 400)
        self.assertEqual(await self._db_role_names_for_user(nl3["id"]), set())

        # Disabling login on a NON_TEACHING employee clears portal operational roles
        c_lib, lib = await asgi_request(
            "POST",
            "/admin/teachers",
            json_body={
                "email": f"dis.lib.{suf}@ekdant.edu",
                "password": "Password123!",
                "employee_code": f"EMP-DL-{suf}",
                "staff_type": "NON_TEACHING",
                "designation": "Librarian",
                "role_ids": [self.role_id_by_name["LIBRARIAN"]],
                "first_name": "Tara",
                "joining_date": "2024-04-01",
                "base_salary": 22000.0,
            },
            token=self.admin_token,
        )
        self.assertEqual(c_lib, 201, lib)
        c_dis, dis = await asgi_request(
            "PUT",
            f"/admin/teachers/{lib['id']}",
            json_body={"login_enabled": False},
            token=self.admin_token,
        )
        self.assertEqual(c_dis, 200, dis)
        self.assertFalse(dis["is_active"])
        self.assertEqual(dis["roles"], [])
        self.assertEqual(await self._db_role_names_for_user(lib["id"]), set())

    async def test_phase21_admin_super_admin_protections_on_transitions(self):
        suf = secrets.token_hex(4)
        from config.security import hash_password

        async with self.session_factory() as db:
            admin_user = User(
                email=f"linked.adm.{suf}@ekdant.edu",
                phone_number=f"95{int(suf[:6], 16) % 100000000:08d}",
                password_hash=hash_password("Password123!"),
                is_active=True,
            )
            db.add(admin_user)
            await db.flush()
            db.add(UserRole(user_id=str(admin_user.id), role_id=self.role_id_by_name["ADMIN"]))
            db.add(Admin(id=str(admin_user.id), first_name="Amit", last_name="Rao", designation="School Admin"))
            await db.commit()
            linked_uid = str(admin_user.id)

        # Link ADMIN user under SUPER_ADMIN with SCHOOL_ADMIN operational role
        c_lnk, lnk = await asgi_request(
            "POST",
            "/admin/teachers/link-existing",
            json_body={
                "user_id": linked_uid,
                "employee_code": f"EMP-LNK-{suf}",
                "staff_type": "NON_TEACHING",
                "designation": "School Admin",
                "first_name": "Amit",
                "last_name": "Rao",
                "role_ids": [self.role_id_by_name["SCHOOL_ADMIN"]],
                "joining_date": "2024-04-01",
                "base_salary": 50000.0,
            },
            token=self.super_token,
        )
        self.assertEqual(c_lnk, 201, lnk)
        emp_id = lnk["id"]
        self.assertEqual(await self._db_role_names_for_user(linked_uid), {"ADMIN", "SCHOOL_ADMIN"})

        # Non-SUPER_ADMIN (plain ADMIN) cannot transition an ADMIN-linked employee (403)
        c_forbid, _ = await asgi_request(
            "PUT",
            f"/admin/teachers/{emp_id}",
            json_body={
                "staff_type": "TEACHING",
                "role_ids": [self.role_id_by_name["TEACHER"]],
            },
            token=self.admin_token,
        )
        self.assertEqual(c_forbid, 403)
        self.assertEqual(await self._db_role_names_for_user(linked_uid), {"ADMIN", "SCHOOL_ADMIN"})

        # SUPER_ADMIN transitioning ADMIN employee NON_TEACHING -> TEACHING keeps ADMIN & replaces SCHOOL_ADMIN with TEACHER
        c_up1, up1 = await asgi_request(
            "PUT",
            f"/admin/teachers/{emp_id}",
            json_body={
                "staff_type": "TEACHING",
                "designation": "Principal & Math Teacher",
                "role_ids": [self.role_id_by_name["TEACHER"]],
            },
            token=self.super_token,
        )
        self.assertEqual(c_up1, 200, up1)
        self.assertEqual(up1["staff_type"], "TEACHING")
        self.assertEqual(set(up1["roles"]), {"ADMIN", "TEACHER"})
        self.assertEqual(await self._db_role_names_for_user(linked_uid), {"ADMIN", "TEACHER"})

        # SUPER_ADMIN transitioning back TEACHING -> NON_TEACHING with LIBRARIAN removes TEACHER & preserves ADMIN
        c_up2, up2 = await asgi_request(
            "PUT",
            f"/admin/teachers/{emp_id}",
            json_body={
                "staff_type": "NON_TEACHING",
                "designation": "Admin Head",
                "role_ids": [self.role_id_by_name["LIBRARIAN"]],
            },
            token=self.super_token,
        )
        self.assertEqual(c_up2, 200, up2)
        self.assertEqual(up2["staff_type"], "NON_TEACHING")
        self.assertEqual(set(up2["roles"]), {"ADMIN", "LIBRARIAN"})
        self.assertEqual(await self._db_role_names_for_user(linked_uid), {"ADMIN", "LIBRARIAN"})

        # Cannot downgrade an ADMIN account to non-login via login_enabled=False
        c_nl_adm, _ = await asgi_request(
            "PUT",
            f"/admin/teachers/{emp_id}",
            json_body={"login_enabled": False},
            token=self.super_token,
        )
        self.assertEqual(c_nl_adm, 400)
        self.assertEqual(await self._db_role_names_for_user(linked_uid), {"ADMIN", "LIBRARIAN"})

        # Plain ADMIN still blocked (403) and SUPER_ADMIN update with login_enabled=True preserves ADMIN
        c_adm_en, _ = await asgi_request(
            "PUT",
            f"/admin/teachers/{emp_id}",
            json_body={"login_enabled": True, "role_ids": [self.role_id_by_name["SCHOOL_ADMIN"]]},
            token=self.admin_token,
        )
        self.assertEqual(c_adm_en, 403)
        c_sa_en, sa_en = await asgi_request(
            "PUT",
            f"/admin/teachers/{emp_id}",
            json_body={"login_enabled": True, "role_ids": [self.role_id_by_name["SCHOOL_ADMIN"]]},
            token=self.super_token,
        )
        self.assertEqual(c_sa_en, 200, sa_en)
        self.assertEqual(set(sa_en["roles"]), {"ADMIN", "SCHOOL_ADMIN"})
        self.assertEqual(await self._db_role_names_for_user(linked_uid), {"ADMIN", "SCHOOL_ADMIN"})

    async def test_phase22_enable_login_for_non_login_employee_and_role_enforcement(self):
        suf = secrets.token_hex(4)

        async with self.session_factory() as db:
            star_perm = (
                await db.execute(select(Permission).where(Permission.permission_code == "*"))
            ).scalar_one_or_none()
            if not star_perm:
                star_perm = Permission(
                    permission_code="*",
                    permission_name="Wildcard All Permissions",
                    category="SYSTEM",
                )
                db.add(star_perm)
                await db.flush()
            wildcard_role = Role(
                role_name=f"WILDCARD_NL_{suf}",
                role_label="Wildcard NL",
                is_system=False,
            )
            db.add(wildcard_role)
            await db.flush()
            db.add(RolePermission(role_id=wildcard_role.id, permission_id=star_perm.id))

            custom_teach_helper = Role(
                role_name=f"COORD_{suf.upper()}",
                role_label="Academic Coordinator",
                is_system=False,
            )
            db.add(custom_teach_helper)
            await db.commit()
            wildcard_role_id = wildcard_role.id
            custom_role_id = custom_teach_helper.id

        # Create non-login Sweeper
        c_nl, nl = await asgi_request(
            "POST",
            "/admin/teachers",
            json_body={
                "employee_code": f"EMP-SWP-EN-{suf}",
                "staff_type": "NON_TEACHING",
                "designation": "Sweeper",
                "login_enabled": False,
                "first_name": "Suman",
                "joining_date": "2024-04-01",
                "base_salary": 14000.0,
            },
            token=self.admin_token,
        )
        self.assertEqual(c_nl, 201, nl)
        nl_id = nl["id"]
        orig_email = nl["email"]
        self.assertTrue(orig_email.endswith(".invalid"))
        self.assertFalse(nl["is_active"])
        self.assertEqual(nl["roles"], [])

        # Missing/invalid .invalid email or missing password must fail validation and leave account unchanged
        for expected_code, bad_creds in (
            (400, {"login_enabled": True, "password": "Password123!", "role_ids": [self.role_id_by_name["SWEEPER"]]}),
            (
                422,
                {
                    "login_enabled": True,
                    "email": f"bad.{suf}@ekdant.invalid",
                    "password": "Password123!",
                    "role_ids": [self.role_id_by_name["SWEEPER"]],
                },
            ),
            (
                400,
                {
                    "login_enabled": True,
                    "email": f"suman.{suf}@ekdant.edu",
                    "role_ids": [self.role_id_by_name["SWEEPER"]],
                },
            ),
        ):
            c_err, err_body = await asgi_request(
                "PUT", f"/admin/teachers/{nl_id}", json_body=bad_creds, token=self.admin_token
            )
            self.assertEqual(c_err, expected_code, f"Expected {expected_code} for {bad_creds}: {err_body}")

        # A. Non-login Sweeper -> login_enabled=True without role_ids (omitted, None, []) -> 400 & no DB changes
        for bad_role_payload in (
            {"login_enabled": True, "email": f"suman.{suf}@ekdant.edu", "password": "Password123!"},
            {
                "login_enabled": True,
                "email": f"suman.{suf}@ekdant.edu",
                "password": "Password123!",
                "role_ids": None,
            },
            {
                "login_enabled": True,
                "email": f"suman.{suf}@ekdant.edu",
                "password": "Password123!",
                "role_ids": [],
            },
        ):
            c_a, err_a = await asgi_request(
                "PUT", f"/admin/teachers/{nl_id}", json_body=bad_role_payload, token=self.admin_token
            )
            self.assertEqual(c_a, 400, f"Expected 400 for {bad_role_payload}: {err_a}")

        # C. Non-login NON_TEACHING employee -> login_enabled=True with TEACHER role -> 400
        c_c, err_c = await asgi_request(
            "PUT",
            f"/admin/teachers/{nl_id}",
            json_body={
                "login_enabled": True,
                "email": f"suman.{suf}@ekdant.edu",
                "password": "Password123!",
                "role_ids": [self.role_id_by_name["TEACHER"]],
            },
            token=self.admin_token,
        )
        self.assertEqual(c_c, 400, err_c)

        # D. Non-login employee -> login_enabled=True with invalid / disallowed system / wildcard roles -> 400
        for bad_rid in (
            999999,
            self.role_id_by_name["ADMIN"],
            self.role_id_by_name["SUPER_ADMIN"],
            self.role_id_by_name["PARENT"],
            self.role_id_by_name["STUDENT"],
            wildcard_role_id,
        ):
            c_d, err_d = await asgi_request(
                "PUT",
                f"/admin/teachers/{nl_id}",
                json_body={
                    "login_enabled": True,
                    "email": f"suman.{suf}@ekdant.edu",
                    "password": "Password123!",
                    "role_ids": [bad_rid],
                },
                token=self.admin_token,
            )
            self.assertEqual(c_d, 400, f"Expected 400 for role_id={bad_rid}: {err_d}")

        # Verify zero DB changes across all failed attempts
        async with self.session_factory() as db:
            u_row = await db.get(User, nl_id)
            t_row = await db.get(Teacher, nl_id)
            self.assertEqual(u_row.email, orig_email)
            self.assertFalse(u_row.is_active)
            self.assertEqual(t_row.staff_type, "NON_TEACHING")
        self.assertEqual(await self._db_role_names_for_user(nl_id), set())

        _limiter.reset()
        c_pre_login, _ = await asgi_request(
            "POST", "/auth/login", json_body={"username": f"suman.{suf}@ekdant.edu", "password": "Password123!"}
        )
        self.assertEqual(c_pre_login, 401)

        # B. Non-login Sweeper -> login enabled with valid email, password, SWEEPER role -> 200 & active auth
        c_b, body_b = await asgi_request(
            "PUT",
            f"/admin/teachers/{nl_id}",
            json_body={
                "login_enabled": True,
                "email": f"suman.{suf}@ekdant.edu",
                "password": "Password123!",
                "role_ids": [self.role_id_by_name["SWEEPER"]],
            },
            token=self.admin_token,
        )
        self.assertEqual(c_b, 200, body_b)
        self.assertTrue(body_b["is_active"])
        self.assertEqual(body_b["email"], f"suman.{suf}@ekdant.edu")
        self.assertEqual(body_b["staff_type"], "NON_TEACHING")
        self.assertEqual(body_b["roles"], ["SWEEPER"])
        self.assertEqual(await self._db_role_names_for_user(nl_id), {"SWEEPER"})

        swp_token, swp_role = await self._login(f"suman.{suf}@ekdant.edu", "Password123!")
        self.assertEqual(swp_role, "SWEEPER")
        c_perm, perm_body = await asgi_request("GET", "/auth/me/permissions", token=swp_token)
        self.assertEqual(c_perm, 200, perm_body)
        self.assertEqual(perm_body["primary_role"], "SWEEPER")
        self.assertEqual([r["role_name"] for r in perm_body["roles"]], ["SWEEPER"])
        self.assertEqual(perm_body["permissions"], [])
        self.assertFalse(perm_body["has_all_permissions"])
        c_swp_acad, _ = await asgi_request("GET", "/teacher/my-class-sections", token=swp_token)
        self.assertEqual(c_swp_acad, 403)
        c_swp_adm, _ = await asgi_request("GET", "/admin/teachers", token=swp_token)
        self.assertEqual(c_swp_adm, 403)

        # E. Non-login employee enabled as TEACHING gets TEACHER + validates additional custom role
        c_nl_t2, nl_t2 = await asgi_request(
            "POST",
            "/admin/teachers",
            json_body={
                "employee_code": f"EMP-NLT-{suf}",
                "staff_type": "NON_TEACHING",
                "designation": "Lab Assistant",
                "login_enabled": False,
                "first_name": "Komal",
                "joining_date": "2024-04-01",
                "base_salary": 18000.0,
            },
            token=self.admin_token,
        )
        self.assertEqual(c_nl_t2, 201, nl_t2)
        c_e, body_e = await asgi_request(
            "PUT",
            f"/admin/teachers/{nl_t2['id']}",
            json_body={
                "staff_type": "TEACHING",
                "designation": "Science Coordinator",
                "login_enabled": True,
                "email": f"komal.{suf}@ekdant.edu",
                "password": "Password123!",
                "role_ids": [custom_role_id],
            },
            token=self.admin_token,
        )
        self.assertEqual(c_e, 200, body_e)
        self.assertTrue(body_e["is_active"])
        self.assertEqual(body_e["staff_type"], "TEACHING")
        self.assertEqual(set(body_e["roles"]), {f"COORD_{suf.upper()}", "TEACHER"})
        self.assertEqual(await self._db_role_names_for_user(nl_t2["id"]), {f"COORD_{suf.upper()}", "TEACHER"})

        komal_token, komal_role = await self._login(f"komal.{suf}@ekdant.edu", "Password123!")
        self.assertEqual(komal_role, "TEACHER")
        c_k_acad, _ = await asgi_request("GET", "/teacher/my-class-sections", token=komal_token)
        self.assertEqual(c_k_acad, 200)
