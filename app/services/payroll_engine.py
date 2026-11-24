"""Monthly teacher payroll processing.

For a given pay-period (month end date):
- gross_salary      = teacher.base_salary
- attendance_leaves = ABSENT count + (0.5 * HALF_DAY count) from teacher_attendance_logs
- leave_deduction   = attendance_leaves * teacher.per_day_leave_deduction
                      (falls back to base_salary / days_in_month if per_day_leave_deduction is None)
- total_deductions  = existing manual DEDUCTION ledger entries + leave_deduction
- net_salary        = max(0.0, gross_salary - total_deductions)
- A CREDIT_BASE ledger entry is created and the teacher's unpaid balance
  is increased by net_salary.
Only teachers without an existing salary_history row for the same period
are processed (idempotent).
"""
import calendar
from datetime import date

from sqlalchemy import select, func
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.user import Teacher
from app.models.attendance import TeacherAttendanceLog, TeacherAttendanceStateEnum
from app.models.accounting import (
    SalaryHistory,
    TeacherSalaryLedger,
    SalaryTransactionTypeEnum,
    SalaryPayoutStatusEnum,
)


class PayrollEngineService:
    @staticmethod
    async def process_monthly_payroll(db: AsyncSession, year: int, month: int) -> dict:
        days_in_month = calendar.monthrange(year, month)[1]
        pay_period_end = date(year, month, days_in_month)
        month_start = date(year, month, 1)

        teacher_query = select(Teacher).where(Teacher.status == "ACTIVE")
        teacher_result = await db.execute(teacher_query)
        teachers = teacher_result.scalars().all()

        processed_count = 0
        total_net_volume = 0.0

        for teacher in teachers:
            existing_check = await db.execute(
                select(SalaryHistory).where(
                    SalaryHistory.teacher_id == str(teacher.id),
                    SalaryHistory.pay_period_end == pay_period_end,
                )
            )
            if existing_check.scalar_one_or_none():
                continue

            gross_salary = float(teacher.base_salary or 0.0)

            # 1. Existing manual deductions in TeacherSalaryLedger for this month
            manual_deduction_query = select(
                func.coalesce(func.sum(func.abs(TeacherSalaryLedger.amount)), 0.0)
            ).where(
                TeacherSalaryLedger.teacher_id == str(teacher.id),
                TeacherSalaryLedger.transaction_type == SalaryTransactionTypeEnum.DEDUCTION.value,
                TeacherSalaryLedger.transaction_date >= month_start,
                TeacherSalaryLedger.transaction_date <= pay_period_end,
            )
            manual_deductions = float((await db.execute(manual_deduction_query)).scalar() or 0.0)
            # 2. Automatic attendance leave calculation (ABSENT = 1.0, HALF_DAY = 0.5)
            absent_count_query = select(func.count(TeacherAttendanceLog.id)).where(
                TeacherAttendanceLog.teacher_id == str(teacher.id),
                TeacherAttendanceLog.status == TeacherAttendanceStateEnum.ABSENT.value,
                TeacherAttendanceLog.attendance_date >= month_start,
                TeacherAttendanceLog.attendance_date <= pay_period_end,
            )
            absent_days = int((await db.execute(absent_count_query)).scalar() or 0)

            half_day_count_query = select(func.count(TeacherAttendanceLog.id)).where(
                TeacherAttendanceLog.teacher_id == str(teacher.id),
                TeacherAttendanceLog.status == TeacherAttendanceStateEnum.HALF_DAY.value,
                TeacherAttendanceLog.attendance_date >= month_start,
                TeacherAttendanceLog.attendance_date <= pay_period_end,
            )
            half_days = int((await db.execute(half_day_count_query)).scalar() or 0)

            effective_leave_days = absent_days + (0.5 * half_days)

            # Use Super Admin configured rate if set; otherwise pro-rata daily rate
            per_day_rate = (
                float(teacher.per_day_leave_deduction)
                if teacher.per_day_leave_deduction is not None
                else round(gross_salary / days_in_month, 2)
            )
            leave_deduction = round(effective_leave_days * per_day_rate, 2)

            if leave_deduction > 0:
                db.add(
                    TeacherSalaryLedger(
                        teacher_id=str(teacher.id),
                        transaction_type=SalaryTransactionTypeEnum.DEDUCTION.value,
                        amount=-leave_deduction,
                        transaction_date=pay_period_end,
                        description=(
                            f"Auto leave deduction ({absent_days} absent, {half_days} half-day = "
                            f"{effective_leave_days} days @ {per_day_rate}/day)"
                        ),
                    )
                )

            total_deductions = round(manual_deductions + leave_deduction, 2)
            net_salary = max(0.0, round(gross_salary - total_deductions, 2))

            salary_log = SalaryHistory(
                teacher_id=str(teacher.id),
                pay_period_end=pay_period_end,
                gross_salary=gross_salary,
                total_deductions=total_deductions,
                net_salary=net_salary,
                payout_status=SalaryPayoutStatusEnum.PROCESSED.value,
            )
            db.add(salary_log)

            teacher.unpaid_salary_balance = float(teacher.unpaid_salary_balance or 0.0) + net_salary

            ledger_entry = TeacherSalaryLedger(
                teacher_id=str(teacher.id),
                transaction_type=SalaryTransactionTypeEnum.CREDIT_BASE.value,
                amount=net_salary,
                transaction_date=pay_period_end,
                description=(
                    f"Monthly base salary credit for {calendar.month_name[month]} {year} "
                    f"(Manual Deductions: {manual_deductions}, Leave Deductions: {leave_deduction})"
                ),
            )
            db.add(ledger_entry)

            processed_count += 1
            total_net_volume += net_salary

        await db.commit()

        return {
            "billing_cycle": f"{calendar.month_name[month]} {year}",
            "pay_period_end": pay_period_end.isoformat(),
            "processed_records_count": processed_count,
            "total_net_volume": round(total_net_volume, 2),
            "status": "Committed to Salary History Logs",
        }