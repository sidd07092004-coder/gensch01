"""Read-only Historical Payroll Reconciliation Dry-Run Analyzer (Phase 4A).

Inspects existing `teachers.unpaid_salary_balance`, `salary_history`, and
`teacher_salary_ledger` rows using Decimal math without mutating any data.

Crucially, legacy payroll generation wrote `salary_history.payout_status = 'PROCESSED'`
even when no cash payout occurred. This analyzer NEVER assumes a legacy
`PROCESSED` row is paid: it reconciles strictly against observed `PAYOUT` ledger
entries and balance invariants, classifying each employee/period as either
deterministically reconcilable or requiring manual review.
"""
import asyncio
from decimal import Decimal, ROUND_HALF_UP
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.models.accounting import (
    SalaryHistory,
    SalaryPayoutStatusEnum,
    SalaryTransactionTypeEnum,
    TeacherSalaryLedger,
)
from app.models.user import Teacher
from app.schemas.user import format_full_name

TWO_DP = Decimal("0.01")


def _q(value: Any) -> Decimal:
    if value is None:
        return Decimal("0.00")
    return Decimal(str(value)).quantize(TWO_DP, rounding=ROUND_HALF_UP)


async def analyze_historical_payroll_reconciliation(db: AsyncSession) -> dict:
    """Perform a non-mutating reconciliation dry-run over existing payroll records."""
    teachers = list(
        (await db.execute(select(Teacher).order_by(Teacher.employee_code.asc()))).scalars().all()
    )
    histories = list(
        (
            await db.execute(
                select(SalaryHistory).order_by(
                    SalaryHistory.teacher_id.asc(),
                    SalaryHistory.pay_period_end.asc(),
                    SalaryHistory.id.asc(),
                )
            )
        ).scalars().all()
    )
    ledger_entries = list(
        (
            await db.execute(
                select(TeacherSalaryLedger).order_by(
                    TeacherSalaryLedger.teacher_id.asc(),
                    TeacherSalaryLedger.transaction_date.asc(),
                    TeacherSalaryLedger.id.asc(),
                )
            )
        ).scalars().all()
    )

    histories_by_tid: dict[str, list[SalaryHistory]] = {}
    for h in histories:
        histories_by_tid.setdefault(str(h.teacher_id), []).append(h)

    ledger_by_tid: dict[str, list[TeacherSalaryLedger]] = {}
    for entry in ledger_entries:
        ledger_by_tid.setdefault(str(entry.teacher_id), []).append(entry)

    counts = {
        "employees_evaluated": 0,
        "deterministic_unpaid": 0,
        "deterministic_full_payout": 0,
        "deterministic_fifo_partial": 0,
        "manual_review_required": 0,
        "salary_history_total": len(histories),
        "legacy_processed_unpaid_flagged": 0,
        "reconcilable_history_rows": 0,
        "manual_review_history_rows": 0,
    }
    employee_reports: list[dict] = []

    for teacher in teachers:
        tid = str(teacher.id)
        emp_histories = histories_by_tid.get(tid, [])
        emp_ledger = ledger_by_tid.get(tid, [])
        opening_balance = _q(teacher.unpaid_salary_balance)

        if not emp_histories and not emp_ledger and opening_balance == Decimal("0.00"):
            continue

        counts["employees_evaluated"] += 1
        history_net_total = sum((_q(h.net_salary) for h in emp_histories), Decimal("0.00"))
        payout_rows = [
            e for e in emp_ledger if e.transaction_type == SalaryTransactionTypeEnum.PAYOUT.value
        ]
        credit_base_rows = [
            e for e in emp_ledger if e.transaction_type == SalaryTransactionTypeEnum.CREDIT_BASE.value
        ]
        bonus_rows = [
            e for e in emp_ledger if e.transaction_type == SalaryTransactionTypeEnum.BONUS.value
        ]
        deduction_rows = [
            e for e in emp_ledger if e.transaction_type == SalaryTransactionTypeEnum.DEDUCTION.value
        ]

        total_payouts = sum((abs(_q(e.amount)) for e in payout_rows), Decimal("0.00"))
        credit_base_total = sum((_q(e.amount) for e in credit_base_rows), Decimal("0.00"))
        bonus_total = sum((_q(e.amount) for e in bonus_rows), Decimal("0.00"))
        deduction_total = sum((abs(_q(e.amount)) for e in deduction_rows), Decimal("0.00"))

        reasons: list[str] = []
        if opening_balance < Decimal("0.00"):
            reasons.append(f"Negative opening unpaid_salary_balance ({opening_balance}).")
        if total_payouts > history_net_total:
            reasons.append(
                f"Cash PAYOUT total ({total_payouts}) exceeds SalaryHistory net_salary sum ({history_net_total})."
            )
        if not emp_histories and (emp_ledger or opening_balance != Decimal("0.00")):
            reasons.append("Ledger movements or non-zero balance exist without SalaryHistory rows.")
        if any(_q(e.amount) > Decimal("0.00") for e in payout_rows):
            reasons.append("One or more PAYOUT ledger rows have positive amounts.")
        if any(_q(e.amount) < Decimal("0.00") for e in credit_base_rows + bonus_rows):
            reasons.append("One or more CREDIT_BASE/BONUS ledger rows have negative amounts.")
        if bonus_total > Decimal("0.00") and total_payouts > Decimal("0.00"):
            reasons.append(
                f"Ambiguous allocation: BONUS entries ({bonus_total}) coexist with PAYOUTs ({total_payouts})."
            )
        if emp_histories and credit_base_total != history_net_total:
            reasons.append(
                f"CREDIT_BASE sum ({credit_base_total}) differs from SalaryHistory net_salary sum ({history_net_total})."
            )

        expected_balance_without_bonus = history_net_total - total_payouts
        discrepancy = (opening_balance - expected_balance_without_bonus).quantize(TWO_DP)
        if not reasons and discrepancy != Decimal("0.00"):
            reasons.append(
                "Opening unpaid_salary_balance differs from (SalaryHistory net_salary - PAYOUTs) "
                f"by {discrepancy} (possible legacy double-deduction, clamped adjustment, or manual edit)."
            )

        period_previews: list[dict] = []
        if reasons:
            classification = "MANUAL_REVIEW_REQUIRED"
            counts["manual_review_required"] += 1
            counts["manual_review_history_rows"] += len(emp_histories)
            for h in emp_histories:
                period_previews.append(
                    {
                        "salary_history_id": h.id,
                        "pay_period_end": h.pay_period_end.isoformat(),
                        "net_salary": str(_q(h.net_salary)),
                        "legacy_payout_status": h.payout_status,
                        "existing_paid_amount": str(_q(h.paid_amount)),
                        "proposed_paid_amount": None,
                        "proposed_payout_status": None,
                        "reconciled": False,
                    }
                )
        else:
            remaining_payout = total_payouts
            if total_payouts == Decimal("0.00"):
                classification = "DETERMINISTIC_UNPAID"
                counts["deterministic_unpaid"] += 1
            elif total_payouts == history_net_total:
                classification = "DETERMINISTIC_FULL_PAYOUT"
                counts["deterministic_full_payout"] += 1
            else:
                classification = "DETERMINISTIC_FIFO_PARTIAL"
                counts["deterministic_fifo_partial"] += 1

            for h in emp_histories:
                net_val = _q(h.net_salary)
                alloc = min(net_val, remaining_payout).quantize(TWO_DP)
                remaining_payout = (remaining_payout - alloc).quantize(TWO_DP)
                if alloc == Decimal("0.00"):
                    proposed_status = SalaryPayoutStatusEnum.PENDING.value
                elif alloc < net_val:
                    proposed_status = SalaryPayoutStatusEnum.PARTIAL.value
                else:
                    proposed_status = SalaryPayoutStatusEnum.PROCESSED.value

                counts["reconcilable_history_rows"] += 1
                if (
                    h.payout_status == SalaryPayoutStatusEnum.PROCESSED.value
                    and proposed_status != SalaryPayoutStatusEnum.PROCESSED.value
                ):
                    counts["legacy_processed_unpaid_flagged"] += 1

                period_previews.append(
                    {
                        "salary_history_id": h.id,
                        "pay_period_end": h.pay_period_end.isoformat(),
                        "net_salary": str(net_val),
                        "legacy_payout_status": h.payout_status,
                        "existing_paid_amount": str(_q(h.paid_amount)),
                        "proposed_paid_amount": str(alloc),
                        "proposed_payout_status": proposed_status,
                        "reconciled": True,
                    }
                )

        employee_reports.append(
            {
                "teacher_id": tid,
                "employee_code": teacher.employee_code,
                "employee_name": format_full_name(teacher.first_name, teacher.last_name),
                "staff_type": teacher.staff_type,
                "designation": teacher.designation,
                "classification": classification,
                "opening_unpaid_salary_balance": str(opening_balance),
                "history_net_total": str(history_net_total),
                "total_legacy_payouts": str(total_payouts),
                "total_legacy_bonuses": str(bonus_total),
                "total_legacy_deductions": str(deduction_total),
                "discrepancy_amount": str(discrepancy),
                "reasons": reasons,
                "periods": period_previews,
            }
        )

    return {
        "dry_run": True,
        "summary": counts,
        "employees": employee_reports,
    }


async def _cli_main() -> None:
    import json
    from config.database import DATABASE_URL

    engine = create_async_engine(DATABASE_URL, echo=False)
    factory = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)
    try:
        async with factory() as db:
            report = await analyze_historical_payroll_reconciliation(db)
            await db.rollback()
        print(json.dumps(report, indent=2))
    finally:
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(_cli_main())
