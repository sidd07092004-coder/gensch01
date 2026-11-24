"""Student attendance logs (tied to enrollments)."""
import enum
from datetime import date, datetime, time


from sqlalchemy import (
    Integer,
    BigInteger,
    Date,
    String,
    ForeignKey,
    UniqueConstraint,
    CheckConstraint,
    func,
    TIMESTAMP,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship
from sqlalchemy.dialects.postgresql import UUID
from app.models.base import Base


class AttendanceStateEnum(str, enum.Enum):
    PRESENT = "PRESENT"
    ABSENT = "ABSENT"
    LATE = "LATE"
    EXCUSED = "EXCUSED"


class StudentAttendanceLog(Base):
    __tablename__ = "student_attendance_logs"
    __table_args__ = (
        CheckConstraint(
            "status IN ('PRESENT','ABSENT','LATE','EXCUSED')",
            name="ck_student_attendance_logs_status",
        ),
        UniqueConstraint("enrollment_id", "attendance_date", name="uq_attendance_enrollment_date"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    enrollment_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("student_academic_enrollments.id", ondelete="CASCADE"), nullable=False
    )
    attendance_date: Mapped[date] = mapped_column(Date, nullable=False)
    status: Mapped[str] = mapped_column(String(10), nullable=False)
    remarks: Mapped[str | None] = mapped_column(String(255), nullable=True)

    enrollment: Mapped["StudentAcademicEnrollment"] = relationship(
        "StudentAcademicEnrollment", back_populates="attendance_logs"
    )

class TeacherAttendanceStateEnum(str, enum.Enum):
    PRESENT = "PRESENT"
    ABSENT = "ABSENT"
    LATE = "LATE"
    EXCUSED = "EXCUSED"
    HALF_DAY = "HALF_DAY"


class TeacherAttendanceLog(Base):
    __tablename__ = "teacher_attendance_logs"
    __table_args__ = (
        CheckConstraint(
            "status IN ('PRESENT','ABSENT','LATE','EXCUSED','HALF_DAY')",
            name="ck_teacher_attendance_logs_status",
        ),
        UniqueConstraint("teacher_id", "attendance_date", name="uq_teacher_attendance_date"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    teacher_id: Mapped[str] = mapped_column(
        UUID(as_uuid=False), ForeignKey("teachers.id", ondelete="CASCADE"), nullable=False
    )
    attendance_date: Mapped[date] = mapped_column(Date, nullable=False)
    status: Mapped[str] = mapped_column(String(15), nullable=False)
    remarks: Mapped[str | None] = mapped_column(String(255), nullable=True)

    teacher: Mapped["Teacher"] = relationship("Teacher")