from datetime import date, datetime
from typing import List, Optional
from uuid import UUID as _UUID

from pydantic import BaseModel, Field, field_validator

from app.models.attendance import AttendanceStateEnum, TeacherAttendanceStateEnum


def _normalize_uuid(value: str) -> str:
    try:
        return str(_UUID(str(value)))
    except (ValueError, AttributeError, TypeError):
        raise ValueError("must be a valid UUID")


class SingleStudentAttendance(BaseModel):
    enrollment_id: int
    status: AttendanceStateEnum
    remarks: Optional[str] = None


class DailyAttendanceSubmit(BaseModel):
    class_section_id: int
    attendance_date: date
    records: List[SingleStudentAttendance] = Field(..., min_length=1)


class AttendanceLogResponse(BaseModel):
    id: int
    enrollment_id: int
    attendance_date: date
    status: str
    remarks: Optional[str] = None

    class Config:
        from_attributes = True


class AttendanceSummaryResponse(BaseModel):
    total_school_days_considered: int
    present: int
    absent: int
    late: int
    excused: int
    attendance_percentage: float


class TeacherAttendanceCreate(BaseModel):
    teacher_id: str
    attendance_date: date
    status: TeacherAttendanceStateEnum
    remarks: Optional[str] = None

    @field_validator("teacher_id")
    @classmethod
    def _valid_teacher_uuid(cls, v: str) -> str:
        return _normalize_uuid(v)


class SingleTeacherAttendance(BaseModel):
    teacher_id: str
    status: TeacherAttendanceStateEnum
    remarks: Optional[str] = None

    @field_validator("teacher_id")
    @classmethod
    def _valid_teacher_uuid(cls, v: str) -> str:
        return _normalize_uuid(v)


class DailyTeacherAttendanceBulkSubmit(BaseModel):
    attendance_date: date
    records: List[SingleTeacherAttendance] = Field(..., min_length=1)


class TeacherAttendanceUpdate(BaseModel):
    status: Optional[TeacherAttendanceStateEnum] = None
    remarks: Optional[str] = None


class TeacherAttendanceResponse(BaseModel):
    id: int
    teacher_id: str
    attendance_date: date
    status: str
    remarks: Optional[str] = None
    employee_code: Optional[str] = None
    employee_name: Optional[str] = None
    staff_type: Optional[str] = None
    designation: Optional[str] = None

    class Config:
        from_attributes = True


class EmployeeAttendanceStatsItem(BaseModel):
    teacher_id: str
    employee_code: Optional[str] = None
    employee_name: Optional[str] = None
    staff_type: Optional[str] = None
    designation: Optional[str] = None
    total_records: int
    present: int
    absent: int
    late: int
    excused: int
    half_day: int
    attendance_percentage: float


class TeacherAttendanceSummaryResponse(BaseModel):
    total_records: int
    present: int
    absent: int
    late: int
    excused: int
    half_day: int
    attendance_percentage: float
    by_employee: List[EmployeeAttendanceStatsItem] = []


class TeacherLeaveApply(BaseModel):
    leave_type: str = Field(..., min_length=2, max_length=50, examples=["CASUAL", "SICK", "EARNED", "UNPAID"])
    start_date: date
    end_date: date
    reason: str = Field(..., min_length=3, max_length=500)


class TeacherLeaveResponse(BaseModel):
    id: int
    teacher_id: str
    leave_type: Optional[str] = None
    start_date: date
    end_date: date
    reason: Optional[str] = None
    status: str
    is_paid: bool = True
    reviewed_by_user_id: Optional[str] = None
    reviewed_at: Optional[datetime] = None
    cancelled_by_user_id: Optional[str] = None
    cancelled_at: Optional[datetime] = None

    class Config:
        from_attributes = True


class StaffLeaveAdminResponse(TeacherLeaveResponse):
    employee_code: Optional[str] = None
    employee_name: Optional[str] = None
    staff_type: Optional[str] = None
    designation: Optional[str] = None
