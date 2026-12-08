import calendar
import os
import secrets
import uuid
import shutil
from datetime import date, datetime, timedelta
from typing import List, Optional, Literal
from uuid import UUID

from fastapi import (
    APIRouter,
    Depends,
    HTTPException,
    status,
    UploadFile,
    File,
    Form,
    Query,
)
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, update, delete, func, case, or_
from sqlalchemy.orm import selectinload
from sqlalchemy.exc import IntegrityError

from config.database import get_async_db
from config.security import hash_password, validate_password_strength, resolve_incoming_password
from app.api.dependencies import (
    require_admin,
    require_any_staff,
    require_permission,
    require_super_admin,
    get_current_user,
    user_has_permission,
    user_is_super_admin,
)
from app.models.base import Base

from app.models.user import (
    User,
    Role,
    UserRole,
    Admin,
    Teacher,
    Student,
    RoleNameEnum,
    GenderEnum,
    TeacherStatusEnum,
    StaffTypeEnum,
    PermissionCode,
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
from app.models.enrolment import (
    StudentApplication,
    StudentAcademicEnrollment,
    StudentParentLink,
    ApplicationStatusEnum,
)
from app.models.operations import TimetableSlot
from app.models.attendance import (
    StudentAttendanceLog,
    AttendanceStateEnum,
    TeacherAttendanceLog,
    TeacherAttendanceStateEnum,
)
from app.models.grade import ExamTerm, ExamSchedule, AcademicGrade
from app.models.holiday import Holiday, HolidayCalendar, HolidayTargetEnum
from app.models.notification import SystemNotice, NoticeTargetEnum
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
    SalaryLedgerSourceEnum,
    SalaryTransactionTypeEnum,
    SalaryPayoutStatusEnum,
)
from app.models.teacher_assign import TeacherClassAssignment, TeacherSubjectAssignment

from app.schemas.user import (
    AdminCreate,
    AdminResponse,
    AdminUpdate,
    TeacherCreate,
    TeacherLinkExistingCreate,
    TeacherUpdate,
    TeacherResponse,
    StudentUpdate,
    StudentResponse,
    build_teacher_response,
    format_full_name,
)
from app.schemas.academic import (
    AcademicSessionCreate,
    AcademicSessionUpdate,
    AcademicSessionResponse,
    ClassCreate,
    ClassUpdate,
    ClassResponse,
    SectionCreate,
    SectionUpdate,
    SectionResponse,
    SubjectCreate,
    SubjectUpdate,
    SubjectResponse,
    ClassSectionCreate,
    ClassSectionUpdate,
    ClassSectionResponse,
    ClassSubjectCreate,
    ClassSubjectUpdate,
    ClassSubjectResponse,
    EnrollmentCreate,
    EnrollmentUpdate,
    EnrollmentResponse,
)
from app.schemas.grade import (
    ExamTermCreate,
    ExamTermUpdate,
    ExamTermResponse,
    ExamScheduleCreate,
    ExamScheduleResponse,
    GradeResponse,
    ExamScheduleUpdate,
)
from app.schemas.attendance import (
    TeacherAttendanceCreate,
    DailyTeacherAttendanceBulkSubmit,
    TeacherAttendanceUpdate,
    TeacherAttendanceResponse,
    TeacherAttendanceSummaryResponse,
)
from app.services.staff_hr import (
    applicable_holiday_targets_for_staff,
    build_admin_attendance_summary,
    get_blocking_holiday,
    serialize_attendance_log,
    validate_employee_for_attendance,
)
from app.services.holiday_calendars import ensure_calendar_compatible_with_staff_type
from app.schemas.holiday import HolidayCreate, HolidayUpdate, HolidayResponse
from app.schemas.notification import NoticeCreate, NoticeUpdate, NoticeResponse
from app.schemas.gallery import AlbumCreate, AlbumUpdate, YoutubeLinkPayload
from app.schemas.accounting import (
    FeeStructureCreate,
    FeeStructureUpdate,
    FeeStructureResponse,
    MonthlyFeeStatusResponse,
    FeePaymentRequest,
    FeeAdjustmentRequest,
    FeeAdjustmentUpdate,
    FeeAdjustmentResponse,
    FeeReceiptResponse,
    SalaryPayoutRequest,
    SalaryAdjustmentRequest,
    SalaryLedgerEntryResponse,
    SalaryLedgerUpdate,
    SalaryHistoryUpdate,
    TeacherSalaryStatusResponse,
    SalaryHistoryResponse,
)
from app.schemas.application import ApplicationReviewRequest, ApplicationEnrollRequest, StudentApplicationResponse
from app.services.fee_cron import generate_monthly_fees_job
from app.services.payroll_engine import (
    PayrollEngineService,
    _q as _dec_q,
    compute_payout_status,
)
from app.services.notification_cron import NotificationCronService
from pydantic import BaseModel, Field

router = APIRouter(
    prefix="/admin",
    tags=["Admin Workspace Console"],
    dependencies=[Depends(require_any_staff)],
)

DOCS_STORAGE_DIR = "storage/documents"
GALLERY_STORAGE_DIR = "storage/gallery/public"

# ---------------------------------------------------------------------------
# Gallery upload policy (AGENTS.md "File Uploads" known issue)
# ---------------------------------------------------------------------------
# Content types -> canonical, server-controlled extension.  The extension is
# derived from the *declared* MIME type, never from the client filename.
ALLOWED_IMAGE_CONTENT_TYPES = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/webp": ".webp",
    "image/gif": ".gif",
}
ALLOWED_VIDEO_CONTENT_TYPES = {
    "video/mp4": ".mp4",
    "video/webm": ".webm",
    "video/quicktime": ".mov",
}
ALLOWED_DOCUMENT_CONTENT_TYPES = {
    **ALLOWED_IMAGE_CONTENT_TYPES,
    "application/pdf": ".pdf",
}
# WebP uses a RIFF container; both spill their format tag within the first
# 12 bytes, so the same signature check covers both.
MAX_IMAGE_UPLOAD_BYTES = 10 * 1024 * 1024      # 10 MB
MAX_VIDEO_UPLOAD_BYTES = 100 * 1024 * 1024     # 100 MB
MAX_DOCUMENT_UPLOAD_BYTES = 15 * 1024 * 1024   # 15 MB
MAGIC_CHECK_BYTES = 12


def _decrypt_and_validate_password(raw_or_encrypted: str) -> str:
    try:
        plain = resolve_incoming_password(raw_or_encrypted)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    validate_password_strength(plain)
    return plain


def _canonical_extension(content_type: str) -> str | None:
    norm = (content_type or "").split(";")[0].strip().lower()
    return (
        ALLOWED_IMAGE_CONTENT_TYPES.get(norm)
        or ALLOWED_VIDEO_CONTENT_TYPES.get(norm)
    )


def _matches_magic_number(data: bytes, content_type: str) -> bool:
    head = data[:MAGIC_CHECK_BYTES]
    norm = (content_type or "").split(";")[0].strip().lower()
    if norm in ("image/png",):
        return head.startswith(b"\x89PNG\r\n\x1a\n")
    if norm in ("image/jpeg",):
        return head.startswith(b"\xff\xd8\xff")
    if norm in ("image/gif",):
        return head.startswith(b"GIF87a") or head.startswith(b"GIF89a")
    if norm in ("image/webp",):
        return len(head) >= 12 and head[:4] == b"RIFF" and head[8:12] == b"WEBP"
    if norm in ("video/mp4", "video/quicktime"):
        return len(head) >= 12 and head[4:8] == b"ftyp"
    if norm in ("video/webm",):
        return len(head) >= 4 and head[:4] == b"\x1a\x45\xdf\xa3"
    return False


async def _read_upload_limited(file: UploadFile, max_bytes: int) -> bytes:
    """Read an UploadFile without letting it exceed `max_bytes`."""
    chunks: list[bytes] = []
    total = 0
    while True:
        chunk = await file.read(1024 * 1024)
        if not chunk:
            break
        total += len(chunk)
        if total > max_bytes:
            raise HTTPException(
                status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                detail="File too large",
            )
        chunks.append(chunk)
    return b"".join(chunks)


def _safe_storage_path(directory: str, filename: str) -> str:
    """Join `directory` + `filename` ensuring the result stays inside dir."""
    filename = os.path.basename(filename)
    resolved_dir = os.path.realpath(directory)
    candidate = os.path.join(directory, filename)
    resolved_candidate = os.path.realpath(candidate)
    prefix = resolved_dir + os.sep
    if not (resolved_candidate == resolved_dir or resolved_candidate.startswith(prefix)):
        raise HTTPException(status_code=400, detail="Invalid file path")
    return candidate


async def _save_validated_document(
    file: UploadFile,
    *,
    image_only: bool = False,
) -> str:
    content_type = (file.content_type or "").split(";")[0].strip().lower()
    allowed = ALLOWED_IMAGE_CONTENT_TYPES if image_only else ALLOWED_DOCUMENT_CONTENT_TYPES
    if content_type not in allowed:
        allowed_label = "PNG, JPEG, WebP, GIF" if image_only else "PNG, JPEG, WebP, GIF, PDF"
        raise HTTPException(
            status_code=400,
            detail=f"Unsupported file type. Allowed: {allowed_label}.",
        )
    ext = allowed[content_type]

    data = await _read_upload_limited(
        file, MAX_IMAGE_UPLOAD_BYTES if image_only else MAX_DOCUMENT_UPLOAD_BYTES
    )
    if not data:
        raise HTTPException(status_code=400, detail="Empty file")

    if content_type == "application/pdf":
        if not data[:5].startswith(b"%PDF-"):
            raise HTTPException(status_code=400, detail="Invalid PDF file header.")
    elif not _matches_magic_number(data, content_type):
        raise HTTPException(
            status_code=400,
            detail="File content does not match the declared image type.",
        )

    os.makedirs(DOCS_STORAGE_DIR, exist_ok=True)
    filename = f"{uuid.uuid4().hex}{ext}"
    saved_path = _safe_storage_path(DOCS_STORAGE_DIR, filename)
    with open(saved_path, "wb") as buffer:
        buffer.write(data)
    return saved_path


# =============================================================================
# Role / bootstrap helpers
# =============================================================================

async def _get_or_create_role(db: AsyncSession, role_name: str) -> Role:
    query = select(Role).where(Role.role_name == role_name)
    role = (await db.execute(query)).scalar_one_or_none()
    if not role:
        role = Role(role_name=role_name)
        db.add(role)
        await db.commit()
        await db.refresh(role)
    return role


async def _assign_role(db: AsyncSession, user: User, role_name: str) -> None:
    role = await _get_or_create_role(db, role_name)
    # Ensure no duplicate assignment
    existing = await db.execute(
        select(UserRole).where(UserRole.user_id == str(user.id), UserRole.role_id == role.id)
    )
    if not existing.scalar_one_or_none():
        db.add(UserRole(user_id=str(user.id), role_id=role.id))
        await db.commit()


# =============================================================================
# Academic structure
# =============================================================================

@router.post("/academic-sessions", response_model=AcademicSessionResponse, status_code=201, dependencies=[Depends(require_permission("academic:write"))])
async def create_academic_session(payload: AcademicSessionCreate, db: AsyncSession = Depends(get_async_db)):
    if payload.end_date <= payload.start_date:
        raise HTTPException(status_code=400, detail="end_date must be after start_date")
    already = await db.execute(select(AcademicSession).where(AcademicSession.session_name == payload.session_name))
    if already.scalar_one_or_none():
        raise HTTPException(status_code=400, detail="Academic session already exists")
    session = AcademicSession(**payload.model_dump())
    db.add(session)
    await db.commit()
    await db.refresh(session)
    return session


@router.get("/academic-sessions", response_model=List[AcademicSessionResponse], dependencies=[Depends(require_permission("academic:read"))])
async def list_academic_sessions(db: AsyncSession = Depends(get_async_db)):
    return (await db.execute(select(AcademicSession).order_by(AcademicSession.start_date.desc()))).scalars().all()


@router.put("/academic-sessions/{session_id}", response_model=AcademicSessionResponse, dependencies=[Depends(require_permission("academic:write"))])
async def update_academic_session(session_id: int, payload: AcademicSessionUpdate, db: AsyncSession = Depends(get_async_db)):
    session = await db.get(AcademicSession, session_id)
    if not session:
        raise HTTPException(status_code=404, detail="Academic session not found")
    for k, v in payload.model_dump(exclude_unset=True).items():
        setattr(session, k, v)
    if session.end_date <= session.start_date:
        raise HTTPException(status_code=400, detail="end_date must be after start_date")
    await db.commit()
    await db.refresh(session)
    return session


@router.delete("/academic-sessions/{session_id}", status_code=200, dependencies=[Depends(require_permission("academic:write"))])
async def delete_academic_session(session_id: int, db: AsyncSession = Depends(get_async_db)):
    session = await db.get(AcademicSession, session_id)
    if not session:
        raise HTTPException(status_code=404, detail="Academic session not found")
    if session.is_current:
        raise HTTPException(status_code=400, detail="Cannot delete the current academic session")
    enrollments = (await db.execute(
        select(StudentAcademicEnrollment.id)
        .join(ClassSection, ClassSection.id == StudentAcademicEnrollment.class_section_id)
        .where(ClassSection.academic_session_id == session_id)
        .limit(1)
    )).scalar_one_or_none()
    if enrollments:
        raise HTTPException(status_code=400, detail="Cannot delete academic session with enrollments")
    sections = (await db.execute(
        select(ClassSection.id).where(ClassSection.academic_session_id == session_id).limit(1)
    )).scalar_one_or_none()
    if sections:
        raise HTTPException(status_code=400, detail="Academic session has class sections; delete or reassign them first")
    await db.delete(session)
    await db.commit()
    return {"status": "success", "message": "Academic session deleted"}


@router.post("/classes", response_model=ClassResponse, status_code=201, dependencies=[Depends(require_permission("academic:write"))])
async def create_class(payload: ClassCreate, db: AsyncSession = Depends(get_async_db)):
    exists = await db.execute(select(Class).where(Class.class_name == payload.class_name))
    if exists.scalar_one_or_none():
        raise HTTPException(status_code=400, detail="Class name already exists")
    cls = Class(class_name=payload.class_name)
    db.add(cls)
    await db.commit()
    await db.refresh(cls)
    return cls


@router.get("/classes", response_model=List[ClassResponse], dependencies=[Depends(require_permission("academic:read"))])
async def list_classes(db: AsyncSession = Depends(get_async_db)):
    return (await db.execute(select(Class).order_by(Class.id))).scalars().all()


@router.post("/sections", response_model=SectionResponse, status_code=201, dependencies=[Depends(require_permission("academic:write"))])
async def create_section(payload: SectionCreate, db: AsyncSession = Depends(get_async_db)):
    exists = await db.execute(select(Section).where(Section.section_name == payload.section_name))
    if exists.scalar_one_or_none():
        raise HTTPException(status_code=400, detail="Section already exists")
    section = Section(section_name=payload.section_name)
    db.add(section)
    await db.commit()
    await db.refresh(section)
    return section


@router.get("/sections", response_model=List[SectionResponse], dependencies=[Depends(require_permission("academic:read"))])
async def list_sections(db: AsyncSession = Depends(get_async_db)):
    return (await db.execute(select(Section).order_by(Section.id))).scalars().all()


@router.post("/subjects", response_model=SubjectResponse, status_code=201, dependencies=[Depends(require_permission("academic:write"))])
async def create_subject(payload: SubjectCreate, db: AsyncSession = Depends(get_async_db)):
    exists = await db.execute(select(Subject).where(Subject.subject_code == payload.subject_code))
    if exists.scalar_one_or_none():
        raise HTTPException(status_code=400, detail="Subject code already exists")
    subject = Subject(subject_code=payload.subject_code, subject_name=payload.subject_name)
    db.add(subject)
    await db.commit()
    await db.refresh(subject)
    return subject


@router.get("/subjects", response_model=List[SubjectResponse], dependencies=[Depends(require_permission("academic:read"))])
async def list_subjects(db: AsyncSession = Depends(get_async_db)):
    return (await db.execute(select(Subject).order_by(Subject.id))).scalars().all()


@router.post("/class-sections", response_model=ClassSectionResponse, status_code=201, dependencies=[Depends(require_permission("academic:write"))])
async def create_class_section(payload: ClassSectionCreate, db: AsyncSession = Depends(get_async_db)):
    for model, fid in [(AcademicSession, payload.academic_session_id), (Class, payload.class_id), (Section, payload.section_id)]:
        if not await db.get(model, fid):
            raise HTTPException(status_code=404, detail=f"{model.__name__} not found")
    exists = await db.execute(
        select(ClassSection).where(
            ClassSection.academic_session_id == payload.academic_session_id,
            ClassSection.class_id == payload.class_id,
            ClassSection.section_id == payload.section_id,
        )
    )
    if exists.scalar_one_or_none():
        raise HTTPException(status_code=400, detail="Class section already exists for this session")
    cs = ClassSection(**payload.model_dump())
    db.add(cs)
    await db.commit()
    await db.refresh(cs)
    return cs


@router.get("/class-sections", response_model=List[ClassSectionResponse], dependencies=[Depends(require_permission("academic:read"))])
async def list_class_sections(
    academic_session_id: Optional[int] = None,
    db: AsyncSession = Depends(get_async_db),
):
    query = select(ClassSection)
    if academic_session_id:
        query = query.where(ClassSection.academic_session_id == academic_session_id)
    return (await db.execute(query.order_by(ClassSection.id))).scalars().all()


@router.post("/class-subjects", response_model=ClassSubjectResponse, status_code=201, dependencies=[Depends(require_permission("academic:write"))])
async def create_class_subject(payload: ClassSubjectCreate, db: AsyncSession = Depends(get_async_db)):
    for model, fid in [(ClassSection, payload.class_section_id), (Subject, payload.subject_id)]:
        if not await db.get(model, fid):
            raise HTTPException(status_code=404, detail=f"{model.__name__} not found")
    exists = await db.execute(
        select(ClassSubject).where(
            ClassSubject.class_section_id == payload.class_section_id,
            ClassSubject.subject_id == payload.subject_id,
        )
    )
    if exists.scalar_one_or_none():
        raise HTTPException(status_code=400, detail="Subject already mapped to this class section")
    cs = ClassSubject(**payload.model_dump())
    db.add(cs)
    await db.commit()
    await db.refresh(cs)
    return cs


@router.get("/class-subjects", response_model=List[ClassSubjectResponse], dependencies=[Depends(require_permission("academic:read"))])
async def list_class_subjects(
    class_section_id: Optional[int] = None,
    db: AsyncSession = Depends(get_async_db),
):
    query = select(ClassSubject)
    if class_section_id:
        query = query.where(ClassSubject.class_section_id == class_section_id)
    return (await db.execute(query.order_by(ClassSubject.id))).scalars().all()


# --- Academic CRUD updates / deletes (id-based) --------------------------------

@router.put("/classes/{class_id}", response_model=ClassResponse, dependencies=[Depends(require_permission("academic:write"))])
async def update_class(class_id: int, payload: ClassUpdate, db: AsyncSession = Depends(get_async_db)):
    cls = await db.get(Class, class_id)
    if not cls:
        raise HTTPException(status_code=404, detail="Class not found")
    for k, v in payload.model_dump(exclude_unset=True).items():
        if v is not None:
            setattr(cls, k, v)
    if payload.class_name:
        dup = (await db.execute(select(Class).where(Class.class_name == payload.class_name, Class.id != class_id))).scalar_one_or_none()
        if dup:
            raise HTTPException(status_code=400, detail="Class name already exists")
    await db.commit()
    await db.refresh(cls)
    return cls


@router.delete("/classes/{class_id}", status_code=200, dependencies=[Depends(require_permission("academic:write"))])
async def delete_class(class_id: int, db: AsyncSession = Depends(get_async_db)):
    cls = await db.get(Class, class_id)
    if not cls:
        raise HTTPException(status_code=404, detail="Class not found")
    in_use = (await db.execute(select(ClassSection.id).where(ClassSection.class_id == class_id).limit(1))).scalar_one_or_none()
    if in_use:
        raise HTTPException(status_code=400, detail="Class is referenced by class sections; reassign or delete those first")
    app_used = (await db.execute(select(StudentApplication.id).where(StudentApplication.applied_class_id == class_id).limit(1))).scalar_one_or_none()
    if app_used:
        raise HTTPException(status_code=400, detail="Class is referenced by admission applications; cannot delete")
    await db.delete(cls)
    await db.commit()
    return {"status": "success", "message": "Class deleted"}


@router.put("/sections/{section_id}", response_model=SectionResponse, dependencies=[Depends(require_permission("academic:write"))])
async def update_section(section_id: int, payload: SectionUpdate, db: AsyncSession = Depends(get_async_db)):
    section = await db.get(Section, section_id)
    if not section:
        raise HTTPException(status_code=404, detail="Section not found")
    if payload.section_name:
        dup = (await db.execute(select(Section).where(Section.section_name == payload.section_name, Section.id != section_id))).scalar_one_or_none()
        if dup:
            raise HTTPException(status_code=400, detail="Section already exists")
        section.section_name = payload.section_name
    await db.commit()
    await db.refresh(section)
    return section


@router.delete("/sections/{section_id}", status_code=200, dependencies=[Depends(require_permission("academic:write"))])
async def delete_section(section_id: int, db: AsyncSession = Depends(get_async_db)):
    section = await db.get(Section, section_id)
    if not section:
        raise HTTPException(status_code=404, detail="Section not found")
    in_use = (await db.execute(select(ClassSection.id).where(ClassSection.section_id == section_id).limit(1))).scalar_one_or_none()
    if in_use:
        raise HTTPException(status_code=400, detail="Section is referenced by class sections; reassign or delete those first")
    await db.delete(section)
    await db.commit()
    return {"status": "success", "message": "Section deleted"}


@router.put("/subjects/{subject_id}", response_model=SubjectResponse, dependencies=[Depends(require_permission("academic:write"))])
async def update_subject(subject_id: int, payload: SubjectUpdate, db: AsyncSession = Depends(get_async_db)):
    subject = await db.get(Subject, subject_id)
    if not subject:
        raise HTTPException(status_code=404, detail="Subject not found")
    data = payload.model_dump(exclude_unset=True)
    if data.get("subject_code"):
        dup = (await db.execute(select(Subject).where(Subject.subject_code == data["subject_code"], Subject.id != subject_id))).scalar_one_or_none()
        if dup:
            raise HTTPException(status_code=400, detail="Subject code already exists")
    for k, v in data.items():
        if v is not None:
            setattr(subject, k, v)
    await db.commit()
    await db.refresh(subject)
    return subject


@router.delete("/subjects/{subject_id}", status_code=200, dependencies=[Depends(require_permission("academic:write"))])
async def delete_subject(subject_id: int, db: AsyncSession = Depends(get_async_db)):
    subject = await db.get(Subject, subject_id)
    if not subject:
        raise HTTPException(status_code=404, detail="Subject not found")
    mapped = (await db.execute(select(ClassSubject.id).where(ClassSubject.subject_id == subject_id).limit(1))).scalar_one_or_none()
    if mapped:
        raise HTTPException(status_code=400, detail="Subject is mapped to class sections; remove the mappings first")
    await db.delete(subject)
    await db.commit()
    return {"status": "success", "message": "Subject deleted"}


@router.put("/class-sections/{cs_id}", response_model=ClassSectionResponse, dependencies=[Depends(require_permission("academic:write"))])
async def update_class_section(cs_id: int, payload: ClassSectionUpdate, db: AsyncSession = Depends(get_async_db)):
    cs = await db.get(ClassSection, cs_id)
    if not cs:
        raise HTTPException(status_code=404, detail="Class section not found")
    data = payload.model_dump(exclude_unset=True)
    for model, fid in [(AcademicSession, data.get("academic_session_id")), (Class, data.get("class_id")), (Section, data.get("section_id"))]:
        if fid is not None and not await db.get(model, fid):
            raise HTTPException(status_code=404, detail=f"{model.__name__} not found")
    if "academic_session_id" in data or "class_id" in data or "section_id" in data:
        dup = (await db.execute(
            select(ClassSection).where(
                ClassSection.academic_session_id == data.get("academic_session_id", cs.academic_session_id),
                ClassSection.class_id == data.get("class_id", cs.class_id),
                ClassSection.section_id == data.get("section_id", cs.section_id),
                ClassSection.id != cs_id,
            )
        )).scalar_one_or_none()
        if dup:
            raise HTTPException(status_code=400, detail="Class section already exists for this session")
    for k, v in data.items():
        if v is not None:
            setattr(cs, k, v)
    await db.commit()
    await db.refresh(cs)
    return cs


@router.delete("/class-sections/{cs_id}", status_code=200, dependencies=[Depends(require_permission("academic:write"))])
async def delete_class_section(cs_id: int, db: AsyncSession = Depends(get_async_db)):
    cs = await db.get(ClassSection, cs_id)
    if not cs:
        raise HTTPException(status_code=404, detail="Class section not found")
    has_enrollments = (await db.execute(select(StudentAcademicEnrollment.id).where(StudentAcademicEnrollment.class_section_id == cs_id).limit(1))).scalar_one_or_none()
    if has_enrollments:
        raise HTTPException(status_code=400, detail="Class section has student enrollments; deactivate enrollments first")
    has_subjects = (await db.execute(select(ClassSubject.id).where(ClassSubject.class_section_id == cs_id).limit(1))).scalar_one_or_none()
    if has_subjects:
        raise HTTPException(status_code=400, detail="Class section has subject mappings; remove the mappings first")
    await db.delete(cs)
    await db.commit()
    return {"status": "success", "message": "Class section deleted"}


@router.put("/class-subjects/{cs_id}", response_model=ClassSubjectResponse, dependencies=[Depends(require_permission("academic:write"))])
async def update_class_subject(cs_id: int, payload: ClassSubjectUpdate, db: AsyncSession = Depends(get_async_db)):
    mapping = await db.get(ClassSubject, cs_id)
    if not mapping:
        raise HTTPException(status_code=404, detail="Class subject mapping not found")
    data = payload.model_dump(exclude_unset=True)
    for model, fid in [(ClassSection, data.get("class_section_id")), (Subject, data.get("subject_id"))]:
        if fid is not None and not await db.get(model, fid):
            raise HTTPException(status_code=404, detail=f"{model.__name__} not found")
    if "class_section_id" in data or "subject_id" in data:
        dup = (await db.execute(
            select(ClassSubject).where(
                ClassSubject.class_section_id == data.get("class_section_id", mapping.class_section_id),
                ClassSubject.subject_id == data.get("subject_id", mapping.subject_id),
                ClassSubject.id != cs_id,
            )
        )).scalar_one_or_none()
        if dup:
            raise HTTPException(status_code=400, detail="Subject already mapped to this class section")
    for k, v in data.items():
        if v is not None:
            setattr(mapping, k, v)
    await db.commit()
    await db.refresh(mapping)
    return mapping


@router.delete("/class-subjects/{cs_id}", status_code=200, dependencies=[Depends(require_permission("academic:write"))])
async def delete_class_subject(cs_id: int, db: AsyncSession = Depends(get_async_db)):
    mapping = await db.get(ClassSubject, cs_id)
    if not mapping:
        raise HTTPException(status_code=404, detail="Class subject mapping not found")
    scheduled = (await db.execute(select(ExamSchedule.id).where(ExamSchedule.class_subject_id == cs_id).limit(1))).scalar_one_or_none()
    if scheduled:
        raise HTTPException(status_code=400, detail="Exam schedules reference this mapping; delete the schedules first")
    await db.delete(mapping)
    await db.commit()
    return {"status": "success", "message": "Class subject mapping deleted"}


# =============================================================================
# Onboarding (Admin / Teacher / Student)
# =============================================================================

@router.post("/admins", response_model=AdminResponse, status_code=201, dependencies=[Depends(require_admin)])
async def onboard_admin(payload: AdminCreate, db: AsyncSession = Depends(get_async_db)):
    plain_password = _decrypt_and_validate_password(payload.password)
    validate_password_strength(payload.password)
    email_exists = await db.execute(select(User).where(User.email == payload.email))
    if email_exists.scalar_one_or_none():
        raise HTTPException(status_code=400, detail="Email already registered")
    if payload.phone_number:
        phone_exists = await db.execute(select(User).where(User.phone_number == payload.phone_number))
        if phone_exists.scalar_one_or_none():
            raise HTTPException(status_code=400, detail="Phone number already registered")

    user = User(
        email=payload.email,
        phone_number=payload.phone_number,
        password_hash=hash_password(plain_password),
    )
    db.add(user)
    await db.commit()
    await db.refresh(user)

    admin = Admin(
        id=str(user.id),
        first_name=payload.first_name,
        last_name=payload.last_name,
        designation=payload.designation,
    )
    db.add(admin)
    await _assign_role(db, user, RoleNameEnum.ADMIN.value)

    return AdminResponse(
        id=str(user.id),
        first_name=admin.first_name,
        last_name=admin.last_name,
        designation=admin.designation,
        email=user.email,
        phone_number=user.phone_number,
        is_active=user.is_active,
    )


@router.get("/admins", response_model=List[AdminResponse], dependencies=[Depends(require_admin)])
async def list_admins(db: AsyncSession = Depends(get_async_db)):
    result = await db.execute(select(Admin).options(selectinload(Admin.user)).order_by(Admin.first_name))
    return [
        AdminResponse(
            id=str(a.id),
            first_name=a.first_name,
            last_name=a.last_name,
            designation=a.designation,
            email=a.user.email if a.user else None,
            phone_number=a.user.phone_number if a.user else None,
            is_active=a.user.is_active if a.user else False,
        )
        for a in result.scalars().all()
    ]


@router.get("/admins/{admin_id}", response_model=AdminResponse, dependencies=[Depends(require_admin)])
async def get_admin(admin_id: UUID, db: AsyncSession = Depends(get_async_db)):
    admin_id = str(admin_id)
    result = await db.execute(select(Admin).options(selectinload(Admin.user)).where(Admin.id == admin_id))
    admin = result.scalar_one_or_none()
    if not admin:
        raise HTTPException(status_code=404, detail="Admin not found")
    return AdminResponse(
        id=str(admin.id),
        first_name=admin.first_name,
        last_name=admin.last_name,
        designation=admin.designation,
        email=admin.user.email if admin.user else None,
        phone_number=admin.user.phone_number if admin.user else None,
        is_active=admin.user.is_active if admin.user else False,
    )


@router.put("/admins/{admin_id}", response_model=AdminResponse, dependencies=[Depends(require_super_admin)])
async def update_admin(
    admin_id: UUID,
    payload: AdminUpdate,
    db: AsyncSession = Depends(get_async_db),
    current_user: User = Depends(get_current_user),
):
    admin_id = str(admin_id)
    result = await db.execute(select(Admin).options(selectinload(Admin.user)).where(Admin.id == admin_id))
    admin = result.scalar_one_or_none()
    if not admin:
        raise HTTPException(status_code=404, detail="Admin not found")
    if not admin.user:
        raise HTTPException(status_code=400, detail="Admin record has no linked user account")

    # A SUPER_ADMIN must not rename/re-key their own account through this
    # endpoint (self-service password/profile changes live elsewhere).
    if str(current_user.id) == admin_id:
        raise HTTPException(
            status_code=400,
            detail="You cannot modify your own admin account through this endpoint.",
        )

    data = payload.model_dump(exclude_unset=True)
    for k in ("first_name", "last_name", "designation"):
        if data.get(k) is not None:
            setattr(admin, k, data[k])
    if data.get("email") is not None:
        dup = (await db.execute(select(User).where(User.email == data["email"], User.id != admin_id))).scalar_one_or_none()
        if dup:
            raise HTTPException(status_code=400, detail="Email already registered")
        admin.user.email = data["email"]
    if data.get("phone_number") is not None:
        dup = (await db.execute(select(User).where(User.phone_number == data["phone_number"], User.id != admin_id))).scalar_one_or_none()
        if dup:
            raise HTTPException(status_code=400, detail="Phone number already registered")
        admin.user.phone_number = data["phone_number"]
    if data.get("password") is not None:
        plain_password = _decrypt_and_validate_password(data["password"])
        admin.user.password_hash = hash_password(plain_password)
    await db.commit()
    await db.refresh(admin)
    return AdminResponse(
        id=str(admin.id),
        first_name=admin.first_name,
        last_name=admin.last_name,
        designation=admin.designation,
        email=admin.user.email,
        phone_number=admin.user.phone_number,
        is_active=admin.user.is_active,
    )


_DISALLOWED_EMPLOYEE_ASSIGN_ROLES = {
    RoleNameEnum.SUPER_ADMIN.value,
    RoleNameEnum.ADMIN.value,
    RoleNameEnum.STUDENT.value,
    RoleNameEnum.PARENT.value,
}


def _clean_optional_str(value: Optional[str]) -> Optional[str]:
    if value is None:
        return None
    stripped = value.strip()
    return stripped or None


async def _ensure_super_admin_deactivation_safe(
    db: AsyncSession,
    current_user: User,
    target_user_id: str,
) -> None:
    """Prevent self-deactivation or deactivating the last active SUPER_ADMIN."""
    if str(current_user.id) == target_user_id:
        raise HTTPException(
            status_code=400,
            detail="You cannot deactivate your own admin account.",
        )

    target_is_super_admin = (
        await db.execute(
            select(func.count(UserRole.user_id))
            .join(Role, Role.id == UserRole.role_id)
            .where(
                UserRole.user_id == target_user_id,
                Role.role_name == RoleNameEnum.SUPER_ADMIN.value,
            )
        )
    ).scalar_one() > 0
    if target_is_super_admin:
        active_super_admin_count = (
            await db.execute(
                select(func.count(User.id))
                .join(UserRole, UserRole.user_id == User.id)
                .join(Role, Role.id == UserRole.role_id)
                .where(
                    Role.role_name == RoleNameEnum.SUPER_ADMIN.value,
                    User.is_active.is_(True),
                )
            )
        ).scalar_one()
        if active_super_admin_count <= 1:
            raise HTTPException(
                status_code=400,
                detail="Cannot deactivate the last active SUPER_ADMIN account.",
            )


async def _guard_admin_linked_employee_mutation(
    db: AsyncSession,
    current_user: User,
    target_user: Optional[User],
    *,
    deactivating: bool = False,
) -> None:
    """Only a SUPER_ADMIN may link, edit, or deactivate an ADMIN/SUPER_ADMIN user."""
    if not target_user:
        return
    target_roles = {r.role_name for r in (target_user.roles or [])}
    if RoleNameEnum.ADMIN.value in target_roles or RoleNameEnum.SUPER_ADMIN.value in target_roles:
        if not user_is_super_admin(current_user):
            raise HTTPException(
                status_code=403,
                detail="Only a Super Admin can link or modify an ADMIN/SUPER_ADMIN employee account.",
            )
        if deactivating:
            await _ensure_super_admin_deactivation_safe(db, current_user, str(target_user.id))


async def _resolve_employee_roles(
    db: AsyncSession,
    *,
    current_user: User,
    staff_type: StaffTypeEnum,
    login_enabled: bool,
    role_ids: Optional[List[int]],
    for_existing_user: bool = False,
) -> List[Role]:
    """Validate and resolve roles for TEACHING vs NON_TEACHING staff onboarding/linking."""
    unique_ids = list(dict.fromkeys(role_ids or []))
    if not login_enabled:
        if unique_ids:
            raise HTTPException(status_code=400, detail="Non-login employees cannot be assigned portal roles.")
        if staff_type == StaffTypeEnum.TEACHING:
            raise HTTPException(status_code=400, detail="TEACHING employees must have portal login enabled.")
        return []

    selected_roles: List[Role] = []
    if unique_ids:
        selected_roles = list(
            (
                await db.execute(
                    select(Role)
                    .options(selectinload(Role.permissions))
                    .where(Role.id.in_(unique_ids))
                )
            ).scalars().all()
        )
        if len(selected_roles) < len(unique_ids):
            raise HTTPException(status_code=400, detail="One or more role_ids are invalid.")

    for role in selected_roles:
        if role.role_name in _DISALLOWED_EMPLOYEE_ASSIGN_ROLES:
            raise HTTPException(
                status_code=400,
                detail=f"Role '{role.role_name}' cannot be assigned through staff onboarding.",
            )
        if role.is_system and role.role_name != RoleNameEnum.TEACHER.value:
            raise HTTPException(
                status_code=400,
                detail=f"System role '{role.role_name}' cannot be assigned through staff onboarding.",
            )
        perm_codes = {p.permission_code for p in (role.permissions or [])}
        if PermissionCode.ALL.value in perm_codes:
            raise HTTPException(
                status_code=400,
                detail=f"Wildcard role '{role.role_name}' cannot be assigned as an operational role.",
            )
        if staff_type == StaffTypeEnum.NON_TEACHING and role.role_name == RoleNameEnum.TEACHER.value:
            raise HTTPException(
                status_code=400,
                detail="Cannot assign the TEACHER role to a NON_TEACHING employee.",
            )
        for code in perm_codes:
            if not user_has_permission(current_user, code):
                raise HTTPException(
                    status_code=403,
                    detail=f"Cannot assign role '{role.role_name}' granting permission '{code}' that you do not hold.",
                )

    if staff_type == StaffTypeEnum.NON_TEACHING:
        if not for_existing_user and not selected_roles:
            raise HTTPException(
                status_code=400,
                detail="NON_TEACHING employees with portal login must be assigned at least one operational role.",
            )
        return selected_roles

    # TEACHING staff must always hold the TEACHER system role.
    teacher_role = (
        await db.execute(select(Role).where(Role.role_name == RoleNameEnum.TEACHER.value))
    ).scalar_one_or_none()
    if not teacher_role:
        teacher_role = Role(role_name=RoleNameEnum.TEACHER.value, role_label="Teacher", is_system=True)
        db.add(teacher_role)
        await db.flush()
    if all(r.id != teacher_role.id for r in selected_roles):
        selected_roles.append(teacher_role)
    return selected_roles


async def _fetch_teacher_with_user(db: AsyncSession, teacher_id: str) -> Optional[Teacher]:
    result = await db.execute(
        select(Teacher)
        .options(
            selectinload(Teacher.user).selectinload(User.roles),
            selectinload(Teacher.user).selectinload(User.admin_profile),
        )
        .where(Teacher.id == teacher_id)
    )
    return result.scalar_one_or_none()


@router.delete("/admins/{admin_id}", response_model=AdminResponse, dependencies=[Depends(require_super_admin)])
async def deactivate_admin(
    admin_id: UUID,
    db: AsyncSession = Depends(get_async_db),
    current_user: User = Depends(get_current_user),
):
    admin_id = str(admin_id)
    result = await db.execute(select(Admin).options(selectinload(Admin.user)).where(Admin.id == admin_id))
    admin = result.scalar_one_or_none()
    if not admin:
        raise HTTPException(status_code=404, detail="Admin not found")

    await _ensure_super_admin_deactivation_safe(db, current_user, admin_id)

    if admin.user:
        admin.user.is_active = False
        await db.commit()
    await db.refresh(admin)
    return AdminResponse(
        id=str(admin.id),
        first_name=admin.first_name,
        last_name=admin.last_name,
        designation=admin.designation,
        email=admin.user.email if admin.user else None,
        phone_number=admin.user.phone_number if admin.user else None,
        is_active=admin.user.is_active if admin.user else False,
    )

@router.patch("/admins/{admin_id}/activate", response_model=AdminResponse, dependencies=[Depends(require_super_admin)])
async def activate_admin(
    admin_id: UUID,
    db: AsyncSession = Depends(get_async_db),
):
    admin_id = str(admin_id)
    result = await db.execute(
        select(Admin).options(selectinload(Admin.user)).where(Admin.id == admin_id)
    )
    admin = result.scalar_one_or_none()
    if not admin:
        raise HTTPException(status_code=404, detail="Admin not found")
    if not admin.user:
        raise HTTPException(status_code=400, detail="Admin record has no linked user account")

    admin.user.is_active = True
    await db.commit()
    await db.refresh(admin)
    return AdminResponse(
        id=str(admin.id),
        first_name=admin.first_name,
        last_name=admin.last_name,
        designation=admin.designation,
        email=admin.user.email,
        phone_number=admin.user.phone_number,
        is_active=admin.user.is_active,
    )


@router.post("/teachers", response_model=TeacherResponse, status_code=201, dependencies=[Depends(require_permission("teacher:write"))])
async def onboard_teacher(
    payload: TeacherCreate,
    db: AsyncSession = Depends(get_async_db),
    current_user: User = Depends(get_current_user),
):
    if payload.per_day_leave_deduction is not None and not user_is_super_admin(current_user):
        raise HTTPException(
            status_code=403,
            detail="Only a Super Admin can set or modify per-day leave deduction rates.",
        )

    clean_phone = _clean_optional_str(payload.phone_number)
    clean_emp_code = payload.employee_code.strip()
    clean_first_name = payload.first_name.strip()
    clean_last_name = _clean_optional_str(payload.last_name)
    clean_designation = _clean_optional_str(payload.designation)
    clean_qualification = _clean_optional_str(payload.qualification)

    if not clean_emp_code or not clean_first_name:
        raise HTTPException(status_code=400, detail="employee_code and first_name are required.")

    assigned_roles = await _resolve_employee_roles(
        db,
        current_user=current_user,
        staff_type=payload.staff_type,
        login_enabled=payload.login_enabled,
        role_ids=payload.role_ids,
        for_existing_user=False,
    )

    if payload.login_enabled:
        clean_email = str(payload.email).strip()
        if clean_email.lower().endswith(".invalid"):
            raise HTTPException(status_code=400, detail="Login-enabled employees cannot use a .invalid email.")
        plain_password = _decrypt_and_validate_password(payload.password or "")
        password_hash = hash_password(plain_password)
        user_is_active = True
        email_exists = await db.execute(select(User).where(User.email == clean_email))
        if email_exists.scalar_one_or_none():
            raise HTTPException(status_code=400, detail="Email already registered")
    else:
        if payload.email is not None or payload.password is not None:
            raise HTTPException(
                status_code=400,
                detail="Do not provide email or password when login_enabled is false.",
            )
        clean_email = f"nonlogin-{uuid.uuid4().hex}@staff.internal.invalid"
        password_hash = hash_password(secrets.token_urlsafe(48))
        user_is_active = False

    emp_exists = await db.execute(select(Teacher).where(Teacher.employee_code == clean_emp_code))
    if emp_exists.scalar_one_or_none():
        raise HTTPException(status_code=400, detail="Employee code already in use")
    if clean_phone:
        phone_exists = await db.execute(select(User).where(User.phone_number == clean_phone))
        if phone_exists.scalar_one_or_none():
            raise HTTPException(status_code=400, detail="Phone number already registered")

    user = User(
        email=clean_email,
        phone_number=clean_phone,
        password_hash=password_hash,
        is_active=user_is_active,
    )
    db.add(user)
    await db.flush()

    teacher = Teacher(
        id=str(user.id),
        employee_code=clean_emp_code,
        staff_type=payload.staff_type.value,
        designation=clean_designation,
        first_name=clean_first_name,
        last_name=clean_last_name,
        gender=payload.gender.value if payload.gender else None,
        date_of_birth=payload.date_of_birth,
        joining_date=payload.joining_date,
        leaving_date=payload.leaving_date,
        qualification=clean_qualification,
        base_salary=payload.base_salary,
        per_day_leave_deduction=payload.per_day_leave_deduction,
        status=TeacherStatusEnum.ACTIVE,
    )
    db.add(teacher)
    for role in assigned_roles:
        db.add(UserRole(user_id=str(user.id), role_id=role.id))

    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(status_code=400, detail="Employee with these unique details already exists")

    loaded = await _fetch_teacher_with_user(db, str(teacher.id))
    return _teacher_response(loaded, loaded.user)


@router.post("/teachers/link-existing", response_model=TeacherResponse, status_code=201, dependencies=[Depends(require_permission("teacher:write"))])
async def link_existing_user_as_employee(
    payload: TeacherLinkExistingCreate,
    db: AsyncSession = Depends(get_async_db),
    current_user: User = Depends(get_current_user),
):
    """Link an existing User (e.g. Admin / FEE_ADMIN / LIB_ADMIN) to a Teacher profile
    without creating a duplicate User account."""
    if payload.per_day_leave_deduction is not None and not user_is_super_admin(current_user):
        raise HTTPException(
            status_code=403,
            detail="Only a Super Admin can set or modify per-day leave deduction rates.",
        )

    target_user_id = str(payload.user_id)
    user = (
        await db.execute(
            select(User)
            .options(
                selectinload(User.roles).selectinload(Role.permissions),
                selectinload(User.admin_profile),
                selectinload(User.teacher_profile),
                selectinload(User.student_profile),
            )
            .where(User.id == target_user_id)
        )
    ).scalar_one_or_none()
    if not user:
        raise HTTPException(status_code=404, detail="User not found")
    if user.teacher_profile:
        raise HTTPException(status_code=400, detail="User already has an employee profile")

    existing_roles = {r.role_name for r in (user.roles or [])}
    has_parent_link = (
        await db.execute(
            select(StudentParentLink.id)
            .where(StudentParentLink.parent_user_id == target_user_id)
            .limit(1)
        )
    ).scalar_one_or_none()
    if (
        user.student_profile is not None
        or has_parent_link is not None
        or RoleNameEnum.PARENT.value in existing_roles
        or RoleNameEnum.STUDENT.value in existing_roles
    ):
        raise HTTPException(
            status_code=400,
            detail="Parent and Student accounts cannot be converted into employee profiles.",
        )

    if not user.is_active:
        raise HTTPException(status_code=400, detail="Cannot link an inactive user account")

    await _guard_admin_linked_employee_mutation(db, current_user, user, deactivating=False)

    if payload.staff_type == StaffTypeEnum.NON_TEACHING and RoleNameEnum.TEACHER.value in existing_roles:
        raise HTTPException(
            status_code=400,
            detail="User holds the TEACHER role; remove the TEACHER role before linking as NON_TEACHING.",
        )

    clean_emp_code = payload.employee_code.strip()
    clean_first_name = payload.first_name.strip()
    if not clean_emp_code or not clean_first_name:
        raise HTTPException(status_code=400, detail="employee_code and first_name are required.")

    emp_exists = await db.execute(select(Teacher).where(Teacher.employee_code == clean_emp_code))
    if emp_exists.scalar_one_or_none():
        raise HTTPException(status_code=400, detail="Employee code already in use")

    roles_to_add = await _resolve_employee_roles(
        db,
        current_user=current_user,
        staff_type=payload.staff_type,
        login_enabled=True,
        role_ids=payload.role_ids,
        for_existing_user=True,
    )

    resolved_designation = _clean_optional_str(payload.designation)
    if resolved_designation is None and user.admin_profile is not None:
        resolved_designation = _clean_optional_str(user.admin_profile.designation)

    teacher = Teacher(
        id=target_user_id,
        employee_code=clean_emp_code,
        staff_type=payload.staff_type.value,
        designation=resolved_designation,
        first_name=clean_first_name,
        last_name=_clean_optional_str(payload.last_name),
        gender=payload.gender.value if payload.gender else None,
        date_of_birth=payload.date_of_birth,
        joining_date=payload.joining_date,
        leaving_date=payload.leaving_date,
        qualification=_clean_optional_str(payload.qualification),
        base_salary=payload.base_salary,
        per_day_leave_deduction=payload.per_day_leave_deduction,
        status=TeacherStatusEnum.ACTIVE,
    )
    db.add(teacher)

    existing_role_ids = {r.id for r in (user.roles or [])}
    for role in roles_to_add:
        if role.id not in existing_role_ids:
            db.add(UserRole(user_id=target_user_id, role_id=role.id))

    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(status_code=400, detail="Employee profile or role mapping already exists")

    loaded = await _fetch_teacher_with_user(db, target_user_id)
    return _teacher_response(loaded, loaded.user)


def _teacher_response(teacher: Teacher, user: Optional[User]) -> TeacherResponse:
    return build_teacher_response(teacher, user)

async def _get_student_outstanding_balance(db: AsyncSession, student_id: str) -> float:
    monthly_q = (
        select(
            func.coalesce(
                func.sum(StudentMonthlyFeeStatus.total_due - StudentMonthlyFeeStatus.total_paid),
                0.0,
            )
        )
        .join(
            StudentAcademicEnrollment,
            StudentAcademicEnrollment.id == StudentMonthlyFeeStatus.enrollment_id,
        )
        .where(
            StudentAcademicEnrollment.student_id == student_id,
            StudentMonthlyFeeStatus.status != FeeStatusEnum.PAID.value,
        )
    )
    monthly_due = float((await db.execute(monthly_q)).scalar() or 0.0)
    adj_q = (
        select(
            func.coalesce(
                func.sum(
                    case(
                        (
                            FeeLedgerAdjustment.adjustment_type == AdjustmentTypeEnum.FINE.value,
                            func.abs(FeeLedgerAdjustment.amount),
                        ),
                        else_=-func.abs(FeeLedgerAdjustment.amount),
                    )
                ),
                0.0,
            )
        )
        .join(
            StudentAcademicEnrollment,
            StudentAcademicEnrollment.id == FeeLedgerAdjustment.enrollment_id,
        )
        .where(
            StudentAcademicEnrollment.student_id == student_id,
            ~FeeLedgerAdjustment.reason.like("Monthly fee collection for%"),
        )
    )
    adj_net = float((await db.execute(adj_q)).scalar() or 0.0)

    return max(0.0, round(monthly_due + adj_net, 2))


def _build_student_response(student: Student, outstanding_balance: float = 0.0) -> StudentResponse:
    resolved_email = student.email or (student.user.email if getattr(student, "user", None) else None)
    resolved_secondary = student.secondary_phone or (
        student.user.phone_number if getattr(student, "user", None) else None
    )
    return StudentResponse(
        id=str(student.id),
        admission_number=student.admission_number,
        first_name=student.first_name,
        last_name=student.last_name,
        date_of_birth=student.date_of_birth,
        gender=student.gender,
        father_name=student.father_name,
        mother_name=student.mother_name,
        guardian_phone=student.guardian_phone,
        secondary_phone=resolved_secondary,
        email= resolved_email,
        address=student.address,
        admission_date=student.admission_date,
        outstanding_balance=outstanding_balance,
        profile_photo_url= student.profile_photo_url,
        id_document_url= student.id_document_url,
        birth_certificate_url= student.birth_certificate_url,
        has_login=bool(student.user_id),
    )


@router.post("/students", response_model=StudentResponse, status_code=201, dependencies=[Depends(require_permission("student:write"))])
async def onboard_student(
    first_name: str = Form(...),
    last_name: Optional[str] = Form(None),
    date_of_birth: str = Form(...),
    gender: str = Form(...),
    father_name: Optional[str] = Form(None),
    mother_name: Optional[str] = Form(None),
    guardian_phone: str = Form(...),
    secondary_phone: Optional[str] = Form(None),
    address: str = Form(...),
    admission_date: str = Form(...),
    email: Optional[str] = Form(None),
    password: Optional[str] = Form(None),
    phone_number: Optional[str] = Form(None),
    class_section_id: Optional[int] = Form(None),
    roll_number: Optional[int] = Form(None),
    db: AsyncSession = Depends(get_async_db),
):
    admission_number = f"EPS-{date.today().year}-{uuid.uuid4().hex[:6].upper()}"

    gender = gender.strip() if isinstance(gender, str) else gender
    valid_genders = {g.value for g in GenderEnum}
    if gender not in valid_genders:
        raise HTTPException(
            status_code=422,
            detail=f"gender must be one of {sorted(valid_genders)}",
        )

    if password is not None and password.strip() != "":
        try:
            password = _decrypt_and_validate_password(password)
        except ValueError as e:
            raise HTTPException(status_code=422, detail=str(e))
    else:
        password = None

    # Normalize optional blank strings to None
    clean_last_name = last_name.strip() if last_name and last_name.strip() else None
    clean_father_name = father_name.strip() if father_name and father_name.strip() else None
    clean_mother_name = mother_name.strip() if mother_name and mother_name.strip() else None
    clean_email = email.strip() if email and email.strip() else None
    resolved_secondary_phone = (
        secondary_phone.strip()
        if secondary_phone and secondary_phone.strip()
        else (phone_number.strip() if phone_number and phone_number.strip() else None)
    )

    student = Student(
        admission_number=admission_number,
        first_name=first_name.strip(),
        last_name=clean_last_name,
        date_of_birth=date.fromisoformat(date_of_birth),
        gender=gender,
        father_name=clean_father_name,
        mother_name=clean_mother_name,
        guardian_phone=guardian_phone.strip(),
        secondary_phone=resolved_secondary_phone,
        email=clean_email,
        address=address.strip(),
        admission_date=date.fromisoformat(admission_date),
    )
    db.add(student)
    await db.commit()
    await db.refresh(student)

    # Create optional login user for the student
    if clean_email and password:
        try:
            user = User(
                email=clean_email,
                phone_number=resolved_secondary_phone,
                password_hash=hash_password(password),
            )
            db.add(user)
            await db.commit()
            await db.refresh(user)
            student.user_id = str(user.id)
            await _assign_role(db, user, RoleNameEnum.STUDENT.value)
            await db.commit()
        except Exception:
            await db.rollback()

    # Optionally enroll immediately
    if class_section_id and roll_number is not None:
        target_cs = await db.get(ClassSection, class_section_id)
        if target_cs:
            session_dup = (await db.execute(
                select(StudentAcademicEnrollment)
                .join(ClassSection, ClassSection.id == StudentAcademicEnrollment.class_section_id)
                .where(
                    StudentAcademicEnrollment.student_id == str(student.id),
                    StudentAcademicEnrollment.enrollment_status == EnrollmentStatusEnum.ACTIVE.value,
                    ClassSection.academic_session_id == target_cs.academic_session_id,
                )
            )).scalar_one_or_none()
            if session_dup:
                raise HTTPException(status_code=400, detail="Student already has an active enrollment in this academic session")

            dup_roll = (await db.execute(
                select(StudentAcademicEnrollment).where(
                    StudentAcademicEnrollment.class_section_id == class_section_id,
                    StudentAcademicEnrollment.roll_number == roll_number,
                )
            )).scalar_one_or_none()
            if dup_roll:
                raise HTTPException(
                    status_code=400,
                    detail=f"Roll number {roll_number} already taken in this class section",
                )

        enrollment = StudentAcademicEnrollment(
            student_id=str(student.id),
            class_section_id=class_section_id,
            roll_number=roll_number,
            enrollment_status=EnrollmentStatusEnum.ACTIVE.value,
        )
        db.add(enrollment)
        await db.commit()

    await db.refresh(student)
    return _build_student_response(student, outstanding_balance=0.0)


@router.get("/students", response_model=List[StudentResponse], dependencies=[Depends(require_permission("student:read"))])
async def list_students(db: AsyncSession = Depends(get_async_db)):
    result = await db.execute(
        select(Student).options(selectinload(Student.user)).order_by(Student.first_name)
    )
    students = result.scalars().all()

    balance_map: dict[str, float] = {}

    bal_rows = (
        await db.execute(
            select(
                StudentAcademicEnrollment.student_id,
                func.coalesce(
                    func.sum(StudentMonthlyFeeStatus.total_due - StudentMonthlyFeeStatus.total_paid),
                    0.0,
                ),
            )
            .join(
                StudentMonthlyFeeStatus,
                StudentMonthlyFeeStatus.enrollment_id == StudentAcademicEnrollment.id,
            )
            .where(StudentMonthlyFeeStatus.status != FeeStatusEnum.PAID.value)
            .group_by(StudentAcademicEnrollment.student_id)
        )
    ).all()
    for sid, bal in bal_rows:
        balance_map[str(sid)] = balance_map.get(str(sid), 0.0) + float(bal or 0.0)

    adj_rows = (
        await db.execute(
            select(
                StudentAcademicEnrollment.student_id,
                func.coalesce(
                    func.sum(
                        case(
                            (
                                FeeLedgerAdjustment.adjustment_type == AdjustmentTypeEnum.FINE.value,
                                func.abs(FeeLedgerAdjustment.amount),
                            ),
                            else_=-func.abs(FeeLedgerAdjustment.amount),
                        )
                    ),
                    0.0,
                ),
            )
            .join(
                FeeLedgerAdjustment,
                FeeLedgerAdjustment.enrollment_id == StudentAcademicEnrollment.id,
            )
            .where(~FeeLedgerAdjustment.reason.like("Monthly fee collection for%"))
            .group_by(StudentAcademicEnrollment.student_id)
        )
    ).all()
    for sid, adj in adj_rows:
        balance_map[str(sid)] = balance_map.get(str(sid), 0.0) + float(adj or 0.0)

    return [
        _build_student_response(
            s, outstanding_balance=max(0.0, round(balance_map.get(str(s.id), 0.0), 2))
        )
        for s in students
    ]


@router.get("/students/{student_id}", response_model=StudentResponse, dependencies=[Depends(require_permission("student:read"))])
async def get_student(student_id: UUID, db: AsyncSession = Depends(get_async_db)):
    student_id = str(student_id)
    result = await db.execute(
        select(Student).options(selectinload(Student.user)).where(Student.id == student_id)
    )
    student = result.scalar_one_or_none()
    if not student:
        raise HTTPException(status_code=404, detail="Student not found")
    balance = await _get_student_outstanding_balance(db, student_id)
    return _build_student_response(student, outstanding_balance=balance)


@router.post("/students/{student_id}", response_model=StudentResponse, dependencies=[Depends(require_permission("student:write"))])
async def update_student(student_id: UUID, payload: StudentUpdate, db: AsyncSession = Depends(get_async_db)):
    student_id = str(student_id)
    result = await db.execute(
        select(Student).options(selectinload(Student.user)).where(Student.id == student_id)
    )
    student = result.scalar_one_or_none()
    if not student:
        raise HTTPException(status_code=404, detail="Student not found")

    data = payload.model_dump(exclude_unset=True)
    password = data.pop("password", None)
    email = data.pop("email", None)
    phone_number = data.pop("phone_number", None)
    secondary_phone = data.pop("secondary_phone", None)

    if "gender" in data and data["gender"] is not None:
        data["gender"] = data["gender"].value

    for k, v in data.items():
        setattr(student, k, v)

    # Store secondary_phone (or phone_number alias) directly on Student
    resolved_secondary = secondary_phone if secondary_phone is not None else phone_number
    if resolved_secondary is not None:
        student.secondary_phone = resolved_secondary.strip() or None

    # Store email directly on Student AND sync to User login if present
    if email is not None:
        student.email = email
        if student.user:
            dup = await db.execute(
                select(User).where(User.email == email, User.id != student.user.id)
            )
            if dup.scalar_one_or_none():
                raise HTTPException(status_code=400, detail="Email already registered")
            student.user.email = email

    if resolved_secondary is not None and student.user:
        clean_phone = resolved_secondary.strip() or None
        if clean_phone:
            dup = await db.execute(
                select(User).where(User.phone_number == clean_phone, User.id != student.user.id)
            )
            if dup.scalar_one_or_none():
                raise HTTPException(status_code=400, detail="Phone number already registered")
        student.user.phone_number = clean_phone

    if password:
        try:
            plain_password = _decrypt_and_validate_password(password)
        except ValueError as e:
            raise HTTPException(status_code=422, detail=str(e))
        if student.user:
            student.user.password_hash = hash_password(plain_password)
        else:
            login_email = student.email
            if not login_email:
                raise HTTPException(
                    status_code=400,
                    detail="Student email is required to create a login account",
                )
            dup_email = await db.execute(select(User).where(User.email == login_email))
            if dup_email.scalar_one_or_none():
                raise HTTPException(status_code=400, detail="Email already registered")
            if student.secondary_phone:
                dup_phone = await db.execute(
                    select(User).where(User.phone_number == student.secondary_phone)
                )
                if dup_phone.scalar_one_or_none():
                    raise HTTPException(status_code=400, detail="Phone number already registered")
            new_user = User(
                email=login_email,
                phone_number=student.secondary_phone,
                password_hash=hash_password(plain_password),
            )
            db.add(new_user)
            await db.flush()
            student.user_id = str(new_user.id)
            await _assign_role(db, new_user, RoleNameEnum.STUDENT.value)

    await db.commit()
    result = await db.execute(
        select(Student).options(selectinload(Student.user)).where(Student.id == student_id)
    )
    student = result.scalar_one()
    balance = await _get_student_outstanding_balance(db, student_id)
    return _build_student_response(student, outstanding_balance=balance)


@router.put("/students/{student_id}", response_model=StudentResponse, dependencies=[Depends(require_permission("student:write"))])
async def put_student(student_id: UUID, payload: StudentUpdate, db: AsyncSession = Depends(get_async_db)):
    """Proper PUT update for a student (mirrors the legacy POST-based update)."""
    return await update_student(student_id, payload, db)


@router.delete("/students/{student_id}", response_model=StudentResponse, dependencies=[Depends(require_permission("student:write"))])
async def deactivate_student(student_id: UUID, db: AsyncSession = Depends(get_async_db)):
    student_id = str(student_id)
    result = await db.execute(
        select(Student).options(selectinload(Student.user)).where(Student.id == student_id)
    )
    student = result.scalar_one_or_none()
    if not student:
        raise HTTPException(status_code=404, detail="Student not found")
    active_enrollments = (await db.execute(
        select(StudentAcademicEnrollment).where(
            StudentAcademicEnrollment.student_id == student_id,
            StudentAcademicEnrollment.enrollment_status == EnrollmentStatusEnum.ACTIVE.value,
        )
    )).scalars().all()
    for enroll in active_enrollments:
        enroll.enrollment_status = EnrollmentStatusEnum.CANCELLED.value
    if student.user:
        student.user.is_active = False
    await db.commit()
    result = await db.execute(
        select(Student).options(selectinload(Student.user)).where(Student.id == student_id)
    )
    student = result.scalar_one()
    balance = await _get_student_outstanding_balance(db, student_id)
    return _build_student_response(student, outstanding_balance=balance)

@router.get("/teachers", response_model=List[TeacherResponse], dependencies=[Depends(require_permission("teacher:read"))])
async def list_teachers(
    status: Optional[str] = None,
    staff_type: Optional[StaffTypeEnum] = None,
    designation: Optional[str] = None,
    db: AsyncSession = Depends(get_async_db),
):
    query = select(Teacher).options(selectinload(Teacher.user).selectinload(User.roles))
    if status:
        norm = status.strip().upper()
        if norm == "INACTIVE":
            query = query.where(Teacher.status != TeacherStatusEnum.ACTIVE)
        else:
            query = query.where(Teacher.status == TeacherStatusEnum(norm))
    if staff_type is not None:
        query = query.where(Teacher.staff_type == staff_type.value)
    if designation:
        query = query.where(Teacher.designation.ilike(f"%{designation.strip()}%"))
    result = await db.execute(query.order_by(Teacher.first_name))
    return [_teacher_response(t, t.user) for t in result.scalars().all()]

@router.get("/teachers/{teacher_id}", response_model=TeacherResponse, dependencies=[Depends(require_permission("teacher:read"))])
async def get_teacher(teacher_id: UUID, db: AsyncSession = Depends(get_async_db)):
    teacher = await _fetch_teacher_with_user(db, str(teacher_id))
    if not teacher:
        raise HTTPException(status_code=404, detail="Teacher not found")
    return _teacher_response(teacher, teacher.user)

@router.post("/teachers/{teacher_id}", response_model=TeacherResponse, dependencies=[Depends(require_permission("teacher:write"))])
async def update_teacher(
    teacher_id: UUID,
    payload: TeacherUpdate,
    db: AsyncSession = Depends(get_async_db),
    current_user: User = Depends(get_current_user),
):
    teacher_id = str(teacher_id)
    teacher = await _fetch_teacher_with_user(db, teacher_id)
    if not teacher:
        raise HTTPException(status_code=404, detail="Teacher not found")

    data = payload.model_dump(exclude_unset=True)
    if "per_day_leave_deduction" in data and not user_is_super_admin(current_user):
        raise HTTPException(
            status_code=403,
            detail="Only a Super Admin can set or modify per-day leave deduction rates.",
        )

    new_status = teacher.status
    if "status" in data and data["status"] is not None:
        raw_status = data["status"].value if hasattr(data["status"], "value") else str(data["status"])
        new_status = TeacherStatusEnum(raw_status)
        data["status"] = new_status
        if new_status == TeacherStatusEnum.LEFT and not teacher.leaving_date and "leaving_date" not in data:
            data["leaving_date"] = date.today()
        elif new_status == TeacherStatusEnum.ACTIVE and "leaving_date" not in data:
            data["leaving_date"] = None

    await _guard_admin_linked_employee_mutation(
        db,
        current_user,
        teacher.user,
        deactivating=(
            new_status in (TeacherStatusEnum.LEFT, TeacherStatusEnum.SUSPENDED)
            or data.get("login_enabled") is False
        ),
    )

    target_staff_type = StaffTypeEnum(teacher.staff_type)
    if "staff_type" in data and data["staff_type"] is not None:
        target_staff_type = (
            data["staff_type"]
            if isinstance(data["staff_type"], StaffTypeEnum)
            else StaffTypeEnum(str(data["staff_type"]))
        )
        data["staff_type"] = target_staff_type.value

        if teacher.staff_type == StaffTypeEnum.TEACHING.value and target_staff_type == StaffTypeEnum.NON_TEACHING:
            has_class = (
                await db.execute(
                    select(TeacherClassAssignment.id)
                    .where(TeacherClassAssignment.teacher_id == teacher_id)
                    .limit(1)
                )
            ).scalar_one_or_none()
            has_subject = (
                await db.execute(
                    select(TeacherSubjectAssignment.id)
                    .where(TeacherSubjectAssignment.teacher_id == teacher_id)
                    .limit(1)
                )
            ).scalar_one_or_none()
            has_timetable = (
                await db.execute(
                    select(TimetableSlot.id)
                    .where(TimetableSlot.teacher_id == teacher_id)
                    .limit(1)
                )
            ).scalar_one_or_none()
            if has_class or has_subject or has_timetable:
                raise HTTPException(
                    status_code=400,
                    detail="Cannot change staff_type from TEACHING to NON_TEACHING while active class, subject, or timetable assignments exist.",
                )

    phone_number = data.pop("phone_number", None)
    password = data.pop("password", None)
    email = data.pop("email", None)
    login_enabled_param = data.pop("login_enabled", None)
    role_ids_param = data.pop("role_ids", None)
    has_role_ids_param = "role_ids" in payload.model_fields_set

    if "designation" in data:
        data["designation"] = _clean_optional_str(data["designation"])
    if "last_name" in data:
        data["last_name"] = _clean_optional_str(data["last_name"])
    if "qualification" in data:
        data["qualification"] = _clean_optional_str(data["qualification"])

    staff_type_changed = teacher.staff_type != target_staff_type.value
    if staff_type_changed and teacher.holiday_calendar_id is not None:
        assigned_calendar = await db.get(HolidayCalendar, teacher.holiday_calendar_id)
        if assigned_calendar is not None:
            try:
                ensure_calendar_compatible_with_staff_type(assigned_calendar, target_staff_type.value)
            except HTTPException as exc:
                raise HTTPException(
                    status_code=400,
                    detail=(
                        f"{exc.detail} Reassign or unassign the employee's holiday calendar via "
                        f"PUT /admin/teachers/{teacher_id}/holiday-calendar before changing staff_type."
                    ),
                ) from exc

    pending_phone = None
    update_phone = False
    pending_email = None
    update_email = False
    pending_password_hash = None
    pending_is_active = None
    pending_roles: Optional[List[Role]] = None

    if teacher.user:
        current_roles = list(teacher.user.roles or [])
        preserved_admin_roles = [
            r for r in current_roles
            if r.role_name in (RoleNameEnum.ADMIN.value, RoleNameEnum.SUPER_ADMIN.value)
        ]
        was_placeholder_email = (teacher.user.email or "").lower().endswith(".invalid")
        currently_non_login = was_placeholder_email or (
            not teacher.user.is_active and not current_roles
        )
        enabling_login_from_non_login = bool(login_enabled_param is True and currently_non_login)

        if phone_number is not None and phone_number != teacher.user.phone_number:
            clean_phone = _clean_optional_str(phone_number)
            if clean_phone:
                dup = await db.execute(
                    select(User).where(User.phone_number == clean_phone, User.id != teacher.user.id)
                )
                if dup.scalar_one_or_none():
                    raise HTTPException(status_code=400, detail="Phone number already registered")
            pending_phone = clean_phone
            update_phone = True

        target_is_placeholder_email = was_placeholder_email
        if email is not None and email != teacher.user.email:
            clean_email = str(email).strip()
            if clean_email.lower().endswith(".invalid") and login_enabled_param is not False:
                raise HTTPException(status_code=400, detail="Login-enabled employees cannot use a .invalid email.")
            dup = await db.execute(
                select(User).where(User.email == clean_email, User.id != teacher.user.id)
            )
            if dup.scalar_one_or_none():
                raise HTTPException(status_code=400, detail="Email already registered")
            pending_email = clean_email
            update_email = True
            target_is_placeholder_email = clean_email.lower().endswith(".invalid")

        if password is not None:
            plain_password = _decrypt_and_validate_password(password)
            pending_password_hash = hash_password(plain_password)

        # Determine portal-login capability after this update (distinct from SUSPENDED/LEFT deactivation)
        if login_enabled_param is False:
            if preserved_admin_roles:
                raise HTTPException(
                    status_code=400,
                    detail="Cannot convert an ADMIN/SUPER_ADMIN account into a non-login employee.",
                )
            if target_staff_type == StaffTypeEnum.TEACHING:
                raise HTTPException(status_code=400, detail="TEACHING employees must have portal login enabled.")
            target_has_portal_login = False
            pending_is_active = False
            if pending_password_hash is None:
                pending_password_hash = hash_password(secrets.token_urlsafe(48))
        elif login_enabled_param is True:
            if target_is_placeholder_email or (currently_non_login and password is None):
                raise HTTPException(
                    status_code=400,
                    detail="A valid non-.invalid email and password are required to enable portal login.",
                )
            target_has_portal_login = True
            pending_is_active = new_status == TeacherStatusEnum.ACTIVE
        else:
            target_has_portal_login = not (target_is_placeholder_email or currently_non_login)
            if new_status in (TeacherStatusEnum.LEFT, TeacherStatusEnum.SUSPENDED):
                pending_is_active = False
            elif new_status == TeacherStatusEnum.ACTIVE and "status" in payload.model_fields_set:
                if target_has_portal_login:
                    pending_is_active = True

        # Validate & resolve role assignments atomically before applying mutations
        if not target_has_portal_login:
            if target_staff_type == StaffTypeEnum.TEACHING:
                raise HTTPException(
                    status_code=400,
                    detail="Cannot assign TEACHING classification without enabling portal login.",
                )
            if has_role_ids_param and role_ids_param:
                raise HTTPException(
                    status_code=400,
                    detail="Non-login employees cannot be assigned portal roles.",
                )
            if login_enabled_param is False or has_role_ids_param or staff_type_changed:
                pending_roles = list(preserved_admin_roles)
        elif staff_type_changed or enabling_login_from_non_login or (has_role_ids_param and role_ids_param is not None):
            if (staff_type_changed or enabling_login_from_non_login) and (not has_role_ids_param or not role_ids_param):
                raise HTTPException(
                    status_code=400,
                    detail="Explicit role_ids are required when changing staff_type or enabling portal login for an employee.",
                )
            resolved_roles = await _resolve_employee_roles(
                db,
                current_user=current_user,
                staff_type=target_staff_type,
                login_enabled=True,
                role_ids=role_ids_param,
                for_existing_user=False,
            )
            pending_roles = preserved_admin_roles + [
                r for r in resolved_roles if r.id not in {ar.id for ar in preserved_admin_roles}
            ]
    elif target_staff_type == StaffTypeEnum.TEACHING:
        raise HTTPException(status_code=400, detail="TEACHING employees require a linked user account.")

    if "gender" in data and data["gender"] is not None:
        data["gender"] = data["gender"].value

    # Perform profile and role updates in a single atomic transaction
    try:
        if teacher.user:
            if update_phone:
                teacher.user.phone_number = pending_phone
            if update_email:
                teacher.user.email = pending_email
            if pending_password_hash is not None:
                teacher.user.password_hash = pending_password_hash
            if pending_is_active is not None:
                teacher.user.is_active = pending_is_active
            if pending_roles is not None:
                teacher.user.roles = pending_roles

            # Keep linked Admin profile name/designation in sync when present
            if teacher.user.admin_profile is not None:
                if "first_name" in data and data["first_name"] is not None:
                    teacher.user.admin_profile.first_name = data["first_name"]
                if "last_name" in data and data["last_name"] is not None:
                    teacher.user.admin_profile.last_name = data["last_name"]
                if "designation" in data:
                    teacher.user.admin_profile.designation = data["designation"]

        for k, v in data.items():
            setattr(teacher, k, v)

        await db.commit()
    except Exception:
        await db.rollback()
        raise

    loaded = await _fetch_teacher_with_user(db, teacher_id)
    return _teacher_response(loaded, loaded.user)


@router.put("/teachers/{teacher_id}", response_model=TeacherResponse, dependencies=[Depends(require_permission("teacher:write"))])
async def put_teacher(
    teacher_id: UUID,
    payload: TeacherUpdate,
    db: AsyncSession = Depends(get_async_db),
    current_user: User = Depends(get_current_user),
):
    return await update_teacher(teacher_id, payload, db, current_user)

@router.delete("/teachers/{teacher_id}", response_model=TeacherResponse, dependencies=[Depends(require_permission("teacher:write"))])
async def deactivate_teacher(
    teacher_id: UUID,
    db: AsyncSession = Depends(get_async_db),
    current_user: User = Depends(get_current_user),
):
    teacher_id = str(teacher_id)
    teacher = await _fetch_teacher_with_user(db, teacher_id)
    if not teacher:
        raise HTTPException(status_code=404, detail="Teacher not found")

    await _guard_admin_linked_employee_mutation(db, current_user, teacher.user, deactivating=True)

    teacher.status = TeacherStatusEnum.LEFT
    if not teacher.leaving_date:
        teacher.leaving_date = date.today()
    if teacher.user:
        teacher.user.is_active = False
    await db.commit()
    loaded = await _fetch_teacher_with_user(db, teacher_id)
    return _teacher_response(loaded, loaded.user)

# =============================================================================
# Enrollments
# =============================================================================

# @router.post("/enrollments", response_model=EnrollmentResponse, status_code=201, dependencies=[Depends(require_permission("student:write"))])
# async def enroll_student(payload: EnrollmentCreate, db: AsyncSession = Depends(get_async_db)):
#     if not await db.get(Student, payload.student_id):
#         raise HTTPException(status_code=404, detail="Student not found")
#     target_cs = await db.get(ClassSection, payload.class_section_id)
#     if not target_cs:
#         raise HTTPException(status_code=404, detail="Class section not found")
#     dup = await db.execute(
#         select(StudentAcademicEnrollment).where(
#             StudentAcademicEnrollment.student_id == payload.student_id,
#             StudentAcademicEnrollment.class_section_id == payload.class_section_id,
#         )
#     )
#     if dup.scalar_one_or_none():
#         raise HTTPException(status_code=400, detail="Student already enrolled in this class section")

#     # Session-level duplicate: is this student already ACTIVE in same academic session?
#     session_dup = (await db.execute(
#         select(StudentAcademicEnrollment)
#         .join(ClassSection, ClassSection.id == StudentAcademicEnrollment.class_section_id)
#         .where(
#             StudentAcademicEnrollment.student_id == payload.student_id,
#             StudentAcademicEnrollment.enrollment_status == EnrollmentStatusEnum.ACTIVE.value,
#             ClassSection.academic_session_id == target_cs.academic_session_id,
#         )
#     )).scalar_one_or_none()
#     if session_dup:
#         raise HTTPException(status_code=400, detail="Student already has an active enrollment in this academic session")

#     # Roll-number uniqueness within the target class section
#     dup_roll = (await db.execute(
#         select(StudentAcademicEnrollment).where(
#             StudentAcademicEnrollment.class_section_id == payload.class_section_id,
#             StudentAcademicEnrollment.roll_number == payload.roll_number,
#         )
#     )).scalar_one_or_none()
#     if dup_roll:
#         raise HTTPException(
#             status_code=400,
#             detail=f"Roll number {payload.roll_number} already taken in this class section",
#         )

#     enroll = StudentAcademicEnrollment(**payload.model_dump())
#     db.add(enroll)
#     await db.commit()
#     await db.refresh(enroll)
#     return enroll


# @router.get("/enrollments", response_model=List[EnrollmentResponse], dependencies=[Depends(require_permission("student:read"))])
# async def list_enrollments(
#     class_section_id: Optional[int] = None,
#     student_id: Optional[str] = None,
#     db: AsyncSession = Depends(get_async_db),
# ):
#     query = select(StudentAcademicEnrollment)
#     if class_section_id:
#         query = query.where(StudentAcademicEnrollment.class_section_id == class_section_id)
#     if student_id:
#         query = query.where(StudentAcademicEnrollment.student_id == student_id)
#     return (await db.execute(query.order_by(StudentAcademicEnrollment.roll_number))).scalars().all()


# @router.put("/enrollments/{enrollment_id}", response_model=EnrollmentResponse, dependencies=[Depends(require_permission("student:write"))])
# async def update_enrollment(enrollment_id: int, payload: EnrollmentUpdate, db: AsyncSession = Depends(get_async_db)):
#     enrollment = await db.get(StudentAcademicEnrollment, enrollment_id)
#     if not enrollment:
#         raise HTTPException(status_code=404, detail="Enrollment not found")

#     data = payload.model_dump(exclude_unset=True)

#     # If changing class_section, validate and check session-level duplicate
#     if "class_section_id" in data and data["class_section_id"] != enrollment.class_section_id:
#         new_cs = await db.get(ClassSection, data["class_section_id"])
#         if not new_cs:
#             raise HTTPException(status_code=404, detail="Target class section not found")

#         # Check session-level duplicate: is this student already ACTIVE in same academic session?
#         existing = (await db.execute(
#             select(StudentAcademicEnrollment)
#             .join(ClassSection, ClassSection.id == StudentAcademicEnrollment.class_section_id)
#             .where(
#                 StudentAcademicEnrollment.student_id == enrollment.student_id,
#                 StudentAcademicEnrollment.enrollment_status == EnrollmentStatusEnum.ACTIVE.value,
#                 ClassSection.academic_session_id == new_cs.academic_session_id,
#                 StudentAcademicEnrollment.id != enrollment_id,
#             )
#         )).scalar_one_or_none()
#         if existing:
#             raise HTTPException(status_code=400, detail="Student already has an active enrollment in this academic session")

#     # If changing roll_number, check uniqueness in the target section
#     if "roll_number" in data:
#         target_section = data.get("class_section_id", enrollment.class_section_id)
#         dup_roll = (await db.execute(
#             select(StudentAcademicEnrollment).where(
#                 StudentAcademicEnrollment.class_section_id == target_section,
#                 StudentAcademicEnrollment.roll_number == data["roll_number"],
#                 StudentAcademicEnrollment.id != enrollment_id,
#             )
#         )).scalar_one_or_none()
#         if dup_roll:
#             raise HTTPException(status_code=400, detail=f"Roll number {data['roll_number']} already taken in this class section")

#     # If changing enrollment_status, convert enum to string value
#     if "enrollment_status" in data and data["enrollment_status"] is not None:
#         data["enrollment_status"] = data["enrollment_status"].value

#     for k, v in data.items():
#         setattr(enrollment, k, v)
#     await db.commit()
#     await db.refresh(enrollment)
#     return enrollment


# @router.delete("/enrollments/{enrollment_id}", response_model=EnrollmentResponse, dependencies=[Depends(require_permission("student:write"))])
# async def soft_delete_enrollment(enrollment_id: int, db: AsyncSession = Depends(get_async_db)):
#     enrollment = await db.get(StudentAcademicEnrollment, enrollment_id)
#     if not enrollment:
#         raise HTTPException(status_code=404, detail="Enrollment not found")
#     enrollment.enrollment_status = EnrollmentStatusEnum.CANCELLED.value
#     await db.commit()
#     await db.refresh(enrollment)
#     return enrollment


# @router.get("/enrollments/{enrollment_id}", response_model=EnrollmentResponse, dependencies=[Depends(require_permission("student:read"))])
# async def get_enrollment(enrollment_id: int, db: AsyncSession = Depends(get_async_db)):
#     enrollment = await db.get(StudentAcademicEnrollment, enrollment_id)
#     if not enrollment:
#         raise HTTPException(status_code=404, detail="Enrollment not found")
#     return enrollment

@router.post("/enrollments", response_model=EnrollmentResponse, status_code=201, dependencies=[Depends(require_permission("student:write"))])
async def enroll_student(payload: EnrollmentCreate, db: AsyncSession = Depends(get_async_db)):
    if not await db.get(Student, payload.student_id):
        raise HTTPException(status_code=404, detail="Student not found")
    target_cs = await db.get(ClassSection, payload.class_section_id)
    if not target_cs:
        raise HTTPException(status_code=404, detail="Class section not found")
    dup = await db.execute(
        select(StudentAcademicEnrollment).where(
            StudentAcademicEnrollment.student_id == payload.student_id,
            StudentAcademicEnrollment.class_section_id == payload.class_section_id,
        )
    )
    if dup.scalar_one_or_none():
        raise HTTPException(status_code=400, detail="Student already enrolled in this class section")

    session_dup = (await db.execute(
        select(StudentAcademicEnrollment)
        .join(ClassSection, ClassSection.id == StudentAcademicEnrollment.class_section_id)
        .where(
            StudentAcademicEnrollment.student_id == payload.student_id,
            StudentAcademicEnrollment.enrollment_status == EnrollmentStatusEnum.ACTIVE.value,
            ClassSection.academic_session_id == target_cs.academic_session_id,
        )
    )).scalar_one_or_none()
    if session_dup:
        raise HTTPException(status_code=400, detail="Student already has an active enrollment in this academic session")

    dup_roll = (await db.execute(
        select(StudentAcademicEnrollment).where(
            StudentAcademicEnrollment.class_section_id == payload.class_section_id,
            StudentAcademicEnrollment.roll_number == payload.roll_number,
        )
    )).scalar_one_or_none()
    if dup_roll:
        raise HTTPException(
            status_code=400,
            detail=f"Roll number {roll_number} already taken in this class section",
        )

    enroll = StudentAcademicEnrollment(**payload.model_dump())
    db.add(enroll)
    await db.commit()
    result = await db.execute(
        select(StudentAcademicEnrollment)
        .options(selectinload(StudentAcademicEnrollment.student))
        .where(StudentAcademicEnrollment.id == enroll.id)
    )
    return result.scalar_one()


@router.get("/enrollments", response_model=List[EnrollmentResponse], dependencies=[Depends(require_permission("student:read"))])
async def list_enrollments(
    class_section_id: Optional[int] = None,
    student_id: Optional[str] = None,
    db: AsyncSession = Depends(get_async_db),
):
    query = select(StudentAcademicEnrollment).options(
        selectinload(StudentAcademicEnrollment.student)
    )
    if class_section_id:
        query = query.where(StudentAcademicEnrollment.class_section_id == class_section_id)
    if student_id:
        query = query.where(StudentAcademicEnrollment.student_id == student_id)
    return (await db.execute(query.order_by(StudentAcademicEnrollment.roll_number))).scalars().all()


@router.put("/enrollments/{enrollment_id}", response_model=EnrollmentResponse, dependencies=[Depends(require_permission("student:write"))])
async def update_enrollment(enrollment_id: int, payload: EnrollmentUpdate, db: AsyncSession = Depends(get_async_db)):
    result = await db.execute(
        select(StudentAcademicEnrollment)
        .options(selectinload(StudentAcademicEnrollment.student))
        .where(StudentAcademicEnrollment.id == enrollment_id)
    )
    enrollment = result.scalar_one_or_none()
    if not enrollment:
        raise HTTPException(status_code=404, detail="Enrollment not found")

    data = payload.model_dump(exclude_unset=True)

    if "class_section_id" in data and data["class_section_id"] != enrollment.class_section_id:
        new_cs = await db.get(ClassSection, data["class_section_id"])
        if not new_cs:
            raise HTTPException(status_code=404, detail="Target class section not found")

        existing = (await db.execute(
            select(StudentAcademicEnrollment)
            .join(ClassSection, ClassSection.id == StudentAcademicEnrollment.class_section_id)
            .where(
                StudentAcademicEnrollment.student_id == enrollment.student_id,
                StudentAcademicEnrollment.enrollment_status == EnrollmentStatusEnum.ACTIVE.value,
                ClassSection.academic_session_id == new_cs.academic_session_id,
                StudentAcademicEnrollment.id != enrollment_id,
            )
        )).scalar_one_or_none()
        if existing:
            raise HTTPException(status_code=400, detail="Student already has an active enrollment in this academic session")

    if "roll_number" in data:
        target_section = data.get("class_section_id", enrollment.class_section_id)
        dup_roll = (await db.execute(
            select(StudentAcademicEnrollment).where(
                StudentAcademicEnrollment.class_section_id == target_section,
                StudentAcademicEnrollment.roll_number == data["roll_number"],
                StudentAcademicEnrollment.id != enrollment_id,
            )
        )).scalar_one_or_none()
        if dup_roll:
            raise HTTPException(status_code=400, detail=f"Roll number {data['roll_number']} already taken in this class section")

    if "enrollment_status" in data and data["enrollment_status"] is not None:
        data["enrollment_status"] = data["enrollment_status"].value

    for k, v in data.items():
        setattr(enrollment, k, v)
    await db.commit()
    result = await db.execute(
        select(StudentAcademicEnrollment)
        .options(selectinload(StudentAcademicEnrollment.student))
        .where(StudentAcademicEnrollment.id == enrollment_id)
    )
    return result.scalar_one()


@router.delete("/enrollments/{enrollment_id}", response_model=EnrollmentResponse, dependencies=[Depends(require_permission("student:write"))])
async def soft_delete_enrollment(enrollment_id: int, db: AsyncSession = Depends(get_async_db)):
    result = await db.execute(
        select(StudentAcademicEnrollment)
        .options(selectinload(StudentAcademicEnrollment.student))
        .where(StudentAcademicEnrollment.id == enrollment_id)
    )
    enrollment = result.scalar_one_or_none()
    if not enrollment:
        raise HTTPException(status_code=404, detail="Enrollment not found")
    enrollment.enrollment_status = EnrollmentStatusEnum.CANCELLED.value
    await db.commit()
    result = await db.execute(
        select(StudentAcademicEnrollment)
        .options(selectinload(StudentAcademicEnrollment.student))
        .where(StudentAcademicEnrollment.id == enrollment_id)
    )
    return result.scalar_one()


@router.get("/enrollments/{enrollment_id}", response_model=EnrollmentResponse, dependencies=[Depends(require_permission("student:read"))])
async def get_enrollment(enrollment_id: int, db: AsyncSession = Depends(get_async_db)):
    result = await db.execute(
        select(StudentAcademicEnrollment)
        .options(selectinload(StudentAcademicEnrollment.student))
        .where(StudentAcademicEnrollment.id == enrollment_id)
    )
    enrollment = result.scalar_one_or_none()
    if not enrollment:
        raise HTTPException(status_code=404, detail="Enrollment not found")
    return enrollment

# =============================================================================
# Exam terms & schedules
# =============================================================================

@router.post("/exam-terms", response_model=ExamTermResponse, status_code=201, dependencies=[Depends(require_permission("exam:write"))])
async def create_exam_term(payload: ExamTermCreate, db: AsyncSession = Depends(get_async_db)):
    if not await db.get(AcademicSession, payload.academic_session_id):
        raise HTTPException(status_code=404, detail="Academic session not found")
    term = ExamTerm(**payload.model_dump())
    db.add(term)
    await db.commit()
    await db.refresh(term)
    return term


@router.get("/exam-terms", response_model=List[ExamTermResponse], dependencies=[Depends(require_permission("exam:read"))])
async def list_exam_terms(
    academic_session_id: Optional[int] = None,
    db: AsyncSession = Depends(get_async_db),
):
    query = select(ExamTerm)
    if academic_session_id:
        query = query.where(ExamTerm.academic_session_id == academic_session_id)
    return (await db.execute(query.order_by(ExamTerm.id))).scalars().all()


@router.put("/exam-terms/{term_id}", response_model=ExamTermResponse, dependencies=[Depends(require_permission("exam:write"))])
async def update_exam_term(term_id: int, payload: ExamTermUpdate, db: AsyncSession = Depends(get_async_db)):
    term = await db.get(ExamTerm, term_id)
    if not term:
        raise HTTPException(status_code=404, detail="Exam term not found")
    for k, v in payload.model_dump(exclude_unset=True).items():
        setattr(term, k, v)
    if term.end_date < term.start_date:
        raise HTTPException(status_code=400, detail="end_date cannot be before start_date")
    await db.commit()
    await db.refresh(term)
    return term


@router.delete("/exam-terms/{term_id}", status_code=200, dependencies=[Depends(require_permission("exam:write"))])
async def delete_exam_term(term_id: int, db: AsyncSession = Depends(get_async_db)):
    term = await db.get(ExamTerm, term_id)
    if not term:
        raise HTTPException(status_code=404, detail="Exam term not found")
    grades = await db.execute(select(AcademicGrade).join(ExamSchedule).where(ExamSchedule.exam_term_id == term_id))
    if grades.scalars().first():
        raise HTTPException(status_code=400, detail="Grades recorded; cannot delete, deactivate instead")
    await db.delete(term)
    await db.commit()
    return {"status": "success", "message": "Exam term deleted"}


@router.post("/exam-schedules", response_model=ExamScheduleResponse, status_code=201, dependencies=[Depends(require_permission("exam:write"))])
async def create_exam_schedule(payload: ExamScheduleCreate, db: AsyncSession = Depends(get_async_db)):
    for model, fid, name in [
        (ExamTerm, payload.exam_term_id, "Exam term"),
        (ClassSubject, payload.class_subject_id, "Class subject"),
    ]:
        if not await db.get(model, fid):
            raise HTTPException(status_code=404, detail=f"{name} not found")
    dup = await db.execute(
        select(ExamSchedule).where(
            ExamSchedule.exam_term_id == payload.exam_term_id,
            ExamSchedule.class_subject_id == payload.class_subject_id,
        )
    )
    if dup.scalar_one_or_none():
        raise HTTPException(status_code=400, detail="Schedule already exists for this term/subject")
    schedule = ExamSchedule(**payload.model_dump())
    db.add(schedule)
    await db.commit()
    await db.refresh(schedule)
    return schedule


@router.get("/exam-schedules", response_model=List[ExamScheduleResponse], dependencies=[Depends(require_permission("exam:read"))])
async def list_exam_schedules(
    exam_term_id: Optional[int] = None,
    db: AsyncSession = Depends(get_async_db),
):
    query = select(ExamSchedule)
    if exam_term_id:
        query = query.where(ExamSchedule.exam_term_id == exam_term_id)
    return (await db.execute(query.order_by(ExamSchedule.exam_date))).scalars().all()

@router.put("/exam-schedules/{schedule_id}", response_model=ExamScheduleResponse, dependencies=[Depends(require_permission("exam:write"))])
async def update_exam_schedule(
    schedule_id: int, 
    payload: ExamScheduleUpdate, 
    db: AsyncSession = Depends(get_async_db)
):
    schedule = await db.get(ExamSchedule, schedule_id)
    if not schedule:
        raise HTTPException(status_code=404, detail="Exam schedule not found")

    data = payload.model_dump(exclude_unset=True)

    new_max_marks = data.get("max_marks", schedule.max_marks)
    new_pass_marks = data.get("pass_marks", schedule.pass_marks)
    if new_pass_marks > new_max_marks:
        raise HTTPException(status_code=400, detail="pass_marks cannot exceed max_marks")

    for k, v in data.items():
        setattr(schedule, k, v)

    await db.commit()
    await db.refresh(schedule)
    return schedule


@router.delete("/exam-schedules/{schedule_id}", status_code=200, dependencies=[Depends(require_permission("exam:write"))])
async def delete_exam_schedule(schedule_id: int, db: AsyncSession = Depends(get_async_db)):
    schedule = await db.get(ExamSchedule, schedule_id)
    if not schedule:
        raise HTTPException(status_code=404, detail="Exam schedule not found")

    grades = await db.execute(
        select(AcademicGrade).where(AcademicGrade.exam_schedule_id == schedule_id)
    )
    if grades.scalars().first():
        raise HTTPException(
            status_code=400, 
            detail="Grades recorded for this exam schedule; cannot delete"
        )

    await db.delete(schedule)
    await db.commit()
    return {"status": "success", "message": "Exam schedule deleted"}

# =============================================================================
# Holiday management
# =============================================================================

def _validate_holiday_dates_for_session(
    session: AcademicSession,
    start_date: date,
    end_date: date,
) -> None:
    if end_date < start_date:
        raise HTTPException(status_code=400, detail="end_date cannot be before start_date")
    if start_date < session.start_date or end_date > session.end_date:
        raise HTTPException(
            status_code=400,
            detail=(
                f"Holiday dates must fall within academic session "
                f"'{session.session_name}' ({session.start_date} to {session.end_date})."
            ),
        )


@router.post("/holidays", response_model=HolidayResponse, status_code=201, dependencies=[Depends(require_permission("holiday:write"))])
async def create_holiday(payload: HolidayCreate, db: AsyncSession = Depends(get_async_db)):
    session = await db.get(AcademicSession, payload.academic_session_id)
    if not session:
        raise HTTPException(status_code=404, detail="Academic session not found")
    end_date = payload.end_date or payload.start_date
    _validate_holiday_dates_for_session(session, payload.start_date, end_date)
    dup = (await db.execute(
        select(Holiday).where(
            Holiday.academic_session_id == payload.academic_session_id,
            Holiday.title == payload.title,
            Holiday.start_date == payload.start_date,
            Holiday.end_date == end_date,
            Holiday.applicable_to == payload.applicable_to.value,
        )
    )).scalar_one_or_none()
    if dup:
        raise HTTPException(
            status_code=400,
            detail="A holiday with this title, dates, and applicability target already exists",
        )
    holiday = Holiday(
        academic_session_id=payload.academic_session_id,
        title=payload.title,
        start_date=payload.start_date,
        end_date=end_date,
        applicable_to=payload.applicable_to.value,
    )
    db.add(holiday)
    await db.commit()
    await db.refresh(holiday)
    return holiday


@router.get("/holidays", response_model=List[HolidayResponse], dependencies=[Depends(require_permission("holiday:read"))])
async def list_holidays(
    academic_session_id: Optional[int] = None,
    applicable_to: Optional[str] = None,
    db: AsyncSession = Depends(get_async_db),
):
    query = select(Holiday)
    if academic_session_id:
        query = query.where(Holiday.academic_session_id == academic_session_id)
    if applicable_to:
        target = applicable_to.strip().upper()
        if target in (HolidayTargetEnum.STUDENT.value, HolidayTargetEnum.TEACHER.value):
            query = query.where(Holiday.applicable_to.in_([target, HolidayTargetEnum.ALL.value]))
        else:
            query = query.where(Holiday.applicable_to == target)
    return (await db.execute(query.order_by(Holiday.start_date))).scalars().all()

@router.put("/holidays/{holiday_id}", response_model=HolidayResponse, dependencies=[Depends(require_permission("holiday:write"))])
async def update_holiday(holiday_id: int, payload: HolidayUpdate, db: AsyncSession = Depends(get_async_db)):
    holiday = await db.get(Holiday, holiday_id)
    if not holiday:
        raise HTTPException(status_code=404, detail="Holiday not found")
    for k, v in payload.model_dump(exclude_unset=True).items():
        if k == "applicable_to" and v is not None:
            v = v.value if hasattr(v, "value") else str(v)
        setattr(holiday, k, v)
    session = await db.get(AcademicSession, holiday.academic_session_id)
    if not session:
        raise HTTPException(status_code=404, detail="Academic session not found")
    _validate_holiday_dates_for_session(session, holiday.start_date, holiday.end_date)
    dup = (await db.execute(
        select(Holiday).where(
            Holiday.academic_session_id == holiday.academic_session_id,
            Holiday.title == holiday.title,
            Holiday.start_date == holiday.start_date,
            Holiday.end_date == holiday.end_date,
            Holiday.applicable_to == holiday.applicable_to,
            Holiday.id != holiday_id,
        )
    )).scalar_one_or_none()
    if dup:
        raise HTTPException(
            status_code=400,
            detail="A holiday with this title, dates, and applicability target already exists",
        )
    await db.commit()
    await db.refresh(holiday)
    return holiday


@router.delete("/holidays/{holiday_id}", status_code=200, dependencies=[Depends(require_permission("holiday:write"))])
async def delete_holiday(holiday_id: int, db: AsyncSession = Depends(get_async_db)):
    holiday = await db.get(Holiday, holiday_id)
    if not holiday:
        raise HTTPException(status_code=404, detail="Holiday not found")
    await db.delete(holiday)
    await db.commit()
    return {"status": "success", "message": "Holiday deleted"}


# =============================================================================
# Notices
# =============================================================================

@router.post("/publish", response_model=NoticeResponse, status_code=201, dependencies=[Depends(require_permission("notice:write"))])
async def publish_notice(payload: NoticeCreate, db: AsyncSession = Depends(get_async_db)):
    notice = SystemNotice(
        title=payload.title,
        content=payload.content,
        target_role=payload.target_role.value if payload.target_role else NoticeTargetEnum.ALL.value,
        deactivation_date=payload.deactivation_date,
    )
    db.add(notice)
    await db.commit()
    await db.refresh(notice)
    return notice


@router.get("/notices", response_model=List[NoticeResponse], dependencies=[Depends(require_permission("notice:read"))])
async def list_notices(
    target_role: Optional[str] = None,
    db: AsyncSession = Depends(get_async_db),
):
    query = select(SystemNotice)
    if target_role:
        query = query.where(SystemNotice.target_role == target_role)
    return (await db.execute(query.order_by(SystemNotice.id.desc()))).scalars().all()


@router.put("/notices/{notice_id}", response_model=NoticeResponse, dependencies=[Depends(require_permission("notice:write"))])
async def update_notice(notice_id: int, payload: NoticeUpdate, db: AsyncSession = Depends(get_async_db)):
    notice = await db.get(SystemNotice, notice_id)
    if not notice:
        raise HTTPException(status_code=404, detail="Notice not found")
    for k, v in payload.model_dump(exclude_unset=True).items():
        if k == "target_role" and v is not None:
            v = v.value
        setattr(notice, k, v)
    await db.commit()
    await db.refresh(notice)
    return notice


@router.delete("/notices/{notice_id}", status_code=200, dependencies=[Depends(require_permission("notice:write"))])
async def delete_notice(notice_id: int, db: AsyncSession = Depends(get_async_db)):
    notice = await db.get(SystemNotice, notice_id)
    if not notice:
        raise HTTPException(status_code=404, detail="Notice not found")
    await db.delete(notice)
    await db.commit()
    return {"status": "success", "message": "Notice deleted"}


@router.get("/notices/{notice_id}", response_model=NoticeResponse, dependencies=[Depends(require_permission("notice:read"))])
async def get_notice(notice_id: int, db: AsyncSession = Depends(get_async_db)):
    notice = await db.get(SystemNotice, notice_id)
    if not notice:
        raise HTTPException(status_code=404, detail="Notice not found")
    return notice


# =============================================================================
# Fee structure
# =============================================================================

@router.post("/fee-structures", response_model=FeeStructureResponse, status_code=201, dependencies=[Depends(require_permission("fee:write"))])
async def create_fee_structure(payload: FeeStructureCreate, db: AsyncSession = Depends(get_async_db)):
    if not await db.get(ClassSection, payload.class_section_id):
        raise HTTPException(status_code=404, detail="Class section not found")
    exists = await db.execute(select(StudentFeeStructure).where(StudentFeeStructure.class_section_id == payload.class_section_id))
    if exists.scalar_one_or_none():
        raise HTTPException(status_code=400, detail="Fee structure already exists for this class section")
    fs = StudentFeeStructure(**payload.model_dump())
    db.add(fs)
    await db.commit()
    await db.refresh(fs)
    return FeeStructureResponse(
        id=fs.id,
        class_section_id=fs.class_section_id,
        tuition_fee=float(fs.tuition_fee),
        development_fee=float(fs.development_fee),
        other_charges=float(fs.other_charges),
        total_monthly=float(fs.tuition_fee + fs.development_fee + fs.other_charges),
    )


@router.get("/fee-structures", response_model=List[FeeStructureResponse], dependencies=[Depends(require_permission("fee:read"))])
async def list_fee_structures(db: AsyncSession = Depends(get_async_db)):
    result = (await db.execute(select(StudentFeeStructure))).scalars().all()
    return [
        FeeStructureResponse(
            id=fs.id,
            class_section_id=fs.class_section_id,
            tuition_fee=float(fs.tuition_fee),
            development_fee=float(fs.development_fee),
            other_charges=float(fs.other_charges),
            total_monthly=float(fs.tuition_fee + fs.development_fee + fs.other_charges),
        )
        for fs in result
    ]


@router.put("/fee-structures/{structure_id}", response_model=FeeStructureResponse, dependencies=[Depends(require_permission("fee:write"))])
async def update_fee_structure(structure_id: int, payload: FeeStructureUpdate, db: AsyncSession = Depends(get_async_db)):
    fs = await db.get(StudentFeeStructure, structure_id)
    if not fs:
        raise HTTPException(status_code=404, detail="Fee structure not found")
    for k, v in payload.model_dump(exclude_unset=True).items():
        setattr(fs, k, v)
    await db.commit()
    await db.refresh(fs)
    return FeeStructureResponse(
        id=fs.id,
        class_section_id=fs.class_section_id,
        tuition_fee=float(fs.tuition_fee),
        development_fee=float(fs.development_fee),
        other_charges=float(fs.other_charges),
        total_monthly=float(fs.tuition_fee + fs.development_fee + fs.other_charges),
    )


@router.delete("/fee-structures/{structure_id}", status_code=200, dependencies=[Depends(require_permission("fee:write"))])
async def delete_fee_structure(structure_id: int, db: AsyncSession = Depends(get_async_db)):
    fs = await db.get(StudentFeeStructure, structure_id)
    if not fs:
        raise HTTPException(status_code=404, detail="Fee structure not found")
    await db.delete(fs)
    await db.commit()
    return {"status": "success", "message": "Fee structure deleted"}

def _build_teacher_attendance_query(
    *,
    teacher_id: Optional[UUID] = None,
    employee_id: Optional[UUID] = None,
    staff_type: Optional[StaffTypeEnum] = None,
    designation: Optional[str] = None,
    status: Optional[str] = None,
    employee_status: Optional[str] = None,
    start_date: Optional[date] = None,
    end_date: Optional[date] = None,
):
    if teacher_id and employee_id and str(teacher_id) != str(employee_id):
        raise HTTPException(
            status_code=400,
            detail="teacher_id and employee_id must match when both are provided.",
        )
    if start_date and end_date and end_date < start_date:
        raise HTTPException(status_code=400, detail="end_date cannot be before start_date")

    target_emp_id = employee_id or teacher_id
    query = (
        select(TeacherAttendanceLog, Teacher)
        .join(Teacher, Teacher.id == TeacherAttendanceLog.teacher_id)
        .where(
            TeacherAttendanceLog.attendance_date >= Teacher.joining_date,
            or_(
                Teacher.leaving_date.is_(None),
                TeacherAttendanceLog.attendance_date <= Teacher.leaving_date,
            ),
        )
    )
    if target_emp_id:
        query = query.where(TeacherAttendanceLog.teacher_id == str(target_emp_id))
    if staff_type is not None:
        query = query.where(Teacher.staff_type == staff_type.value)
    if designation and designation.strip():
        query = query.where(Teacher.designation.ilike(f"%{designation.strip()}%"))
    if status:
        norm_att = status.strip().upper()
        try:
            att_state = TeacherAttendanceStateEnum(norm_att)
        except ValueError:
            raise HTTPException(
                status_code=400,
                detail=f"Invalid attendance status '{status}'.",
            )
        query = query.where(TeacherAttendanceLog.status == att_state.value)
    if employee_status:
        norm_emp = employee_status.strip().upper()
        if norm_emp == "INACTIVE":
            query = query.where(Teacher.status != TeacherStatusEnum.ACTIVE)
        else:
            try:
                emp_state = TeacherStatusEnum(norm_emp)
            except ValueError:
                raise HTTPException(
                    status_code=400,
                    detail=f"Invalid employee_status '{employee_status}'.",
                )
            query = query.where(Teacher.status == emp_state)
    if start_date:
        query = query.where(TeacherAttendanceLog.attendance_date >= start_date)
    if end_date:
        query = query.where(TeacherAttendanceLog.attendance_date <= end_date)
    return query


@router.post("/teacher-attendance", response_model=TeacherAttendanceResponse, status_code=201, dependencies=[Depends(require_permission("teacher_attendance:write"))])
async def create_or_upsert_teacher_attendance(
    payload: TeacherAttendanceCreate,
    db: AsyncSession = Depends(get_async_db),
):
    teacher = await db.get(Teacher, payload.teacher_id)
    if not teacher:
        raise HTTPException(status_code=404, detail="Employee not found")

    validate_employee_for_attendance(teacher, payload.attendance_date)

    blocking_holiday = await get_blocking_holiday(db, payload.attendance_date, teacher.staff_type)
    if blocking_holiday:
        raise HTTPException(
            status_code=400,
            detail=f"Cannot submit employee attendance. {payload.attendance_date} is a holiday ({blocking_holiday.title}).",
        )

    existing = await db.execute(
        select(TeacherAttendanceLog).where(
            TeacherAttendanceLog.teacher_id == payload.teacher_id,
            TeacherAttendanceLog.attendance_date == payload.attendance_date,
        )
    )
    log = existing.scalar_one_or_none()
    if log:
        log.status = payload.status.value
        log.remarks = payload.remarks
    else:
        log = TeacherAttendanceLog(
            teacher_id=payload.teacher_id,
            attendance_date=payload.attendance_date,
            status=payload.status.value,
            remarks=payload.remarks,
        )
        db.add(log)

    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(
            status_code=409,
            detail="Duplicate attendance entry for employee and date.",
        )
    await db.refresh(log)
    return serialize_attendance_log(log, teacher)


@router.post("/teacher-attendance/bulk", status_code=201, dependencies=[Depends(require_permission("teacher_attendance:write"))])
async def bulk_submit_teacher_attendance(
    payload: DailyTeacherAttendanceBulkSubmit,
    db: AsyncSession = Depends(get_async_db),
):
    record_ids = [rec.teacher_id for rec in payload.records]
    if len(set(record_ids)) != len(record_ids):
        raise HTTPException(
            status_code=400,
            detail="Duplicate employee IDs are not allowed in the same bulk attendance payload.",
        )

    teachers = (
        await db.execute(select(Teacher).where(Teacher.id.in_(record_ids)))
    ).scalars().all()
    teachers_by_id = {str(t.id): t for t in teachers}

    date_holidays = (
        await db.execute(
            select(Holiday)
            .where(
                Holiday.start_date <= payload.attendance_date,
                Holiday.end_date >= payload.attendance_date,
                Holiday.applicable_to.in_(
                    [HolidayTargetEnum.TEACHER.value, HolidayTargetEnum.ALL.value]
                ),
            )
            .order_by(Holiday.id.asc())
        )
    ).scalars().all()

    # Validate every record completely before applying any ORM writes (no partial writes)
    for rec in payload.records:
        teacher = teachers_by_id.get(rec.teacher_id)
        if not teacher:
            raise HTTPException(status_code=404, detail=f"Employee {rec.teacher_id} not found")
        validate_employee_for_attendance(teacher, payload.attendance_date)

        applicable_targets = set(applicable_holiday_targets_for_staff(teacher.staff_type))
        blocking = next(
            (h for h in date_holidays if h.applicable_to in applicable_targets),
            None,
        )
        if blocking:
            emp_name = format_full_name(teacher.first_name, teacher.last_name)
            raise HTTPException(
                status_code=400,
                detail=(
                    f"Cannot submit attendance for {emp_name} ({teacher.staff_type}). "
                    f"{payload.attendance_date} is a holiday ({blocking.title})."
                ),
            )

    existing_logs = (
        await db.execute(
            select(TeacherAttendanceLog).where(
                TeacherAttendanceLog.teacher_id.in_(record_ids),
                TeacherAttendanceLog.attendance_date == payload.attendance_date,
            )
        )
    ).scalars().all()
    existing_by_tid = {str(log.teacher_id): log for log in existing_logs}

    for rec in payload.records:
        log = existing_by_tid.get(rec.teacher_id)
        if log:
            log.status = rec.status.value
            log.remarks = rec.remarks
        else:
            db.add(
                TeacherAttendanceLog(
                    teacher_id=rec.teacher_id,
                    attendance_date=payload.attendance_date,
                    status=rec.status.value,
                    remarks=rec.remarks,
                )
            )

    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(
            status_code=409,
            detail="Duplicate attendance conflict occurred during bulk submission.",
        )
    return {"status": "success", "count": len(payload.records)}


@router.get("/teacher-attendance", response_model=List[TeacherAttendanceResponse], dependencies=[Depends(require_permission("teacher_attendance:read"))])
async def list_teacher_attendance(
    teacher_id: Optional[UUID] = None,
    employee_id: Optional[UUID] = None,
    staff_type: Optional[StaffTypeEnum] = None,
    designation: Optional[str] = None,
    status: Optional[str] = None,
    employee_status: Optional[str] = None,
    start_date: Optional[date] = None,
    end_date: Optional[date] = None,
    db: AsyncSession = Depends(get_async_db),
):
    query = _build_teacher_attendance_query(
        teacher_id=teacher_id,
        employee_id=employee_id,
        staff_type=staff_type,
        designation=designation,
        status=status,
        employee_status=employee_status,
        start_date=start_date,
        end_date=end_date,
    )
    rows = (
        await db.execute(
            query.order_by(
                TeacherAttendanceLog.attendance_date.desc(),
                TeacherAttendanceLog.id.desc(),
            )
        )
    ).all()
    return [serialize_attendance_log(log, teacher) for log, teacher in rows]


@router.get("/teacher-attendance/summary", response_model=TeacherAttendanceSummaryResponse, dependencies=[Depends(require_permission("teacher_attendance:read"))])
async def get_teacher_attendance_summary(
    teacher_id: Optional[UUID] = None,
    employee_id: Optional[UUID] = None,
    staff_type: Optional[StaffTypeEnum] = None,
    designation: Optional[str] = None,
    status: Optional[str] = None,
    employee_status: Optional[str] = None,
    start_date: Optional[date] = None,
    end_date: Optional[date] = None,
    db: AsyncSession = Depends(get_async_db),
):
    query = _build_teacher_attendance_query(
        teacher_id=teacher_id,
        employee_id=employee_id,
        staff_type=staff_type,
        designation=designation,
        status=status,
        employee_status=employee_status,
        start_date=start_date,
        end_date=end_date,
    )
    rows = (await db.execute(query.order_by(Teacher.first_name.asc()))).all()
    return build_admin_attendance_summary(rows)


@router.put("/teacher-attendance/{attendance_id}", response_model=TeacherAttendanceResponse, dependencies=[Depends(require_permission("teacher_attendance:write"))])
async def update_teacher_attendance(
    attendance_id: int,
    payload: TeacherAttendanceUpdate,
    db: AsyncSession = Depends(get_async_db),
):
    log = await db.get(TeacherAttendanceLog, attendance_id)
    if not log:
        raise HTTPException(status_code=404, detail="Attendance record not found")

    teacher = await db.get(Teacher, str(log.teacher_id))
    if not teacher:
        raise HTTPException(status_code=404, detail="Employee not found for attendance record")

    validate_employee_for_attendance(teacher, log.attendance_date)

    blocking_holiday = await get_blocking_holiday(db, log.attendance_date, teacher.staff_type)
    if blocking_holiday:
        raise HTTPException(
            status_code=400,
            detail=f"Cannot modify employee attendance. {log.attendance_date} is a holiday ({blocking_holiday.title}).",
        )

    data = payload.model_dump(exclude_unset=True)
    if "status" in data and data["status"] is not None:
        data["status"] = data["status"].value

    for k, v in data.items():
        setattr(log, k, v)

    await db.commit()
    await db.refresh(log)
    return serialize_attendance_log(log, teacher)


@router.delete("/teacher-attendance/{attendance_id}", status_code=204, dependencies=[Depends(require_permission("teacher_attendance:write"))])
async def delete_teacher_attendance(
    attendance_id: int,
    db: AsyncSession = Depends(get_async_db),
):
    log = await db.get(TeacherAttendanceLog, attendance_id)
    if not log:
        raise HTTPException(status_code=404, detail="Attendance record not found")

    await db.delete(log)
    await db.commit()
    return None

@router.get("/student-attendance", dependencies=[Depends(require_permission("student:read"))])
async def list_student_attendance_history(
    student_id: Optional[UUID] = None,
    enrollment_id: Optional[int] = None,
    class_section_id: Optional[int] = None,
    academic_session_id: Optional[int] = None,
    status: Optional[str] = None,
    start_date: Optional[date] = None,
    end_date: Optional[date] = None,
    db: AsyncSession = Depends(get_async_db),
):
    query = (
        select(StudentAttendanceLog, StudentAcademicEnrollment, Student, ClassSection, Class, Section)
        .join(StudentAcademicEnrollment, StudentAcademicEnrollment.id == StudentAttendanceLog.enrollment_id)
        .join(Student, Student.id == StudentAcademicEnrollment.student_id)
        .join(ClassSection, ClassSection.id == StudentAcademicEnrollment.class_section_id)
        .join(Class, Class.id == ClassSection.class_id)
        .join(Section, Section.id == ClassSection.section_id)
    )
    if student_id:
        query = query.where(StudentAcademicEnrollment.student_id == str(student_id))
    if enrollment_id is not None:
        query = query.where(StudentAttendanceLog.enrollment_id == enrollment_id)
    if class_section_id is not None:
        query = query.where(StudentAcademicEnrollment.class_section_id == class_section_id)
    if academic_session_id is not None:
        query = query.where(ClassSection.academic_session_id == academic_session_id)
    if status:
        query = query.where(StudentAttendanceLog.status == status.strip().upper())
    if start_date:
        query = query.where(StudentAttendanceLog.attendance_date >= start_date)
    if end_date:
        query = query.where(StudentAttendanceLog.attendance_date <= end_date)

    rows = (
        await db.execute(query.order_by(StudentAttendanceLog.attendance_date.desc(), Student.first_name))
    ).all()

    return [
        {
            "id": log.id,
            "enrollment_id": enroll.id,
            "student_id": str(stu.id),
            "admission_number": stu.admission_number,
            "student_name": f"{stu.first_name} {stu.last_name or ''}".strip(),
            "roll_number": enroll.roll_number,
            "class_section_id": cs.id,
            "class_name": cls.class_name,
            "section_name": sec.section_name,
            "attendance_date": log.attendance_date,
            "status": log.status,
            "remarks": log.remarks,
        }
        for log, enroll, stu, cs, cls, sec in rows
    ]

# =============================================================================
# Fee dashboard & collection
# =============================================================================

@router.get("/fees/status-dashboard", response_model=List[MonthlyFeeStatusResponse], dependencies=[Depends(require_permission("fee:read"))])
async def fee_status_dashboard(
    month_year: Optional[str] = Query(None, description="YYYY-MM or YYYY-MM-DD"),
    class_section_id: Optional[int] = None,
    db: AsyncSession = Depends(get_async_db),
):
    target_month = _parse_month_query(month_year) if month_year else date.today().replace(day=1)
    query = (
        select(StudentMonthlyFeeStatus, StudentAcademicEnrollment, Student)
        .join(StudentAcademicEnrollment, StudentAcademicEnrollment.id == StudentMonthlyFeeStatus.enrollment_id)
        .join(Student, Student.id == StudentAcademicEnrollment.student_id)
        .where(StudentMonthlyFeeStatus.month_year == target_month)
    )
    if class_section_id:
        query = query.where(StudentAcademicEnrollment.class_section_id == class_section_id)
    rows = (await db.execute(query)).all()
    response = []
    for fee, enroll, student in rows:
        cs = await db.get(ClassSection, enroll.class_section_id)
        class_row = await db.get(Class, cs.class_id) if cs else None
        section_row = await db.get(Section, cs.section_id) if cs else None
        response.append(
            MonthlyFeeStatusResponse(
                id=fee.id,
                enrollment_id=fee.enrollment_id,
                student_id=str(student.id),
                student_name=f"{student.first_name} {student.last_name}",
                class_name=class_row.class_name if class_row else None,
                section_name=section_row.section_name if section_row else None,
                roll_number=enroll.roll_number,
                month_year=fee.month_year,
                total_due=float(fee.total_due),
                total_paid=float(fee.total_paid or 0),
                status=FeeStatusEnum(fee.status),
            )
        )
    return response


@router.put("/students/{student_id}/collect-fee", status_code=200, dependencies=[Depends(require_permission("fee:write"))])
async def collect_student_fee(
    student_id: UUID,
    payload: FeePaymentRequest,
    db: AsyncSession = Depends(get_async_db),
    month: Optional[str] = Query(None, description="YYYY-MM or 'YYYY-MM-DD'"),
    collector: User = Depends(get_current_user),
):
    student_id = str(student_id)
    target_month = _parse_month_query(month) if month else date.today().replace(day=1)
    enroll_query = (
        select(StudentAcademicEnrollment)
        .where(
            StudentAcademicEnrollment.student_id == student_id,
            StudentAcademicEnrollment.enrollment_status == "ACTIVE",
        )
        .order_by(StudentAcademicEnrollment.id.desc())
    )
    enrollment = (await db.execute(enroll_query)).scalars().first()
    if not enrollment:
        raise HTTPException(status_code=404, detail="Active enrollment not found for student")

    fee_query = select(StudentMonthlyFeeStatus).where(
        StudentMonthlyFeeStatus.enrollment_id == enrollment.id,
        StudentMonthlyFeeStatus.month_year == target_month,
    ).with_for_update()
    fee = (await db.execute(fee_query)).scalar_one_or_none()
    if not fee:
        # No pre-generated fee record for this month — charge on the fly based
        # on the class-section fee structure (same logic as the monthly cron).
        structure_query = select(StudentFeeStructure).where(
            StudentFeeStructure.class_section_id == enrollment.class_section_id
        )
        structure = (await db.execute(structure_query)).scalar_one_or_none()
        if not structure:
            raise HTTPException(
                status_code=404,
                detail=f"No fee record for month {target_month} and no fee structure "
                       f"configured for this class section. Define a fee structure "
                       f"first or run monthly fee generation.",
            )
        total_due = sum(
            float(x or 0)
            for x in (structure.tuition_fee, structure.development_fee, structure.other_charges)
        )
        if total_due <= 0:
            raise HTTPException(
                status_code=400,
                detail=f"Fee structure for this class section totals {total_due:.2f}. "
                       f"Nothing can be collected.",
            )
        fee = StudentMonthlyFeeStatus(
            enrollment_id=enrollment.id,
            month_year=target_month,
            total_due=total_due,
            total_paid=0.0,
            status=FeeStatusEnum.UNPAID.value,
        )
        db.add(fee)
        try:
            await db.flush()
        except IntegrityError:
            # A concurrent collection (or the monthly cron) created the same
            # UNIQUE (enrollment_id, month_year) row between our SELECT and
            # INSERT. Roll back and surface a clean 409 instead of letting the
            # flush bubble up to the generic 500 handler.
            await db.rollback()
            raise HTTPException(
                status_code=409,
                detail="A concurrent payment was recorded for this fee. Please verify the latest balance and retry.",
            )

    if FeeStatusEnum(fee.status) == FeeStatusEnum.PAID:
        raise HTTPException(status_code=400, detail="Fees already PAID for this month")

    # Guard against over-payment
    outstanding = float(fee.total_due or 0) - float(fee.total_paid or 0)
    if payload.amount_paid > outstanding:
        raise HTTPException(
            status_code=400,
            detail=f"Amount exceeds outstanding balance of {outstanding:.2f}",
        )

    fee.total_paid = float(fee.total_paid or 0) + payload.amount_paid
    if float(fee.total_paid) >= float(fee.total_due):
        fee.status = FeeStatusEnum.PAID.value
    else:
        fee.status = FeeStatusEnum.PARTIAL.value

    adjustment = FeeLedgerAdjustment(
        enrollment_id=enrollment.id,
        adjustment_type=AdjustmentTypeEnum.DISCOUNT.value,
        amount=-payload.amount_paid,
        reason=f"Monthly fee collection for {target_month}. {payload.remarks or ''}".strip(),
        applied_date=date.today(),
    )
    db.add(adjustment)

    # Generate an audit-unique receipt for this collection
    receipt_number = await _next_receipt_number(db, target_month)
    receipt = FeeReceipt(
        receipt_number=receipt_number,
        enrollment_id=enrollment.id,
        fee_status_id=fee.id,
        student_id=student_id,
        month_year=target_month,
        amount_paid=payload.amount_paid,
        payment_mode=payload.payment_mode.value,
        remarks=payload.remarks,
        collected_by_user_id=str(collector.id) if collector else None,
        payment_date=date.today(),
    )
    db.add(receipt)
    try:
        await db.commit()
    except IntegrityError:
        # A concurrent collection won the race (unique receipt / fee row).
        # Do not surface DB details — report a clean, retryable conflict.
        await db.rollback()
        raise HTTPException(
            status_code=409,
            detail="A concurrent payment was recorded for this fee. Please verify the latest balance and retry.",
        )
    await db.refresh(fee)

    return {
        "status": "success",
        "message": f"Fees collected for {target_month}",
        "receipt_number": receipt_number,
        "total_due": float(fee.total_due),
        "total_paid": float(fee.total_paid),
        "current_month_status": fee.status,
    }


async def _next_receipt_number(db: AsyncSession, ref_date: date) -> str:
    """Generate a human-friendly, approximately sequential receipt number.

    Format: RCP-<YYYY>-<6 hex chars>.  Collisions are astronomically unlikely but
    guarded by the unique constraint on receipt_number.
    """
    year = ref_date.year
    suffix = uuid.uuid4().hex[:6].upper()
    return f"RCP-{year}-{suffix}"


def _parse_month_query(value: str) -> date:
    """Parse a month query string accepting 'YYYY-MM' or 'YYYY-MM-DD' and
    return the first day of the month. Raises HTTP 400 on invalid input."""
    try:
        if len(value) == 7 and value[4] == "-":  # YYYY-MM
            return date(int(value[:4]), int(value[5:7]), 1)
        parsed = date.fromisoformat(value)  # YYYY-MM-DD
        return parsed.replace(day=1)
    except (ValueError, TypeError):
        raise HTTPException(status_code=400, detail="Invalid month_year format. Use YYYY-MM.")


@router.get("/fees/receipts", response_model=List[FeeReceiptResponse],
            dependencies=[Depends(require_permission("fee:read"))])
async def list_fee_receipts(
    db: AsyncSession = Depends(get_async_db),
    student_id: Optional[str] = Query(None),
    month_year: Optional[str] = Query(None, description="YYYY-MM"),
    receipt_number: Optional[str] = Query(None),
):
    query = (
        select(FeeReceipt)
        .options(selectinload(FeeReceipt.student), selectinload(FeeReceipt.enrollment))
        .order_by(FeeReceipt.id.desc())
    )
    if student_id:
        query = query.where(FeeReceipt.student_id == student_id)
    if receipt_number:
        query = query.where(FeeReceipt.receipt_number.ilike(f"%{receipt_number}%"))
    if month_year:
        m = _parse_month_query(month_year)
        query = query.where(FeeReceipt.month_year == m)
    receipts = (await db.execute(query)).scalars().all()
    return [await _receipt_response(db, r) for r in receipts]


@router.get("/fees/receipts/{receipt_id}", response_model=FeeReceiptResponse,
            dependencies=[Depends(require_permission("fee:read"))])
async def get_fee_receipt(receipt_id: int, db: AsyncSession = Depends(get_async_db)):
    receipt = (
        await db.execute(
            select(FeeReceipt)
            .options(selectinload(FeeReceipt.student), selectinload(FeeReceipt.enrollment))
            .where(FeeReceipt.id == receipt_id)
        )
    ).scalar_one_or_none()
    if not receipt:
        raise HTTPException(status_code=404, detail="Receipt not found")
    return await _receipt_response(db, receipt)


async def _collector_name(db: AsyncSession, collector: User | None) -> str | None:
    """Resolve a human-readable name for the collecting user from their
    Admin / Teacher / Student profile (the base User has no name fields)."""
    if not collector:
        return None
    for model_cls in (Admin, Teacher, Student):
        row = await db.get(model_cls, collector.id)
        if row and getattr(row, "first_name", None):
            return format_full_name(row.first_name, row.last_name)
    return collector.email or str(collector.id)


async def _receipt_response(db: AsyncSession, r: FeeReceipt) -> dict:
    student_name = None
    if r.student:
        student_name = f"{r.student.first_name} {r.student.last_name}".strip()
    collector = await db.get(User, r.collected_by_user_id) if r.collected_by_user_id else None
    return {
        "id": r.id,
        "receipt_number": r.receipt_number,
        "enrollment_id": r.enrollment_id,
        "fee_status_id": r.fee_status_id,
        "student_id": r.student_id,
        "student_name": student_name,
        "month_year": r.month_year,
        "amount_paid": float(r.amount_paid),
        "payment_mode": r.payment_mode,
        "remarks": r.remarks,
        "collected_by": await _collector_name(db, collector),
        "payment_date": r.payment_date,
        "created_at": r.created_at.isoformat() if r.created_at else None,
    }


@router.post("/accounting/trigger-monthly-fees", status_code=200, dependencies=[Depends(require_permission("fee:write"))])
async def trigger_monthly_fees(
    db: AsyncSession = Depends(get_async_db),
    month: Optional[str] = Query(None, description="YYYY-MM or YYYY-MM-DD (defaults to current month)"),
):
    try:
        from datetime import datetime as _dt
        month_year = _dt.strptime(_parse_month_query(month).isoformat(), "%Y-%m-%d") if month else None
        summary = await generate_monthly_fees_job(db, month_year=month_year)
        return {"status": "success", **summary}
    except Exception as e:
        print(f"[ERROR] trigger_monthly_fees: {e!r}")
        raise HTTPException(status_code=500, detail="Fee generation failed. Please try again later.")


# =============================================================================
# Fee adjustments (ledger)
# =============================================================================

@router.post("/fee-adjustments", response_model=None, status_code=201, dependencies=[Depends(require_permission("fee:write"))])
async def apply_fee_adjustment(payload: FeeAdjustmentRequest, db: AsyncSession = Depends(get_async_db)):
    enrollment = await db.get(StudentAcademicEnrollment, payload.enrollment_id)
    if not enrollment:
        raise HTTPException(status_code=404, detail="Enrollment not found")
    adjustment = FeeLedgerAdjustment(
        enrollment_id=enrollment.id,
        adjustment_type=payload.adjustment_type.value,
        amount=payload.amount,
        reason=payload.reason,
        applied_date=date.today(),
    )
    db.add(adjustment)
    await db.commit()
    return {"status": "success", "message": "Fee adjustment recorded"}


@router.get("/fee-adjustments", response_model=List[FeeAdjustmentResponse], dependencies=[Depends(require_permission("fee:read"))])
async def list_fee_adjustments(
    enrollment_id: Optional[int] = None,
    db: AsyncSession = Depends(get_async_db),
):
    query = select(FeeLedgerAdjustment)
    if enrollment_id:
        query = query.where(FeeLedgerAdjustment.enrollment_id == enrollment_id)
    return (await db.execute(query.order_by(FeeLedgerAdjustment.id.desc()))).scalars().all()


@router.get("/fee-adjustments/{adjustment_id}", response_model=FeeAdjustmentResponse, dependencies=[Depends(require_permission("fee:read"))])
async def get_fee_adjustment(adjustment_id: int, db: AsyncSession = Depends(get_async_db)):
    adjustment = await db.get(FeeLedgerAdjustment, adjustment_id)
    if not adjustment:
        raise HTTPException(status_code=404, detail="Fee adjustment not found")
    return adjustment


@router.put("/fee-adjustments/{adjustment_id}", response_model=FeeAdjustmentResponse, dependencies=[Depends(require_permission("fee:write"))])
async def update_fee_adjustment(adjustment_id: int, payload: FeeAdjustmentUpdate, db: AsyncSession = Depends(get_async_db)):
    adjustment = await db.get(FeeLedgerAdjustment, adjustment_id)
    if not adjustment:
        raise HTTPException(status_code=404, detail="Fee adjustment not found")
    if adjustment.reason and adjustment.reason.startswith("Monthly fee collection for"):
        raise HTTPException(
            status_code=400,
            detail="This adjustment was auto-generated by fee collection and cannot be modified",
        )
    data = payload.model_dump(exclude_unset=True)
    if data.get("adjustment_type") is not None:
        data["adjustment_type"] = data["adjustment_type"].value
    for k, v in data.items():
        if v is not None:
            setattr(adjustment, k, v)
    await db.commit()
    await db.refresh(adjustment)
    return adjustment


@router.delete("/fee-adjustments/{adjustment_id}", status_code=200, dependencies=[Depends(require_permission("fee:write"))])
async def delete_fee_adjustment(adjustment_id: int, db: AsyncSession = Depends(get_async_db)):
    adjustment = await db.get(FeeLedgerAdjustment, adjustment_id)
    if not adjustment:
        raise HTTPException(status_code=404, detail="Fee adjustment not found")
    if adjustment.reason and adjustment.reason.startswith("Monthly fee collection for"):
        raise HTTPException(
            status_code=400,
            detail="This adjustment was auto-generated by fee collection and cannot be deleted (audit trail)",
        )
    await db.delete(adjustment)
    await db.commit()
    return {"status": "success", "message": "Fee adjustment deleted"}


# =============================================================================
# Payroll
# =============================================================================

class RunPayrollRequest(BaseModel):
    year: int = Field(..., ge=2020, le=2100)
    month: int = Field(..., ge=1, le=12)


@router.post("/payroll/run", status_code=200, dependencies=[Depends(require_permission("payroll:write"))])
async def run_payroll(
    payload: RunPayrollRequest,
    db: AsyncSession = Depends(get_async_db),
    current_user: User = Depends(get_current_user),
):
    try:
        return await PayrollEngineService.process_monthly_payroll(
            db,
            payload.year,
            payload.month,
            actor_user_id=str(current_user.id),
        )
    except HTTPException:
        await db.rollback()
        raise
    except IntegrityError:
        await db.rollback()
        raise HTTPException(
            status_code=409,
            detail="Payroll period already exists due to a concurrent run.",
        )
    except Exception as e:
        await db.rollback()
        print(f"[ERROR] run_payroll: {e!r}")
        raise HTTPException(status_code=500, detail="Payroll execution failed. Please try again later.")


@router.get("/payroll/summary", response_model=List[TeacherSalaryStatusResponse], dependencies=[Depends(require_permission("payroll:read"))])
async def payroll_summary(
    staff_type: Optional[StaffTypeEnum] = None,
    designation: Optional[str] = None,
    employee_id: Optional[UUID] = None,
    status: Optional[TeacherStatusEnum] = None,
    db: AsyncSession = Depends(get_async_db),
):
    query = select(Teacher).options(selectinload(Teacher.user))
    if staff_type is not None:
        query = query.where(Teacher.staff_type == staff_type.value)
    if designation and designation.strip():
        query = query.where(Teacher.designation.ilike(f"%{designation.strip()}%"))
    if employee_id is not None:
        query = query.where(Teacher.id == str(employee_id))
    if status is not None:
        query = query.where(Teacher.status == status)

    teachers = list(
        (await db.execute(query.order_by(Teacher.employee_code.asc()))).scalars().all()
    )
    if not teachers:
        return []

    tids = [str(t.id) for t in teachers]
    history_rows = (
        await db.execute(
            select(SalaryHistory)
            .where(SalaryHistory.teacher_id.in_(tids))
            .order_by(SalaryHistory.pay_period_end.desc(), SalaryHistory.id.desc())
        )
    ).scalars().all()

    latest_by_tid: dict[str, SalaryHistory] = {}
    outstanding_count_by_tid: dict[str, int] = {}
    for sh in history_rows:
        tid_str = str(sh.teacher_id)
        if tid_str not in latest_by_tid:
            latest_by_tid[tid_str] = sh
        outstanding = _dec_q(sh.net_salary) - _dec_q(sh.paid_amount) - _dec_q(sh.adjusted_amount)
        if outstanding > 0:
            outstanding_count_by_tid[tid_str] = outstanding_count_by_tid.get(tid_str, 0) + 1

    results: list[TeacherSalaryStatusResponse] = []
    for t in teachers:
        tid_str = str(t.id)
        latest = latest_by_tid.get(tid_str)
        emp_status = t.status.value if hasattr(t.status, "value") else str(t.status)
        login_enabled = bool(
            t.user is not None
            and t.user.is_active
            and not (t.user.email or "").endswith(".invalid")
        )
        results.append(
            TeacherSalaryStatusResponse(
                teacher_id=tid_str,
                teacher_name=format_full_name(t.first_name, t.last_name),
                employee_code=t.employee_code,
                staff_type=t.staff_type,
                designation=t.designation,
                status=emp_status,
                login_enabled=login_enabled,
                base_salary=float(_dec_q(t.base_salary)),
                unpaid_salary_balance=float(_dec_q(t.unpaid_salary_balance)),
                latest_pay_period_end=latest.pay_period_end if latest else None,
                latest_payout_status=latest.payout_status if latest else None,
                outstanding_periods_count=outstanding_count_by_tid.get(tid_str, 0),
            )
        )
    return results


@router.post("/payroll/payout", response_model=SalaryLedgerEntryResponse, status_code=201, dependencies=[Depends(require_permission("payroll:write"))])
async def record_payout(
    payload: SalaryPayoutRequest,
    db: AsyncSession = Depends(get_async_db),
    current_user: User = Depends(get_current_user),
):
    try:
        return await PayrollEngineService.record_payout(
            db,
            teacher_id=payload.teacher_id,
            amount=payload.amount,
            transaction_date=payload.transaction_date,
            description=payload.description,
            actor_user_id=str(current_user.id),
        )
    except HTTPException:
        await db.rollback()
        raise


@router.post("/payroll/adjustment", response_model=SalaryLedgerEntryResponse, status_code=201, dependencies=[Depends(require_permission("payroll:write"))])
async def record_salary_adjustment(
    payload: SalaryAdjustmentRequest,
    db: AsyncSession = Depends(get_async_db),
    current_user: User = Depends(get_current_user),
):
    try:
        return await PayrollEngineService.record_adjustment(
            db,
            teacher_id=payload.teacher_id,
            transaction_type=payload.transaction_type,
            amount=payload.amount,
            transaction_date=payload.transaction_date,
            description=payload.description,
            actor_user_id=str(current_user.id),
        )
    except HTTPException:
        await db.rollback()
        raise


@router.get("/payroll/history/{teacher_id}", response_model=List[SalaryHistoryResponse], dependencies=[Depends(require_permission("payroll:read"))])
async def payroll_history(
    teacher_id: UUID,
    payout_status: Optional[SalaryPayoutStatusEnum] = None,
    start_date: Optional[date] = None,
    end_date: Optional[date] = None,
    db: AsyncSession = Depends(get_async_db),
):
    tid = str(teacher_id)
    teacher = await db.get(Teacher, tid)
    if not teacher:
        raise HTTPException(status_code=404, detail="Employee not found")
    join_floor = teacher.joining_date.replace(day=1)
    query = select(SalaryHistory).where(
        SalaryHistory.teacher_id == tid,
        SalaryHistory.pay_period_end >= join_floor,
    )
    if teacher.leaving_date:
        # Use leaving month's end date so final-month mid-month LEFT settlement stays visible.
        leave_ceiling = date(
            teacher.leaving_date.year,
            teacher.leaving_date.month,
            calendar.monthrange(teacher.leaving_date.year, teacher.leaving_date.month)[1],
        )
        query = query.where(SalaryHistory.pay_period_end <= leave_ceiling)
    if payout_status is not None:
        query = query.where(SalaryHistory.payout_status == payout_status.value)
    if start_date is not None:
        query = query.where(SalaryHistory.pay_period_end >= start_date)
    if end_date is not None:
        query = query.where(SalaryHistory.pay_period_end <= end_date)
    return (await db.execute(query.order_by(SalaryHistory.pay_period_end.desc(), SalaryHistory.id.desc()))).scalars().all()


@router.get("/payroll/ledger/{teacher_id}", response_model=List[SalaryLedgerEntryResponse], dependencies=[Depends(require_permission("payroll:read"))])
async def salary_ledger(
    teacher_id: UUID,
    transaction_type: Optional[SalaryTransactionTypeEnum] = None,
    source: Optional[SalaryLedgerSourceEnum] = None,
    start_date: Optional[date] = None,
    end_date: Optional[date] = None,
    db: AsyncSession = Depends(get_async_db),
):
    tid = str(teacher_id)
    teacher = await db.get(Teacher, tid)
    if not teacher:
        raise HTTPException(status_code=404, detail="Employee not found")
    join_floor = teacher.joining_date.replace(day=1)
    query = select(TeacherSalaryLedger).where(
        TeacherSalaryLedger.teacher_id == tid,
        TeacherSalaryLedger.transaction_date >= join_floor,
    )
    if transaction_type is not None:
        query = query.where(TeacherSalaryLedger.transaction_type == transaction_type.value)
    if source is not None:
        query = query.where(TeacherSalaryLedger.source == source.value)
    if start_date is not None:
        query = query.where(TeacherSalaryLedger.transaction_date >= start_date)
    if end_date is not None:
        query = query.where(TeacherSalaryLedger.transaction_date <= end_date)
    return (await db.execute(query.order_by(TeacherSalaryLedger.transaction_date.desc(), TeacherSalaryLedger.id.desc()))).scalars().all()

@router.put("/payroll/ledger/{entry_id}", response_model=SalaryLedgerEntryResponse, dependencies=[Depends(require_permission("payroll:write"))])
async def update_salary_ledger_entry(entry_id: int, payload: SalaryLedgerUpdate, db: AsyncSession = Depends(get_async_db)):
    """Update metadata on a salary ledger entry.

    Amount / transaction_type are intentionally immutable: altering them would
    desynchronize `teachers.unpaid_salary_balance` and break the payroll audit
    trail. Only transaction_date and description can be corrected.
    """
    entry = (
        await db.execute(
            select(TeacherSalaryLedger)
            .where(TeacherSalaryLedger.id == entry_id)
            .with_for_update()
        )
    ).scalar_one_or_none()
    if not entry:
        raise HTTPException(status_code=404, detail="Salary ledger entry not found")
    for k, v in payload.model_dump(exclude_unset=True).items():
        if v is not None:
            setattr(entry, k, v)
    await db.commit()
    await db.refresh(entry)
    return entry


@router.put("/payroll/history/{entry_id}", response_model=SalaryHistoryResponse, dependencies=[Depends(require_permission("payroll:write"))])
async def update_salary_history(entry_id: int, payload: SalaryHistoryUpdate, db: AsyncSession = Depends(get_async_db)):
    """Synchronize/verify SalaryHistory payout_status against settlement invariants.

    Manual status overrides that contradict settled `paid_amount + adjusted_amount`
    vs `net_salary` are rejected to preserve accounting integrity.
    """
    entry = (
        await db.execute(
            select(SalaryHistory).where(SalaryHistory.id == entry_id).with_for_update()
        )
    ).scalar_one_or_none()
    if not entry:
        raise HTTPException(status_code=404, detail="Salary history entry not found")
    expected_status = compute_payout_status(
        entry.net_salary, entry.paid_amount, entry.adjusted_amount
    )
    if payload.payout_status is not None and payload.payout_status != expected_status:
        raise HTTPException(
            status_code=400,
            detail=(
                f"Cannot override payout_status to '{payload.payout_status}'; settled amounts "
                f"require status '{expected_status}'."
            ),
        )
    entry.payout_status = expected_status
    await db.commit()
    await db.refresh(entry)
    return entry


# =============================================================================
# Admissions applications
# =============================================================================

@router.get("/applications", response_model=List[StudentApplicationResponse], dependencies=[Depends(require_permission("admission:read"))])
async def list_applications(
    status_filter: Optional[str] = None,
    db: AsyncSession = Depends(get_async_db),
):
    query = select(StudentApplication)
    if status_filter:
        query = query.where(StudentApplication.status == status_filter)
    return (await db.execute(query.order_by(StudentApplication.applied_at.desc()))).scalars().all()


# Application status transition table: {current: allowed next states}
_APP_TRANSITIONS = {
    ApplicationStatusEnum.APPLIED.value: {
        ApplicationStatusEnum.UNDER_REVIEW.value,
        ApplicationStatusEnum.REJECTED.value,
        ApplicationStatusEnum.WITHDRAWN.value,
    },
    ApplicationStatusEnum.UNDER_REVIEW.value: {
        ApplicationStatusEnum.ACCEPTED.value,
        ApplicationStatusEnum.REJECTED.value,
        ApplicationStatusEnum.WAITLISTED.value,
    },
    ApplicationStatusEnum.WAITLISTED.value: {
        ApplicationStatusEnum.ACCEPTED.value,
        ApplicationStatusEnum.REJECTED.value,
        ApplicationStatusEnum.WITHDRAWN.value,
    },
    ApplicationStatusEnum.ACCEPTED.value: {
        ApplicationStatusEnum.ENROLLED.value,
        ApplicationStatusEnum.WITHDRAWN.value,
    },
    ApplicationStatusEnum.ENROLLED.value: set(),
    ApplicationStatusEnum.REJECTED.value: set(),
    ApplicationStatusEnum.WITHDRAWN.value: set(),
}


@router.patch("/applications/{app_id}/review", response_model=StudentApplicationResponse, dependencies=[Depends(require_permission("admission:review"))])
async def review_application(app_id: UUID, payload: ApplicationReviewRequest, db: AsyncSession = Depends(get_async_db)):
    app_id = str(app_id)
    app = await db.get(StudentApplication, app_id)
    if not app:
        raise HTTPException(status_code=404, detail="Application not found")

    current = app.status
    allowed = _APP_TRANSITIONS.get(current, set())
    if payload.status_action.value not in allowed:
        raise HTTPException(
            status_code=400,
            detail=f"Invalid transition from '{current}' to '{payload.status_action.value}'. "
                   f"Allowed: {sorted(allowed) or 'none (terminal state)'}",
        )

    app.status = payload.status_action.value
    if payload.review_notes is not None:
        app.review_notes = payload.review_notes
    await db.commit()
    await db.refresh(app)
    return app


@router.post("/applications/{app_id}/enroll", response_model=StudentApplicationResponse, status_code=201,
             dependencies=[Depends(require_permission("admission:review"))])
async def enroll_application(app_id: UUID, payload: ApplicationEnrollRequest, db: AsyncSession = Depends(get_async_db)):
    """Turn an ACCEPTED application into a real Student + ACTIVE enrollment.

    Creates the Student record (reusing application-provided personal data),
    creates an ACTIVE StudentAcademicEnrollment in the requested class_section,
    links the student back to the application, and marks it ENROLLED.
    """
    app_id = str(app_id)
    app = await db.get(StudentApplication, app_id)
    if not app:
        raise HTTPException(status_code=404, detail="Application not found")
    if app.status != ApplicationStatusEnum.ACCEPTED.value:
        raise HTTPException(status_code=400, detail=f"Only ACCEPTED applications can be enrolled (current: {app.status})")

    class_section = await db.get(ClassSection, payload.class_section_id)
    if not class_section:
        raise HTTPException(status_code=404, detail="Class section not found")
    if class_section.academic_session_id != payload.academic_session_id:
        raise HTTPException(status_code=400, detail="class_section does not belong to the given academic_session")

    # Unique roll number within the target class_section
    dup_roll = (await db.execute(
        select(StudentAcademicEnrollment).where(
            StudentAcademicEnrollment.class_section_id == payload.class_section_id,
            StudentAcademicEnrollment.roll_number == payload.roll_number,
        )
    )).scalar_one_or_none()
    if dup_roll:
        raise HTTPException(status_code=400, detail=f"Roll number {payload.roll_number} already taken in this class section")

    if app.applied_class_id != class_section.class_id:
        raise HTTPException(
            status_code=400,
            detail=f"Application is for class id {app.applied_class_id} but class_section has class id {class_section.class_id}",
        )

    # Session-level duplicate: if this application already produced a student
    # (admitted_student_id set), ensure that student is not ACTIVE elsewhere
    # in the same academic session.
    if app.admitted_student_id:
        session_dup = (await db.execute(
            select(StudentAcademicEnrollment)
            .join(ClassSection, ClassSection.id == StudentAcademicEnrollment.class_section_id)
            .where(
                StudentAcademicEnrollment.student_id == app.admitted_student_id,
                StudentAcademicEnrollment.enrollment_status == EnrollmentStatusEnum.ACTIVE.value,
                ClassSection.academic_session_id == payload.academic_session_id,
            )
        )).scalar_one_or_none()
        if session_dup:
            raise HTTPException(
                status_code=400,
                detail="Admitted student already has an active enrollment in this academic session",
            )

    # Optional: create a login user so the new student/parent can sign in
    user = None
    email = payload.email or app.email
    if email and payload.password:
        try:
            plain_password = _decrypt_and_validate_password(payload.password)
        except HTTPException as e:
            raise HTTPException(status_code=422, detail=e.detail)
        existing_user = (await db.execute(select(User).where(User.email == email))).scalar_one_or_none()
        if existing_user:
            raise HTTPException(status_code=400, detail="A user with this email already exists")
        user = User(
            email=email,
            phone_number=payload.guardian_phone or app.guardian_phone,
            password_hash=hash_password(plain_password),
            is_active=True,
        )
        db.add(user)
        await db.flush()
        from app.models.user import Role as _Role
        student_role = (await db.execute(select(_Role).where(_Role.role_name == RoleNameEnum.STUDENT.value))).scalar_one()
        db.add(UserRole(user_id=str(user.id), role_id=student_role.id))
        # Link as parent-generated guardian too
        parent_role = (await db.execute(select(_Role).where(_Role.role_name == RoleNameEnum.PARENT.value))).scalar_one()
        db.add(UserRole(user_id=str(user.id), role_id=parent_role.id))

    # Create the Student record
    admission_number = f"EPS-{datetime.utcnow().year}-{uuid.uuid4().hex[:6].upper()}"
    student = Student(
        admission_number=admission_number,
        first_name=(app.applicant_name.split()[0] if app.applicant_name.split() else app.applicant_name),
        last_name=(" ".join(app.applicant_name.split()[1:]) if len(app.applicant_name.split()) > 1 else "Student"),
        date_of_birth=app.date_of_birth or date(2000, 1, 1),
        gender=app.gender,
        father_name=app.father_name or "—",
        mother_name=app.mother_name or "—",
        guardian_phone=payload.guardian_phone or app.guardian_phone or app.parent_phone,
        address=app.address or "",
        admission_date=date.today(),
        user_id=str(user.id) if user else None,
    )
    db.add(student)
    await db.flush()

    enrollment = StudentAcademicEnrollment(
        student_id=str(student.id),
        class_section_id=payload.class_section_id,
        roll_number=payload.roll_number,
        enrollment_status=EnrollmentStatusEnum.ACTIVE.value,
    )
    db.add(enrollment)

    app.status = ApplicationStatusEnum.ENROLLED.value
    app.admitted_student_id = str(student.id)
    app.class_section_id = payload.class_section_id
    app.roll_number = payload.roll_number
    app.academic_session_id = payload.academic_session_id
    await db.commit()
    await db.refresh(app)
    return app


@router.patch("/applications/{app_id}/cancel", response_model=StudentApplicationResponse, dependencies=[Depends(require_permission("admission:review"))])
async def cancel_application(app_id: UUID, db: AsyncSession = Depends(get_async_db)):
    """Cancel (withdraw) an admission application.

    Mirrors the review state machine: APPLIED, UNDER_REVIEW, WAITLISTED and
    ACCEPTED applications can be withdrawn (ACCEPTED -> WITHDRAWN is a valid
    transition per _APP_TRANSITIONS). Terminal states (ENROLLED / REJECTED /
    WITHDRAWN) cannot be cancelled.
    """
    app_id = str(app_id)
    app = await db.get(StudentApplication, app_id)
    if not app:
        raise HTTPException(status_code=404, detail="Application not found")
    if app.status not in (
        ApplicationStatusEnum.APPLIED.value,
        ApplicationStatusEnum.UNDER_REVIEW.value,
        ApplicationStatusEnum.WAITLISTED.value,
        ApplicationStatusEnum.ACCEPTED.value,
    ):
        raise HTTPException(
            status_code=400,
            detail=f"Cannot cancel an application in state '{app.status}'. Only APPLIED, UNDER_REVIEW, WAITLISTED or ACCEPTED applications can be withdrawn.",
        )
    app.status = ApplicationStatusEnum.WITHDRAWN.value
    await db.commit()
    await db.refresh(app)
    return app


# =============================================================================
# Teacher assignment
# =============================================================================

@router.post("/teachers/{teacher_id}/assign-class", status_code=201, dependencies=[Depends(require_permission("teacher:write"))])
async def assign_class_to_teacher(
    teacher_id: UUID,
    class_section_id: int = Form(...),
    db: AsyncSession = Depends(get_async_db),
):
    teacher_id_str = str(teacher_id)
    teacher = await db.get(Teacher, teacher_id_str)
    if not teacher:
        raise HTTPException(status_code=404, detail="Teacher not found")
    if teacher.status == TeacherStatusEnum.LEFT:
        raise HTTPException(status_code=400, detail="Cannot assign classes or subjects to a teacher with status LEFT")
    if teacher.staff_type != StaffTypeEnum.TEACHING.value:
        raise HTTPException(status_code=400, detail="Only TEACHING employees can be assigned to a class section")
    if not await db.get(ClassSection, class_section_id):
        raise HTTPException(status_code=404, detail="Class section not found")
    existing = (await db.execute(
        select(TeacherClassAssignment)
        .where(TeacherClassAssignment.class_section_id == class_section_id)
    )).scalar_one_or_none()
    if existing:
        raise HTTPException(
            status_code=400,
            detail="Class section already has a primary class teacher assigned. "
                   "A class section accepts a single primary teacher.",
        )
    assignment = TeacherClassAssignment(teacher_id=teacher_id_str, class_section_id=class_section_id)
    db.add(assignment)
    await db.commit()
    return {"status": "success", "message": "Teacher assigned to class section"}


@router.post("/teachers/{teacher_id}/assign-subject", status_code=201, dependencies=[Depends(require_permission("teacher:write"))])
async def assign_subject_to_teacher(
    teacher_id: UUID,
    class_subject_id: int = Form(...),
    db: AsyncSession = Depends(get_async_db),
):
    teacher_id_str = str(teacher_id)
    teacher = await db.get(Teacher, teacher_id_str)
    if not teacher:
        raise HTTPException(status_code=404, detail="Teacher not found")
    if teacher.status == TeacherStatusEnum.LEFT:
        raise HTTPException(status_code=400, detail="Cannot assign classes or subjects to a teacher with status LEFT")
    if teacher.staff_type != StaffTypeEnum.TEACHING.value:
        raise HTTPException(status_code=400, detail="Only TEACHING employees can be assigned to subjects")
    if not await db.get(ClassSubject, class_subject_id):
        raise HTTPException(status_code=404, detail="Class subject not found")
    existing = (await db.execute(
        select(TeacherSubjectAssignment).where(
            TeacherSubjectAssignment.teacher_id == teacher_id_str,
            TeacherSubjectAssignment.class_subject_id == class_subject_id,
        )
    )).scalar_one_or_none()
    if existing:
        raise HTTPException(status_code=400, detail="Subject assignment already exists for this teacher")
    assignment = TeacherSubjectAssignment(teacher_id=teacher_id_str, class_subject_id=class_subject_id)
    db.add(assignment)
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(status_code=400, detail="Subject assignment already exists for this teacher")
    return {"status": "success", "message": "Subject assignment saved"}


@router.delete("/teachers/{teacher_id}/assign-class/{class_section_id}", status_code=200, dependencies=[Depends(require_permission("teacher:write"))])
async def remove_class_assignment(teacher_id: UUID, class_section_id: int, db: AsyncSession = Depends(get_async_db)):
    teacher_id = str(teacher_id)
    assignment = (await db.execute(
        select(TeacherClassAssignment).where(
            TeacherClassAssignment.teacher_id == teacher_id,
            TeacherClassAssignment.class_section_id == class_section_id,
        )
    )).scalar_one_or_none()
    if not assignment:
        raise HTTPException(status_code=404, detail="Teacher is not assigned to this class section")
    await db.delete(assignment)
    await db.commit()
    return {"status": "success", "message": "Teacher unassigned from class section"}


@router.delete("/teachers/{teacher_id}/assign-subject/{class_subject_id}", status_code=200, dependencies=[Depends(require_permission("teacher:write"))])
async def remove_subject_assignment(teacher_id: UUID, class_subject_id: int, db: AsyncSession = Depends(get_async_db)):
    teacher_id = str(teacher_id)
    assignment = (await db.execute(
        select(TeacherSubjectAssignment).where(
            TeacherSubjectAssignment.teacher_id == teacher_id,
            TeacherSubjectAssignment.class_subject_id == class_subject_id,
        )
    )).scalar_one_or_none()
    if not assignment:
        raise HTTPException(status_code=404, detail="Teacher is not assigned to this subject mapping")
    await db.delete(assignment)
    await db.commit()
    return {"status": "success", "message": "Teacher unassigned from subject"}

@router.get("/teachers/{teacher_id}/assignments", dependencies=[Depends(require_permission("teacher:read"))])
async def get_teacher_assignments(teacher_id: UUID, db: AsyncSession = Depends(get_async_db)):
    """Get all class-sections and subjects assigned to a specific teacher."""
    tid = str(teacher_id)
    teacher = await db.get(Teacher, tid)
    if not teacher:
        raise HTTPException(status_code=404, detail="Teacher not found")

    class_rows = (
        await db.execute(
            select(TeacherClassAssignment, ClassSection, Class, Section, AcademicSession)
            .join(ClassSection, ClassSection.id == TeacherClassAssignment.class_section_id)
            .join(Class, Class.id == ClassSection.class_id)
            .join(Section, Section.id == ClassSection.section_id)
            .join(AcademicSession, AcademicSession.id == ClassSection.academic_session_id)
            .where(TeacherClassAssignment.teacher_id == tid)
        )
    ).all()

    subject_rows = (
        await db.execute(
            select(TeacherSubjectAssignment, ClassSubject, ClassSection, Class, Section, Subject)
            .join(ClassSubject, ClassSubject.id == TeacherSubjectAssignment.class_subject_id)
            .join(ClassSection, ClassSection.id == ClassSubject.class_section_id)
            .join(Class, Class.id == ClassSection.class_id)
            .join(Section, Section.id == ClassSection.section_id)
            .join(Subject, Subject.id == ClassSubject.subject_id)
            .where(TeacherSubjectAssignment.teacher_id == tid)
        )
    ).all()

    return {
        "teacher_id": tid,
        "teacher_name": format_full_name(teacher.first_name, teacher.last_name),
        "employee_code": teacher.employee_code,
        "status": teacher.status.value if hasattr(teacher.status, "value") else teacher.status,
        "class_sections": [
            {
                "assignment_id": tca.id,
                "class_section_id": cs.id,
                "class_id": cls.id,
                "class_name": cls.class_name,
                "section_id": sec.id,
                "section_name": sec.section_name,
                "academic_session_id": sess.id,
                "session_name": sess.session_name,
                "is_primary_class_teacher": tca.is_primary_class_teacher,
            }
            for tca, cs, cls, sec, sess in class_rows
        ],
        "subjects": [
            {
                "assignment_id": tsa.id,
                "class_subject_id": csub.id,
                "class_section_id": cs.id,
                "class_id": cls.id,
                "class_name": cls.class_name,
                "section_id": sec.id,
                "section_name": sec.section_name,
                "subject_id": subj.id,
                "subject_name": subj.subject_name,
                "subject_code": getattr(subj, "subject_code", None),
            }
            for tsa, csub, cs, cls, sec, subj in subject_rows
        ],
    }


@router.get("/class-sections/{class_section_id}/teachers", dependencies=[Depends(require_permission("teacher:read"))])
async def get_teachers_for_class_section(class_section_id: int, db: AsyncSession = Depends(get_async_db)):
    """Get the primary class teacher and subject teachers assigned to a class-section."""
    cs = await db.get(ClassSection, class_section_id)
    if not cs:
        raise HTTPException(status_code=404, detail="Class section not found")

    primary_rows = (
        await db.execute(
            select(TeacherClassAssignment, Teacher)
            .join(Teacher, Teacher.id == TeacherClassAssignment.teacher_id)
            .where(TeacherClassAssignment.class_section_id == class_section_id)
        )
    ).all()

    subject_rows = (
        await db.execute(
            select(TeacherSubjectAssignment, Teacher, ClassSubject, Subject)
            .join(Teacher, Teacher.id == TeacherSubjectAssignment.teacher_id)
            .join(ClassSubject, ClassSubject.id == TeacherSubjectAssignment.class_subject_id)
            .join(Subject, Subject.id == ClassSubject.subject_id)
            .where(ClassSubject.class_section_id == class_section_id)
        )
    ).all()

    return {
        "class_section_id": class_section_id,
        "class_id": cs.class_id,
        "section_id": cs.section_id,
        "primary_teachers": [
            {
                "assignment_id": tca.id,
                "teacher_id": str(t.id),
                "employee_code": t.employee_code,
                "teacher_name": format_full_name(t.first_name, t.last_name),
                "status": t.status.value if hasattr(t.status, "value") else t.status,
                "is_primary_class_teacher": tca.is_primary_class_teacher,
            }
            for tca, t in primary_rows
        ],
        "subject_teachers": [
            {
                "assignment_id": tsa.id,
                "class_subject_id": csub.id,
                "subject_id": subj.id,
                "subject_name": subj.subject_name,
                "teacher_id": str(t.id),
                "employee_code": t.employee_code,
                "teacher_name": format_full_name(t.first_name, t.last_name),
                "status": t.status.value if hasattr(t.status, "value") else t.status,
            }
            for tsa, t, csub, subj in subject_rows
        ],
    }


@router.get("/class-subjects/{class_subject_id}/teachers", dependencies=[Depends(require_permission("teacher:read"))])
async def get_teachers_for_class_subject(class_subject_id: int, db: AsyncSession = Depends(get_async_db)):
    """Get all teachers assigned to a specific class-subject."""
    csub = await db.get(ClassSubject, class_subject_id)
    if not csub:
        raise HTTPException(status_code=404, detail="Class subject not found")

    cs = await db.get(ClassSection, csub.class_section_id)

    rows = (
        await db.execute(
            select(TeacherSubjectAssignment, Teacher)
            .join(Teacher, Teacher.id == TeacherSubjectAssignment.teacher_id)
            .where(TeacherSubjectAssignment.class_subject_id == class_subject_id)
        )
    ).all()

    return {
        "class_subject_id": class_subject_id,
        "class_section_id": csub.class_section_id,
        "class_id": cs.class_id if cs else None,
        "section_id": cs.section_id if cs else None,
        "subject_id": csub.subject_id,
        "teachers": [
            {
                "assignment_id": tsa.id,
                "teacher_id": str(t.id),
                "employee_code": t.employee_code,
                "teacher_name": format_full_name(t.first_name, t.last_name),
                "status": t.status.value if hasattr(t.status, "value") else t.status,
            }
            for tsa, t in rows
        ],
    }

# =============================================================================
# Gallery
# =============================================================================

@router.post("/gallery/album", status_code=201, dependencies=[Depends(require_permission("gallery:write"))])
async def create_gallery_album(payload: AlbumCreate, db: AsyncSession = Depends(get_async_db)):
    album = GalleryAlbum(title=payload.title, description=payload.description)
    db.add(album)
    await db.commit()
    await db.refresh(album)
    return {"status": "success", "album_id": album.id}


@router.get("/gallery/albums", status_code=200, dependencies=[Depends(require_permission("gallery:read"))])
async def list_gallery_albums(db: AsyncSession = Depends(get_async_db)):
    albums = (await db.execute(select(GalleryAlbum).order_by(GalleryAlbum.created_at.desc()))).scalars().all()
    response = []
    for a in albums:
        assets = (await db.execute(select(GalleryAsset).where(GalleryAsset.album_id == a.id))).scalars().all()
        response.append({
            "id": a.id,
            "title": a.title,
            "description": a.description,
            "created_at": a.created_at,
            "assets": [
                {"id": asset.id, "media_url": asset.media_url, "media_type": asset.media_type}
                for asset in assets
            ],
        })
    return response


@router.post("/gallery/album/{album_id}/image", status_code=201, dependencies=[Depends(require_permission("gallery:write"))])
async def upload_album_image(album_id: int, file: UploadFile = File(...), db: AsyncSession = Depends(get_async_db)):
    album = await db.get(GalleryAlbum, album_id)
    if not album:
        raise HTTPException(status_code=404, detail="Album not found")

    # 1. Reject unknowable/unsupported media types before reading the body.
    content_type = (file.content_type or "").split(";")[0].strip().lower()
    if content_type not in ALLOWED_IMAGE_CONTENT_TYPES:
        raise HTTPException(
            status_code=400,
            detail="Unsupported image type. Allowed: PNG, JPEG, WebP, GIF.",
        )
    ext = ALLOWED_IMAGE_CONTENT_TYPES[content_type]

    # 2. Enforce the size cap while reading (no unbounded buffering).
    data = await _read_upload_limited(file, MAX_IMAGE_UPLOAD_BYTES)
    if not data:
        raise HTTPException(status_code=400, detail="Empty file")

    # 3. Verify the bytes actually start with the expected magic number.
    if not _matches_magic_number(data, content_type):
        raise HTTPException(
            status_code=400,
            detail="File content does not match the declared image type.",
        )

    # 4. Store under a server-generated name inside the gallery directory.
    os.makedirs(GALLERY_STORAGE_DIR, exist_ok=True)
    filename = f"{uuid.uuid4().hex}{ext}"
    saved_path = _safe_storage_path(GALLERY_STORAGE_DIR, filename)
    with open(saved_path, "wb") as buffer:
        buffer.write(data)

    asset = GalleryAsset(
        album_id=album_id,
        media_url=saved_path,
        media_type=MediaTypeEnum.IMAGE.value,
    )
    db.add(asset)
    await db.commit()
    await db.refresh(asset)
    return {"status": "success", "asset_id": asset.id, "url": saved_path}


@router.post("/gallery/album/{album_id}/video", status_code=201, dependencies=[Depends(require_permission("gallery:write"))])
async def post_album_youtube_link(album_id: int, payload: YoutubeLinkPayload, db: AsyncSession = Depends(get_async_db)):
    album = await db.get(GalleryAlbum, album_id)
    if not album:
        raise HTTPException(status_code=404, detail="Album not found")
    raw_url = payload.youtube_url
    video_id = ""
    if "youtu.be/" in raw_url:
        video_id = raw_url.split("youtu.be/")[1].split("?")[0]
    elif "v=" in raw_url:
        video_id = raw_url.split("v=")[1].split("&")[0]
    elif "embed/" in raw_url:
        video_id = raw_url.split("embed/")[1].split("?")[0]
    elif "shorts/" in raw_url:
        video_id = raw_url.split("shorts/")[1].split("?")[0]
    else:
        raise HTTPException(status_code=400, detail="Invalid YouTube URL syntax")
    embedded_url = f"https://www.youtube.com/embed/{video_id}"
    asset = GalleryAsset(
        album_id=album_id,
        media_url=embedded_url,
        media_type=MediaTypeEnum.VIDEO.value,
    )
    db.add(asset)
    await db.commit()
    await db.refresh(asset)
    return {"status": "success", "asset_id": asset.id, "embedded_url": embedded_url}


def _remove_gallery_file(media_url: Optional[str]) -> None:
    """Best-effort removal of a locally stored gallery asset file.

    Remote URLs (YouTube embeds) and already-missing files are ignored.
    """
    if not media_url or media_url.startswith(("http://", "https://")):
        return
    try:
        if os.path.exists(media_url) and os.path.isfile(media_url):
            os.remove(media_url)
    except OSError:
        pass


@router.put("/gallery/albums/{album_id}", status_code=200, dependencies=[Depends(require_permission("gallery:write"))])
async def update_gallery_album(album_id: int, payload: AlbumUpdate, db: AsyncSession = Depends(get_async_db)):
    album = await db.get(GalleryAlbum, album_id)
    if not album:
        raise HTTPException(status_code=404, detail="Album not found")
    for k, v in payload.model_dump(exclude_unset=True).items():
        if v is not None:
            setattr(album, k, v)
    await db.commit()
    await db.refresh(album)
    return {"status": "success", "album_id": album.id, "title": album.title}


@router.delete("/gallery/albums/{album_id}", status_code=200, dependencies=[Depends(require_permission("gallery:write"))])
async def delete_gallery_album(album_id: int, db: AsyncSession = Depends(get_async_db)):
    album = await db.get(GalleryAlbum, album_id)
    if not album:
        raise HTTPException(status_code=404, detail="Album not found")
    assets = (await db.execute(select(GalleryAsset).where(GalleryAsset.album_id == album_id))).scalars().all()
    media_urls = [asset.media_url for asset in assets]
    # Delete the DB row first (album cascades to its assets); only remove the
    # physical files AFTER the commit succeeds so a failed DB delete never
    # leaves an orphaned row pointing at a missing file.
    await db.delete(album)
    await db.commit()
    for url in media_urls:
        _remove_gallery_file(url)
    return {"status": "success", "message": "Album and its media deleted"}


@router.delete("/gallery/assets/{asset_id}", status_code=200, dependencies=[Depends(require_permission("gallery:write"))])
async def delete_gallery_asset(asset_id: int, db: AsyncSession = Depends(get_async_db)):
    asset = await db.get(GalleryAsset, asset_id)
    if not asset:
        raise HTTPException(status_code=404, detail="Gallery asset not found")
    media_url = asset.media_url
    # DB row first, then the file: a commit failure must not leave a row that
    # points at an already-deleted file (file removal is best-effort below).
    await db.delete(asset)
    await db.commit()
    _remove_gallery_file(media_url)
    return {"status": "success", "message": "Gallery asset deleted"}


# =============================================================================
# Notification maintenance
# =============================================================================

@router.post("/notifications/maintenance", status_code=200, dependencies=[Depends(require_permission("notice:write"))])
async def notification_maintenance(db: AsyncSession = Depends(get_async_db)):
    try:
        fee_summary = await NotificationCronService.check_monthly_fee_defaulters(db)
        cleanup = await NotificationCronService.maintenance_cleanup(db)
        return {"fee_processing": fee_summary, "cleanup": cleanup, "timestamp": datetime.utcnow()}
    except Exception as e:
        await db.rollback()
        print(f"[ERROR] maintenance_cron: {e!r}")
        raise HTTPException(status_code=500, detail="Maintenance task failed. Please try again later.")


# =============================================================================
# Academic-session lifecycle: switching & promotion (data-preserving)
# =============================================================================

@router.post("/academic-sessions/{session_id}/activate", response_model=AcademicSessionResponse,
             dependencies=[Depends(require_permission("academic:session:activate"))])
async def activate_academic_session(session_id: int, db: AsyncSession = Depends(get_async_db)):
    """Switch the 'current' academic session WITHOUT deleting any data.

    Sets `is_current=True` on the target session and `False` on all others.
    Existing records (enrollments, class sections, grades, fees, attendance)
    remain untouched because they are keyed to their own session via
    class_sections.academic_session_id. A freshly activated session naturally
    starts with no enrollments — the admin re-enrolls / promotes students into
    it, giving fresh records for the new session.
    """
    session = await db.get(AcademicSession, session_id)
    if not session:
        raise HTTPException(status_code=404, detail="Academic session not found")

    await db.execute(update(AcademicSession).values(is_current=False))
    session.is_current = True
    await db.commit()
    await db.refresh(session)
    return session


@router.get("/academic-sessions/{session_id}/enrollments", response_model=List[dict],
            dependencies=[Depends(require_permission("student:read"))])
async def list_session_enrollments(session_id: int, db: AsyncSession = Depends(get_async_db)):
    """Enrollment roll for a given session (proves old-session records persist)."""
    try:
        await db.get(AcademicSession, session_id)
    except Exception:
        pass
    session = await db.get(AcademicSession, session_id)
    if not session:
        raise HTTPException(status_code=404, detail="Academic session not found")

    rows = (await db.execute(
        select(
            StudentAcademicEnrollment.id,
            StudentAcademicEnrollment.student_id,
            Student.first_name,
            Student.last_name,
            Student.admission_number,
            ClassSection.class_id,
            Section.section_name,
            StudentAcademicEnrollment.roll_number,
            StudentAcademicEnrollment.enrollment_status,
        )
        .join(ClassSection, ClassSection.id == StudentAcademicEnrollment.class_section_id)
        .join(Class, Class.id == ClassSection.class_id)
        .join(Section, Section.id == ClassSection.section_id)
        .join(Student, Student.id == StudentAcademicEnrollment.student_id)
        .where(ClassSection.academic_session_id == session_id)
    )).all()

    return [
        {
            "enrollment_id": r[0],
            "student_id": str(r[1]),
            "student_name": f"{r[2]} {r[3]}",
            "admission_number": r[4],
            "class_id": r[5],
            "section_name": r[6],
            "roll_number": r[7],
            "enrollment_status": r[8],
        }
        for r in rows
    ]


class PromotionItem(BaseModel):
    # Incoming: (student_id, from_class_section_id, to_class_section_id)
    student_id: str
    from_class_section_id: int
    to_class_section_id: int


class PromotionRequest(BaseModel):
    items: List[PromotionItem]


@router.post("/promotions", status_code=200,
             dependencies=[Depends(require_permission("academic:promote"))])
async def promote_students(payload: PromotionRequest, db: AsyncSession = Depends(get_async_db)):
    """Promote students into a new session's class section.

    Semantics (data-preserving):
      * The old-session enrollment is marked PROMOTED (its historical grades,
        fees and attendance remain intact and queryable).
      * A brand-new enrollment is created in the target class section, which
        belongs to the new academic session — so the new session starts with
        FRESH fee records / attendance / grades (nothing is copied forward).
    """
    promoted = []
    errors = []

    for item in payload.items:
        # Validate target class section (must belong to a real class section).
        target = await db.get(ClassSection, item.to_class_section_id)
        if not target:
            errors.append({"student_id": item.student_id, "error": "target class section not found"})
            continue

        # Find the existing (old) enrollment for this student in the FROM section.
        old_enroll = (await db.execute(
            select(StudentAcademicEnrollment).where(
                StudentAcademicEnrollment.student_id == item.student_id,
                StudentAcademicEnrollment.class_section_id == item.from_class_section_id,
            )
        )).scalar_one_or_none()

        if not old_enroll:
            errors.append({"student_id": item.student_id, "error": "no enrollment in the source class section"})
            continue

        # Already enrolled in the target?
        dup = (await db.execute(
            select(StudentAcademicEnrollment).where(
                StudentAcademicEnrollment.student_id == item.student_id,
                StudentAcademicEnrollment.class_section_id == item.to_class_section_id,
            )
        )).scalar_one_or_none()
        if dup:
            errors.append({"student_id": item.student_id, "error": "already enrolled in target class section"})
            continue

        # Mark old enrollment promoted (keeps its historical data).
        old_enroll.enrollment_status = EnrollmentStatusEnum.PROMOTED.value

        # Compute next roll number in the target section.
        max_roll = (await db.execute(
            select(func.max(StudentAcademicEnrollment.roll_number)).where(
                StudentAcademicEnrollment.class_section_id == item.to_class_section_id
            )
        )).scalar()
        next_roll = (max_roll or 0) + 1

        new_enroll = StudentAcademicEnrollment(
            student_id=item.student_id,
            class_section_id=item.to_class_section_id,
            roll_number=next_roll,
            enrollment_status=EnrollmentStatusEnum.ACTIVE.value,
        )
        db.add(new_enroll)
        promoted.append({
            "student_id": item.student_id,
            "from_class_section_id": item.from_class_section_id,
            "to_class_section_id": item.to_class_section_id,
            "new_enrollment_id": None,  # filled after flush
            "old_enrollment_id": old_enroll.id,
        })

    await db.flush()
    for p in promoted:
        # find the just-created new enrollment id
        new = (await db.execute(
            select(StudentAcademicEnrollment).where(
                StudentAcademicEnrollment.student_id == p["student_id"],
                StudentAcademicEnrollment.class_section_id == p["to_class_section_id"],
            )
        )).scalar_one_or_none()
        if new:
            p["new_enrollment_id"] = new.id

    await db.commit()
    return {"status": "success", "promoted": promoted, "errors": errors}

@router.post(
    "/users/{user_id}/upload",
    status_code=200,
    dependencies=[Depends(require_admin)],
)
async def upload_user_document(
    user_id: UUID,
    doc_type: Literal["profile_photo", "id_document"] = Form(...),
    file: UploadFile = File(...),
    db: AsyncSession = Depends(get_async_db),
):
    user = await db.get(User, user_id)
    if not user:
        raise HTTPException(status_code=404, detail="User not found")

    saved_path = await _save_validated_document(
        file, image_only=(doc_type == "profile_photo")
    )
    field_name = f"{doc_type}_url"
    setattr(user, field_name, saved_path)
    await db.commit()
    await db.refresh(user)
    return {
        "status": "success",
        "user_id": str(user.id),
        "doc_type": doc_type,
        "url": saved_path,
    }

def _delete_stored_file(file_url: str | None) -> None:
    if not file_url:
        return
    filename = os.path.basename(file_url)
    candidate = _safe_storage_path(DOCS_STORAGE_DIR, filename)
    if os.path.isfile(candidate):
        os.remove(candidate)


def _serialize_entity_documents(
    entity_type: str,
    entity_id: UUID,
    doc_map: dict[str, str | None],
) -> dict:
    return {
        "entity_type": entity_type,
        "entity_id": str(entity_id),
        "documents": {
            doc_type: {
                "url": url,
                "uploaded": bool(url),
            }
            for doc_type, url in doc_map.items()
        },
    }

USER_DOC_TYPES = Literal["profile_photo", "id_document"]


@router.get(
    "/users/{user_id}/documents",
    status_code=200,
    dependencies=[Depends(require_permission("user:read"))],
)
async def get_user_documents(
    user_id: UUID,
    doc_type: Optional[USER_DOC_TYPES] = Query(None),
    db: AsyncSession = Depends(get_async_db),
):
    user = await db.get(User, user_id)
    if not user:
        raise HTTPException(status_code=404, detail="User not found")

    all_docs = {
        "profile_photo": user.profile_photo_url,
        "id_document": user.id_document_url,
    }
    if doc_type:
        return _serialize_entity_documents("user", user.id, {doc_type: all_docs[doc_type]})
    return _serialize_entity_documents("user", user.id, all_docs)


@router.post(
    "/users/{user_id}/documents",
    status_code=201,
    dependencies=[Depends(require_permission("user:write"))],
)
async def create_user_document(
    user_id: UUID,
    doc_type: USER_DOC_TYPES = Form(...),
    file: UploadFile = File(...),
    db: AsyncSession = Depends(get_async_db),
):
    user = await db.get(User, user_id)
    if not user:
        raise HTTPException(status_code=404, detail="User not found")

    field_name = f"{doc_type}_url"
    if getattr(user, field_name):
        raise HTTPException(
            status_code=409,
            detail=f"{doc_type} already exists. Use PUT to replace it.",
        )

    saved_path = await _save_validated_document(file, image_only=(doc_type == "profile_photo"))
    setattr(user, field_name, saved_path)
    await db.commit()
    await db.refresh(user)
    return {"status": "created", "user_id": str(user.id), "doc_type": doc_type, "url": saved_path}


@router.put(
    "/users/{user_id}/documents",
    status_code=200,
    dependencies=[Depends(require_permission("user:write"))],
)
async def update_user_document(
    user_id: UUID,
    doc_type: USER_DOC_TYPES = Form(...),
    file: UploadFile = File(...),
    db: AsyncSession = Depends(get_async_db),
):
    user = await db.get(User, user_id)
    if not user:
        raise HTTPException(status_code=404, detail="User not found")

    field_name = f"{doc_type}_url"
    old_url = getattr(user, field_name)
    saved_path = await _save_validated_document(file, image_only=(doc_type == "profile_photo"))

    setattr(user, field_name, saved_path)
    await db.commit()
    await db.refresh(user)
    _delete_stored_file(old_url)
    return {"status": "updated", "user_id": str(user.id), "doc_type": doc_type, "url": saved_path}


@router.delete(
    "/users/{user_id}/documents/{doc_type}",
    status_code=200,
    dependencies=[Depends(require_permission("user:write"))],
)
async def delete_user_document(
    user_id: UUID,
    doc_type: USER_DOC_TYPES,
    db: AsyncSession = Depends(get_async_db),
):
    user = await db.get(User, user_id)
    if not user:
        raise HTTPException(status_code=404, detail="User not found")

    field_name = f"{doc_type}_url"
    old_url = getattr(user, field_name)
    if not old_url:
        raise HTTPException(status_code=404, detail=f"No {doc_type} found for user")

    setattr(user, field_name, None)
    await db.commit()
    _delete_stored_file(old_url)
    return {"status": "deleted", "user_id": str(user.id), "doc_type": doc_type}

TEACHER_DOC_TYPES = Literal["profile_photo", "id_document", "qualification_document"]


@router.get(
    "/teachers/{teacher_id}/documents",
    status_code=200,
    dependencies=[Depends(require_permission("teacher:read"))],
)
async def get_teacher_documents(
    teacher_id: UUID,
    doc_type: Optional[TEACHER_DOC_TYPES] = Query(None),
    db: AsyncSession = Depends(get_async_db),
):
    teacher = await db.get(Teacher, teacher_id)
    if not teacher:
        raise HTTPException(status_code=404, detail="Teacher not found")

    all_docs = {
        "profile_photo": teacher.profile_photo_url,
        "id_document": teacher.id_document_url,
        "qualification_document": teacher.qualification_document_url,
    }
    if doc_type:
        return _serialize_entity_documents("teacher", teacher.id, {doc_type: all_docs[doc_type]})
    return _serialize_entity_documents("teacher", teacher.id, all_docs)


@router.post(
    "/teachers/{teacher_id}/documents",
    status_code=201,
    dependencies=[Depends(require_permission("teacher:write"))],
)
async def create_teacher_document(
    teacher_id: UUID,
    doc_type: TEACHER_DOC_TYPES = Form(...),
    file: UploadFile = File(...),
    db: AsyncSession = Depends(get_async_db),
):
    teacher = await db.get(Teacher, teacher_id)
    if not teacher:
        raise HTTPException(status_code=404, detail="Teacher not found")

    field_name = f"{doc_type}_url"
    if getattr(teacher, field_name):
        raise HTTPException(
            status_code=409,
            detail=f"{doc_type} already exists. Use PUT to replace it.",
        )

    saved_path = await _save_validated_document(file, image_only=(doc_type == "profile_photo"))
    setattr(teacher, field_name, saved_path)
    await db.commit()
    await db.refresh(teacher)
    return {"status": "created", "teacher_id": str(teacher.id), "doc_type": doc_type, "url": saved_path}


@router.put(
    "/teachers/{teacher_id}/documents",
    status_code=200,
    dependencies=[Depends(require_permission("teacher:write"))],
)
async def update_teacher_document(
    teacher_id: UUID,
    doc_type: TEACHER_DOC_TYPES = Form(...),
    file: UploadFile = File(...),
    db: AsyncSession = Depends(get_async_db),
):
    teacher = await db.get(Teacher, teacher_id)
    if not teacher:
        raise HTTPException(status_code=404, detail="Teacher not found")

    field_name = f"{doc_type}_url"
    old_url = getattr(teacher, field_name)
    saved_path = await _save_validated_document(file, image_only=(doc_type == "profile_photo"))

    setattr(teacher, field_name, saved_path)
    await db.commit()
    await db.refresh(teacher)
    _delete_stored_file(old_url)
    return {"status": "updated", "teacher_id": str(teacher.id), "doc_type": doc_type, "url": saved_path}


@router.delete(
    "/teachers/{teacher_id}/documents/{doc_type}",
    status_code=200,
    dependencies=[Depends(require_permission("teacher:write"))],
)
async def delete_teacher_document(
    teacher_id: UUID,
    doc_type: TEACHER_DOC_TYPES,
    db: AsyncSession = Depends(get_async_db),
):
    teacher = await db.get(Teacher, teacher_id)
    if not teacher:
        raise HTTPException(status_code=404, detail="Teacher not found")

    field_name = f"{doc_type}_url"
    old_url = getattr(teacher, field_name)
    if not old_url:
        raise HTTPException(status_code=404, detail=f"No {doc_type} found for teacher")

    setattr(teacher, field_name, None)
    await db.commit()
    _delete_stored_file(old_url)
    return {"status": "deleted", "teacher_id": str(teacher.id), "doc_type": doc_type}

STUDENT_DOC_TYPES = Literal["profile_photo", "id_document", "birth_certificate"]


@router.get(
    "/students/{student_id}/documents",
    status_code=200,
    dependencies=[Depends(require_permission("student:read"))],
)
async def get_student_documents(
    student_id: UUID,
    doc_type: Optional[STUDENT_DOC_TYPES] = Query(None),
    db: AsyncSession = Depends(get_async_db),
):
    student = await db.get(Student, student_id)
    if not student:
        raise HTTPException(status_code=404, detail="Student not found")

    all_docs = {
        "profile_photo": student.profile_photo_url,
        "id_document": student.id_document_url,
        "birth_certificate": student.birth_certificate_url,
    }
    if doc_type:
        return _serialize_entity_documents("student", student.id, {doc_type: all_docs[doc_type]})
    return _serialize_entity_documents("student", student.id, all_docs)


@router.post(
    "/students/{student_id}/documents",
    status_code=201,
    dependencies=[Depends(require_permission("student:write"))],
)
async def create_student_document(
    student_id: UUID,
    doc_type: STUDENT_DOC_TYPES = Form(...),
    file: UploadFile = File(...),
    db: AsyncSession = Depends(get_async_db),
):
    student = await db.get(Student, student_id)
    if not student:
        raise HTTPException(status_code=404, detail="Student not found")

    field_name = f"{doc_type}_url"
    if getattr(student, field_name):
        raise HTTPException(
            status_code=409,
            detail=f"{doc_type} already exists. Use PUT to replace it.",
        )

    saved_path = await _save_validated_document(file, image_only=(doc_type == "profile_photo"))
    setattr(student, field_name, saved_path)
    await db.commit()
    await db.refresh(student)
    return {"status": "created", "student_id": str(student.id), "doc_type": doc_type, "url": saved_path}


@router.put(
    "/students/{student_id}/documents",
    status_code=200,
    dependencies=[Depends(require_permission("student:write"))],
)
async def update_student_document(
    student_id: UUID,
    doc_type: STUDENT_DOC_TYPES = Form(...),
    file: UploadFile = File(...),
    db: AsyncSession = Depends(get_async_db),
):
    student = await db.get(Student, student_id)
    if not student:
        raise HTTPException(status_code=404, detail="Student not found")

    field_name = f"{doc_type}_url"
    old_url = getattr(student, field_name)
    saved_path = await _save_validated_document(file, image_only=(doc_type == "profile_photo"))

    setattr(student, field_name, saved_path)
    await db.commit()
    await db.refresh(student)
    _delete_stored_file(old_url)
    return {"status": "updated", "student_id": str(student.id), "doc_type": doc_type, "url": saved_path}


@router.delete(
    "/students/{student_id}/documents/{doc_type}",
    status_code=200,
    dependencies=[Depends(require_permission("student:write"))],
)
async def delete_student_document(
    student_id: UUID,
    doc_type: STUDENT_DOC_TYPES,
    db: AsyncSession = Depends(get_async_db),
):
    student = await db.get(Student, student_id)
    if not student:
        raise HTTPException(status_code=404, detail="Student not found")

    field_name = f"{doc_type}_url"
    old_url = getattr(student, field_name)
    if not old_url:
        raise HTTPException(status_code=404, detail=f"No {doc_type} found for student")

    setattr(student, field_name, None)
    await db.commit()
    _delete_stored_file(old_url)
    return {"status": "deleted", "student_id": str(student.id), "doc_type": doc_type}


# @router.post(
#     "/teachers/{teacher_id}/upload",
#     status_code=200,
#     dependencies=[Depends(require_permission("teacher:write"))],
# )
# async def upload_teacher_document(
#     teacher_id: UUID,
#     doc_type: Literal["profile_photo", "id_document", "qualification_document"] = Form(...),
#     file: UploadFile = File(...),
#     db: AsyncSession = Depends(get_async_db),
# ):
#     teacher = await db.get(Teacher, teacher_id)
#     if not teacher:
#         raise HTTPException(status_code=404, detail="Teacher not found")

#     saved_path = await _save_validated_document(
#         file, image_only=(doc_type == "profile_photo")
#     )
#     field_name = f"{doc_type}_url"
#     setattr(teacher, field_name, saved_path)
#     await db.commit()
#     await db.refresh(teacher)
#     return {
#         "status": "success",
#         "teacher_id": str(teacher.id),
#         "doc_type": doc_type,
#         "url": saved_path,
#     }


# @router.post(
#     "/students/{student_id}/upload",
#     status_code=200,
#     dependencies=[Depends(require_permission("student:write"))],
# )
# async def upload_student_document(
#     student_id: UUID,
#     doc_type: Literal["profile_photo", "id_document", "birth_certificate"] = Form(...),
#     file: UploadFile = File(...),
#     db: AsyncSession = Depends(get_async_db),
# ):
#     student = await db.get(Student, student_id)
#     if not student:
#         raise HTTPException(status_code=404, detail="Student not found")

#     saved_path = await _save_validated_document(
#         file, image_only=(doc_type == "profile_photo")
#     )
#     field_name = f"{doc_type}_url"
#     setattr(student, field_name, saved_path)
#     await db.commit()
#     await db.refresh(student)
#     return {
#         "status": "success",
#         "student_id": str(student.id),
#         "doc_type": doc_type,
#         "url": saved_path,
#     }