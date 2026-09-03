from pydantic import BaseModel, Field
from datetime import date
from typing import List, Optional

from app.models.academic import EnrollmentStatusEnum


class AcademicSessionCreate(BaseModel):
    session_name: str
    start_date: date
    end_date: date
    is_current: bool = False


class AcademicSessionUpdate(BaseModel):
    session_name: Optional[str] = None
    start_date: Optional[date] = None
    end_date: Optional[date] = None
    is_current: Optional[bool] = None


class AcademicSessionResponse(BaseModel):
    id: int
    session_name: str
    start_date: date
    end_date: date
    is_current: bool

    class Config:
        from_attributes = True


class ClassCreate(BaseModel):
    class_name: str


class ClassResponse(BaseModel):
    id: int
    class_name: str

    class Config:
        from_attributes = True


class SectionCreate(BaseModel):
    section_name: str


class SectionResponse(BaseModel):
    id: int
    section_name: str

    class Config:
        from_attributes = True


class SubjectCreate(BaseModel):
    subject_code: str
    subject_name: str


class SubjectResponse(BaseModel):
    id: int
    subject_code: str
    subject_name: str

    class Config:
        from_attributes = True


class ClassSectionCreate(BaseModel):
    academic_session_id: int
    class_id: int
    section_id: int


class ClassSectionResponse(BaseModel):
    id: int
    academic_session_id: int
    class_id: int
    section_id: int

    class Config:
        from_attributes = True


class ClassSubjectCreate(BaseModel):
    class_section_id: int
    subject_id: int


class ClassSubjectResponse(BaseModel):
    id: int
    class_section_id: int
    subject_id: int

    class Config:
        from_attributes = True


# --- Enrollments ---

class EnrollmentCreate(BaseModel):
    student_id: str
    class_section_id: int
    roll_number: int
    enrollment_status: EnrollmentStatusEnum = EnrollmentStatusEnum.ACTIVE


class EnrollmentResponse(BaseModel):
    id: int
    student_id: str
    class_section_id: int
    roll_number: int
    enrollment_status: str

    class Config:
        from_attributes = True
