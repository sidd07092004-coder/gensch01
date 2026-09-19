"""Teacher allocations to classes/sections and subjects."""
from typing import Optional

from sqlalchemy import Integer, Boolean, ForeignKey, UniqueConstraint, Index
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base


class TeacherClassAssignment(Base):
    """Maps a teacher to a class_section. Only one primary class teacher per section."""

    __tablename__ = "teacher_class_assignments"
    __table_args__ = (
        UniqueConstraint("class_section_id", name="uq_primary_class_teacher_section"),
        Index("ix_teacher_class_assignments_teacher_id", "teacher_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    teacher_id: Mapped[str] = mapped_column(
        UUID(as_uuid=False), ForeignKey("teachers.id", ondelete="CASCADE"), nullable=False
    )
    class_section_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("class_sections.id", ondelete="CASCADE"), nullable=False
    )
    is_primary_class_teacher: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)

    teacher: Mapped["Teacher"] = relationship("Teacher")
    class_section: Mapped["ClassSection"] = relationship("ClassSection")


class TeacherSubjectAssignment(Base):
    """Maps a teacher to a specific class-subject they are responsible for."""

    __tablename__ = "teacher_subject_assignments"
    __table_args__ = (
        UniqueConstraint("teacher_id", "class_subject_id", name="uq_teacher_subject"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    teacher_id: Mapped[str] = mapped_column(
        UUID(as_uuid=False), ForeignKey("teachers.id", ondelete="CASCADE"), nullable=False
    )
    class_subject_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("class_subjects.id", ondelete="CASCADE"), nullable=False
    )

    teacher: Mapped["Teacher"] = relationship("Teacher")
    class_subject: Mapped["ClassSubject"] = relationship("ClassSubject")
