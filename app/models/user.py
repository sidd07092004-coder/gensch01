"""Core identity & user-access models.

Implements the RBAC layer described in the redesigned (BCNF/4NF) PostgreSQL schema:
    users -> roles <-> user_roles -> users
and the single-table-inheritance profiles (Admin / Teacher / Student) that each
inherit their PK from users.id (1:1 relationship).
"""
import enum
from datetime import date, datetime
from decimal import Decimal
from typing import List, Optional

from sqlalchemy import (
    String,
    Integer,
    Date,
    Boolean,
    Float,
    Enum,
    Text,
    ForeignKey,
    Numeric,
    UniqueConstraint,
    CheckConstraint,
    Index,
    TIMESTAMP,
    func,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship, validates

from app.models.base import Base


class GenderEnum(str, enum.Enum):
    MALE = "Male"
    FEMALE = "Female"
    OTHER = "Other"


class RoleNameEnum(str, enum.Enum):
    SUPER_ADMIN = "SUPER_ADMIN"
    ADMIN = "ADMIN"
    TEACHER = "TEACHER"
    STUDENT = "STUDENT"
    PARENT = "PARENT"


class PermissionCode(str, enum.Enum):
    """Granular permissions that can be granted to roles.

    The system ADMIN/SUPER_ADMIN roles are implicitly granted every
    permission; custom staff roles are granted only the subset they need.
    """
    
    USER_READ = "user:read"
    USER_WRITE = "user:write"
    # ---- Academic structure ----
    ACADEMIC_READ = "academic:read"
    ACADEMIC_WRITE = "academic:write"
    ACADEMIC_SESSION_ACTIVATE = "academic:session:activate"
    ACADEMIC_PROMOTE = "academic:promote"
    TIMETABLE_READ = "timetable:read"
    TIMETABLE_WRITE = "timetable:write"

    # ---- Student records ----
    STUDENT_READ = "student:read"
    STUDENT_WRITE = "student:write"
    ADMISSION_READ = "admission:read"
    ADMISSION_REVIEW = "admission:review"

    # ---- Staff / HR ----
    TEACHER_READ = "teacher:read"
    TEACHER_WRITE = "teacher:write"
    TEACHER_ATTENDANCE_READ = "teacher_attendance:read"
    TEACHER_ATTENDANCE_WRITE = "teacher_attendance:write"
    STAFF_LEAVE_READ = "staff_leave:read"
    STAFF_LEAVE_WRITE = "staff_leave:write"
    STAFF_LEAVE_APPROVE = "staff_leave:approve"

    # ---- Exams ----
    EXAM_READ = "exam:read"
    EXAM_WRITE = "exam:write"

    # ---- Fees / Accounting ----
    FEE_READ = "fee:read"
    FEE_WRITE = "fee:write"

    # ---- Payroll ----
    PAYROLL_READ = "payroll:read"
    PAYROLL_WRITE = "payroll:write"

    # ---- Notices / Holidays / Gallery ----
    NOTICE_READ = "notice:read"
    NOTICE_WRITE = "notice:write"
    HOLIDAY_READ = "holiday:read"
    HOLIDAY_WRITE = "holiday:write"
    GALLERY_READ = "gallery:read"
    GALLERY_WRITE = "gallery:write"

    # ---- Transport / Library / Inventory ----
    TRANSPORT_READ = "transport:read"
    TRANSPORT_WRITE = "transport:write"
    LIBRARY_READ = "library:read"
    LIBRARY_WRITE = "library:write"
    INVENTORY_READ = "inventory:read"
    INVENTORY_WRITE = "inventory:write"

    # ---- Dashboard / Reports ----
    DASHBOARD_READ = "dashboard:read"

    # Wildcard: grants every permission. Reserved for super admin.
    ALL = "*"



class TeacherStatusEnum(str, enum.Enum):
    ACTIVE = "ACTIVE"
    SUSPENDED = "SUSPENDED"
    LEFT = "LEFT"


class StaffTypeEnum(str, enum.Enum):
    TEACHING = "TEACHING"
    NON_TEACHING = "NON_TEACHING"


class User(Base):
    __tablename__ = "users"

    id: Mapped[str] = mapped_column(
        UUID(as_uuid=False), primary_key=True, server_default=func.uuid_generate_v4()
    )
    email: Mapped[str] = mapped_column(String(255), unique=True, index=True, nullable=False)
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    phone_number: Mapped[Optional[str]] = mapped_column(String(20), unique=True, index=True, nullable=True)
    profile_photo_url: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    id_document_url: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), server_default=func.current_timestamp(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True),
        server_default=func.current_timestamp(),
        onupdate=func.current_timestamp(),
        nullable=False,
    )

    roles: Mapped[List["Role"]] = relationship(
        "Role", secondary="user_roles", back_populates="users", lazy="selectin"
    )
    admin_profile: Mapped[Optional["Admin"]] = relationship(
        "Admin", back_populates="user", uselist=False, cascade="all, delete-orphan"
    )
    teacher_profile: Mapped[Optional["Teacher"]] = relationship(
        "Teacher", back_populates="user", uselist=False, cascade="all, delete-orphan"
    )
    student_profile: Mapped[Optional["Student"]] = relationship(
        "Student", back_populates="user", uselist=False, cascade="all, delete-orphan"
    )


class Role(Base):
    __tablename__ = "roles"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    role_name: Mapped[str] = mapped_column(String(50), unique=True, nullable=False)
    role_label: Mapped[Optional[str]] = mapped_column(String(120), nullable=True)
    is_system: Mapped[bool] = mapped_column(Boolean, server_default="0", nullable=False)

    users: Mapped[List["User"]] = relationship(
        "User", secondary="user_roles", back_populates="roles", lazy="selectin"
    )
    permissions: Mapped[List["Permission"]] = relationship(
        "Permission",
        secondary="role_permissions",
        back_populates="roles",
        lazy="selectin",
        order_by="Permission.permission_code",
    )


class Permission(Base):
    __tablename__ = "permissions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    permission_code: Mapped[str] = mapped_column(String(80), unique=True, nullable=False)
    permission_name: Mapped[str] = mapped_column(String(150), nullable=False)
    category: Mapped[Optional[str]] = mapped_column(String(60), nullable=True)

    roles: Mapped[List["Role"]] = relationship(
        "Role", secondary="role_permissions", back_populates="permissions"
    )


class RolePermission(Base):
    __tablename__ = "role_permissions"

    role_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("roles.id", ondelete="CASCADE"), primary_key=True
    )
    permission_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("permissions.id", ondelete="CASCADE"), primary_key=True
    )


class UserRole(Base):
    __tablename__ = "user_roles"

    user_id: Mapped[str] = mapped_column(
        UUID(as_uuid=False), ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    role_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("roles.id", ondelete="CASCADE"), primary_key=True
    )


class Admin(Base):
    """Administrator profile. PK doubles as the FK into users.id (1:1)."""

    __tablename__ = "admins"

    id: Mapped[str] = mapped_column(
        UUID(as_uuid=False), ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    first_name: Mapped[str] = mapped_column(String(100), nullable=False)
    last_name: Mapped[str] = mapped_column(String(100), nullable=False)
    designation: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)

    user: Mapped["User"] = relationship("User", back_populates="admin_profile")


class Teacher(Base):
    """Common employee/staff profile (teaching and non-teaching). PK doubles as FK into users.id (1:1)."""

    __tablename__ = "teachers"

    id: Mapped[str] = mapped_column(
        UUID(as_uuid=False), ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    employee_code: Mapped[str] = mapped_column(String(50), unique=True, nullable=False)
    staff_type: Mapped[str] = mapped_column(
        String(20),
        default=StaffTypeEnum.TEACHING.value,
        server_default=StaffTypeEnum.TEACHING.value,
        nullable=False,
    )
    designation: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    first_name: Mapped[str] = mapped_column(String(100), nullable=False)
    last_name: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    gender: Mapped[Optional[str]] = mapped_column(
        String(15), nullable=True
    )
    date_of_birth: Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    joining_date: Mapped[date] = mapped_column(Date, nullable=False)
    leaving_date: Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    qualification: Mapped[Optional[str]] = mapped_column(String(150), nullable=True)
    base_salary: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    per_day_leave_deduction: Mapped[Optional[Decimal]] = mapped_column(Numeric(10, 2), nullable=True)
    profile_photo_url: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    id_document_url: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    qualification_document_url: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    status: Mapped[TeacherStatusEnum] = mapped_column(
        Enum(TeacherStatusEnum, name="teacher_status"),
        default=TeacherStatusEnum.ACTIVE,
        nullable=False,
    )
    unpaid_salary_balance: Mapped[Decimal] = mapped_column(
        Numeric(12, 2), default=Decimal("0.00"), server_default="0.00", nullable=False
    )
    holiday_calendar_id: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("holiday_calendars.id", ondelete="SET NULL"), nullable=True
    )
    user: Mapped["User"] = relationship("User", back_populates="teacher_profile")
    holiday_calendar: Mapped[Optional["HolidayCalendar"]] = relationship(
        "HolidayCalendar", back_populates="teachers"
    )

    @validates("staff_type")
    def _validate_staff_type(self, _key: str, value: str | StaffTypeEnum) -> str:
        if isinstance(value, StaffTypeEnum):
            return value.value
        if isinstance(value, str):
            norm = value.strip().upper()
            if norm in (StaffTypeEnum.TEACHING.value, StaffTypeEnum.NON_TEACHING.value):
                return norm
        raise ValueError(f"Invalid staff_type: {value!r}")

    __table_args__ = (
        CheckConstraint("base_salary >= 0", name="ck_teachers_base_salary_ge_0"),
        CheckConstraint(
            "staff_type IN ('TEACHING','NON_TEACHING')",
            name="ck_teachers_staff_type",
        ),
        Index("ix_teachers_staff_type", "staff_type"),
        Index("ix_teachers_designation", "designation"),
        Index("ix_teachers_holiday_calendar_id", "holiday_calendar_id"),
    )


class Student(Base):
    """Student profile. PK is an independent UUID; user_id links an optional login."""
    __tablename__ = "students"

    id: Mapped[str] = mapped_column(
        UUID(as_uuid=False), primary_key=True, server_default=func.uuid_generate_v4()
    )
    admission_number: Mapped[str] = mapped_column(String(50), unique=True, nullable=False)
    first_name: Mapped[str] = mapped_column(String(100), nullable=False)
    last_name: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    date_of_birth: Mapped[date] = mapped_column(Date, nullable=False)
    gender: Mapped[Optional[str]] = mapped_column(String(15), nullable=True)
    father_name: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    mother_name: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    guardian_phone: Mapped[str] = mapped_column(String(20), nullable=False)
    secondary_phone: Mapped[Optional[str]] = mapped_column(String(20), nullable=True)
    email: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    address: Mapped[str] = mapped_column(Text, nullable=False)
    admission_date: Mapped[date] = mapped_column(Date, nullable=False)
    profile_photo_url: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    id_document_url: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    birth_certificate_url: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    user_id: Mapped[Optional[str]] = mapped_column(
        UUID(as_uuid=False), ForeignKey("users.id", ondelete="SET NULL"), unique=True,
        nullable=True,
    )

    user: Mapped[Optional["User"]] = relationship("User", back_populates="student_profile")