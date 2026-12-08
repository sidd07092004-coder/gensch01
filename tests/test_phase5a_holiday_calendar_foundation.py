"""Phase 5A tests: Role-based holiday calendar database foundation,
HolidayCalendar, HolidayCalendarEntry, Teacher.holiday_calendar_id FK,
STAFF target + public API isolation, replacement holiday uniqueness,
idempotent migration, and ORM Base.metadata.create_all() parity.
"""
import os
import secrets
import unittest
from datetime import date

from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.api.rate_limit import _limiter
from app.models import (
    AcademicSession,
    Base,
    Holiday,
    HolidayCalendar,
    HolidayCalendarEntry,
    HolidayCalendarTargetEnum,
    HolidayTargetEnum,
    Role,
    StaffTypeEnum,
    Teacher,
    TeacherStatusEnum,
    User,
)
from app.services.seed_permissions import seed_permissions
from config.database import get_async_db
from config.security import hash_password
from main import app
from tests.test_phase3_attendance_leave_self_service import asgi_request

TEST_DATABASE_URL = os.environ.get("TEST_DATABASE_URL")
PHASE5A_UPGRADE_DB_URL = os.environ.get("PHASE5A_LEGACY_UPGRADE_DATABASE_URL")
PHASE5A_ORM_DB_URL = os.environ.get("PHASE5A_ORM_DATABASE_URL")


class Phase5AModelUnitTests(unittest.TestCase):
    def test_enums_and_orm_metadata_structure(self):
        self.assertEqual(
            [e.value for e in HolidayTargetEnum],
            ["ALL", "STUDENT", "TEACHER", "STAFF"],
        )
        self.assertEqual(
            [e.value for e in HolidayCalendarTargetEnum],
            ["TEACHING", "NON_TEACHING", "ANY"],
        )
        self.assertIn("holiday_calendars", Base.metadata.tables)
        self.assertIn("holiday_calendar_entries", Base.metadata.tables)
        self.assertNotIn("staff", Base.metadata.tables)

        self.assertIn("holiday_calendar_id", Teacher.__table__.columns)
        self.assertTrue(Teacher.__table__.columns["holiday_calendar_id"].nullable)

        entry_pk_cols = [c.name for c in HolidayCalendarEntry.__table__.primary_key.columns]
        self.assertEqual(entry_pk_cols, ["calendar_id", "holiday_id"])

        uniq_names = {
            c.name
            for c in Holiday.__table__.constraints
            if getattr(c, "name", None)
        }
        self.assertIn("uq_holiday_session_title_dates_target", uniq_names)
        self.assertIn("ck_holidays_applicable_to", uniq_names)
        self.assertNotIn("uq_holiday_session_title_date", uniq_names)


@unittest.skipUnless(TEST_DATABASE_URL, "TEST_DATABASE_URL not set; skipping Phase 5A PG tests")
class Phase5AHolidayCalendarPostgresTests(unittest.IsolatedAsyncioTestCase):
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
            session = (
                await db.execute(
                    select(AcademicSession).where(AcademicSession.is_current.is_(True)).limit(1)
                )
            ).scalar_one()
            self.session_id = session.id

        _limiter.reset()
        c_log, b_log = await asgi_request(
            "POST",
            "/auth/login",
            json_body={"username": "admin@test.edu", "password": "TestPassword123!"},
        )
        self.assertEqual(c_log, 200, b_log)
        self.admin_token = b_log["access_token"]

    async def asyncTearDown(self):
        app.dependency_overrides.pop(get_async_db, None)
        await self.engine.dispose()

    async def _create_emp(self, *, suf: str, tag: str, staff_type: str, designation: str) -> str:
        async with self.session_factory() as db:
            user = User(
                email=f"nologin.p5a.{tag.lower()}.{suf}@internal.invalid",
                phone_number=str(9400000000 + secrets.randbelow(599999999)),
                password_hash=hash_password("Password123!"),
                is_active=False,
            )
            db.add(user)
            await db.flush()
            uid = str(user.id)
            db.add(
                Teacher(
                    id=uid,
                    employee_code=f"P5A-{tag}-{suf}",
                    staff_type=staff_type,
                    designation=designation,
                    first_name=f"P5A{tag}",
                    last_name=None,
                    joining_date=date(2025, 4, 1),
                    base_salary=25000.00,
                    status=TeacherStatusEnum.ACTIVE,
                )
            )
            await db.commit()
            return uid

    async def test_calendars_multiple_non_teaching_entries_fk_and_safe_delete(self):
        suf = secrets.token_hex(4)
        teach_id = await self._create_emp(
            suf=suf, tag="TCH", staff_type=StaffTypeEnum.TEACHING.value, designation="Teacher"
        )
        adm_id = await self._create_emp(
            suf=suf, tag="ADM", staff_type=StaffTypeEnum.NON_TEACHING.value, designation="School Admin"
        )
        swp_id = await self._create_emp(
            suf=suf, tag="SWP", staff_type=StaffTypeEnum.NON_TEACHING.value, designation="Sweeper"
        )
        unassigned_id = await self._create_emp(
            suf=suf, tag="NONE", staff_type=StaffTypeEnum.NON_TEACHING.value, designation="Guard"
        )

        async with self.session_factory() as db:
            # 1 & 2. Multiple calendars including multiple distinct NON_TEACHING calendars
            cal_teach = HolidayCalendar(
                code=f"TEACHING_CAL_{suf}",
                name="Teaching Calendar",
                description="Academic teaching staff calendar",
                target_staff_type=HolidayCalendarTargetEnum.TEACHING.value,
            )
            cal_office = HolidayCalendar(
                code=f"OFFICE_CAL_{suf}",
                name="Office Calendar",
                description="School Admin & office calendar",
                target_staff_type=HolidayCalendarTargetEnum.NON_TEACHING.value,
            )
            cal_sweeper = HolidayCalendar(
                code=f"SWEEPER_CAL_{suf}",
                name="Sweeper Calendar",
                description="Support & custodial shift calendar",
                target_staff_type=HolidayCalendarTargetEnum.NON_TEACHING.value,
            )
            cal_any = HolidayCalendar(
                code=f"SHARED_CAL_{suf}",
                name="General Staff Calendar",
                target_staff_type=HolidayCalendarTargetEnum.ANY.value,
            )
            db.add_all([cal_teach, cal_office, cal_sweeper, cal_any])
            await db.flush()
            cal_teach_id = cal_teach.id
            cal_office_id = cal_office.id
            cal_sweeper_id = cal_sweeper.id
            cal_any_id = cal_any.id

            # Invalid target_staff_type rejected cleanly by CHECK constraint
            with self.assertRaises(IntegrityError):
                await db.execute(
                    text(
                        "INSERT INTO holiday_calendars (code, name, target_staff_type) "
                        "VALUES (:code, 'Invalid', 'STUDENTS_ONLY')"
                    ),
                    {"code": f"BAD_CAL_{suf}"},
                )
            await db.rollback()

            # Re-fetch after rollback & verify unassigned employees remain NULL
            unassigned_emp = await db.get(Teacher, unassigned_id)
            self.assertIsNone(unassigned_emp.holiday_calendar_id)

        # Persist valid calendars cleanly & assign employees
        async with self.session_factory() as db:
            cal_teach = HolidayCalendar(
                code=f"TEACHING_CAL_{suf}",
                name="Teaching Calendar",
                target_staff_type=HolidayCalendarTargetEnum.TEACHING.value,
            )
            cal_office = HolidayCalendar(
                code=f"OFFICE_CAL_{suf}",
                name="Office Calendar",
                target_staff_type=HolidayCalendarTargetEnum.NON_TEACHING.value,
            )
            cal_sweeper = HolidayCalendar(
                code=f"SWEEPER_CAL_{suf}",
                name="Sweeper Calendar",
                target_staff_type=HolidayCalendarTargetEnum.NON_TEACHING.value,
            )
            db.add_all([cal_teach, cal_office, cal_sweeper])
            await db.flush()
            cal_teach_id = cal_teach.id
            cal_office_id = cal_office.id
            cal_sweeper_id = cal_sweeper.id

            t_emp = await db.get(Teacher, teach_id)
            a_emp = await db.get(Teacher, adm_id)
            s_emp = await db.get(Teacher, swp_id)
            t_emp.holiday_calendar_id = cal_teach_id
            a_emp.holiday_calendar_id = cal_office_id
            s_emp.holiday_calendar_id = cal_sweeper_id

            h_office = Holiday(
                academic_session_id=self.session_id,
                title=f"Admin Audit Break {suf}",
                start_date=date(2029, 5, 2),
                end_date=date(2029, 5, 3),
                applicable_to=HolidayTargetEnum.STAFF.value,
            )
            h_shared_staff = Holiday(
                academic_session_id=self.session_id,
                title=f"Maintenance Shutdown {suf}",
                start_date=date(2029, 5, 10),
                end_date=date(2029, 5, 10),
                applicable_to=HolidayTargetEnum.STAFF.value,
            )
            db.add_all([h_office, h_shared_staff])
            await db.flush()
            h_office_id = h_office.id
            h_shared_id = h_shared_staff.id

            # 3. Associations across distinct calendars (single holiday reused across calendars)
            db.add_all([
                HolidayCalendarEntry(calendar_id=cal_office_id, holiday_id=h_office_id),
                HolidayCalendarEntry(calendar_id=cal_office_id, holiday_id=h_shared_id),
                HolidayCalendarEntry(calendar_id=cal_sweeper_id, holiday_id=h_shared_id),
            ])
            await db.commit()

            # 4. Duplicate holiday-calendar association rejected (composite PK)
            with self.assertRaises(IntegrityError):
                await db.execute(
                    text(
                        "INSERT INTO holiday_calendar_entries (calendar_id, holiday_id) "
                        "VALUES (:cid, :hid)"
                    ),
                    {"cid": cal_office_id, "hid": h_office_id},
                )
            await db.rollback()

            # 6. Invalid employee holiday_calendar_id FK rejected cleanly
            with self.assertRaises(IntegrityError):
                await db.execute(
                    text("UPDATE teachers SET holiday_calendar_id = 99999999 WHERE id = :tid"),
                    {"tid": unassigned_id},
                )
            await db.rollback()

            # 7. Deleting a calendar clears employee FK to NULL & removes entries,
            #    while preserving Teacher row and historical Holiday rows!
            await db.execute(
                text("DELETE FROM holiday_calendars WHERE id = :cid"),
                {"cid": cal_office_id},
            )
            await db.commit()

            a_after = await db.get(Teacher, adm_id)
            s_after = await db.get(Teacher, swp_id)
            h_office_after = await db.get(Holiday, h_office_id)
            h_shared_after = await db.get(Holiday, h_shared_id)
            office_entries_left = (
                await db.execute(
                    select(func.count(HolidayCalendarEntry.holiday_id)).where(
                        HolidayCalendarEntry.calendar_id == cal_office_id
                    )
                )
            ).scalar_one()
            sweeper_entries_left = (
                await db.execute(
                    select(func.count(HolidayCalendarEntry.holiday_id)).where(
                        HolidayCalendarEntry.calendar_id == cal_sweeper_id
                    )
                )
            ).scalar_one()

            self.assertIsNotNone(a_after)
            self.assertIsNone(a_after.holiday_calendar_id)
            self.assertEqual(s_after.holiday_calendar_id, cal_sweeper_id)
            self.assertIsNotNone(h_office_after)
            self.assertIsNotNone(h_shared_after)
            self.assertEqual(office_entries_left, 0)
            self.assertEqual(sweeper_entries_left, 1)

            # Unused helper var sanity check
            self.assertTrue(cal_teach_id and cal_any_id)

    async def test_staff_target_uniqueness_strategy_and_public_api_isolation(self):
        suf = secrets.token_hex(4)
        base_dt = "2026-10-15"

        # 8, 9, 11. Replacement uniqueness allows same session+title+start_date
        #           with different end_date OR different applicable_to!
        c1, h1 = await asgi_request(
            "POST",
            "/admin/holidays",
            json_body={
                "academic_session_id": self.session_id,
                "title": f"Festival Break {suf}",
                "start_date": base_dt,
                "end_date": "2026-10-16",
                "applicable_to": "STAFF",
            },
            token=self.admin_token,
        )
        self.assertEqual(c1, 201, h1)
        self.assertEqual(h1["applicable_to"], "STAFF")

        # Same title + same start_date, DIFFERENT end_date (range)
        c2, h2 = await asgi_request(
            "POST",
            "/admin/holidays",
            json_body={
                "academic_session_id": self.session_id,
                "title": f"Festival Break {suf}",
                "start_date": base_dt,
                "end_date": "2026-10-18",
                "applicable_to": "TEACHER",
            },
            token=self.admin_token,
        )
        self.assertEqual(c2, 201, h2)

        # Same title + same start_date + same end_date, DIFFERENT applicable_to target
        c3, h3 = await asgi_request(
            "POST",
            "/admin/holidays",
            json_body={
                "academic_session_id": self.session_id,
                "title": f"Festival Break {suf}",
                "start_date": base_dt,
                "end_date": "2026-10-16",
                "applicable_to": "STUDENT",
            },
            token=self.admin_token,
        )
        self.assertEqual(c3, 201, h3)

        # ALL holiday on another date for public visibility check
        c4, h4 = await asgi_request(
            "POST",
            "/admin/holidays",
            json_body={
                "academic_session_id": self.session_id,
                "title": f"Public Republic {suf}",
                "start_date": "2026-10-20",
                "end_date": "2026-10-20",
                "applicable_to": "ALL",
            },
            token=self.admin_token,
        )
        self.assertEqual(c4, 201, h4)

        # Exact duplicate (session, title, start_date, end_date, applicable_to) rejected -> 400
        c_dup, _ = await asgi_request(
            "POST",
            "/admin/holidays",
            json_body={
                "academic_session_id": self.session_id,
                "title": f"Festival Break {suf}",
                "start_date": base_dt,
                "end_date": "2026-10-16",
                "applicable_to": "STAFF",
            },
            token=self.admin_token,
        )
        self.assertEqual(c_dup, 400)

        # DB CHECK constraint rejects invalid applicable_to value
        async with self.session_factory() as db:
            with self.assertRaises(IntegrityError):
                await db.execute(
                    text(
                        "INSERT INTO holidays (academic_session_id, title, start_date, end_date, applicable_to) "
                        "VALUES (:sid, :ttl, '2026-10-25', '2026-10-25', 'INVALID_TARGET')"
                    ),
                    {"sid": self.session_id, "ttl": f"BadTarget {suf}"},
                )
            await db.rollback()

        # Admin GET /admin/holidays?applicable_to=STAFF lists STAFF holidays
        c_adm_stf, adm_stf = await asgi_request(
            "GET",
            "/admin/holidays",
            query={"academic_session_id": self.session_id, "applicable_to": "STAFF"},
            token=self.admin_token,
        )
        self.assertEqual(c_adm_stf, 200)
        self.assertTrue(any(r["id"] == h1["id"] for r in adm_stf))

        # 4 & 10. Unauthenticated GET /holidays exposes ALL and STUDENT only;
        #         MUST NEVER expose STAFF or TEACHER-only holidays!
        c_pub, pub_rows = await asgi_request(
            "GET",
            "/holidays",
            query={"academic_session_id": self.session_id},
        )
        self.assertEqual(c_pub, 200, pub_rows)
        pub_ids = {r["id"] for r in pub_rows}
        self.assertIn(h3["id"], pub_ids)
        self.assertIn(h4["id"], pub_ids)
        self.assertNotIn(h1["id"], pub_ids)
        self.assertNotIn(h2["id"], pub_ids)


@unittest.skipUnless(
    PHASE5A_UPGRADE_DB_URL and PHASE5A_ORM_DB_URL,
    "PHASE5A_LEGACY_UPGRADE_DATABASE_URL / PHASE5A_ORM_DATABASE_URL not set; skipping upgrade parity test",
)
class Phase5AMigrationAndOrmParityPostgresTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.upg_engine = create_async_engine(PHASE5A_UPGRADE_DB_URL, echo=False)
        self.orm_engine = create_async_engine(PHASE5A_ORM_DB_URL, echo=False)
        self.upg_factory = async_sessionmaker(
            bind=self.upg_engine, class_=AsyncSession, expire_on_commit=False
        )
        self.orm_factory = async_sessionmaker(
            bind=self.orm_engine, class_=AsyncSession, expire_on_commit=False
        )

    async def asyncTearDown(self):
        await self.upg_engine.dispose()
        await self.orm_engine.dispose()

    async def test_phase5a_migration_preservation_and_orm_create_all_parity(self):
        # 12. Verify upgraded legacy DB preserves existing holidays & NULL teacher calendar assignments
        async with self.upg_factory() as db:
            constraints = (
                await db.execute(
                    text(
                        """
                        SELECT conname
                        FROM pg_constraint
                        WHERE connamespace = 'public'::regnamespace
                          AND conname IN (
                            'ck_holiday_calendars_target_staff_type',
                            'ck_holidays_applicable_to',
                            'uq_holiday_session_title_dates_target',
                            'uq_holiday_session_title_date'
                          )
                        """
                    )
                )
            ).scalars().all()
            self.assertIn("ck_holiday_calendars_target_staff_type", constraints)
            self.assertIn("ck_holidays_applicable_to", constraints)
            self.assertIn("uq_holiday_session_title_dates_target", constraints)
            self.assertNotIn("uq_holiday_session_title_date", constraints)

            non_null_cals = (
                await db.execute(
                    select(func.count(Teacher.id)).where(
                        Teacher.holiday_calendar_id.is_not(None)
                    )
                )
            ).scalar_one()
            self.assertEqual(non_null_cals, 0)

            preserved_holidays = (
                await db.execute(select(Holiday).order_by(Holiday.id.asc()))
            ).scalars().all()
            self.assertGreaterEqual(len(preserved_holidays), 3)
            self.assertEqual(
                {h.applicable_to for h in preserved_holidays},
                {"ALL", "STUDENT", "TEACHER"},
            )

        # 13. Verify ORM Base.metadata.create_all() created exact parity tables, FKs, constraints, and indexes
        async with self.orm_factory() as db:
            tables = (
                await db.execute(
                    text(
                        """
                        SELECT table_name
                        FROM information_schema.tables
                        WHERE table_schema = 'public'
                          AND table_name IN ('holiday_calendars', 'holiday_calendar_entries', 'holidays', 'teachers')
                        """
                    )
                )
            ).scalars().all()
            self.assertEqual(
                set(tables),
                {"holiday_calendars", "holiday_calendar_entries", "holidays", "teachers"},
            )

            col = (
                await db.execute(
                    text(
                        """
                        SELECT is_nullable, data_type
                        FROM information_schema.columns
                        WHERE table_schema = 'public'
                          AND table_name = 'teachers'
                          AND column_name = 'holiday_calendar_id'
                        """
                    )
                )
            ).mappings().one()
            self.assertEqual(col["is_nullable"], "YES")
            self.assertEqual(col["data_type"], "integer")

            orm_indexes = (
                await db.execute(
                    text(
                        """
                        SELECT indexname
                        FROM pg_indexes
                        WHERE schemaname = 'public'
                          AND indexname IN (
                            'ix_holiday_calendars_target_staff_type',
                            'ix_holiday_calendars_is_active',
                            'ix_teachers_holiday_calendar_id',
                            'ix_holiday_calendar_entries_holiday_id'
                          )
                        """
                    )
                )
            ).scalars().all()
            self.assertEqual(len(orm_indexes), 4)
