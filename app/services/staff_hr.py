"""Shared HR service helpers for common staff attendance, holidays, leave, and salary reads.

All TEACHING and NON_TEACHING employees share the `teachers` registry,
`teacher_attendance_logs`, `staff_leaves`, and read-only salary ledgers.
"""
from datetime import date, datetime, timezone
from decimal import Decimal, ROUND_HALF_UP
from typing import Iterable, List, Optional

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.accounting import (
    SalaryHistory,
    SalaryTransactionTypeEnum,
    TeacherSalaryLedger,
)
from app.models.attendance import TeacherAttendanceLog, TeacherAttendanceStateEnum
from app.models.holiday import Holiday, HolidayTargetEnum
from app.models.operations import StaffLeave
from app.models.user import StaffTypeEnum, Teacher, TeacherStatusEnum
from app.schemas.accounting import TeacherMySalarySummaryResponse
from app.schemas.attendance import (
    EmployeeAttendanceStatsItem,
    StaffLeaveAdminResponse,
    TeacherAttendanceResponse,
    TeacherAttendanceSummaryResponse,
)
from app.schemas.user import format_full_name

VALID_LEAVE_STATUSES = frozenset({"PENDING", "APPROVED", "REJECTED", "CANCELLED"})
REVIEW_ALLOWED_TARGET_STATUSES = frozenset({"APPROVED", "REJECTED"})
KNOWN_LEAVE_PAY_DEFAULTS: dict[str, bool] = {
    "CASUAL": True,
    "SICK": True,
    "ANNUAL": True,
    "EARNED": True,
    "UNPAID": False,
}


def normalize_leave_type(leave_type: str) -> str:
    """Normalize leave_type via trim + uppercase and validate database column bounds."""
    clean_type = (leave_type or "").strip().upper()
    if len(clean_type) < 2:
        raise HTTPException(status_code=400, detail="leave_type must be at least 2 characters.")
    if len(clean_type) > 30:
        raise HTTPException(status_code=400, detail="leave_type cannot exceed 30 characters.")
    return clean_type


def resolve_default_leave_is_paid(leave_type: str) -> bool:
    """Determine backend default is_paid classification from normalized leave_type."""
    clean_type = (leave_type or "").strip().upper()
    return KNOWN_LEAVE_PAY_DEFAULTS.get(clean_type, True)


def applicable_holiday_targets_for_staff(staff_type: str) -> list[str]:
    """TEACHING staff are blocked by TEACHER + ALL holidays; NON_TEACHING by ALL only."""
    if staff_type == StaffTypeEnum.TEACHING.value:
        return [HolidayTargetEnum.TEACHER.value, HolidayTargetEnum.ALL.value]
    return [HolidayTargetEnum.ALL.value]


async def get_blocking_holiday(
    db: AsyncSession,
    attendance_date: date,
    staff_type: str,
) -> Optional[Holiday]:
    """Return the first holiday on `attendance_date` applicable to `staff_type`, if any."""
    targets = applicable_holiday_targets_for_staff(staff_type)
    result = await db.execute(
        select(Holiday)
        .where(
            Holiday.start_date <= attendance_date,
            Holiday.end_date >= attendance_date,
            Holiday.applicable_to.in_(targets),
        )
        .order_by(Holiday.id.asc())
    )
    return result.scalars().first()


async def list_holidays_for_staff_type(
    db: AsyncSession,
    staff_type: str,
    academic_session_id: Optional[int] = None,
) -> List[Holiday]:
    targets = applicable_holiday_targets_for_staff(staff_type)
    query = select(Holiday).where(Holiday.applicable_to.in_(targets))
    if academic_session_id is not None:
        query = query.where(Holiday.academic_session_id == academic_session_id)
    return list((await db.execute(query.order_by(Holiday.start_date.asc()))).scalars().all())


def validate_employee_for_attendance(teacher: Teacher, attendance_date: date) -> None:
    """Enforce employment status and joining/leaving window for attendance writes."""
    emp_name = format_full_name(teacher.first_name, teacher.last_name)
    if teacher.status == TeacherStatusEnum.LEFT:
        raise HTTPException(
            status_code=400,
            detail=f"Employee {emp_name} has status LEFT and cannot have attendance marked.",
        )
    if attendance_date < teacher.joining_date or (
        teacher.leaving_date and attendance_date > teacher.leaving_date
    ):
        raise HTTPException(
            status_code=400,
            detail=(
                f"Attendance date for {emp_name} must be within their appointment period "
                "(joining_date to leaving_date)."
            ),
        )


def serialize_attendance_log(
    log: TeacherAttendanceLog,
    teacher: Optional[Teacher] = None,
) -> TeacherAttendanceResponse:
    return TeacherAttendanceResponse(
        id=log.id,
        teacher_id=str(log.teacher_id),
        attendance_date=log.attendance_date,
        status=log.status,
        remarks=log.remarks,
        employee_code=teacher.employee_code if teacher else None,
        employee_name=format_full_name(teacher.first_name, teacher.last_name) if teacher else None,
        staff_type=teacher.staff_type if teacher else None,
        designation=teacher.designation if teacher else None,
    )


def summarize_attendance_counts(logs: Iterable[TeacherAttendanceLog]) -> dict:
    log_list = list(logs)
    return {
        "total_days": len(log_list),
        "present": sum(1 for l in log_list if l.status == TeacherAttendanceStateEnum.PRESENT.value),
        "absent": sum(1 for l in log_list if l.status == TeacherAttendanceStateEnum.ABSENT.value),
        "late": sum(1 for l in log_list if l.status == TeacherAttendanceStateEnum.LATE.value),
        "excused": sum(1 for l in log_list if l.status == TeacherAttendanceStateEnum.EXCUSED.value),
        "half_day": sum(1 for l in log_list if l.status == TeacherAttendanceStateEnum.HALF_DAY.value),
    }


def _attendance_percentage(present: int, late: int, half_day: int, total: int) -> float:
    if total <= 0:
        return 0.0
    effective = present + late + (0.5 * half_day)
    return round((effective / total) * 100.0, 2)


def build_admin_attendance_summary(
    rows: List[tuple[TeacherAttendanceLog, Teacher]],
) -> TeacherAttendanceSummaryResponse:
    counts = summarize_attendance_counts(log for log, _ in rows)
    total = counts["total_days"]
    grouped: dict[str, tuple[Teacher, list[TeacherAttendanceLog]]] = {}
    for log, teacher in rows:
        tid = str(teacher.id)
        if tid not in grouped:
            grouped[tid] = (teacher, [])
        grouped[tid][1].append(log)

    by_employee: list[EmployeeAttendanceStatsItem] = []
    for tid, (teacher, emp_logs) in grouped.items():
        c = summarize_attendance_counts(emp_logs)
        t_rec = c["total_days"]
        by_employee.append(
            EmployeeAttendanceStatsItem(
                teacher_id=tid,
                employee_code=teacher.employee_code,
                employee_name=format_full_name(teacher.first_name, teacher.last_name),
                staff_type=teacher.staff_type,
                designation=teacher.designation,
                total_records=t_rec,
                present=c["present"],
                absent=c["absent"],
                late=c["late"],
                excused=c["excused"],
                half_day=c["half_day"],
                attendance_percentage=_attendance_percentage(
                    c["present"], c["late"], c["half_day"], t_rec
                ),
            )
        )

    return TeacherAttendanceSummaryResponse(
        total_records=total,
        present=counts["present"],
        absent=counts["absent"],
        late=counts["late"],
        excused=counts["excused"],
        half_day=counts["half_day"],
        attendance_percentage=_attendance_percentage(
            counts["present"], counts["late"], counts["half_day"], total
        ),
        by_employee=by_employee,
    )


async def get_employee_attendance_history(
    db: AsyncSession,
    teacher: Teacher,
    start_date: Optional[date] = None,
    end_date: Optional[date] = None,
) -> dict:
    if start_date and end_date and end_date < start_date:
        raise HTTPException(status_code=400, detail="end_date cannot be before start_date")

    query = select(TeacherAttendanceLog).where(
        TeacherAttendanceLog.teacher_id == str(teacher.id),
        TeacherAttendanceLog.attendance_date >= teacher.joining_date,
    )
    if teacher.leaving_date:
        query = query.where(TeacherAttendanceLog.attendance_date <= teacher.leaving_date)
    if start_date:
        query = query.where(TeacherAttendanceLog.attendance_date >= start_date)
    if end_date:
        query = query.where(TeacherAttendanceLog.attendance_date <= end_date)

    logs = list(
        (await db.execute(query.order_by(TeacherAttendanceLog.attendance_date.desc()))).scalars().all()
    )
    return {
        "teacher_id": str(teacher.id),
        "employee_code": teacher.employee_code,
        "staff_type": teacher.staff_type,
        "designation": teacher.designation,
        "summary": summarize_attendance_counts(logs),
        "records": [serialize_attendance_log(log, teacher) for log in logs],
    }


def validate_leave_eligibility_and_dates(
    teacher: Teacher,
    start_date: date,
    end_date: date,
) -> None:
    emp_name = format_full_name(teacher.first_name, teacher.last_name)
    if teacher.status == TeacherStatusEnum.LEFT:
        raise HTTPException(
            status_code=400,
            detail=f"Employee {emp_name} has status LEFT and is not eligible for leave.",
        )
    if end_date < start_date:
        raise HTTPException(status_code=400, detail="end_date cannot be before start_date")
    if start_date < teacher.joining_date or (
        teacher.leaving_date and end_date > teacher.leaving_date
    ):
        raise HTTPException(
            status_code=400,
            detail="Leave dates must fall within the employee's appointment period (joining_date to leaving_date).",
        )


async def ensure_no_overlapping_leave(
    db: AsyncSession,
    teacher_id: str,
    start_date: date,
    end_date: date,
    *,
    exclude_leave_id: Optional[int] = None,
    statuses: tuple[str, ...] = ("PENDING", "APPROVED"),
) -> None:
    query = select(StaffLeave).where(
        StaffLeave.teacher_id == teacher_id,
        StaffLeave.status.in_(list(statuses)),
        StaffLeave.start_date <= end_date,
        StaffLeave.end_date >= start_date,
    )
    if exclude_leave_id is not None:
        query = query.where(StaffLeave.id != exclude_leave_id)
    overlap = (await db.execute(query.limit(1))).scalar_one_or_none()
    if overlap:
        raise HTTPException(
            status_code=400,
            detail="An overlapping pending or approved leave already exists for these dates.",
        )


async def create_leave_request(
    db: AsyncSession,
    *,
    teacher: Teacher,
    leave_type: str,
    start_date: date,
    end_date: date,
    reason: Optional[str],
    initial_status: str = "PENDING",
) -> StaffLeave:
    norm_status = (initial_status or "PENDING").strip().upper()
    if norm_status != "PENDING":
        raise HTTPException(
            status_code=400,
            detail="New leave requests must start in PENDING status.",
        )
    clean_type = normalize_leave_type(leave_type)
    is_paid = resolve_default_leave_is_paid(clean_type)

    validate_leave_eligibility_and_dates(teacher, start_date, end_date)
    await ensure_no_overlapping_leave(db, str(teacher.id), start_date, end_date)

    clean_reason = reason.strip() if isinstance(reason, str) and reason.strip() else None
    leave = StaffLeave(
        teacher_id=str(teacher.id),
        leave_type=clean_type,
        start_date=start_date,
        end_date=end_date,
        reason=clean_reason,
        status="PENDING",
        is_paid=is_paid,
    )
    db.add(leave)
    await db.commit()
    await db.refresh(leave)
    return leave


async def list_employee_leaves(
    db: AsyncSession,
    teacher: Teacher,
    status_filter: Optional[str] = None,
) -> List[StaffLeave]:
    query = select(StaffLeave).where(StaffLeave.teacher_id == str(teacher.id))
    if status_filter:
        norm = status_filter.strip().upper()
        if norm not in VALID_LEAVE_STATUSES:
            raise HTTPException(
                status_code=400,
                detail=f"Invalid leave status '{status_filter}'. Allowed: {', '.join(sorted(VALID_LEAVE_STATUSES))}.",
            )
        query = query.where(StaffLeave.status == norm)
    return list(
        (await db.execute(query.order_by(StaffLeave.start_date.desc(), StaffLeave.id.desc()))).scalars().all()
    )


async def _cancel_pending_leave_row(
    db: AsyncSession,
    *,
    leave_id: int,
    cancelled_by_user_id: Optional[str] = None,
    owner_teacher_id: Optional[str] = None,
) -> StaffLeave:
    """Cancel a PENDING StaffLeave row without deleting it from historical records."""
    leave = (
        await db.execute(
            select(StaffLeave).where(StaffLeave.id == leave_id).with_for_update()
        )
    ).scalar_one_or_none()
    if not leave or (owner_teacher_id is not None and str(leave.teacher_id) != owner_teacher_id):
        raise HTTPException(status_code=404, detail="Leave request not found")
    if leave.status != "PENDING":
        raise HTTPException(
            status_code=400,
            detail=f"Only PENDING leave requests can be cancelled (current status: {leave.status}).",
        )
    leave.status = "CANCELLED"
    leave.cancelled_by_user_id = str(cancelled_by_user_id) if cancelled_by_user_id else None
    leave.cancelled_at = datetime.now(timezone.utc)
    await db.commit()
    await db.refresh(leave)
    return leave


async def cancel_employee_leave(
    db: AsyncSession,
    *,
    teacher: Teacher,
    leave_id: int,
    cancelled_by_user_id: Optional[str] = None,
) -> StaffLeave:
    actor_user_id = str(cancelled_by_user_id) if cancelled_by_user_id else str(teacher.id)
    return await _cancel_pending_leave_row(
        db,
        leave_id=leave_id,
        cancelled_by_user_id=actor_user_id,
        owner_teacher_id=str(teacher.id),
    )


async def cancel_admin_leave(
    db: AsyncSession,
    *,
    leave_id: int,
    cancelled_by_user_id: Optional[str] = None,
) -> tuple[StaffLeave, Optional[Teacher]]:
    leave = await _cancel_pending_leave_row(
        db,
        leave_id=leave_id,
        cancelled_by_user_id=cancelled_by_user_id,
        owner_teacher_id=None,
    )
    teacher = await db.get(Teacher, str(leave.teacher_id))
    return leave, teacher


async def review_employee_leave(
    db: AsyncSession,
    *,
    leave_id: int,
    target_status: str,
    reviewed_by_user_id: Optional[str] = None,
    is_paid: Optional[bool] = None,
) -> tuple[StaffLeave, Optional[Teacher]]:
    norm_target = (target_status or "").strip().upper()
    if norm_target not in REVIEW_ALLOWED_TARGET_STATUSES:
        raise HTTPException(
            status_code=400,
            detail=(
                "Admin leave review only permits transitioning PENDING requests to "
                "APPROVED or REJECTED; CANCELLED is employee-only."
            ),
        )

    leave = (
        await db.execute(
            select(StaffLeave).where(StaffLeave.id == leave_id).with_for_update()
        )
    ).scalar_one_or_none()
    if not leave:
        raise HTTPException(status_code=404, detail="Leave request not found")

    if leave.status != "PENDING":
        raise HTTPException(
            status_code=400,
            detail=f"Cannot transition leave from finalized status '{leave.status}' to '{norm_target}'.",
        )

    teacher = await db.get(Teacher, str(leave.teacher_id))
    if norm_target == "APPROVED":
        if not teacher:
            raise HTTPException(status_code=404, detail="Employee not found for leave request")
        validate_leave_eligibility_and_dates(teacher, leave.start_date, leave.end_date)
        await ensure_no_overlapping_leave(
            db,
            str(teacher.id),
            leave.start_date,
            leave.end_date,
            exclude_leave_id=leave.id,
            statuses=("APPROVED",),
        )

    leave.status = norm_target
    leave.reviewed_by_user_id = str(reviewed_by_user_id) if reviewed_by_user_id else None
    leave.reviewed_at = datetime.now(timezone.utc)
    if is_paid is not None:
        leave.is_paid = bool(is_paid)
    await db.commit()
    await db.refresh(leave)
    return leave, teacher


def serialize_admin_leave(
    leave: StaffLeave,
    teacher: Optional[Teacher] = None,
) -> StaffLeaveAdminResponse:
    return StaffLeaveAdminResponse(
        id=leave.id,
        teacher_id=str(leave.teacher_id),
        leave_type=leave.leave_type,
        start_date=leave.start_date,
        end_date=leave.end_date,
        reason=leave.reason,
        status=leave.status,
        is_paid=leave.is_paid,
        reviewed_by_user_id=str(leave.reviewed_by_user_id) if leave.reviewed_by_user_id else None,
        reviewed_at=leave.reviewed_at,
        cancelled_by_user_id=str(leave.cancelled_by_user_id) if leave.cancelled_by_user_id else None,
        cancelled_at=leave.cancelled_at,
        employee_code=teacher.employee_code if teacher else None,
        employee_name=format_full_name(teacher.first_name, teacher.last_name) if teacher else None,
        staff_type=teacher.staff_type if teacher else None,
        designation=teacher.designation if teacher else None,
    )


async def get_employee_salary_history(
    db: AsyncSession,
    teacher: Teacher,
) -> TeacherMySalarySummaryResponse:
    """Read-only summary of salary ledger entries and finalized salary periods for one employee."""
    tid = str(teacher.id)

    ledger_rows = (
        await db.execute(
            select(TeacherSalaryLedger)
            .where(TeacherSalaryLedger.teacher_id == tid)
            .order_by(TeacherSalaryLedger.transaction_date.desc(), TeacherSalaryLedger.id.desc())
        )
    ).scalars().all()

    history_rows = (
        await db.execute(
            select(SalaryHistory)
            .where(SalaryHistory.teacher_id == tid)
            .order_by(SalaryHistory.pay_period_end.desc())
        )
    ).scalars().all()

    total_credited = sum(
        (
            Decimal(str(r.amount))
            for r in ledger_rows
            if r.transaction_type in (SalaryTransactionTypeEnum.CREDIT_BASE.value, SalaryTransactionTypeEnum.BONUS.value)
        ),
        Decimal("0.00"),
    ).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    total_deductions = sum(
        (
            abs(Decimal(str(r.amount)))
            for r in ledger_rows
            if r.transaction_type == SalaryTransactionTypeEnum.DEDUCTION.value
        ),
        Decimal("0.00"),
    ).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    total_paid_out = sum(
        (
            abs(Decimal(str(r.amount)))
            for r in ledger_rows
            if r.transaction_type == SalaryTransactionTypeEnum.PAYOUT.value
        ),
        Decimal("0.00"),
    ).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

    return TeacherMySalarySummaryResponse(
        teacher_id=tid,
        employee_code=teacher.employee_code,
        teacher_name=format_full_name(teacher.first_name, teacher.last_name),
        base_salary=float(Decimal(str(teacher.base_salary)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)),
        per_day_leave_deduction=(
            float(Decimal(str(teacher.per_day_leave_deduction)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))
            if teacher.per_day_leave_deduction is not None
            else None
        ),
        unpaid_salary_balance=float(
            Decimal(str(teacher.unpaid_salary_balance or Decimal("0.00"))).quantize(
                Decimal("0.01"), rounding=ROUND_HALF_UP
            )
        ),
        total_credited=float(total_credited),
        total_deductions=float(total_deductions),
        total_paid_out=float(total_paid_out),
        ledger_transactions=ledger_rows,
        salary_periods=history_rows,
    )


async def analyze_leave_classification_backfill(db: AsyncSession) -> dict:
    """Read-only report of existing staff_leaves classification and unknown leave_types."""
    rows = (
        await db.execute(select(StaffLeave).order_by(StaffLeave.id.asc()))
    ).scalars().all()

    counts_by_type: dict[str, dict] = {}
    unknown_by_type: dict[str, list[dict]] = {}
    pending_known_backfill_total = 0

    for row in rows:
        norm_type = (row.leave_type or "").strip().upper()
        is_known = norm_type in KNOWN_LEAVE_PAY_DEFAULTS
        expected_paid = KNOWN_LEAVE_PAY_DEFAULTS.get(norm_type)

        bucket = counts_by_type.setdefault(
            norm_type,
            {
                "total": 0,
                "is_known_type": is_known,
                "expected_is_paid": expected_paid,
                "currently_paid": 0,
                "currently_unpaid": 0,
                "pending_backfill_count": 0,
            },
        )
        bucket["total"] += 1
        if row.is_paid:
            bucket["currently_paid"] += 1
        else:
            bucket["currently_unpaid"] += 1

        if is_known:
            is_unreviewed = row.reviewed_by_user_id is None and row.reviewed_at is None
            if is_unreviewed and row.is_paid != expected_paid:
                bucket["pending_backfill_count"] += 1
                pending_known_backfill_total += 1
        else:
            unknown_by_type.setdefault(norm_type, []).append(
                {
                    "id": row.id,
                    "teacher_id": str(row.teacher_id),
                    "leave_type": row.leave_type,
                    "status": row.status,
                    "start_date": row.start_date.isoformat(),
                    "end_date": row.end_date.isoformat(),
                    "is_paid": row.is_paid,
                }
            )

    unknown_leave_types = [
        {
            "normalized_leave_type": norm_type,
            "count": len(items),
            "row_ids": [item["id"] for item in items],
            "rows": items,
        }
        for norm_type, items in sorted(unknown_by_type.items())
    ]

    return {
        "total_rows": len(rows),
        "known_defaults": dict(KNOWN_LEAVE_PAY_DEFAULTS),
        "counts_by_normalized_type": counts_by_type,
        "pending_known_backfill_total": pending_known_backfill_total,
        "unknown_leave_types": unknown_leave_types,
    }
