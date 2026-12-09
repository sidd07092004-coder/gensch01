"""School holidays scoped to an academic session and reusable role-based holiday calendars."""

import enum
from datetime import date, datetime
from typing import List, Optional

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base


class HolidayTargetEnum(str, enum.Enum):
    ALL = "ALL"
    STUDENT = "STUDENT"
    TEACHER = "TEACHER"
    STAFF = "STAFF"


class HolidayCalendarTargetEnum(str, enum.Enum):
    TEACHING = "TEACHING"
    NON_TEACHING = "NON_TEACHING"
    ANY = "ANY"


class HolidayCalendar(Base):
    """Reusable employee holiday calendar across academic sessions."""

    __tablename__ = "holiday_calendars"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    code: Mapped[str] = mapped_column(String(50), unique=True, nullable=False)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    description: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    target_staff_type: Mapped[str] = mapped_column(
        String(20),
        default=HolidayCalendarTargetEnum.ANY.value,
        server_default=HolidayCalendarTargetEnum.ANY.value,
        nullable=False,
    )
    is_active: Mapped[bool] = mapped_column(
        Boolean, default=True, server_default="1", nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )

    entries: Mapped[List["HolidayCalendarEntry"]] = relationship(
        "HolidayCalendarEntry", back_populates="calendar", cascade="all, delete-orphan"
    )
    teachers: Mapped[List["Teacher"]] = relationship(
        "Teacher", back_populates="holiday_calendar"
    )

    __table_args__ = (
        CheckConstraint(
            "target_staff_type IN ('TEACHING','NON_TEACHING','ANY')",
            name="ck_holiday_calendars_target_staff_type",
        ),
        Index("ix_holiday_calendars_target_staff_type", "target_staff_type"),
        Index("ix_holiday_calendars_is_active", "is_active"),
    )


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
    calendar_entries: Mapped[List["HolidayCalendarEntry"]] = relationship(
        "HolidayCalendarEntry", back_populates="holiday", cascade="all, delete-orphan"
    )

    __table_args__ = (
        CheckConstraint("end_date >= start_date", name="ck_holidays_end_ge_start"),
        CheckConstraint(
            "applicable_to IN ('ALL','STUDENT','TEACHER','STAFF')",
            name="ck_holidays_applicable_to",
        ),
        UniqueConstraint(
            "academic_session_id",
            "title",
            "start_date",
            "end_date",
            "applicable_to",
            name="uq_holiday_session_title_dates_target",
        ),
        Index("ix_holidays_academic_session_id", "academic_session_id"),
    )


class HolidayCalendarEntry(Base):
    """Associates a session-scoped Holiday with zero or more HolidayCalendars."""

    __tablename__ = "holiday_calendar_entries"

    calendar_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("holiday_calendars.id", ondelete="CASCADE"), primary_key=True
    )
    holiday_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("holidays.id", ondelete="CASCADE"), primary_key=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    calendar: Mapped["HolidayCalendar"] = relationship(
        "HolidayCalendar", back_populates="entries"
    )
    holiday: Mapped["Holiday"] = relationship(
        "Holiday", back_populates="calendar_entries"
    )

    __table_args__ = (
        Index("ix_holiday_calendar_entries_holiday_id", "holiday_id"),
    )
