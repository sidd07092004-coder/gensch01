from pydantic import BaseModel, Field
from datetime import date, datetime
from typing import Optional

from app.models.enrolment import ApplicationStatusEnum


class StudentApplicationResponse(BaseModel):
    id: str
    applicant_name: str
    parent_phone: str
    applied_class_id: int
    status: str
    applied_at: datetime
    class_name: Optional[str] = None
    date_of_birth: Optional[date] = None
    gender: Optional[str] = None
    father_name: Optional[str] = None
    mother_name: Optional[str] = None
    guardian_phone: Optional[str] = None
    address: Optional[str] = None
    email: Optional[str] = None
    admitted_student_id: Optional[str] = None
    review_notes: Optional[str] = None

    class Config:
        from_attributes = True


class ApplicationReviewRequest(BaseModel):
    """Transition an application through the admissions pipeline.

    Allowed forward transitions:
      APPLIED     -> UNDER_REVIEW | REJECTED | WITHDRAWN
      UNDER_REVIEW-> ACCEPTED | REJECTED | WAITLISTED
      WAITLISTED  -> ACCEPTED | REJECTED | WITHDRAWN
      ACCEPTED    -> ENROLLED (via the enroll endpoint) | WITHDRAWN
      ENROLLED / REJECTED / WITHDRAWN -> terminal
    """
    status_action: ApplicationStatusEnum
    review_notes: Optional[str] = None


class ApplicationEnrollRequest(BaseModel):
    """Turn an ACCEPTED application into an actual student + enrollment."""
    class_section_id: int
    roll_number: int
    academic_session_id: int
    guardian_phone: Optional[str] = None
    email: Optional[str] = None
    password: Optional[str] = None
