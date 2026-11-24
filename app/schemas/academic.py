from app.schemas.user import StudentResponse
from pydantic import BaseModel, Field, field_validator
from pydantic import StringConstraints
from typing import Annotated
from datetime import date
from typing import List, Optional
from uuid import UUID as _UUID

from app.models.academic import EnrollmentStatusEnum

# Non-blank text: trims surrounding whitespace and rejects empty/whitespace-only strings.
NonBlankStr = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class AcademicSessionCreate(BaseModel):
    session_name: NonBlankStr = Field(..., max_length=120)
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
    class_name: NonBlankStr = Field(..., max_length=50)


class ClassUpdate(BaseModel):
    class_name: Optional[NonBlankStr] = Field(None, max_length=50)


class ClassResponse(BaseModel):
    id: int
    class_name: str

    class Config:
        from_attributes = True


class SectionCreate(BaseModel):
    section_name: NonBlankStr = Field(..., max_length=10)


class SectionUpdate(BaseModel):
    section_name: Optional[NonBlankStr] = Field(None, max_length=10)


class SectionResponse(BaseModel):
    id: int
    section_name: str

    class Config:
        from_attributes = True


class SubjectCreate(BaseModel):
    subject_code: NonBlankStr = Field(..., max_length=20)
    subject_name: NonBlankStr = Field(..., max_length=100)


class SubjectUpdate(BaseModel):
    subject_code: Optional[NonBlankStr] = Field(None, max_length=20)
    subject_name: Optional[NonBlankStr] = Field(None, max_length=100)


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


class ClassSectionUpdate(BaseModel):
    academic_session_id: Optional[int] = None
    class_id: Optional[int] = None
    section_id: Optional[int] = None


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


class ClassSubjectUpdate(BaseModel):
    class_section_id: Optional[int] = None
    subject_id: Optional[int] = None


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

    @field_validator("student_id")
    @classmethod
    def _valid_student_uuid(cls, v: str) -> str:
        try:
            return str(_UUID(str(v)))
        except (ValueError, AttributeError, TypeError):
            raise ValueError("student_id must be a valid UUID")


class EnrollmentUpdate(BaseModel):
    class_section_id: Optional[int] = None
    roll_number: Optional[int] = None
    enrollment_status: Optional[EnrollmentStatusEnum] = None


class EnrollmentResponse(BaseModel):
    id: int
    student_id: str
    class_section_id: int
    roll_number: int
    enrollment_status: str
    student: Optional[StudentResponse]= None

    class Config:
        from_attributes = True
