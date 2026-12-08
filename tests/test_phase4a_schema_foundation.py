"""Phase 4A tests: Payroll & leave audit schema foundation, Decimal mappings,
historical data preservation, additive migration safety, and dry-run reconciliation.
"""
import json
import os
import secrets
import unittest
from datetime import date, datetime, timezone
from decimal import Decimal

from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.models import (
    Base,
    SalaryHistory,
    SalaryHistorySettlement,
    SalaryLedgerSourceEnum,
    SalaryPayoutStatusEnum,
    SalarySettlementTypeEnum,
    SalaryTransactionTypeEnum,
    StaffLeave,
    StaffTypeEnum,
    Teacher,
    TeacherSalaryLedger,
    TeacherStatusEnum,
    User,
)
from app.services.payroll_reconciliation import analyze_historical_payroll_reconciliation

TEST_DATABASE_URL = os.environ.get("TEST_DATABASE_URL")
LEGACY_UPGRADE_DATABASE_URL = os.environ.get("LEGACY_UPGRADE_DATABASE_URL")


class Phase4AModelUnitTests(unittest.TestCase):
    def test_decimal_column_types_and_enums(self):
        self.assertEqual(
            [e.value for e in SalaryPayoutStatusEnum],
            ["PENDING", "PARTIAL", "PROCESSED"],
        )
        self.assertEqual(
            [e.value for e in SalaryLedgerSourceEnum],
            ["LEGACY", "AUTO_PAYROLL", "MANUAL", "PAYOUT"],
        )
        self.assertEqual(
            [e.value for e in SalarySettlementTypeEnum],
            ["PAYOUT", "MANUAL_DEDUCTION"],
        )

        # Decimal column mappings preserved on Teacher, TeacherSalaryLedger, SalaryHistory, Settlement
        self.assertIs(Teacher.__table__.columns["base_salary"].type.python_type, Decimal)
        self.assertIs(Teacher.__table__.columns["per_day_leave_deduction"].type.python_type, Decimal)
        self.assertIs(Teacher.__table__.columns["unpaid_salary_balance"].type.python_type, Decimal)
        self.assertIs(TeacherSalaryLedger.__table__.columns["amount"].type.python_type, Decimal)
        self.assertIs(SalaryHistory.__table__.columns["gross_salary"].type.python_type, Decimal)
        self.assertIs(SalaryHistory.__table__.columns["total_deductions"].type.python_type, Decimal)
        self.assertIs(SalaryHistory.__table__.columns["net_salary"].type.python_type, Decimal)
        self.assertIs(SalaryHistory.__table__.columns["paid_amount"].type.python_type, Decimal)
        self.assertIs(SalaryHistory.__table__.columns["adjusted_amount"].type.python_type, Decimal)
        self.assertIs(SalaryHistorySettlement.__table__.columns["amount"].type.python_type, Decimal)

        # Leave audit columns & settlement table registered on metadata
        leave_cols = StaffLeave.__table__.columns
        for col in (
            "is_paid",
            "reviewed_by_user_id",
            "reviewed_at",
            "cancelled_by_user_id",
            "cancelled_at",
        ):
            self.assertIn(col, leave_cols)
        self.assertIn("salary_history_settlements", Base.metadata.tables)


@unittest.skipUnless(TEST_DATABASE_URL, "TEST_DATABASE_URL not set; skipping Phase 4A Postgres tests")
class Phase4AFreshSchemaPostgresTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.engine = create_async_engine(TEST_DATABASE_URL, echo=False)
        self.session_factory = async_sessionmaker(
            bind=self.engine, class_=AsyncSession, expire_on_commit=False
        )

    async def asyncTearDown(self):
        await self.engine.dispose()

    async def test_phase4a_schema_columns_constraints_and_indexes(self):
        async with self.session_factory() as db:
            cols = (
                await db.execute(
                    text(
                        """
                        SELECT table_name, column_name, is_nullable, column_default
                        FROM information_schema.columns
                        WHERE table_schema = 'public'
                          AND (
                            (table_name = 'staff_leaves' AND column_name IN (
                              'is_paid', 'reviewed_by_user_id', 'reviewed_at',
                              'cancelled_by_user_id', 'cancelled_at'
                            ))
                            OR (table_name = 'salary_history' AND column_name IN (
                              'paid_amount', 'adjusted_amount', 'payout_status', 'paid_at', 'created_at'
                            ))
                            OR (table_name = 'teacher_salary_ledger' AND column_name IN (
                              'salary_history_id', 'source', 'created_by_user_id', 'created_at'
                            ))
                            OR (table_name = 'salary_history_settlements')
                          )
                        """
                    )
                )
            ).mappings().all()

            col_map = {(r["table_name"], r["column_name"]): r for r in cols}
            self.assertEqual(col_map[("staff_leaves", "is_paid")]["is_nullable"], "NO")
            self.assertIn("true", str(col_map[("staff_leaves", "is_paid")]["column_default"]).lower())
            self.assertIn("PENDING", str(col_map[("salary_history", "payout_status")]["column_default"]))
            self.assertEqual(col_map[("salary_history", "paid_amount")]["is_nullable"], "NO")
            self.assertEqual(col_map[("salary_history", "adjusted_amount")]["is_nullable"], "NO")
            self.assertIn("MANUAL", str(col_map[("teacher_salary_ledger", "source")]["column_default"]))
            self.assertIn(("salary_history_settlements", "settlement_type"), col_map)
            self.assertIn(("salary_history_settlements", "amount"), col_map)

            constraints = (
                await db.execute(
                    text(
                        """
                        SELECT conname, convalidated
                        FROM pg_constraint
                        WHERE connamespace = 'public'::regnamespace
                          AND conname IN (
                            'ck_salary_history_payout_status',
                            'ck_salary_history_paid_amount_ge_0',
                            'ck_salary_history_adjusted_amount_ge_0',
                            'ck_salary_history_settled_le_net',
                            'ck_teacher_salary_ledger_type',
                            'ck_teacher_salary_ledger_source',
                            'ck_salary_settlement_type',
                            'ck_salary_settlement_amount_gt_0',
                            'uq_salary_settlement_history_ledger'
                          )
                        """
                    )
                )
            ).mappings().all()
            cmap = {c["conname"]: c["convalidated"] for c in constraints}
            self.assertEqual(len(cmap), 9, f"Missing constraints: {cmap}")
            self.assertTrue(all(cmap.values()))

    async def test_phase4a_decimal_persistence_constraints_and_settlements(self):
        suf = secrets.token_hex(4)
        async with self.session_factory() as db:
            u_admin = User(email=f"p4a.adm.{suf}@ekdant.edu", password_hash="!x", is_active=True)
            u_emp = User(email=f"p4a.emp.{suf}@ekdant.edu", password_hash="!x", is_active=True)
            db.add_all([u_admin, u_emp])
            await db.flush()

            emp = Teacher(
                id=str(u_emp.id),
                employee_code=f"EMP-P4A-{suf}",
                staff_type=StaffTypeEnum.NON_TEACHING.value,
                designation="Accountant",
                first_name="Raj",
                joining_date=date(2025, 4, 1),
                base_salary=Decimal("33333.33"),
                per_day_leave_deduction=Decimal("1111.11"),
                unpaid_salary_balance=Decimal("23333.33"),
                status=TeacherStatusEnum.ACTIVE,
            )
            db.add(emp)
            await db.flush()

            leave = StaffLeave(
                teacher_id=str(emp.id),
                leave_type="UNPAID",
                start_date=date(2026, 4, 10),
                end_date=date(2026, 4, 11),
                status="APPROVED",
                reason="Test unpaid audit",
                is_paid=False,
                reviewed_by_user_id=str(u_admin.id),
                reviewed_at=datetime.now(timezone.utc),
            )
            db.add(leave)

            hist = SalaryHistory(
                teacher_id=str(emp.id),
                pay_period_end=date(2026, 4, 30),
                gross_salary=Decimal("33333.33"),
                total_deductions=Decimal("0.00"),
                net_salary=Decimal("33333.33"),
                paid_amount=Decimal("10000.00"),
                adjusted_amount=Decimal("0.00"),
                payout_status=SalaryPayoutStatusEnum.PARTIAL.value,
            )
            db.add(hist)
            await db.flush()

            payout_entry = TeacherSalaryLedger(
                teacher_id=str(emp.id),
                transaction_type=SalaryTransactionTypeEnum.PAYOUT.value,
                amount=Decimal("-10000.00"),
                transaction_date=date(2026, 5, 2),
                description="Partial salary payout",
                salary_history_id=hist.id,
                source=SalaryLedgerSourceEnum.PAYOUT.value,
                created_by_user_id=str(u_admin.id),
            )
            db.add(payout_entry)
            await db.flush()

            settlement = SalaryHistorySettlement(
                teacher_id=str(emp.id),
                salary_history_id=hist.id,
                ledger_entry_id=payout_entry.id,
                settlement_type=SalarySettlementTypeEnum.PAYOUT.value,
                amount=Decimal("10000.00"),
            )
            db.add(settlement)
            await db.commit()

            fetched_emp = await db.get(Teacher, str(emp.id))
            fetched_hist = await db.get(SalaryHistory, hist.id)
            emp_id_str = str(fetched_emp.id)
            hist_id_int = fetched_hist.id
            self.assertIsInstance(fetched_emp.base_salary, Decimal)
            self.assertEqual(fetched_emp.base_salary, Decimal("33333.33"))
            self.assertIsInstance(fetched_hist.paid_amount, Decimal)
            self.assertEqual(fetched_hist.paid_amount, Decimal("10000.00"))
            self.assertEqual(fetched_hist.payout_status, "PARTIAL")

            # Over-settling (paid_amount + adjusted_amount > net_salary) blocked by DB check constraint
            with self.assertRaises(IntegrityError):
                await db.execute(
                    text("UPDATE salary_history SET paid_amount = 40000.00 WHERE id = :id"),
                    {"id": hist_id_int},
                )
            await db.rollback()

            # Invalid ledger source blocked by DB check constraint
            with self.assertRaises(IntegrityError):
                await db.execute(
                    text(
                        """
                        INSERT INTO teacher_salary_ledger (teacher_id, transaction_type, amount, transaction_date, source)
                        VALUES (:tid, 'BONUS', 100.00, '2026-05-05', 'BOGUS_SOURCE')
                        """
                    ),
                    {"tid": emp_id_str},
                )
            await db.rollback()


@unittest.skipUnless(
    LEGACY_UPGRADE_DATABASE_URL,
    "LEGACY_UPGRADE_DATABASE_URL not set; skipping Phase 4A migration & reconciliation test",
)
class Phase4ALegacyMigrationAndReconciliationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.engine = create_async_engine(LEGACY_UPGRADE_DATABASE_URL, echo=False)
        self.session_factory = async_sessionmaker(
            bind=self.engine, class_=AsyncSession, expire_on_commit=False
        )

    async def asyncTearDown(self):
        await self.engine.dispose()

    async def test_legacy_data_preserved_tagged_legacy_and_reconciliation_dry_run_exact(self):
        async with self.session_factory() as db:
            # Verify legacy ledger rows received source='LEGACY' (NOT 'MANUAL') while new inserts default to 'MANUAL'
            sources = (
                await db.execute(
                    select(TeacherSalaryLedger.source, TeacherSalaryLedger.description)
                )
            ).all()
            self.assertGreaterEqual(len(sources), 6)
            self.assertTrue(all(src == "LEGACY" for src, _ in sources))

            # Verify legacy PROCESSED salary_history rows did NOT get paid_amount auto-backfilled!
            legacy_rows = (
                await db.execute(
                    select(SalaryHistory, Teacher.employee_code)
                    .join(Teacher, Teacher.id == SalaryHistory.teacher_id)
                )
            ).all()
            legacy_ids = [sh.id for sh, _ in legacy_rows]
            for sh, _ in legacy_rows:
                self.assertEqual(sh.paid_amount, Decimal("0.00"))
                self.assertEqual(sh.adjusted_amount, Decimal("0.00"))
                self.assertEqual(sh.payout_status, "PROCESSED")

            # Verify existing staff_leaves rows retained data and defaulted is_paid=True
            leaves = (await db.execute(select(StaffLeave))).scalars().all()
            self.assertGreaterEqual(len(leaves), 1)
            for lv in leaves:
                self.assertTrue(lv.is_paid)
                self.assertIsNone(lv.reviewed_by_user_id)
                self.assertIsNone(lv.cancelled_by_user_id)

            # Execute read-only dry-run reconciliation report
            report = await analyze_historical_payroll_reconciliation(db)
            print("\n=== PHASE 4A HISTORICAL RECONCILIATION DRY-RUN REPORT ===")
            print(json.dumps(report, indent=2))

            self.assertTrue(report["dry_run"])
            by_code = {e["employee_code"]: e for e in report["employees"]}

            # Case 1: Teaching employee with 2 PROCESSED periods (60,000), 0 PAYOUTs, balance 60,000 -> DETERMINISTIC_UNPAID
            e1 = by_code["LEG-UNPAID"]
            self.assertEqual(e1["classification"], "DETERMINISTIC_UNPAID")
            self.assertEqual(e1["opening_unpaid_salary_balance"], "60000.00")
            self.assertEqual([p["proposed_paid_amount"] for p in e1["periods"]], ["0.00", "0.00"])
            self.assertEqual([p["proposed_payout_status"] for p in e1["periods"]], ["PENDING", "PENDING"])

            # Case 2: Sweeper with 1 PROCESSED period (14,000), 1 PAYOUT (-14,000), balance 0 -> DETERMINISTIC_FULL_PAYOUT
            e2 = by_code["LEG-FULL"]
            self.assertEqual(e2["classification"], "DETERMINISTIC_FULL_PAYOUT")
            self.assertEqual(e2["periods"][0]["proposed_paid_amount"], "14000.00")
            self.assertEqual(e2["periods"][0]["proposed_payout_status"], "PROCESSED")

            # Case 3: Accountant with 2 periods (30,000 + 30,000), PAYOUT (-40,000), balance 20,000 -> DETERMINISTIC_FIFO_PARTIAL
            e3 = by_code["LEG-PARTIAL"]
            self.assertEqual(e3["classification"], "DETERMINISTIC_FIFO_PARTIAL")
            self.assertEqual([p["proposed_paid_amount"] for p in e3["periods"]], ["30000.00", "10000.00"])
            self.assertEqual([p["proposed_payout_status"] for p in e3["periods"]], ["PROCESSED", "PARTIAL"])

            # Case 4: Librarian affected by legacy double-deduction (-2,000) -> MANUAL_REVIEW_REQUIRED
            e4 = by_code["LEG-DBLDED"]
            self.assertEqual(e4["classification"], "MANUAL_REVIEW_REQUIRED")
            self.assertEqual(e4["discrepancy_amount"], "-2000.00")

            # Case 5: Teacher with BONUS + PAYOUT ambiguity -> MANUAL_REVIEW_REQUIRED
            e5 = by_code["LEG-AMBIG"]
            self.assertEqual(e5["classification"], "MANUAL_REVIEW_REQUIRED")

            self.assertGreaterEqual(report["summary"]["legacy_processed_unpaid_flagged"], 3)

            # Confirm dry-run wrote nothing: paid_amount still 0.00, payout_status still 'PROCESSED'
            await db.rollback()
            for hid in legacy_ids:
                refreshed = await db.get(SalaryHistory, hid)
                self.assertEqual(refreshed.paid_amount, Decimal("0.00"))
                self.assertEqual(refreshed.payout_status, "PROCESSED")

            # Confirm new ledger inserts default to 'MANUAL' (not 'LEGACY')
            u_one = (await db.execute(select(Teacher).where(Teacher.employee_code == "LEG-UNPAID"))).scalar_one()
            new_row = TeacherSalaryLedger(
                teacher_id=str(u_one.id),
                transaction_type="BONUS",
                amount=Decimal("500.00"),
                transaction_date=date(2026, 5, 1),
                description="Post-migration bonus",
            )
            db.add(new_row)
            await db.commit()
            await db.refresh(new_row)
            self.assertEqual(new_row.source, "MANUAL")
