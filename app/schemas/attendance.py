from pydantic import BaseModel, Field
from datetime import date
from typing import List, Optional

from app.models.attendance import AttendanceStateEnum, TeacherAttendanceStateEnum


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


class SingleTeacherAttendance(BaseModel):
    teacher_id: str
    status: TeacherAttendanceStateEnum
    remarks: Optional[str] = None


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

    class Config:
        from_attributes = True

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

    class Config:
        from_attributes = True