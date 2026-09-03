"""Import every model so SQLAlchemy mappers are fully configured.

All relationships are resolved at mapper configuration time, so every module
that participates in a relationship must be imported here.
"""
from app.models.base import Base
from app.models.user import (
    User,
    Role,
    RolePermission,
    Permission,
    UserRole,
    Admin,
    Teacher,
    Student,
    RoleNameEnum,
    PermissionCode,
    GenderEnum,
    TeacherStatusEnum,
)
from app.models.academic import (
    AcademicSession,
    Class,
    Section,
    ClassSection,
    Subject,
    ClassSubject,
    EnrollmentStatusEnum,
)
from app.models.enrolment import StudentApplication, StudentAcademicEnrollment, StudentParentLink, ApplicationStatusEnum
from app.models.attendance import StudentAttendanceLog, AttendanceStateEnum
from app.models.grade import ExamTerm, ExamSchedule, AcademicGrade, StudentPerformanceLog
from app.models.diary import TeacherDiary
from app.models.notification import SystemNotice, NoticeTargetEnum
from app.models.holiday import Holiday
from app.models.gallery import GalleryAlbum, GalleryAsset, MediaTypeEnum
from app.models.accounting import (
    StudentFeeStructure,
    StudentMonthlyFeeStatus,
    FeeLedgerAdjustment,
    FeeReceipt,
    TeacherSalaryLedger,
    SalaryHistory,
    FeeStatusEnum,
    AdjustmentTypeEnum,
    PaymentModeEnum,
    SalaryTransactionTypeEnum,
    SalaryPayoutStatusEnum,
)
from app.models.teacher_assign import TeacherClassAssignment, TeacherSubjectAssignment
from app.models.operations import (
    BusRoute,
    BusStop,
    StudentTransportAllocation,
    LibraryBook,
    LibraryBookCopy,
    LibraryIssue,
    TimetableSlot,
    StaffDepartment,
    StaffLeave,
)

__all__ = [
    "Base",
    "User",
    "Role",
    "RolePermission",
    "Permission",
    "UserRole",
    "Admin",
    "Teacher",
    "Student",
    "RoleNameEnum",
    "PermissionCode",
    "GenderEnum",
    "TeacherStatusEnum",
    "AcademicSession",
    "Class",
    "Section",
    "ClassSection",
    "Subject",
    "ClassSubject",
    "EnrollmentStatusEnum",
    "StudentApplication",
    "StudentAcademicEnrollment",
    "StudentParentLink",
    "ApplicationStatusEnum",
    "StudentAttendanceLog",
    "AttendanceStateEnum",
    "ExamTerm",
    "ExamSchedule",
    "AcademicGrade",
    "StudentPerformanceLog",
    "TeacherDiary",
    "SystemNotice",
    "NoticeTargetEnum",
    "Holiday",
    "GalleryAlbum",
    "GalleryAsset",
    "MediaTypeEnum",
    "StudentFeeStructure",
    "StudentMonthlyFeeStatus",
    "FeeLedgerAdjustment",
    "FeeReceipt",
    "TeacherSalaryLedger",
    "SalaryHistory",
    "FeeStatusEnum",
    "AdjustmentTypeEnum",
    "PaymentModeEnum",
    "SalaryTransactionTypeEnum",
    "SalaryPayoutStatusEnum",
    "TeacherClassAssignment",
    "TeacherSubjectAssignment",
    "BusRoute",
    "BusStop",
    "StudentTransportAllocation",
    "LibraryBook",
    "LibraryBookCopy",
    "LibraryIssue",
    "TimetableSlot",
    "StaffDepartment",
    "StaffLeave",
]
