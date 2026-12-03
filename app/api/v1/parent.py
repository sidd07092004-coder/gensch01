"""Parent Portal — read-only dashboard for guardians.

A parent is an authenticated User holding the PARENT role, linked to one or
more students via `student_parent_links`.  Endpoints let a parent view each of
their children's profile, attendance, report card, fee statement, timetable,
transport allocation, and role-targeted notices.  All endpoints are read-only
and strictly scoped to the parent's own children.
"""
from datetime import date
from typing import List, Optional
from uuid import UUID
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, or_
from sqlalchemy.orm import selectinload

from config.database import get_async_db
from app.api.dependencies import require_parent
from app.models.user import User, Student
from app.models.enrolment import StudentAcademicEnrollment, StudentParentLink
from app.models.academic import ClassSection, Class, Section, AcademicSession, Subject, ClassSubject
from app.models.attendance import StudentAttendanceLog
from app.models.grade import AcademicGrade, ExamSchedule, ExamTerm
from app.models.accounting import StudentMonthlyFeeStatus, FeeStatusEnum
from app.models.notification import SystemNotice, NoticeTargetEnum
from app.models.operations import TimetableSlot, StudentTransportAllocation, BusRoute, BusStop

router = APIRouter(prefix="/parent/portal", tags=["Parent Portal Engine"])


async def _get_children(db: AsyncSession, user: User) -> List[Student]:
    """Return the Student profiles linked to this parent."""
    links = (
        await db.execute(
            select(StudentParentLink).where(StudentParentLink.parent_user_id == str(user.id))
        )
    ).scalars().all()
    if not links:
        return []
    ids = [link.student_id for link in links]
    students = (
        await db.execute(select(Student).where(Student.id.in_(ids)))
    ).scalars().all()
    return list(students)


async def _own_student(db: AsyncSession, user: User, student_id: str) -> Student:
    """Resolve a child, enforcing that it belongs to this parent."""
    link = (
        await db.execute(
            select(StudentParentLink).where(
                StudentParentLink.parent_user_id == str(user.id),
                StudentParentLink.student_id == student_id,
            )
        )
    ).scalar_one_or_none()
    if not link:
        raise HTTPException(status_code=403, detail="Not authorized to view this child")
    student = await db.get(Student, student_id)
    if not student:
        raise HTTPException(status_code=404, detail="Student not found")
    return student

@router.get("/child/{student_id}/sessions", response_model=List[dict])
async def child_sessions(
    student_id: UUID,
    db: AsyncSession = Depends(get_async_db),
    user: User = Depends(require_parent),
):
    student_id = str(student_id)
    s = await _own_student(db, user, student_id)
    rows = (
        await db.execute(
            select(StudentAcademicEnrollment, ClassSection, Class, Section, AcademicSession)
            .join(ClassSection, ClassSection.id == StudentAcademicEnrollment.class_section_id)
            .join(Class, Class.id == ClassSection.class_id)
            .join(Section, Section.id == ClassSection.section_id)
            .join(AcademicSession, AcademicSession.id == ClassSection.academic_session_id)
            .where(StudentAcademicEnrollment.student_id == str(s.id))
            .order_by(AcademicSession.start_date.desc(), StudentAcademicEnrollment.id.desc())
        )
    ).all()
    return [
        {
            "academic_session_id": sess.id,
            "session_name": sess.session_name,
            "is_current": sess.is_current,
            "enrollment_id": enroll.id,
            "class_section_id": cs.id,
            "class_name": cls.class_name,
            "section_name": sec.section_name,
            "roll_number": enroll.roll_number,
            "enrollment_status": enroll.enrollment_status,
        }
        for enroll, cs, cls, sec, sess in rows
    ]

async def _latest_enrollment(
    db: AsyncSession,
    student: Student,
    academic_session_id: Optional[int] = None,
) -> StudentAcademicEnrollment | None:
    query = select(StudentAcademicEnrollment).where(
        StudentAcademicEnrollment.student_id == str(student.id)
    )
    if academic_session_id is not None:
        query = query.join(
            ClassSection, ClassSection.id == StudentAcademicEnrollment.class_section_id
        ).where(ClassSection.academic_session_id == academic_session_id)
    return (
        await db.execute(query.order_by(StudentAcademicEnrollment.id.desc()))
    ).scalars().first()


@router.get("/my-children", response_model=List[dict])
async def my_children(
    academic_session_id: Optional[int] = None,
    db: AsyncSession = Depends(get_async_db),
    user: User = Depends(require_parent),
):
    children = await _get_children(db, user)
    result = []
    for s in children:
        enroll = await _latest_enrollment(db, s, academic_session_id=academic_session_id)
        cs = await db.get(ClassSection, enroll.class_section_id) if enroll else None
        class_row = await db.get(Class, cs.class_id) if cs else None
        section_row = await db.get(Section, cs.section_id) if cs else None
        session_row = await db.get(AcademicSession, cs.academic_session_id) if cs else None
        result.append({
            "student_id": str(s.id),
            "admission_number": s.admission_number,
            "first_name": s.first_name,
            "last_name": s.last_name,
            "date_of_birth": s.date_of_birth,
            "gender": s.gender,
            "roll_number": enroll.roll_number if enroll else None,
            "class_name": class_row.class_name if class_row else None,
            "section_name": section_row.section_name if section_row else None,
            "academic_session_id": session_row.id if session_row else None,
            "session": session_row.session_name if session_row else None,
            "enrollment_status": enroll.enrollment_status if enroll else None,
        })
    return result


@router.get("/child/{student_id}/profile")
async def child_profile(
    student_id: UUID,
    db: AsyncSession = Depends(get_async_db),
    user: User = Depends(require_parent),
):
    student_id = str(student_id)
    s = await _own_student(db, user, student_id)
    return {
        "student_id": str(s.id),
        "admission_number": s.admission_number,
        "first_name": s.first_name,
        "last_name": s.last_name,
        "date_of_birth": s.date_of_birth,
        "gender": s.gender,
        "father_name": s.father_name,
        "mother_name": s.mother_name,
        "guardian_phone": s.guardian_phone,
        "address": s.address,
        "admission_date": s.admission_date,
        "profile_photo_url": s.profile_photo_url,
        "id_document_url": s.id_document_url,
        "birth_certificate_url": s.birth_certificate_url,
    }


@router.get("/child/{student_id}/attendance", response_model=dict)
async def child_attendance(
    student_id: UUID,
    academic_session_id: Optional[int] = None,
    db: AsyncSession = Depends(get_async_db),
    user: User = Depends(require_parent),
):
    student_id = str(student_id)
    s = await _own_student(db, user, student_id)
    enroll = await _latest_enrollment(db, s, academic_session_id=academic_session_id)
    if not enroll:
        return {"enrollment_id": None, "total_days": 0, "percentage": 0.0, "breakdown": {}}
    logs = (
        await db.execute(
            select(StudentAttendanceLog)
            .where(StudentAttendanceLog.enrollment_id == enroll.id)
        )
    ).scalars().all()
    counts = {"PRESENT": 0, "ABSENT": 0, "LATE": 0, "EXCUSED": 0}
    for log in logs:
        key = (log.status or "").upper()
        if key in counts:
            counts[key] += 1
    working = counts["PRESENT"] + counts["ABSENT"] + counts["LATE"] + counts["EXCUSED"]
    effective = counts["PRESENT"] + counts["LATE"]
    percentage = round((effective / working) * 100.0, 2) if working else 0.0
    return {
        "enrollment_id": enroll.id,
        "total_days": working,
        "percentage": percentage,
        "breakdown": counts,
    }

@router.get("/child/{student_id}/attendance/history", response_model=dict)
async def child_attendance_history(
    student_id: UUID,
    academic_session_id: Optional[int] = None,
    start_date: Optional[date] = None,
    end_date: Optional[date] = None,
    db: AsyncSession = Depends(get_async_db),
    user: User = Depends(require_parent),
):
    student_id = str(student_id)
    s = await _own_student(db, user, student_id)
    enroll = await _latest_enrollment(db, s, academic_session_id=academic_session_id)
    if not enroll:
        return {"enrollment_id": None, "total_records": 0, "records": []}

    query = select(StudentAttendanceLog).where(
        StudentAttendanceLog.enrollment_id == enroll.id
    )
    if start_date is not None:
        query = query.where(StudentAttendanceLog.attendance_date >= start_date)
    if end_date is not None:
        query = query.where(StudentAttendanceLog.attendance_date <= end_date)

    logs = (
        await db.execute(query.order_by(StudentAttendanceLog.attendance_date.desc()))
    ).scalars().all()

    return {
        "enrollment_id": enroll.id,
        "student_id": str(s.id),
        "total_records": len(logs),
        "records": [
            {
                "id": log.id,
                "attendance_date": log.attendance_date,
                "status": log.status,
                "remarks": log.remarks,
            }
            for log in logs
        ],
    }

@router.get("/child/{student_id}/report-card", response_model=dict)
async def child_report_card(
    student_id: UUID,
    academic_session_id: Optional[int] = None,
    db: AsyncSession = Depends(get_async_db),
    user: User = Depends(require_parent),
):
    student_id = str(student_id)
    s = await _own_student(db, user, student_id)
    enroll = await _latest_enrollment(db, s, academic_session_id=academic_session_id)
    if not enroll:
        raise HTTPException(status_code=404, detail="No enrollment found for the selected session")
    rows = (
        await db.execute(
            select(AcademicGrade, ExamSchedule, ClassSubject, Subject)
            .join(ExamSchedule, ExamSchedule.id == AcademicGrade.exam_schedule_id)
            .join(ClassSubject, ClassSubject.id == ExamSchedule.class_subject_id)
            .join(Subject, Subject.id == ClassSubject.subject_id)
            .where(AcademicGrade.enrollment_id == enroll.id)
        )
    ).all()
    term_map = {}
    total_obtained = 0.0
    total_max = 0.0
    for grade, schedule, csub, subject in rows:
        term = await db.get(ExamTerm, schedule.exam_term_id)
        term_key = term.term_name if term else f"Term {schedule.exam_term_id}"
        max_marks = float(schedule.max_marks)
        marks = float(grade.marks_obtained) if grade.marks_obtained is not None else None
        pct = (marks / max_marks) * 100.0 if marks is not None and max_marks else None
        term_map.setdefault(term_key, []).append({
            "subject_name": subject.subject_name,
            "max_marks": max_marks,
            "pass_marks": float(schedule.pass_marks),
            "marks_obtained": marks,
            "percentage": round(pct, 2) if pct is not None else None,
            "grade_letter": grade.grade_letter,
            "status": ("Passed" if pct is not None and pct >= 33 else "Failed") if pct is not None else "Not Evaluated",
            "remarks": grade.remarks,
        })
        if marks is not None:
            total_obtained += marks
            total_max += max_marks
    overall = (total_obtained / total_max) * 100.0 if total_max else None
    cs = await db.get(ClassSection, enroll.class_section_id)
    class_row = await db.get(Class, cs.class_id) if cs else None
    section_row = await db.get(Section, cs.section_id) if cs else None
    full_name = f"{s.first_name} {s.last_name}".strip() if s.last_name else s.first_name
    return {
        "student_id": str(s.id),
        "student_name": full_name,
        "enrollment_id": enroll.id,
        "class_name": class_row.class_name if class_row else None,
        "section_name": section_row.section_name if section_row else None,
        "roll_number": enroll.roll_number,
        "term_reports": [{"term_name": k, "subjects": v} for k, v in term_map.items()],
        "overall_percentage": round(overall, 2) if overall is not None else None,
    }


@router.get("/child/{student_id}/fees", response_model=List[dict])
async def child_fees(
    student_id: UUID,
    academic_session_id: Optional[int] = None,
    db: AsyncSession = Depends(get_async_db),
    user: User = Depends(require_parent),
):
    student_id = str(student_id)
    s = await _own_student(db, user, student_id)
    enroll_q = select(StudentAcademicEnrollment.id).where(
        StudentAcademicEnrollment.student_id == str(s.id)
    )
    if academic_session_id is not None:
        enroll_q = enroll_q.join(
            ClassSection, ClassSection.id == StudentAcademicEnrollment.class_section_id
        ).where(ClassSection.academic_session_id == academic_session_id)

    enrollments = (await db.execute(enroll_q)).scalars().all()
    if not enrollments:
        return []
    fees = (
        await db.execute(
            select(StudentMonthlyFeeStatus)
            .where(StudentMonthlyFeeStatus.enrollment_id.in_(enrollments))
            .order_by(StudentMonthlyFeeStatus.month_year.desc())
        )
    ).scalars().all()
    return [
        {
            "id": f.id,
            "enrollment_id": f.enrollment_id,
            "month_year": f.month_year,
            "total_due": float(f.total_due),
            "total_paid": float(f.total_paid or 0),
            "outstanding": round(float(f.total_due) - float(f.total_paid or 0), 2),
            "status": f.status,
        }
        for f in fees
    ]


@router.get("/child/{student_id}/timetable", response_model=List[dict])
async def child_timetable(
    student_id: UUID,
    academic_session_id: Optional[int] = None,
    db: AsyncSession = Depends(get_async_db),
    user: User = Depends(require_parent),
):
    student_id = str(student_id)
    s = await _own_student(db, user, student_id)
    enroll = await _latest_enrollment(db, s, academic_session_id=academic_session_id)
    if not enroll:
        return []
    slots = (
        await db.execute(
            select(TimetableSlot)
            .where(TimetableSlot.class_section_id == enroll.class_section_id)
            .order_by(TimetableSlot.day_of_week, TimetableSlot.period_number)
        )
    ).scalars().all()
    day_names = {1: "Monday", 2: "Tuesday", 3: "Wednesday", 4: "Thursday", 5: "Friday", 6: "Saturday"}
    result = []
    for slot in slots:
        subject_name = None
        if slot.class_subject_id:
            csub = await db.get(ClassSubject, slot.class_subject_id)
            if csub:
                subj = await db.get(Subject, csub.subject_id)
                subject_name = subj.subject_name if subj else None
        result.append({
            "day": day_names.get(slot.day_of_week, str(slot.day_of_week)),
            "period": slot.period_number,
            "start_time": str(slot.start_time) if slot.start_time else None,
            "end_time": str(slot.end_time) if slot.end_time else None,
            "subject": subject_name,
        })
    return result


@router.get("/child/{student_id}/transport", response_model=dict)
async def child_transport(
    student_id: UUID,
    academic_session_id: Optional[int] = None,
    db: AsyncSession = Depends(get_async_db),
    user: User = Depends(require_parent),
):
    student_id = str(student_id)
    s = await _own_student(db, user, student_id)
    query = select(StudentTransportAllocation).where(
        StudentTransportAllocation.student_id == str(s.id),
        StudentTransportAllocation.is_active.is_(True),
    )
    if academic_session_id is not None:
        query = query.where(StudentTransportAllocation.academic_session_id == academic_session_id)

    alloc = (
        await db.execute(query.order_by(StudentTransportAllocation.id.desc()))
    ).scalars().first()
    if not alloc:
        return {"allocated": False}
    stop = await db.get(BusStop, alloc.stop_id) if alloc.stop_id else None
    route = await db.get(BusRoute, alloc.route_id) if alloc.route_id else None
    return {
        "allocated": True,
        "academic_session_id": alloc.academic_session_id,
        "route_name": route.route_name if route else None,
        "vehicle_number": route.vehicle_number if route else None,
        "driver_name": route.driver_name if route else None,
        "stop_name": stop.stop_name if stop else None,
        "monthly_fee": float(route.monthly_fee) if route else None,
    }


@router.get("/child/{student_id}/notices", response_model=List[dict])
async def child_notices(
    student_id: UUID,
    db: AsyncSession = Depends(get_async_db),
    user: User = Depends(require_parent),
):
    student_id = str(student_id)
    # A parent sees non-expired notices targeted at PARENT and universal (ALL) roles.
    await _own_student(db, user, student_id)
    today = date.today()
    notices = (
        await db.execute(
            select(SystemNotice)
            .where(
                SystemNotice.target_role.in_([NoticeTargetEnum.PARENT.value, NoticeTargetEnum.STUDENT.value, NoticeTargetEnum.ALL.value]),
                or_(
                    SystemNotice.deactivation_date.is_(None),
                    SystemNotice.deactivation_date >= today,
                ),
            )
            .order_by(SystemNotice.published_at.desc())
        )
    ).scalars().all()
    return [
        {
            "id": n.id,
            "title": n.title,
            "content": n.content,
            "target_role": n.target_role,
            "published_at": n.published_at,
            "deactivation_date": n.deactivation_date,
        }
        for n in notices
    ]