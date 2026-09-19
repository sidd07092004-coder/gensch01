"""Teacher daily diaries keyed to class-subject assignments."""
from datetime import date

from sqlalchemy import (
    BigInteger,
    Integer,
    String,
    Date,
    Text,
    ForeignKey,
    Index,
    func,
    TIMESTAMP,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base


class TeacherDiary(Base):
    __tablename__ = "teacher_diaries"
    __table_args__ = (
        Index("ix_teacher_diaries_teacher_id", "teacher_id"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    teacher_id: Mapped[str] = mapped_column(
        UUID(as_uuid=False), ForeignKey("teachers.id", ondelete="CASCADE"), nullable=False
    )
    class_subject_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("class_subjects.id", ondelete="CASCADE"), nullable=False
    )
    entry_date: Mapped[date] = mapped_column(Date, nullable=False)
    topics_covered: Mapped[str] = mapped_column(Text, nullable=False)
    homework_assigned: Mapped[str | None] = mapped_column(Text, nullable=True)
    remarks: Mapped[str | None] = mapped_column(Text, nullable=True)

    teacher: Mapped["Teacher"] = relationship("Teacher")
    class_subject: Mapped["ClassSubject"] = relationship("ClassSubject")
