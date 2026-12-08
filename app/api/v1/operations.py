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
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import selectinload
from pydantic import BaseModel, Field, StringConstraints, field_validator

NonBlankStr = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]

from config.database import get_async_db
from app.api.dependencies import get_current_user, require_any_staff, require_permission
from app.models.user import Student, Teacher, StaffTypeEnum, TeacherStatusEnum, User
from app.models.academic import AcademicSession, ClassSection
from app.models.enrolment import StudentAcademicEnrollment
from app.models.attendance import StudentAttendanceLog
from app.models.accounting import StudentMonthlyFeeStatus, FeeStatusEnum
from app.schemas.attendance import StaffLeaveAdminResponse
from app.services.staff_hr import (
    VALID_LEAVE_STATUSES,
    cancel_admin_leave,
    create_leave_request,
    review_employee_leave,
    serialize_admin_leave,
)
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


class BusRouteOut(BaseModel):
    id: int
    route_name: str
    vehicle_number: Optional[str] = None
    driver_name: Optional[str] = None
    driver_phone: Optional[str] = None
    monthly_fee: float = 0.0

    model_config = {"from_attributes": True}


class BusStopCreate(BaseModel):
    route_id: int
    stop_name: NonBlankStr = Field(..., max_length=100)
    sequence: int = 1


class BusStopUpdate(BaseModel):
    route_id: Optional[int] = None
    stop_name: Optional[NonBlankStr] = Field(None, max_length=100)
    sequence: Optional[int] = None


class BusStopOut(BaseModel):
    id: int
    route_id: int
    stop_name: str
    sequence: int

    model_config = {"from_attributes": True}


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


class LibraryBookUpdate(BaseModel):
    title: Optional[NonBlankStr] = Field(None, max_length=200)
    author: Optional[str] = None
    isbn: Optional[str] = None
    publisher: Optional[str] = None
    edition: Optional[str] = None


class LibraryBookOut(BaseModel):
    id: int
    title: str
    author: Optional[str] = None
    isbn: Optional[str] = None
    publisher: Optional[str] = None
    edition: Optional[str] = None

    model_config = {"from_attributes": True}


class LibraryBookCopyUpdate(BaseModel):
    status: str = Field(..., pattern="^(AVAILABLE|MAINTENANCE|LOST)$")


class LibraryBookCopyOut(BaseModel):
    id: int
    book_id: int
    accession_number: str
    status: str

    model_config = {"from_attributes": True}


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
    status: str = Field(..., min_length=1, max_length=20)
    is_paid: Optional[bool] = None


class DepartmentUpdate(BaseModel):
    department_name: Optional[NonBlankStr] = Field(None, max_length=100)
    description: Optional[str] = None


class DepartmentOut(BaseModel):
    id: int
    department_name: str
    description: Optional[str] = None

    model_config = {"from_attributes": True}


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
    dup = (await db.execute(select(BusRoute).where(BusRoute.route_name == payload.route_name))).scalar_one_or_none()
    if dup:
        raise HTTPException(status_code=400, detail="Route name already exists")
    route = BusRoute(**payload.model_dump())
    db.add(route)
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(status_code=400, detail="Route name already exists")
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
    data = payload.model_dump(exclude_unset=True)
    if data.get("route_name"):
        dup = (await db.execute(select(BusRoute).where(
            BusRoute.route_name == data["route_name"], BusRoute.id != route_id
        ))).scalar_one_or_none()
        if dup:
            raise HTTPException(400, "Route name already exists")
    for k, v in data.items():
        setattr(route, k, v)
    await db.commit()
    await db.refresh(route)
    return route


@router.delete("/transport/routes/{route_id}", status_code=200, dependencies=[Depends(require_permission("transport:write"))])
async def delete_bus_route(route_id: int, db: AsyncSession = Depends(get_async_db)):
    route = await db.get(BusRoute, route_id)
    if not route:
        raise HTTPException(404, "Route not found")
    has_stops = (await db.execute(
        select(BusStop.id).where(BusStop.route_id == route_id).limit(1)
    )).scalar_one_or_none()
    if has_stops:
        raise HTTPException(400, "Route has stops; delete the stops first")
    allocated = (await db.execute(
        select(StudentTransportAllocation.id).where(StudentTransportAllocation.route_id == route_id).limit(1)
    )).scalar_one_or_none()
    if allocated:
        raise HTTPException(400, "Route has student allocations; deactivate the allocations first")
    await db.delete(route)
    await db.commit()
    return {"status": "success", "message": "Route deleted"}


@router.post("/transport/stops", status_code=201, dependencies=[Depends(require_permission("transport:write"))])
async def add_bus_stop(payload: BusStopCreate, db: AsyncSession = Depends(get_async_db)):
    if not await db.get(BusRoute, payload.route_id):
        raise HTTPException(404, "Route not found")
    dup = (await db.execute(select(BusStop).where(
        BusStop.route_id == payload.route_id, BusStop.stop_name == payload.stop_name
    ))).scalar_one_or_none()
    if dup:
        raise HTTPException(status_code=400, detail="Stop already exists on this route")
    stop = BusStop(**payload.model_dump())
    db.add(stop)
    await db.commit()
    await db.refresh(stop)
    return stop


@router.get("/transport/stops", response_model=List[BusStopOut], dependencies=[Depends(require_permission("transport:read"))])
async def list_bus_stops(
    route_id: Optional[int] = None,
    db: AsyncSession = Depends(get_async_db),
):
    query = select(BusStop)
    if route_id:
        query = query.where(BusStop.route_id == route_id)
    return (await db.execute(query.order_by(BusStop.route_id, BusStop.sequence))).scalars().all()


@router.put("/transport/stops/{stop_id}", response_model=BusStopOut, dependencies=[Depends(require_permission("transport:write"))])
async def update_bus_stop(stop_id: int, payload: BusStopUpdate, db: AsyncSession = Depends(get_async_db)):
    stop = await db.get(BusStop, stop_id)
    if not stop:
        raise HTTPException(404, "Stop not found")
    data = payload.model_dump(exclude_unset=True)
    if data.get("route_id") is not None and not await db.get(BusRoute, data["route_id"]):
        raise HTTPException(404, "Route not found")
    target_route_id = data.get("route_id", stop.route_id)
    target_name = data.get("stop_name", stop.stop_name)
    dup = (await db.execute(select(BusStop).where(
        BusStop.route_id == target_route_id,
        BusStop.stop_name == target_name,
        BusStop.id != stop_id,
    ))).scalar_one_or_none()
    if dup:
        raise HTTPException(400, "Stop already exists on this route")
    for k, v in data.items():
        if v is not None:
            setattr(stop, k, v)
    await db.commit()
    await db.refresh(stop)
    return stop


@router.delete("/transport/stops/{stop_id}", status_code=200, dependencies=[Depends(require_permission("transport:write"))])
async def delete_bus_stop(stop_id: int, db: AsyncSession = Depends(get_async_db)):
    stop = await db.get(BusStop, stop_id)
    if not stop:
        raise HTTPException(404, "Stop not found")
    # student_transport_allocations.stop_id is ON DELETE SET NULL, so removing
    # a stop only detaches it from allocations — allocation history is kept.
    await db.delete(stop)
    await db.commit()
    return {"status": "success", "message": "Stop deleted"}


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
    dup = (await db.execute(select(StudentTransportAllocation).where(
        StudentTransportAllocation.student_id == str(payload.student_id),
        StudentTransportAllocation.academic_session_id == payload.academic_session_id,
    ))).scalar_one_or_none()
    if dup:
        raise HTTPException(status_code=400, detail="Transport allocation already exists for this student and academic session")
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

@router.patch(
    "/transport/allocations/{allocation_id}/deallocate",
    status_code=200,
    dependencies=[Depends(require_permission("transport:write"))],
)
async def deallocate_transport(allocation_id: int, db: AsyncSession = Depends(get_async_db)):
    alloc = await db.get(StudentTransportAllocation, allocation_id)
    if not alloc:
        raise HTTPException(status_code=404, detail="Transport allocation not found")
    if not alloc.is_active:
        return {"status": "success", "message": "Transport allocation is already inactive", "id": alloc.id}
    alloc.is_active = False
    await db.commit()
    await db.refresh(alloc)
    return {
        "status": "success",
        "message": "Student deallocated from transport route",
        "id": alloc.id,
        "student_id": str(alloc.student_id),
        "route_id": alloc.route_id,
        "academic_session_id": alloc.academic_session_id,
        "is_active": alloc.is_active,
    }


@router.delete(
    "/transport/allocations/{allocation_id}",
    status_code=200,
    dependencies=[Depends(require_permission("transport:write"))],
)
async def delete_transport_allocation(allocation_id: int, db: AsyncSession = Depends(get_async_db)):
    alloc = await db.get(StudentTransportAllocation, allocation_id)
    if not alloc:
        raise HTTPException(status_code=404, detail="Transport allocation not found")
    await db.delete(alloc)
    await db.commit()
    return {"status": "success", "message": "Transport allocation removed"}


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


@router.put("/library/books/{book_id}", response_model=LibraryBookOut, dependencies=[Depends(require_permission("library:write"))])
async def update_library_book(book_id: int, payload: LibraryBookUpdate, db: AsyncSession = Depends(get_async_db)):
    book = await db.get(LibraryBook, book_id)
    if not book:
        raise HTTPException(404, "Book not found")
    data = payload.model_dump(exclude_unset=True)
    if data.get("isbn") is not None:
        dup = (await db.execute(select(LibraryBook).where(LibraryBook.isbn == data["isbn"], LibraryBook.id != book_id))).scalar_one_or_none()
        if dup:
            raise HTTPException(400, "A book with this ISBN already exists")
    for k, v in data.items():
        if v is not None:
            setattr(book, k, v)
    await db.commit()
    await db.refresh(book)
    return book


@router.delete("/library/books/{book_id}", status_code=200, dependencies=[Depends(require_permission("library:write"))])
async def delete_library_book(book_id: int, db: AsyncSession = Depends(get_async_db)):
    book = await db.get(LibraryBook, book_id)
    if not book:
        raise HTTPException(404, "Book not found")
    issued = (await db.execute(
        select(LibraryBookCopy.id).where(LibraryBookCopy.book_id == book_id, LibraryBookCopy.status == "ISSUED").limit(1)
    )).scalar_one_or_none()
    if issued:
        raise HTTPException(400, "Book has an issued copy; wait for the return before deleting")
    await db.delete(book)
    await db.commit()
    return {"status": "success", "message": "Book deleted"}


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


@router.put("/library/copies/{copy_id}", response_model=LibraryBookCopyOut, dependencies=[Depends(require_permission("library:write"))])
async def update_library_copy(copy_id: int, payload: LibraryBookCopyUpdate, db: AsyncSession = Depends(get_async_db)):
    copy = await db.get(LibraryBookCopy, copy_id)
    if not copy:
        raise HTTPException(404, "Copy not found")
    if payload.status == "ISSUED":
        raise HTTPException(400, "Use the issue endpoint to mark a copy ISSUED; this endpoint only sets AVAILABLE/MAINTENANCE/LOST")
    copy.status = payload.status
    await db.commit()
    await db.refresh(copy)
    return copy


@router.delete("/library/copies/{copy_id}", status_code=200, dependencies=[Depends(require_permission("library:write"))])
async def delete_library_copy(copy_id: int, db: AsyncSession = Depends(get_async_db)):
    copy = await db.get(LibraryBookCopy, copy_id)
    if not copy:
        raise HTTPException(404, "Copy not found")
    if copy.status == "ISSUED":
        raise HTTPException(400, "Copy is currently issued; wait for the return before deleting")
    has_issues = (await db.execute(select(LibraryIssue.id).where(LibraryIssue.book_copy_id == copy_id).limit(1))).scalar_one_or_none()
    if has_issues:
        raise HTTPException(400, "Copy has issue history; deleting it would destroy the lending record")
    await db.delete(copy)
    await db.commit()
    return {"status": "success", "message": "Copy deleted"}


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
async def _validate_teaching_slot_teacher(db: AsyncSession, teacher_id: str) -> None:
    teacher = await db.get(Teacher, teacher_id)
    if not teacher:
        raise HTTPException(400, "teacher_id does not exist")
    if teacher.status == TeacherStatusEnum.LEFT:
        raise HTTPException(400, "Cannot assign a teacher with status LEFT to timetable slots")
    if teacher.staff_type != StaffTypeEnum.TEACHING.value:
        raise HTTPException(400, "Only TEACHING employees can be assigned to timetable slots")


@router.post("/timetable/slots", status_code=201, dependencies=[Depends(require_permission("timetable:write"))])
async def create_timetable_slot(payload: TimetableSlotCreate, db: AsyncSession = Depends(get_async_db)):
    if not await db.get(ClassSection, payload.class_section_id):
        raise HTTPException(404, "Class section not found")
    if payload.class_subject_id is not None:
        from app.models.academic import ClassSubject
        if not await db.get(ClassSubject, payload.class_subject_id):
            raise HTTPException(400, "class_subject_id does not exist")
    if payload.teacher_id is not None:
        await _validate_teaching_slot_teacher(db, payload.teacher_id)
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
    if payload.teacher_id is not None:
        await _validate_teaching_slot_teacher(db, payload.teacher_id)
    data = payload.model_dump(exclude_unset=True)
    if data.get("start_time"):
        data["start_time"] = _parse_time(data["start_time"])
    if data.get("end_time"):
        data["end_time"] = _parse_time(data["end_time"])
    target_cs = data.get("class_section_id", slot.class_section_id)
    target_day = data.get("day_of_week", slot.day_of_week)
    target_period = data.get("period_number", slot.period_number)
    if target_cs is not None and target_day is not None and target_period is not None:
        dup = (await db.execute(select(TimetableSlot).where(
            TimetableSlot.class_section_id == target_cs,
            TimetableSlot.day_of_week == target_day,
            TimetableSlot.period_number == target_period,
            TimetableSlot.id != slot_id,
        ))).scalar_one_or_none()
        if dup:
            raise HTTPException(400, "A slot already exists for this class section / day / period")
    for k, v in data.items():
        if v is not None:
            setattr(slot, k, v)
    await db.commit()
    await db.refresh(slot)
    return slot


@router.delete("/timetable/slots/{slot_id}", status_code=200, dependencies=[Depends(require_permission("timetable:write"))])
async def delete_timetable_slot(slot_id: int, db: AsyncSession = Depends(get_async_db)):
    slot = await db.get(TimetableSlot, slot_id)
    if not slot:
        raise HTTPException(404, "Slot not found")
    await db.delete(slot)
    await db.commit()
    return {"status": "success", "message": "Timetable slot deleted"}


# =============================================================================
# HR: Departments & Leave
# =============================================================================
# NOTE: these HR endpoints intentionally use the "/rstaff/..." prefix even
# though every other route in this router lives under /admin. The prefix is a
# frontend contract — do NOT mass-rename it (that would break the deployed
# client). Known inconsistency; left in place deliberately.
@router.post("/rstaff/departments", status_code=201, dependencies=[Depends(require_permission("teacher:write"))])
async def create_department(payload: dict, db: AsyncSession = Depends(get_async_db)):
    name = payload.get("department_name")
    if not name:
        raise HTTPException(400, "department_name is required")
    dup = (await db.execute(select(StaffDepartment).where(StaffDepartment.department_name == name))).scalar_one_or_none()
    if dup:
        raise HTTPException(400, "Department name already exists")
    dept = StaffDepartment(department_name=name, description=payload.get("description"))
    db.add(dept)
    await db.commit()
    await db.refresh(dept)
    return dept


@router.get("/rstaff/departments", dependencies=[Depends(require_permission("teacher:read"))])
async def list_departments(db: AsyncSession = Depends(get_async_db)):
    return (await db.execute(select(StaffDepartment).order_by(StaffDepartment.department_name))).scalars().all()


@router.put("/rstaff/departments/{dept_id}", response_model=DepartmentOut, dependencies=[Depends(require_permission("teacher:write"))])
async def update_department(dept_id: int, payload: DepartmentUpdate, db: AsyncSession = Depends(get_async_db)):
    dept = await db.get(StaffDepartment, dept_id)
    if not dept:
        raise HTTPException(404, "Department not found")
    data = payload.model_dump(exclude_unset=True)
    if data.get("department_name") is not None:
        dup = (await db.execute(select(StaffDepartment).where(
            StaffDepartment.department_name == data["department_name"], StaffDepartment.id != dept_id
        ))).scalar_one_or_none()
        if dup:
            raise HTTPException(400, "Department name already exists")
        dept.department_name = data["department_name"]
    if "description" in data:
        dept.description = data["description"]
    await db.commit()
    await db.refresh(dept)
    return dept


@router.delete("/rstaff/depart ments/{dept_id}", status_code=200, dependencies=[Depends(require_permission("teacher:write"))])
async def delete_department(dept_id: int, db: AsyncSession = Depends(get_async_db)):
    dept = await db.get(StaffDepartment, dept_id)
    if not dept:
        raise HTTPException(404, "Department not found")
    await db.delete(dept)
    await db.commit()
    return {"status": "success", "message": "Department deleted"}


@router.post(
    "/rstaff/leaves",
    response_model=StaffLeaveAdminResponse,
    status_code=201,
    dependencies=[Depends(require_permission("staff_leave:write"))],
)
async def apply_leave(payload: LeaveCreate, db: AsyncSession = Depends(get_async_db)):
    teacher = await db.get(Teacher, payload.teacher_id)
    if not teacher:
        raise HTTPException(404, "Employee not found")
    leave = await create_leave_request(
        db,
        teacher=teacher,
        leave_type=payload.leave_type,
        start_date=payload.start_date,
        end_date=payload.end_date,
        reason=payload.reason,
        initial_status=payload.status,
    )
    return serialize_admin_leave(leave, teacher)


@router.get(
    "/rstaff/leaves",
    response_model=List[StaffLeaveAdminResponse],
    dependencies=[Depends(require_permission("staff_leave:read"))],
)
async def list_leaves(
    staff_type: Optional[StaffTypeEnum] = None,
    designation: Optional[str] = None,
    employee_id: Optional[_UUID] = None,
    teacher_id: Optional[_UUID] = None,
    status: Optional[str] = None,
    start_date: Optional[date] = None,
    end_date: Optional[date] = None,
    db: AsyncSession = Depends(get_async_db),
):
    if employee_id and teacher_id and str(employee_id) != str(teacher_id):
        raise HTTPException(400, "employee_id and teacher_id must match when both are provided")
    if start_date and end_date and end_date < start_date:
        raise HTTPException(400, "end_date cannot be before start_date")

    query = select(StaffLeave, Teacher).join(Teacher, Teacher.id == StaffLeave.teacher_id)
    target_emp_id = employee_id or teacher_id
    if target_emp_id:
        query = query.where(StaffLeave.teacher_id == str(target_emp_id))
    if staff_type is not None:
        query = query.where(Teacher.staff_type == staff_type.value)
    if designation and designation.strip():
        query = query.where(Teacher.designation.ilike(f"%{designation.strip()}%"))
    if status:
        norm_status = status.strip().upper()
        if norm_status not in VALID_LEAVE_STATUSES:
            raise HTTPException(
                400,
                f"Invalid leave status '{status}'. Allowed: {', '.join(sorted(VALID_LEAVE_STATUSES))}.",
            )
        query = query.where(StaffLeave.status == norm_status)
    if start_date:
        query = query.where(StaffLeave.end_date >= start_date)
    if end_date:
        query = query.where(StaffLeave.start_date <= end_date)

    rows = (
        await db.execute(query.order_by(StaffLeave.start_date.desc(), StaffLeave.id.desc()))
    ).all()
    return [serialize_admin_leave(leave, teacher) for leave, teacher in rows]


@router.patch(
    "/rstaff/leaves/{leave_id}/review",
    response_model=StaffLeaveAdminResponse,
    dependencies=[Depends(require_permission("staff_leave:approve"))],
)
async def review_leave(
    leave_id: int,
    payload: LeaveReview,
    db: AsyncSession = Depends(get_async_db),
    current_user: User = Depends(get_current_user),
):
    leave, teacher = await review_employee_leave(
        db,
        leave_id=leave_id,
        target_status=payload.status,
        reviewed_by_user_id=str(current_user.id),
        is_paid=payload.is_paid,
    )
    return serialize_admin_leave(leave, teacher)


@router.delete(
    "/rstaff/leaves/{leave_id}",
    response_model=StaffLeaveAdminResponse,
    status_code=200,
    dependencies=[Depends(require_permission("staff_leave:write"))],
)
async def delete_leave(
    leave_id: int,
    db: AsyncSession = Depends(get_async_db),
    current_user: User = Depends(get_current_user),
):
    leave, teacher = await cancel_admin_leave(
        db,
        leave_id=leave_id,
        cancelled_by_user_id=str(current_user.id),
    )
    return serialize_admin_leave(leave, teacher)


# ---------------------------------------------------------------------------
def _parse_time(value: str):
    from datetime import time as _t
    try:
        h, m = value.split(":")
        return _t(hour=int(h), minute=int(m))
    except Exception:
        raise HTTPException(400, f"Invalid time value: {value!r}")
