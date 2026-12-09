"""Phase 3 tests: Common staff attendance, staff-type holiday validation,
common leave workflows, /staff/* self-service, /teacher/* self-service RBAC,
granular attendance/leave permissions, and Parent/Student portal preservation.

Requires `TEST_DATABASE_URL` (asyncpg URL) pointing to an isolated test DB
initialized with db/schema.sql + seed_admin.py + seed_demo.py.
"""
import json
import os
import secrets
import unittest
from datetime import date
from pathlib import Path
from urllib.parse import urlencode

from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.api.rate_limit import _limiter
from app.models import (
    AcademicSession,
    Admin,
    ClassSection,
    Permission,
    Role,
    RolePermission,
    SalaryHistory,
    StaffLeave,
    Student,
    StudentAcademicEnrollment,
    Teacher,
    TeacherSalaryLedger,
    TeacherStatusEnum,
    User,
    UserRole,
)
from app.models.attendance import TeacherAttendanceLog
from app.models.holiday import Holiday, HolidayTargetEnum
from app.services.seed_permissions import OPERATIONAL_ROLE_DEFAULTS, seed_permissions
from config.database import get_async_db
from config.security import hash_password
from main import app

TEST_DATABASE_URL = os.environ.get("TEST_DATABASE_URL")
ROOT_DIR = Path(__file__).resolve().parents[1]


async def asgi_request(
    method: str,
    path: str,
    *,
    json_body: dict | None = None,
    query: dict | None = None,
    token: str | None = None,
    client_ip: str = "127.0.0.20",
) -> tuple[int, dict | list | str | None]:
    headers: list[tuple[bytes, bytes]] = [(b"x-forwarded-for", client_ip.encode("ascii"))]
    body_bytes = b""
    if json_body is not None:
        body_bytes = json.dumps(json_body).encode("utf-8")
        headers.append((b"content-type", b"application/json"))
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


@unittest.skipUnless(TEST_DATABASE_URL, "TEST_DATABASE_URL not set; skipping Phase 3 API tests")
class Phase3CommonAttendanceLeaveSelfServiceTests(unittest.IsolatedAsyncioTestCase):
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

        async with self.session_factory() as db:
            await seed_permissions(db)
            roles = (await db.execute(select(Role))).scalars().all()
            self.role_id_by_name = {r.role_name: r.id for r in roles}
            super_role_id = self.role_id_by_name["SUPER_ADMIN"]
            existing_super = (
                await db.execute(
                    select(User)
                    .join(UserRole, UserRole.user_id == User.id)
                    .where(UserRole.role_id == super_role_id)
                    .limit(1)
                )
            ).scalar_one_or_none()
            if not existing_super:
                su = User(
                    email="superadmin.phase3@ekdant.edu",
                    phone_number="9000090003",
                    password_hash=hash_password("SuperPass123!"),
                    is_active=True,
                )
                db.add(su)
                await db.flush()
                db.add(UserRole(user_id=str(su.id), role_id=super_role_id))
                db.add(Admin(id=str(su.id), first_name="Super", last_name="Admin", designation="Director"))
                await db.commit()
                self.super_email = "superadmin.phase3@ekdant.edu"
            else:
                existing_super.password_hash = hash_password("SuperPass123!")
                existing_super.is_active = True
                await db.commit()
                self.super_email = existing_super.email

            session = (
                await db.execute(select(AcademicSession).where(AcademicSession.is_current.is_(True)).limit(1))
            ).scalar_one()
            self.session_id = session.id

        self.super_token, _ = await self._login(self.super_email, "SuperPass123!")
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

    async def _create_employee(
        self,
        *,
        suf: str,
        tag: str,
        staff_type: str,
        designation: str,
        first_name: str,
        role_names: list[str] | None = None,
        login_enabled: bool = True,
        joining_date: str = "2025-04-01",
        base_salary: float = 30000.0,
    ) -> dict:
        payload: dict = {
            "employee_code": f"EMP-P3-{tag}-{suf}",
            "staff_type": staff_type,
            "designation": designation,
            "login_enabled": login_enabled,
            "first_name": first_name,
            "joining_date": joining_date,
            "base_salary": base_salary,
        }
        if login_enabled:
            payload["email"] = f"p3.{tag.lower()}.{suf}@ekdant.edu"
            payload["password"] = "Password123!"
        if role_names is not None:
            payload["role_ids"] = [self.role_id_by_name[rn] for rn in role_names]
        code, body = await asgi_request("POST", "/admin/teachers", json_body=payload, token=self.admin_token)
        self.assertEqual(code, 201, f"Employee create failed ({tag}): {body}")
        return body

    async def test_phase3_common_attendance_crud_filters_validation_and_summary(self):
        suf = secrets.token_hex(4)
        teach = await self._create_employee(
            suf=suf,
            tag="TCH",
            staff_type="TEACHING",
            designation="Mathematics Teacher",
            first_name="Rahul",
        )
        acc = await self._create_employee(
            suf=suf,
            tag="ACC",
            staff_type="NON_TEACHING",
            designation="Accountant",
            first_name="Raj",
            role_names=["ACCOUNTANT"],
        )
        swp_nl = await self._create_employee(
            suf=suf,
            tag="SWP",
            staff_type="NON_TEACHING",
            designation="Sweeper",
            first_name="Suman",
            login_enabled=False,
        )
        susp_emp = await self._create_employee(
            suf=suf,
            tag="SUSP",
            staff_type="NON_TEACHING",
            designation="Librarian",
            first_name="Neha",
            role_names=["LIBRARIAN"],
        )
        left_emp = await self._create_employee(
            suf=suf,
            tag="LEFT",
            staff_type="NON_TEACHING",
            designation="Guard",
            first_name="Vikram",
            login_enabled=False,
        )

        # Suspend susp_emp; mark left_emp LEFT with leaving_date 2026-04-10
        c_s, _ = await asgi_request(
            "PUT",
            f"/admin/teachers/{susp_emp['id']}",
            json_body={"status": "SUSPENDED"},
            token=self.admin_token,
        )
        self.assertEqual(c_s, 200)

        # 1. TEACHING single attendance
        c1, r1 = await asgi_request(
            "POST",
            "/admin/teacher-attendance",
            json_body={
                "teacher_id": teach["id"],
                "attendance_date": "2026-05-04",
                "status": "PRESENT",
                "remarks": "On time",
            },
            token=self.admin_token,
        )
        self.assertEqual(c1, 201, r1)
        self.assertEqual(r1["staff_type"], "TEACHING")

        # 2. NON_TEACHING single attendance (including non-login Sweeper)
        c2, r2 = await asgi_request(
            "POST",
            "/admin/teacher-attendance",
            json_body={
                "teacher_id": swp_nl["id"],
                "attendance_date": "2026-05-04",
                "status": "ABSENT",
                "remarks": "Uninformed",
            },
            token=self.admin_token,
        )
        self.assertEqual(c2, 201, r2)
        self.assertEqual(r2["staff_type"], "NON_TEACHING")

        # 5. Duplicate attendance date handling (same employee + date upserts with 1 DB row, no duplicates)
        c_dup_dt, r_dup_dt = await asgi_request(
            "POST",
            "/admin/teacher-attendance",
            json_body={
                "teacher_id": swp_nl["id"],
                "attendance_date": "2026-05-04",
                "status": "LATE",
                "remarks": "Arrived at 9:30",
            },
            token=self.admin_token,
        )
        self.assertEqual(c_dup_dt, 201, r_dup_dt)
        self.assertEqual(r_dup_dt["status"], "LATE")
        async with self.session_factory() as db:
            cnt = (
                await db.execute(
                    select(func.count(TeacherAttendanceLog.id)).where(
                        TeacherAttendanceLog.teacher_id == swp_nl["id"],
                        TeacherAttendanceLog.attendance_date == date(2026, 5, 4),
                    )
                )
            ).scalar_one()
            self.assertEqual(cnt, 1)

        # 3. Mixed bulk attendance (TEACHING + NON_TEACHING + SUSPENDED employee)
        c3, r3 = await asgi_request(
            "POST",
            "/admin/teacher-attendance/bulk",
            json_body={
                "attendance_date": "2026-05-05",
                "records": [
                    {"teacher_id": teach["id"], "status": "PRESENT"},
                    {"teacher_id": acc["id"], "status": "HALF_DAY"},
                    {"teacher_id": swp_nl["id"], "status": "PRESENT"},
                    {"teacher_id": susp_emp["id"], "status": "EXCUSED"},
                ],
            },
            token=self.admin_token,
        )
        self.assertEqual(c3, 201, r3)
        self.assertEqual(r3["count"], 4)

        # 4. Duplicate employee IDs in bulk -> 400 and ZERO partial writes
        c_dup_bulk, err_dup_bulk = await asgi_request(
            "POST",
            "/admin/teacher-attendance/bulk",
            json_body={
                "attendance_date": "2026-05-06",
                "records": [
                    {"teacher_id": teach["id"], "status": "PRESENT"},
                    {"teacher_id": teach["id"], "status": "ABSENT"},
                ],
            },
            token=self.admin_token,
        )
        self.assertEqual(c_dup_bulk, 400, err_dup_bulk)
        c_chk_06, chk_06 = await asgi_request(
            "GET",
            "/admin/teacher-attendance",
            query={"start_date": "2026-05-06", "end_date": "2026-05-06", "teacher_id": teach["id"]},
            token=self.admin_token,
        )
        self.assertEqual(c_chk_06, 200)
        self.assertEqual(len(chk_06), 0)

        # 7 & 8. LEFT employee rejection & joining/leaving date validation (also bulk atomicity)
        c_before, _ = await asgi_request(
            "POST",
            "/admin/teacher-attendance",
            json_body={"teacher_id": teach["id"], "attendance_date": "2025-03-31", "status": "PRESENT"},
            token=self.admin_token,
        )
        self.assertEqual(c_before, 400)

        # Mark historical attendance for left_emp BEFORE setting LEFT, then mark left_emp LEFT
        c_hist_l, hist_l = await asgi_request(
            "POST",
            "/admin/teacher-attendance",
            json_body={"teacher_id": left_emp["id"], "attendance_date": "2026-04-08", "status": "PRESENT"},
            token=self.admin_token,
        )
        self.assertEqual(c_hist_l, 201, hist_l)
        c_set_left, _ = await asgi_request(
            "PUT",
            f"/admin/teachers/{left_emp['id']}",
            json_body={"status": "LEFT", "leaving_date": "2026-04-10"},
            token=self.admin_token,
        )
        self.assertEqual(c_set_left, 200)

        # Reject LEFT employee in single, bulk (with zero partial writes for acc), and PUT update
        c_left_single, _ = await asgi_request(
            "POST",
            "/admin/teacher-attendance",
            json_body={"teacher_id": left_emp["id"], "attendance_date": "2026-04-09", "status": "ABSENT"},
            token=self.admin_token,
        )
        self.assertEqual(c_left_single, 400)
        c_left_bulk, _ = await asgi_request(
            "POST",
            "/admin/teacher-attendance/bulk",
            json_body={
                "attendance_date": "2026-05-07",
                "records": [
                    {"teacher_id": acc["id"], "status": "PRESENT"},
                    {"teacher_id": left_emp["id"], "status": "ABSENT"},
                ],
            },
            token=self.admin_token,
        )
        self.assertEqual(c_left_bulk, 400)
        c_no_07, no_07 = await asgi_request(
            "GET",
            "/admin/teacher-attendance",
            query={"teacher_id": acc["id"], "start_date": "2026-05-07", "end_date": "2026-05-07"},
            token=self.admin_token,
        )
        self.assertEqual(c_no_07, 200)
        self.assertEqual(len(no_07), 0)

        c_put_left, _ = await asgi_request(
            "PUT",
            f"/admin/teacher-attendance/{hist_l['id']}",
            json_body={"status": "ABSENT"},
            token=self.admin_token,
        )
        self.assertEqual(c_put_left, 400)

        # 6. Attendance update & delete on active employee
        c_upd, upd = await asgi_request(
            "PUT",
            f"/admin/teacher-attendance/{r1['id']}",
            json_body={"status": "HALF_DAY", "remarks": "Left early"},
            token=self.admin_token,
        )
        self.assertEqual(c_upd, 200, upd)
        self.assertEqual(upd["status"], "HALF_DAY")
        self.assertEqual(upd["remarks"], "Left early")

        # 9-12. Status filter bug fix, employee_status, staff_type, designation, appointment date bounds
        # Verify status=LATE filters TeacherAttendanceLog.status (NOT Teacher.status)
        c_f_late, f_late = await asgi_request(
            "GET",
            "/admin/teacher-attendance",
            query={"status": "LATE", "start_date": "2026-05-01", "end_date": "2026-05-10"},
            token=self.admin_token,
        )
        self.assertEqual(c_f_late, 200, f_late)
        self.assertEqual([x["teacher_id"] for x in f_late], [swp_nl["id"]])

        # Invalid status -> 400 (no unhandled 500)
        c_bad_st, _ = await asgi_request(
            "GET",
            "/admin/teacher-attendance",
            query={"status": "BOGUS"},
            token=self.admin_token,
        )
        self.assertEqual(c_bad_st, 400)

        # employee_status filtering
        c_es_susp, es_susp = await asgi_request(
            "GET",
            "/admin/teacher-attendance",
            query={"employee_status": "SUSPENDED", "start_date": "2026-05-01", "end_date": "2026-05-10"},
            token=self.admin_token,
        )
        self.assertEqual(c_es_susp, 200)
        self.assertEqual([x["teacher_id"] for x in es_susp], [susp_emp["id"]])

        c_es_left, es_left = await asgi_request(
            "GET",
            "/admin/teacher-attendance",
            query={"employee_status": "LEFT"},
            token=self.admin_token,
        )
        self.assertEqual(c_es_left, 200)
        self.assertEqual([x["teacher_id"] for x in es_left], [left_emp["id"]])

        # staff_type filtering
        c_ft, ft = await asgi_request(
            "GET",
            "/admin/teacher-attendance",
            query={"staff_type": "NON_TEACHING", "start_date": "2026-05-04", "end_date": "2026-05-05"},
            token=self.admin_token,
        )
        self.assertEqual(c_ft, 200)
        self.assertTrue(len(ft) >= 4)
        self.assertTrue(all(x["staff_type"] == "NON_TEACHING" for x in ft))

        # designation filtering
        c_des, des = await asgi_request(
            "GET",
            "/admin/teacher-attendance",
            query={"designation": "Sweeper", "start_date": "2026-05-04", "end_date": "2026-05-05"},
            token=self.admin_token,
        )
        self.assertEqual(c_des, 200)
        self.assertEqual(len(des), 2)
        self.assertTrue(all(x["teacher_id"] == swp_nl["id"] for x in des))

        # Appointment-date filter excludes out-of-range DB logs
        async with self.session_factory() as db:
            db.add(
                TeacherAttendanceLog(
                    teacher_id=left_emp["id"],
                    attendance_date=date(2026, 4, 15),  # > leaving_date 2026-04-10
                    status="ABSENT",
                )
            )
            await db.commit()
        c_appt, appt_logs = await asgi_request(
            "GET",
            "/admin/teacher-attendance",
            query={"employee_id": left_emp["id"]},
            token=self.admin_token,
        )
        self.assertEqual(c_appt, 200)
        self.assertEqual([x["attendance_date"] for x in appt_logs], ["2026-04-08"])

        # 13. Employee attendance statistics summary
        c_sum, summary = await asgi_request(
            "GET",
            "/admin/teacher-attendance/summary",
            query={"employee_id": teach["id"], "start_date": "2026-05-04", "end_date": "2026-05-05"},
            token=self.admin_token,
        )
        self.assertEqual(c_sum, 200, summary)
        self.assertEqual(summary["total_records"], 2)  # 2026-05-04 HALF_DAY, 2026-05-05 PRESENT
        self.assertEqual(summary["present"], 1)
        self.assertEqual(summary["half_day"], 1)
        self.assertEqual(summary["attendance_percentage"], 75.0)
        self.assertEqual(len(summary["by_employee"]), 1)
        self.assertEqual(summary["by_employee"][0]["staff_type"], "TEACHING")

        # Delete attendance record
        c_del, _ = await asgi_request(
            "DELETE",
            f"/admin/teacher-attendance/{r1['id']}",
            token=self.admin_token,
        )
        self.assertEqual(c_del, 204)
        c_after_del, after_del = await asgi_request(
            "GET",
            "/admin/teacher-attendance",
            query={"employee_id": teach["id"], "start_date": "2026-05-04", "end_date": "2026-05-04"},
            token=self.admin_token,
        )
        self.assertEqual(c_after_del, 200)
        self.assertEqual(after_del, [])

    async def test_phase3_staff_type_holiday_validation_and_student_isolation(self):
        suf = secrets.token_hex(4)
        teach = await self._create_employee(
            suf=suf,
            tag="HTCH",
            staff_type="TEACHING",
            designation="Physics Teacher",
            first_name="Arun",
        )
        swp = await self._create_employee(
            suf=suf,
            tag="HSWP",
            staff_type="NON_TEACHING",
            designation="Sweeper",
            first_name="Mala",
            login_enabled=False,
        )

        # Create holidays: TEACHER-only, STUDENT-only, ALL
        h_teach_date = "2026-06-10"
        h_stu_date = "2026-06-11"
        h_all_date = "2026-06-12"
        for title, dt, target in (
            (f"Teachers Workshop {suf}", h_teach_date, "TEACHER"),
            (f"Students Sports Day {suf}", h_stu_date, "STUDENT"),
            (f"Republic School Holiday {suf}", h_all_date, "ALL"),
        ):
            ch, hh = await asgi_request(
                "POST",
                "/admin/holidays",
                json_body={
                    "academic_session_id": self.session_id,
                    "title": title,
                    "start_date": dt,
                    "end_date": dt,
                    "applicable_to": target,
                },
                token=self.admin_token,
            )
            self.assertEqual(ch, 201, hh)

        # 14. TEACHER holiday blocks TEACHING attendance
        c_ht_t, _ = await asgi_request(
            "POST",
            "/admin/teacher-attendance",
            json_body={"teacher_id": teach["id"], "attendance_date": h_teach_date, "status": "PRESENT"},
            token=self.admin_token,
        )
        self.assertEqual(c_ht_t, 400)

        # 15. TEACHER holiday does NOT block NON_TEACHING attendance (single & NON_TEACHING-only bulk)
        c_ht_nt, ht_nt = await asgi_request(
            "POST",
            "/admin/teacher-attendance",
            json_body={"teacher_id": swp["id"], "attendance_date": h_teach_date, "status": "PRESENT"},
            token=self.admin_token,
        )
        self.assertEqual(c_ht_nt, 201, ht_nt)

        # Reset and verify NON_TEACHING bulk on TEACHER holiday succeeds
        await asgi_request("DELETE", f"/admin/teacher-attendance/{ht_nt['id']}", token=self.admin_token)
        c_b_nt, b_nt = await asgi_request(
            "POST",
            "/admin/teacher-attendance/bulk",
            json_body={
                "attendance_date": h_teach_date,
                "records": [{"teacher_id": swp["id"], "status": "PRESENT"}],
            },
            token=self.admin_token,
        )
        self.assertEqual(c_b_nt, 201, b_nt)

        # 17. Mixed bulk on TEACHER holiday blocks the batch & causes ZERO partial writes
        await asgi_request(
            "DELETE",
            f"/admin/teacher-attendance/{(await asgi_request('GET', '/admin/teacher-attendance', query={'teacher_id': swp['id'], 'start_date': h_teach_date, 'end_date': h_teach_date}, token=self.admin_token))[1][0]['id']}",
            token=self.admin_token,
        )
        c_mix, _ = await asgi_request(
            "POST",
            "/admin/teacher-attendance/bulk",
            json_body={
                "attendance_date": h_teach_date,
                "records": [
                    {"teacher_id": swp["id"], "status": "PRESENT"},
                    {"teacher_id": teach["id"], "status": "PRESENT"},
                ],
            },
            token=self.admin_token,
        )
        self.assertEqual(c_mix, 400)
        c_chk_mix, chk_mix = await asgi_request(
            "GET",
            "/admin/teacher-attendance",
            query={"start_date": h_teach_date, "end_date": h_teach_date, "employee_id": swp["id"]},
            token=self.admin_token,
        )
        self.assertEqual(c_chk_mix, 200)
        self.assertEqual(chk_mix, [])

        # 16. ALL holiday blocks BOTH TEACHING and NON_TEACHING
        for emp in (teach, swp):
            c_all, _ = await asgi_request(
                "POST",
                "/admin/teacher-attendance",
                json_body={"teacher_id": emp["id"], "attendance_date": h_all_date, "status": "PRESENT"},
                token=self.admin_token,
            )
            self.assertEqual(c_all, 400)

        # PUT update also blocked if record falls on an applicable holiday
        c_pre, pre_log = await asgi_request(
            "POST",
            "/admin/teacher-attendance",
            json_body={"teacher_id": teach["id"], "attendance_date": "2026-06-15", "status": "PRESENT"},
            token=self.admin_token,
        )
        self.assertEqual(c_pre, 201)
        ch_after, _ = await asgi_request(
            "POST",
            "/admin/holidays",
            json_body={
                "academic_session_id": self.session_id,
                "title": f"Sudden Teaching Holiday {suf}",
                "start_date": "2026-06-15",
                "end_date": "2026-06-15",
                "applicable_to": "TEACHER",
            },
            token=self.admin_token,
        )
        self.assertEqual(ch_after, 201)
        c_put_hol, _ = await asgi_request(
            "PUT",
            f"/admin/teacher-attendance/{pre_log['id']}",
            json_body={"status": "ABSENT"},
            token=self.admin_token,
        )
        self.assertEqual(c_put_hol, 400)

        # 18. Existing student holiday behavior unchanged:
        # STUDENT holiday does NOT block staff; TEACHER holiday does NOT block student; STUDENT holiday blocks student
        for emp in (teach, swp):
            c_stu_staff, _ = await asgi_request(
                "POST",
                "/admin/teacher-attendance",
                json_body={"teacher_id": emp["id"], "attendance_date": h_stu_date, "status": "PRESENT"},
                token=self.admin_token,
            )
            self.assertEqual(c_stu_staff, 201)

        sunita_token, _ = await self._login("sunitaw@ekdant.edu", "teacher123")
        c_cls, cls_rows = await asgi_request("GET", "/teacher/my-class-sections", token=sunita_token)
        self.assertEqual(c_cls, 200)
        cs_id = cls_rows[0]["class_section_id"]
        async with self.session_factory() as db:
            enroll = (
                await db.execute(
                    select(StudentAcademicEnrollment)
                    .where(StudentAcademicEnrollment.class_section_id == cs_id)
                    .limit(1)
                )
            ).scalar_one()
            enroll_id = enroll.id

        # Student attendance succeeds on TEACHER holiday, blocked on STUDENT holiday
        c_stu_ok, _ = await asgi_request(
            "POST",
            "/teacher/attendance",
            json_body={
                "class_section_id": cs_id,
                "attendance_date": h_teach_date,
                "records": [{"enrollment_id": enroll_id, "status": "PRESENT"}],
            },
            token=sunita_token,
        )
        self.assertEqual(c_stu_ok, 201)
        c_stu_blk, _ = await asgi_request(
            "POST",
            "/teacher/attendance",
            json_body={
                "class_section_id": cs_id,
                "attendance_date": h_stu_date,
                "records": [{"enrollment_id": enroll_id, "status": "PRESENT"}],
            },
            token=sunita_token,
        )
        self.assertEqual(c_stu_blk, 400)

    async def test_phase3_common_leave_engine_transitions_and_self_service_isolation(self):
        suf = secrets.token_hex(4)
        teach = await self._create_employee(
            suf=suf,
            tag="LTCH",
            staff_type="TEACHING",
            designation="English Teacher",
            first_name="Priya",
        )
        acc = await self._create_employee(
            suf=suf,
            tag="LACC",
            staff_type="NON_TEACHING",
            designation="Accountant",
            first_name="Raj",
            role_names=["ACCOUNTANT"],
        )
        nl_swp = await self._create_employee(
            suf=suf,
            tag="LSWP",
            staff_type="NON_TEACHING",
            designation="Sweeper",
            first_name="Bhola",
            login_enabled=False,
        )
        teach_token, _ = await self._login(teach["email"], "Password123!")
        acc_token, _ = await self._login(acc["email"], "Password123!")

        # 19 & 20. TEACHING and NON_TEACHING apply leave via /staff/leaves
        # Spoofed teacher_id in body is ignored (always uses authenticated staff's ID)
        c_lt, lt = await asgi_request(
            "POST",
            "/staff/leaves",
            json_body={
                "teacher_id": acc["id"],
                "leave_type": "casual",
                "start_date": "2026-07-01",
                "end_date": "2026-07-03",
                "reason": "Family travel",
            },
            token=teach_token,
        )
        self.assertEqual(c_lt, 201, lt)
        self.assertEqual(lt["teacher_id"], teach["id"])
        self.assertEqual(lt["status"], "PENDING")
        self.assertEqual(lt["leave_type"], "CASUAL")

        c_la, la = await asgi_request(
            "POST",
            "/staff/leaves",
            json_body={
                "leave_type": "SICK",
                "start_date": "2026-07-02",
                "end_date": "2026-07-04",
                "reason": "Medical rest",
            },
            token=acc_token,
        )
        self.assertEqual(c_la, 201, la)
        self.assertEqual(la["teacher_id"], acc["id"])
        self.assertEqual(la["status"], "PENDING")

        # 23. Overlapping leave rejected (both /staff/leaves and /admin/rstaff/leaves)
        c_ov1, _ = await asgi_request(
            "POST",
            "/staff/leaves",
            json_body={
                "leave_type": "SICK",
                "start_date": "2026-07-03",
                "end_date": "2026-07-05",
                "reason": "Overlap check",
            },
            token=teach_token,
        )
        self.assertEqual(c_ov1, 400)
        c_ov_adm, _ = await asgi_request(
            "POST",
            "/admin/rstaff/leaves",
            json_body={
                "teacher_id": acc["id"],
                "leave_type": "CASUAL",
                "start_date": "2026-07-04",
                "end_date": "2026-07-06",
                "reason": "Admin overlap check",
            },
            token=self.admin_token,
        )
        self.assertEqual(c_ov_adm, 400)

        # Invalid status at admin creation rejected (400)
        c_bad_init, _ = await asgi_request(
            "POST",
            "/admin/rstaff/leaves",
            json_body={
                "teacher_id": nl_swp["id"],
                "leave_type": "CASUAL",
                "start_date": "2026-07-10",
                "end_date": "2026-07-11",
                "reason": "Direct approve bypass",
                "status": "APPROVED",
            },
            token=self.admin_token,
        )
        self.assertEqual(c_bad_init, 400)

        # Admin creates valid leave for non-login Sweeper (PENDING)
        c_nl_l, nl_l = await asgi_request(
            "POST",
            "/admin/rstaff/leaves",
            json_body={
                "teacher_id": nl_swp["id"],
                "leave_type": "CASUAL",
                "start_date": "2026-07-10",
                "end_date": "2026-07-11",
                "reason": "Home repair",
            },
            token=self.admin_token,
        )
        self.assertEqual(c_nl_l, 201, nl_l)
        self.assertEqual(nl_l["staff_type"], "NON_TEACHING")

        # 21 & 22. Self-service leaves strictly isolated per employee; cross-cancel blocked (404)
        c_lt_list, lt_list = await asgi_request("GET", "/staff/leaves", token=teach_token)
        self.assertEqual(c_lt_list, 200)
        self.assertEqual([r["id"] for r in lt_list], [lt["id"]])

        c_la_list, la_list = await asgi_request("GET", "/staff/leaves", token=acc_token)
        self.assertEqual(c_la_list, 200)
        self.assertEqual([r["id"] for r in la_list], [la["id"]])

        c_cross_cancel, _ = await asgi_request(
            "PATCH",
            f"/staff/leaves/{lt['id']}/cancel",
            token=acc_token,
        )
        self.assertEqual(c_cross_cancel, 404)

        # 24. Pending leave cancellation works
        c_cancel, canceled = await asgi_request(
            "PATCH",
            f"/staff/leaves/{lt['id']}/cancel",
            token=teach_token,
        )
        self.assertEqual(c_cancel, 200, canceled)
        self.assertEqual(canceled["status"], "CANCELLED")

        # Re-applying on previously CANCELLED dates now succeeds cleanly
        c_reapply, lt2 = await asgi_request(
            "POST",
            "/staff/leaves",
            json_body={
                "leave_type": "SICK",
                "start_date": "2026-07-01",
                "end_date": "2026-07-02",
                "reason": "Re-applied leave",
            },
            token=teach_token,
        )
        self.assertEqual(c_reapply, 201, lt2)

        # 26-28. Admin approval, rejection, and strict state machine transitions
        # Cannot CANCEL via admin review
        c_adm_can, _ = await asgi_request(
            "PATCH",
            f"/admin/rstaff/leaves/{la['id']}/review",
            json_body={"status": "CANCELLED"},
            token=self.admin_token,
        )
        self.assertEqual(c_adm_can, 400)

        # Approve accountant's leave -> APPROVED
        c_app, app_res = await asgi_request(
            "PATCH",
            f"/admin/rstaff/leaves/{la['id']}/review",
            json_body={"status": "APPROVED"},
            token=self.admin_token,
        )
        self.assertEqual(c_app, 200, app_res)
        self.assertEqual(app_res["status"], "APPROVED")

        # 25. Approved leave cancellation rejected (400)
        c_app_can, _ = await asgi_request(
            "PATCH",
            f"/staff/leaves/{la['id']}/cancel",
            token=acc_token,
        )
        self.assertEqual(c_app_can, 400)

        # Invalid transition: APPROVED -> REJECTED rejected (400)
        c_app_rej, _ = await asgi_request(
            "PATCH",
            f"/admin/rstaff/leaves/{la['id']}/review",
            json_body={"status": "REJECTED"},
            token=self.admin_token,
        )
        self.assertEqual(c_app_rej, 400)

        # Reject teacher's second leave -> REJECTED; subsequent REJECTED -> APPROVED rejected (400)
        c_rej, rej_res = await asgi_request(
            "PATCH",
            f"/admin/rstaff/leaves/{lt2['id']}/review",
            json_body={"status": "REJECTED"},
            token=self.admin_token,
        )
        self.assertEqual(c_rej, 200, rej_res)
        self.assertEqual(rej_res["status"], "REJECTED")

        c_rej_app, _ = await asgi_request(
            "PATCH",
            f"/admin/rstaff/leaves/{lt2['id']}/review",
            json_body={"status": "APPROVED"},
            token=self.admin_token,
        )
        self.assertEqual(c_rej_app, 400)

        # CANCELLED -> APPROVED rejected (400)
        c_can_app, _ = await asgi_request(
            "PATCH",
            f"/admin/rstaff/leaves/{lt['id']}/review",
            json_body={"status": "APPROVED"},
            token=self.admin_token,
        )
        self.assertEqual(c_can_app, 400)

        # 29. Admin leave listing includes NON_TEACHING & supports staff_type/designation/employee_id/status/date range
        c_adm_nt, adm_nt = await asgi_request(
            "GET",
            "/admin/rstaff/leaves",
            query={"staff_type": "NON_TEACHING", "start_date": "2026-07-01", "end_date": "2026-07-31"},
            token=self.admin_token,
        )
        self.assertEqual(c_adm_nt, 200)
        self.assertTrue({acc["id"], nl_swp["id"]}.issubset({x["teacher_id"] for x in adm_nt}))
        self.assertNotIn(teach["id"], {x["teacher_id"] for x in adm_nt})
        self.assertTrue(all(x["staff_type"] == "NON_TEACHING" for x in adm_nt))

        c_adm_des, adm_des = await asgi_request(
            "GET",
            "/admin/rstaff/leaves",
            query={
                "designation": "Sweeper",
                "status": "PENDING",
                "start_date": "2026-07-01",
                "end_date": "2026-07-31",
            },
            token=self.admin_token,
        )
        self.assertEqual(c_adm_des, 200)
        self.assertEqual([x["id"] for x in adm_des], [nl_l["id"]])

        c_adm_range, adm_range = await asgi_request(
            "GET",
            "/admin/rstaff/leaves",
            query={"employee_id": acc["id"], "start_date": "2026-07-03", "end_date": "2026-07-05"},
            token=self.admin_token,
        )
        self.assertEqual(c_adm_range, 200)
        self.assertEqual([x["id"] for x in adm_range], [la["id"]])

    async def test_phase3_rbac_matrix_self_service_routes_and_portal_isolation(self):
        suf = secrets.token_hex(4)

        # Seed holidays (TEACHER-only + ALL) and staff accounts for SCHOOL_ADMIN, ACCOUNTANT, LIBRARIAN, SWEEPER, TEACHING
        await asgi_request(
            "POST",
            "/admin/holidays",
            json_body={
                "academic_session_id": self.session_id,
                "title": f"Faculty Prep Day {suf}",
                "start_date": "2026-08-03",
                "end_date": "2026-08-03",
                "applicable_to": "TEACHER",
            },
            token=self.admin_token,
        )
        await asgi_request(
            "POST",
            "/admin/holidays",
            json_body={
                "academic_session_id": self.session_id,
                "title": f"Independence Day {suf}",
                "start_date": "2026-08-15",
                "end_date": "2026-08-15",
                "applicable_to": "ALL",
            },
            token=self.admin_token,
        )

        sa_emp = await self._create_employee(
            suf=suf,
            tag="SA",
            staff_type="NON_TEACHING",
            designation="School Admin",
            first_name="Amit",
            role_names=["SCHOOL_ADMIN"],
        )
        acc_emp = await self._create_employee(
            suf=suf,
            tag="RACC",
            staff_type="NON_TEACHING",
            designation="Accountant",
            first_name="Raj",
            role_names=["ACCOUNTANT"],
        )
        lib_emp = await self._create_employee(
            suf=suf,
            tag="RLIB",
            staff_type="NON_TEACHING",
            designation="Librarian",
            first_name="Neha",
            role_names=["LIBRARIAN"],
        )
        swp_emp = await self._create_employee(
            suf=suf,
            tag="RSWP",
            staff_type="NON_TEACHING",
            designation="Sweeper",
            first_name="Suman",
            role_names=["SWEEPER"],
        )
        teach_emp = await self._create_employee(
            suf=suf,
            tag="RTCH",
            staff_type="TEACHING",
            designation="Chemistry Teacher",
            first_name="Meera",
        )

        # Add attendance + salary ledger + salary history rows for both swp_emp and teach_emp
        await asgi_request(
            "POST",
            "/admin/teacher-attendance/bulk",
            json_body={
                "attendance_date": "2026-08-04",
                "records": [
                    {"teacher_id": swp_emp["id"], "status": "PRESENT"},
                    {"teacher_id": teach_emp["id"], "status": "LATE"},
                ],
            },
            token=self.admin_token,
        )
        async with self.session_factory() as db:
            db.add_all(
                [
                    TeacherSalaryLedger(
                        teacher_id=swp_emp["id"],
                        transaction_type="CREDIT_BASE",
                        amount=15000.0,
                        transaction_date=date(2026, 7, 31),
                        description="Sweeper July credit",
                    ),
                    SalaryHistory(
                        teacher_id=swp_emp["id"],
                        pay_period_end=date(2026, 7, 31),
                        gross_salary=15000.0,
                        total_deductions=0.0,
                        net_salary=15000.0,
                        payout_status="PROCESSED",
                    ),
                    TeacherSalaryLedger(
                        teacher_id=teach_emp["id"],
                        transaction_type="CREDIT_BASE",
                        amount=42000.0,
                        transaction_date=date(2026, 7, 31),
                        description="Teacher July credit",
                    ),
                    SalaryHistory(
                        teacher_id=teach_emp["id"],
                        pay_period_end=date(2026, 7, 31),
                        gross_salary=42000.0,
                        total_deductions=500.0,
                        net_salary=41500.0,
                        payout_status="PROCESSED",
                    ),
                ]
            )
            await db.commit()

        sa_token, _ = await self._login(sa_emp["email"], "Password123!")
        acc_token, _ = await self._login(acc_emp["email"], "Password123!")
        lib_token, _ = await self._login(lib_emp["email"], "Password123!")
        swp_token, _ = await self._login(swp_emp["email"], "Password123!")
        teach_token, _ = await self._login(teach_emp["email"], "Password123!")
        parent_token, _ = await self._login("parent@ekdant.edu", "parent123")
        student_token, _ = await self._login("priya.student@ekdant.edu", "student123")
        sunita_token, _ = await self._login("sunitaw@ekdant.edu", "teacher123")

        # Verify SCHOOL_ADMIN holds dedicated staff_leave:* + teacher_attendance:* (still non-wildcard)
        c_sa_perm, sa_perm = await asgi_request("GET", "/auth/me/permissions", token=sa_token)
        self.assertEqual(c_sa_perm, 200)
        self.assertFalse(sa_perm["has_all_permissions"])
        for expected_code in (
            "teacher_attendance:read",
            "teacher_attendance:write",
            "staff_leave:read",
            "staff_leave:write",
            "staff_leave:approve",
        ):
            self.assertIn(expected_code, sa_perm["permissions"])

        # SCHOOL_ADMIN can mark attendance and review leave, but custom role WITHOUT teacher_attendance:write cannot
        c_sa_att, _ = await asgi_request(
            "POST",
            "/admin/teacher-attendance",
            json_body={"teacher_id": swp_emp["id"], "attendance_date": "2026-08-05", "status": "PRESENT"},
            token=sa_token,
        )
        self.assertEqual(c_sa_att, 201)

        # 32 & 33. SWEEPER, ACCOUNTANT, LIBRARIAN, TEACHER denied on administrative attendance & leave routes (403)
        for denied_token in (swp_token, acc_token, lib_token, teach_token):
            for method, path, body in (
                ("GET", "/admin/teacher-attendance", None),
                ("GET", "/admin/teacher-attendance/summary", None),
                ("POST", "/admin/teacher-attendance", {"teacher_id": swp_emp["id"], "attendance_date": "2026-08-06", "status": "PRESENT"}),
                ("GET", "/admin/rstaff/leaves", None),
                ("POST", "/admin/rstaff/leaves", {"teacher_id": swp_emp["id"], "leave_type": "CASUAL", "start_date": "2026-08-20", "end_date": "2026-08-20", "reason": "Denied"}),
            ):
                c_den, _ = await asgi_request(method, path, json_body=body, token=denied_token)
                self.assertEqual(c_den, 403, f"Expected 403 on {method} {path}")

        # Role holding ONLY teacher:write (no teacher_attendance:write) is denied on attendance & leaves
        c_tw_role, tw_role = await asgi_request(
            "POST",
            "/admin/access/roles",
            json_body={
                "role_name": f"ONLY_T_WRITE_{suf.upper()}",
                "role_label": "Only Teacher Write",
                "permission_codes": ["teacher:read", "teacher:write"],
            },
            token=self.super_token,
        )
        self.assertEqual(c_tw_role, 201, tw_role)
        c_tw_u, tw_u = await asgi_request(
            "POST",
            "/admin/teachers",
            json_body={
                "email": f"twonly.{suf}@ekdant.edu",
                "password": "Password123!",
                "employee_code": f"EMP-TWO-{suf}",
                "staff_type": "NON_TEACHING",
                "designation": "Profile Clerk",
                "first_name": "Karan",
                "joining_date": "2025-04-01",
                "base_salary": 20000.0,
                "role_ids": [tw_role["id"]],
            },
            token=self.admin_token,
        )
        self.assertEqual(c_tw_u, 201, tw_u)
        tw_token, _ = await self._login(f"twonly.{suf}@ekdant.edu", "Password123!")
        c_tw_att, _ = await asgi_request(
            "POST",
            "/admin/teacher-attendance",
            json_body={"teacher_id": swp_emp["id"], "attendance_date": "2026-08-06", "status": "PRESENT"},
            token=tw_token,
        )
        self.assertEqual(c_tw_att, 403)
        c_tw_lv, _ = await asgi_request("GET", "/admin/rstaff/leaves", token=tw_token)
        self.assertEqual(c_tw_lv, 403)

        # 30, 31, 32, 38. TEACHING & NON_TEACHING (Sweeper, Accountant, School Admin) access /staff/* cleanly
        for emp_obj, tok, expected_teacher_holiday_visible in (
            (teach_emp, teach_token, True),
            (swp_emp, swp_token, False),
            (acc_emp, acc_token, False),
            (sa_emp, sa_token, False),
        ):
            c_prof, prof = await asgi_request("GET", "/staff/profile", token=tok)
            self.assertEqual(c_prof, 200, prof)
            self.assertEqual(prof["id"], emp_obj["id"])
            self.assertEqual(prof["staff_type"], emp_obj["staff_type"])

            c_hol, hols = await asgi_request("GET", "/staff/holidays", token=tok)
            self.assertEqual(c_hol, 200)
            titles = {h["title"] for h in hols}
            self.assertIn(f"Independence Day {suf}", titles)
            if expected_teacher_holiday_visible:
                self.assertIn(f"Faculty Prep Day {suf}", titles)
            else:
                self.assertNotIn(f"Faculty Prep Day {suf}", titles)

            c_att, my_att = await asgi_request("GET", "/staff/my-attendance", token=tok)
            self.assertEqual(c_att, 200)
            self.assertEqual(my_att["teacher_id"], emp_obj["id"])

            c_sal, my_sal = await asgi_request("GET", "/staff/my-salary-history", token=tok)
            self.assertEqual(c_sal, 200, my_sal)
            self.assertEqual(my_sal["teacher_id"], emp_obj["id"])

        # Salary isolation verification: Sweeper sees 15000, Teacher sees 42000
        _, swp_sal = await asgi_request("GET", "/staff/my-salary-history", token=swp_token)
        self.assertEqual(swp_sal["total_credited"], 15000.0)
        self.assertEqual(len(swp_sal["salary_periods"]), 1)
        self.assertEqual(swp_sal["salary_periods"][0]["net_salary"], 15000.0)

        _, teach_sal = await asgi_request("GET", "/staff/my-salary-history", token=teach_token)
        self.assertEqual(teach_sal["total_credited"], 42000.0)
        self.assertEqual(teach_sal["salary_periods"][0]["net_salary"], 41500.0)

        # SCHOOL_ADMIN can approve Sweeper's self-service leave via staff_leave:approve
        c_swp_l, swp_l = await asgi_request(
            "POST",
            "/staff/leaves",
            json_body={
                "leave_type": "CASUAL",
                "start_date": "2026-08-22",
                "end_date": "2026-08-22",
                "reason": "Personal",
            },
            token=swp_token,
        )
        self.assertEqual(c_swp_l, 201, swp_l)
        c_sa_rev, sa_rev = await asgi_request(
            "PATCH",
            f"/admin/rstaff/leaves/{swp_l['id']}/review",
            json_body={"status": "APPROVED"},
            token=sa_token,
        )
        self.assertEqual(c_sa_rev, 200, sa_rev)
        self.assertEqual(sa_rev["status"], "APPROVED")

        # 34 & 35. Parent, Student, and unlinked Admin (no Teacher profile) blocked from /staff/* (403)
        async with self.session_factory() as db:
            unlinked_adm = User(
                email=f"unlinked.adm.{suf}@ekdant.edu",
                phone_number=f"93{int(suf[:6], 16) % 100000000:08d}",
                password_hash=hash_password("Password123!"),
                is_active=True,
            )
            db.add(unlinked_adm)
            await db.flush()
            db.add(UserRole(user_id=str(unlinked_adm.id), role_id=self.role_id_by_name["ADMIN"]))
            db.add(Admin(id=str(unlinked_adm.id), first_name="Unlinked", last_name="Admin"))
            await db.commit()
        unlinked_adm_token, _ = await self._login(f"unlinked.adm.{suf}@ekdant.edu", "Password123!")

        for non_staff_tok in (parent_token, student_token, unlinked_adm_token):
            for method, path, body in (
                ("GET", "/staff/profile", None),
                ("GET", "/staff/holidays", None),
                ("GET", "/staff/my-attendance", None),
                ("GET", "/staff/leaves", None),
                ("POST", "/staff/leaves", {"leave_type": "CASUAL", "start_date": "2026-08-25", "end_date": "2026-08-25", "reason": "Denied"}),
                ("PATCH", f"/staff/leaves/{swp_l['id']}/cancel", None),
                ("GET", "/staff/my-salary-history", None),
            ):
                c_blk, _ = await asgi_request(method, path, json_body=body, token=non_staff_tok)
                self.assertEqual(c_blk, 403, f"Non-employee unexpectedly allowed on {method} {path}")

        # 36. Non-teaching employees blocked from ALL /teacher/* self-service routes (403)
        for nt_tok in (swp_token, acc_token, lib_token, sa_token):
            for method, path, body in (
                ("GET", "/teacher/profile", None),
                ("GET", "/teacher/holidays", None),
                ("GET", "/teacher/my-attendance", None),
                ("GET", "/teacher/leaves", None),
                ("POST", "/teacher/leaves", {"leave_type": "CASUAL", "start_date": "2026-08-28", "end_date": "2026-08-28", "reason": "Blocked"}),
                ("PATCH", f"/teacher/leaves/{swp_l['id']}/cancel", None),
                ("GET", "/teacher/my-salary-history", None),
            ):
                c_t_blk, _ = await asgi_request(method, path, json_body=body, token=nt_tok)
                self.assertEqual(c_t_blk, 403, f"NON_TEACHING unexpectedly allowed on {method} {path}")

        # 37. Existing teaching self-service /teacher/* routes continue working for TEACHING user
        c_tp, tp = await asgi_request("GET", "/teacher/profile", token=sunita_token)
        self.assertEqual(c_tp, 200, tp)
        c_th, _ = await asgi_request("GET", "/teacher/holidays", token=sunita_token)
        self.assertEqual(c_th, 200)
        c_tma, _ = await asgi_request("GET", "/teacher/my-attendance", token=sunita_token)
        self.assertEqual(c_tma, 200)
        c_tl_post, tl_post = await asgi_request(
            "POST",
            "/teacher/leaves",
            json_body={
                "leave_type": "CASUAL",
                "start_date": "2026-09-01",
                "end_date": "2026-09-01",
                "reason": "Conference",
            },
            token=sunita_token,
        )
        self.assertEqual(c_tl_post, 201, tl_post)
        c_tl_get, tl_get = await asgi_request("GET", "/teacher/leaves", token=sunita_token)
        self.assertEqual(c_tl_get, 200)
        self.assertTrue(any(r["id"] == tl_post["id"] for r in tl_get))
        c_tl_can, tl_can = await asgi_request(
            "PATCH", f"/teacher/leaves/{tl_post['id']}/cancel", token=sunita_token
        )
        self.assertEqual(c_tl_can, 200, tl_can)
        self.assertEqual(tl_can["status"], "CANCELLED")
        c_tms, _ = await asgi_request("GET", "/teacher/my-salary-history", token=sunita_token)
        self.assertEqual(c_tms, 200)

        # 39. Parent and Student portals remain unaffected
        c_p_ch, p_ch = await asgi_request("GET", "/parent/portal/my-children", token=parent_token)
        self.assertEqual(c_p_ch, 200, p_ch)
        self.assertGreaterEqual(len(p_ch), 1)
        c_s_pr, s_pr = await asgi_request("GET", "/student/portal/profile", token=student_token)
        self.assertEqual(c_s_pr, 200, s_pr)

    async def test_phase3_migration_sql_idempotency_and_custom_role_safety(self):
        migration_path = ROOT_DIR / "db" / "migrations" / "2026-phase3-staff-attendance-leave-rbac.sql"
        raw_sql = migration_path.read_text(encoding="utf-8")
        # Strip psql meta-commands (\set ...) when running statements through SQLAlchemy
        statements = [
            line for line in raw_sql.splitlines() if not line.strip().startswith("\\")
        ]
        sql_body = "\n".join(statements)

        async with self.session_factory() as db:
            # Verify applying Phase 3 SQL migration idempotently preserves custom role permissions
            sweeper = (await db.execute(select(Role).where(Role.role_name == "SWEEPER"))).scalar_one()
            accountant = (await db.execute(select(Role).where(Role.role_name == "ACCOUNTANT"))).scalar_one()
            before_acc = (
                await db.execute(
                    select(Permission.permission_code)
                    .join(RolePermission, RolePermission.permission_id == Permission.id)
                    .where(RolePermission.role_id == accountant.id)
                )
            ).scalars().all()

            for stmt in [s.strip() for s in sql_body.split(";") if s.strip() and s.strip().upper() not in ("BEGIN", "COMMIT")]:
                await db.execute(text(stmt))
            await db.commit()

            after_acc = (
                await db.execute(
                    select(Permission.permission_code)
                    .join(RolePermission, RolePermission.permission_id == Permission.id)
                    .where(RolePermission.role_id == accountant.id)
                )
            ).scalars().all()
            self.assertEqual(set(before_acc), set(after_acc))

            after_swp = (
                await db.execute(
                    select(RolePermission).where(RolePermission.role_id == sweeper.id)
                )
            ).scalars().all()
            self.assertEqual(after_swp, [])

    async def test_phase31_leave_delete_endpoints_and_backward_compatibility(self):
        suf = secrets.token_hex(4)

        sa_emp = await self._create_employee(
            suf=suf,
            tag="D31SA",
            staff_type="NON_TEACHING",
            designation="School Admin",
            first_name="Amit",
            role_names=["SCHOOL_ADMIN"],
        )
        swp_emp = await self._create_employee(
            suf=suf,
            tag="D31SWP",
            staff_type="NON_TEACHING",
            designation="Sweeper",
            first_name="Suman",
            role_names=["SWEEPER"],
        )
        acc_emp = await self._create_employee(
            suf=suf,
            tag="D31ACC",
            staff_type="NON_TEACHING",
            designation="Accountant",
            first_name="Raj",
            role_names=["ACCOUNTANT"],
        )
        teach_emp = await self._create_employee(
            suf=suf,
            tag="D31TCH",
            staff_type="TEACHING",
            designation="History Teacher",
            first_name="Kavita",
        )

        # Role with ONLY staff_leave:read (no staff_leave:write)
        c_ro_role, ro_role = await asgi_request(
            "POST",
            "/admin/access/roles",
            json_body={
                "role_name": f"LEAVE_RO_{suf.upper()}",
                "role_label": "Leave Read Only",
                "permission_codes": ["staff_leave:read"],
            },
            token=self.super_token,
        )
        self.assertEqual(c_ro_role, 201, ro_role)
        self.role_id_by_name[ro_role["role_name"]] = ro_role["id"]
        ro_emp = await self._create_employee(
            suf=suf,
            tag="D31RO",
            staff_type="NON_TEACHING",
            designation="Clerk",
            first_name="Gopal",
            role_names=[f"LEAVE_RO_{suf.upper()}"],
        )

        sa_token, _ = await self._login(sa_emp["email"], "Password123!")
        swp_token, _ = await self._login(swp_emp["email"], "Password123!")
        acc_token, _ = await self._login(acc_emp["email"], "Password123!")
        teach_token, _ = await self._login(teach_emp["email"], "Password123!")
        ro_token, _ = await self._login(ro_emp["email"], "Password123!")
        parent_token, _ = await self._login("parent@ekdant.edu", "parent123")
        student_token, _ = await self._login("priya.student@ekdant.edu", "student123")
        sunita_token, _ = await self._login("sunitaw@ekdant.edu", "teacher123")

        # Sweeper & Teacher apply PENDING leaves
        c_l1, l_swp_del = await asgi_request(
            "POST",
            "/staff/leaves",
            json_body={"leave_type": "CASUAL", "start_date": "2026-10-01", "end_date": "2026-10-02", "reason": "Self delete"},
            token=swp_token,
        )
        self.assertEqual(c_l1, 201, l_swp_del)

        c_l2, l_tch_adm_del = await asgi_request(
            "POST",
            "/staff/leaves",
            json_body={"leave_type": "SICK", "start_date": "2026-10-03", "end_date": "2026-10-04", "reason": "Admin delete teaching"},
            token=teach_token,
        )
        self.assertEqual(c_l2, 201, l_tch_adm_del)

        c_l3, l_acc_app = await asgi_request(
            "POST",
            "/staff/leaves",
            json_body={"leave_type": "CASUAL", "start_date": "2026-10-05", "end_date": "2026-10-05", "reason": "Will be approved"},
            token=acc_token,
        )
        self.assertEqual(c_l3, 201, l_acc_app)

        c_l4, l_swp_rej = await asgi_request(
            "POST",
            "/staff/leaves",
            json_body={"leave_type": "CASUAL", "start_date": "2026-10-06", "end_date": "2026-10-06", "reason": "Will be rejected"},
            token=swp_token,
        )
        self.assertEqual(c_l4, 201, l_swp_rej)

        # 2 & 7. Cross-employee & nonexistent DELETE /staff/leaves/{id} returns 404; Parent/Student get 403
        c_cross, _ = await asgi_request("DELETE", f"/staff/leaves/{l_tch_adm_del['id']}", token=swp_token)
        self.assertEqual(c_cross, 404)
        c_missing_self, _ = await asgi_request("DELETE", "/staff/leaves/9999999", token=swp_token)
        self.assertEqual(c_missing_self, 404)
        for non_staff in (parent_token, student_token):
            c_ns, _ = await asgi_request("DELETE", f"/staff/leaves/{l_swp_del['id']}", token=non_staff)
            self.assertEqual(c_ns, 403)

        # 1 & 6. Staff DELETEs own PENDING leave -> 200, status=CANCELLED, DB record preserved
        c_sdel, sdel = await asgi_request("DELETE", f"/staff/leaves/{l_swp_del['id']}", token=swp_token)
        self.assertEqual(c_sdel, 200, sdel)
        self.assertEqual(sdel["id"], l_swp_del["id"])
        self.assertEqual(sdel["status"], "CANCELLED")
        self.assertEqual(sdel["reason"], "Self delete")

        async with self.session_factory() as db:
            db_row = await db.get(StaffLeave, l_swp_del["id"])
            self.assertIsNotNone(db_row)
            self.assertEqual(db_row.status, "CANCELLED")
            self.assertEqual(str(db_row.teacher_id), swp_emp["id"])

        # Repeating DELETE on already CANCELLED leave fails 400
        c_again, _ = await asgi_request("DELETE", f"/staff/leaves/{l_swp_del['id']}", token=swp_token)
        self.assertEqual(c_again, 400)

        # Approve & Reject leaves via existing PATCH /admin/rstaff/leaves/{id}/review
        c_app, _ = await asgi_request(
            "PATCH", f"/admin/rstaff/leaves/{l_acc_app['id']}/review", json_body={"status": "APPROVED"}, token=sa_token
        )
        self.assertEqual(c_app, 200)
        c_rej, _ = await asgi_request(
            "PATCH", f"/admin/rstaff/leaves/{l_swp_rej['id']}/review", json_body={"status": "REJECTED"}, token=sa_token
        )
        self.assertEqual(c_rej, 200)

        # 3. Staff cannot DELETE APPROVED or REJECTED leave (400)
        c_del_app, _ = await asgi_request("DELETE", f"/staff/leaves/{l_acc_app['id']}", token=acc_token)
        self.assertEqual(c_del_app, 400)
        c_del_rej, _ = await asgi_request("DELETE", f"/staff/leaves/{l_swp_rej['id']}", token=swp_token)
        self.assertEqual(c_del_rej, 400)

        # 7. Admin DELETE enforces staff_leave:write (403 for SWEEPER, ACCOUNTANT, TEACHER, LEAVE_RO)
        for denied_tok in (swp_token, acc_token, teach_token, ro_token):
            c_den, _ = await asgi_request("DELETE", f"/admin/rstaff/leaves/{l_tch_adm_del['id']}", token=denied_tok)
            self.assertEqual(c_den, 403)

        # 4 & 6. SCHOOL_ADMIN (holds staff_leave:write) DELETEs PENDING TEACHING & NON_TEACHING leave -> CANCELLED
        c_adm_miss, _ = await asgi_request("DELETE", "/admin/rstaff/leaves/9999999", token=sa_token)
        self.assertEqual(c_adm_miss, 404)

        c_adm_del, adm_del = await asgi_request(
            "DELETE", f"/admin/rstaff/leaves/{l_tch_adm_del['id']}", token=sa_token
        )
        self.assertEqual(c_adm_del, 200, adm_del)
        self.assertEqual(adm_del["status"], "CANCELLED")
        self.assertEqual(adm_del["staff_type"], "TEACHING")
        self.assertEqual(adm_del["reason"], "Admin delete teaching")

        c_nt_p, l_nt_p = await asgi_request(
            "POST",
            "/staff/leaves",
            json_body={"leave_type": "CASUAL", "start_date": "2026-10-08", "end_date": "2026-10-08", "reason": "NT pending"},
            token=swp_token,
        )
        self.assertEqual(c_nt_p, 201)
        c_adm_del_nt, adm_del_nt = await asgi_request(
            "DELETE", f"/admin/rstaff/leaves/{l_nt_p['id']}", token=sa_token
        )
        self.assertEqual(c_adm_del_nt, 200, adm_del_nt)
        self.assertEqual(adm_del_nt["status"], "CANCELLED")
        self.assertEqual(adm_del_nt["staff_type"], "NON_TEACHING")

        async with self.session_factory() as db:
            db_tch_row = await db.get(StaffLeave, l_tch_adm_del["id"])
            db_nt_row = await db.get(StaffLeave, l_nt_p["id"])
            self.assertIsNotNone(db_tch_row)
            self.assertEqual(db_tch_row.status, "CANCELLED")
            self.assertIsNotNone(db_nt_row)
            self.assertEqual(db_nt_row.status, "CANCELLED")

        # 5. Admin cannot DELETE/cancel APPROVED, REJECTED, or already CANCELLED leave (400)
        for fin_id, expected_status in (
            (l_acc_app["id"], "APPROVED"),
            (l_swp_rej["id"], "REJECTED"),
            (l_tch_adm_del["id"], "CANCELLED"),
        ):
            c_fin, _ = await asgi_request("DELETE", f"/admin/rstaff/leaves/{fin_id}", token=sa_token)
            self.assertEqual(c_fin, 400)
            async with self.session_factory() as db:
                row = await db.get(StaffLeave, fin_id)
                self.assertEqual(row.status, expected_status)

        # 8. Backward compatibility: PATCH /staff/leaves/{id}/cancel & PATCH /teacher/leaves/{id}/cancel
        c_p1, lp1 = await asgi_request(
            "POST",
            "/staff/leaves",
            json_body={"leave_type": "CASUAL", "start_date": "2026-10-10", "end_date": "2026-10-10", "reason": "Patch cancel"},
            token=swp_token,
        )
        self.assertEqual(c_p1, 201)
        c_pc1, pc1 = await asgi_request("PATCH", f"/staff/leaves/{lp1['id']}/cancel", token=swp_token)
        self.assertEqual(c_pc1, 200)
        self.assertEqual(pc1["status"], "CANCELLED")

        c_p2, lp2 = await asgi_request(
            "POST",
            "/teacher/leaves",
            json_body={"leave_type": "CASUAL", "start_date": "2026-10-11", "end_date": "2026-10-11", "reason": "Teacher patch cancel"},
            token=sunita_token,
        )
        self.assertEqual(c_p2, 201)
        c_pc2, pc2 = await asgi_request("PATCH", f"/teacher/leaves/{lp2['id']}/cancel", token=sunita_token)
        self.assertEqual(c_pc2, 200)
        self.assertEqual(pc2["status"], "CANCELLED")
