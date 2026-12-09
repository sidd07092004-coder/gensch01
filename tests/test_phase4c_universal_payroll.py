"""Phase 4C PostgreSQL integration & unit tests:
Universal Decimal payroll engine, mid-month proration, LEFT/SUSPENDED rules,
calendar-date holiday/leave/attendance deductions, FIFO settlement for PAYOUT
and MANUAL_DEDUCTION, carry-forward deductions, concurrency safety, summary
filters, RBAC isolation, and Section 14 financial invariant verification.
"""
import asyncio
import json
import os
import secrets
import unittest
from datetime import date, datetime, timezone
from decimal import Decimal

from fastapi import HTTPException
from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.api.rate_limit import _limiter
from app.models import (
    AcademicSession,
    Admin,
    Role,
    SalaryHistory,
    SalaryHistorySettlement,
    SalaryLedgerSourceEnum,
    SalaryTransactionTypeEnum,
    StaffLeave,
    StaffTypeEnum,
    Teacher,
    TeacherSalaryLedger,
    TeacherStatusEnum,
    User,
    UserRole,
)
from app.models.attendance import TeacherAttendanceLog, TeacherAttendanceStateEnum
from app.models.holiday import Holiday, HolidayTargetEnum
from app.services.payroll_engine import (
    PayrollEngineService,
    _q,
    calculate_employee_monthly_compensation,
    compute_payout_status,
)
from app.services.seed_permissions import seed_permissions
from config.database import get_async_db
from config.security import hash_password
from main import app
from tests.test_phase3_attendance_leave_self_service import asgi_request

TEST_DATABASE_URL = os.environ.get("TEST_DATABASE_URL")


class Phase4CDecimalUnitTests(unittest.TestCase):
    def test_decimal_rounding_and_payout_status_helpers(self):
        self.assertEqual(_q("33333.335"), Decimal("33333.34"))
        self.assertEqual(_q("33333.334"), Decimal("33333.33"))
        self.assertEqual(_q(None), Decimal("0.00"))

        self.assertEqual(
            compute_payout_status(Decimal("0.00"), Decimal("0.00"), Decimal("0.00")),
            "PROCESSED",
        )
        self.assertEqual(
            compute_payout_status(Decimal("10000.00"), Decimal("0.00"), Decimal("0.00")),
            "PENDING",
        )
        self.assertEqual(
            compute_payout_status(Decimal("10000.00"), Decimal("2500.00"), Decimal("0.00")),
            "PARTIAL",
        )
        self.assertEqual(
            compute_payout_status(Decimal("10000.00"), Decimal("0.00"), Decimal("2500.00")),
            "PARTIAL",
        )
        self.assertEqual(
            compute_payout_status(Decimal("10000.00"), Decimal("6000.00"), Decimal("4000.00")),
            "PROCESSED",
        )

    def test_proration_and_deduction_decimal_accuracy(self):
        # 33,333.33 prorated 17/30 days = 18888.887 -> 18888.89 ROUND_HALF_UP
        t = Teacher(
            id="00000000-0000-0000-0000-000000000001",
            employee_code="UNIT-01",
            staff_type=StaffTypeEnum.TEACHING.value,
            first_name="Unit",
            joining_date=date(2026, 4, 14),
            leaving_date=None,
            base_salary=Decimal("33333.33"),
            per_day_leave_deduction=None,
            status=TeacherStatusEnum.ACTIVE,
            unpaid_salary_balance=Decimal("0.00"),
        )
        bd = calculate_employee_monthly_compensation(
            teacher=t,
            month_start=date(2026, 4, 1),
            pay_period_end=date(2026, 4, 30),
            days_in_month=30,
            holiday_dates=set(),
            approved_leaves=[],
            attendance_by_date={date(2026, 4, 20): "HALF_DAY"},
        )
        self.assertIsNotNone(bd)
        self.assertEqual(bd.eligible_days, 17)
        self.assertEqual(bd.gross_salary, Decimal("18888.89"))
        # 0.5 day * (33333.33 / 30) = 555.5555 -> 555.56
        self.assertEqual(bd.auto_deduction, Decimal("555.56"))
        self.assertEqual(bd.net_salary, Decimal("18333.33"))
        self.assertIsInstance(bd.gross_salary, Decimal)
        self.assertIsInstance(bd.auto_deduction, Decimal)
        self.assertIsInstance(bd.net_salary, Decimal)


@unittest.skipUnless(TEST_DATABASE_URL, "TEST_DATABASE_URL not set; skipping Phase 4C PG tests")
class Phase4CUniversalPayrollPostgresTests(unittest.IsolatedAsyncioTestCase):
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
            admin_user = (
                await db.execute(select(User).where(User.email == "admin@test.edu"))
            ).scalar_one()
            self.admin_user_id = str(admin_user.id)
            session = (
                await db.execute(
                    select(AcademicSession).where(AcademicSession.is_current.is_(True)).limit(1)
                )
            ).scalar_one()
            self.session_id = session.id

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

    async def _create_emp_direct(
        self,
        *,
        suf: str,
        tag: str,
        staff_type: str,
        designation: str,
        first_name: str,
        joining_date: date,
        base_salary: Decimal,
        leaving_date: date | None = None,
        per_day_leave_deduction: Decimal | None = None,
        status: TeacherStatusEnum = TeacherStatusEnum.ACTIVE,
        unpaid_salary_balance: Decimal = Decimal("0.00"),
        login_enabled: bool = True,
        role_name: str | None = None,
    ) -> dict:
        async with self.session_factory() as db:
            email = (
                f"p4c.{tag.lower()}.{suf}@ekdant.edu"
                if login_enabled
                else f"nologin.p4c.{tag.lower()}.{suf}@internal.invalid"
            )
            phone = str(9200000000 + secrets.randbelow(799999999))
            user = User(
                email=email,
                phone_number=phone,
                password_hash=hash_password("Password123!"),
                is_active=login_enabled,
            )
            db.add(user)
            await db.flush()
            uid = str(user.id)
            if login_enabled and role_name:
                db.add(UserRole(user_id=uid, role_id=self.role_id_by_name[role_name]))
            emp = Teacher(
                id=uid,
                employee_code=f"P4C-{tag}-{suf}",
                staff_type=staff_type,
                designation=designation,
                first_name=first_name,
                last_name="Test",
                joining_date=joining_date,
                leaving_date=leaving_date,
                base_salary=base_salary,
                per_day_leave_deduction=per_day_leave_deduction,
                status=status,
                unpaid_salary_balance=unpaid_salary_balance,
            )
            db.add(emp)
            await db.commit()
            return {"id": uid, "email": email, "employee_code": emp.employee_code}

    async def test_eligibility_proration_mid_month_leaving_and_suspended(self):
        suf = secrets.token_hex(4)
        # 2028-01 has 31 days; use isolated future year/month so no other test touches it.
        yr, mo = 2028, 1

        teach = await self._create_emp_direct(
            suf=suf,
            tag="TCH",
            staff_type="TEACHING",
            designation="Math Teacher",
            first_name="Asha",
            joining_date=date(2027, 1, 1),
            base_salary=Decimal("31000.00"),
            role_name="TEACHER",
        )
        non_login_swp = await self._create_emp_direct(
            suf=suf,
            tag="SWP",
            staff_type="NON_TEACHING",
            designation="Sweeper",
            first_name="Bhola",
            joining_date=date(2027, 1, 1),
            base_salary=Decimal("15500.00"),
            login_enabled=False,
        )
        mid_joiner = await self._create_emp_direct(
            suf=suf,
            tag="JOIN",
            staff_type="NON_TEACHING",
            designation="Accountant",
            first_name="Charu",
            joining_date=date(2028, 1, 16),  # 16..31 = 16 days
            base_salary=Decimal("31000.00"),
            role_name="ACCOUNTANT",
        )
        future_joiner = await self._create_emp_direct(
            suf=suf,
            tag="FUT",
            staff_type="TEACHING",
            designation="Teacher",
            first_name="Dinesh",
            joining_date=date(2028, 2, 1),
            base_salary=Decimal("31000.00"),
            role_name="TEACHER",
        )
        mid_left = await self._create_emp_direct(
            suf=suf,
            tag="LEFTMID",
            staff_type="NON_TEACHING",
            designation="Librarian",
            first_name="Esha",
            joining_date=date(2027, 6, 1),
            leaving_date=date(2028, 1, 15),  # 1..15 = 15 days
            base_salary=Decimal("31000.00"),
            status=TeacherStatusEnum.LEFT,
            login_enabled=False,
        )
        prior_left = await self._create_emp_direct(
            suf=suf,
            tag="LEFTOLD",
            staff_type="TEACHING",
            designation="Teacher",
            first_name="Farhan",
            joining_date=date(2027, 1, 1),
            leaving_date=date(2027, 12, 20),
            base_salary=Decimal("31000.00"),
            status=TeacherStatusEnum.LEFT,
            login_enabled=False,
        )
        suspended = await self._create_emp_direct(
            suf=suf,
            tag="SUSP",
            staff_type="NON_TEACHING",
            designation="Guard",
            first_name="Gopal",
            joining_date=date(2027, 1, 1),
            base_salary=Decimal("18000.00"),
            status=TeacherStatusEnum.SUSPENDED,
            unpaid_salary_balance=Decimal("4500.00"),
            login_enabled=False,
        )

        # Even ABSENT logged AFTER mid_left's leaving_date (2028-01-20) must NOT deduct!
        async with self.session_factory() as db:
            db.add(
                TeacherAttendanceLog(
                    teacher_id=mid_left["id"],
                    attendance_date=date(2028, 1, 20),
                    status=TeacherAttendanceStateEnum.ABSENT.value,
                )
            )
            await db.commit()

        c_run, r_run = await asgi_request(
            "POST",
            "/admin/payroll/run",
            json_body={"year": yr, "month": mo},
            token=self.admin_token,
        )
        self.assertEqual(c_run, 200, r_run)
        self.assertEqual(r_run["pay_period_end"], "2028-01-31")

        # Repeated run must be completely idempotent
        c_rep, r_rep = await asgi_request(
            "POST",
            "/admin/payroll/run",
            json_body={"year": yr, "month": mo},
            token=self.admin_token,
        )
        self.assertEqual(c_rep, 200, r_rep)
        self.assertEqual(r_rep["processed_records_count"], 0)

        # Verify created history & ledger via API + DB invariants
        for emp, expected_gross in [
            (teach, Decimal("31000.00")),
            (non_login_swp, Decimal("15500.00")),
            (mid_joiner, Decimal("16000.00")),  # 16/31 * 31000
            (mid_left, Decimal("15000.00")),    # 15/31 * 31000 (Jan 20 ABSENT ignored!)
        ]:
            c_h, hist = await asgi_request(
                "GET", f"/admin/payroll/history/{emp['id']}", token=self.admin_token
            )
            self.assertEqual(c_h, 200, hist)
            self.assertEqual(len(hist), 1, f"Expected 1 history row for {emp['employee_code']}: {hist}")
            self.assertEqual(Decimal(str(hist[0]["gross_salary"])), expected_gross)
            self.assertEqual(Decimal(str(hist[0]["net_salary"])), expected_gross)
            self.assertEqual(hist[0]["payout_status"], "PENDING")

            c_l, ledg = await asgi_request(
                "GET", f"/admin/payroll/ledger/{emp['id']}", token=self.admin_token
            )
            self.assertEqual(c_l, 200, ledg)
            self.assertEqual(len(ledg), 1)
            self.assertEqual(ledg[0]["source"], "AUTO_PAYROLL")
            self.assertEqual(ledg[0]["salary_history_id"], hist[0]["id"])
            self.assertEqual(Decimal(str(ledg[0]["amount"])), expected_gross)

            async with self.session_factory() as db:
                await PayrollEngineService.verify_employee_financial_invariants(db, emp["id"])

        # Excluded employees (future_joiner, prior_left, suspended) have 0 Jan 2028 history
        for excluded_id in (future_joiner["id"], prior_left["id"], suspended["id"]):
            c_ex, hist_ex = await asgi_request(
                "GET", f"/admin/payroll/history/{excluded_id}", token=self.admin_token
            )
            self.assertEqual(c_ex, 200)
            self.assertEqual(hist_ex, [])

    async def test_attendance_holidays_leaves_deduction_rules_and_cap(self):
        suf = secrets.token_hex(4)
        # 2028-02 has 29 days (leap year) -> also checks actual calendar days in leap Feb!
        yr, mo = 2028, 2

        teach_custom = await self._create_emp_direct(
            suf=suf,
            tag="TCUST",
            staff_type="TEACHING",
            designation="Senior Teacher",
            first_name="Harish",
            joining_date=date(2027, 1, 1),
            base_salary=Decimal("29000.00"),
            per_day_leave_deduction=Decimal("1200.00"),
            role_name="TEACHER",
        )
        nt_default = await self._create_emp_direct(
            suf=suf,
            tag="NTDEF",
            staff_type="NON_TEACHING",
            designation="Clerk",
            first_name="Indu",
            joining_date=date(2027, 1, 1),
            base_salary=Decimal("29000.00"),  # default rate = 29000/29 = 1000/day
            per_day_leave_deduction=None,
            login_enabled=False,
        )
        capped_emp = await self._create_emp_direct(
            suf=suf,
            tag="CAP",
            staff_type="NON_TEACHING",
            designation="Helper",
            first_name="Jaya",
            joining_date=date(2028, 2, 26),  # 4 days: 26,27,28,29 -> 4/29 * 14500 = 2000.00
            base_salary=Decimal("14500.00"),
            per_day_leave_deduction=Decimal("1500.00"),  # 3 absents = 4500 > 2000 -> cap!
            login_enabled=False,
        )

        reviewed_at_ts = datetime(2028, 2, 1, 9, 0, tzinfo=timezone.utc)
        cancelled_at_ts = datetime(2028, 2, 1, 10, 0, tzinfo=timezone.utc)
        tracked_leave_ids: list[int] = []

        async with self.session_factory() as db:
            db.add_all([
                Holiday(academic_session_id=self.session_id, title=f"P4C All {suf}", start_date=date(2028, 2, 2), end_date=date(2028, 2, 2), applicable_to=HolidayTargetEnum.ALL.value),
                Holiday(academic_session_id=self.session_id, title=f"P4C Tch {suf}", start_date=date(2028, 2, 3), end_date=date(2028, 2, 3), applicable_to=HolidayTargetEnum.TEACHER.value),
                Holiday(academic_session_id=self.session_id, title=f"P4C Stu {suf}", start_date=date(2028, 2, 4), end_date=date(2028, 2, 4), applicable_to=HolidayTargetEnum.STUDENT.value),
            ])

            leaves = [
                # teach_custom leaves:
                # Feb 2 (ALL holiday) + APPROVED UNPAID -> 0 deduction (holiday wins)
                StaffLeave(teacher_id=teach_custom["id"], leave_type="UNPAID", start_date=date(2028, 2, 2), end_date=date(2028, 2, 2), status="APPROVED", is_paid=False, reviewed_by_user_id=self.admin_user_id, reviewed_at=reviewed_at_ts),
                # Feb 5 APPROVED PAID CASUAL + ABSENT -> 0 deduction (paid leave overrides ABSENT)
                StaffLeave(teacher_id=teach_custom["id"], leave_type="CASUAL", start_date=date(2028, 2, 5), end_date=date(2028, 2, 5), status="APPROVED", is_paid=True, reviewed_by_user_id=self.admin_user_id, reviewed_at=reviewed_at_ts),
                # Feb 6 APPROVED UNPAID + ABSENT -> SINGLE 1.0 deduction
                StaffLeave(teacher_id=teach_custom["id"], leave_type="UNPAID", start_date=date(2028, 2, 6), end_date=date(2028, 2, 6), status="APPROVED", is_paid=False, reviewed_by_user_id=self.admin_user_id, reviewed_at=reviewed_at_ts),
                # Feb 7 APPROVED CASUAL overridden by admin to is_paid=False -> 1.0 deduction
                StaffLeave(teacher_id=teach_custom["id"], leave_type="CASUAL", start_date=date(2028, 2, 7), end_date=date(2028, 2, 7), status="APPROVED", is_paid=False, reviewed_by_user_id=self.admin_user_id, reviewed_at=reviewed_at_ts),
                # Feb 8, 9, 10 PENDING / REJECTED / CANCELLED UNPAID -> 0 deduction
                StaffLeave(teacher_id=teach_custom["id"], leave_type="UNPAID", start_date=date(2028, 2, 8), end_date=date(2028, 2, 8), status="PENDING", is_paid=False),
                StaffLeave(teacher_id=teach_custom["id"], leave_type="UNPAID", start_date=date(2028, 2, 9), end_date=date(2028, 2, 9), status="REJECTED", is_paid=False, reviewed_by_user_id=self.admin_user_id, reviewed_at=reviewed_at_ts),
                StaffLeave(teacher_id=teach_custom["id"], leave_type="UNPAID", start_date=date(2028, 2, 10), end_date=date(2028, 2, 10), status="CANCELLED", is_paid=False, cancelled_by_user_id=teach_custom["id"], cancelled_at=cancelled_at_ts),
            ]
            db.add_all(leaves)

            # teach_custom attendance:
            # Feb 3 (TEACHER holiday): ABSENT -> 0 (holiday wins for TEACHING)
            # Feb 4 (STUDENT holiday): ABSENT -> 1.0 (not staff holiday)
            # Feb 5 (PAID leave): ABSENT -> 0
            # Feb 6 (UNPAID leave): ABSENT -> still single 1.0 total for Feb 6
            # Feb 11: HALF_DAY -> 0.5
            # Feb 12, 13, 14: PRESENT, LATE, EXCUSED -> 0
            db.add_all([
                TeacherAttendanceLog(teacher_id=teach_custom["id"], attendance_date=date(2028, 2, 3), status="ABSENT"),
                TeacherAttendanceLog(teacher_id=teach_custom["id"], attendance_date=date(2028, 2, 4), status="ABSENT"),
                TeacherAttendanceLog(teacher_id=teach_custom["id"], attendance_date=date(2028, 2, 5), status="ABSENT"),
                TeacherAttendanceLog(teacher_id=teach_custom["id"], attendance_date=date(2028, 2, 6), status="ABSENT"),
                TeacherAttendanceLog(teacher_id=teach_custom["id"], attendance_date=date(2028, 2, 11), status="HALF_DAY"),
                TeacherAttendanceLog(teacher_id=teach_custom["id"], attendance_date=date(2028, 2, 12), status="PRESENT"),
                TeacherAttendanceLog(teacher_id=teach_custom["id"], attendance_date=date(2028, 2, 13), status="LATE"),
                TeacherAttendanceLog(teacher_id=teach_custom["id"], attendance_date=date(2028, 2, 14), status="EXCUSED"),
                # nt_default: Feb 3 (TEACHER-only holiday -> NOT exempt for NON_TEACHING -> 1.0!), Feb 11 HALF_DAY -> 0.5
                TeacherAttendanceLog(teacher_id=nt_default["id"], attendance_date=date(2028, 2, 3), status="ABSENT"),
                TeacherAttendanceLog(teacher_id=nt_default["id"], attendance_date=date(2028, 2, 11), status="HALF_DAY"),
                # capped_emp: 3 ABSENT days (Feb 26, 27, 28) * 1500 = 4500 > gross 2000 -> capped at 2000
                TeacherAttendanceLog(teacher_id=capped_emp["id"], attendance_date=date(2028, 2, 26), status="ABSENT"),
                TeacherAttendanceLog(teacher_id=capped_emp["id"], attendance_date=date(2028, 2, 27), status="ABSENT"),
                TeacherAttendanceLog(teacher_id=capped_emp["id"], attendance_date=date(2028, 2, 28), status="ABSENT"),
            ])
            await db.commit()
            tracked_leave_ids = [lv.id for lv in leaves]

        c_run, r_run = await asgi_request(
            "POST",
            "/admin/payroll/run",
            json_body={"year": yr, "month": mo},
            token=self.admin_token,
        )
        self.assertEqual(c_run, 200, r_run)

        async with self.session_factory() as db:
            # 1. teach_custom: Feb 4 (1.0) + Feb 6 (1.0) + Feb 7 (1.0) + Feb 11 (0.5) = 3.5 days * 1200 = 4200.00
            h_tc = (
                await db.execute(
                    select(SalaryHistory).where(
                        SalaryHistory.teacher_id == teach_custom["id"],
                        SalaryHistory.pay_period_end == date(2028, 2, 29),
                    )
                )
            ).scalar_one()
            self.assertEqual(h_tc.gross_salary, Decimal("29000.00"))
            self.assertEqual(h_tc.total_deductions, Decimal("4200.00"))
            self.assertEqual(h_tc.net_salary, Decimal("24800.00"))
            self.assertEqual(h_tc.payout_status, "PENDING")

            # Verify Phase 4B leave audit fields untouched
            for lid in tracked_leave_ids:
                lv = await db.get(StaffLeave, lid)
                if lv.status in ("APPROVED", "REJECTED"):
                    self.assertEqual(str(lv.reviewed_by_user_id), self.admin_user_id)
                    self.assertEqual(lv.reviewed_at, reviewed_at_ts)
                elif lv.status == "CANCELLED":
                    self.assertEqual(str(lv.cancelled_by_user_id), teach_custom["id"])
                    self.assertEqual(lv.cancelled_at, cancelled_at_ts)

            # 2. nt_default: 1.5 days * (29000 / 29 = 1000) = 1500.00
            h_nt = (
                await db.execute(
                    select(SalaryHistory).where(
                        SalaryHistory.teacher_id == nt_default["id"],
                        SalaryHistory.pay_period_end == date(2028, 2, 29),
                    )
                )
            ).scalar_one()
            self.assertEqual(h_nt.total_deductions, Decimal("1500.00"))
            self.assertEqual(h_nt.net_salary, Decimal("27500.00"))

            # 3. capped_emp: gross 2000.00, deduction capped at 2000.00, net 0.00 -> status PROCESSED
            h_cap = (
                await db.execute(
                    select(SalaryHistory).where(
                        SalaryHistory.teacher_id == capped_emp["id"],
                        SalaryHistory.pay_period_end == date(2028, 2, 29),
                    )
                )
            ).scalar_one()
            self.assertEqual(h_cap.gross_salary, Decimal("2000.00"))
            self.assertEqual(h_cap.total_deductions, Decimal("2000.00"))
            self.assertEqual(h_cap.net_salary, Decimal("0.00"))
            self.assertEqual(h_cap.payout_status, "PROCESSED")

            for emp_id in (teach_custom["id"], nt_default["id"], capped_emp["id"]):
                await PayrollEngineService.verify_employee_financial_invariants(db, emp_id)

    async def test_manual_adjustments_fifo_and_carry_forward(self):
        suf = secrets.token_hex(4)
        # Part A: employee with 2 existing unpaid periods gets BONUS, CREDIT_BASE, and FIFO DEDUCTION
        emp_existing = await self._create_emp_direct(
            suf=suf,
            tag="MADJ",
            staff_type="TEACHING",
            designation="Teacher",
            first_name="Kamal",
            joining_date=date(2027, 1, 1),
            base_salary=Decimal("10000.00"),
            role_name="TEACHER",
        )
        # Seed 2 unpaid SalaryHistory periods via PayrollEngineService runs (2028-03 & 2028-04)
        c_m1, _ = await asgi_request("POST", "/admin/payroll/run", json_body={"year": 2028, "month": 3}, token=self.admin_token)
        c_m2, _ = await asgi_request("POST", "/admin/payroll/run", json_body={"year": 2028, "month": 4}, token=self.admin_token)
        self.assertEqual((c_m1, c_m2), (200, 200))

        # Adjustment rejects PAYOUT -> 400
        c_bad, _ = await asgi_request(
            "POST",
            "/admin/payroll/adjustment",
            json_body={
                "teacher_id": emp_existing["id"],
                "transaction_type": "PAYOUT",
                "amount": 500,
                "transaction_date": "2028-05-01",
            },
            token=self.admin_token,
        )
        self.assertEqual(c_bad, 400)

        # Manual BONUS (+2000) & CREDIT_BASE (+1000)
        c_b, r_b = await asgi_request(
            "POST",
            "/admin/payroll/adjustment",
            json_body={
                "teacher_id": emp_existing["id"],
                "transaction_type": "BONUS",
                "amount": 2000.0,
                "transaction_date": "2028-05-01",
                "description": "Exam duty bonus",
            },
            token=self.admin_token,
        )
        self.assertEqual(c_b, 201, r_b)
        self.assertEqual(r_b["source"], "MANUAL")

        c_cb, _ = await asgi_request(
            "POST",
            "/admin/payroll/adjustment",
            json_body={
                "teacher_id": emp_existing["id"],
                "transaction_type": "CREDIT_BASE",
                "amount": 1000.0,
                "transaction_date": "2028-05-02",
                "description": "Arrear base adjustment",
            },
            token=self.admin_token,
        )
        self.assertEqual(c_cb, 201)

        # Manual DEDUCTION 15000 FIFO across 2028-03 (10000) and 2028-04 (5000)
        c_ded, r_ded = await asgi_request(
            "POST",
            "/admin/payroll/adjustment",
            json_body={
                "teacher_id": emp_existing["id"],
                "transaction_type": "DEDUCTION",
                "amount": 15000.0,
                "transaction_date": "2028-05-03",
                "description": "Advance recovery",
            },
            token=self.admin_token,
        )
        self.assertEqual(c_ded, 201, r_ded)
        self.assertEqual(r_ded["amount"], -15000.0)

        async with self.session_factory() as db:
            emp_row = await db.get(Teacher, emp_existing["id"])
            # Balance = 10000 + 10000 + 2000 + 1000 - 15000 = 8000.00
            self.assertEqual(emp_row.unpaid_salary_balance, Decimal("8000.00"))
            hs = (
                await db.execute(
                    select(SalaryHistory)
                    .where(SalaryHistory.teacher_id == emp_existing["id"])
                    .order_by(SalaryHistory.pay_period_end.asc())
                )
            ).scalars().all()
            self.assertEqual(hs[0].adjusted_amount, Decimal("10000.00"))
            self.assertEqual(hs[0].payout_status, "PROCESSED")
            self.assertEqual(hs[1].adjusted_amount, Decimal("5000.00"))
            self.assertEqual(hs[1].payout_status, "PARTIAL")
            await PayrollEngineService.verify_employee_financial_invariants(db, emp_existing["id"])

        # Part B: pre-payroll manual DEDUCTION creates negative balance & carries forward across 2 future months
        emp_cf = await self._create_emp_direct(
            suf=suf,
            tag="CARRY",
            staff_type="NON_TEACHING",
            designation="Sweeper",
            first_name="Lata",
            joining_date=date(2028, 5, 1),  # Eligible starting May 2028!
            base_salary=Decimal("15000.00"),
            login_enabled=False,
        )
        c_pre, _ = await asgi_request(
            "POST",
            "/admin/payroll/adjustment",
            json_body={
                "teacher_id": emp_cf["id"],
                "transaction_type": "DEDUCTION",
                "amount": 25000.0,
                "transaction_date": "2028-05-05",
                "description": "Large pre-payroll advance",
            },
            token=self.admin_token,
        )
        self.assertEqual(c_pre, 201)

        async with self.session_factory() as db:
            row_cf = await db.get(Teacher, emp_cf["id"])
            self.assertEqual(row_cf.unpaid_salary_balance, Decimal("-25000.00"))
            inv0 = await PayrollEngineService.verify_employee_financial_invariants(db, emp_cf["id"])
            self.assertEqual(inv0["unallocated_ledger"][0]["unallocated_amount"], "25000.00")

        # Run 2028-05 payroll (+15000) -> balance becomes -10000 (never double-subtracted!)
        c_may, _ = await asgi_request("POST", "/admin/payroll/run", json_body={"year": 2028, "month": 5}, token=self.admin_token)
        self.assertEqual(c_may, 200)
        async with self.session_factory() as db:
            row_cf = await db.get(Teacher, emp_cf["id"])
            self.assertEqual(row_cf.unpaid_salary_balance, Decimal("-10000.00"))
            inv1 = await PayrollEngineService.verify_employee_financial_invariants(db, emp_cf["id"])
            self.assertEqual(inv1["periods"][0]["payout_status"], "PROCESSED")
            self.assertEqual(inv1["unallocated_ledger"][0]["unallocated_amount"], "10000.00")

        # Run 2028-06 payroll (+15000) -> balance becomes +5000, remaining 10000 allocates onto June!
        c_jun, _ = await asgi_request("POST", "/admin/payroll/run", json_body={"year": 2028, "month": 6}, token=self.admin_token)
        self.assertEqual(c_jun, 200)
        async with self.session_factory() as db:
            row_cf = await db.get(Teacher, emp_cf["id"])
            self.assertEqual(row_cf.unpaid_salary_balance, Decimal("5000.00"))
            inv2 = await PayrollEngineService.verify_employee_financial_invariants(db, emp_cf["id"])
            self.assertEqual(inv2["unallocated_ledger"], [])
            h_jun = (
                await db.execute(
                    select(SalaryHistory).where(
                        SalaryHistory.teacher_id == emp_cf["id"],
                        SalaryHistory.pay_period_end == date(2028, 6, 30),
                    )
                )
            ).scalar_one()
            self.assertEqual(h_jun.adjusted_amount, Decimal("10000.00"))
            self.assertEqual(h_jun.payout_status, "PARTIAL")

    async def test_payouts_fifo_left_suspended_and_cross_employee_guard(self):
        suf = secrets.token_hex(4)
        # Emp with opening balance (3000) + BONUS (2000) + July (10000) + Aug (10000) = 25000
        emp_pay = await self._create_emp_direct(
            suf=suf,
            tag="PAY",
            staff_type="TEACHING",
            designation="Teacher",
            first_name="Manish",
            joining_date=date(2028, 7, 1),
            base_salary=Decimal("10000.00"),
            unpaid_salary_balance=Decimal("3000.00"),
            role_name="TEACHER",
        )
        other_emp = await self._create_emp_direct(
            suf=suf,
            tag="OTH",
            staff_type="NON_TEACHING",
            designation="Sweeper",
            first_name="Nitin",
            joining_date=date(2028, 7, 1),
            base_salary=Decimal("10000.00"),
            login_enabled=False,
        )
        left_due_emp = await self._create_emp_direct(
            suf=suf,
            tag="LFTDUE",
            staff_type="NON_TEACHING",
            designation="Accountant",
            first_name="Om",
            joining_date=date(2028, 1, 1),
            leaving_date=date(2028, 6, 15),
            status=TeacherStatusEnum.LEFT,
            base_salary=Decimal("20000.00"),
            unpaid_salary_balance=Decimal("7500.00"),
            login_enabled=False,
        )
        susp_due_emp = await self._create_emp_direct(
            suf=suf,
            tag="SUSPDUE",
            staff_type="TEACHING",
            designation="Teacher",
            first_name="Priya",
            joining_date=date(2028, 1, 1),
            status=TeacherStatusEnum.SUSPENDED,
            base_salary=Decimal("20000.00"),
            unpaid_salary_balance=Decimal("6000.00"),
            login_enabled=False,
        )

        self.assertEqual((await asgi_request("POST", "/admin/payroll/run", json_body={"year": 2028, "month": 7}, token=self.admin_token))[0], 200)
        self.assertEqual((await asgi_request("POST", "/admin/payroll/run", json_body={"year": 2028, "month": 8}, token=self.admin_token))[0], 200)
        self.assertEqual(
            (
                await asgi_request(
                    "POST",
                    "/admin/payroll/adjustment",
                    json_body={
                        "teacher_id": emp_pay["id"],
                        "transaction_type": "BONUS",
                        "amount": 2000.0,
                        "transaction_date": "2028-09-01",
                    },
                    token=self.admin_token,
                )
            )[0],
            201,
        )

        # Validation: invalid UUID -> 422; zero / negative payout -> 422; over-payout -> 400
        self.assertEqual(
            (await asgi_request("POST", "/admin/payroll/payout", json_body={"teacher_id": "bad-uuid", "amount": 100, "transaction_date": "2028-09-02"}, token=self.admin_token))[0],
            422,
        )
        for bad_amt in (0, -50):
            self.assertEqual(
                (await asgi_request("POST", "/admin/payroll/payout", json_body={"teacher_id": emp_pay["id"], "amount": bad_amt, "transaction_date": "2028-09-02"}, token=self.admin_token))[0],
                422,
            )
        self.assertEqual(
            (await asgi_request("POST", "/admin/payroll/payout", json_body={"teacher_id": emp_pay["id"], "amount": 26000.0, "transaction_date": "2028-09-02"}, token=self.admin_token))[0],
            400,
        )

        # Payout 1: 4000 -> July PARTIAL (4000)
        c_p1, r_p1 = await asgi_request(
            "POST",
            "/admin/payroll/payout",
            json_body={"teacher_id": emp_pay["id"], "amount": 4000.0, "transaction_date": "2028-09-02", "description": "Tranche 1"},
            token=self.admin_token,
        )
        self.assertEqual(c_p1, 201, r_p1)
        self.assertEqual(r_p1["source"], "PAYOUT")
        self.assertEqual(r_p1["amount"], -4000.0)

        # Attempt to manually force July PARTIAL to PROCESSED -> 400 invariant guard
        async with self.session_factory() as db:
            july_h = (
                await db.execute(
                    select(SalaryHistory).where(
                        SalaryHistory.teacher_id == emp_pay["id"],
                        SalaryHistory.pay_period_end == date(2028, 7, 31),
                    )
                )
            ).scalar_one()
            july_id = july_h.id
            self.assertEqual(july_h.payout_status, "PARTIAL")
            first_paid_at = july_h.paid_at

        c_ov, _ = await asgi_request(
            "PUT",
            f"/admin/payroll/history/{july_id}",
            json_body={"payout_status": "PROCESSED"},
            token=self.admin_token,
        )
        self.assertEqual(c_ov, 400)

        # Payout 2: 14000 -> finishes July (+6000 => 10000 PROCESSED, 2 payouts on one period!) + Aug (8000 PARTIAL)
        c_p2, _ = await asgi_request(
            "POST",
            "/admin/payroll/payout",
            json_body={"teacher_id": emp_pay["id"], "amount": 14000.0, "transaction_date": "2028-09-05", "description": "Tranche 2"},
            token=self.admin_token,
        )
        self.assertEqual(c_p2, 201)

        # Payout 3: remaining 7000 -> finishes Aug (+2000 PROCESSED) + settles 5000 of opening/bonus without fabricating SalaryHistory
        c_p3, _ = await asgi_request(
            "POST",
            "/admin/payroll/payout",
            json_body={"teacher_id": emp_pay["id"], "amount": 7000.0, "transaction_date": "2028-09-10", "description": "Final clearing"},
            token=self.admin_token,
        )
        self.assertEqual(c_p3, 201)

        async with self.session_factory() as db:
            inv = await PayrollEngineService.verify_employee_financial_invariants(
                db, emp_pay["id"], opening_balance=Decimal("3000.00")
            )
            self.assertEqual(inv["actual_balance"], "0.00")
            self.assertEqual(len(inv["periods"]), 2)
            self.assertEqual(inv["unallocated_ledger"][0]["unallocated_amount"], "5000.00")
            july_after = await db.get(SalaryHistory, july_id)
            self.assertGreaterEqual(july_after.paid_at, first_paid_at)

        # Payout for LEFT & SUSPENDED opening dues without SalaryHistory rows
        for target_emp, amt in [(left_due_emp, 7500.0), (susp_due_emp, 6000.0)]:
            c_lp, _ = await asgi_request(
                "POST",
                "/admin/payroll/payout",
                json_body={"teacher_id": target_emp["id"], "amount": amt, "transaction_date": "2028-09-11"},
                token=self.admin_token,
            )
            self.assertEqual(c_lp, 201)
            c_ll, ledg_l = await asgi_request(
                "GET", f"/admin/payroll/ledger/{target_emp['id']}", token=self.admin_token
            )
            self.assertEqual(c_ll, 200)
            self.assertEqual(len(ledg_l), 1)
            async with self.session_factory() as db:
                t_row = await db.get(Teacher, target_emp["id"])
                self.assertEqual(t_row.unpaid_salary_balance, Decimal("0.00"))

        # Cross-employee settlement reference rejection (service guard + DB FK constraint)
        async with self.session_factory() as db:
            other_ledger = TeacherSalaryLedger(
                teacher_id=other_emp["id"],
                transaction_type="PAYOUT",
                amount=Decimal("-100.00"),
                transaction_date=date(2028, 9, 12),
                source="PAYOUT",
            )
            db.add(other_ledger)
            await db.flush()
            july_row = await db.get(SalaryHistory, july_id)
            other_ledger_id = other_ledger.id

            with self.assertRaises(HTTPException) as ctx:
                PayrollEngineService.create_settlement_allocation(
                    teacher_id=emp_pay["id"],
                    salary_history=july_row,
                    ledger_entry=other_ledger,
                    settlement_type="PAYOUT",
                    amount=Decimal("100.00"),
                )
            self.assertEqual(ctx.exception.status_code, 400)
            await db.commit()

            with self.assertRaises(IntegrityError):
                await db.execute(
                    text(
                        """
                        INSERT INTO salary_history_settlements
                            (teacher_id, salary_history_id, ledger_entry_id, settlement_type, amount)
                        VALUES (:tid, :hid, :lid, 'PAYOUT', 100.00)
                        """
                    ),
                    {"tid": emp_pay["id"], "hid": july_id, "lid": other_ledger_id},
                )
            await db.rollback()

    async def test_concurrent_payroll_run_payouts_and_adjustments(self):
        suf = secrets.token_hex(4)
        emp = await self._create_emp_direct(
            suf=suf,
            tag="CONC",
            staff_type="NON_TEACHING",
            designation="Librarian",
            first_name="Ritu",
            joining_date=date(2028, 10, 1),
            base_salary=Decimal("10000.00"),
            login_enabled=False,
        )

        # 1. Concurrent payroll run (4 parallel POSTs for 2028-10)
        run_results = await asyncio.gather(
            *[
                asgi_request(
                    "POST",
                    "/admin/payroll/run",
                    json_body={"year": 2028, "month": 10},
                    token=self.admin_token,
                )
                for _ in range(4)
            ]
        )
        self.assertTrue(all(code == 200 for code, _ in run_results), run_results)

        async with self.session_factory() as db:
            cnt = (
                await db.execute(
                    select(func.count(SalaryHistory.id)).where(
                        SalaryHistory.teacher_id == emp["id"],
                        SalaryHistory.pay_period_end == date(2028, 10, 31),
                    )
                )
            ).scalar_one()
            self.assertEqual(cnt, 1)

        # 2. Concurrent payouts: two simultaneous 6000 payouts on 10000 balance -> 1 succeeds, 1 fails 400
        payout_results = await asyncio.gather(
            asgi_request(
                "POST",
                "/admin/payroll/payout",
                json_body={"teacher_id": emp["id"], "amount": 6000.0, "transaction_date": "2028-11-01"},
                token=self.admin_token,
            ),
            asgi_request(
                "POST",
                "/admin/payroll/payout",
                json_body={"teacher_id": emp["id"], "amount": 6000.0, "transaction_date": "2028-11-01"},
                token=self.admin_token,
            ),
        )
        codes = sorted(c for c, _ in payout_results)
        self.assertEqual(codes, [201, 400], payout_results)

        # 3. Concurrent manual adjustments (+1000, +500, -300, -200 => net +1000)
        adj_results = await asyncio.gather(
            asgi_request("POST", "/admin/payroll/adjustment", json_body={"teacher_id": emp["id"], "transaction_type": "BONUS", "amount": 1000.0, "transaction_date": "2028-11-02"}, token=self.admin_token),
            asgi_request("POST", "/admin/payroll/adjustment", json_body={"teacher_id": emp["id"], "transaction_type": "CREDIT_BASE", "amount": 500.0, "transaction_date": "2028-11-02"}, token=self.admin_token),
            asgi_request("POST", "/admin/payroll/adjustment", json_body={"teacher_id": emp["id"], "transaction_type": "DEDUCTION", "amount": 300.0, "transaction_date": "2028-11-02"}, token=self.admin_token),
            asgi_request("POST", "/admin/payroll/adjustment", json_body={"teacher_id": emp["id"], "transaction_type": "DEDUCTION", "amount": 200.0, "transaction_date": "2028-11-02"}, token=self.admin_token),
        )
        self.assertTrue(all(c == 201 for c, _ in adj_results), adj_results)

        async with self.session_factory() as db:
            t = await db.get(Teacher, emp["id"])
            # 10000 - 6000 + 1000 + 500 - 300 - 200 = 5000.00
            self.assertEqual(t.unpaid_salary_balance, Decimal("5000.00"))
            await PayrollEngineService.verify_employee_financial_invariants(db, emp["id"])

    async def test_summary_filters_rbac_and_legacy_preservation(self):
        suf = secrets.token_hex(4)
        teach = await self._create_emp_direct(
            suf=suf,
            tag="RBAC_T",
            staff_type="TEACHING",
            designation="Teacher",
            first_name="Suresh",
            joining_date=date(2025, 1, 1),
            base_salary=Decimal("30000.00"),
            role_name="TEACHER",
        )
        swp_nl = await self._create_emp_direct(
            suf=suf,
            tag="RBAC_S",
            staff_type="NON_TEACHING",
            designation="Sweeper",
            first_name="Tanu",
            joining_date=date(2025, 1, 1),
            base_salary=Decimal("12000.00"),
            login_enabled=False,
        )
        lib = await self._create_emp_direct(
            suf=suf,
            tag="RBAC_L",
            staff_type="NON_TEACHING",
            designation="Librarian",
            first_name="Uday",
            joining_date=date(2025, 1, 1),
            base_salary=Decimal("22000.00"),
            role_name="LIBRARIAN",
        )
        swp_login = await self._create_emp_direct(
            suf=suf,
            tag="RBAC_SL",
            staff_type="NON_TEACHING",
            designation="Sweeper",
            first_name="Vikas",
            joining_date=date(2025, 1, 1),
            base_salary=Decimal("12000.00"),
            role_name="SWEEPER",
        )

        # Seed LEGACY ledger & historical PROCESSED salary_history; verify untouched after payroll run
        async with self.session_factory() as db:
            db.add(
                SalaryHistory(
                    teacher_id=teach["id"],
                    pay_period_end=date(2025, 12, 31),
                    gross_salary=Decimal("30000.00"),
                    total_deductions=Decimal("0.00"),
                    net_salary=Decimal("30000.00"),
                    payout_status="PROCESSED",
                )
            )
            db.add(
                TeacherSalaryLedger(
                    teacher_id=teach["id"],
                    transaction_type="CREDIT_BASE",
                    amount=Decimal("30000.00"),
                    transaction_date=date(2025, 12, 31),
                    source=SalaryLedgerSourceEnum.LEGACY.value,
                    description="Legacy Dec 2025 credit",
                )
            )
            teach_row = await db.get(Teacher, teach["id"])
            teach_row.unpaid_salary_balance = Decimal("30000.00")

            p_user = User(email=f"p4c.p.{suf}@ekdant.edu", phone_number=f"96{secrets.randbelow(90000000)+10000000}", password_hash=hash_password("Password123!"), is_active=True)
            s_user = User(email=f"p4c.s.{suf}@ekdant.edu", phone_number=f"95{secrets.randbelow(90000000)+10000000}", password_hash=hash_password("Password123!"), is_active=True)
            db.add_all([p_user, s_user])
            await db.flush()
            db.add_all([
                UserRole(user_id=str(p_user.id), role_id=self.role_id_by_name["PARENT"]),
                UserRole(user_id=str(s_user.id), role_id=self.role_id_by_name["STUDENT"]),
            ])
            await db.commit()

        self.assertEqual((await asgi_request("POST", "/admin/payroll/run", json_body={"year": 2028, "month": 11}, token=self.admin_token))[0], 200)

        # Verify legacy row preserved
        async with self.session_factory() as db:
            leg_hist = (
                await db.execute(
                    select(SalaryHistory).where(
                        SalaryHistory.teacher_id == teach["id"],
                        SalaryHistory.pay_period_end == date(2025, 12, 31),
                    )
                )
            ).scalar_one()
            self.assertEqual(leg_hist.gross_salary, Decimal("30000.00"))
            self.assertEqual(leg_hist.payout_status, "PROCESSED")
            leg_ledg = (
                await db.execute(
                    select(TeacherSalaryLedger).where(
                        TeacherSalaryLedger.teacher_id == teach["id"],
                        TeacherSalaryLedger.transaction_date == date(2025, 12, 31),
                    )
                )
            ).scalar_one()
            self.assertEqual(leg_ledg.source, "LEGACY")

        # Payroll summary filters (includes non-login Sweeper, TEACHING, NON_TEACHING)
        c_sum, sum_nt = await asgi_request(
            "GET",
            "/admin/payroll/summary",
            query={"staff_type": "NON_TEACHING", "designation": "Sweeper"},
            token=self.admin_token,
        )
        self.assertEqual(c_sum, 200, sum_nt)
        ids_returned = {r["teacher_id"]: r for r in sum_nt}
        self.assertIn(swp_nl["id"], ids_returned)
        self.assertIs(ids_returned[swp_nl["id"]]["login_enabled"], False)
        self.assertEqual(ids_returned[swp_nl["id"]]["staff_type"], "NON_TEACHING")
        self.assertEqual(ids_returned[swp_nl["id"]]["status"], "ACTIVE")
        self.assertEqual(ids_returned[swp_nl["id"]]["latest_payout_status"], "PENDING")
        self.assertNotIn(teach["id"], ids_returned)

        c_eid, sum_eid = await asgi_request(
            "GET",
            "/admin/payroll/summary",
            query={"employee_id": teach["id"], "status": "ACTIVE"},
            token=self.admin_token,
        )
        self.assertEqual(c_eid, 200, sum_eid)
        self.assertEqual(len(sum_eid), 1)
        self.assertEqual(sum_eid[0]["teacher_id"], teach["id"])
        self.assertEqual(sum_eid[0]["staff_type"], "TEACHING")

        # RBAC isolation: TEACHER, LIBRARIAN, SWEEPER, PARENT, STUDENT blocked from /admin/payroll/*
        for email in (teach["email"], lib["email"], swp_login["email"], f"p4c.p.{suf}@ekdant.edu", f"p4c.s.{suf}@ekdant.edu"):
            tok, _ = await self._login(email, "Password123!")
            for method, path, body in [
                ("GET", "/admin/payroll/summary", None),
                ("POST", "/admin/payroll/run", {"year": 2028, "month": 12}),
                ("POST", "/admin/payroll/payout", {"teacher_id": teach["id"], "amount": 100.0, "transaction_date": "2028-11-30"}),
                ("POST", "/admin/payroll/adjustment", {"teacher_id": teach["id"], "transaction_type": "BONUS", "amount": 100.0, "transaction_date": "2028-11-30"}),
                ("GET", f"/admin/payroll/history/{teach['id']}", None),
            ]:
                c_blk, _ = await asgi_request(method, path, json_body=body, token=tok)
                self.assertEqual(c_blk, 403, f"Expected 403 for {email} on {method} {path}")

        # Self-service returns only own salary data
        lib_tok, _ = await self._login(lib["email"], "Password123!")
        c_self, r_self = await asgi_request("GET", "/staff/my-salary-history", token=lib_tok)
        self.assertEqual(c_self, 200, r_self)
        self.assertEqual(r_self["teacher_id"], lib["id"])
        self.assertTrue(all(p["teacher_id"] == lib["id"] for p in r_self["salary_periods"]))

    async def test_phase4c1_direct_ledger_history_ownership_fk_and_on_delete(self):
        suf = secrets.token_hex(4)
        emp_a = await self._create_emp_direct(
            suf=suf,
            tag="FK_A",
            staff_type="TEACHING",
            designation="Teacher",
            first_name="OwnerA",
            joining_date=date(2028, 12, 1),
            base_salary=Decimal("20000.00"),
            login_enabled=False,
        )
        emp_b = await self._create_emp_direct(
            suf=suf,
            tag="FK_B",
            staff_type="NON_TEACHING",
            designation="Sweeper",
            first_name="OwnerB",
            joining_date=date(2028, 12, 1),
            base_salary=Decimal("15000.00"),
            login_enabled=False,
        )

        async with self.session_factory() as db:
            hist_a = SalaryHistory(
                teacher_id=emp_a["id"],
                pay_period_end=date(2028, 12, 31),
                gross_salary=Decimal("20000.00"),
                total_deductions=Decimal("0.00"),
                net_salary=Decimal("20000.00"),
                payout_status="PENDING",
            )
            db.add(hist_a)
            await db.flush()
            hist_a_id = hist_a.id

            # 1. Nullable salary_history_id allowed
            null_led = TeacherSalaryLedger(
                teacher_id=emp_b["id"],
                transaction_type="BONUS",
                amount=Decimal("500.00"),
                transaction_date=date(2028, 12, 15),
                salary_history_id=None,
                source="MANUAL",
            )
            db.add(null_led)

            # 2. Same-employee ledger -> salary_history relationship succeeds
            valid_led = TeacherSalaryLedger(
                teacher_id=emp_a["id"],
                transaction_type="CREDIT_BASE",
                amount=Decimal("20000.00"),
                transaction_date=date(2028, 12, 31),
                salary_history_id=hist_a_id,
                source="AUTO_PAYROLL",
            )
            db.add(valid_led)
            await db.commit()
            valid_led_id = valid_led.id

            # 3. Cross-employee direct ledger.salary_history_id rejected by PG composite FK
            with self.assertRaises(IntegrityError):
                await db.execute(
                    text(
                        """
                        INSERT INTO teacher_salary_ledger
                            (teacher_id, transaction_type, amount, transaction_date, salary_history_id, source)
                        VALUES (:tid_b, 'CREDIT_BASE', 1000.00, '2028-12-31', :hist_a, 'AUTO_PAYROLL')
                        """
                    ),
                    {"tid_b": emp_b["id"], "hist_a": hist_a_id},
                )
            await db.rollback()

            # 4. Deleting linked SalaryHistory sets salary_history_id=NULL while keeping teacher_id non-null
            await db.execute(
                text("DELETE FROM salary_history WHERE id = :hid"),
                {"hid": hist_a_id},
            )
            await db.commit()

            refreshed_led = await db.get(TeacherSalaryLedger, valid_led_id)
            self.assertIsNotNone(refreshed_led)
            self.assertEqual(str(refreshed_led.teacher_id), emp_a["id"])
            self.assertIsNone(refreshed_led.salary_history_id)

    async def test_phase4c1_legacy_aware_balance_invariant_and_settlement_validation(self):
        suf = secrets.token_hex(4)
        # Cutover balance = 20000.00 (backed by 2 LEGACY rows: +30000 and -10000)
        emp = await self._create_emp_direct(
            suf=suf,
            tag="LEG4C1",
            staff_type="NON_TEACHING",
            designation="Accountant",
            first_name="Cutover",
            joining_date=date(2028, 1, 1),
            base_salary=Decimal("31000.00"),  # Jan 2029 has 31 days -> 1000/day
            unpaid_salary_balance=Decimal("20000.00"),
            login_enabled=False,
        )

        async with self.session_factory() as db:
            db.add_all([
                TeacherSalaryLedger(
                    teacher_id=emp["id"],
                    transaction_type="CREDIT_BASE",
                    amount=Decimal("30000.00"),
                    transaction_date=date(2028, 11, 30),
                    description="Legacy Nov credit",
                    source="LEGACY",
                ),
                TeacherSalaryLedger(
                    teacher_id=emp["id"],
                    transaction_type="PAYOUT",
                    amount=Decimal("-10000.00"),
                    transaction_date=date(2028, 12, 5),
                    description="Legacy Nov partial payout",
                    source="LEGACY",
                ),
                # 1 ABSENT day in Jan 2029 -> 1000.00 AUTO_PAYROLL deduction -> 30000.00 net
                TeacherAttendanceLog(
                    teacher_id=emp["id"],
                    attendance_date=date(2029, 1, 10),
                    status="ABSENT",
                ),
            ])
            await db.commit()

        # Run Jan 2029 payroll (+31000 gross, -1000 deduction -> net 30000; balance 20000 -> 50000)
        self.assertEqual(
            (await asgi_request("POST", "/admin/payroll/run", json_body={"year": 2029, "month": 1}, token=self.admin_token))[0],
            200,
        )
        # Post MANUAL deduction (-3000 -> balance 47000, adjusted_amount 3000)
        self.assertEqual(
            (await asgi_request(
                "POST",
                "/admin/payroll/adjustment",
                json_body={
                    "teacher_id": emp["id"],
                    "transaction_type": "DEDUCTION",
                    "amount": 3000.0,
                    "transaction_date": "2029-02-01",
                },
                token=self.admin_token,
            ))[0],
            201,
        )
        # Post cash PAYOUT (-15000 -> balance 32000, paid_amount 15000 PARTIAL)
        self.assertEqual(
            (await asgi_request(
                "POST",
                "/admin/payroll/payout",
                json_body={
                    "teacher_id": emp["id"],
                    "amount": 15000.0,
                    "transaction_date": "2029-02-02",
                },
                token=self.admin_token,
            ))[0],
            201,
        )

        async with self.session_factory() as db:
            # Verify LEGACY rows (+30000, -10000) are NOT double-counted against opening_balance (20000)
            inv = await PayrollEngineService.verify_employee_financial_invariants(
                db, emp["id"], opening_balance=Decimal("20000.00")
            )
            self.assertEqual(inv["actual_balance"], "32000.00")
            self.assertEqual(inv["expected_balance"], "32000.00")
            self.assertEqual(inv["legacy_rows_count"], 2)

            sh_jan = (
                await db.execute(
                    select(SalaryHistory).where(
                        SalaryHistory.teacher_id == emp["id"],
                        SalaryHistory.pay_period_end == date(2029, 1, 31),
                    )
                )
            ).scalar_one()

            # Build unsaved/test ledger objects for direct create_settlement_allocation validation checks
            bonus_led = TeacherSalaryLedger(
                id=999901,
                teacher_id=emp["id"],
                transaction_type="BONUS",
                amount=Decimal("500.00"),
                transaction_date=date(2029, 2, 3),
                source="MANUAL",
            )
            payout_bad_src = TeacherSalaryLedger(
                id=999902,
                teacher_id=emp["id"],
                transaction_type="PAYOUT",
                amount=Decimal("-500.00"),
                transaction_date=date(2029, 2, 3),
                source="MANUAL",
            )
            payout_real = TeacherSalaryLedger(
                id=999903,
                teacher_id=emp["id"],
                transaction_type="PAYOUT",
                amount=Decimal("-500.00"),
                transaction_date=date(2029, 2, 3),
                source="PAYOUT",
            )
            auto_ded_led = TeacherSalaryLedger(
                id=999904,
                teacher_id=emp["id"],
                transaction_type="DEDUCTION",
                amount=Decimal("-500.00"),
                transaction_date=date(2029, 2, 3),
                source="AUTO_PAYROLL",
            )
            manual_ded_led = TeacherSalaryLedger(
                id=999905,
                teacher_id=emp["id"],
                transaction_type="DEDUCTION",
                amount=Decimal("-500.00"),
                transaction_date=date(2029, 2, 3),
                source="MANUAL",
            )

            # Invalid PAYOUT settlement against BONUS ledger -> 400
            with self.assertRaises(HTTPException) as c1:
                PayrollEngineService.create_settlement_allocation(
                    teacher_id=emp["id"],
                    salary_history=sh_jan,
                    ledger_entry=bonus_led,
                    settlement_type="PAYOUT",
                    amount=Decimal("100.00"),
                )
            self.assertEqual(c1.exception.status_code, 400)

            # Invalid PAYOUT settlement against PAYOUT ledger with non-PAYOUT source -> 400
            with self.assertRaises(HTTPException) as c2:
                PayrollEngineService.create_settlement_allocation(
                    teacher_id=emp["id"],
                    salary_history=sh_jan,
                    ledger_entry=payout_bad_src,
                    settlement_type="PAYOUT",
                    amount=Decimal("100.00"),
                )
            self.assertEqual(c2.exception.status_code, 400)

            # Invalid MANUAL_DEDUCTION settlement against PAYOUT ledger -> 400
            with self.assertRaises(HTTPException) as c3:
                PayrollEngineService.create_settlement_allocation(
                    teacher_id=emp["id"],
                    salary_history=sh_jan,
                    ledger_entry=payout_real,
                    settlement_type="MANUAL_DEDUCTION",
                    amount=Decimal("100.00"),
                )
            self.assertEqual(c3.exception.status_code, 400)

            # Invalid MANUAL_DEDUCTION settlement against AUTO_PAYROLL deduction -> 400
            with self.assertRaises(HTTPException) as c4:
                PayrollEngineService.create_settlement_allocation(
                    teacher_id=emp["id"],
                    salary_history=sh_jan,
                    ledger_entry=auto_ded_led,
                    settlement_type="MANUAL_DEDUCTION",
                    amount=Decimal("100.00"),
                )
            self.assertEqual(c4.exception.status_code, 400)

            # Exceeding total ledger amount -> 400
            with self.assertRaises(HTTPException) as c5:
                PayrollEngineService.create_settlement_allocation(
                    teacher_id=emp["id"],
                    salary_history=sh_jan,
                    ledger_entry=payout_real,
                    settlement_type="PAYOUT",
                    amount=Decimal("600.00"),
                )
            self.assertEqual(c5.exception.status_code, 400)

            # Exceeding remaining unallocated ledger amount (500 - 400 = 100, attempt 150) -> 400
            with self.assertRaises(HTTPException) as c6:
                PayrollEngineService.create_settlement_allocation(
                    teacher_id=emp["id"],
                    salary_history=sh_jan,
                    ledger_entry=manual_ded_led,
                    settlement_type="MANUAL_DEDUCTION",
                    amount=Decimal("150.00"),
                    already_allocated=Decimal("400.00"),
                )
            self.assertEqual(c6.exception.status_code, 400)

            # Valid boundary exact allocation (100.00 out of 500 - 400) succeeds cleanly
            valid_alloc = PayrollEngineService.create_settlement_allocation(
                teacher_id=emp["id"],
                salary_history=sh_jan,
                ledger_entry=manual_ded_led,
                settlement_type="MANUAL_DEDUCTION",
                amount=Decimal("100.00"),
                already_allocated=Decimal("400.00"),
            )
            self.assertEqual(valid_alloc.amount, Decimal("100.00"))
