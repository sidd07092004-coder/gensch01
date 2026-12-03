from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, or_, and_, func
from sqlalchemy.orm import selectinload
from typing import List, Optional
from datetime import date, datetime
from app.schemas.user import TeacherResponse, StudentResponse
from config.database import get_async_db
from app.api.dependencies import require_teacher, get_current_user, user_is_super_admin
from app.models.user import User, Teacher, Student
from app.models.teacher_assign import TeacherClassAssignment, TeacherSubjectAssignment
from app.schemas.holiday import HolidayResponse
from app.models.attendance import (
    StudentAttendanceLog,
    AttendanceStateEnum,
    TeacherAttendanceLog,
    TeacherAttendanceStateEnum,
)
from app.models.operations import StaffLeave
from app.models.accounting import (
    TeacherSalaryLedger,
    SalaryHistory,
    SalaryTransactionTypeEnum,
)
from app.schemas.attendance import (
    DailyAttendanceSubmit,
    AttendanceLogResponse,
    TeacherAttendanceResponse,
    TeacherLeaveApply,
    TeacherLeaveResponse,
)
from app.schemas.accounting import TeacherMySalarySummaryResponse
from app.models.academic import (
    ClassSection,
    Class,
    Section,
    AcademicSession,
    Subject,
    ClassSubject,
    EnrollmentStatusEnum,
)
from app.models.enrolment import StudentAcademicEnrollment
from app.models.attendance import StudentAttendanceLog, AttendanceStateEnum
from app.models.grade import ExamTerm, ExamSchedule, AcademicGrade, StudentPerformanceLog
from app.models.diary import TeacherDiary
from app.models.holiday import Holiday, HolidayTargetEnum

from app.schemas.attendance import DailyAttendanceSubmit, AttendanceLogResponse
from app.schemas.grade import (
    GradeSubmit,
    GradeResponse,
    ExamTermResponse,
    ReportCardResponse,
    TermReport,
    SubjectGradeDetail,
    PerformanceLogCreate,
    PerformanceLogResponse,
)
from app.schemas.diary import TeacherDiarySubmit, TeacherDiaryResponse
from app.schemas.user import TeacherResponse
from app.schemas.academic import EnrollmentResponse

router = APIRouter(prefix="/teacher", tags=["Instructor Workspace Engine"])


async def _teacher_or_403(db: AsyncSession, user: User) -> Teacher:
    teacher = await db.get(Teacher, str(user.id))
    if not teacher:
        raise HTTPException(status_code=403, detail="Teacher profile not found for account")
    return teacher


async def _ensure_class_section_access(
    db: AsyncSession,
    teacher: Teacher,
    class_section_id: int,
    user: User,
    detail: str = "Access Denied. Section not assigned to you.",
) -> None:
    """Only a teacher assigned to the class section may operate on it.

    Only SUPER_ADMIN accounts bypass the check - they manage the whole school
    via the admin console and may hold an auxiliary TEACHER role. A plain
    ADMIN must NOT bypass ownership: an ADMIN role held by a teacher-profile
    user must still be scoped to their assigned sections (else the admin
    role becomes a cross-section privilege-escalation vector).
    """
    if user_is_super_admin(user):
        return
    row = await db.execute(
        select(TeacherClassAssignment).where(
            TeacherClassAssignment.teacher_id == str(teacher.id),
            TeacherClassAssignment.class_section_id == class_section_id,
        )
    )
    if not row.scalar_one_or_none():
        raise HTTPException(status_code=403, detail=detail)


async def _ensure_subject_access(
    db: AsyncSession,
    teacher: Teacher,
    class_subject_id: int,
    user: User,
    detail: str = "Access Denied. Subject not assigned to you.",
) -> None:
    """Only a teacher assigned to the subject mapping may operate on it."""
    if user_is_super_admin(user):
        return
    row = await db.execute(
        select(TeacherSubjectAssignment).where(
            TeacherSubjectAssignment.teacher_id == str(teacher.id),
            TeacherSubjectAssignment.class_subject_id == class_subject_id,
        )
    )
    if not row.scalar_one_or_none():
        raise HTTPException(status_code=403, detail=detail)


async def _ensure_enrollment_access(
    db: AsyncSession,
    teacher: Teacher,
    enrollment: StudentAcademicEnrollment,
    user: User,
    detail: str = "Access Denied. Student not in a class section assigned to you.",
) -> None:
    """Only a teacher assigned to the enrollment's class section may operate
    on that student's records."""
    if user_is_super_admin(user):
        return
    await _ensure_class_section_access(
        db, teacher, enrollment.class_section_id, user, detail=detail
    )


def _teacher_response(teacher: Teacher, user: User) -> TeacherResponse:
    return TeacherResponse(
        id=str(teacher.id),
        employee_code=teacher.employee_code,
        first_name=teacher.first_name,
        last_name=teacher.last_name,
        gender=teacher.gender,
        date_of_birth=teacher.date_of_birth,
        joining_date=teacher.joining_date,
        leaving_date=teacher.leaving_date,
        qualification=teacher.qualification,
        profile_photo_url=teacher.profile_photo_url,
        id_document_url=teacher.id_document_url,
        qualification_document_url=teacher.qualification_document_url,
        base_salary=float(teacher.base_salary),
        per_day_leave_deduction=(
            float(teacher.per_day_leave_deduction)
            if teacher.per_day_leave_deduction is not None
            else None
        ),
        status=teacher.status,
        unpaid_salary_balance=float(teacher.unpaid_salary_balance or 0),
        email=user.email,
        phone_number=user.phone_number,
        is_active=user.is_active,
    )


@router.get("/profile", response_model=TeacherResponse)
async def get_my_profile(
    db: AsyncSession = Depends(get_async_db),
    user: User = Depends(require_teacher),
):
    teacher = await _teacher_or_403(db, user)
    return _teacher_response(teacher, user)


@router.get("/my-class-sections", response_model=List[dict])
async def my_class_sections(
    db: AsyncSession = Depends(get_async_db),
    user: User = Depends(require_teacher),
):
    teacher = await _teacher_or_403(db, user)
    assignments = (
        await db.execute(
            select(TeacherClassAssignment)
            .where(TeacherClassAssignment.teacher_id == str(teacher.id))
            .options(selectinload(TeacherClassAssignment.class_section))
        )
    ).scalars().all()

    result = []
    for assignment in assignments:
        cs = assignment.class_section
        class_row = await db.get(Class, cs.class_id)
        section_row = await db.get(Section, cs.section_id)
        session_row = await db.get(AcademicSession, cs.academic_session_id)
        result.append({
            "assignment_id": assignment.id,
            "class_section_id": cs.id,
            "class_name": class_row.class_name if class_row else None,
            "section_name": section_row.section_name if section_row else None,
            "session": session_row.session_name if session_row else None,
            "is_primary_class_teacher": assignment.is_primary_class_teacher,
        })
    return result


@router.get("/my-subjects", response_model=List[dict])
async def my_subjects(
    db: AsyncSession = Depends(get_async_db),
    user: User = Depends(require_teacher),
):
    teacher = await _teacher_or_403(db, user)
    assignments = (
        await db.execute(
            select(TeacherSubjectAssignment)
            .where(TeacherSubjectAssignment.teacher_id == str(teacher.id))
            .options(selectinload(TeacherSubjectAssignment.class_subject))
        )
    ).scalars().all()

    result = []
    for assignment in assignments:
        csub = assignment.class_subject
        subject = await db.get(Subject, csub.subject_id) if csub else None
        result.append({
            "class_subject_id": csub.id,
            "subject_code": subject.subject_code if subject else None,
            "subject_name": subject.subject_name if subject else None,
            "class_section_id": csub.class_section_id,
        })
    return result


@router.get("/my-classroom", response_model=List[EnrollmentResponse])
async def my_classroom(
    class_section_id: Optional[int] = None,
    db: AsyncSession = Depends(get_async_db),
    user: User = Depends(require_teacher),
):
    teacher = await _teacher_or_403(db, user)

    assigned_sections = (
        await db.execute(
            select(TeacherClassAssignment.class_section_id)
            .where(TeacherClassAssignment.teacher_id == str(teacher.id))
        )
    ).scalars().all()

    if class_section_id:
        if class_section_id not in assigned_sections:
            raise HTTPException(status_code=403, detail="Access Denied. Section not assigned to you.")
        allowed = [class_section_id]
    else:
        allowed = list(assigned_sections)

    if not allowed:
        return []

    query = (
        select(StudentAcademicEnrollment)
        .options(selectinload(StudentAcademicEnrollment.student))
        .where(
            StudentAcademicEnrollment.class_section_id.in_(allowed),
            StudentAcademicEnrollment.enrollment_status == EnrollmentStatusEnum.ACTIVE.value,
        )
        .order_by(StudentAcademicEnrollment.roll_number)
    )
    enrollments = (await db.execute(query)).scalars().all()
    for e in enrollments:
        if e.student is not None:
            e.student.has_login = bool(e.student.user_id)
    return enrollments

@router.get("/students/{student_id}", response_model=StudentResponse)
async def get_student_detail(
    student_id: str,
    db: AsyncSession = Depends(get_async_db),
    user: User = Depends(require_teacher),
):
    teacher = await _teacher_or_403(db, user)
    student = await db.get(Student, student_id)
    if not student:
        raise HTTPException(status_code=404, detail="Student not found")

    if not user_is_super_admin(user):
        assigned_sections = (
            await db.execute(
                select(TeacherClassAssignment.class_section_id)
                .where(TeacherClassAssignment.teacher_id == str(teacher.id))
            )
        ).scalars().all()

        enrollment_check = (
            await db.execute(
                select(StudentAcademicEnrollment.id).where(
                    StudentAcademicEnrollment.student_id == student_id,
                    StudentAcademicEnrollment.class_section_id.in_(assigned_sections),
                )
            )
        ).scalar_one_or_none()

        if not enrollment_check:
            raise HTTPException(
                status_code=403,
                detail="Access Denied. Student is not in your assigned class sections.",
            )

    student.has_login = bool(student.user_id)
    return student

# =============================================================================
# Attendance
# =============================================================================


@router.post("/attendance", status_code=201)
async def submit_daily_attendance(
    payload: DailyAttendanceSubmit,
    db: AsyncSession = Depends(get_async_db),
    user: User = Depends(require_teacher),
):
    teacher = await _teacher_or_403(db, user)

    # Verify teacher handles this class section
    await _ensure_class_section_access(
        db,
        teacher,
        payload.class_section_id,
        user,
        detail="Access Denied. Section not assigned.",
    )

    cs = await db.get(ClassSection, payload.class_section_id)
    if not cs:
        raise HTTPException(status_code=404, detail="Class section not found")

    # Block attendance only on holidays applicable to students in this session
    holiday_check = await db.execute(
        select(Holiday).where(
            Holiday.academic_session_id == cs.academic_session_id,
            Holiday.start_date <= payload.attendance_date,
            Holiday.end_date >= payload.attendance_date,
            Holiday.applicable_to.in_([HolidayTargetEnum.STUDENT.value, HolidayTargetEnum.ALL.value]),
        )
    )
    holiday = holiday_check.scalars().first()
    if holiday:
        raise HTTPException(
            status_code=400,
            detail=f"Cannot submit attendance. {payload.attendance_date} is a holiday ({holiday.title}).",
        )

    for record in payload.records:
        # ensure enrollment belongs to the class section
        enroll = await db.get(StudentAcademicEnrollment, record.enrollment_id)
        if not enroll or enroll.class_section_id != payload.class_section_id:
            raise HTTPException(status_code=400, detail=f"Invalid enrollment {record.enrollment_id} for section")

        # Upsert attendance for that enrollment/date
        existing = await db.execute(
            select(StudentAttendanceLog).where(
                StudentAttendanceLog.enrollment_id == record.enrollment_id,
                StudentAttendanceLog.attendance_date == payload.attendance_date,
            )
        )
        log = existing.scalar_one_or_none()
        if log:
            log.status = record.status.value
            log.remarks = record.remarks
        else:
            log = StudentAttendanceLog(
                enrollment_id=record.enrollment_id,
                attendance_date=payload.attendance_date,
                status=record.status.value,
                remarks=record.remarks,
            )
            db.add(log)

    await db.commit()
    return {"status": "success", "message": f"Attendance saved for {len(payload.records)} students"}

@router.get("/classroom-attendance-history", response_model=List[AttendanceLogResponse])
async def classroom_attendance_history(
    class_section_id: Optional[int] = None,
    start_date: Optional[date] = None,
    end_date: Optional[date] = None,
    db: AsyncSession = Depends(get_async_db),
    user: User = Depends(require_teacher),
):
    teacher = await _teacher_or_403(db, user)
    assigned = (
        await db.execute(
            select(TeacherClassAssignment.class_section_id)
            .where(TeacherClassAssignment.teacher_id == str(teacher.id))
        )
    ).scalars().all()

    if not assigned:
        return []

    enrollments = (
        await db.execute(
            select(StudentAcademicEnrollment.id).where(
                StudentAcademicEnrollment.class_section_id.in_(assigned)
            )
        )
    ).scalars().all()

    if not enrollments:
        return []

    query = select(StudentAttendanceLog).where(StudentAttendanceLog.enrollment_id.in_(enrollments))
    if class_section_id:
        query = query.where(StudentAttendanceLog.enrollment_id.in_(
            select(StudentAcademicEnrollment.id).where(StudentAcademicEnrollment.class_section_id == class_section_id)
        ))
    if start_date:
        query = query.where(StudentAttendanceLog.attendance_date >= start_date)
    if end_date:
        query = query.where(StudentAttendanceLog.attendance_date <= end_date)
    return (await db.execute(query.order_by(StudentAttendanceLog.attendance_date.desc()))).scalars().all()


# =============================================================================
# Grades & Report cards
# =============================================================================

@router.get("/exam-terms", response_model=List[ExamTermResponse])
async def active_exam_terms(
    academic_session_id: Optional[int] = None,
    db: AsyncSession = Depends(get_async_db),
    user: User = Depends(require_teacher),
):
    await _teacher_or_403(db, user)
    query = select(ExamTerm)
    if academic_session_id:
        query = query.where(ExamTerm.academic_session_id == academic_session_id)
    return (await db.execute(query.order_by(ExamTerm.id))).scalars().all()


@router.get("/exam-schedules", response_model=List[dict])
async def exam_schedules(
    exam_term_id: Optional[int] = None,
    class_section_id: Optional[int] = None,
    db: AsyncSession = Depends(get_async_db),
    user: User = Depends(require_teacher),
):
    teacher = await _teacher_or_403(db, user)
    query = select(ExamSchedule)

    if class_section_id:
        await _ensure_class_section_access(
            db, teacher, class_section_id, user,
            detail="Access Denied. Section not assigned to you.",
        )
        query = query.where(
            ExamSchedule.class_subject_id.in_(
                select(ClassSubject.id).where(ClassSubject.class_section_id == class_section_id)
            )
        )
    elif not user_is_super_admin(user):
        # No explicit section: scope the visible schedules to the teacher's own
        # assigned class sections so they cannot read another class-section's
        # exam schedules. SUPER_ADMINs bypass the ownership check.
        assigned_sections = (
            await db.execute(
                select(TeacherClassAssignment.class_section_id)
                .where(TeacherClassAssignment.teacher_id == str(teacher.id))
            )
        ).scalars().all()
        if not assigned_sections:
            return []
        query = query.where(
            ExamSchedule.class_subject_id.in_(
                select(ClassSubject.id).where(
                    ClassSubject.class_section_id.in_(assigned_sections)
                )
            )
        )
    if exam_term_id:
        query = query.where(ExamSchedule.exam_term_id == exam_term_id)

    schedules = (await db.execute(query)).scalars().all()
    result = []
    for s in schedules:
        cs = await db.get(ClassSubject, s.class_subject_id)
        subject = await db.get(Subject, cs.subject_id) if cs else None
        result.append({
            "id": s.id,
            "exam_term_id": s.exam_term_id,
            "class_subject_id": s.class_subject_id,
            "subject_name": subject.subject_name if subject else None,
            "exam_date": s.exam_date,
            "max_marks": float(s.max_marks),
            "pass_marks": float(s.pass_marks),
        })
    return result


def _letter_grade(percentage: float) -> str:
    if percentage >= 90:
        return "A+"
    if percentage >= 80:
        return "A"
    if percentage >= 70:
        return "B"
    if percentage >= 60:
        return "C"
    if percentage >= 50:
        return "D"
    if percentage >= 33:
        return "E"
    return "F"


@router.post("/grades", response_model=GradeResponse, status_code=201)
async def submit_grade(
    enrollment_id: int,
    payload: GradeSubmit,
    db: AsyncSession = Depends(get_async_db),
    user: User = Depends(require_teacher),
):
    teacher = await _teacher_or_403(db, user)
    enroll = await db.get(StudentAcademicEnrollment, enrollment_id)
    if not enroll:
        raise HTTPException(status_code=404, detail="Enrollment not found")
    await _ensure_enrollment_access(db, teacher, enroll, user)

    schedule = await db.get(ExamSchedule, payload.exam_schedule_id)
    if not schedule:
        raise HTTPException(status_code=404, detail="Exam schedule not found")

    # The teacher must own this subject (via subject assignment) or at least
    # the class section the schedule belongs to.
    class_subject = await db.get(ClassSubject, schedule.class_subject_id)
    if class_subject:
        if user_is_super_admin(user):
            pass
        else:
            subject_owned = (
                await db.execute(
                    select(TeacherSubjectAssignment.id).where(
                        TeacherSubjectAssignment.teacher_id == str(teacher.id),
                        TeacherSubjectAssignment.class_subject_id == schedule.class_subject_id,
                    )
                )
            ).scalar_one_or_none()
            section_owned = (
                await db.execute(
                    select(TeacherClassAssignment.id).where(
                        TeacherClassAssignment.teacher_id == str(teacher.id),
                        TeacherClassAssignment.class_section_id == class_subject.class_section_id,
                    )
                )
            ).scalar_one_or_none()
            if not subject_owned and not section_owned:
                raise HTTPException(
                    status_code=403,
                    detail="Access Denied. Exam subject not assigned to you.",
                )

    # --- Validate marks bounds BEFORE persist (covers both the create and
    # the update/upsert branch below - a repeat POST on an existing row must
    # re-validate, and duplicate-row updates must not bypass this check). ---
    # max_marks lives on the ExamSchedule row (F-08 regression fix).
    max_marks = float(schedule.max_marks) if schedule.max_marks is not None else None
    if payload.marks_obtained < 0:
        raise HTTPException(status_code=400, detail="marks_obtained cannot be negative")
    if max_marks is None or max_marks <= 0:
        raise HTTPException(
            status_code=400, detail="Exam schedule max_marks is invalid"
        )
    if payload.marks_obtained > max_marks:
        raise HTTPException(
            status_code=400, detail="marks_obtained cannot exceed max_marks"
        )

    existing = await db.execute(
        select(AcademicGrade).where(
            AcademicGrade.enrollment_id == enrollment_id,
            AcademicGrade.exam_schedule_id == payload.exam_schedule_id,
        )
    )
    grade = existing.scalar_one_or_none()

    pct = (payload.marks_obtained / max_marks) * 100.0
    letter = _letter_grade(pct)

    if grade:
        grade.marks_obtained = payload.marks_obtained
        grade.grade_letter = letter
        grade.remarks = payload.remarks
    else:
        grade = AcademicGrade(
            enrollment_id=enrollment_id,
            exam_schedule_id=payload.exam_schedule_id,
            marks_obtained=payload.marks_obtained,
            grade_letter=letter,
            remarks=payload.remarks,
        )
        db.add(grade)

    await db.commit()
    await db.refresh(grade)
    return grade


@router.get("/students/{enrollment_id}/report-card", response_model=ReportCardResponse)
async def get_student_report_card(
    enrollment_id: int,
    db: AsyncSession = Depends(get_async_db),
    user: User = Depends(require_teacher),
):
    teacher = await _teacher_or_403(db, user)
    enroll = await db.get(StudentAcademicEnrollment, enrollment_id)
    if not enroll:
        raise HTTPException(status_code=404, detail="Enrollment not found")
    await _ensure_enrollment_access(db, teacher, enroll, user)
    student = await db.get(Student, enroll.student_id)
    if not student:
        raise HTTPException(status_code=404, detail="Student not found")

    # Gather grades via exam schedules -> class subjects
    grades = (
        await db.execute(
            select(AcademicGrade, ExamSchedule, ClassSubject, Subject)
            .join(ExamSchedule, ExamSchedule.id == AcademicGrade.exam_schedule_id)
            .join(ClassSubject, ClassSubject.id == ExamSchedule.class_subject_id)
            .join(Subject, Subject.id == ClassSubject.subject_id)
            .where(AcademicGrade.enrollment_id == enrollment_id)
        )
    ).all()

    term_map = {}
    total_obtained = 0.0
    total_max = 0.0

    for grade, schedule, csub, subject in grades:
        term = await db.get(ExamTerm, schedule.exam_term_id)
        term_key = term.term_name if term else f"Term {schedule.exam_term_id}"
        max_marks = float(schedule.max_marks)
        marks = float(grade.marks_obtained) if grade.marks_obtained is not None else None
        pct = (marks / max_marks) * 100.0 if marks is not None and max_marks else None
        subject_row = term_map.setdefault(term_key, [])
        subject_row.append(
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

    cs = await db.get(ClassSection, enroll.class_section_id)
    class_row = await db.get(Class, cs.class_id) if cs else None
    section_row = await db.get(Section, cs.section_id) if cs else None

    return ReportCardResponse(
        student_id=str(student.id),
        student_name=f"{student.first_name} {student.last_name}",
        enrollment_id=enrollment_id,
        class_name=class_row.class_name if class_row else None,
        section_name=section_row.section_name if section_row else None,
        roll_number=enroll.roll_number,
        term_reports=terms,
        overall_percentage=round(overall, 2) if overall is not None else None,
        academic_standing=standing,
    )


# =============================================================================
# Teacher diaries
# =============================================================================

@router.post("/diary", response_model=TeacherDiaryResponse, status_code=201)
async def commit_diary(
    payload: TeacherDiarySubmit,
    db: AsyncSession = Depends(get_async_db),
    user: User = Depends(require_teacher),
):
    teacher = await _teacher_or_403(db, user)
    # Diary entries are scoped to the teacher's own subject assignments.
    await _ensure_subject_access(
        db, teacher, payload.class_subject_id, user,
        detail="Access Denied. You can only write diary entries for subjects assigned to you.",
    )
    diary = TeacherDiary(
        teacher_id=str(teacher.id),
        class_subject_id=payload.class_subject_id,
        entry_date=payload.entry_date,
        topics_covered=payload.topics_covered,
        homework_assigned=payload.homework_assigned,
        remarks=payload.remarks,
    )
    db.add(diary)
    await db.commit()
    await db.refresh(diary)
    return diary


@router.get("/diary/history", response_model=List[TeacherDiaryResponse])
async def diary_history(
    db: AsyncSession = Depends(get_async_db),
    user: User = Depends(require_teacher),
):
    teacher = await _teacher_or_403(db, user)
    query = select(TeacherDiary).where(TeacherDiary.teacher_id == str(teacher.id)).order_by(TeacherDiary.entry_date.desc())
    return (await db.execute(query)).scalars().all()


# =============================================================================
# Performance logs
# =============================================================================

@router.post("/performance-logs", response_model=PerformanceLogResponse, status_code=201)
async def create_performance_log(
    payload: PerformanceLogCreate,
    db: AsyncSession = Depends(get_async_db),
    user: User = Depends(require_teacher),
):
    teacher = await _teacher_or_403(db, user)
    enroll = await db.get(StudentAcademicEnrollment, payload.enrollment_id)
    if not enroll:
        raise HTTPException(status_code=404, detail="Enrollment not found")
    await _ensure_enrollment_access(db, teacher, enroll, user)
    log = StudentPerformanceLog(
        enrollment_id=payload.enrollment_id,
        evaluated_by_teacher_id=str(teacher.id),
        evaluation_date=date.today(),
        behavior_score=payload.behavior_score,
        academic_progress_notes=payload.academic_progress_notes,
    )
    db.add(log)
    await db.commit()
    await db.refresh(log)
    return log


@router.get("/students/{enrollment_id}/performance-history", response_model=List[PerformanceLogResponse])
async def performance_history(
    enrollment_id: int,
    db: AsyncSession = Depends(get_async_db),
    user: User = Depends(require_teacher),
):
    teacher = await _teacher_or_403(db, user)
    enroll = await db.get(StudentAcademicEnrollment, enrollment_id)
    if not enroll:
        raise HTTPException(status_code=404, detail="Enrollment not found")
    await _ensure_enrollment_access(db, teacher, enroll, user)
    query = select(StudentPerformanceLog).where(StudentPerformanceLog.enrollment_id == enrollment_id).order_by(StudentPerformanceLog.evaluation_date.desc())
    return (await db.execute(query)).scalars().all()


# =============================================================================
# Teacher's own attendance/leaves
# =============================================================================

@router.get("/holidays", response_model=List[HolidayResponse])
async def list_teacher_holidays(
    academic_session_id: Optional[int] = None,
    db: AsyncSession = Depends(get_async_db),
    user: User = Depends(require_teacher),
):
    query = select(Holiday).where(
        Holiday.applicable_to.in_([HolidayTargetEnum.TEACHER.value, HolidayTargetEnum.ALL.value])
    )
    if academic_session_id is not None:
        query = query.where(Holiday.academic_session_id == academic_session_id)
    return (await db.execute(query.order_by(Holiday.start_date))).scalars().all()

@router.get("/my-attendance", response_model=dict)
async def get_my_attendance_history(
    start_date: Optional[date] = None,
    end_date: Optional[date] = None,
    db: AsyncSession = Depends(get_async_db),
    user: User = Depends(require_teacher),
):
    teacher = await _teacher_or_403(db, user)
    query = select(TeacherAttendanceLog).where(
        TeacherAttendanceLog.teacher_id == str(teacher.id),
        TeacherAttendanceLog.attendance_date >= teacher.joining_date,
    )
    if teacher.leaving_date:
        query = query.where(TeacherAttendanceLog.attendance_date <= teacher.leaving_date)
    if start_date:
        query = query.where(TeacherAttendanceLog.attendance_date >= start_date)
    if end_date:
        query = query.where(TeacherAttendanceLog.attendance_date <= end_date)

    logs = (
        await db.execute(query.order_by(TeacherAttendanceLog.attendance_date.desc()))
    ).scalars().all()

    summary = {
        "total_days": len(logs),
        "present": sum(1 for l in logs if l.status == TeacherAttendanceStateEnum.PRESENT.value),
        "absent": sum(1 for l in logs if l.status == TeacherAttendanceStateEnum.ABSENT.value),
        "late": sum(1 for l in logs if l.status == TeacherAttendanceStateEnum.LATE.value),
        "excused": sum(1 for l in logs if l.status == TeacherAttendanceStateEnum.EXCUSED.value),
        "half_day": sum(1 for l in logs if l.status == TeacherAttendanceStateEnum.HALF_DAY.value),
    }
    return {
        "teacher_id": str(teacher.id),
        "summary": summary,
        "records": [TeacherAttendanceResponse.model_validate(l) for l in logs],
    }

@router.post("/leaves", response_model=TeacherLeaveResponse, status_code=201)
async def apply_for_leave(
    payload: TeacherLeaveApply,
    db: AsyncSession = Depends(get_async_db),
    user: User = Depends(require_teacher),
):
    teacher = await _teacher_or_403(db, user)
    if payload.end_date < payload.start_date:
        raise HTTPException(status_code=400, detail="end_date cannot be before start_date")

    # Prevent overlapping pending/approved leave requests
    overlap = (
        await db.execute(
            select(StaffLeave).where(
                StaffLeave.teacher_id == str(teacher.id),
                StaffLeave.status.in_(["PENDING", "APPROVED"]),
                StaffLeave.start_date <= payload.end_date,
                StaffLeave.end_date >= payload.start_date,
            )
        )
    ).scalar_one_or_none()
    if overlap:
        raise HTTPException(
            status_code=400,
            detail="You already have a pending or approved leave overlapping these dates.",
        )

    leave = StaffLeave(
        teacher_id=str(teacher.id),
        leave_type=payload.leave_type.strip().upper(),
        start_date=payload.start_date,
        end_date=payload.end_date,
        reason=payload.reason.strip(),
        status="PENDING",
    )
    db.add(leave)
    await db.commit()
    await db.refresh(leave)
    return leave


@router.get("/leaves", response_model=List[TeacherLeaveResponse])
async def list_my_leaves(
    status_filter: Optional[str] = None,
    db: AsyncSession = Depends(get_async_db),
    user: User = Depends(require_teacher),
):
    teacher = await _teacher_or_403(db, user)
    query = select(StaffLeave).where(StaffLeave.teacher_id == str(teacher.id))
    if status_filter:
        query = query.where(StaffLeave.status == status_filter.strip().upper())
    return (await db.execute(query.order_by(StaffLeave.start_date.desc()))).scalars().all()


@router.patch("/leaves/{leave_id}/cancel", response_model=TeacherLeaveResponse)
async def cancel_my_leave(
    leave_id: int,
    db: AsyncSession = Depends(get_async_db),
    user: User = Depends(require_teacher),
):
    teacher = await _teacher_or_403(db, user)
    leave = await db.get(StaffLeave, leave_id)
    if not leave or str(leave.teacher_id) != str(teacher.id):
        raise HTTPException(status_code=404, detail="Leave request not found")
    if leave.status != "PENDING":
        raise HTTPException(
            status_code=400,
            detail=f"Only PENDING leave requests can be cancelled (current status: {leave.status}).",
        )
    leave.status = "CANCELLED"
    await db.commit()
    await db.refresh(leave)
    return leave

@router.get("/my-salary-history", response_model=TeacherMySalarySummaryResponse)
async def get_my_salary_history(
    db: AsyncSession = Depends(get_async_db),
    user: User = Depends(require_teacher),
):
    teacher = await _teacher_or_403(db, user)
    tid = str(teacher.id)

    ledger_rows = (
        await db.execute(
            select(TeacherSalaryLedger)
            .where(TeacherSalaryLedger.teacher_id == tid)
            .order_by(TeacherSalaryLedger.transaction_date.desc(), TeacherSalaryLedger.id.desc())
        )
    ).scalars().all()

    history_rows = (
        await db.execute(
            select(SalaryHistory)
            .where(SalaryHistory.teacher_id == tid)
            .order_by(SalaryHistory.pay_period_end.desc())
        )
    ).scalars().all()

    total_credited = sum(
        float(r.amount)
        for r in ledger_rows
        if r.transaction_type in (SalaryTransactionTypeEnum.CREDIT_BASE.value, SalaryTransactionTypeEnum.BONUS.value)
    )
    total_deductions = sum(
        abs(float(r.amount))
        for r in ledger_rows
        if r.transaction_type == SalaryTransactionTypeEnum.DEDUCTION.value
    )
    total_paid_out = sum(
        abs(float(r.amount))
        for r in ledger_rows
        if r.transaction_type == SalaryTransactionTypeEnum.PAYOUT.value
    )

    full_name = (
        f"{teacher.first_name} {teacher.last_name}".strip()
        if teacher.last_name
        else teacher.first_name
    )

    return TeacherMySalarySummaryResponse(
        teacher_id=tid,
        employee_code=teacher.employee_code,
        teacher_name=full_name,
        base_salary=float(teacher.base_salary),
        per_day_leave_deduction=(
            float(teacher.per_day_leave_deduction)
            if teacher.per_day_leave_deduction is not None
            else None
        ),
        unpaid_salary_balance=float(teacher.unpaid_salary_balance or 0.0),
        total_credited=round(total_credited, 2),
        total_deductions=round(total_deductions, 2),
        total_paid_out=round(total_paid_out, 2),
        ledger_transactions=ledger_rows,
        salary_periods=history_rows,
    )