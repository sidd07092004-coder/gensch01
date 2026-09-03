from pydantic import BaseModel, Field
from datetime import date
from typing import List, Optional

from app.models.attendance import AttendanceStateEnum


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
