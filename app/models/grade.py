"""Examinations, academic grades and student performance assessment."""
import enum
from datetime import date, datetime
from typing import Optional

from sqlalchemy import (
    Integer,
    BigInteger,
    String,
    Numeric,
    Date,
    DateTime,
    ForeignKey,
    UniqueConstraint,
    CheckConstraint,
    Index,
    Text,
    func,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base


class ExamTerm(Base):
    __tablename__ = "exam_terms"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    academic_session_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("academic_sessions.id", ondelete="CASCADE"), nullable=False
    )
    term_name: Mapped[str] = mapped_column(String(100), nullable=False)
    start_date: Mapped[date] = mapped_column(Date, nullable=False)
    end_date: Mapped[date] = mapped_column(Date, nullable=False)

    academic_session: Mapped["AcademicSession"] = relationship("AcademicSession")
    schedules: Mapped[list["ExamSchedule"]] = relationship(
        "ExamSchedule", back_populates="exam_term", cascade="all, delete-orphan"
    )

    __table_args__ = (
        CheckConstraint("end_date >= start_date", name="ck_exam_terms_dates"),
    )


class ExamSchedule(Base):
    __tablename__ = "exam_schedules"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    exam_term_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("exam_terms.id", ondelete="CASCADE"), nullable=False
    )
    class_subject_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("class_subjects.id", ondelete="CASCADE"), nullable=False
    )
    exam_date: Mapped[date] = mapped_column(Date, nullable=False)
    max_marks: Mapped[float] = mapped_column(Numeric(5, 2), nullable=False)
    pass_marks: Mapped[float] = mapped_column(Numeric(5, 2), nullable=False)

    exam_term: Mapped["ExamTerm"] = relationship("ExamTerm", back_populates="schedules")
    class_subject: Mapped["ClassSubject"] = relationship("ClassSubject")
    grades: Mapped[list["AcademicGrade"]] = relationship(
        "AcademicGrade", back_populates="exam_schedule", cascade="all, delete-orphan"
    )

    __table_args__ = (
        UniqueConstraint("exam_term_id", "class_subject_id", name="uq_exam_schedule_term_subject"),
        CheckConstraint("max_marks > 0", name="ck_exam_schedule_max_marks_gt_0"),
        CheckConstraint("pass_marks <= max_marks", name="ck_exam_schedule_pass_le_max"),
    )


class AcademicGrade(Base):
    __tablename__ = "academic_grades"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    enrollment_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("student_academic_enrollments.id", ondelete="CASCADE"), nullable=False
    )
    exam_schedule_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("exam_schedules.id", ondelete="CASCADE"), nullable=False
    )
    marks_obtained: Mapped[Optional[float]] = mapped_column(Numeric(5, 2), nullable=True)
    grade_letter: Mapped[Optional[str]] = mapped_column(String(5), nullable=True)
    remarks: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)

    enrollment: Mapped["StudentAcademicEnrollment"] = relationship(
        "StudentAcademicEnrollment", back_populates="academic_grades"
    )
    exam_schedule: Mapped["ExamSchedule"] = relationship(
        "ExamSchedule", back_populates="grades"
    )

    __table_args__ = (
        UniqueConstraint("enrollment_id", "exam_schedule_id", name="uq_grade_enrollment_schedule"),
        CheckConstraint("marks_obtained >= 0", name="ck_grade_marks_ge_0"),
    )


class StudentPerformanceLog(Base):
    __tablename__ = "student_performance_logs"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    enrollment_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("student_academic_enrollments.id", ondelete="CASCADE"), nullable=False
    )
    evaluated_by_teacher_id: Mapped[str] = mapped_column(
        UUID(as_uuid=False), ForeignKey("teachers.id"), nullable=False
    )
    evaluation_date: Mapped[date] = mapped_column(Date, nullable=False)
    behavior_score: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    academic_progress_notes: Mapped[str] = mapped_column(Text, nullable=False)

    enrollment: Mapped["StudentAcademicEnrollment"] = relationship(
        "StudentAcademicEnrollment", back_populates="performance_logs"
    )
    teacher: Mapped["Teacher"] = relationship("Teacher")

    __table_args__ = (
        CheckConstraint("behavior_score BETWEEN 1 AND 5", name="ck_perf_behavior_score_range"),
        Index("ix_student_performance_logs_enrollment_id", "enrollment_id"),
    )
