from datetime import date, datetime
from typing import Annotated, List, Optional

from pydantic import BaseModel, Field, StringConstraints, field_validator

from app.models.holiday import HolidayCalendarTargetEnum, HolidayTargetEnum

NonBlankStr = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class HolidayCreate(BaseModel):
    academic_session_id: int
    title: NonBlankStr = Field(..., max_length=150)
    start_date: date
    end_date: Optional[date] = None
    applicable_to: HolidayTargetEnum = HolidayTargetEnum.ALL


class HolidayUpdate(BaseModel):
    title: Optional[NonBlankStr] = Field(None, max_length=150)
    start_date: Optional[date] = None
    end_date: Optional[date] = None
    applicable_to: Optional[HolidayTargetEnum] = None


class HolidayResponse(BaseModel):
    id: int
    academic_session_id: int
    title: str
    start_date: date
    end_date: date
    applicable_to: str = HolidayTargetEnum.ALL.value

    class Config:
        from_attributes = True


def _normalize_calendar_code(v: str) -> str:
    clean = str(v).strip().upper()
    if len(clean) < 2:
        raise ValueError("Calendar code must be at least 2 characters.")
    return clean


class HolidayCalendarCreate(BaseModel):
    code: NonBlankStr = Field(
        ..., min_length=2, max_length=50, examples=["OFFICE_CALENDAR", "SWEEPER_CALENDAR"]
    )
    name: NonBlankStr = Field(..., max_length=120)
    description: Optional[str] = Field(None, max_length=1000)
    target_staff_type: HolidayCalendarTargetEnum = HolidayCalendarTargetEnum.ANY
    is_active: bool = True

    @field_validator("code")
    @classmethod
    def _clean_code(cls, v: str) -> str:
        return _normalize_calendar_code(v)


class HolidayCalendarUpdate(BaseModel):
    code: Optional[NonBlankStr] = Field(None, min_length=2, max_length=50)
    name: Optional[NonBlankStr] = Field(None, max_length=120)
    description: Optional[str] = Field(None, max_length=1000)
    target_staff_type: Optional[HolidayCalendarTargetEnum] = None
    is_active: Optional[bool] = None

    @field_validator("code")
    @classmethod
    def _clean_code(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return None
        return _normalize_calendar_code(v)


class HolidayCalendarSummaryResponse(BaseModel):
    id: int
    code: str
    name: str
    description: Optional[str] = None
    target_staff_type: str
    is_active: bool
    created_at: datetime
    updated_at: datetime
    assigned_employee_count: int = 0
    linked_holiday_count: int = 0

    class Config:
        from_attributes = True


class HolidayCalendarDetailResponse(HolidayCalendarSummaryResponse):
    holidays: List[HolidayResponse] = []


class EmployeeHolidayCalendarUpdate(BaseModel):
    holiday_calendar_id: Optional[int] = Field(
        None,
        ge=1,
        description="Target holiday_calendars.id, or null to revert to legacy staff-type fallback behavior.",
    )


class EmployeeHolidayCalendarAssignmentResponse(BaseModel):
    employee_id: str
    employee_code: str
    employee_name: str
    staff_type: str
    designation: Optional[str] = None
    holiday_calendar_id: Optional[int] = None
    calendar_code: Optional[str] = None
    calendar_name: Optional[str] = None
    calendar_target_staff_type: Optional[str] = None
    calendar_is_active: Optional[bool] = None
    assignment_status: str
