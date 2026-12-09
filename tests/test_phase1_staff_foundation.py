"""Phase 1 tests: Database/model foundation, additive migration, and schema parity.

Unit tests run standalone with zero database dependency.
PostgreSQL integration tests run when `TEST_DATABASE_URL` (asyncpg URL) is set
against a dedicated, disposable test database.
"""
import os
import secrets
import unittest
from datetime import date
from pathlib import Path
from types import SimpleNamespace

from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.models import (
    Admin,
    Base,
    Role,
    SalaryHistory,
    StaffLeave,
    StaffTypeEnum,
    Teacher,
    TeacherSalaryLedger,
    TeacherStatusEnum,
    User,
)
from app.models.attendance import TeacherAttendanceLog
from app.schemas.user import (
    TeacherResponse,
    build_teacher_response,
    format_full_name,
)


ROOT_DIR = Path(__file__).resolve().parents[1]
TEST_DATABASE_URL = os.environ.get("TEST_DATABASE_URL")


class Phase1ModelUnitTests(unittest.TestCase):
    def test_no_separate_staff_table_exists(self):
        self.assertNotIn("staff", Base.metadata.tables)
        self.assertEqual(Teacher.__tablename__, "teachers")

    def test_staff_type_enum_and_teacher_columns(self):
        self.assertEqual(StaffTypeEnum.TEACHING.value, "TEACHING")
        self.assertEqual(StaffTypeEnum.NON_TEACHING.value, "NON_TEACHING")
        self.assertEqual([e.value for e in StaffTypeEnum], ["TEACHING", "NON_TEACHING"])

        cols = Teacher.__table__.columns
        self.assertIn("staff_type", cols)
        self.assertIn("designation", cols)
        self.assertFalse(cols["staff_type"].nullable)
        self.assertEqual(cols["staff_type"].server_default.arg, "TEACHING")
        self.assertTrue(cols["designation"].nullable)
        self.assertTrue(cols["last_name"].nullable)
        self.assertTrue(cols["date_of_birth"].nullable)

        constraint_names = {c.name for c in Teacher.__table__.constraints}
        self.assertIn("ck_teachers_staff_type", constraint_names)
        index_names = {idx.name for idx in Teacher.__table__.indexes}
        self.assertIn("ix_teachers_staff_type", index_names)
        self.assertIn("ix_teachers_designation", index_names)

    def test_staff_type_validator_normalizes_and_rejects_invalid(self):
        t_default = Teacher(
            id="00000000-0000-0000-0000-000000000001",
            employee_code="EMP-T1",
            first_name="Rahul",
            joining_date=date(2025, 1, 1),
            base_salary=40000.0,
        )
        t_default.staff_type = "teaching"
        self.assertEqual(t_default.staff_type, "TEACHING")

        t_default.staff_type = StaffTypeEnum.NON_TEACHING
        self.assertEqual(t_default.staff_type, "NON_TEACHING")

        t_default.staff_type = " non_teaching "
        self.assertEqual(t_default.staff_type, "NON_TEACHING")

        with self.assertRaises(ValueError):
            t_default.staff_type = "CONTRACTOR"

    def test_format_full_name_handles_null_or_blank_last_name(self):
        self.assertEqual(format_full_name("Suman", None), "Suman")
        self.assertEqual(format_full_name("Suman", "   "), "Suman")
        self.assertEqual(format_full_name("Rahul ", " Sharma "), "Rahul Sharma")

    def test_teacher_response_serialization_for_teaching_and_non_login_staff(self):
        teacher_obj = SimpleNamespace(
            id="00000000-0000-0000-0000-000000000010",
            employee_code="EMP-010",
            staff_type="TEACHING",
            designation="Mathematics Teacher",
            first_name="Rahul",
            last_name="Verma",
            gender="Male",
            date_of_birth=date(1990, 5, 12),
            joining_date=date(2022, 4, 1),
            leaving_date=None,
            qualification="M.Sc.",
            profile_photo_url=None,
            id_document_url=None,
            qualification_document_url=None,
            base_salary=45000.0,
            per_day_leave_deduction=None,
            status=TeacherStatusEnum.ACTIVE,
            unpaid_salary_balance=0.0,
        )
        user_obj = SimpleNamespace(
            email="rahul@school.edu",
            phone_number="9999999999",
            is_active=True,
        )
        resp = build_teacher_response(teacher_obj, user_obj)
        self.assertIsInstance(resp, TeacherResponse)
        self.assertEqual(resp.staff_type, StaffTypeEnum.TEACHING)
        self.assertEqual(resp.designation, "Mathematics Teacher")
        self.assertEqual(resp.last_name, "Verma")
        self.assertEqual(resp.date_of_birth, date(1990, 5, 12))
        self.assertTrue(resp.is_active)

        sweeper_obj = SimpleNamespace(
            id="00000000-0000-0000-0000-000000000011",
            employee_code="EMP-011",
            staff_type="NON_TEACHING",
            designation="Sweeper",
            first_name="Suman",
            last_name=None,
            gender=None,
            date_of_birth=None,
            joining_date=date(2024, 1, 10),
            leaving_date=None,
            qualification=None,
            profile_photo_url=None,
            id_document_url=None,
            qualification_document_url=None,
            base_salary=15000.0,
            per_day_leave_deduction=None,
            status=TeacherStatusEnum.ACTIVE,
            unpaid_salary_balance=0.0,
        )
        non_login_user = SimpleNamespace(
            email="emp-011.no-login@internal.invalid",
            phone_number=None,
            is_active=False,
        )
        sweeper_resp = build_teacher_response(sweeper_obj, non_login_user)
        self.assertEqual(sweeper_resp.staff_type, StaffTypeEnum.NON_TEACHING)
        self.assertEqual(sweeper_resp.designation, "Sweeper")
        self.assertIsNone(sweeper_resp.last_name)
        self.assertIsNone(sweeper_resp.date_of_birth)
        self.assertEqual(sweeper_resp.status, TeacherStatusEnum.ACTIVE)
        self.assertFalse(sweeper_resp.is_active)

    def test_router_helpers_delegate_to_shared_teacher_serializer(self):
        from app.api.v1.admin import _teacher_response as admin_tr
        from app.api.v1.teacher import _teacher_response as teacher_tr

        sample_teacher = SimpleNamespace(
            id="00000000-0000-0000-0000-000000000012",
            employee_code="EMP-012",
            staff_type="NON_TEACHING",
            designation="Accountant",
            first_name="Raj",
            last_name=None,
            gender="Male",
            date_of_birth=None,
            joining_date=date(2023, 6, 1),
            leaving_date=None,
            qualification="B.Com",
            profile_photo_url=None,
            id_document_url=None,
            qualification_document_url=None,
            base_salary=32000.0,
            per_day_leave_deduction=None,
            status=TeacherStatusEnum.ACTIVE,
            unpaid_salary_balance=0.0,
        )
        sample_user = SimpleNamespace(
            email="raj@school.edu",
            phone_number="9888888888",
            is_active=True,
        )
        for fn in (admin_tr, teacher_tr):
            r = fn(sample_teacher, sample_user)
            self.assertEqual(r.staff_type, StaffTypeEnum.NON_TEACHING)
            self.assertEqual(r.designation, "Accountant")
            self.assertIsNone(r.last_name)
            self.assertIsNone(r.date_of_birth)


@unittest.skipUnless(TEST_DATABASE_URL, "TEST_DATABASE_URL not set; skipping PostgreSQL tests")
class Phase1PostgresIntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.engine = create_async_engine(TEST_DATABASE_URL, echo=False)
        self.session_factory = async_sessionmaker(
            bind=self.engine, class_=AsyncSession, expire_on_commit=False
        )

    async def asyncTearDown(self):
        await self.engine.dispose()

    async def test_schema_columns_constraints_and_indexes_in_postgres(self):
        async with self.session_factory() as db:
            cols = (
                await db.execute(
                    text(
                        """
                        SELECT column_name, is_nullable, column_default
                        FROM information_schema.columns
                        WHERE table_schema = 'public'
                          AND table_name = 'teachers'
                          AND column_name IN ('staff_type', 'designation', 'last_name', 'date_of_birth')
                        """
                    )
                )
            ).mappings().all()
            col_map = {r["column_name"]: r for r in cols}

            self.assertEqual(set(col_map), {"staff_type", "designation", "last_name", "date_of_birth"})
            self.assertEqual(col_map["staff_type"]["is_nullable"], "NO")
            self.assertIn("TEACHING", col_map["staff_type"]["column_default"])
            self.assertEqual(col_map["designation"]["is_nullable"], "YES")
            self.assertEqual(col_map["last_name"]["is_nullable"], "YES")
            self.assertEqual(col_map["date_of_birth"]["is_nullable"], "YES")

            chk = (
                await db.execute(
                    text(
                        """
                        SELECT conname, convalidated
                        FROM pg_constraint
                        WHERE conrelid = 'teachers'::regclass
                          AND conname = 'ck_teachers_staff_type'
                        """
                    )
                )
            ).mappings().one_or_none()
            self.assertIsNotNone(chk)
            self.assertTrue(chk["convalidated"])

            indexes = {
                row[0]
                for row in (
                    await db.execute(
                        text(
                            "SELECT indexname FROM pg_indexes WHERE schemaname='public' AND tablename='teachers'"
                        )
                    )
                ).all()
            }
            self.assertIn("ix_teachers_staff_type", indexes)
            self.assertIn("ix_teachers_designation", indexes)

    async def test_persist_teaching_non_teaching_and_non_login_employees_and_children(self):
        async with self.session_factory() as db:
            # 1. TEACHING employee (full fields)
            u_teach = User(
                email=f"priya.{secrets.token_hex(4)}@ekdant.edu",
                password_hash="!unusable-test-hash",
                is_active=True,
            )
            db.add(u_teach)
            await db.flush()
            t_teach = Teacher(
                id=str(u_teach.id),
                employee_code=f"EMP-T-{secrets.token_hex(3)}",
                staff_type=StaffTypeEnum.TEACHING,
                designation="English Teacher",
                first_name="Priya",
                last_name="Nair",
                date_of_birth=date(1988, 3, 20),
                joining_date=date(2021, 6, 1),
                base_salary=42000.00,
                status=TeacherStatusEnum.ACTIVE,
            )
            db.add(t_teach)

            # 2. NON_TEACHING active login employee (nullable last_name & date_of_birth)
            u_acc = User(
                email=f"raj.{secrets.token_hex(4)}@ekdant.edu",
                password_hash="!unusable-test-hash",
                is_active=True,
            )
            db.add(u_acc)
            await db.flush()
            t_acc = Teacher(
                id=str(u_acc.id),
                employee_code=f"EMP-NT-{secrets.token_hex(3)}",
                staff_type=StaffTypeEnum.NON_TEACHING,
                designation="Accountant",
                first_name="Raj",
                last_name=None,
                date_of_birth=None,
                joining_date=date(2023, 4, 1),
                base_salary=35000.00,
                status=TeacherStatusEnum.ACTIVE,
            )
            db.add(t_acc)

            # 3. NON_TEACHING non-login employee (.invalid email, is_active=False, Teacher status=ACTIVE)
            u_sweep = User(
                email=f"nonlogin-{secrets.token_hex(6)}@staff.internal.invalid",
                password_hash=f"!DISABLED!{secrets.token_hex(32)}",
                is_active=False,
            )
            db.add(u_sweep)
            await db.flush()
            t_sweep = Teacher(
                id=str(u_sweep.id),
                employee_code=f"EMP-SW-{secrets.token_hex(3)}",
                staff_type=StaffTypeEnum.NON_TEACHING,
                designation="Sweeper",
                first_name="Suman",
                last_name=None,
                date_of_birth=None,
                joining_date=date(2024, 2, 1),
                base_salary=14000.00,
                status=TeacherStatusEnum.ACTIVE,
            )
            db.add(t_sweep)
            await db.flush()

            # Verify child FK tables work for NON_TEACHING employees
            db.add(
                TeacherAttendanceLog(
                    teacher_id=str(t_sweep.id),
                    attendance_date=date(2026, 4, 10),
                    status="PRESENT",
                )
            )
            db.add(
                StaffLeave(
                    teacher_id=str(t_acc.id),
                    leave_type="CASUAL",
                    start_date=date(2026, 4, 15),
                    end_date=date(2026, 4, 15),
                    status="PENDING",
                    reason="Personal errand",
                )
            )
            db.add(
                TeacherSalaryLedger(
                    teacher_id=str(t_sweep.id),
                    transaction_type="CREDIT_BASE",
                    amount=14000.00,
                    transaction_date=date(2026, 4, 30),
                )
            )
            db.add(
                SalaryHistory(
                    teacher_id=str(t_sweep.id),
                    pay_period_end=date(2026, 4, 30),
                    gross_salary=14000.00,
                    total_deductions=0.00,
                    net_salary=14000.00,
                    payout_status="PROCESSED",
                )
            )
            await db.commit()

            fetched_sweep = (
                await db.execute(select(Teacher).where(Teacher.id == str(t_sweep.id)))
            ).scalar_one()
            fetched_user = (
                await db.execute(select(User).where(User.id == str(u_sweep.id)))
            ).scalar_one()
            self.assertEqual(fetched_sweep.staff_type, "NON_TEACHING")
            self.assertEqual(fetched_sweep.designation, "Sweeper")
            self.assertIsNone(fetched_sweep.last_name)
            self.assertIsNone(fetched_sweep.date_of_birth)
            self.assertEqual(fetched_sweep.status, TeacherStatusEnum.ACTIVE)
            self.assertFalse(fetched_user.is_active)
            self.assertTrue(fetched_user.email.endswith(".invalid"))

            resp = build_teacher_response(fetched_sweep, fetched_user)
            self.assertEqual(resp.staff_type, StaffTypeEnum.NON_TEACHING)
            self.assertEqual(resp.designation, "Sweeper")
            self.assertFalse(resp.is_active)

    async def test_db_check_constraint_rejects_invalid_staff_type(self):
        async with self.session_factory() as db:
            u = User(
                email=f"bad.{secrets.token_hex(4)}@ekdant.edu",
                password_hash="!unusable",
                is_active=True,
            )
            db.add(u)
            await db.flush()
            with self.assertRaises(IntegrityError):
                await db.execute(
                    text(
                        """
                        INSERT INTO teachers (id, employee_code, staff_type, first_name, joining_date, base_salary)
                        VALUES (:id, :code, 'INVALID_TYPE', 'Bad', '2025-01-01', 1000.00)
                        """
                    ),
                    {"id": str(u.id), "code": f"BAD-{secrets.token_hex(3)}"},
                )
            await db.rollback()
