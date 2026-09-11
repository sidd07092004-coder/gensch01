"""Operational admin endpoints: Dashboard, Transport, Library, Timetable, HR leave.

All endpoints are permission-gated (see app/api/dependencies.require_permission)
so the super admin can grant e.g. only `transport:write` to a transport staff role.
"""
from datetime import date
from typing import Annotated, List, Optional
from uuid import UUID as _UUID

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, func, update
from sqlalchemy.orm import selectinload
from pydantic import BaseModel, Field, StringConstraints, field_validator

NonBlankStr = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]

from config.database import get_async_db
from app.api.dependencies import require_any_staff, require_permission
from app.models.user import Student, Teacher
from app.models.academic import AcademicSession, ClassSection
from app.models.enrolment import StudentAcademicEnrollment
from app.models.attendance import StudentAttendanceLog
from app.models.accounting import StudentMonthlyFeeStatus, FeeStatusEnum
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

router = APIRouter(
    prefix="/admin",
    tags=["Operations Modules (Dashboard / Transport / Library / Timetable / HR)"],
    dependencies=[Depends(require_any_staff)],
)


def _normalize_uuid_field(value: Optional[str]) -> Optional[str]:
    """Validate optional UUID-typed string fields (raises a friendly 422)."""
    if value is None or value == "":
        return value
    try:
        return str(_UUID(str(value)))
    except (ValueError, AttributeError, TypeError):
        raise ValueError("must be a valid UUID")


# ---------------------------------------------------------------------------
# Schemas
# ---------------------------------------------------------------------------
class BusRouteCreate(BaseModel):
    route_name: NonBlankStr = Field(..., min_length=2, max_length=100)
    vehicle_number: Optional[str] = None
    driver_name: Optional[str] = None
    driver_phone: Optional[str] = None
    monthly_fee: float = 0.0


class BusRouteUpdate(BaseModel):
    route_name: Optional[str] = None
    vehicle_number: Optional[str] = None
    driver_name: Optional[str] = None
    driver_phone: Optional[str] = None
    monthly_fee: Optional[float] = None


class BusStopCreate(BaseModel):
    route_id: int
    stop_name: NonBlankStr = Field(..., max_length=100)
    sequence: int = 1


class TransportAllocationCreate(BaseModel):
    student_id: str
    academic_session_id: int
    route_id: int
    stop_id: Optional[int] = None

    @field_validator("student_id")
    @classmethod
    def _valid_student_uuid(cls, v: str) -> str:
        return _normalize_uuid_field(v)


class LibraryBookCreate(BaseModel):
    title: NonBlankStr = Field(..., max_length=200)
    author: Optional[str] = None
    isbn: Optional[str] = None
    publisher: Optional[str] = None
    edition: Optional[str] = None
    copies_count: int = 1  # number of physical copies to create


class LibraryIssueCreate(BaseModel):
    book_copy_id: int
    borrower_type: str = "STUDENT"
    student_id: Optional[str] = None
    teacher_id: Optional[str] = None
    due_date: date
    issue_date: date

    @field_validator("student_id", "teacher_id")
    @classmethod
    def _valid_borrower_uuid(cls, v: Optional[str]) -> Optional[str]:
        return _normalize_uuid_field(v)


class IssueReturnRequest(BaseModel):
    return_date: date
    fine: float = 0.0


class TimetableSlotCreate(BaseModel):
    class_section_id: int
    day_of_week: int = Field(..., ge=1, le=6, description="1=Monday ... 6=Saturday")
    period_number: int = Field(..., ge=1, description="Period must be positive")
    start_time: Optional[str] = None
    end_time: Optional[str] = None
    class_subject_id: Optional[int] = None
    teacher_id: Optional[str] = None

    @field_validator("teacher_id")
    @classmethod
    def _valid_teacher_uuid(cls, v: Optional[str]) -> Optional[str]:
        return _normalize_uuid_field(v)


class LeaveCreate(BaseModel):
    teacher_id: str
    leave_type: str
    start_date: date
    end_date: date
    reason: Optional[str] = None
    status: str = "PENDING"

    @field_validator("teacher_id")
    @classmethod
    def _valid_teacher_uuid(cls, v: str) -> str:
        return _normalize_uuid_field(v)


class LeaveReview(BaseModel):
    status: str = Field(..., pattern="^(APPROVED|REJECTED|CANCELLED)$")


# =============================================================================
# Dashboard & Reports
# =============================================================================
@router.get("/dashboard/stats", dependencies=[Depends(require_permission("dashboard:read"))])
async def dashboard_stats(db: AsyncSession = Depends(get_async_db)):
    student_count = (await db.execute(select(func.count(Student.id)))).scalar() or 0
    teacher_count = (await db.execute(select(func.count(Teacher.id)))).scalar() or 0
    current_session = (await db.execute(select(AcademicSession).where(AcademicSession.is_current.is_(True)))).scalars().first()
    active_enrollments = (await db.execute(
        select(func.count(StudentAcademicEnrollment.id)).where(StudentAcademicEnrollment.enrollment_status == "ACTIVE")
    )).scalar() or 0

    async def _fee_count(status_val):
        return (await db.execute(
            select(func.count(StudentMonthlyFeeStatus.id)).where(StudentMonthlyFeeStatus.status == status_val)
        )).scalar() or 0

    return {
        "students": student_count,
        "teachers": teacher_count,
        "active_enrollments": active_enrollments,
        "current_session": current_session.session_name if current_session else None,
        "fees": {
            "unpaid": await _fee_count(FeeStatusEnum.UNPAID.value),
            "partial": await _fee_count(FeeStatusEnum.PARTIAL.value),
            "paid": await _fee_count(FeeStatusEnum.PAID.value),
        },
    }


@router.get("/dashboard/fee-collection-report", dependencies=[Depends(require_permission("dashboard:read"))])
async def fee_collection_report(db: AsyncSession = Depends(get_async_db)):
    """Aggregated fee collection by class_section (session-aware)."""
    rows = (await db.execute(
        select(
            ClassSection.id,
            func.count(StudentMonthlyFeeStatus.id),
            func.coalesce(func.sum(StudentMonthlyFeeStatus.total_due), 0),
            func.coalesce(func.sum(StudentMonthlyFeeStatus.total_paid), 0),
        )
        .select_from(StudentMonthlyFeeStatus)
        .join(StudentAcademicEnrollment, StudentAcademicEnrollment.id == StudentMonthlyFeeStatus.enrollment_id)
        .join(ClassSection, ClassSection.id == StudentAcademicEnrollment.class_section_id)
        .group_by(ClassSection.id)
    )).all()
    return [
        {
            "class_section_id": r[0],
            "records": r[1],
            "total_due": float(r[2]),
            "total_paid": float(r[3]),
            "outstanding": float(r[2]) - float(r[3]),
        }
        for r in rows
    ]


@router.get("/dashboard/attendance-report", dependencies=[Depends(require_permission("dashboard:read"))])
async def attendance_report(
    class_section_id: Optional[int] = None,
    db: AsyncSession = Depends(get_async_db),
):
    query = select(
        StudentAttendanceLog.status,
        func.count(StudentAttendanceLog.id),
    ).join(StudentAcademicEnrollment, StudentAcademicEnrollment.id == StudentAttendanceLog.enrollment_id)
    if class_section_id:
        query = query.where(StudentAcademicEnrollment.class_section_id == class_section_id)
    query = query.group_by(StudentAttendanceLog.status)
    rows = (await db.execute(query)).all()
    return {r[0]: r[1] for r in rows}


# =============================================================================
# Transport
# =============================================================================
@router.post("/transport/routes", status_code=201, dependencies=[Depends(require_permission("transport:write"))])
async def create_bus_route(payload: BusRouteCreate, db: AsyncSession = Depends(get_async_db)):
    route = BusRoute(**payload.model_dump())
    db.add(route)
    await db.commit()
    await db.refresh(route)
    return route


@router.get("/transport/routes", dependencies=[Depends(require_permission("transport:read"))])
async def list_bus_routes(db: AsyncSession = Depends(get_async_db)):
    routes = (await db.execute(select(BusRoute).options(selectinload(BusRoute.stops)).order_by(BusRoute.route_name))).scalars().all()
    return [
        {
            "id": r.id,
            "route_name": r.route_name,
            "vehicle_number": r.vehicle_number,
            "driver_name": r.driver_name,
            "driver_phone": r.driver_phone,
            "monthly_fee": float(r.monthly_fee),
            "stops": [{"id": s.id, "stop_name": s.stop_name, "sequence": s.sequence} for s in r.stops],
        }
        for r in routes
    ]


@router.put("/transport/routes/{route_id}", dependencies=[Depends(require_permission("transport:write"))])
async def update_bus_route(route_id: int, payload: BusRouteUpdate, db: AsyncSession = Depends(get_async_db)):
    route = await db.get(BusRoute, route_id)
    if not route:
        raise HTTPException(404, "Route not found")
    for k, v in payload.model_dump(exclude_unset=True).items():
        setattr(route, k, v)
    await db.commit()
    await db.refresh(route)
    return route


@router.post("/transport/stops", status_code=201, dependencies=[Depends(require_permission("transport:write"))])
async def add_bus_stop(payload: BusStopCreate, db: AsyncSession = Depends(get_async_db)):
    if not await db.get(BusRoute, payload.route_id):
        raise HTTPException(404, "Route not found")
    stop = BusStop(**payload.model_dump())
    db.add(stop)
    await db.commit()
    await db.refresh(stop)
    return stop


@router.post("/transport/allocations", status_code=201, dependencies=[Depends(require_permission("transport:write"))])
async def allocate_transport(payload: TransportAllocationCreate, db: AsyncSession = Depends(get_async_db)):
    if not await db.get(Student, payload.student_id):
        raise HTTPException(404, "Student not found")
    if not await db.get(BusRoute, payload.route_id):
        raise HTTPException(404, "Route not found")
    if not await db.get(AcademicSession, payload.academic_session_id):
        raise HTTPException(404, "Academic session not found")
    if payload.stop_id is not None and not await db.get(BusStop, payload.stop_id):
        raise HTTPException(404, "Stop not found")
    alloc = StudentTransportAllocation(**payload.model_dump())
    db.add(alloc)
    await db.commit()
    await db.refresh(alloc)
    return alloc


@router.get("/transport/allocations", dependencies=[Depends(require_permission("transport:read"))])
async def list_transport_allocations(db: AsyncSession = Depends(get_async_db)):
    rows = (await db.execute(
        select(StudentTransportAllocation, Student.first_name, Student.last_name, BusRoute.route_name)
        .join(Student, Student.id == StudentTransportAllocation.student_id)
        .join(BusRoute, BusRoute.id == StudentTransportAllocation.route_id)
    )).all()
    return [
        {
            "id": a.id,
            "student_id": str(a.student_id),
            "student_name": f"{fn} {ln}",
            "route_id": a.route_id,
            "route_name": rn,
            "academic_session_id": a.academic_session_id,
            "is_active": a.is_active,
        }
        for a, fn, ln, rn in rows
    ]


# =============================================================================
# Library
# =============================================================================
@router.post("/library/books", status_code=201, dependencies=[Depends(require_permission("library:write"))])
async def create_library_book(payload: LibraryBookCreate, db: AsyncSession = Depends(get_async_db)):
    if payload.isbn:
        dup = await db.execute(select(LibraryBook).where(LibraryBook.isbn == payload.isbn))
        if dup.scalar_one_or_none():
            raise HTTPException(400, "A book with this ISBN already exists")
    book = LibraryBook(title=payload.title, author=payload.author, isbn=payload.isbn,
                       publisher=payload.publisher, edition=payload.edition)
    db.add(book)
    await db.flush()
    for i in range(payload.copies_count):
        db.add(LibraryBookCopy(book_id=book.id, accession_number=f"ACC-{book.id}-{i+1}", status="AVAILABLE"))
    await db.commit()
    await db.refresh(book)
    return {"id": book.id, "title": book.title, "author": book.author, "isbn": book.isbn,
            "copies_created": payload.copies_count}


@router.get("/library/books", dependencies=[Depends(require_permission("library:read"))])
async def list_library_books(db: AsyncSession = Depends(get_async_db)):
    books = (await db.execute(select(LibraryBook).order_by(LibraryBook.title))).scalars().all()
    return [
        {
            "id": b.id,
            "title": b.title,
            "author": b.author,
            "isbn": b.isbn,
            "publisher": b.publisher,
            "edition": b.edition,
        }
        for b in books
    ]


@router.get("/library/copies", dependencies=[Depends(require_permission("library:read"))])
async def list_library_copies(
    status_filter: Optional[str] = None,
    db: AsyncSession = Depends(get_async_db),
):
    query = select(LibraryBookCopy, LibraryBook.title).join(LibraryBook, LibraryBook.id == LibraryBookCopy.book_id)
    if status_filter:
        query = query.where(LibraryBookCopy.status == status_filter)
    rows = (await db.execute(query.order_by(LibraryBookCopy.accession_number))).all()
    return [{"id": c.id, "accession_number": c.accession_number, "status": c.status,
             "book_title": title} for c, title in rows]


@router.post("/library/issues", status_code=201, dependencies=[Depends(require_permission("library:write"))])
async def issue_book(payload: LibraryIssueCreate, db: AsyncSession = Depends(get_async_db)):
    copy = await db.get(LibraryBookCopy, payload.book_copy_id)
    if not copy:
        raise HTTPException(404, "Book copy not found")
    if copy.status != "AVAILABLE":
        raise HTTPException(400, "Book copy is not available")
    issue = LibraryIssue(**payload.model_dump())
    db.add(issue)
    copy.status = "ISSUED"
    await db.commit()
    await db.refresh(issue)
    return issue


@router.post("/library/issues/{issue_id}/return", dependencies=[Depends(require_permission("library:write"))])
async def return_book(issue_id: int, payload: IssueReturnRequest, db: AsyncSession = Depends(get_async_db)):
    issue = await db.get(LibraryIssue, issue_id)
    if not issue:
        raise HTTPException(404, "Issue record not found")
    if issue.return_date:
        raise HTTPException(400, "Book already returned")
    issue.return_date = payload.return_date
    issue.fine = payload.fine
    copy = await db.get(LibraryBookCopy, issue.book_copy_id)
    if copy:
        copy.status = "AVAILABLE"
    await db.commit()
    await db.refresh(issue)
    return issue


@router.get("/library/issues", dependencies=[Depends(require_permission("library:read"))])
async def list_library_issues(
    open_only: bool = False,
    db: AsyncSession = Depends(get_async_db),
):
    query = select(LibraryIssue, LibraryBookCopy.accession_number, LibraryBook.title).join(
        LibraryBookCopy, LibraryBookCopy.id == LibraryIssue.book_copy_id
    ).join(LibraryBook, LibraryBook.id == LibraryBookCopy.book_id)
    if open_only:
        query = query.where(LibraryIssue.return_date.is_(None))
    rows = (await db.execute(query.order_by(LibraryIssue.issue_date.desc()))).all()
    return [
        {
            "id": i.id,
            "accession_number": acc,
            "book_title": title,
            "borrower_type": i.borrower_type,
            "student_id": str(i.student_id) if i.student_id else None,
            "teacher_id": str(i.teacher_id) if i.teacher_id else None,
            "issue_date": i.issue_date,
            "due_date": i.due_date,
            "return_date": i.return_date,
            "fine": float(i.fine),
        }
        for i, acc, title in rows
    ]


# =============================================================================
# Timetable
# =============================================================================
@router.post("/timetable/slots", status_code=201, dependencies=[Depends(require_permission("timetable:write"))])
async def create_timetable_slot(payload: TimetableSlotCreate, db: AsyncSession = Depends(get_async_db)):
    if not await db.get(ClassSection, payload.class_section_id):
        raise HTTPException(404, "Class section not found")
    if payload.class_subject_id is not None:
        from app.models.academic import ClassSubject
        if not await db.get(ClassSubject, payload.class_subject_id):
            raise HTTPException(400, "class_subject_id does not exist")
    if payload.teacher_id is not None:
        if not await db.get(Teacher, payload.teacher_id):
            raise HTTPException(400, "teacher_id does not exist")
    dup = (await db.execute(
        select(TimetableSlot).where(
            TimetableSlot.class_section_id == payload.class_section_id,
            TimetableSlot.day_of_week == payload.day_of_week,
            TimetableSlot.period_number == payload.period_number,
        )
    )).scalar_one_or_none()
    if dup:
        raise HTTPException(400, "A slot already exists for this class section / day / period")
    data = payload.model_dump(exclude_unset=True)
    if data.get("start_time"):
        data["start_time"] = _parse_time(data["start_time"])
    if data.get("end_time"):
        data["end_time"] = _parse_time(data["end_time"])
    slot = TimetableSlot(**data)
    db.add(slot)
    await db.commit()
    await db.refresh(slot)
    return slot


@router.get("/timetable/slots", dependencies=[Depends(require_permission("timetable:read"))])
async def list_timetable_slots(
    class_section_id: Optional[int] = None,
    db: AsyncSession = Depends(get_async_db),
):
    query = select(TimetableSlot)
    if class_section_id:
        query = query.where(TimetableSlot.class_section_id == class_section_id)
    rows = (await db.execute(query.order_by(TimetableSlot.class_section_id, TimetableSlot.day_of_week, TimetableSlot.period_number))).scalars().all()
    return [
        {
            "id": s.id,
            "class_section_id": s.class_section_id,
            "day_of_week": s.day_of_week,
            "period_number": s.period_number,
            "start_time": s.start_time.isoformat() if s.start_time else None,
            "end_time": s.end_time.isoformat() if s.end_time else None,
            "class_subject_id": s.class_subject_id,
            "teacher_id": s.teacher_id,
        }
        for s in rows
    ]


@router.put("/timetable/slots/{slot_id}", dependencies=[Depends(require_permission("timetable:write"))])
async def update_timetable_slot(slot_id: int, payload: TimetableSlotCreate, db: AsyncSession = Depends(get_async_db)):
    slot = await db.get(TimetableSlot, slot_id)
    if not slot:
        raise HTTPException(404, "Slot not found")
    for k, v in payload.model_dump(exclude_unset=True).items():
        if v is not None:
            setattr(slot, k, v)
    await db.commit()
    await db.refresh(slot)
    return slot


# =============================================================================
# HR: Departments & Leave
# =============================================================================
@router.post("/rstaff/departments", status_code=201, dependencies=[Depends(require_permission("teacher:write"))])
async def create_department(payload: dict, db: AsyncSession = Depends(get_async_db)):
    name = payload.get("department_name")
    if not name:
        raise HTTPException(400, "department_name is required")
    dept = StaffDepartment(department_name=name, description=payload.get("description"))
    db.add(dept)
    await db.commit()
    await db.refresh(dept)
    return dept


@router.get("/rstaff/departments", dependencies=[Depends(require_permission("teacher:read"))])
async def list_departments(db: AsyncSession = Depends(get_async_db)):
    return (await db.execute(select(StaffDepartment).order_by(StaffDepartment.department_name))).scalars().all()


@router.post("/rstaff/leaves", status_code=201, dependencies=[Depends(require_permission("teacher:write"))])
async def apply_leave(payload: LeaveCreate, db: AsyncSession = Depends(get_async_db)):
    if not await db.get(Teacher, payload.teacher_id):
        raise HTTPException(404, "Teacher not found")
    if payload.end_date < payload.start_date:
        raise HTTPException(400, "end_date must be on or after start_date")
    leave = StaffLeave(**payload.model_dump())
    db.add(leave)
    await db.commit()
    await db.refresh(leave)
    return leave


@router.get("/rstaff/leaves", dependencies=[Depends(require_permission("teacher:read"))])
async def list_leaves(db: AsyncSession = Depends(get_async_db)):
    return (await db.execute(select(StaffLeave).order_by(StaffLeave.start_date.desc()))).scalars().all()


@router.patch("/rstaff/leaves/{leave_id}/review", dependencies=[Depends(require_permission("teacher:write"))])
async def review_leave(leave_id: int, payload: LeaveReview, db: AsyncSession = Depends(get_async_db)):
    leave = await db.get(StaffLeave, leave_id)
    if not leave:
        raise HTTPException(404, "Leave not found")
    leave.status = payload.status
    await db.commit()
    await db.refresh(leave)
    return leave


# ---------------------------------------------------------------------------
def _parse_time(value: str):
    from datetime import time as _t
    try:
        h, m = value.split(":")
        return _t(hour=int(h), minute=int(m))
    except Exception:
        raise HTTPException(400, f"Invalid time value: {value!r}")
