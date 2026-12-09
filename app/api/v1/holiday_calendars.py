from typing import List, Optional
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies import require_any_staff, require_permission
from app.models.holiday import HolidayCalendarTargetEnum
from app.schemas.holiday import (
    EmployeeHolidayCalendarAssignmentResponse,
    EmployeeHolidayCalendarUpdate,
    HolidayCalendarCreate,
    HolidayCalendarDetailResponse,
    HolidayCalendarSummaryResponse,
    HolidayCalendarUpdate,
    HolidayResponse,
)
from app.services.holiday_calendars import (
    assign_employee_holiday_calendar,
    create_holiday_calendar,
    deactivate_holiday_calendar,
    get_employee_holiday_calendar_assignment,
    get_holiday_calendar_detail,
    link_holiday_to_calendar,
    list_calendar_holidays,
    list_holiday_calendars,
    unlink_holiday_from_calendar,
    update_holiday_calendar,
)
from config.database import get_async_db

router = APIRouter(
    prefix="/admin",
    tags=["Holiday Calendars"],
    dependencies=[Depends(require_any_staff)],
)


@router.post(
    "/holiday-calendars",
    response_model=HolidayCalendarDetailResponse,
    status_code=201,
    dependencies=[Depends(require_permission("holiday:write"))],
    summary="Create a holiday calendar",
    description=(
        "Create a reusable role-based holiday calendar targeting TEACHING, NON_TEACHING, "
        "or ANY employees. Calendar codes are normalized to uppercase and must be unique."
    ),
)
async def create_holiday_calendar_endpoint(
    payload: HolidayCalendarCreate,
    db: AsyncSession = Depends(get_async_db),
):
    return await create_holiday_calendar(db, payload)


@router.get(
    "/holiday-calendars",
    response_model=List[HolidayCalendarSummaryResponse],
    dependencies=[Depends(require_permission("holiday:read"))],
    summary="List holiday calendars",
    description=(
        "List holiday calendars with optional filtering by target_staff_type, active status, "
        "and case-insensitive code/name search. Includes assigned active/all employee and linked holiday counts."
    ),
)
async def list_holiday_calendars_endpoint(
    target_staff_type: Optional[HolidayCalendarTargetEnum] = Query(
        None,
        description="Filter calendars by target_staff_type (TEACHING, NON_TEACHING, ANY).",
    ),
    is_active: Optional[bool] = Query(
        None,
        description="Filter calendars by active state.",
    ),
    search: Optional[str] = Query(
        None,
        description="Case-insensitive substring match against calendar code or name.",
    ),
    db: AsyncSession = Depends(get_async_db),
):
    return await list_holiday_calendars(
        db,
        target_staff_type=target_staff_type,
        is_active=is_active,
        search=search,
    )


@router.get(
    "/holiday-calendars/{calendar_id}",
    response_model=HolidayCalendarDetailResponse,
    dependencies=[Depends(require_permission("holiday:read"))],
    summary="Get holiday calendar details",
    description="Retrieve holiday calendar metadata along with all linked STAFF holidays.",
)
async def get_holiday_calendar_endpoint(
    calendar_id: int,
    db: AsyncSession = Depends(get_async_db),
):
    return await get_holiday_calendar_detail(db, calendar_id)


@router.put(
    "/holiday-calendars/{calendar_id}",
    response_model=HolidayCalendarDetailResponse,
    dependencies=[Depends(require_permission("holiday:write"))],
    summary="Update or reactivate a holiday calendar",
    description=(
        "Update calendar metadata, target_staff_type, or is_active state. Rejects narrowing "
        "target_staff_type when incompatible employees remain assigned (400), and rejects "
        "deactivation when ACTIVE employees remain assigned (409)."
    ),
)
async def update_holiday_calendar_endpoint(
    calendar_id: int,
    payload: HolidayCalendarUpdate,
    db: AsyncSession = Depends(get_async_db),
):
    return await update_holiday_calendar(db, calendar_id, payload)


@router.delete(
    "/holiday-calendars/{calendar_id}",
    response_model=HolidayCalendarDetailResponse,
    status_code=200,
    dependencies=[Depends(require_permission("holiday:write"))],
    summary="Deactivate a holiday calendar",
    description=(
        "Soft-deactivate a holiday calendar by setting is_active=False while preserving "
        "historical holiday associations. Returns 409 Conflict if ACTIVE employees remain assigned."
    ),
)
async def delete_holiday_calendar_endpoint(
    calendar_id: int,
    db: AsyncSession = Depends(get_async_db),
):
    return await deactivate_holiday_calendar(db, calendar_id)


@router.post(
    "/holiday-calendars/{calendar_id}/holidays/{holiday_id}",
    response_model=HolidayCalendarDetailResponse,
    status_code=201,
    dependencies=[Depends(require_permission("holiday:write"))],
    summary="Link a STAFF holiday to a calendar",
    description=(
        "Associate an existing Holiday with applicable_to='STAFF' to a holiday calendar. "
        "Rejects ALL/STUDENT/TEACHER holidays (400) and duplicate links (409). The same STAFF "
        "holiday can be linked to multiple calendars."
    ),
)
async def link_holiday_to_calendar_endpoint(
    calendar_id: int,
    holiday_id: int,
    db: AsyncSession = Depends(get_async_db),
):
    return await link_holiday_to_calendar(db, calendar_id, holiday_id)


@router.delete(
    "/holiday-calendars/{calendar_id}/holidays/{holiday_id}",
    response_model=HolidayCalendarDetailResponse,
    status_code=200,
    dependencies=[Depends(require_permission("holiday:write"))],
    summary="Unlink a holiday from a calendar",
    description=(
        "Remove the HolidayCalendarEntry association between the calendar and holiday without "
        "deleting the underlying Holiday record."
    ),
)
async def unlink_holiday_from_calendar_endpoint(
    calendar_id: int,
    holiday_id: int,
    db: AsyncSession = Depends(get_async_db),
):
    return await unlink_holiday_from_calendar(db, calendar_id, holiday_id)


@router.get(
    "/holiday-calendars/{calendar_id}/holidays",
    response_model=List[HolidayResponse],
    dependencies=[Depends(require_permission("holiday:read"))],
    summary="List holidays linked to a calendar",
    description="Return holidays associated with a calendar, optionally filtered by academic_session_id.",
)
async def list_calendar_holidays_endpoint(
    calendar_id: int,
    academic_session_id: Optional[int] = Query(
        None,
        description="Optional filter for holidays belonging to a specific academic session.",
    ),
    db: AsyncSession = Depends(get_async_db),
):
    return await list_calendar_holidays(
        db,
        calendar_id,
        academic_session_id=academic_session_id,
    )


@router.get(
    "/teachers/{teacher_id}/holiday-calendar",
    response_model=EmployeeHolidayCalendarAssignmentResponse,
    dependencies=[Depends(require_permission("holiday:read"))],
    summary="Get an employee's holiday calendar assignment",
    description=(
        "Return the holiday calendar assignment for any TEACHING or NON_TEACHING employee "
        "stored in the teachers registry. When unassigned (holiday_calendar_id is null), "
        "legacy staff-type fallback rules remain in effect."
    ),
)
async def get_employee_holiday_calendar_endpoint(
    teacher_id: UUID,
    db: AsyncSession = Depends(get_async_db),
):
    return await get_employee_holiday_calendar_assignment(db, str(teacher_id))


@router.put(
    "/teachers/{teacher_id}/holiday-calendar",
    response_model=EmployeeHolidayCalendarAssignmentResponse,
    dependencies=[Depends(require_permission("holiday:write"))],
    summary="Assign or unassign an employee's holiday calendar",
    description=(
        "Assign an active compatible holiday calendar to a TEACHING or NON_TEACHING employee, "
        "or pass holiday_calendar_id=null to unassign and revert to legacy holiday resolution. "
        "Rejects inactive calendars and TEACHING/NON_TEACHING mismatches (400)."
    ),
)
async def assign_employee_holiday_calendar_endpoint(
    teacher_id: UUID,
    payload: EmployeeHolidayCalendarUpdate,
    db: AsyncSession = Depends(get_async_db),
):
    return await assign_employee_holiday_calendar(
        db,
        str(teacher_id),
        payload.holiday_calendar_id,
    )
