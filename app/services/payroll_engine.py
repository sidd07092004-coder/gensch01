"""Universal Decimal Payroll Engine & FIFO Settlement Service (Phase 4C).

Processes all eligible TEACHING and NON_TEACHING employees in `teachers`
(including non-login and linked Admin employees, mid-month joiners, and
final-month LEFT settlements while excluding SUSPENDED employees from regular
monthly runs). All monetary calculations use `Decimal("0.01")` with
`ROUND_HALF_UP`.

Concurrency & Accounting Guarantees:
- Monthly payroll runs acquire a PostgreSQL transaction-scoped advisory lock
  keyed on `(year, month)` plus deterministic `SELECT ... FOR UPDATE` locks.
- Payouts and manual adjustments lock the employee row (`SELECT ... FOR UPDATE`)
  and outstanding `SalaryHistory` rows in deterministic FIFO `(pay_period_end,
  id)` order.
- Manual adjustments affect `unpaid_salary_balance` exactly once when posted;
  monthly payroll never re-subtracts prior manual deductions and allocates
  unallocated `MANUAL` deductions forward via `SalaryHistorySettlement`.
"""
import calendar
import json
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP
from typing import Optional

from fastapi import HTTPException
from sqlalchemy import func, or_, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.accounting import (
    SalaryHistory,
    SalaryHistorySettlement,
    SalaryLedgerSourceEnum,
    SalaryPayoutStatusEnum,
    SalarySettlementTypeEnum,
    SalaryTransactionTypeEnum,
    TeacherSalaryLedger,
)
from app.models.attendance import TeacherAttendanceLog, TeacherAttendanceStateEnum
from app.models.holiday import Holiday
from app.models.operations import StaffLeave
from app.models.user import Teacher, TeacherStatusEnum
from app.schemas.user import format_full_name
from app.services.staff_hr import applicable_holiday_targets_for_staff

TWO_DP = Decimal("0.01")
_ZERO = Decimal("0.00")
_PAYROLL_LOCK_PREFIX = 0x50415952


def _q(value: object) -> Decimal:
    """Quantize a monetary value cleanly to 2 decimal places using ROUND_HALF_UP."""
    if value is None:
        return _ZERO
    if isinstance(value, Decimal):
        return value.quantize(TWO_DP, rounding=ROUND_HALF_UP)
    return Decimal(str(value)).quantize(TWO_DP, rounding=ROUND_HALF_UP)


def payroll_advisory_lock_key(year: int, month: int) -> int:
    """Return a deterministic signed 64-bit PostgreSQL advisory lock key for (year, month)."""
    return (_PAYROLL_LOCK_PREFIX << 32) | (int(year) * 100 + int(month))


def compute_payout_status(
    net_salary: Decimal,
    paid_amount: Decimal,
    adjusted_amount: Decimal,
) -> str:
    """Determine SalaryHistory.payout_status strictly from net/paid/adjusted invariants."""
    net = _q(net_salary)
    settled = (_q(paid_amount) + _q(adjusted_amount)).quantize(TWO_DP, rounding=ROUND_HALF_UP)
    if net <= _ZERO or settled >= net:
        return SalaryPayoutStatusEnum.PROCESSED.value
    if settled > _ZERO:
        return SalaryPayoutStatusEnum.PARTIAL.value
    return SalaryPayoutStatusEnum.PENDING.value


@dataclass
class MonthlyCompensationBreakdown:
    eligible_start: date
    eligible_end: date
    eligible_days: int
    days_in_month: int
    gross_salary: Decimal
    auto_deduction: Decimal
    net_salary: Decimal
    deduction_days: Decimal
    unpaid_leave_days: int
    absent_days: int
    half_days: int
    per_day_display_rate: Decimal


def calculate_employee_monthly_compensation(
    *,
    teacher: Teacher,
    month_start: date,
    pay_period_end: date,
    days_in_month: int,
    holiday_dates: set[date],
    approved_leaves: list[StaffLeave],
    attendance_by_date: dict[date, str],
) -> Optional[MonthlyCompensationBreakdown]:
    """Compute Decimal proration and calendar-date leave/attendance deductions."""
    if teacher.status not in (TeacherStatusEnum.ACTIVE, TeacherStatusEnum.LEFT):
        return None
    if teacher.status == TeacherStatusEnum.LEFT and teacher.leaving_date is None:
        return None
    if teacher.joining_date > pay_period_end:
        return None
    if teacher.leaving_date is not None and teacher.leaving_date < month_start:
        return None

    eligible_start = max(month_start, teacher.joining_date)
    eligible_end = (
        min(pay_period_end, teacher.leaving_date)
        if teacher.leaving_date is not None
        else pay_period_end
    )
    if eligible_end < eligible_start:
        return None

    eligible_days = (eligible_end - eligible_start).days + 1
    base_salary = _q(teacher.base_salary)
    if eligible_days == days_in_month:
        gross_salary = base_salary
    else:
        gross_salary = (
            (base_salary * Decimal(eligible_days)) / Decimal(days_in_month)
        ).quantize(TWO_DP, rounding=ROUND_HALF_UP)

    paid_leave_dates: set[date] = set()
    unpaid_leave_dates: set[date] = set()
    for lv in approved_leaves:
        if lv.status != "APPROVED":
            continue
        cur = max(eligible_start, lv.start_date)
        lv_end = min(eligible_end, lv.end_date)
        while cur <= lv_end:
            if lv.is_paid:
                paid_leave_dates.add(cur)
            else:
                unpaid_leave_dates.add(cur)
            cur += timedelta(days=1)

    deduction_days = Decimal("0.0")
    unpaid_leave_days = 0
    absent_days = 0
    half_days = 0

    cur_date = eligible_start
    while cur_date <= eligible_end:
        # Strict Section 4 Priority:
        # 1. Applicable holiday -> 0
        # 2. APPROVED paid leave -> 0 (overrides accidental ABSENT/HALF_DAY)
        # 3. APPROVED unpaid leave -> 1.0 (never double-charged with ABSENT)
        # 4. ABSENT attendance -> 1.0
        # 5. HALF_DAY attendance -> 0.5
        # 6. PRESENT/LATE/EXCUSED/unmarked -> 0
        if cur_date in holiday_dates:
            pass
        elif cur_date in paid_leave_dates:
            pass
        elif cur_date in unpaid_leave_dates:
            deduction_days += Decimal("1.0")
            unpaid_leave_days += 1
        else:
            att_status = attendance_by_date.get(cur_date)
            if att_status == TeacherAttendanceStateEnum.ABSENT.value:
                deduction_days += Decimal("1.0")
                absent_days += 1
            elif att_status == TeacherAttendanceStateEnum.HALF_DAY.value:
                deduction_days += Decimal("0.5")
                half_days += 1
        cur_date += timedelta(days=1)

    if teacher.per_day_leave_deduction is not None:
        custom_rate = _q(teacher.per_day_leave_deduction)
        raw_deduction = (deduction_days * custom_rate).quantize(TWO_DP, rounding=ROUND_HALF_UP)
        per_day_display_rate = custom_rate
    else:
        raw_deduction = (
            (base_salary * deduction_days) / Decimal(days_in_month)
        ).quantize(TWO_DP, rounding=ROUND_HALF_UP)
        per_day_display_rate = (base_salary / Decimal(days_in_month)).quantize(
            TWO_DP, rounding=ROUND_HALF_UP
        )

    auto_deduction = min(gross_salary, max(_ZERO, raw_deduction)).quantize(
        TWO_DP, rounding=ROUND_HALF_UP
    )
    net_salary = (gross_salary - auto_deduction).quantize(TWO_DP, rounding=ROUND_HALF_UP)

    return MonthlyCompensationBreakdown(
        eligible_start=eligible_start,
        eligible_end=eligible_end,
        eligible_days=eligible_days,
        days_in_month=days_in_month,
        gross_salary=gross_salary,
        auto_deduction=auto_deduction,
        net_salary=net_salary,
        deduction_days=deduction_days,
        unpaid_leave_days=unpaid_leave_days,
        absent_days=absent_days,
        half_days=half_days,
        per_day_display_rate=per_day_display_rate,
    )


async def _allocate_ledger_fifo_to_histories(
    db: AsyncSession,
    *,
    teacher_id: str,
    ledger_entry: TeacherSalaryLedger,
    settlement_type: str,
    max_amount: Decimal,
    locked_histories: list[SalaryHistory],
    existing_pairs: set[tuple[int, int]],
    paid_at_ts: Optional[datetime] = None,
    already_allocated: Decimal = _ZERO,
) -> tuple[Decimal, list[int]]:
    """Allocate `max_amount` from `ledger_entry` across FIFO-ordered `SalaryHistory` rows."""
    remaining = _q(max_amount)
    running_allocated = _q(already_allocated)
    allocated_history_ids: list[int] = []
    if remaining <= _ZERO:
        return _ZERO, allocated_history_ids

    for sh in locked_histories:
        if (sh.id, ledger_entry.id) in existing_pairs:
            continue
        outstanding = (
            _q(sh.net_salary) - _q(sh.paid_amount) - _q(sh.adjusted_amount)
        ).quantize(TWO_DP, rounding=ROUND_HALF_UP)
        if outstanding <= _ZERO:
            continue

        alloc = min(outstanding, remaining).quantize(TWO_DP, rounding=ROUND_HALF_UP)
        if alloc <= _ZERO:
            continue

        settlement = PayrollEngineService.create_settlement_allocation(
            teacher_id=teacher_id,
            salary_history=sh,
            ledger_entry=ledger_entry,
            settlement_type=settlement_type,
            amount=alloc,
            already_allocated=running_allocated,
        )
        db.add(settlement)
        existing_pairs.add((sh.id, ledger_entry.id))
        running_allocated = (running_allocated + alloc).quantize(
            TWO_DP, rounding=ROUND_HALF_UP
        )

        if settlement_type == SalarySettlementTypeEnum.PAYOUT.value:
            sh.paid_amount = (_q(sh.paid_amount) + alloc).quantize(
                TWO_DP, rounding=ROUND_HALF_UP
            )
            if paid_at_ts is not None:
                sh.paid_at = paid_at_ts
        elif settlement_type == SalarySettlementTypeEnum.MANUAL_DEDUCTION.value:
            sh.adjusted_amount = (_q(sh.adjusted_amount) + alloc).quantize(
                TWO_DP, rounding=ROUND_HALF_UP
            )
        else:
            raise HTTPException(
                status_code=400, detail=f"Unsupported settlement type: {settlement_type}"
            )

        sh.payout_status = compute_payout_status(
            sh.net_salary, sh.paid_amount, sh.adjusted_amount
        )
        allocated_history_ids.append(sh.id)
        remaining = (remaining - alloc).quantize(TWO_DP, rounding=ROUND_HALF_UP)
        if remaining <= _ZERO:
            break

    return (_q(max_amount) - remaining).quantize(
        TWO_DP, rounding=ROUND_HALF_UP
    ), allocated_history_ids


async def _load_locked_histories_and_pairs(
    db: AsyncSession, teacher_id: str
) -> tuple[list[SalaryHistory], set[tuple[int, int]]]:
    histories = list(
        (
            await db.execute(
                select(SalaryHistory)
                .where(SalaryHistory.teacher_id == teacher_id)
                .order_by(SalaryHistory.pay_period_end.asc(), SalaryHistory.id.asc())
                .execution_options(populate_existing=True)
                .with_for_update()
            )
        )
        .scalars()
        .all()
    )
    if not histories:
        return [], set()

    history_ids = [h.id for h in histories]
    pairs_rows = (
        await db.execute(
            select(
                SalaryHistorySettlement.salary_history_id,
                SalaryHistorySettlement.ledger_entry_id,
            ).where(SalaryHistorySettlement.salary_history_id.in_(history_ids))
        )
    ).all()
    existing_pairs = {(int(r[0]), int(r[1])) for r in pairs_rows}
    return histories, existing_pairs


async def _allocate_unallocated_manual_deductions_for_teacher(
    db: AsyncSession, teacher_id: str
) -> Decimal:
    """Carry forward any unallocated MANUAL DEDUCTION ledger amounts onto outstanding periods."""
    manual_deductions = list(
        (
            await db.execute(
                select(TeacherSalaryLedger)
                .where(
                    TeacherSalaryLedger.teacher_id == teacher_id,
                    TeacherSalaryLedger.transaction_type
                    == SalaryTransactionTypeEnum.DEDUCTION.value,
                    TeacherSalaryLedger.source == SalaryLedgerSourceEnum.MANUAL.value,
                )
                .order_by(
                    TeacherSalaryLedger.transaction_date.asc(),
                    TeacherSalaryLedger.id.asc(),
                )
                .execution_options(populate_existing=True)
                .with_for_update()
            )
        )
        .scalars()
        .all()
    )
    if not manual_deductions:
        return _ZERO

    ded_ids = [d.id for d in manual_deductions]
    alloc_rows = (
        await db.execute(
            select(
                SalaryHistorySettlement.ledger_entry_id,
                func.coalesce(func.sum(SalaryHistorySettlement.amount), 0),
            )
            .where(SalaryHistorySettlement.ledger_entry_id.in_(ded_ids))
            .group_by(SalaryHistorySettlement.ledger_entry_id)
        )
    ).all()
    allocated_by_ledger = {int(r[0]): _q(r[1]) for r in alloc_rows}

    pending_entries: list[tuple[TeacherSalaryLedger, Decimal]] = []
    for entry in manual_deductions:
        unallocated = (
            abs(_q(entry.amount)) - allocated_by_ledger.get(entry.id, _ZERO)
        ).quantize(TWO_DP, rounding=ROUND_HALF_UP)
        if unallocated > _ZERO:
            pending_entries.append((entry, unallocated))

    if not pending_entries:
        return _ZERO

    locked_histories, existing_pairs = await _load_locked_histories_and_pairs(db, teacher_id)
    if not locked_histories:
        return _ZERO

    total_newly_allocated = _ZERO
    for ded_entry, unallocated in pending_entries:
        allocated_amt, _ = await _allocate_ledger_fifo_to_histories(
            db,
            teacher_id=teacher_id,
            ledger_entry=ded_entry,
            settlement_type=SalarySettlementTypeEnum.MANUAL_DEDUCTION.value,
            max_amount=unallocated,
            locked_histories=locked_histories,
            existing_pairs=existing_pairs,
            already_allocated=allocated_by_ledger.get(ded_entry.id, _ZERO),
        )
        total_newly_allocated = (total_newly_allocated + allocated_amt).quantize(
            TWO_DP, rounding=ROUND_HALF_UP
        )
    return total_newly_allocated


class PayrollEngineService:
    @staticmethod
    def create_settlement_allocation(
        *,
        teacher_id: str,
        salary_history: SalaryHistory,
        ledger_entry: TeacherSalaryLedger,
        settlement_type: str,
        amount: Decimal,
        already_allocated: Decimal = _ZERO,
    ) -> SalaryHistorySettlement:
        """Validate ownership, settlement/ledger compatibility, and unallocated capacity."""
        tid = str(teacher_id)
        if str(salary_history.teacher_id) != tid or str(ledger_entry.teacher_id) != tid:
            raise HTTPException(
                status_code=400,
                detail="Cross-employee settlement reference rejected: employee IDs do not match.",
            )

        if settlement_type == SalarySettlementTypeEnum.PAYOUT.value:
            if (
                ledger_entry.transaction_type != SalaryTransactionTypeEnum.PAYOUT.value
                or ledger_entry.source != SalaryLedgerSourceEnum.PAYOUT.value
            ):
                raise HTTPException(
                    status_code=400,
                    detail=(
                        "PAYOUT settlement requires a ledger entry with "
                        "transaction_type='PAYOUT' and source='PAYOUT'."
                    ),
                )
        elif settlement_type == SalarySettlementTypeEnum.MANUAL_DEDUCTION.value:
            if (
                ledger_entry.transaction_type != SalaryTransactionTypeEnum.DEDUCTION.value
                or ledger_entry.source != SalaryLedgerSourceEnum.MANUAL.value
            ):
                raise HTTPException(
                    status_code=400,
                    detail=(
                        "MANUAL_DEDUCTION settlement requires a ledger entry with "
                        "transaction_type='DEDUCTION' and source='MANUAL'."
                    ),
                )
        else:
            raise HTTPException(
                status_code=400,
                detail=f"Unsupported settlement_type '{settlement_type}'.",
            )

        amt = _q(amount)
        if amt <= _ZERO:
            raise HTTPException(
                status_code=400,
                detail="Settlement allocation amount must be greater than zero.",
            )

        ledger_capacity = abs(_q(ledger_entry.amount))
        used = _q(already_allocated)
        if used < _ZERO:
            raise HTTPException(
                status_code=400,
                detail="Prior allocated amount cannot be negative.",
            )
        remaining_unallocated = (ledger_capacity - used).quantize(
            TWO_DP, rounding=ROUND_HALF_UP
        )
        if amt > remaining_unallocated:
            raise HTTPException(
                status_code=400,
                detail=(
                    f"Settlement allocation ({amt}) exceeds ledger entry's remaining "
                    f"unallocated amount ({remaining_unallocated})."
                ),
            )

        return SalaryHistorySettlement(
            teacher_id=tid,
            salary_history_id=salary_history.id,
            ledger_entry_id=ledger_entry.id,
            settlement_type=settlement_type,
            amount=amt,
        )

    @staticmethod
    async def process_monthly_payroll(
        db: AsyncSession,
        year: int,
        month: int,
        *,
        actor_user_id: Optional[str] = None,
    ) -> dict:
        if month < 1 or month > 12 or year < 2000 or year > 2100:
            raise HTTPException(status_code=400, detail="Invalid payroll year or month.")

        days_in_month = calendar.monthrange(year, month)[1]
        month_start = date(year, month, 1)
        pay_period_end = date(year, month, days_in_month)

        # Serialize concurrent monthly payroll runs on the exact billing period.
        lock_key = payroll_advisory_lock_key(year, month)
        await db.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": lock_key})

        teachers = list(
            (
                await db.execute(
                    select(Teacher)
                    .where(
                        Teacher.status.in_(
                            [TeacherStatusEnum.ACTIVE, TeacherStatusEnum.LEFT]
                        ),
                        Teacher.joining_date <= pay_period_end,
                        or_(
                            Teacher.leaving_date.is_(None),
                            Teacher.leaving_date >= month_start,
                        ),
                    )
                    .order_by(Teacher.id.asc())
                    .execution_options(populate_existing=True)
                    .with_for_update()
                )
            )
            .scalars()
            .all()
        )

        teacher_ids = [str(t.id) for t in teachers]
        existing_period_tids: set[str] = set()
        leaves_by_tid: dict[str, list[StaffLeave]] = {}
        att_by_tid: dict[str, dict[date, str]] = {}
        holiday_dates_by_target: dict[str, set[date]] = {"ALL": set(), "TEACHER": set()}

        if teacher_ids:
            existing_rows = (
                await db.execute(
                    select(SalaryHistory.teacher_id).where(
                        SalaryHistory.pay_period_end == pay_period_end,
                        SalaryHistory.teacher_id.in_(teacher_ids),
                    )
                )
            ).all()
            existing_period_tids = {str(r[0]) for r in existing_rows}

            holiday_rows = (
                await db.execute(
                    select(Holiday).where(
                        Holiday.start_date <= pay_period_end,
                        Holiday.end_date >= month_start,
                        Holiday.applicable_to.in_(["ALL", "TEACHER"]),
                    )
                )
            ).scalars().all()
            for h in holiday_rows:
                target = str(h.applicable_to)
                bucket = holiday_dates_by_target.setdefault(target, set())
                cur = max(month_start, h.start_date)
                end_h = min(pay_period_end, h.end_date)
                while cur <= end_h:
                    bucket.add(cur)
                    cur += timedelta(days=1)

            leave_rows = (
                await db.execute(
                    select(StaffLeave).where(
                        StaffLeave.teacher_id.in_(teacher_ids),
                        StaffLeave.status == "APPROVED",
                        StaffLeave.start_date <= pay_period_end,
                        StaffLeave.end_date >= month_start,
                    )
                )
            ).scalars().all()
            for lv in leave_rows:
                leaves_by_tid.setdefault(str(lv.teacher_id), []).append(lv)

            att_rows = (
                await db.execute(
                    select(TeacherAttendanceLog).where(
                        TeacherAttendanceLog.teacher_id.in_(teacher_ids),
                        TeacherAttendanceLog.attendance_date >= month_start,
                        TeacherAttendanceLog.attendance_date <= pay_period_end,
                    )
                )
            ).scalars().all()
            for log in att_rows:
                status_val = (
                    log.status.value
                    if hasattr(log.status, "value")
                    else str(log.status)
                )
                att_by_tid.setdefault(str(log.teacher_id), {})[
                    log.attendance_date
                ] = status_val

        processed_count = 0
        skipped_existing_count = 0
        skipped_ineligible_count = 0
        total_net_volume = _ZERO

        for teacher in teachers:
            tid = str(teacher.id)
            if tid in existing_period_tids:
                skipped_existing_count += 1
                continue

            applicable_holidays: set[date] = set()
            for target_code in applicable_holiday_targets_for_staff(teacher.staff_type):
                applicable_holidays.update(holiday_dates_by_target.get(target_code, set()))

            breakdown = calculate_employee_monthly_compensation(
                teacher=teacher,
                month_start=month_start,
                pay_period_end=pay_period_end,
                days_in_month=days_in_month,
                holiday_dates=applicable_holidays,
                approved_leaves=leaves_by_tid.get(tid, []),
                attendance_by_date=att_by_tid.get(tid, {}),
            )
            if breakdown is None:
                skipped_ineligible_count += 1
                continue

            initial_status = compute_payout_status(
                breakdown.net_salary, _ZERO, _ZERO
            )
            salary_log = SalaryHistory(
                teacher_id=tid,
                pay_period_end=pay_period_end,
                gross_salary=breakdown.gross_salary,
                total_deductions=breakdown.auto_deduction,
                net_salary=breakdown.net_salary,
                paid_amount=_ZERO,
                adjusted_amount=_ZERO,
                payout_status=initial_status,
            )
            db.add(salary_log)
            await db.flush()

            credit_entry = TeacherSalaryLedger(
                teacher_id=tid,
                transaction_type=SalaryTransactionTypeEnum.CREDIT_BASE.value,
                amount=breakdown.gross_salary,
                transaction_date=pay_period_end,
                salary_history_id=salary_log.id,
                source=SalaryLedgerSourceEnum.AUTO_PAYROLL.value,
                created_by_user_id=actor_user_id,
                description=(
                    f"Monthly base salary credit for {calendar.month_name[month]} {year} "
                    f"({breakdown.eligible_days}/{breakdown.days_in_month} eligible days)"
                ),
            )
            db.add(credit_entry)

            if breakdown.auto_deduction > _ZERO:
                ded_entry = TeacherSalaryLedger(
                    teacher_id=tid,
                    transaction_type=SalaryTransactionTypeEnum.DEDUCTION.value,
                    amount=-breakdown.auto_deduction,
                    transaction_date=pay_period_end,
                    salary_history_id=salary_log.id,
                    source=SalaryLedgerSourceEnum.AUTO_PAYROLL.value,
                    created_by_user_id=actor_user_id,
                    description=(
                        f"Auto leave/attendance deduction ({breakdown.unpaid_leave_days} unpaid leave, "
                        f"{breakdown.absent_days} absent, {breakdown.half_days} half-day = "
                        f"{breakdown.deduction_days} days @ {breakdown.per_day_display_rate}/day)"
                    ),
                )
                db.add(ded_entry)

            teacher.unpaid_salary_balance = (
                _q(teacher.unpaid_salary_balance)
                + breakdown.gross_salary
                - breakdown.auto_deduction
            ).quantize(TWO_DP, rounding=ROUND_HALF_UP)

            await db.flush()
            # Carry forward any previously posted unallocated MANUAL DEDUCTION entries FIFO
            # without deducting unpaid_salary_balance again.
            await _allocate_unallocated_manual_deductions_for_teacher(db, tid)

            processed_count += 1
            total_net_volume = (total_net_volume + breakdown.net_salary).quantize(
                TWO_DP, rounding=ROUND_HALF_UP
            )

        try:
            await db.commit()
        except IntegrityError as exc:
            await db.rollback()
            raise HTTPException(
                status_code=409,
                detail="Payroll period already exists due to a concurrent run.",
            ) from exc

        return {
            "billing_cycle": f"{calendar.month_name[month]} {year}",
            "pay_period_end": pay_period_end.isoformat(),
            "processed_records_count": processed_count,
            "skipped_existing_count": skipped_existing_count,
            "skipped_ineligible_count": skipped_ineligible_count,
            "total_net_volume": float(total_net_volume),
            "status": "Committed to Salary History Logs",
        }

    @staticmethod
    async def record_payout(
        db: AsyncSession,
        *,
        teacher_id: str,
        amount: Decimal,
        transaction_date: date,
        description: Optional[str] = None,
        actor_user_id: Optional[str] = None,
    ) -> TeacherSalaryLedger:
        payout_amount = _q(amount)
        if payout_amount <= _ZERO:
            raise HTTPException(
                status_code=400, detail="Payout amount must be greater than zero."
            )

        teacher = (
            await db.execute(
                select(Teacher)
                .where(Teacher.id == teacher_id)
                .execution_options(populate_existing=True)
                .with_for_update()
            )
        ).scalar_one_or_none()
        if not teacher:
            raise HTTPException(status_code=404, detail="Employee not found")

        if teacher.status not in (
            TeacherStatusEnum.ACTIVE,
            TeacherStatusEnum.LEFT,
            TeacherStatusEnum.SUSPENDED,
        ):
            raise HTTPException(
                status_code=400,
                detail=f"Cannot process payout for employee status '{teacher.status}'.",
            )

        available_balance = _q(teacher.unpaid_salary_balance)
        if available_balance <= _ZERO or payout_amount > available_balance:
            raise HTTPException(
                status_code=400,
                detail=(
                    f"Payout amount ({payout_amount}) exceeds available unpaid salary balance "
                    f"({available_balance})."
                ),
            )

        clean_desc = (
            description.strip()
            if isinstance(description, str) and description.strip()
            else "Salary payout"
        )
        payout_entry = TeacherSalaryLedger(
            teacher_id=teacher_id,
            transaction_type=SalaryTransactionTypeEnum.PAYOUT.value,
            amount=-payout_amount,
            transaction_date=transaction_date,
            description=clean_desc,
            source=SalaryLedgerSourceEnum.PAYOUT.value,
            created_by_user_id=actor_user_id,
        )
        db.add(payout_entry)
        await db.flush()

        locked_histories, existing_pairs = await _load_locked_histories_and_pairs(
            db, teacher_id
        )
        now_utc = datetime.now(timezone.utc)
        _, allocated_history_ids = await _allocate_ledger_fifo_to_histories(
            db,
            teacher_id=teacher_id,
            ledger_entry=payout_entry,
            settlement_type=SalarySettlementTypeEnum.PAYOUT.value,
            max_amount=payout_amount,
            locked_histories=locked_histories,
            existing_pairs=existing_pairs,
            paid_at_ts=now_utc,
        )
        if len(allocated_history_ids) == 1:
            payout_entry.salary_history_id = allocated_history_ids[0]

        teacher.unpaid_salary_balance = (available_balance - payout_amount).quantize(
            TWO_DP, rounding=ROUND_HALF_UP
        )

        await db.commit()
        await db.refresh(payout_entry)
        return payout_entry

    @staticmethod
    async def record_adjustment(
        db: AsyncSession,
        *,
        teacher_id: str,
        transaction_type: SalaryTransactionTypeEnum,
        amount: Decimal,
        transaction_date: date,
        description: Optional[str] = None,
        actor_user_id: Optional[str] = None,
    ) -> TeacherSalaryLedger:
        if transaction_type == SalaryTransactionTypeEnum.PAYOUT:
            raise HTTPException(
                status_code=400, detail="Use payout endpoint for payouts"
            )
        if transaction_type not in (
            SalaryTransactionTypeEnum.CREDIT_BASE,
            SalaryTransactionTypeEnum.BONUS,
            SalaryTransactionTypeEnum.DEDUCTION,
        ):
            raise HTTPException(
                status_code=400,
                detail=f"Unsupported adjustment type: {transaction_type}",
            )

        adj_amount = _q(amount)
        if adj_amount <= _ZERO:
            raise HTTPException(
                status_code=400, detail="Adjustment amount must be greater than zero."
            )

        teacher = (
            await db.execute(
                select(Teacher)
                .where(Teacher.id == teacher_id)
                .execution_options(populate_existing=True)
                .with_for_update()
            )
        ).scalar_one_or_none()
        if not teacher:
            raise HTTPException(status_code=404, detail="Employee not found")

        is_credit = transaction_type in (
            SalaryTransactionTypeEnum.CREDIT_BASE,
            SalaryTransactionTypeEnum.BONUS,
        )
        signed_amount = adj_amount if is_credit else -adj_amount
        clean_desc = (
            description.strip()
            if isinstance(description, str) and description.strip()
            else None
        )

        entry = TeacherSalaryLedger(
            teacher_id=teacher_id,
            transaction_type=transaction_type.value,
            amount=signed_amount,
            transaction_date=transaction_date,
            description=clean_desc,
            source=SalaryLedgerSourceEnum.MANUAL.value,
            created_by_user_id=actor_user_id,
        )
        db.add(entry)
        await db.flush()

        # Never clamp negative balances to zero.
        teacher.unpaid_salary_balance = (
            _q(teacher.unpaid_salary_balance) + signed_amount
        ).quantize(TWO_DP, rounding=ROUND_HALF_UP)

        if transaction_type == SalaryTransactionTypeEnum.DEDUCTION:
            locked_histories, existing_pairs = await _load_locked_histories_and_pairs(
                db, teacher_id
            )
            if locked_histories:
                _, allocated_history_ids = await _allocate_ledger_fifo_to_histories(
                    db,
                    teacher_id=teacher_id,
                    ledger_entry=entry,
                    settlement_type=SalarySettlementTypeEnum.MANUAL_DEDUCTION.value,
                    max_amount=adj_amount,
                    locked_histories=locked_histories,
                    existing_pairs=existing_pairs,
                )
                if len(allocated_history_ids) == 1:
                    entry.salary_history_id = allocated_history_ids[0]

        await db.commit()
        await db.refresh(entry)
        return entry

    @staticmethod
    async def verify_employee_financial_invariants(
        db: AsyncSession,
        teacher_id: str,
        *,
        opening_balance: Decimal = _ZERO,
        raise_on_error: bool = True,
    ) -> dict:
        """Read-only verification of Section 6/14 financial invariants for one employee.

        Parameters
        ----------
        opening_balance:
            Employee's `unpaid_salary_balance` at the Phase 4 cutover, which already
            reflects any pre-cutover `source='LEGACY'` ledger entries. Post-cutover
            balance is verified strictly as:
            `opening_balance + sum(signed non-LEGACY ledger movements)`.
        raise_on_error:
            When True (default), raises `AssertionError` containing the structured
            diagnostic report JSON if any invariant check fails. When False, returns
            the diagnostic report directly with `passed=False` and `violations=[...]`.
        """
        teacher = await db.get(Teacher, teacher_id)
        if not teacher:
            raise HTTPException(status_code=404, detail="Employee not found")

        ledger_rows = list(
            (
                await db.execute(
                    select(TeacherSalaryLedger)
                    .where(TeacherSalaryLedger.teacher_id == teacher_id)
                    .order_by(TeacherSalaryLedger.id.asc())
                )
            )
            .scalars()
            .all()
        )
        histories = list(
            (
                await db.execute(
                    select(SalaryHistory)
                    .where(SalaryHistory.teacher_id == teacher_id)
                    .order_by(SalaryHistory.pay_period_end.asc(), SalaryHistory.id.asc())
                )
            )
            .scalars()
            .all()
        )
        settlements = list(
            (
                await db.execute(
                    select(SalaryHistorySettlement)
                    .where(SalaryHistorySettlement.teacher_id == teacher_id)
                    .order_by(SalaryHistorySettlement.id.asc())
                )
            )
            .scalars()
            .all()
        )

        violations: list[str] = []

        # Exclude source='LEGACY' rows because `opening_balance` already captures
        # the employee's Phase 4 cutover balance produced by historical rows.
        non_legacy_ledger_sum = sum(
            (
                _q(r.amount)
                for r in ledger_rows
                if r.source != SalaryLedgerSourceEnum.LEGACY.value
            ),
            _ZERO,
        ).quantize(TWO_DP, rounding=ROUND_HALF_UP)
        legacy_rows_count = sum(
            1 for r in ledger_rows if r.source == SalaryLedgerSourceEnum.LEGACY.value
        )
        expected_balance = (_q(opening_balance) + non_legacy_ledger_sum).quantize(
            TWO_DP, rounding=ROUND_HALF_UP
        )
        actual_balance = _q(teacher.unpaid_salary_balance)
        if actual_balance != expected_balance:
            violations.append(
                f"Balance invariant mismatch: actual={actual_balance} != expected={expected_balance} "
                f"(opening={_q(opening_balance)}, non_legacy_sum={non_legacy_ledger_sum})"
            )

        histories_by_id = {h.id: h for h in histories}
        ledger_by_id = {r.id: r for r in ledger_rows}
        for entry in ledger_rows:
            if entry.salary_history_id is not None:
                linked_hist = histories_by_id.get(entry.salary_history_id)
                if linked_hist is None or str(linked_hist.teacher_id) != teacher_id:
                    violations.append(
                        f"Ledger entry {entry.id} references invalid or cross-employee "
                        f"salary_history_id={entry.salary_history_id}"
                    )

        payout_sum_by_h: dict[int, Decimal] = {}
        ded_sum_by_h: dict[int, Decimal] = {}
        alloc_sum_by_ledger: dict[int, Decimal] = {}
        seen_pairs: set[tuple[int, int]] = set()

        for s in settlements:
            pair = (s.salary_history_id, s.ledger_entry_id)
            if pair in seen_pairs:
                violations.append(
                    f"Duplicate settlement allocation pair (salary_history_id={s.salary_history_id}, "
                    f"ledger_entry_id={s.ledger_entry_id})"
                )
            seen_pairs.add(pair)

            if str(s.teacher_id) != teacher_id:
                violations.append(
                    f"Settlement {s.id} has mismatched teacher_id={s.teacher_id} != {teacher_id}"
                )
            sh = histories_by_id.get(s.salary_history_id)
            if sh is None or str(sh.teacher_id) != teacher_id:
                violations.append(
                    f"Settlement {s.id} references missing/cross-employee salary_history_id={s.salary_history_id}"
                )
            led = ledger_by_id.get(s.ledger_entry_id)
            if led is None or str(led.teacher_id) != teacher_id:
                violations.append(
                    f"Settlement {s.id} references missing/cross-employee ledger_entry_id={s.ledger_entry_id}"
                )
                continue

            if s.settlement_type == SalarySettlementTypeEnum.PAYOUT.value:
                if (
                    led.transaction_type != SalaryTransactionTypeEnum.PAYOUT.value
                    or led.source != SalaryLedgerSourceEnum.PAYOUT.value
                ):
                    violations.append(
                        f"PAYOUT settlement {s.id} points to incompatible ledger {led.id} "
                        f"(transaction_type={led.transaction_type}, source={led.source})"
                    )
            elif s.settlement_type == SalarySettlementTypeEnum.MANUAL_DEDUCTION.value:
                if (
                    led.transaction_type != SalaryTransactionTypeEnum.DEDUCTION.value
                    or led.source != SalaryLedgerSourceEnum.MANUAL.value
                ):
                    violations.append(
                        f"MANUAL_DEDUCTION settlement {s.id} points to incompatible ledger {led.id} "
                        f"(transaction_type={led.transaction_type}, source={led.source})"
                    )
            else:
                violations.append(f"Settlement {s.id} has unsupported settlement_type={s.settlement_type}")

            amt = _q(s.amount)
            alloc_sum_by_ledger[s.ledger_entry_id] = (
                alloc_sum_by_ledger.get(s.ledger_entry_id, _ZERO) + amt
            ).quantize(TWO_DP, rounding=ROUND_HALF_UP)
            if s.settlement_type == SalarySettlementTypeEnum.PAYOUT.value:
                payout_sum_by_h[s.salary_history_id] = (
                    payout_sum_by_h.get(s.salary_history_id, _ZERO) + amt
                ).quantize(TWO_DP, rounding=ROUND_HALF_UP)
            elif s.settlement_type == SalarySettlementTypeEnum.MANUAL_DEDUCTION.value:
                ded_sum_by_h[s.salary_history_id] = (
                    ded_sum_by_h.get(s.salary_history_id, _ZERO) + amt
                ).quantize(TWO_DP, rounding=ROUND_HALF_UP)

        for lid, total_alloc in alloc_sum_by_ledger.items():
            led = ledger_by_id.get(lid)
            if led is None:
                continue
            ledger_capacity = abs(_q(led.amount))
            if total_alloc > ledger_capacity:
                violations.append(
                    f"Aggregate settlement allocation {total_alloc} exceeds ledger {lid} "
                    f"capacity {ledger_capacity}"
                )

        unallocated_ledger: list[dict] = []
        for entry in ledger_rows:
            if entry.transaction_type in (
                SalaryTransactionTypeEnum.PAYOUT.value,
                SalaryTransactionTypeEnum.DEDUCTION.value,
            ) and entry.source in (
                SalaryLedgerSourceEnum.PAYOUT.value,
                SalaryLedgerSourceEnum.MANUAL.value,
            ):
                alloc = alloc_sum_by_ledger.get(entry.id, _ZERO)
                rem = (abs(_q(entry.amount)) - alloc).quantize(
                    TWO_DP, rounding=ROUND_HALF_UP
                )
                if rem < _ZERO:
                    violations.append(
                        f"Negative unallocated remainder {rem} on ledger {entry.id}"
                    )
                elif rem > _ZERO:
                    unallocated_ledger.append(
                        {
                            "ledger_entry_id": entry.id,
                            "transaction_type": entry.transaction_type,
                            "source": entry.source,
                            "total_amount": str(abs(_q(entry.amount))),
                            "allocated_amount": str(alloc),
                            "unallocated_amount": str(rem),
                        }
                    )

        period_checks = []
        for h in histories:
            net = _q(h.net_salary)
            paid = _q(h.paid_amount)
            adj = _q(h.adjusted_amount)
            settled_payout = payout_sum_by_h.get(h.id, _ZERO)
            settled_ded = ded_sum_by_h.get(h.id, _ZERO)
            expected_status = compute_payout_status(net, paid, adj)

            if paid != settled_payout:
                violations.append(
                    f"SalaryHistory {h.id} paid_amount ({paid}) != Sum(PAYOUT settlements) ({settled_payout})"
                )
            if adj != settled_ded:
                violations.append(
                    f"SalaryHistory {h.id} adjusted_amount ({adj}) != Sum(MANUAL_DEDUCTION settlements) ({settled_ded})"
                )
            if (paid + adj) > max(_ZERO, net):
                violations.append(
                    f"SalaryHistory {h.id} settled ({paid + adj}) > max(0, net_salary) ({max(_ZERO, net)})"
                )
            if h.payout_status != expected_status:
                violations.append(
                    f"SalaryHistory {h.id} payout_status '{h.payout_status}' != expected '{expected_status}'"
                )

            period_checks.append(
                {
                    "salary_history_id": h.id,
                    "pay_period_end": h.pay_period_end.isoformat(),
                    "gross_salary": str(_q(h.gross_salary)),
                    "total_deductions": str(_q(h.total_deductions)),
                    "net_salary": str(net),
                    "paid_amount": str(paid),
                    "adjusted_amount": str(adj),
                    "settled_payout_sum": str(settled_payout),
                    "settled_deduction_sum": str(settled_ded),
                    "outstanding": str((net - paid - adj).quantize(TWO_DP, rounding=ROUND_HALF_UP)),
                    "payout_status": h.payout_status,
                    "expected_payout_status": expected_status,
                }
            )

        report = {
            "passed": len(violations) == 0,
            "violations": violations,
            "teacher_id": teacher_id,
            "employee_code": teacher.employee_code,
            "employee_name": format_full_name(teacher.first_name, teacher.last_name),
            "opening_balance": str(_q(opening_balance)),
            "non_legacy_ledger_sum": str(non_legacy_ledger_sum),
            "actual_balance": str(actual_balance),
            "expected_balance": str(expected_balance),
            "legacy_rows_count": legacy_rows_count,
            "periods": period_checks,
            "unallocated_ledger": unallocated_ledger,
        }
        if raise_on_error and violations:
            raise AssertionError(
                f"Financial invariant violations for {teacher.employee_code} ({teacher_id}): "
                f"{json.dumps(report, indent=2)}"
            )
        return report
