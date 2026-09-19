"""Student admission applications and academic enrollments.

`StudentApplication` captures the public-facing admission intake.
`StudentAcademicEnrollment` links a student to a class_section within a
given academic session and preserves promotion history via enrollment_status.
"""
import enum
from datetime import date, datetime
from typing import List, Optional

from sqlalchemy import (
    String,
    Integer,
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


class ApplicationStatusEnum(str, enum.Enum):
    APPLIED = "APPLIED"
    UNDER_REVIEW = "UNDER_REVIEW"
    ACCEPTED = "ACCEPTED"
    WAITLISTED = "WAITLISTED"
    REJECTED = "REJECTED"
    ENROLLED = "ENROLLED"
    WITHDRAWN = "WITHDRAWN"


class StudentApplication(Base):
    __tablename__ = "student_applications"
    __table_args__ = (
        CheckConstraint(
            "status IN ('APPLIED','UNDER_REVIEW','ACCEPTED','REJECTED','WAITLISTED','WITHDRAWN','ENROLLED')",
            name="ck_student_applications_status",
        ),
    )

    id: Mapped[str] = mapped_column(
        UUID(as_uuid=False), primary_key=True, server_default=func.uuid_generate_v4()
    )
    applicant_name: Mapped[str] = mapped_column(String(150), nullable=False)
    parent_phone: Mapped[str] = mapped_column(String(20), nullable=False)
    applied_class_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("classes.id"), nullable=False
    )
    # Extended admissions data (optional so existing minimal submissions still work)
    date_of_birth: Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    gender: Mapped[Optional[str]] = mapped_column(String(15), nullable=True)
    father_name: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    mother_name: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    guardian_phone: Mapped[Optional[str]] = mapped_column(String(20), nullable=True)
    address: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    email: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    # Class-section assigned upon acceptance / enrollment
    class_section_id: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("class_sections.id", ondelete="SET NULL"), nullable=True
    )
    roll_number: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    academic_session_id: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("academic_sessions.id", ondelete="SET NULL"), nullable=True
    )
    review_notes: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    admitted_student_id: Mapped[Optional[str]] = mapped_column(
        UUID(as_uuid=False), ForeignKey("students.id", ondelete="SET NULL"), nullable=True
    )
    status: Mapped[str] = mapped_column(
        String(20), default=ApplicationStatusEnum.APPLIED.value, nullable=False
    )
    applied_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.current_timestamp(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.current_timestamp(),
        onupdate=func.current_timestamp(), nullable=False
    )

    applied_class: Mapped["Class"] = relationship("Class")
    class_section: Mapped["ClassSection"] = relationship("ClassSection")


class StudentAcademicEnrollment(Base):
    __tablename__ = "student_academic_enrollments"
    __table_args__ = (
        CheckConstraint(
            "enrollment_status IN ('ACTIVE','PROMOTED','DETAINED','PASSED_OUT','LEFT','CANCELLED')",
            name="ck_student_academic_enrollments_enrollment_status",
        ),
        UniqueConstraint("student_id", "class_section_id", name="uq_enrollment_student_section"),
        UniqueConstraint("class_section_id", "roll_number", name="uq_enrollment_section_roll"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    student_id: Mapped[str] = mapped_column(
        UUID(as_uuid=False), ForeignKey("students.id", ondelete="CASCADE"), nullable=False
    )
    class_section_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("class_sections.id", ondelete="CASCADE"), nullable=False
    )
    roll_number: Mapped[int] = mapped_column(Integer, nullable=False)
    enrollment_status: Mapped[str] = mapped_column(
        String(20), default="ACTIVE", nullable=False
    )

    student: Mapped["Student"] = relationship("Student")
    class_section: Mapped["ClassSection"] = relationship(
        "ClassSection", back_populates="enrollments"
    )

    attendance_logs: Mapped[List["StudentAttendanceLog"]] = relationship(
        "StudentAttendanceLog", back_populates="enrollment", cascade="all, delete-orphan"
    )
    academic_grades: Mapped[List["AcademicGrade"]] = relationship(
        "AcademicGrade", back_populates="enrollment", cascade="all, delete-orphan"
    )
    performance_logs: Mapped[List["StudentPerformanceLog"]] = relationship(
        "StudentPerformanceLog", back_populates="enrollment", cascade="all, delete-orphan"
    )
    monthly_fee_statuses: Mapped[List["StudentMonthlyFeeStatus"]] = relationship(
        "StudentMonthlyFeeStatus", back_populates="enrollment", cascade="all, delete-orphan"
    )
    fee_adjustments: Mapped[List["FeeLedgerAdjustment"]] = relationship(
        "FeeLedgerAdjustment", back_populates="enrollment", cascade="all, delete-orphan"
    )


class StudentParentLink(Base):
    """Many-to-many link between an authenticated parent User and a Student.

    A parent account (a User holding the PARENT role) can be linked to one or
    more children; a student can have multiple guardians.  The parent portal
    resolves a parent's children through this junction table.
    """
    __tablename__ = "student_parent_links"
    __table_args__ = (
        UniqueConstraint("parent_user_id", "student_id", name="uq_student_parent_link"),
        Index("ix_student_parent_links_student_id", "student_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    parent_user_id: Mapped[str] = mapped_column(
        UUID(as_uuid=False), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    student_id: Mapped[str] = mapped_column(
        UUID(as_uuid=False), ForeignKey("students.id", ondelete="CASCADE"), nullable=False
    )
    relationship_type: Mapped[str] = mapped_column(
        String(20), default="GUARDIAN", nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.current_timestamp(), nullable=False
    )

    parent_user: Mapped["User"] = relationship("User")
    student: Mapped["Student"] = relationship("Student")
