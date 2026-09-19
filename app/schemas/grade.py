from pydantic import BaseModel, Field, model_validator
from datetime import date
from typing import List, Optional, Dict


# --- Exam terms ---

class ExamTermCreate(BaseModel):
    academic_session_id: int
    term_name: str
    start_date: date
    end_date: date

    @model_validator(mode="after")
    def check_dates(self):
        if self.end_date < self.start_date:
            raise ValueError("end_date cannot be earlier than start_date")
        return self


class ExamTermUpdate(BaseModel):
    term_name: Optional[str] = None
    start_date: Optional[date] = None
    end_date: Optional[date] = None


class ExamTermResponse(BaseModel):
    id: int
    academic_session_id: int
    term_name: str
    start_date: date
    end_date: date

    class Config:
        from_attributes = True


# --- Exam schedules ---

class ExamScheduleCreate(BaseModel):
    exam_term_id: int
    class_subject_id: int
    exam_date: date
    max_marks: float = Field(..., gt=0)
    pass_marks: float = Field(..., ge=0)

    @model_validator(mode="after")
    def check_pass_marks(self):
        if self.pass_marks > self.max_marks:
            raise ValueError("pass_marks cannot exceed max_marks")
        return self


class ExamScheduleResponse(BaseModel):
    id: int
    exam_term_id: int
    class_subject_id: int
    exam_date: date
    max_marks: float
    pass_marks: float

    class Config:
        from_attributes = True


class ExamScheduleUpdate(BaseModel):
    exam_date: Optional[date] = None
    max_marks: Optional[float] = Field(None, gt=0)
    pass_marks: Optional[float] = Field(None, ge=0)

    @model_validator(mode="after")
    def check_pass_marks(self):
        if self.pass_marks is not None and self.max_marks is not None:
            if self.pass_marks > self.max_marks:
                raise ValueError("pass_marks cannot exceed max_marks")
        return self


# --- Grades ---

class GradeSubmit(BaseModel):
    exam_schedule_id: int
    # No ge=0 bound here: bounds are enforced in the endpoint so negative
    # marks_obtained return a clear 400 (not a generic 422) and are validated
    # against the exam schedule's max_marks on both the create and update path.
    marks_obtained: float = Field(...)
    remarks: Optional[str] = None


class GradeResponse(BaseModel):
    id: int
    enrollment_id: int
    exam_schedule_id: int
    marks_obtained: Optional[float] = None
    grade_letter: Optional[str] = None
    remarks: Optional[str] = None

    class Config:
        from_attributes = True


class SubjectGradeDetail(BaseModel):
    subject_name: str
    max_marks: float
    pass_marks: float
    marks_obtained: Optional[float] = None
    percentage: Optional[float] = None
    grade_letter: Optional[str] = None
    status: str = "Not Evaluated"
    remarks: Optional[str] = None


class TermReport(BaseModel):
    term_name: str
    subjects: List[SubjectGradeDetail]
    term_percentage: Optional[float] = None


class ReportCardResponse(BaseModel):
    student_id: str
    student_name: str
    enrollment_id: int
    class_name: Optional[str] = None
    section_name: Optional[str] = None
    roll_number: int
    term_reports: List[TermReport] = []
    overall_percentage: Optional[float] = None
    academic_standing: str


# --- Performance ---

class PerformanceLogCreate(BaseModel):
    enrollment_id: int
    behavior_score: int = Field(..., ge=1, le=5)
    academic_progress_notes: str = Field(..., min_length=5)


class PerformanceLogResponse(BaseModel):
    id: int
    enrollment_id: int
    evaluated_by_teacher_id: str
    evaluation_date: date
    behavior_score: Optional[int] = None
    academic_progress_notes: str

    class Config:
        from_attributes = True
