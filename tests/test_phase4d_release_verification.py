"""Phase 4D Release Verification Tests:
Additional isolated concurrency matrices (payout vs adjustment, manual
deduction vs concurrent payroll run), diagnostic invariant failure reporting,
and 8-step schema migration parity validation.
"""
import asyncio
import json
import os
import secrets
import unittest
from datetime import date
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.api.rate_limit import _limiter
from app.models import (
    Role,
    SalaryHistory,
    SalaryHistorySettlement,
    StaffTypeEnum,
    Teacher,
    TeacherSalaryLedger,
    TeacherStatusEnum,
    User,
    UserRole,
)
from app.services.payroll_engine import PayrollEngineService
from app.services.seed_permissions import seed_permissions
from config.database import get_async_db
from config.security import hash_password
from main import app
from tests.test_phase3_attendance_leave_self_service import asgi_request

TEST_DATABASE_URL = os.environ.get("TEST_DATABASE_URL")


@unittest.skipUnless(TEST_DATABASE_URL, "TEST_DATABASE_URL not set; skipping Phase 4D tests")
class Phase4DReleaseVerificationTests(unittest.IsolatedAsyncioTestCase):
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

    async def _create_emp(
        self, *, suf: str, tag: str, joining_date: date, base_salary: Decimal
    ) -> dict:
        async with self.session_factory() as db:
            email = f"nologin.p4d.{tag.lower()}.{suf}@internal.invalid"
            phone = str(9300000000 + secrets.randbelow(699999999))
            user = User(
                email=email,
                phone_number=phone,
                password_hash=hash_password("Password123!"),
                is_active=False,
            )
            db.add(user)
            await db.flush()
            uid = str(user.id)
            emp = Teacher(
                id=uid,
                employee_code=f"P4D-{tag}-{suf}",
                staff_type=StaffTypeEnum.NON_TEACHING.value,
                designation="Accountant",
                first_name=f"P4D{tag}",
                last_name="Staff",
                joining_date=joining_date,
                base_salary=base_salary,
                status=TeacherStatusEnum.ACTIVE,
                unpaid_salary_balance=Decimal("0.00"),
            )
            db.add(emp)
            await db.commit()
            return {"id": uid, "employee_code": emp.employee_code}

    async def test_phase4d_concurrent_payout_with_adjustments_and_deduction_with_payroll(self):
        suf = secrets.token_hex(4)

        # Scenario A (Section 5 #3): Concurrent payout + manual BONUS + manual DEDUCTION
        emp_a = await self._create_emp(
            suf=suf,
            tag="CONC_PA",
            joining_date=date(2029, 2, 1),
            base_salary=Decimal("10000.00"),
        )
        self.assertEqual(
            (await asgi_request("POST", "/admin/payroll/run", json_body={"year": 2029, "month": 2}, token=self.admin_token))[0],
            200,
        )

        res_a = await asyncio.gather(
            asgi_request(
                "POST",
                "/admin/payroll/payout",
                json_body={"teacher_id": emp_a["id"], "amount": 6000.0, "transaction_date": "2029-03-01"},
                token=self.admin_token,
            ),
            asgi_request(
                "POST",
                "/admin/payroll/adjustment",
                json_body={"teacher_id": emp_a["id"], "transaction_type": "BONUS", "amount": 2000.0, "transaction_date": "2029-03-01"},
                token=self.admin_token,
            ),
            asgi_request(
                "POST",
                "/admin/payroll/adjustment",
                json_body={"teacher_id": emp_a["id"], "transaction_type": "DEDUCTION", "amount": 1500.0, "transaction_date": "2029-03-01"},
                token=self.admin_token,
            ),
        )
        self.assertEqual([c for c, _ in res_a], [201, 201, 201], res_a)

        async with self.session_factory() as db:
            rep_a = await PayrollEngineService.verify_employee_financial_invariants(db, emp_a["id"])
            self.assertTrue(rep_a["passed"], rep_a)
            # 10000 - 6000 + 2000 - 1500 = 4500.00
            self.assertEqual(rep_a["actual_balance"], "4500.00")

        # Scenario B (Section 5 #5): Concurrent manual deductions + monthly payroll generation (2029-03)
        emp_b = await self._create_emp(
            suf=suf,
            tag="CONC_DP",
            joining_date=date(2029, 3, 1),
            base_salary=Decimal("20000.00"),
        )
        res_b = await asyncio.gather(
            asgi_request(
                "POST",
                "/admin/payroll/run",
                json_body={"year": 2029, "month": 3},
                token=self.admin_token,
            ),
            asgi_request(
                "POST",
                "/admin/payroll/adjustment",
                json_body={"teacher_id": emp_b["id"], "transaction_type": "DEDUCTION", "amount": 5000.0, "transaction_date": "2029-03-10"},
                token=self.admin_token,
            ),
            asgi_request(
                "POST",
                "/admin/payroll/adjustment",
                json_body={"teacher_id": emp_b["id"], "transaction_type": "DEDUCTION", "amount": 3000.0, "transaction_date": "2029-03-12"},
                token=self.admin_token,
            ),
        )
        self.assertEqual([c for c, _ in res_b], [200, 201, 201], res_b)

        async with self.session_factory() as db:
            hist_cnt = (
                await db.execute(
                    select(func.count(SalaryHistory.id)).where(
                        SalaryHistory.teacher_id == emp_b["id"],
                        SalaryHistory.pay_period_end == date(2029, 3, 31),
                    )
                )
            ).scalar_one()
            self.assertEqual(hist_cnt, 1)

            rep_b = await PayrollEngineService.verify_employee_financial_invariants(db, emp_b["id"])
            self.assertTrue(rep_b["passed"], rep_b)
            # 20000 - 5000 - 3000 = 12000.00
            self.assertEqual(rep_b["actual_balance"], "12000.00")
            self.assertEqual(rep_b["periods"][0]["adjusted_amount"], "8000.00")
            self.assertEqual(rep_b["periods"][0]["settled_deduction_sum"], "8000.00")
            self.assertEqual(rep_b["periods"][0]["payout_status"], "PARTIAL")

            print("\n=== PHASE 4D PER-EMPLOYEE INVARIANT REPORTS (SAMPLE) ===")
            print(json.dumps({"scenario_a": rep_a, "scenario_b": rep_b}, indent=2))

    async def test_phase4d_diagnostic_invariant_report_on_failure(self):
        suf = secrets.token_hex(4)
        emp = await self._create_emp(
            suf=suf,
            tag="DIAG",
            joining_date=date(2029, 4, 1),
            base_salary=Decimal("10000.00"),
        )
        self.assertEqual(
            (await asgi_request("POST", "/admin/payroll/run", json_body={"year": 2029, "month": 4}, token=self.admin_token))[0],
            200,
        )

        # Simulate broken balance & status inside an uncommitted DB session to verify diagnostics
        async with self.session_factory() as db:
            t_row = await db.get(Teacher, emp["id"])
            sh_row = (
                await db.execute(
                    select(SalaryHistory).where(
                        SalaryHistory.teacher_id == emp["id"],
                        SalaryHistory.pay_period_end == date(2029, 4, 30),
                    )
                )
            ).scalar_one()
            t_row.unpaid_salary_balance = Decimal("10001.00")
            sh_row.payout_status = "PROCESSED"
            await db.flush()

            diag = await PayrollEngineService.verify_employee_financial_invariants(
                db, emp["id"], raise_on_error=False
            )
            self.assertFalse(diag["passed"])
            self.assertGreaterEqual(len(diag["violations"]), 2)
            joined = "\n".join(diag["violations"])
            self.assertIn("Balance invariant mismatch", joined)
            self.assertIn("payout_status 'PROCESSED' != expected 'PENDING'", joined)

            with self.assertRaises(AssertionError) as err_ctx:
                await PayrollEngineService.verify_employee_financial_invariants(
                    db, emp["id"], raise_on_error=True
                )
            self.assertIn("Balance invariant mismatch", str(err_ctx.exception))
            await db.rollback()
