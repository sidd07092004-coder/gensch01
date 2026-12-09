"""Phase 5C integration tests: Centralized Holiday Calendar resolution across
staff self-service, admin single/bulk attendance, universal Decimal payroll,
calendar empty/inactive/incompatible edge cases, legacy fallback + unassignment,
overlapping holidays, student/public isolation, attendance pagination, and
department delete route fix.
"""
import os
import secrets
import unittest
from datetime import date
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.api.rate_limit import _limiter
from app.models import (
    AcademicSession,
    Class,
    ClassSection,
    Holiday,
    HolidayCalendar,
    HolidayTargetEnum,
    Role,
    RoleNameEnum,
    SalaryHistory,
    Section,
    StaffLeave,
    StaffTypeEnum,
    Student,
    StudentAcademicEnrollment,
    Teacher,
    TeacherClassAssignment,
    TeacherStatusEnum,
    User,
    UserRole,
)
from app.models.attendance import TeacherAttendanceLog, TeacherAttendanceStateEnum
from app.services.payroll_engine import PayrollEngineService
from app.services.seed_permissions import seed_permissions
from config.database import get_async_db
from config.security import hash_password
from main import app
from tests.test_phase3_attendance_leave_self_service import asgi_request

TEST_DATABASE_URL = os.environ.get("TEST_DATABASE_URL")


@unittest.skipUnless(
    TEST_DATABASE_URL,
    "TEST_DATABASE_URL not set; skipping Phase 5C PostgreSQL integration tests",
)
class Phase5CHolidayCalendarIntegrationPostgresTests(unittest.IsolatedAsyncioTestCase):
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
            self.role_by_name = {r.role_name: r for r in roles}
            session = (
                await db.execute(
                    select(AcademicSession).where(AcademicSession.is_current.is_(True)).limit(1)
                )
            ).scalar_one()
            self.session_id = session.id

        self.admin_token = await self._login("admin@test.edu", "TestPassword123!")

    async def asyncTearDown(self):
        app.dependency_overrides.pop(get_async_db, None)
        await self.engine.dispose()

    async def _login(self, username: str, password: str) -> str:
        _limiter.reset()
        code, body = await asgi_request(
            "POST",
            "/auth/login",
            json_body={"username": username, "password": password},
        )
        self.assertEqual(code, 200, f"Login failed for {username}: {body}")
        return body["access_token"]

    async def _create_emp(
        self,
        *,
        suf: str,
        tag: str,
        staff_type: str,
        designation: str,
        joining_date: date = date(2025, 4, 1),
        base_salary: Decimal = Decimal("31000.00"),
        role_name: str | None = None,
        with_login: bool = False,
    ) -> dict:
        password = "Password123!"
        email = (
            f"p5c.{tag.lower()}.{suf}@ekdant.edu"
            if with_login
            else f"nologin.p5c.{tag.lower()}.{suf}@internal.invalid"
        )
        phone = str(9800000000 + secrets.randbelow(199999999))
        async with self.session_factory() as db:
            user = User(
                email=email,
                phone_number=phone,
                password_hash=hash_password(password),
                is_active=with_login,
            )
            db.add(user)
            await db.flush()
            uid = str(user.id)
            if role_name is not None:
                db.add(UserRole(user_id=uid, role_id=self.role_by_name[role_name].id))
            db.add(
                Teacher(
                    id=uid,
                    employee_code=f"P5C-{tag}-{suf}",
                    staff_type=staff_type,
                    designation=designation,
                    first_name=f"P5C{tag}",
                    last_name="Staff",
                    joining_date=joining_date,
                    base_salary=base_salary,
                    status=TeacherStatusEnum.ACTIVE,
                )
            )
            await db.commit()
        token = await self._login(email, password) if with_login else None
        return {"id": uid, "code": f"P5C-{tag}-{suf}", "token": token}

    async def _create_portal_token(self, *, suf: str, role_name: str) -> str:
        password = "Password123!"
        email = f"p5c.{role_name.lower()}.{suf}@ekdant.edu"
        phone = str(9700000000 + secrets.randbelow(99999999))
        async with self.session_factory() as db:
            user = User(
                email=email,
                phone_number=phone,
                password_hash=hash_password(password),
                is_active=True,
            )
            db.add(user)
            await db.flush()
            db.add(UserRole(user_id=str(user.id), role_id=self.role_by_name[role_name].id))
            await db.commit()
        return await self._login(email, password)

    async def _create_calendar(self, *, code: str, name: str, target_staff_type: str) -> dict:
        c, body = await asgi_request(
            "POST",
            "/admin/holiday-calendars",
            json_body={
                "code": code,
                "name": name,
                "target_staff_type": target_staff_type,
            },
            token=self.admin_token,
        )
        self.assertEqual(c, 201, body)
        return body

    async def _create_holiday(
        self,
        *,
        title: str,
        start_date: str,
        end_date: str | None = None,
        applicable_to: str,
    ) -> dict:
        c, body = await asgi_request(
            "POST",
            "/admin/holidays",
            json_body={
                "academic_session_id": self.session_id,
                "title": title,
                "start_date": start_date,
                "end_date": end_date or start_date,
                "applicable_to": applicable_to,
            },
            token=self.admin_token,
        )
        self.assertEqual(c, 201, body)
        return body

    async def _link(self, cal_id: int, hol_id: int) -> None:
        c, body = await asgi_request(
            "POST",
            f"/admin/holiday-calendars/{cal_id}/holidays/{hol_id}",
            token=self.admin_token,
        )
        self.assertEqual(c, 201, body)

    async def _assign(self, emp_id: str, cal_id: int | None) -> None:
        c, body = await asgi_request(
            "PUT",
            f"/admin/teachers/{emp_id}/holiday-calendar",
            json_body={"holiday_calendar_id": cal_id},
            token=self.admin_token,
        )
        self.assertEqual(c, 200, body)

    async def test_phase5c_calendar_resolution_attendance_self_service_and_edge_cases(self):
        suf = secrets.token_hex(4).upper()

        # Employees across scenarios 1..8
        emp_tch_cal = await self._create_emp(
            suf=suf,
            tag="TCAL",
            staff_type=StaffTypeEnum.TEACHING.value,
            designation="Senior Teacher",
            role_name=RoleNameEnum.TEACHER.value,
            with_login=True,
        )
        emp_office = await self._create_emp(
            suf=suf,
            tag="OFF",
            staff_type=StaffTypeEnum.NON_TEACHING.value,
            designation="School Admin",
            role_name="SCHOOL_ADMIN",
            with_login=True,
        )
        emp_sweeper = await self._create_emp(
            suf=suf,
            tag="SWP",
            staff_type=StaffTypeEnum.NON_TEACHING.value,
            designation="Sweeper",
            with_login=False,
        )
        emp_tch_legacy = await self._create_emp(
            suf=suf,
            tag="TLEG",
            staff_type=StaffTypeEnum.TEACHING.value,
            designation="Teacher",
            role_name=RoleNameEnum.TEACHER.value,
            with_login=True,
        )
        emp_nt_legacy = await self._create_emp(
            suf=suf,
            tag="NLEG",
            staff_type=StaffTypeEnum.NON_TEACHING.value,
            designation="Guard",
            with_login=False,
        )
        emp_empty_cal = await self._create_emp(
            suf=suf,
            tag="EMP",
            staff_type=StaffTypeEnum.TEACHING.value,
            designation="Lab Teacher",
            role_name=RoleNameEnum.TEACHER.value,
            with_login=True,
        )
        emp_inact_cal = await self._create_emp(
            suf=suf,
            tag="INACT",
            staff_type=StaffTypeEnum.NON_TEACHING.value,
            designation="Accountant",
            role_name="ACCOUNTANT",
            with_login=True,
        )
        emp_mismatch = await self._create_emp(
            suf=suf,
            tag="MIS",
            staff_type=StaffTypeEnum.TEACHING.value,
            designation="Coach",
            role_name=RoleNameEnum.TEACHER.value,
            with_login=True,
        )

        # Calendars
        cal_teach = await self._create_calendar(
            code=f"P5C_TEACH_{suf}", name="Teaching Cal", target_staff_type="TEACHING"
        )
        cal_office = await self._create_calendar(
            code=f"P5C_OFFICE_{suf}", name="Office Cal", target_staff_type="NON_TEACHING"
        )
        cal_sweeper = await self._create_calendar(
            code=f"P5C_SWP_{suf}", name="Sweeper Cal", target_staff_type="NON_TEACHING"
        )
        cal_empty = await self._create_calendar(
            code=f"P5C_EMPTY_{suf}", name="Empty Cal", target_staff_type="ANY"
        )
        cal_inactive = await self._create_calendar(
            code=f"P5C_INACT_{suf}", name="Soon Inactive Cal", target_staff_type="NON_TEACHING"
        )

        # Holidays inside 2026-2027 academic session (all distinct dates in Nov 2026 for isolation)
        hol_all = await self._create_holiday(
            title=f"Republic Break {suf}", start_date="2026-11-02", applicable_to="ALL"
        )
        hol_legacy_tch = await self._create_holiday(
            title=f"Legacy Teacher Seminar {suf}", start_date="2026-11-03", applicable_to="TEACHER"
        )
        hol_teach_staff = await self._create_holiday(
            title=f"Faculty Retreat {suf}", start_date="2026-11-04", applicable_to="STAFF"
        )
        hol_office_staff = await self._create_holiday(
            title=f"Office Audit Holiday {suf}", start_date="2026-11-05", applicable_to="STAFF"
        )
        hol_sweeper_staff = await self._create_holiday(
            title=f"Sanitation Off {suf}", start_date="2026-11-06", applicable_to="STAFF"
        )
        hol_shared_staff = await self._create_holiday(
            title=f"Shared Teach Office {suf}", start_date="2026-11-09", applicable_to="STAFF"
        )
        hol_inact_staff = await self._create_holiday(
            title=f"Inactive Cal Only {suf}", start_date="2026-11-10", applicable_to="STAFF"
        )
        hol_student = await self._create_holiday(
            title=f"Student Annual Day {suf}", start_date="2026-11-11", applicable_to="STUDENT"
        )

        await self._link(cal_teach["id"], hol_teach_staff["id"])
        await self._link(cal_teach["id"], hol_shared_staff["id"])
        await self._link(cal_office["id"], hol_office_staff["id"])
        await self._link(cal_office["id"], hol_shared_staff["id"])
        await self._link(cal_sweeper["id"], hol_sweeper_staff["id"])
        await self._link(cal_inactive["id"], hol_inact_staff["id"])

        await self._assign(emp_tch_cal["id"], cal_teach["id"])
        await self._assign(emp_office["id"], cal_office["id"])
        await self._assign(emp_sweeper["id"], cal_sweeper["id"])
        await self._assign(emp_empty_cal["id"], cal_empty["id"])
        await self._assign(emp_inact_cal["id"], cal_inactive["id"])

        # Case 6: Deactivate assigned calendar at DB level (simulating historical/admin deactivation)
        # Case 7: Reject incompatible calendar via API (400), AND verify DB mismatch defensive guard
        c_mis, _ = await asgi_request(
            "PUT",
            f"/admin/teachers/{emp_mismatch['id']}/holiday-calendar",
            json_body={"holiday_calendar_id": cal_office["id"]},
            token=self.admin_token,
        )
        self.assertEqual(c_mis, 400)
        async with self.session_factory() as db:
            db_inact = await db.get(HolidayCalendar, cal_inactive["id"])
            db_inact.is_active = False
            db_mis = await db.get(Teacher, emp_mismatch["id"])
            db_mis.holiday_calendar_id = cal_office["id"]
            await db.commit()

        # Staff & Teacher Self-Service verification (3D)
        async def _hol_ids(path: str, tok: str) -> set[int]:
            code, rows = await asgi_request(
                "GET", path, query={"academic_session_id": self.session_id}, token=tok
            )
            self.assertEqual(code, 200, rows)
            return {r["id"] for r in rows}

        # Case 1: Assigned Teaching sees ALL + TEACHING_CAL STAFF (NOT legacy TEACHER or OFFICE/SWP STAFF)
        tcal_staff_ids = await _hol_ids("/staff/holidays", emp_tch_cal["token"])
        tcal_tch_ids = await _hol_ids("/teacher/holidays", emp_tch_cal["token"])
        self.assertEqual(tcal_staff_ids, tcal_tch_ids)
        self.assertIn(hol_all["id"], tcal_staff_ids)
        self.assertIn(hol_teach_staff["id"], tcal_staff_ids)
        self.assertIn(hol_shared_staff["id"], tcal_staff_ids)
        self.assertNotIn(hol_legacy_tch["id"], tcal_staff_ids)
        self.assertNotIn(hol_office_staff["id"], tcal_staff_ids)
        self.assertNotIn(hol_sweeper_staff["id"], tcal_staff_ids)
        self.assertNotIn(hol_student["id"], tcal_staff_ids)

        # Case 2: Office Admin sees ALL + OFFICE_CAL STAFF only
        off_ids = await _hol_ids("/staff/holidays", emp_office["token"])
        self.assertIn(hol_all["id"], off_ids)
        self.assertIn(hol_office_staff["id"], off_ids)
        self.assertIn(hol_shared_staff["id"], off_ids)
        self.assertNotIn(hol_teach_staff["id"], off_ids)
        self.assertNotIn(hol_sweeper_staff["id"], off_ids)
        c_nt_t, _ = await asgi_request("GET", "/teacher/holidays", token=emp_office["token"])
        self.assertEqual(c_nt_t, 403)

        # Case 3: Unassigned Teaching falls back to ALL + TEACHER
        tleg_ids = await _hol_ids("/staff/holidays", emp_tch_legacy["token"])
        self.assertIn(hol_all["id"], tleg_ids)
        self.assertIn(hol_legacy_tch["id"], tleg_ids)
        self.assertNotIn(hol_teach_staff["id"], tleg_ids)

        # Case 5: Empty calendar sees ALL only
        emp_cal_ids = await _hol_ids("/staff/holidays", emp_empty_cal["token"])
        self.assertIn(hol_all["id"], emp_cal_ids)
        self.assertNotIn(hol_legacy_tch["id"], emp_cal_ids)
        self.assertNotIn(hol_teach_staff["id"], emp_cal_ids)

        # Case 6: Inactive calendar ignores inactive STAFF holiday
        inact_ids = await _hol_ids("/staff/holidays", emp_inact_cal["token"])
        self.assertIn(hol_all["id"], inact_ids)
        self.assertNotIn(hol_inact_staff["id"], inact_ids)

        # Case 7: Mismatched TEACHING -> NON_TEACHING calendar ignores OFFICE STAFF & falls back to TEACHING legacy
        mis_ids = await _hol_ids("/staff/holidays", emp_mismatch["token"])
        self.assertIn(hol_all["id"], mis_ids)
        self.assertIn(hol_legacy_tch["id"], mis_ids)
        self.assertNotIn(hol_office_staff["id"], mis_ids)

        # Parent/Student blocked 403 from /staff/holidays & /teacher/holidays
        parent_tok = await self._create_portal_token(suf=suf, role_name=RoleNameEnum.PARENT.value)
        student_tok = await self._create_portal_token(suf=suf, role_name=RoleNameEnum.STUDENT.value)
        for tok in (parent_tok, student_tok):
            for path in ("/staff/holidays", "/teacher/holidays"):
                c_blk, _ = await asgi_request("GET", path, token=tok)
                self.assertEqual(c_blk, 403)

        # Single Attendance Integration + Legacy + Update Checks
        # On 2026-11-05 (OFFICE STAFF holiday):
        #   emp_office -> BLOCKED 400
        #   emp_sweeper, emp_tch_cal, emp_nt_legacy, emp_mismatch -> ALLOWED 201!
        c_blk_off, _ = await asgi_request(
            "POST",
            "/admin/teacher-attendance",
            json_body={"teacher_id": emp_office["id"], "attendance_date": "2026-11-05", "status": "PRESENT"},
            token=self.admin_token,
        )
        self.assertEqual(c_blk_off, 400)

        for ok_emp in (emp_sweeper, emp_tch_cal, emp_nt_legacy, emp_mismatch):
            c_ok, _ = await asgi_request(
                "POST",
                "/admin/teacher-attendance",
                json_body={"teacher_id": ok_emp["id"], "attendance_date": "2026-11-05", "status": "PRESENT"},
                token=self.admin_token,
            )
            self.assertEqual(c_ok, 201)

        # On 2026-11-03 (legacy TEACHER holiday):
        #   emp_tch_legacy & emp_mismatch (fallback) -> BLOCKED 400
        #   emp_tch_cal (authoritative TEACHING_CAL without this holiday) & emp_empty_cal -> ALLOWED 201!
        c_blk_leg, _ = await asgi_request(
            "POST",
            "/admin/teacher-attendance",
            json_body={"teacher_id": emp_tch_legacy["id"], "attendance_date": "2026-11-03", "status": "PRESENT"},
            token=self.admin_token,
        )
        c_ok_cal, b_ok_cal = await asgi_request(
            "POST",
            "/admin/teacher-attendance",
            json_body={"teacher_id": emp_tch_cal["id"], "attendance_date": "2026-11-03", "status": "PRESENT"},
            token=self.admin_token,
        )
        c_ok_emp, _ = await asgi_request(
            "POST",
            "/admin/teacher-attendance",
            json_body={"teacher_id": emp_empty_cal["id"], "attendance_date": "2026-11-03", "status": "PRESENT"},
            token=self.admin_token,
        )
        self.assertEqual((c_blk_leg, c_ok_cal, c_ok_emp), (400, 201, 201))

        # On 2026-11-10 (inactive calendar STAFF holiday): emp_inact_cal IS allowed (201)
        c_ok_inact, _ = await asgi_request(
            "POST",
            "/admin/teacher-attendance",
            json_body={"teacher_id": emp_inact_cal["id"], "attendance_date": "2026-11-10", "status": "PRESENT"},
            token=self.admin_token,
        )
        self.assertEqual(c_ok_inact, 201)

        # Case 10: Bulk Attendance Validation on Calendar Holiday (must reject atomically, zero partial writes)
        c_bulk_fail, bulk_fail_body = await asgi_request(
            "POST",
            "/admin/teacher-attendance/bulk",
            json_body={
                "attendance_date": "2026-11-06",  # hol_sweeper_staff (SWEEPER_CAL only!)
                "records": [
                    {"teacher_id": emp_office["id"], "status": "PRESENT"},
                    {"teacher_id": emp_sweeper["id"], "status": "PRESENT"},  # should block batch
                    {"teacher_id": emp_nt_legacy["id"], "status": "PRESENT"},
                ],
            },
            token=self.admin_token,
        )
        self.assertEqual(c_bulk_fail, 400, bulk_fail_body)

        async with self.session_factory() as db:
            partial_cnt = (
                await db.execute(
                    select(func.count(TeacherAttendanceLog.id)).where(
                        TeacherAttendanceLog.attendance_date == date(2026, 11, 6),
                        TeacherAttendanceLog.teacher_id.in_(
                            [emp_office["id"], emp_sweeper["id"], emp_nt_legacy["id"]]
                        ),
                    )
                )
            ).scalar_one()
            self.assertEqual(partial_cnt, 0)

        # Without emp_sweeper, bulk attendance for emp_office & emp_nt_legacy on 2026-11-06 SUCCEEDS!
        c_bulk_ok, bulk_ok_body = await asgi_request(
            "POST",
            "/admin/teacher-attendance/bulk",
            json_body={
                "attendance_date": "2026-11-06",
                "records": [
                    {"teacher_id": emp_office["id"], "status": "PRESENT"},
                    {"teacher_id": emp_nt_legacy["id"], "status": "LATE"},
                ],
            },
            token=self.admin_token,
        )
        self.assertEqual(c_bulk_ok, 201, bulk_ok_body)
        self.assertEqual(bulk_ok_body["count"], 2)

        # Case 12: Unassign emp_tch_cal -> immediately reverts to legacy fallback (2026-11-03 now blocked,
        #          2026-11-04 FACULTY STAFF now allowed!)
        # Clear mismatch before cleanup check and test PUT attendance update holiday block:
        # Mark normal date 2026-11-12 for emp_office, then create STAFF holiday on 2026-11-12 linked to
        # OFFICE_CAL, and verify PUT /admin/teacher-attendance/{id} rejects edit cleanly -> 400!
        c_pre, pre_log = await asgi_request(
            "POST",
            "/admin/teacher-attendance",
            json_body={"teacher_id": emp_office["id"], "attendance_date": "2026-11-12", "status": "PRESENT"},
            token=self.admin_token,
        )
        self.assertEqual(c_pre, 201)
        hol_post_mark = await self._create_holiday(
            title=f"Retroactive Office Closure {suf}", start_date="2026-11-12", applicable_to="STAFF"
        )
        await self._link(cal_office["id"], hol_post_mark["id"])
        c_put_blk, _ = await asgi_request(
            "PUT",
            f"/admin/teacher-attendance/{pre_log['id']}",
            json_body={"status": "LATE"},
            token=self.admin_token,
        )
        self.assertEqual(c_put_blk, 400)

        # Revert emp_tch_cal to legacy fallback via unassignment (None)
        await self._assign(emp_tch_cal["id"], None)
        c_rev_leg_blk, _ = await asgi_request(
            "POST",
            "/admin/teacher-attendance",
            json_body={"teacher_id": emp_tch_cal["id"], "attendance_date": "2026-11-03", "status": "PRESENT"},
            token=self.admin_token,
        )
        c_rev_stf_ok, _ = await asgi_request(
            "POST",
            "/admin/teacher-attendance",
            json_body={"teacher_id": emp_tch_cal["id"], "attendance_date": "2026-11-04", "status": "PRESENT"},
            token=self.admin_token,
        )
        self.assertEqual((c_rev_leg_blk, c_rev_stf_ok), (400, 201))

        # Verify attendance list pagination works cleanly (limit=1, offset=1)
        c_pg_all, pg_all = await asgi_request(
            "GET",
            "/admin/teacher-attendance",
            query={"teacher_id": emp_office["id"]},
            token=self.admin_token,
        )
        c_pg_1, pg_1 = await asgi_request(
            "GET",
            "/admin/teacher-attendance",
            query={"teacher_id": emp_office["id"], "limit": 1, "offset": 1},
            token=self.admin_token,
        )
        self.assertEqual((c_pg_all, c_pg_1), (200, 200))
        self.assertGreaterEqual(len(pg_all), 2)
        self.assertEqual(len(pg_1), 1)
        self.assertEqual(pg_1[0]["id"], pg_all[1]["id"])

    async def test_phase5c_payroll_calendar_deductions_overlapping_and_student_isolation(self):
        suf = secrets.token_hex(4).upper()

        # December 2026 has 31 days; base_salary=31000.00 -> 1000.00/day
        emp_tch_cal = await self._create_emp(
            suf=suf,
            tag="PTCH",
            staff_type=StaffTypeEnum.TEACHING.value,
            designation="Teacher",
            role_name=RoleNameEnum.TEACHER.value,
            with_login=True,
        )
        emp_office = await self._create_emp(
            suf=suf,
            tag="POFF",
            staff_type=StaffTypeEnum.NON_TEACHING.value,
            designation="School Admin",
        )
        emp_sweeper = await self._create_emp(
            suf=suf,
            tag="PSWP",
            staff_type=StaffTypeEnum.NON_TEACHING.value,
            designation="Sweeper",
        )
        emp_tch_leg = await self._create_emp(
            suf=suf,
            tag="PLEG",
            staff_type=StaffTypeEnum.TEACHING.value,
            designation="Legacy Teacher",
            role_name=RoleNameEnum.TEACHER.value,
            with_login=True,
        )
        emp_nt_leg = await self._create_emp(
            suf=suf,
            tag="PNLG",
            staff_type=StaffTypeEnum.NON_TEACHING.value,
            designation="Legacy Watchman",
        )
        emp_empty = await self._create_emp(
            suf=suf,
            tag="PEMP",
            staff_type=StaffTypeEnum.NON_TEACHING.value,
            designation="Helper",
        )

        cal_teach = await self._create_calendar(
            code=f"PAY_TEACH_{suf}", name="Pay Teach Cal", target_staff_type="TEACHING"
        )
        cal_office = await self._create_calendar(
            code=f"PAY_OFFICE_{suf}", name="Pay Office Cal", target_staff_type="NON_TEACHING"
        )
        cal_sweeper = await self._create_calendar(
            code=f"PAY_SWP_{suf}", name="Pay Sweeper Cal", target_staff_type="NON_TEACHING"
        )
        cal_empty = await self._create_calendar(
            code=f"PAY_EMP_{suf}", name="Pay Empty Cal", target_staff_type="ANY"
        )

        # Holidays in Dec 2026 (within 2026-2027 academic session)
        hol_all = await self._create_holiday(
            title=f"Dec Xmas All {suf}", start_date="2026-12-25", applicable_to="ALL"
        )
        hol_leg_teacher = await self._create_holiday(
            title=f"Dec Legacy Teacher {suf}", start_date="2026-12-03", applicable_to="TEACHER"
        )
        hol_teach_staff = await self._create_holiday(
            title=f"Dec Teach Staff {suf}", start_date="2026-12-04", applicable_to="STAFF"
        )
        # Overlapping holidays on Dec 18..20 for Office + Sweeper + range check
        hol_office_ov1 = await self._create_holiday(
            title=f"Dec Office Audit 1 {suf}",
            start_date="2026-12-18",
            end_date="2026-12-19",
            applicable_to="STAFF",
        )
        hol_office_ov2 = await self._create_holiday(
            title=f"Dec Office Audit 2 {suf}",
            start_date="2026-12-19",
            end_date="2026-12-20",
            applicable_to="STAFF",
        )
        hol_swp_staff = await self._create_holiday(
            title=f"Dec Sweeper Day {suf}", start_date="2026-12-10", applicable_to="STAFF"
        )
        hol_student = await self._create_holiday(
            title=f"Dec Student Picnic {suf}", start_date="2026-12-11", applicable_to="STUDENT"
        )

        await self._link(cal_teach["id"], hol_teach_staff["id"])
        await self._link(cal_office["id"], hol_office_ov1["id"])
        await self._link(cal_office["id"], hol_office_ov2["id"])
        await self._link(cal_sweeper["id"], hol_swp_staff["id"])

        await self._assign(emp_tch_cal["id"], cal_teach["id"])
        await self._assign(emp_office["id"], cal_office["id"])
        await self._assign(emp_sweeper["id"], cal_sweeper["id"])
        await self._assign(emp_empty["id"], cal_empty["id"])

        # Seed attendance & leave logs directly in Dec 2026 to test Payroll deduction immunity + boundaries
        async with self.session_factory() as db:
            db.add_all(
                [
                    # 1. emp_tch_cal: ABSENT on Dec 4 (TEACH STAFF -> 0) + ABSENT on Dec 25 (ALL -> 0)
                    #    + ABSENT on Dec 3 (legacy TEACHER, NOT in TEACH_CAL -> 1000)
                    #    + HALF_DAY on Dec 7 -> 500
                    #    Total auto deduction = 1500.00 -> net = 29500.00
                    TeacherAttendanceLog(teacher_id=emp_tch_cal["id"], attendance_date=date(2026, 12, 4), status=TeacherAttendanceStateEnum.ABSENT.value),
                    TeacherAttendanceLog(teacher_id=emp_tch_cal["id"], attendance_date=date(2026, 12, 25), status=TeacherAttendanceStateEnum.ABSENT.value),
                    TeacherAttendanceLog(teacher_id=emp_tch_cal["id"], attendance_date=date(2026, 12, 3), status=TeacherAttendanceStateEnum.ABSENT.value),
                    TeacherAttendanceLog(teacher_id=emp_tch_cal["id"], attendance_date=date(2026, 12, 7), status=TeacherAttendanceStateEnum.HALF_DAY.value),
                    # 2. emp_office: ABSENT on overlapping Dec 18, 19, 20 (-> 0, calendar holidays!)
                    #    + APPROVED UNPAID leave Dec 19..21 -> Dec 19 & 20 are holidays (0), Dec 21 unpaid leave (1000)
                    #    + ABSENT on Dec 10 (Sweeper STAFF, NOT Office -> 1000)
                    #    Total auto deduction = 2000.00 -> net = 29000.00
                    TeacherAttendanceLog(teacher_id=emp_office["id"], attendance_date=date(2026, 12, 18), status=TeacherAttendanceStateEnum.ABSENT.value),
                    TeacherAttendanceLog(teacher_id=emp_office["id"], attendance_date=date(2026, 12, 19), status=TeacherAttendanceStateEnum.ABSENT.value),
                    TeacherAttendanceLog(teacher_id=emp_office["id"], attendance_date=date(2026, 12, 20), status=TeacherAttendanceStateEnum.ABSENT.value),
                    TeacherAttendanceLog(teacher_id=emp_office["id"], attendance_date=date(2026, 12, 10), status=TeacherAttendanceStateEnum.ABSENT.value),
                    StaffLeave(
                        teacher_id=emp_office["id"],
                        leave_type="UNPAID",
                        start_date=date(2026, 12, 19),
                        end_date=date(2026, 12, 21),
                        status="APPROVED",
                        is_paid=False,
                    ),
                    # 3. emp_sweeper: ABSENT on Dec 10 (Sweeper STAFF -> 0) + ABSENT on Dec 18 (Office STAFF -> 1000)
                    #    Total auto deduction = 1000.00 -> net = 30000.00
                    TeacherAttendanceLog(teacher_id=emp_sweeper["id"], attendance_date=date(2026, 12, 10), status=TeacherAttendanceStateEnum.ABSENT.value),
                    TeacherAttendanceLog(teacher_id=emp_sweeper["id"], attendance_date=date(2026, 12, 18), status=TeacherAttendanceStateEnum.ABSENT.value),
                    # 4. emp_tch_leg: ABSENT on Dec 3 (TEACHER -> 0) + ABSENT on Dec 4 (TEACH_CAL STAFF -> 1000)
                    #    Total auto deduction = 1000.00 -> net = 30000.00
                    TeacherAttendanceLog(teacher_id=emp_tch_leg["id"], attendance_date=date(2026, 12, 3), status=TeacherAttendanceStateEnum.ABSENT.value),
                    TeacherAttendanceLog(teacher_id=emp_tch_leg["id"], attendance_date=date(2026, 12, 4), status=TeacherAttendanceStateEnum.ABSENT.value),
                    # 5. emp_nt_leg: ABSENT on Dec 25 (ALL -> 0) + ABSENT on Dec 3 (TEACHER -> 1000)
                    #    Total auto deduction = 1000.00 -> net = 30000.00
                    TeacherAttendanceLog(teacher_id=emp_nt_leg["id"], attendance_date=date(2026, 12, 25), status=TeacherAttendanceStateEnum.ABSENT.value),
                    TeacherAttendanceLog(teacher_id=emp_nt_leg["id"], attendance_date=date(2026, 12, 3), status=TeacherAttendanceStateEnum.ABSENT.value),
                    # 6. emp_empty: ABSENT on Dec 25 (ALL -> 0) + ABSENT on Dec 11 (STUDENT -> 1000) + ABSENT on Dec 10 (STAFF -> 1000)
                    #    Total auto deduction = 2000.00 -> net = 29000.00
                    TeacherAttendanceLog(teacher_id=emp_empty["id"], attendance_date=date(2026, 12, 25), status=TeacherAttendanceStateEnum.ABSENT.value),
                    TeacherAttendanceLog(teacher_id=emp_empty["id"], attendance_date=date(2026, 12, 11), status=TeacherAttendanceStateEnum.ABSENT.value),
                    TeacherAttendanceLog(teacher_id=emp_empty["id"], attendance_date=date(2026, 12, 10), status=TeacherAttendanceStateEnum.ABSENT.value),
                ]
            )
            await db.commit()

        c_run, run_body = await asgi_request(
            "POST",
            "/admin/payroll/run",
            json_body={"year": 2026, "month": 12},
            token=self.admin_token,
        )
        self.assertEqual(c_run, 200, run_body)

        expected = {
            emp_tch_cal["id"]: (Decimal("1500.00"), Decimal("29500.00")),
            emp_office["id"]: (Decimal("2000.00"), Decimal("29000.00")),
            emp_sweeper["id"]: (Decimal("1000.00"), Decimal("30000.00")),
            emp_tch_leg["id"]: (Decimal("1000.00"), Decimal("30000.00")),
            emp_nt_leg["id"]: (Decimal("1000.00"), Decimal("30000.00")),
            emp_empty["id"]: (Decimal("2000.00"), Decimal("29000.00")),
        }

        async with self.session_factory() as db:
            for tid, (exp_ded, exp_net) in expected.items():
                sh = (
                    await db.execute(
                        select(SalaryHistory).where(
                            SalaryHistory.teacher_id == tid,
                            SalaryHistory.pay_period_end == date(2026, 12, 31),
                        )
                    )
                ).scalar_one()
                self.assertEqual(sh.gross_salary, Decimal("31000.00"))
                self.assertEqual(sh.total_deductions, exp_ded, f"deduction mismatch for {tid}")
                self.assertEqual(sh.net_salary, exp_net, f"net mismatch for {tid}")
                self.assertEqual(sh.payout_status, "PENDING")

                inv = await PayrollEngineService.verify_employee_financial_invariants(
                    db, teacher_id=tid, opening_balance=Decimal("0.00")
                )
                self.assertTrue(inv["passed"], inv)

        # Case 13: Student attendance isolation & Public holiday isolation & Dept DELETE endpoint
        async with self.session_factory() as db:
            cls = Class(class_name=f"P5C-{suf}")
            sec = Section(section_name=f"S{suf[:4]}")
            db.add_all([cls, sec])
            await db.flush()
            cs = ClassSection(
                class_id=cls.id,
                section_id=sec.id,
                academic_session_id=self.session_id,
            )
            db.add(cs)
            await db.flush()
            db.add(TeacherClassAssignment(teacher_id=emp_tch_cal["id"], class_section_id=cs.id))
            stu = Student(
                admission_number=f"ADM5C{suf}",
                first_name="Student5C",
                last_name="Test",
                date_of_birth=date(2015, 5, 1),
                gender="M",
                admission_date=date(2025, 4, 1),
                father_name="Father",
                mother_name="Mother",
                guardian_phone=f"91{secrets.randbelow(90000000) + 10000000}",
                address="123 Test Street",
            )
            db.add(stu)
            await db.flush()
            enroll = StudentAcademicEnrollment(
                student_id=str(stu.id),
                class_section_id=cs.id,
                roll_number=1,
            )
            db.add(enroll)
            await db.commit()
            cs_id, enroll_id = cs.id, enroll.id

        # Teacher CAN mark student attendance on STAFF holiday (2026-12-18 OFFICE_CAL holiday)
        c_stu_ok, _ = await asgi_request(
            "POST",
            "/teacher/attendance",
            json_body={
                "class_section_id": cs_id,
                "attendance_date": "2026-12-18",
                "records": [{"enrollment_id": enroll_id, "status": "PRESENT"}],
            },
            token=emp_tch_cal["token"],
        )
        self.assertEqual(c_stu_ok, 201)

        # Teacher CANNOT mark student attendance on STUDENT holiday (2026-12-11) or ALL holiday (2026-12-25)
        for stu_hol_dt in ("2026-12-11", "2026-12-25"):
            c_stu_blk, _ = await asgi_request(
                "POST",
                "/teacher/attendance",
                json_body={
                    "class_section_id": cs_id,
                    "attendance_date": stu_hol_dt,
                    "records": [{"enrollment_id": enroll_id, "status": "PRESENT"}],
                },
                token=emp_tch_cal["token"],
            )
            self.assertEqual(c_stu_blk, 400)

        # Public GET /holidays preserves ALL + STUDENT only
        c_pub, pub_rows = await asgi_request(
            "GET", "/holidays", query={"academic_session_id": self.session_id}
        )
        self.assertEqual(c_pub, 200)
        pub_ids = {r["id"] for r in pub_rows}
        self.assertIn(hol_all["id"], pub_ids)
        self.assertIn(hol_student["id"], pub_ids)
        self.assertNotIn(hol_teach_staff["id"], pub_ids)
        self.assertNotIn(hol_office_ov1["id"], pub_ids)
        self.assertNotIn(hol_leg_teacher["id"], pub_ids)

        # Audit fix check: DELETE /admin/rstaff/departments/{dept_id} works cleanly (was typoed 'depart ments')
        c_dc, dept = await asgi_request(
            "POST",
            "/admin/rstaff/departments",
            json_body={"department_name": f"Custodial {suf}", "description": "Facility ops"},
            token=self.admin_token,
        )
        self.assertEqual(c_dc, 201, dept)
        c_dd, _ = await asgi_request(
            "DELETE", f"/admin/rstaff/departments/{dept['id']}", token=self.admin_token
        )
        self.assertEqual(c_dd, 200)
