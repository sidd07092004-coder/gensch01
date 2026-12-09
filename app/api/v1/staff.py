"""Common Employee Self-Service API (/staff/*).

Accessible by both TEACHING and NON_TEACHING active employee profiles
resolved strictly from the authenticated User via `require_staff_profile`.
Parent-only, Student-only, and Admin-only accounts without an active
employee profile are rejected with HTTP 403.
"""
from datetime import date
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies import require_staff_profile
from app.models.user import Teacher
from app.schemas.accounting import TeacherMySalarySummaryResponse
from app.schemas.attendance import TeacherLeaveApply, TeacherLeaveResponse
from app.schemas.holiday import HolidayResponse
from app.schemas.user import TeacherResponse, build_teacher_response
from app.services.holiday_calendars import list_holidays_for_employee
from app.services.staff_hr import (
    cancel_employee_leave,
    create_leave_request,
    get_employee_attendance_history,
    get_employee_salary_history,
    list_employee_leaves,
)
from config.database import get_async_db

router = APIRouter(prefix="/staff", tags=["Common Staff Self-Service"])


@router.get("/profile", response_model=TeacherResponse)
async def get_staff_profile(
    staff: Teacher = Depends(require_staff_profile),
):
    return build_teacher_response(staff, staff.user)


@router.get("/holidays", response_model=List[HolidayResponse])
async def list_my_staff_holidays(
    academic_session_id: Optional[int] = None,
    db: AsyncSession = Depends(get_async_db),
    staff: Teacher = Depends(require_staff_profile),
):
    return await list_holidays_for_employee(
        db, staff, academic_session_id=academic_session_id
    )


@router.get("/my-attendance", response_model=dict)
async def get_my_staff_attendance(
    start_date: Optional[date] = None,
    end_date: Optional[date] = None,
    db: AsyncSession = Depends(get_async_db),
    staff: Teacher = Depends(require_staff_profile),
):
    return await get_employee_attendance_history(
        db, staff, start_date=start_date, end_date=end_date
    )


@router.get("/leaves", response_model=List[TeacherLeaveResponse])
async def list_my_staff_leaves(
    status_filter: Optional[str] = None,
    status: Optional[str] = None,
    db: AsyncSession = Depends(get_async_db),
    staff: Teacher = Depends(require_staff_profile),
):
    if status_filter and status and status_filter.strip().upper() != status.strip().upper():
        raise HTTPException(
            status_code=400,
            detail="status_filter and status must match when both are provided.",
        )
    return await list_employee_leaves(db, staff, status_filter=status_filter or status)


@router.post("/leaves", response_model=TeacherLeaveResponse, status_code=201)
async def apply_my_staff_leave(
    payload: TeacherLeaveApply,
    db: AsyncSession = Depends(get_async_db),
    staff: Teacher = Depends(require_staff_profile),
):
    return await create_leave_request(
        db,
        teacher=staff,
        leave_type=payload.leave_type,
        start_date=payload.start_date,
        end_date=payload.end_date,
        reason=payload.reason,
        initial_status="PENDING",
    )


@router.patch("/leaves/{leave_id}/cancel", response_model=TeacherLeaveResponse)
async def cancel_my_staff_leave(
    leave_id: int,
    db: AsyncSession = Depends(get_async_db),
    staff: Teacher = Depends(require_staff_profile),
):
    actor_id = str(staff.user.id if staff.user else staff.id)
    return await cancel_employee_leave(
        db,
        teacher=staff,
        leave_id=leave_id,
        cancelled_by_user_id=actor_id,
    )


@router.delete("/leaves/{leave_id}", response_model=TeacherLeaveResponse, status_code=200)
async def delete_my_staff_leave(
    leave_id: int,
    db: AsyncSession = Depends(get_async_db),
    staff: Teacher = Depends(require_staff_profile),
):
    actor_id = str(staff.user.id if staff.user else staff.id)
    return await cancel_employee_leave(
        db,
        teacher=staff,
        leave_id=leave_id,
        cancelled_by_user_id=actor_id,
    )


@router.get("/my-salary-history", response_model=TeacherMySalarySummaryResponse)
async def get_my_staff_salary_history(
    db: AsyncSession = Depends(get_async_db),
    staff: Teacher = Depends(require_staff_profile),
):
    return await get_employee_salary_history(db, staff)
