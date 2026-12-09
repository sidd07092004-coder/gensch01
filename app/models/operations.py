"""Operational modules: Transport, Library, Timetable, and Staff.

Each module is normalized (BCNF/4NF) and references existing reference tables
(classes/sections/class_sections, students, users/teachers).
"""
import enum
from datetime import date, datetime, time
from typing import List, Optional

from sqlalchemy import (
    String,
    Integer,
    Date,
    Time,
    Boolean,
    ForeignKey,
    UniqueConstraint,
    CheckConstraint,
    Index,
    Text,
    Numeric,
    DateTime,
    func,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base


# =============================================================================
# Transport
# =============================================================================
class BusRoute(Base):
    __tablename__ = "transport_bus_routes"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    route_name: Mapped[str] = mapped_column(String(100), unique=True, nullable=False)
    vehicle_number: Mapped[Optional[str]] = mapped_column(String(20), nullable=True)
    driver_name: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    driver_phone: Mapped[Optional[str]] = mapped_column(String(20), nullable=True)
    monthly_fee: Mapped[float] = mapped_column(Numeric(10, 2), nullable=False, server_default="0.00")

    stops: Mapped[List["BusStop"]] = relationship(
        "BusStop", back_populates="route", cascade="all, delete-orphan"
    )


class BusStop(Base):
    __tablename__ = "transport_bus_stops"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    route_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("transport_bus_routes.id", ondelete="CASCADE"), nullable=False
    )
    stop_name: Mapped[str] = mapped_column(String(150), nullable=False)
    sequence: Mapped[int] = mapped_column(Integer, nullable=False, server_default="1")

    route: Mapped["BusRoute"] = relationship("BusRoute", back_populates="stops")

    __table_args__ = (UniqueConstraint("route_id", "stop_name", name="uq_busstop_route_name"),)


class StudentTransportAllocation(Base):
    __tablename__ = "student_transport_allocations"
    __table_args__ = (
        UniqueConstraint("student_id", "academic_session_id", name="uq_transport_student_session"),
        CheckConstraint("academic_session_id > 0", name="ck_transport_session_positive"),
        Index("ix_transport_alloc_route", "route_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    student_id: Mapped[str] = mapped_column(
        UUID(as_uuid=False), ForeignKey("students.id", ondelete="CASCADE"), nullable=False
    )
    academic_session_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("academic_sessions.id", ondelete="CASCADE"), nullable=False
    )
    route_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("transport_bus_routes.id", ondelete="CASCADE"), nullable=False
    )
    stop_id: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("transport_bus_stops.id", ondelete="SET NULL"), nullable=True
    )
    is_active: Mapped[bool] = mapped_column(Boolean, server_default="1", nullable=False)

    student: Mapped["Student"] = relationship("Student")
    route: Mapped["BusRoute"] = relationship("BusRoute")


# =============================================================================
# Library
# =============================================================================
class LibraryBook(Base):
    __tablename__ = "library_books"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    author: Mapped[Optional[str]] = mapped_column(String(150), nullable=True)
    isbn: Mapped[Optional[str]] = mapped_column(String(20), nullable=True, unique=True)
    publisher: Mapped[Optional[str]] = mapped_column(String(150), nullable=True)
    edition: Mapped[Optional[str]] = mapped_column(String(50), nullable=True)

    copies: Mapped[List["LibraryBookCopy"]] = relationship(
        "LibraryBookCopy", back_populates="book", cascade="all, delete-orphan"
    )


class LibraryBookCopy(Base):
    __tablename__ = "library_book_copies"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    book_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("library_books.id", ondelete="CASCADE"), nullable=False
    )
    accession_number: Mapped[str] = mapped_column(String(50), unique=True, nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False, server_default="AVAILABLE")

    book: Mapped["LibraryBook"] = relationship("LibraryBook", back_populates="copies")
    issues: Mapped[List["LibraryIssue"]] = relationship(
        "LibraryIssue", back_populates="copy", cascade="all, delete-orphan"
    )

    __table_args__ = (
        CheckConstraint("status IN ('AVAILABLE','ISSUED','MAINTENANCE','LOST')", name="ck_copy_status"),
        Index("ix_library_copies_book", "book_id"),
    )


class LibraryIssue(Base):
    __tablename__ = "library_issues"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    book_copy_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("library_book_copies.id", ondelete="CASCADE"), nullable=False
    )
    borrower_type: Mapped[str] = mapped_column(String(20), nullable=False)  # STUDENT / TEACHER
    student_id: Mapped[Optional[str]] = mapped_column(
        UUID(as_uuid=False), ForeignKey("students.id", ondelete="SET NULL"), nullable=True
    )
    teacher_id: Mapped[Optional[str]] = mapped_column(
        UUID(as_uuid=False), ForeignKey("teachers.id", ondelete="SET NULL"), nullable=True
    )
    issue_date: Mapped[date] = mapped_column(Date, nullable=False)
    due_date: Mapped[date] = mapped_column(Date, nullable=False)
    return_date: Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    fine: Mapped[float] = mapped_column(Numeric(8, 2), nullable=False, server_default="0.00")

    copy: Mapped["LibraryBookCopy"] = relationship("LibraryBookCopy", back_populates="issues")

    __table_args__ = (
        CheckConstraint("(borrower_type='STUDENT' AND student_id IS NOT NULL) OR (borrower_type='TEACHER' AND teacher_id IS NOT NULL)", name="ck_issue_borrower"),
        Index("ix_library_issues_copy", "book_copy_id"),
    )


# =============================================================================
# Timetable
# =============================================================================
class TimetableSlot(Base):
    __tablename__ = "timetable_slots"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    class_section_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("class_sections.id", ondelete="CASCADE"), nullable=False
    )
    day_of_week: Mapped[int] = mapped_column(Integer, nullable=False)  # 1=Mon..6=Sat
    period_number: Mapped[int] = mapped_column(Integer, nullable=False)  # 1..N
    start_time: Mapped[Optional[time]] = mapped_column(Time, nullable=True)
    end_time: Mapped[Optional[time]] = mapped_column(Time, nullable=True)
    class_subject_id: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("class_subjects.id", ondelete="SET NULL"), nullable=True
    )
    teacher_id: Mapped[Optional[str]] = mapped_column(
        UUID(as_uuid=False), ForeignKey("teachers.id", ondelete="SET NULL"), nullable=True
    )

    class_section: Mapped["ClassSection"] = relationship("ClassSection")
    class_subject: Mapped["ClassSubject"] = relationship("ClassSubject")
    teacher: Mapped["Teacher"] = relationship("Teacher")

    __table_args__ = (
        UniqueConstraint("class_section_id", "day_of_week", "period_number", name="uq_timetable_slot"),
        CheckConstraint("day_of_week BETWEEN 1 AND 6", name="ck_timetable_day"),
    )


# =============================================================================
# Staff / HR: departments & leave
# =============================================================================
class StaffDepartment(Base):
    __tablename__ = "staff_departments"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    department_name: Mapped[str] = mapped_column(String(100), unique=True, nullable=False)
    description: Mapped[Optional[str]] = mapped_column(Text, nullable=True)


class StaffLeave(Base):
    __tablename__ = "staff_leaves"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    teacher_id: Mapped[str] = mapped_column(
        UUID(as_uuid=False), ForeignKey("teachers.id", ondelete="CASCADE"), nullable=False
    )
    leave_type: Mapped[str] = mapped_column(String(30), nullable=False)  # CASUAL/SICK/ANNUAL/UNPAID
    start_date: Mapped[date] = mapped_column(Date, nullable=False)
    end_date: Mapped[date] = mapped_column(Date, nullable=False)
    status: Mapped[str] = mapped_column(String(20), server_default="PENDING", nullable=False)
    reason: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    is_paid: Mapped[bool] = mapped_column(Boolean, default=True, server_default="1", nullable=False)
    reviewed_by_user_id: Mapped[Optional[str]] = mapped_column(
        UUID(as_uuid=False), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    reviewed_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    cancelled_by_user_id: Mapped[Optional[str]] = mapped_column(
        UUID(as_uuid=False), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    cancelled_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)

    teacher: Mapped["Teacher"] = relationship("Teacher")
    reviewed_by: Mapped[Optional["User"]] = relationship(
        "User", foreign_keys=[reviewed_by_user_id]
    )
    cancelled_by: Mapped[Optional["User"]] = relationship(
        "User", foreign_keys=[cancelled_by_user_id]
    )

    __table_args__ = (
        CheckConstraint(
            "status IN ('PENDING','APPROVED','REJECTED','CANCELLED')",
            name="ck_staff_leaves_status",
        ),
        CheckConstraint("end_date >= start_date", name="ck_leave_end_ge_start"),
        Index("ix_staff_leaves_teacher", "teacher_id"),
        Index("ix_staff_leaves_reviewed_by", "reviewed_by_user_id"),
    )
