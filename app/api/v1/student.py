from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select
from sqlalchemy.orm import selectinload
from typing import List, Optional
from datetime import date, timedelta

from config.database import get_async_db
from app.api.dependencies import require_student
from app.models.user import User, Student
from app.models.enrolment import StudentAcademicEnrollment
from app.models.academic import ClassSection, Class, Section, AcademicSession, Subject, ClassSubject
from app.models.attendance import StudentAttendanceLog, AttendanceStateEnum
from app.models.grade import AcademicGrade, ExamSchedule, ExamTerm
from app.models.accounting import StudentMonthlyFeeStatus, FeeLedgerAdjustment, FeeStatusEnum
from app.models.grade import ExamTerm, StudentPerformanceLog

from app.schemas.attendance import AttendanceSummaryResponse
from app.schemas.grade import ReportCardResponse, TermReport, SubjectGradeDetail
from app.schemas.accounting import MonthlyFeeStatusResponse

router = APIRouter(prefix="/student/portal", tags=["Student/Parent Portal Engine"])


async def _get_student_for_user(db: AsyncSession, user: User) -> Student:
    query = select(Student).where(Student.user_id == str(user.id))
    student = (await db.execute(query)).scalar_one_or_none()
    if not student:
        # Fallback: some clients identify via admission number stored in phone? Not applicable.
        raise HTTPException(status_code=404, detail="Student profile not found for account")
    return student


@router.get("/profile", status_code=200)
async def get_my_profile(
    db: AsyncSession = Depends(get_async_db),
    user: User = Depends(require_student),
):
    student = await _get_student_for_user(db, user)
    return {
        "id": str(student.id),
        "admission_number": student.admission_number,
        "first_name": student.first_name,
        "last_name": student.last_name,
        "date_of_birth": student.date_of_birth,
        "gender": student.gender,
        "father_name": student.father_name,
        "mother_name": student.mother_name,
        "guardian_phone": student.guardian_phone,
        "address": student.address,
        "admission_date": student.admission_date,
        "email": user.email,
        "phone_number": user.phone_number,
    }


@router.get("/my-enrollments", response_model=List[dict])
async def my_enrollments(
    db: AsyncSession = Depends(get_async_db),
    user: User = Depends(require_student),
):
    student = await _get_student_for_user(db, user)
    enrollments = (
        await db.execute(
            select(StudentAcademicEnrollment)
            .where(StudentAcademicEnrollment.student_id == str(student.id))
            .options(selectinload(StudentAcademicEnrollment.class_section))
        )
    ).scalars().all()

    result = []
    for e in enrollments:
        cs = e.class_section
        class_row = await db.get(Class, cs.class_id) if cs else None
        section_row = await db.get(Section, cs.section_id) if cs else None
        session_row = await db.get(AcademicSession, cs.academic_session_id) if cs else None
        result.append({
            "enrollment_id": e.id,
            "class_section_id": cs.id,
            "class_name": class_row.class_name if class_row else None,
            "section_name": section_row.section_name if section_row else None,
            "session": session_row.session_name if session_row else None,
            "roll_number": e.roll_number,
            "enrollment_status": e.enrollment_status,
        })
    return result


@router.get("/attendance", response_model=AttendanceSummaryResponse)
async def my_attendance(
    db: AsyncSession = Depends(get_async_db),
    user: User = Depends(require_student),
):
    student = await _get_student_for_user(db, user)
    enrollment = (
        await db.execute(
            select(StudentAcademicEnrollment)
            .where(
                StudentAcademicEnrollment.student_id == str(student.id),
                StudentAcademicEnrollment.enrollment_status == "ACTIVE",
            )
            .order_by(StudentAcademicEnrollment.id.desc())
        )
    ).scalars().first()
    if not enrollment:
        raise HTTPException(status_code=404, detail="No active enrollment found")

    logs = (
        await db.execute(
            select(StudentAttendanceLog)
            .where(StudentAttendanceLog.enrollment_id == enrollment.id)
            .order_by(StudentAttendanceLog.attendance_date.desc())
        )
    ).scalars().all()

    counts = {"PRESENT": 0, "ABSENT": 0, "LATE": 0, "EXCUSED": 0}
    total_days = len(logs)
    for log in logs:
        key = (log.status or "").upper()
        if key in counts:
            counts[key] += 1

    working_days = counts["PRESENT"] + counts["ABSENT"] + counts["LATE"] + counts["EXCUSED"]
    effective_present = counts["PRESENT"] + counts["LATE"]
    percentage = round((effective_present / working_days) * 100.0, 2) if working_days else 0.0

    return AttendanceSummaryResponse(
        total_school_days_considered=working_days,
        present=counts["PRESENT"],
        absent=counts["ABSENT"],
        late=counts["LATE"],
        excused=counts["EXCUSED"],
        attendance_percentage=percentage,
    )


@router.get("/attendance/history", response_model=List[dict])
async def my_attendance_history(
    db: AsyncSession = Depends(get_async_db),
    user: User = Depends(require_student),
):
    student = await _get_student_for_user(db, user)
    enrollment = (
        await db.execute(
            select(StudentAcademicEnrollment)
            .where(StudentAcademicEnrollment.student_id == str(student.id))
            .order_by(StudentAcademicEnrollment.id.desc())
        )
    ).scalars().first()
    if not enrollment:
        return []
    logs = (
        await db.execute(
            select(StudentAttendanceLog)
            .where(StudentAttendanceLog.enrollment_id == enrollment.id)
            .order_by(StudentAttendanceLog.attendance_date.desc())
        )
    ).scalars().all()
    return [
        {
            "id": log.id,
            "attendance_date": log.attendance_date,
            "status": log.status,
            "remarks": log.remarks,
        }
        for log in logs
    ]


@router.get("/report-card", response_model=ReportCardResponse)
async def my_report_card(
    db: AsyncSession = Depends(get_async_db),
    user: User = Depends(require_student),
):
    student = await _get_student_for_user(db, user)
    enrollment = (
        await db.execute(
            select(StudentAcademicEnrollment)
            .where(StudentAcademicEnrollment.student_id == str(student.id))
            .order_by(StudentAcademicEnrollment.id.desc())
        )
    ).scalars().first()
    if not enrollment:
        raise HTTPException(status_code=404, detail="No enrollment found")

    rows = (
        await db.execute(
            select(AcademicGrade, ExamSchedule, ClassSubject, Subject)
            .join(ExamSchedule, ExamSchedule.id == AcademicGrade.exam_schedule_id)
            .join(ClassSubject, ClassSubject.id == ExamSchedule.class_subject_id)
            .join(Subject, Subject.id == ClassSubject.subject_id)
            .where(AcademicGrade.enrollment_id == enrollment.id)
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
        term_map.setdefault(term_key, []).append(
            SubjectGradeDetail(
                subject_name=subject.subject_name,
                max_marks=max_marks,
                pass_marks=float(schedule.pass_marks),
                marks_obtained=marks,
                percentage=round(pct, 2) if pct is not None else None,
                grade_letter=grade.grade_letter,
                status=("Passed" if pct is not None and pct >= 33 else "Failed") if pct is not None else "Not Evaluated",
                remarks=grade.remarks,
            )
        )
        if marks is not None:
            total_obtained += marks
            total_max += max_marks

    terms = [TermReport(term_name=k, subjects=v) for k, v in term_map.items()]
    overall = (total_obtained / total_max) * 100.0 if total_max else None
    if overall is None:
        standing = "No Assessment Recorded"
    elif overall >= 85:
        standing = "Excellent Performance"
    elif overall >= 60:
        standing = "Satisfactory Progress"
    else:
        standing = "Needs Improvement"

    cs = await db.get(ClassSection, enrollment.class_section_id)
    class_row = await db.get(Class, cs.class_id) if cs else None
    section_row = await db.get(Section, cs.section_id) if cs else None

    return ReportCardResponse(
        student_id=str(student.id),
        student_name=f"{student.first_name} {student.last_name}",
        enrollment_id=enrollment.id,
        class_name=class_row.class_name if class_row else None,
        section_name=section_row.section_name if section_row else None,
        roll_number=enrollment.roll_number,
        term_reports=terms,
        overall_percentage=round(overall, 2) if overall is not None else None,
        academic_standing=standing,
    )


@router.get("/fees/statement", response_model=List[dict])
async def my_fee_statement(
    db: AsyncSession = Depends(get_async_db),
    user: User = Depends(require_student),
):
    student = await _get_student_for_user(db, user)
    enrollments = (
        await db.execute(
            select(StudentAcademicEnrollment.id)
            .where(StudentAcademicEnrollment.student_id == str(student.id))
        )
    ).scalars().all()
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
            "id": fee.id,
            "enrollment_id": fee.enrollment_id,
            "month_year": fee.month_year,
            "total_due": float(fee.total_due),
            "total_paid": float(fee.total_paid or 0),
            "status": fee.status,
        }
        for fee in fees
    ]


@router.get("/fees/ledger", response_model=List[dict])
async def my_fee_ledger(
    db: AsyncSession = Depends(get_async_db),
    user: User = Depends(require_student),
):
    student = await _get_student_for_user(db, user)
    enrollments = (
        await db.execute(
            select(StudentAcademicEnrollment.id)
            .where(StudentAcademicEnrollment.student_id == str(student.id))
        )
    ).scalars().all()
    if not enrollments:
        return []
    adjustments = (
        await db.execute(
            select(FeeLedgerAdjustment)
            .where(FeeLedgerAdjustment.enrollment_id.in_(enrollments))
            .order_by(FeeLedgerAdjustment.applied_date.desc())
        )
    ).scalars().all()
    return [
        {
            "id": adj.id,
            "enrollment_id": adj.enrollment_id,
            "adjustment_type": adj.adjustment_type,
            "amount": float(adj.amount),
            "reason": adj.reason,
            "applied_date": adj.applied_date,
        }
        for adj in adjustments
    ]


@router.get("/my-performance-logs", response_model=List[dict])
async def my_performance_logs(
    db: AsyncSession = Depends(get_async_db),
    user: User = Depends(require_student),
):
    student = await _get_student_for_user(db, user)
    enrollments = (
        await db.execute(
            select(StudentAcademicEnrollment.id)
            .where(StudentAcademicEnrollment.student_id == str(student.id))
        )
    ).scalars().all()
    if not enrollments:
        return []
    logs = (
        await db.execute(
            select(StudentPerformanceLog)
            .where(StudentPerformanceLog.enrollment_id.in_(enrollments))
            .order_by(StudentPerformanceLog.evaluation_date.desc())
        )
    ).scalars().all()
    return [
        {
            "id": log.id,
            "enrollment_id": log.enrollment_id,
            "behavior_score": log.behavior_score,
            "academic_progress_notes": log.academic_progress_notes,
            "evaluation_date": log.evaluation_date,
        }
        for log in logs
    ]
