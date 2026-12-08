"""Phase 5A.1 & Phase 5B tests:
- Phase 5A.1 idempotent migration safety of db/migrations/2026-migration.sql on both
  pre-Phase-5A legacy databases and post-Phase-5A databases.
- Phase 5B Holiday Calendar CRUD, filtering, STAFF holiday linking/unlinking,
  shared holiday reuse, soft deactivation (409 guard & reactivation), employee calendar
  assignment/unassignment compatibility matrix, unrelated TeacherUpdate preservation,
  staff_type transition guard, AcademicSession date-bounds validation, RBAC, and
  OpenAPI + public /holidays isolation.
"""
import os
import secrets
import unittest
from datetime import date
from pathlib import Path

import asyncpg
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.api.rate_limit import _limiter
from app.models import (
    AcademicSession,
    Holiday,
    HolidayCalendar,
    HolidayTargetEnum,
    Permission,
    Role,
    RoleNameEnum,
    RolePermission,
    StaffTypeEnum,
    Teacher,
    TeacherStatusEnum,
    User,
    UserRole,
)
from app.services.seed_permissions import seed_permissions
from config.database import get_async_db
from config.security import hash_password
from main import app
from tests.test_phase3_attendance_leave_self_service import asgi_request

ROOT_DIR = Path(__file__).resolve().parents[1]
TEST_DATABASE_URL = os.environ.get("TEST_DATABASE_URL")
PRE5A_MIGRATION_DB_URL = os.environ.get("PHASE5A1_PRE5A_DATABASE_URL")
POST5A_MIGRATION_DB_URL = os.environ.get("PHASE5A1_POST5A_DATABASE_URL")


def _to_raw_asyncpg_dsn(sqlalchemy_url: str) -> str:
    return sqlalchemy_url.replace("postgresql+asyncpg://", "postgresql://", 1)


async def _run_psql_migration_script(sqlalchemy_url: str, sql_path: Path) -> None:
    """Execute a psql migration script containing a BEGIN..COMMIT block plus
    trailing autocommit CREATE INDEX CONCURRENTLY statements against Postgres."""
    raw_lines = sql_path.read_text(encoding="utf-8").splitlines()
    clean_lines = [ln for ln in raw_lines if not ln.strip().startswith("\\")]
    sql_body = "\n".join(clean_lines)

    commit_marker = "\nCOMMIT;"
    idx = sql_body.find(commit_marker)
    if idx == -1:
        raise ValueError(f"Expected COMMIT; marker in {sql_path}")

    tx_block = sql_body[: idx + len(commit_marker)]
    post_tx_lines = [
        ln
        for ln in sql_body[idx + len(commit_marker) :].splitlines()
        if ln.strip() and not ln.strip().startswith("--")
    ]
    post_tx_block = "\n".join(post_tx_lines)

    conn = await asyncpg.connect(_to_raw_asyncpg_dsn(sqlalchemy_url))
    try:
        await conn.execute(tx_block)
        for stmt in post_tx_block.split(";"):
            cleaned = stmt.strip()
            if cleaned:
                await conn.execute(cleaned)
    finally:
        await conn.close()


@unittest.skipUnless(
    TEST_DATABASE_URL,
    "TEST_DATABASE_URL not set; skipping Phase 5B PostgreSQL API tests",
)
class Phase5BHolidayCalendarPostgresTests(unittest.IsolatedAsyncioTestCase):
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
            self.session_start = session.start_date
            self.session_end = session.end_date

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

    async def _create_staff_employee(
        self,
        *,
        suf: str,
        tag: str,
        staff_type: str,
        designation: str,
        status_val: TeacherStatusEnum = TeacherStatusEnum.ACTIVE,
        role_name: str | None = None,
        with_login: bool = False,
    ) -> dict:
        password = "Password123!"
        email = (
            f"p5b.{tag.lower()}.{suf}@ekdant.edu"
            if with_login
            else f"nologin.p5b.{tag.lower()}.{suf}@internal.invalid"
        )
        phone = str(9500000000 + secrets.randbelow(499999999))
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
                role = self.role_by_name[role_name]
                db.add(UserRole(user_id=uid, role_id=role.id))
            db.add(
                Teacher(
                    id=uid,
                    employee_code=f"P5B-{tag}-{suf}",
                    staff_type=staff_type,
                    designation=designation,
                    first_name=f"P5B{tag}",
                    last_name="Staff",
                    joining_date=date(2025, 4, 1),
                    base_salary=25000.00,
                    status=status_val,
                )
            )
            await db.commit()
        token = await self._login(email, password) if with_login else None
        return {"id": uid, "email": email, "password": password, "token": token}

    async def _create_portal_user(self, *, suf: str, role_name: str) -> str:
        password = "Password123!"
        email = f"p5b.{role_name.lower()}.{suf}@ekdant.edu"
        phone = str(9600000000 + secrets.randbelow(399999999))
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

    async def test_calendar_crud_filtering_associations_and_lifecycle(self):
        suf = secrets.token_hex(4).upper()
        teach_emp = await self._create_staff_employee(
            suf=suf,
            tag="TCH",
            staff_type=StaffTypeEnum.TEACHING.value,
            designation="Teacher",
            role_name=RoleNameEnum.TEACHER.value,
            with_login=True,
        )
        adm_emp = await self._create_staff_employee(
            suf=suf, tag="ADM", staff_type=StaffTypeEnum.NON_TEACHING.value, designation="School Admin"
        )
        swp_emp = await self._create_staff_employee(
            suf=suf, tag="SWP", staff_type=StaffTypeEnum.NON_TEACHING.value, designation="Sweeper"
        )
        left_emp = await self._create_staff_employee(
            suf=suf,
            tag="LFT",
            staff_type=StaffTypeEnum.NON_TEACHING.value,
            designation="Clerk",
            status_val=TeacherStatusEnum.LEFT,
        )

        # Pre-existing employees retain holiday_calendar_id=NULL (UNASSIGNED) by default
        c_un, b_un = await asgi_request(
            "GET", f"/admin/teachers/{teach_emp['id']}/holiday-calendar", token=self.admin_token
        )
        self.assertEqual(c_un, 200, b_un)
        self.assertIsNone(b_un["holiday_calendar_id"])
        self.assertEqual(b_un["assignment_status"], "UNASSIGNED_LEGACY_FALLBACK")

        # 1. Create calendars (including lowercase normalization + two distinct NON_TEACHING calendars + ANY)
        c_tc, cal_teach = await asgi_request(
            "POST",
            "/admin/holiday-calendars",
            json_body={
                "code": f"  teaching_cal_{suf}  ",
                "name": f"Teaching Calendar {suf}",
                "description": "Teaching staff breaks and academic holidays",
                "target_staff_type": "TEACHING",
            },
            token=self.admin_token,
        )
        self.assertEqual(c_tc, 201, cal_teach)
        self.assertEqual(cal_teach["code"], f"TEACHING_CAL_{suf}")
        self.assertTrue(cal_teach["is_active"])
        self.assertEqual(cal_teach["assigned_employee_count"], 0)

        c_oc, cal_office = await asgi_request(
            "POST",
            "/admin/holiday-calendars",
            json_body={
                "code": f"OFFICE_CAL_{suf}",
                "name": f"Office Calendar {suf}",
                "target_staff_type": "NON_TEACHING",
            },
            token=self.admin_token,
        )
        self.assertEqual(c_oc, 201, cal_office)

        c_sc, cal_sweeper = await asgi_request(
            "POST",
            "/admin/holiday-calendars",
            json_body={
                "code": f"SWEEPER_CAL_{suf}",
                "name": f"Sweeper Shift Calendar {suf}",
                "target_staff_type": "NON_TEACHING",
            },
            token=self.admin_token,
        )
        self.assertEqual(c_sc, 201, cal_sweeper)

        c_ac, cal_any = await asgi_request(
            "POST",
            "/admin/holiday-calendars",
            json_body={
                "code": f"GENERAL_STAFF_{suf}",
                "name": f"General Staff Calendar {suf}",
                "target_staff_type": "ANY",
            },
            token=self.admin_token,
        )
        self.assertEqual(c_ac, 201, cal_any)

        # Duplicate code (even lowercase) -> 400; invalid target_staff_type -> 422
        c_dup, _ = await asgi_request(
            "POST",
            "/admin/holiday-calendars",
            json_body={
                "code": f"office_cal_{suf}",
                "name": "Duplicate Office",
                "target_staff_type": "NON_TEACHING",
            },
            token=self.admin_token,
        )
        self.assertEqual(c_dup, 400)
        c_bad_enum, _ = await asgi_request(
            "POST",
            "/admin/holiday-calendars",
            json_body={
                "code": f"BAD_{suf}",
                "name": "Invalid Target",
                "target_staff_type": "ADMIN",
            },
            token=self.admin_token,
        )
        self.assertEqual(c_bad_enum, 422)

        # Filtering GET /admin/holiday-calendars
        c_nt, nt_list = await asgi_request(
            "GET",
            "/admin/holiday-calendars",
            query={"target_staff_type": "NON_TEACHING", "is_active": "true", "search": f"sweeper_cal_{suf}".lower()},
            token=self.admin_token,
        )
        self.assertEqual(c_nt, 200, nt_list)
        self.assertEqual([c["id"] for c in nt_list], [cal_sweeper["id"]])

        # PUT metadata update + duplicate code check
        c_upd, upd_cal = await asgi_request(
            "PUT",
            f"/admin/holiday-calendars/{cal_office['id']}",
            json_body={"name": f"School Admin Office Calendar {suf}", "description": "Updated office schedule"},
            token=self.admin_token,
        )
        self.assertEqual(c_upd, 200, upd_cal)
        self.assertEqual(upd_cal["name"], f"School Admin Office Calendar {suf}")

        c_upd_dup, _ = await asgi_request(
            "PUT",
            f"/admin/holiday-calendars/{cal_office['id']}",
            json_body={"code": cal_sweeper["code"]},
            token=self.admin_token,
        )
        self.assertEqual(c_upd_dup, 400)

        # 2. Holiday associations: STAFF-only, shared across calendars, duplicate -> 409, unlink keeps Holiday
        c_hs, hol_staff = await asgi_request(
            "POST",
            "/admin/holidays",
            json_body={
                "academic_session_id": self.session_id,
                "title": f"Staff Orientation Off {suf}",
                "start_date": "2026-11-05",
                "end_date": "2026-11-05",
                "applicable_to": "STAFF",
            },
            token=self.admin_token,
        )
        self.assertEqual(c_hs, 201, hol_staff)

        c_ht, hol_teacher = await asgi_request(
            "POST",
            "/admin/holidays",
            json_body={
                "academic_session_id": self.session_id,
                "title": f"Teacher Prep Day {suf}",
                "start_date": "2026-11-06",
                "applicable_to": "TEACHER",
            },
            token=self.admin_token,
        )
        c_ha, hol_all = await asgi_request(
            "POST",
            "/admin/holidays",
            json_body={
                "academic_session_id": self.session_id,
                "title": f"All Holiday {suf}",
                "start_date": "2026-11-07",
                "applicable_to": "ALL",
            },
            token=self.admin_token,
        )
        c_hst, hol_student = await asgi_request(
            "POST",
            "/admin/holidays",
            json_body={
                "academic_session_id": self.session_id,
                "title": f"Student Picnic {suf}",
                "start_date": "2026-11-08",
                "applicable_to": "STUDENT",
            },
            token=self.admin_token,
        )
        self.assertEqual((c_ht, c_ha, c_hst), (201, 201, 201))

        # Reject linking non-STAFF targets
        for bad_hol in (hol_all, hol_student, hol_teacher):
            c_bad_lnk, _ = await asgi_request(
                "POST",
                f"/admin/holiday-calendars/{cal_teach['id']}/holidays/{bad_hol['id']}",
                token=self.admin_token,
            )
            self.assertEqual(c_bad_lnk, 400, f"Expected 400 linking {bad_hol['applicable_to']} holiday")

        # Link STAFF holiday to TEACHING_CAL and reuse same STAFF holiday in OFFICE_CAL
        c_l1, d_l1 = await asgi_request(
            "POST",
            f"/admin/holiday-calendars/{cal_teach['id']}/holidays/{hol_staff['id']}",
            token=self.admin_token,
        )
        self.assertEqual(c_l1, 201, d_l1)
        self.assertEqual([h["id"] for h in d_l1["holidays"]], [hol_staff["id"]])

        c_l2, d_l2 = await asgi_request(
            "POST",
            f"/admin/holiday-calendars/{cal_office['id']}/holidays/{hol_staff['id']}",
            token=self.admin_token,
        )
        self.assertEqual(c_l2, 201, d_l2)
        self.assertEqual([h["id"] for h in d_l2["holidays"]], [hol_staff["id"]])

        # Duplicate link -> 409
        c_dup_lnk, _ = await asgi_request(
            "POST",
            f"/admin/holiday-calendars/{cal_teach['id']}/holidays/{hol_staff['id']}",
            token=self.admin_token,
        )
        self.assertEqual(c_dup_lnk, 409)

        # GET /admin/holiday-calendars/{id}/holidays (with and without academic_session_id)
        c_ch, cal_hols = await asgi_request(
            "GET",
            f"/admin/holiday-calendars/{cal_teach['id']}/holidays",
            query={"academic_session_id": self.session_id},
            token=self.admin_token,
        )
        self.assertEqual(c_ch, 200)
        self.assertEqual([h["id"] for h in cal_hols], [hol_staff["id"]])

        c_ch_empty, cal_hols_empty = await asgi_request(
            "GET",
            f"/admin/holiday-calendars/{cal_teach['id']}/holidays",
            query={"academic_session_id": 9999999},
            token=self.admin_token,
        )
        self.assertEqual(c_ch_empty, 200)
        self.assertEqual(cal_hols_empty, [])

        # Unlink from cal_teach: removes link only, preserves Holiday row and cal_office link
        c_ul, d_ul = await asgi_request(
            "DELETE",
            f"/admin/holiday-calendars/{cal_teach['id']}/holidays/{hol_staff['id']}",
            token=self.admin_token,
        )
        self.assertEqual(c_ul, 200, d_ul)
        self.assertEqual(d_ul["holidays"], [])

        c_ul_404, _ = await asgi_request(
            "DELETE",
            f"/admin/holiday-calendars/{cal_teach['id']}/holidays/{hol_staff['id']}",
            token=self.admin_token,
        )
        self.assertEqual(c_ul_404, 404)

        c_adm_hols, adm_hol_rows = await asgi_request(
            "GET",
            "/admin/holidays",
            query={"academic_session_id": self.session_id, "applicable_to": "STAFF"},
            token=self.admin_token,
        )
        self.assertEqual(c_adm_hols, 200)
        self.assertTrue(any(h["id"] == hol_staff["id"] for h in adm_hol_rows))

        c_off_det, off_det = await asgi_request(
            "GET", f"/admin/holiday-calendars/{cal_office['id']}", token=self.admin_token
        )
        self.assertEqual(c_off_det, 200)
        self.assertEqual([h["id"] for h in off_det["holidays"]], [hol_staff["id"]])

        # Public GET /holidays MUST NOT expose linked STAFF or TEACHER holidays
        c_pub, pub_hols = await asgi_request(
            "GET", "/holidays", query={"academic_session_id": self.session_id}
        )
        self.assertEqual(c_pub, 200)
        pub_ids = {h["id"] for h in pub_hols}
        self.assertIn(hol_all["id"], pub_ids)
        self.assertIn(hol_student["id"], pub_ids)
        self.assertNotIn(hol_staff["id"], pub_ids)
        self.assertNotIn(hol_teacher["id"], pub_ids)

        # 3. Employee calendar assignment compatibility matrix
        # Assign distinct calendars to Teacher, School Admin, and Sweeper
        c_a1, a1 = await asgi_request(
            "PUT",
            f"/admin/teachers/{teach_emp['id']}/holiday-calendar",
            json_body={"holiday_calendar_id": cal_teach["id"]},
            token=self.admin_token,
        )
        self.assertEqual(c_a1, 200, a1)
        self.assertEqual(a1["holiday_calendar_id"], cal_teach["id"])
        self.assertEqual(a1["assignment_status"], "ASSIGNED")

        c_a2, a2 = await asgi_request(
            "PUT",
            f"/admin/teachers/{adm_emp['id']}/holiday-calendar",
            json_body={"holiday_calendar_id": cal_office["id"]},
            token=self.admin_token,
        )
        self.assertEqual(c_a2, 200, a2)
        self.assertEqual(a2["calendar_code"], cal_office["code"])

        c_a3, a3 = await asgi_request(
            "PUT",
            f"/admin/teachers/{swp_emp['id']}/holiday-calendar",
            json_body={"holiday_calendar_id": cal_sweeper["id"]},
            token=self.admin_token,
        )
        self.assertEqual(c_a3, 200, a3)
        self.assertEqual(a3["calendar_code"], cal_sweeper["code"])

        # Incompatible staff_type -> 400
        c_bad1, _ = await asgi_request(
            "PUT",
            f"/admin/teachers/{teach_emp['id']}/holiday-calendar",
            json_body={"holiday_calendar_id": cal_office["id"]},
            token=self.admin_token,
        )
        self.assertEqual(c_bad1, 400)
        c_bad2, _ = await asgi_request(
            "PUT",
            f"/admin/teachers/{adm_emp['id']}/holiday-calendar",
            json_body={"holiday_calendar_id": cal_teach["id"]},
            token=self.admin_token,
        )
        self.assertEqual(c_bad2, 400)

        # Missing teacher/calendar -> 404
        c_404_t, _ = await asgi_request(
            "PUT",
            "/admin/teachers/00000000-0000-0000-0000-000000000000/holiday-calendar",
            json_body={"holiday_calendar_id": cal_teach["id"]},
            token=self.admin_token,
        )
        c_404_c, _ = await asgi_request(
            "PUT",
            f"/admin/teachers/{teach_emp['id']}/holiday-calendar",
            json_body={"holiday_calendar_id": 9999999},
            token=self.admin_token,
        )
        self.assertEqual((c_404_t, c_404_c), (404, 404))

        # 4. Unrelated TeacherUpdate must NOT clear/modify existing calendar assignment
        c_prof, _ = await asgi_request(
            "PUT",
            f"/admin/teachers/{teach_emp['id']}",
            json_body={"first_name": "UpdatedTeacher", "base_salary": 28000.0},
            token=self.admin_token,
        )
        self.assertEqual(c_prof, 200)
        c_chk, b_chk = await asgi_request(
            "GET", f"/admin/teachers/{teach_emp['id']}/holiday-calendar", token=self.admin_token
        )
        self.assertEqual(c_chk, 200)
        self.assertEqual(b_chk["holiday_calendar_id"], cal_teach["id"])

        # Changing staff_type when current calendar is incompatible (TEACHING -> NON_TEACHING) -> 400
        sweeper_role_id = self.role_by_name["SWEEPER"].id
        c_stype_fail, st_fail_body = await asgi_request(
            "PUT",
            f"/admin/teachers/{teach_emp['id']}",
            json_body={"staff_type": "NON_TEACHING", "role_ids": [sweeper_role_id]},
            token=self.admin_token,
        )
        self.assertEqual(c_stype_fail, 400, st_fail_body)
        self.assertIn("holiday-calendar", st_fail_body["detail"])

        # Assigning ANY calendar allows both TEACHING and NON_TEACHING (and switching staff_type!)
        c_any_t, _ = await asgi_request(
            "PUT",
            f"/admin/teachers/{teach_emp['id']}/holiday-calendar",
            json_body={"holiday_calendar_id": cal_any["id"]},
            token=self.admin_token,
        )
        self.assertEqual(c_any_t, 200)

        # Narrowing ANY -> NON_TEACHING while a TEACHING employee is assigned -> 400
        c_narrow_fail, _ = await asgi_request(
            "PUT",
            f"/admin/holiday-calendars/{cal_any['id']}",
            json_body={"target_staff_type": "NON_TEACHING"},
            token=self.admin_token,
        )
        self.assertEqual(c_narrow_fail, 400)

        # Unassign teach_emp back to NULL (UNASSIGNED), verify staff_type switch now succeeds
        c_clr, b_clr = await asgi_request(
            "PUT",
            f"/admin/teachers/{teach_emp['id']}/holiday-calendar",
            json_body={"holiday_calendar_id": None},
            token=self.admin_token,
        )
        self.assertEqual(c_clr, 200, b_clr)
        self.assertIsNone(b_clr["holiday_calendar_id"])
        self.assertEqual(b_clr["assignment_status"], "UNASSIGNED_LEGACY_FALLBACK")

        c_stype_ok, st_ok_body = await asgi_request(
            "PUT",
            f"/admin/teachers/{teach_emp['id']}",
            json_body={"staff_type": "NON_TEACHING", "role_ids": [sweeper_role_id]},
            token=self.admin_token,
        )
        self.assertEqual(c_stype_ok, 200, st_ok_body)

        # Now cal_any has no TEACHING employees assigned, so narrowing to NON_TEACHING succeeds
        c_narrow_ok, narrow_ok = await asgi_request(
            "PUT",
            f"/admin/holiday-calendars/{cal_any['id']}",
            json_body={"target_staff_type": "NON_TEACHING"},
            token=self.admin_token,
        )
        self.assertEqual(c_narrow_ok, 200, narrow_ok)
        self.assertEqual(narrow_ok["target_staff_type"], "NON_TEACHING")

        # 5. Soft deactivation (DELETE / 409 guard / LEFT employee exception / PUT reactivation)
        # Assign a LEFT employee to cal_sweeper shouldn't prevent deactivation? Wait: LEFT employee
        # cannot fail active guard, whereas ACTIVE swp_emp MUST trigger 409 on both DELETE and PUT is_active=False!
        c_del_409, _ = await asgi_request(
            "DELETE",
            f"/admin/holiday-calendars/{cal_sweeper['id']}",
            token=self.admin_token,
        )
        self.assertEqual(c_del_409, 409)
        c_put_409, _ = await asgi_request(
            "PUT",
            f"/admin/holiday-calendars/{cal_sweeper['id']}",
            json_body={"is_active": False},
            token=self.admin_token,
        )
        self.assertEqual(c_put_409, 409)

        # Unassign ACTIVE sweeper and assign ONLY a LEFT employee to verify only ACTIVE blocks deactivation
        await asgi_request(
            "PUT",
            f"/admin/teachers/{swp_emp['id']}/holiday-calendar",
            json_body={"holiday_calendar_id": None},
            token=self.admin_token,
        )
        await asgi_request(
            "PUT",
            f"/admin/teachers/{left_emp['id']}/holiday-calendar",
            json_body={"holiday_calendar_id": cal_sweeper["id"]},
            token=self.admin_token,
        )

        # Deactivate cal_office after unassigning adm_emp too (preserve its linked holiday!)
        await asgi_request(
            "PUT",
            f"/admin/teachers/{adm_emp['id']}/holiday-calendar",
            json_body={"holiday_calendar_id": None},
            token=self.admin_token,
        )
        c_del_off, del_off = await asgi_request(
            "DELETE", f"/admin/holiday-calendars/{cal_office['id']}", token=self.admin_token
        )
        self.assertEqual(c_del_off, 200, del_off)
        self.assertFalse(del_off["is_active"])
        self.assertEqual([h["id"] for h in del_off["holidays"]], [hol_staff["id"]])

        # Assigning inactive calendar -> 400
        c_inact_assg, _ = await asgi_request(
            "PUT",
            f"/admin/teachers/{adm_emp['id']}/holiday-calendar",
            json_body={"holiday_calendar_id": cal_office["id"]},
            token=self.admin_token,
        )
        self.assertEqual(c_inact_assg, 400)

        # Reactivate via PUT is_active=True and assign again
        c_react, react_cal = await asgi_request(
            "PUT",
            f"/admin/holiday-calendars/{cal_office['id']}",
            json_body={"is_active": True},
            token=self.admin_token,
        )
        self.assertEqual(c_react, 200, react_cal)
        self.assertTrue(react_cal["is_active"])
        c_reassg, _ = await asgi_request(
            "PUT",
            f"/admin/teachers/{adm_emp['id']}/holiday-calendar",
            json_body={"holiday_calendar_id": cal_office["id"]},
            token=self.admin_token,
        )
        self.assertEqual(c_reassg, 200)

        # LEFT employee's calendar can also be softly deactivated
        c_del_swp, del_swp = await asgi_request(
            "DELETE", f"/admin/holiday-calendars/{cal_sweeper['id']}", token=self.admin_token
        )
        self.assertEqual(c_del_swp, 200, del_swp)
        self.assertFalse(del_swp["is_active"])

    async def test_academic_session_holiday_date_bounds_validation(self):
        suf = secrets.token_hex(4).upper()
        before_start = date.fromordinal(self.session_start.toordinal() - 1)
        after_end = date.fromordinal(self.session_end.toordinal() + 1)

        # Outside session bounds on POST -> 400
        c_before, _ = await asgi_request(
            "POST",
            "/admin/holidays",
            json_body={
                "academic_session_id": self.session_id,
                "title": f"Too Early {suf}",
                "start_date": before_start.isoformat(),
                "applicable_to": "STAFF",
            },
            token=self.admin_token,
        )
        c_after, _ = await asgi_request(
            "POST",
            "/admin/holidays",
            json_body={
                "academic_session_id": self.session_id,
                "title": f"Too Late {suf}",
                "start_date": self.session_end.isoformat(),
                "end_date": after_end.isoformat(),
                "applicable_to": "STAFF",
            },
            token=self.admin_token,
        )
        self.assertEqual((c_before, c_after), (400, 400))

        # Exact boundaries on POST -> 201
        c_ok_start, hol = await asgi_request(
            "POST",
            "/admin/holidays",
            json_body={
                "academic_session_id": self.session_id,
                "title": f"Session Start Day {suf}",
                "start_date": self.session_start.isoformat(),
                "end_date": self.session_start.isoformat(),
                "applicable_to": "STAFF",
            },
            token=self.admin_token,
        )
        self.assertEqual(c_ok_start, 201, hol)

        c_ok_end, _ = await asgi_request(
            "POST",
            "/admin/holidays",
            json_body={
                "academic_session_id": self.session_id,
                "title": f"Session End Day {suf}",
                "start_date": self.session_end.isoformat(),
                "end_date": self.session_end.isoformat(),
                "applicable_to": "STAFF",
            },
            token=self.admin_token,
        )
        self.assertEqual(c_ok_end, 201)

        # Moving holiday outside session bounds via PUT -> 400
        c_upd_bad, _ = await asgi_request(
            "PUT",
            f"/admin/holidays/{hol['id']}",
            json_body={"end_date": after_end.isoformat()},
            token=self.admin_token,
        )
        self.assertEqual(c_upd_bad, 400)

    async def test_rbac_permissions_and_openapi_registration(self):
        suf = secrets.token_hex(4).upper()
        target_emp = await self._create_staff_employee(
            suf=f"TGT{suf}",
            tag="TGT",
            staff_type=StaffTypeEnum.NON_TEACHING.value,
            designation="Accountant",
        )
        school_admin = await self._create_staff_employee(
            suf=f"SA{suf}",
            tag="SA",
            staff_type=StaffTypeEnum.NON_TEACHING.value,
            designation="School Admin",
            role_name="SCHOOL_ADMIN",
            with_login=True,
        )
        teacher_emp = await self._create_staff_employee(
            suf=f"TC{suf}",
            tag="TC",
            staff_type=StaffTypeEnum.TEACHING.value,
            designation="Teacher",
            role_name=RoleNameEnum.TEACHER.value,
            with_login=True,
        )
        sweeper_emp = await self._create_staff_employee(
            suf=f"SW{suf}",
            tag="SW",
            staff_type=StaffTypeEnum.NON_TEACHING.value,
            designation="Sweeper",
            role_name="SWEEPER",
            with_login=True,
        )
        librarian_emp = await self._create_staff_employee(
            suf=f"LB{suf}",
            tag="LB",
            staff_type=StaffTypeEnum.NON_TEACHING.value,
            designation="Librarian",
            role_name="LIBRARIAN",
            with_login=True,
        )
        accountant_emp = await self._create_staff_employee(
            suf=f"AC{suf}",
            tag="AC",
            staff_type=StaffTypeEnum.NON_TEACHING.value,
            designation="Accountant",
            role_name="ACCOUNTANT",
            with_login=True,
        )
        parent_tok = await self._create_portal_user(suf=suf, role_name=RoleNameEnum.PARENT.value)
        student_tok = await self._create_portal_user(suf=suf, role_name=RoleNameEnum.STUDENT.value)

        # Custom role holding ONLY holiday:read
        hol_reader_role_name = f"HOLIDAY_VIEWER_{suf}"
        async with self.session_factory() as db:
            hol_read_perm = (
                await db.execute(
                    select(Permission).where(Permission.permission_code == "holiday:read")
                )
            ).scalar_one()
            r = Role(role_name=hol_reader_role_name)
            db.add(r)
            await db.flush()
            db.add(RolePermission(role_id=r.id, permission_id=hol_read_perm.id))
            reader_user = User(
                email=f"p5b.holreader.{suf}@ekdant.edu",
                phone_number=str(9700000000 + secrets.randbelow(299999999)),
                password_hash=hash_password("Password123!"),
                is_active=True,
            )
            db.add(reader_user)
            await db.flush()
            db.add(UserRole(user_id=str(reader_user.id), role_id=r.id))
            await db.commit()
        hol_reader_tok = await self._login(f"p5b.holreader.{suf}@ekdant.edu", "Password123!")

        # SCHOOL_ADMIN holds holiday:read & holiday:write -> full calendar & assignment access
        c_sa_cal, sa_cal = await asgi_request(
            "POST",
            "/admin/holiday-calendars",
            json_body={
                "code": f"SA_CAL_{suf}",
                "name": "School Admin Calendar",
                "target_staff_type": "NON_TEACHING",
            },
            token=school_admin["token"],
        )
        self.assertEqual(c_sa_cal, 201, sa_cal)
        c_sa_assign, _ = await asgi_request(
            "PUT",
            f"/admin/teachers/{target_emp['id']}/holiday-calendar",
            json_body={"holiday_calendar_id": sa_cal["id"]},
            token=school_admin["token"],
        )
        self.assertEqual(c_sa_assign, 200)

        # Holiday-read-only user can GET everything, blocked (403) on writes
        for path in (
            "/admin/holiday-calendars",
            f"/admin/holiday-calendars/{sa_cal['id']}",
            f"/admin/holiday-calendars/{sa_cal['id']}/holidays",
            f"/admin/teachers/{target_emp['id']}/holiday-calendar",
        ):
            c_get, _ = await asgi_request("GET", path, token=hol_reader_tok)
            self.assertEqual(c_get, 200, f"Expected 200 on {path} for holiday:read")

        c_ro_post, _ = await asgi_request(
            "POST",
            "/admin/holiday-calendars",
            json_body={"code": f"RO_FAIL_{suf}", "name": "Nope", "target_staff_type": "ANY"},
            token=hol_reader_tok,
        )
        c_ro_assg, _ = await asgi_request(
            "PUT",
            f"/admin/teachers/{target_emp['id']}/holiday-calendar",
            json_body={"holiday_calendar_id": None},
            token=hol_reader_tok,
        )
        self.assertEqual((c_ro_post, c_ro_assg), (403, 403))

        # PARENT, STUDENT, TEACHER, SWEEPER, LIBRARIAN, ACCOUNTANT -> 403 on all read/write endpoints
        for label, tok in (
            ("PARENT", parent_tok),
            ("STUDENT", student_tok),
            ("TEACHER", teacher_emp["token"]),
            ("SWEEPER", sweeper_emp["token"]),
            ("LIBRARIAN", librarian_emp["token"]),
            ("ACCOUNTANT", accountant_emp["token"]),
        ):
            for method, path, payload in (
                ("GET", "/admin/holiday-calendars", None),
                ("GET", f"/admin/holiday-calendars/{sa_cal['id']}", None),
                ("GET", f"/admin/teachers/{target_emp['id']}/holiday-calendar", None),
                (
                    "POST",
                    "/admin/holiday-calendars",
                    {"code": f"DENY_{suf}", "name": "Deny", "target_staff_type": "ANY"},
                ),
                (
                    "PUT",
                    f"/admin/teachers/{target_emp['id']}/holiday-calendar",
                    {"holiday_calendar_id": None},
                ),
            ):
                code, _ = await asgi_request(method, path, json_body=payload, token=tok)
                self.assertEqual(code, 403, f"Expected 403 for {label} on {method} {path}")

        # OpenAPI documentation check
        c_spec, spec = await asgi_request("GET", "/openapi.json")
        self.assertEqual(c_spec, 200)
        for expected_path in (
            "/admin/holiday-calendars",
            "/admin/holiday-calendars/{calendar_id}",
            "/admin/holiday-calendars/{calendar_id}/holidays/{holiday_id}",
            "/admin/holiday-calendars/{calendar_id}/holidays",
            "/admin/teachers/{teacher_id}/holiday-calendar",
        ):
            self.assertIn(expected_path, spec["paths"])


@unittest.skipUnless(
    PRE5A_MIGRATION_DB_URL and POST5A_MIGRATION_DB_URL,
    "PHASE5A1_PRE5A_DATABASE_URL / PHASE5A1_POST5A_DATABASE_URL not set; skipping Phase 5A.1 migration safety tests",
)
class Phase5A1MigrationSafetyPostgresTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.pre_engine = create_async_engine(PRE5A_MIGRATION_DB_URL, echo=False)
        self.post_engine = create_async_engine(POST5A_MIGRATION_DB_URL, echo=False)
        self.pre_factory = async_sessionmaker(
            bind=self.pre_engine, class_=AsyncSession, expire_on_commit=False
        )
        self.post_factory = async_sessionmaker(
            bind=self.post_engine, class_=AsyncSession, expire_on_commit=False
        )
        self.migration_path = ROOT_DIR / "db" / "migrations" / "2026-migration.sql"

    async def asyncTearDown(self):
        await self.pre_engine.dispose()
        await self.post_engine.dispose()

    async def test_2026_migration_legacy_behavior_and_post5a_safety_idempotency(self):
        # 1. Pre-Phase-5A legacy DB: 2026-migration.sql dedupes duplicate (session, title, start_date)
        #    and creates uq_holiday_session_title_date when uq_holiday_session_title_dates_target is absent.
        async with self.pre_factory() as db:
            sess = (await db.execute(select(AcademicSession).limit(1))).scalar_one()
            await db.execute(
                text(
                    "INSERT INTO holidays (academic_session_id, title, start_date, end_date, applicable_to) "
                    "VALUES (:sid, 'Legacy Duplicate Break', '2026-09-10', '2026-09-10', 'ALL'), "
                    "       (:sid, 'Legacy Duplicate Break', '2026-09-10', '2026-09-11', 'TEACHER')"
                ),
                {"sid": sess.id},
            )
            await db.commit()

        await _run_psql_migration_script(PRE5A_MIGRATION_DB_URL, self.migration_path)

        async with self.pre_factory() as db:
            pre_count = (
                await db.execute(
                    text("SELECT COUNT(*) FROM holidays WHERE title = 'Legacy Duplicate Break'")
                )
            ).scalar_one()
            self.assertEqual(pre_count, 1)
            pre_cons = (
                await db.execute(
                    text(
                        "SELECT conname FROM pg_constraint WHERE conrelid = 'holidays'::regclass "
                        "AND conname IN ('uq_holiday_session_title_date', 'uq_holiday_session_title_dates_target')"
                    )
                )
            ).scalars().all()
            self.assertEqual(pre_cons, ["uq_holiday_session_title_date"])

        # 2. Post-Phase-5A DB: contains uq_holiday_session_title_dates_target and valid same-title+start_date
        #    holidays differing by end_date or applicable_to. Re-running 2026-migration.sql TWICE
        #    MUST delete zero holidays and MUST NEVER recreate uq_holiday_session_title_date.
        async with self.post_factory() as db:
            sess_post = (await db.execute(select(AcademicSession).limit(1))).scalar_one()
            await db.execute(
                text(
                    "INSERT INTO holidays (academic_session_id, title, start_date, end_date, applicable_to) "
                    "VALUES (:sid, 'Diwali Role Break', '2026-10-20', '2026-10-20', 'STAFF'), "
                    "       (:sid, 'Diwali Role Break', '2026-10-20', '2026-10-22', 'TEACHER'), "
                    "       (:sid, 'Diwali Role Break', '2026-10-20', '2026-10-20', 'STUDENT')"
                ),
                {"sid": sess_post.id},
            )
            await db.commit()
            before_total = (await db.execute(select(func.count(Holiday.id)))).scalar_one()

        await _run_psql_migration_script(POST5A_MIGRATION_DB_URL, self.migration_path)
        await _run_psql_migration_script(POST5A_MIGRATION_DB_URL, self.migration_path)

        async with self.post_factory() as db:
            after_total = (await db.execute(select(func.count(Holiday.id)))).scalar_one()
            self.assertEqual(after_total, before_total)
            diwali_count = (
                await db.execute(
                    select(func.count(Holiday.id)).where(Holiday.title == "Diwali Role Break")
                )
            ).scalar_one()
            self.assertEqual(diwali_count, 3)
            post_cons = (
                await db.execute(
                    text(
                        "SELECT conname FROM pg_constraint WHERE conrelid = 'holidays'::regclass "
                        "AND conname IN ('uq_holiday_session_title_date', 'uq_holiday_session_title_dates_target')"
                    )
                )
            ).scalars().all()
            self.assertIn("uq_holiday_session_title_dates_target", post_cons)
            self.assertNotIn("uq_holiday_session_title_date", post_cons)
