"""Academic structure layer.

Normalizes the school's academic taxonomy into reference tables:
    academic_sessions -> class_sections <- (classes, sections)
        -> class_subjects <- subjects
"""
import enum
from datetime import date
from typing import List, Optional

from sqlalchemy import (
    String,
    Integer,
    Date,
    Boolean,
    ForeignKey,
    UniqueConstraint,
    CheckConstraint,
    Index,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base


class EnrollmentStatusEnum(str, enum.Enum):
    ACTIVE = "ACTIVE"
    PROMOTED = "PROMOTED"
    DETAINED = "DETAINED"
    PASSED_OUT = "PASSED_OUT"
    LEFT = "LEFT"
    CANCELLED = "CANCELLED"


class AcademicSession(Base):
    __tablename__ = "academic_sessions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    session_name: Mapped[str] = mapped_column(String(20), unique=True, nullable=False)
    start_date: Mapped[date] = mapped_column(Date, nullable=False)
    end_date: Mapped[date] = mapped_column(Date, nullable=False)
    is_current: Mapped[bool] = mapped_column(Boolean, server_default="0", nullable=False)

    __table_args__ = (
        CheckConstraint("end_date > start_date", name="ck_sessions_end_gt_start"),
    )

    class_sections: Mapped[List["ClassSection"]] = relationship(
        "ClassSection", back_populates="academic_session"
    )


class Class(Base):
    __tablename__ = "classes"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    class_name: Mapped[str] = mapped_column(String(50), unique=True, nullable=False)

    class_sections: Mapped[List["ClassSection"]] = relationship(
        "ClassSection", back_populates="class_ref"
    )


class Section(Base):
    __tablename__ = "sections"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    section_name: Mapped[str] = mapped_column(String(10), unique=True, nullable=False)

    class_sections: Mapped[List["ClassSection"]] = relationship(
        "ClassSection", back_populates="section"
    )


class ClassSection(Base):
    __tablename__ = "class_sections"
    __table_args__ = (
        UniqueConstraint("academic_session_id", "class_id", "section_id", name="uq_class_section_session"),
        Index("ix_class_sections_class_id", "class_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    academic_session_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("academic_sessions.id", ondelete="CASCADE"), nullable=False
    )
    class_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("classes.id", ondelete="CASCADE"), nullable=False
    )
    section_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("sections.id", ondelete="CASCADE"), nullable=False
    )

    academic_session: Mapped["AcademicSession"] = relationship(
        "AcademicSession", back_populates="class_sections"
    )
    class_ref: Mapped["Class"] = relationship("Class", back_populates="class_sections")
    section: Mapped["Section"] = relationship("Section", back_populates="class_sections")

    class_subjects: Mapped[List["ClassSubject"]] = relationship(
        "ClassSubject", back_populates="class_section", cascade="all, delete-orphan"
    )
    enrollments: Mapped[List["StudentAcademicEnrollment"]] = relationship(
        "StudentAcademicEnrollment", back_populates="class_section", cascade="all, delete-orphan"
    )


class Subject(Base):
    __tablename__ = "subjects"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    subject_code: Mapped[str] = mapped_column(String(20), unique=True, nullable=False)
    subject_name: Mapped[str] = mapped_column(String(100), nullable=False)

    class_subjects: Mapped[List["ClassSubject"]] = relationship(
        "ClassSubject", back_populates="subject", cascade="all, delete-orphan"
    )


class ClassSubject(Base):
    __tablename__ = "class_subjects"
    __table_args__ = (
        UniqueConstraint("class_section_id", "subject_id", name="uq_class_subject"),
        Index("ix_class_subjects_subject_id", "subject_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    class_section_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("class_sections.id", ondelete="CASCADE"), nullable=False
    )
    subject_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("subjects.id", ondelete="CASCADE"), nullable=False
    )

    class_section: Mapped["ClassSection"] = relationship(
        "ClassSection", back_populates="class_subjects"
    )
    subject: Mapped["Subject"] = relationship("Subject", back_populates="class_subjects")
