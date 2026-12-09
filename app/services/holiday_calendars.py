"""Service helpers for Role-Based Holiday Calendars, STAFF holiday links,
and transactional employee holiday-calendar assignments (Phase 5B).
"""
from datetime import date, timedelta
from typing import List, Optional, Sequence

from fastapi import HTTPException
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.holiday import (
    Holiday,
    HolidayCalendar,
    HolidayCalendarEntry,
    HolidayCalendarTargetEnum,
    HolidayTargetEnum,
)
from app.models.user import StaffTypeEnum, Teacher, TeacherStatusEnum
from app.schemas.holiday import (
    EmployeeHolidayCalendarAssignmentResponse,
    HolidayCalendarCreate,
    HolidayCalendarDetailResponse,
    HolidayCalendarSummaryResponse,
    HolidayCalendarUpdate,
    HolidayResponse,
)
from app.schemas.user import format_full_name


def ensure_calendar_compatible_with_staff_type(
    calendar: HolidayCalendar,
    staff_type: str,
) -> None:
    """Validate that a HolidayCalendar's target_staff_type accommodates `staff_type`."""
    cal_target = (
        calendar.target_staff_type.value
        if hasattr(calendar.target_staff_type, "value")
        else str(calendar.target_staff_type)
    )
    emp_type = staff_type.value if hasattr(staff_type, "value") else str(staff_type)
    if cal_target == HolidayCalendarTargetEnum.ANY.value:
        return
    if cal_target != emp_type:
        raise HTTPException(
            status_code=400,
            detail=(
                f"Holiday calendar '{calendar.code}' targets {cal_target} staff and cannot "
                f"be used for {emp_type} employees."
            ),
        )


def serialize_employee_calendar_assignment(
    teacher: Teacher,
    calendar: Optional[HolidayCalendar],
) -> EmployeeHolidayCalendarAssignmentResponse:
    staff_type_val = (
        teacher.staff_type.value
        if hasattr(teacher.staff_type, "value")
        else str(teacher.staff_type)
    )
    return EmployeeHolidayCalendarAssignmentResponse(
        employee_id=str(teacher.id),
        employee_code=teacher.employee_code,
        employee_name=format_full_name(teacher.first_name, teacher.last_name),
        staff_type=staff_type_val,
        designation=teacher.designation,
        holiday_calendar_id=calendar.id if calendar else None,
        calendar_code=calendar.code if calendar else None,
        calendar_name=calendar.name if calendar else None,
        calendar_target_staff_type=calendar.target_staff_type if calendar else None,
        calendar_is_active=calendar.is_active if calendar else None,
        assignment_status=(
            "ASSIGNED" if calendar is not None else "UNASSIGNED_LEGACY_FALLBACK"
        ),
    )


async def _calendar_counts(
    db: AsyncSession, calendar_ids: list[int]
) -> tuple[dict[int, int], dict[int, int]]:
    if not calendar_ids:
        return {}, {}
    emp_rows = (
        await db.execute(
            select(Teacher.holiday_calendar_id, func.count(Teacher.id))
            .where(Teacher.holiday_calendar_id.in_(calendar_ids))
            .group_by(Teacher.holiday_calendar_id)
        )
    ).all()
    hol_rows = (
        await db.execute(
            select(
                HolidayCalendarEntry.calendar_id,
                func.count(HolidayCalendarEntry.holiday_id),
            )
            .where(HolidayCalendarEntry.calendar_id.in_(calendar_ids))
            .group_by(HolidayCalendarEntry.calendar_id)
        )
    ).all()
    return (
        {int(cid): int(cnt) for cid, cnt in emp_rows if cid is not None},
        {int(cid): int(cnt) for cid, cnt in hol_rows if cid is not None},
    )


async def build_calendar_detail(
    db: AsyncSession, calendar: HolidayCalendar
) -> HolidayCalendarDetailResponse:
    emp_counts, _ = await _calendar_counts(db, [calendar.id])
    holidays = list(
        (
            await db.execute(
                select(Holiday)
                .join(
                    HolidayCalendarEntry,
                    HolidayCalendarEntry.holiday_id == Holiday.id,
                )
                .where(HolidayCalendarEntry.calendar_id == calendar.id)
                .order_by(Holiday.start_date.asc(), Holiday.id.asc())
            )
        )
        .scalars()
        .all()
    )
    return HolidayCalendarDetailResponse(
        id=calendar.id,
        code=calendar.code,
        name=calendar.name,
        description=calendar.description,
        target_staff_type=calendar.target_staff_type,
        is_active=calendar.is_active,
        created_at=calendar.created_at,
        updated_at=calendar.updated_at,
        assigned_employee_count=emp_counts.get(calendar.id, 0),
        linked_holiday_count=len(holidays),
        holidays=[HolidayResponse.model_validate(h) for h in holidays],
    )


async def create_holiday_calendar(
    db: AsyncSession, payload: HolidayCalendarCreate
) -> HolidayCalendarDetailResponse:
    dup = (
        await db.execute(
            select(HolidayCalendar).where(
                func.upper(HolidayCalendar.code) == payload.code
            )
        )
    ).scalar_one_or_none()
    if dup:
        raise HTTPException(
            status_code=400,
            detail=f"Holiday calendar code '{payload.code}' already exists.",
        )

    clean_desc = (
        payload.description.strip()
        if isinstance(payload.description, str) and payload.description.strip()
        else None
    )
    cal = HolidayCalendar(
        code=payload.code,
        name=payload.name,
        description=clean_desc,
        target_staff_type=payload.target_staff_type.value,
        is_active=payload.is_active,
    )
    db.add(cal)
    await db.commit()
    await db.refresh(cal)
    return await build_calendar_detail(db, cal)


async def list_holiday_calendars(
    db: AsyncSession,
    *,
    target_staff_type: Optional[HolidayCalendarTargetEnum] = None,
    is_active: Optional[bool] = None,
    search: Optional[str] = None,
) -> List[HolidayCalendarSummaryResponse]:
    query = select(HolidayCalendar)
    if target_staff_type is not None:
        query = query.where(
            HolidayCalendar.target_staff_type == target_staff_type.value
        )
    if is_active is not None:
        query = query.where(HolidayCalendar.is_active.is_(is_active))
    if search and search.strip():
        pat = f"%{search.strip()}%"
        query = query.where(
            or_(HolidayCalendar.code.ilike(pat), HolidayCalendar.name.ilike(pat))
        )

    calendars = list(
        (
            await db.execute(
                query.order_by(HolidayCalendar.code.asc(), HolidayCalendar.id.asc())
            )
        )
        .scalars()
        .all()
    )
    emp_counts, hol_counts = await _calendar_counts(
        db, [c.id for c in calendars]
    )
    return [
        HolidayCalendarSummaryResponse(
            id=c.id,
            code=c.code,
            name=c.name,
            description=c.description,
            target_staff_type=c.target_staff_type,
            is_active=c.is_active,
            created_at=c.created_at,
            updated_at=c.updated_at,
            assigned_employee_count=emp_counts.get(c.id, 0),
            linked_holiday_count=hol_counts.get(c.id, 0),
        )
        for c in calendars
    ]


async def get_holiday_calendar_detail(
    db: AsyncSession, calendar_id: int
) -> HolidayCalendarDetailResponse:
    cal = await db.get(HolidayCalendar, calendar_id)
    if not cal:
        raise HTTPException(status_code=404, detail="Holiday calendar not found")
    return await build_calendar_detail(db, cal)


async def _ensure_safe_to_deactivate_calendar(
    db: AsyncSession, calendar: HolidayCalendar
) -> None:
    active_count = (
        await db.execute(
            select(func.count(Teacher.id)).where(
                Teacher.holiday_calendar_id == calendar.id,
                Teacher.status == TeacherStatusEnum.ACTIVE,
            )
        )
    ).scalar_one()
    if active_count > 0:
        raise HTTPException(
            status_code=409,
            detail=(
                f"Cannot deactivate holiday calendar '{calendar.code}' while "
                f"{active_count} active employee(s) remain assigned. Reassign or "
                "unassign those employees first."
            ),
        )


async def update_holiday_calendar(
    db: AsyncSession, calendar_id: int, payload: HolidayCalendarUpdate
) -> HolidayCalendarDetailResponse:
    cal = (
        await db.execute(
            select(HolidayCalendar)
            .where(HolidayCalendar.id == calendar_id)
            .execution_options(populate_existing=True)
            .with_for_update()
        )
    ).scalar_one_or_none()
    if not cal:
        raise HTTPException(status_code=404, detail="Holiday calendar not found")

    data = payload.model_dump(exclude_unset=True)
    if "code" in data and data["code"] is not None:
        dup = (
            await db.execute(
                select(HolidayCalendar).where(
                    func.upper(HolidayCalendar.code) == data["code"],
                    HolidayCalendar.id != calendar_id,
                )
            )
        ).scalar_one_or_none()
        if dup:
            raise HTTPException(
                status_code=400,
                detail=f"Holiday calendar code '{data['code']}' already exists.",
            )

    if "target_staff_type" in data and data["target_staff_type"] is not None:
        new_target = (
            data["target_staff_type"].value
            if hasattr(data["target_staff_type"], "value")
            else str(data["target_staff_type"])
        )
        data["target_staff_type"] = new_target
        if new_target != HolidayCalendarTargetEnum.ANY.value:
            incompatible_count = (
                await db.execute(
                    select(func.count(Teacher.id)).where(
                        Teacher.holiday_calendar_id == calendar_id,
                        Teacher.staff_type != new_target,
                    )
                )
            ).scalar_one()
            if incompatible_count > 0:
                raise HTTPException(
                    status_code=400,
                    detail=(
                        f"Cannot change calendar target_staff_type to '{new_target}' while "
                        f"{incompatible_count} incompatible employee(s) remain assigned."
                    ),
                )

    if data.get("is_active") is False and cal.is_active:
        await _ensure_safe_to_deactivate_calendar(db, cal)

    if "description" in data:
        desc = data["description"]
        data["description"] = (
            desc.strip() if isinstance(desc, str) and desc.strip() else None
        )

    for k, v in data.items():
        setattr(cal, k, v)

    await db.commit()
    await db.refresh(cal)
    return await build_calendar_detail(db, cal)


async def deactivate_holiday_calendar(
    db: AsyncSession, calendar_id: int
) -> HolidayCalendarDetailResponse:
    cal = (
        await db.execute(
            select(HolidayCalendar)
            .where(HolidayCalendar.id == calendar_id)
            .execution_options(populate_existing=True)
            .with_for_update()
        )
    ).scalar_one_or_none()
    if not cal:
        raise HTTPException(status_code=404, detail="Holiday calendar not found")

    if cal.is_active:
        await _ensure_safe_to_deactivate_calendar(db, cal)
        cal.is_active = False
        await db.commit()
        await db.refresh(cal)

    return await build_calendar_detail(db, cal)


async def link_holiday_to_calendar(
    db: AsyncSession, calendar_id: int, holiday_id: int
) -> HolidayCalendarDetailResponse:
    cal = (
        await db.execute(
            select(HolidayCalendar)
            .where(HolidayCalendar.id == calendar_id)
            .execution_options(populate_existing=True)
            .with_for_update()
        )
    ).scalar_one_or_none()
    if not cal:
        raise HTTPException(status_code=404, detail="Holiday calendar not found")

    holiday = await db.get(Holiday, holiday_id)
    if not holiday:
        raise HTTPException(status_code=404, detail="Holiday not found")

    if holiday.applicable_to != HolidayTargetEnum.STAFF.value:
        raise HTTPException(
            status_code=400,
            detail=(
                f"Only STAFF-targeted holidays can be linked to employee holiday calendars "
                f"(holiday applicability is '{holiday.applicable_to}')."
            ),
        )

    existing = (
        await db.execute(
            select(HolidayCalendarEntry).where(
                HolidayCalendarEntry.calendar_id == calendar_id,
                HolidayCalendarEntry.holiday_id == holiday_id,
            )
        )
    ).scalar_one_or_none()
    if existing:
        raise HTTPException(
            status_code=409,
            detail="Holiday is already linked to this holiday calendar.",
        )

    db.add(HolidayCalendarEntry(calendar_id=calendar_id, holiday_id=holiday_id))
    await db.commit()
    return await build_calendar_detail(db, cal)


async def unlink_holiday_from_calendar(
    db: AsyncSession, calendar_id: int, holiday_id: int
) -> HolidayCalendarDetailResponse:
    cal = await db.get(HolidayCalendar, calendar_id)
    if not cal:
        raise HTTPException(status_code=404, detail="Holiday calendar not found")
    holiday = await db.get(Holiday, holiday_id)
    if not holiday:
        raise HTTPException(status_code=404, detail="Holiday not found")

    entry = (
        await db.execute(
            select(HolidayCalendarEntry)
            .where(
                HolidayCalendarEntry.calendar_id == calendar_id,
                HolidayCalendarEntry.holiday_id == holiday_id,
            )
            .with_for_update()
        )
    ).scalar_one_or_none()
    if not entry:
        raise HTTPException(
            status_code=404, detail="Holiday is not linked to this holiday calendar"
        )

    await db.delete(entry)
    await db.commit()
    return await build_calendar_detail(db, cal)


async def list_calendar_holidays(
    db: AsyncSession,
    calendar_id: int,
    *,
    academic_session_id: Optional[int] = None,
) -> List[HolidayResponse]:
    cal = await db.get(HolidayCalendar, calendar_id)
    if not cal:
        raise HTTPException(status_code=404, detail="Holiday calendar not found")

    query = (
        select(Holiday)
        .join(
            HolidayCalendarEntry,
            HolidayCalendarEntry.holiday_id == Holiday.id,
        )
        .where(HolidayCalendarEntry.calendar_id == calendar_id)
    )
    if academic_session_id is not None:
        query = query.where(Holiday.academic_session_id == academic_session_id)
    rows = (
        await db.execute(query.order_by(Holiday.start_date.asc(), Holiday.id.asc()))
    ).scalars().all()
    return [HolidayResponse.model_validate(h) for h in rows]


async def get_employee_holiday_calendar_assignment(
    db: AsyncSession, teacher_id: str
) -> EmployeeHolidayCalendarAssignmentResponse:
    teacher = await db.get(Teacher, teacher_id)
    if not teacher:
        raise HTTPException(status_code=404, detail="Employee not found")
    cal = (
        await db.get(HolidayCalendar, teacher.holiday_calendar_id)
        if teacher.holiday_calendar_id is not None
        else None
    )
    return serialize_employee_calendar_assignment(teacher, cal)


async def assign_employee_holiday_calendar(
    db: AsyncSession,
    teacher_id: str,
    holiday_calendar_id: Optional[int],
) -> EmployeeHolidayCalendarAssignmentResponse:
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

    cal: Optional[HolidayCalendar] = None
    if holiday_calendar_id is not None:
        cal = (
            await db.execute(
                select(HolidayCalendar)
                .where(HolidayCalendar.id == holiday_calendar_id)
                .execution_options(populate_existing=True)
                .with_for_update()
            )
        ).scalar_one_or_none()
        if not cal:
            raise HTTPException(status_code=404, detail="Holiday calendar not found")
        if not cal.is_active:
            raise HTTPException(
                status_code=400,
                detail=(
                    f"Holiday calendar '{cal.code}' is inactive and cannot receive new "
                    "employee assignments."
                ),
            )
        ensure_calendar_compatible_with_staff_type(cal, teacher.staff_type)

    teacher.holiday_calendar_id = cal.id if cal is not None else None
    await db.commit()
    await db.refresh(teacher)
    return serialize_employee_calendar_assignment(teacher, cal)


def is_calendar_applicable_to_teacher(
    calendar: Optional[HolidayCalendar],
    staff_type: str,
) -> bool:
    """Return True iff `calendar` exists, is active, and accommodates `staff_type`."""
    if calendar is None or not calendar.is_active:
        return False
    cal_target = (
        calendar.target_staff_type.value
        if hasattr(calendar.target_staff_type, "value")
        else str(calendar.target_staff_type)
    )
    emp_type = staff_type.value if hasattr(staff_type, "value") else str(staff_type)
    return cal_target == HolidayCalendarTargetEnum.ANY.value or cal_target == emp_type


async def resolve_employee_holidays(
    db: AsyncSession,
    teachers: Sequence[Teacher],
    *,
    start_date: Optional[date] = None,
    end_date: Optional[date] = None,
    academic_session_id: Optional[int] = None,
) -> dict[str, List[Holiday]]:
    """Batch-resolve applicable Holiday rows per employee.

    Resolution rules:
    - ALL holidays always apply to all employees.
    - STUDENT holidays never apply to employees.
    - Employees with an active, staff-type-compatible assigned HolidayCalendar use
      ALL holidays plus STAFF holidays explicitly linked to their calendar via
      HolidayCalendarEntry (assigned calendar is authoritative over legacy TEACHER).
    - Employees without a valid active assigned calendar (unassigned, inactive, or
      incompatible calendar) fall back to legacy holiday behavior: ALL + TEACHER for
      TEACHING employees, and ALL only for NON_TEACHING employees.
    """
    teacher_list = list(teachers)
    if not teacher_list:
        return {}

    calendar_ids = {
        int(t.holiday_calendar_id)
        for t in teacher_list
        if t.holiday_calendar_id is not None
    }
    calendars_by_id: dict[int, HolidayCalendar] = {}
    if calendar_ids:
        cal_rows = (
            await db.execute(
                select(HolidayCalendar).where(HolidayCalendar.id.in_(calendar_ids))
            )
        ).scalars().all()
        calendars_by_id = {c.id: c for c in cal_rows}

    emp_state: list[tuple[str, str, Optional[int]]] = []
    valid_cal_ids: set[int] = set()
    needs_legacy_teacher = False

    for teacher in teacher_list:
        tid = str(teacher.id)
        emp_staff_type = (
            teacher.staff_type.value
            if hasattr(teacher.staff_type, "value")
            else str(teacher.staff_type)
        )
        cal = (
            calendars_by_id.get(int(teacher.holiday_calendar_id))
            if teacher.holiday_calendar_id is not None
            else None
        )
        active_cal_id = (
            cal.id if is_calendar_applicable_to_teacher(cal, emp_staff_type) else None
        )
        if active_cal_id is not None:
            valid_cal_ids.add(active_cal_id)
        elif emp_staff_type == StaffTypeEnum.TEACHING.value:
            needs_legacy_teacher = True
        emp_state.append((tid, emp_staff_type, active_cal_id))

    global_targets = [HolidayTargetEnum.ALL.value]
    if needs_legacy_teacher:
        global_targets.append(HolidayTargetEnum.TEACHER.value)

    global_query = select(Holiday).where(Holiday.applicable_to.in_(global_targets))
    if start_date is not None:
        global_query = global_query.where(Holiday.end_date >= start_date)
    if end_date is not None:
        global_query = global_query.where(Holiday.start_date <= end_date)
    if academic_session_id is not None:
        global_query = global_query.where(
            Holiday.academic_session_id == academic_session_id
        )

    global_rows = (
        await db.execute(
            global_query.order_by(Holiday.start_date.asc(), Holiday.id.asc())
        )
    ).scalars().all()
    all_holidays = [
        h for h in global_rows if h.applicable_to == HolidayTargetEnum.ALL.value
    ]
    legacy_teacher_holidays = [
        h for h in global_rows if h.applicable_to == HolidayTargetEnum.TEACHER.value
    ]

    staff_holidays_by_cal: dict[int, list[Holiday]] = {}
    if valid_cal_ids:
        cal_query = (
            select(HolidayCalendarEntry.calendar_id, Holiday)
            .join(Holiday, Holiday.id == HolidayCalendarEntry.holiday_id)
            .where(
                HolidayCalendarEntry.calendar_id.in_(valid_cal_ids),
                Holiday.applicable_to == HolidayTargetEnum.STAFF.value,
            )
        )
        if start_date is not None:
            cal_query = cal_query.where(Holiday.end_date >= start_date)
        if end_date is not None:
            cal_query = cal_query.where(Holiday.start_date <= end_date)
        if academic_session_id is not None:
            cal_query = cal_query.where(
                Holiday.academic_session_id == academic_session_id
            )
        cal_entry_rows = (
            await db.execute(
                cal_query.order_by(Holiday.start_date.asc(), Holiday.id.asc())
            )
        ).all()
        for cid, hol in cal_entry_rows:
            staff_holidays_by_cal.setdefault(int(cid), []).append(hol)

    resolved: dict[str, List[Holiday]] = {}
    for tid, emp_staff_type, active_cal_id in emp_state:
        by_id: dict[int, Holiday] = {h.id: h for h in all_holidays}
        if active_cal_id is not None:
            for h in staff_holidays_by_cal.get(active_cal_id, ()):
                by_id[h.id] = h
        elif emp_staff_type == StaffTypeEnum.TEACHING.value:
            for h in legacy_teacher_holidays:
                by_id[h.id] = h
        resolved[tid] = sorted(
            by_id.values(), key=lambda h: (h.start_date, h.id)
        )
    return resolved


async def resolve_employee_holiday_dates(
    db: AsyncSession,
    teachers: Sequence[Teacher],
    *,
    start_date: date,
    end_date: date,
) -> dict[str, set[date]]:
    """Expand resolved employee holidays into deduplicated date sets within [start_date, end_date]."""
    holidays_by_tid = await resolve_employee_holidays(
        db,
        teachers,
        start_date=start_date,
        end_date=end_date,
    )
    dates_by_tid: dict[str, set[date]] = {}
    for tid, holidays in holidays_by_tid.items():
        emp_dates: set[date] = set()
        for h in holidays:
            cur = max(start_date, h.start_date)
            end_h = min(end_date, h.end_date)
            while cur <= end_h:
                emp_dates.add(cur)
                cur += timedelta(days=1)
        dates_by_tid[tid] = emp_dates
    return dates_by_tid


async def get_blocking_holiday_for_employee(
    db: AsyncSession,
    teacher: Teacher,
    attendance_date: date,
) -> Optional[Holiday]:
    """Return the first resolved holiday blocking `attendance_date` for `teacher`, if any."""
    resolved = await resolve_employee_holidays(
        db,
        [teacher],
        start_date=attendance_date,
        end_date=attendance_date,
    )
    matches = resolved.get(str(teacher.id), [])
    return matches[0] if matches else None


async def list_holidays_for_employee(
    db: AsyncSession,
    teacher: Teacher,
    *,
    academic_session_id: Optional[int] = None,
) -> List[Holiday]:
    """List resolved applicable holidays for an individual employee."""
    resolved = await resolve_employee_holidays(
        db,
        [teacher],
        academic_session_id=academic_session_id,
    )
    return resolved.get(str(teacher.id), [])
