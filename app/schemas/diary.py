from pydantic import BaseModel, Field
from datetime import date
from typing import Optional


class TeacherDiarySubmit(BaseModel):
    class_subject_id: int
    entry_date: date
    topics_covered: str = Field(..., min_length=2)
    homework_assigned: Optional[str] = None
    remarks: Optional[str] = None


class TeacherDiaryResponse(BaseModel):
    id: int
    teacher_id: str
    class_subject_id: int
    entry_date: date
    topics_covered: str
    homework_assigned: Optional[str] = None
    remarks: Optional[str] = None

    class Config:
        from_attributes = True
