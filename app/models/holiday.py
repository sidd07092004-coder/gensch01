"""School holidays scoped to an academic session."""

import enum
from datetime import date
from typing import Optional

from sqlalchemy import String, Integer, Date, ForeignKey, CheckConstraint, UniqueConstraint, Index
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base


class HolidayTargetEnum(str, enum.Enum):
    ALL = "ALL"
    STUDENT = "STUDENT"
    TEACHER = "TEACHER"


class Holiday(Base):
    __tablename__ = "holidays"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    academic_session_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("academic_sessions.id", ondelete="CASCADE"), nullable=False
    )
    title: Mapped[str] = mapped_column(String(150), nullable=False)
    start_date: Mapped[date] = mapped_column(Date, nullable=False)
    end_date: Mapped[date] = mapped_column(Date, nullable=False)
    applicable_to: Mapped[str] = mapped_column(
        String(20), default=HolidayTargetEnum.ALL.value, server_default="ALL", nullable=False
    )

    academic_session: Mapped["AcademicSession"] = relationship("AcademicSession")

    __table_args__ = (
        CheckConstraint("end_date >= start_date", name="ck_holidays_end_ge_start"),
        UniqueConstraint(
            "academic_session_id", "title", "start_date", name="uq_holiday_session_title_date"
        ),
        Index("ix_holidays_academic_session_id", "academic_session_id"),
    )