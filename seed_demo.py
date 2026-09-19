#!/usr/bin/env python3
"""seed_demo.py – Recreate the reference demo data used in the test suite.

Run after seed_admin.py (roles + permissions + master admin must already exist).

Creates (idempotent – skips existing records):
  • Academic sessions (2025-2026, 2026-2027)
  • Classes (Class 1), Sections (A), ClassSections for both sessions
  • Subjects (MAT, SCI, ENG, HIN) + ClassSubject mappings
  • Teacher: Sunita Rao  (sunitaw@ekdant.edu / teacher123) – TEACHER role
  • Parent:  parent@ekdant.edu / parent123 – PARENT role + Admin profile
  • Student: Priya Singh (EPS-2026-XXXXXX, enrolled in Class 1-A, session 2026-2027, roll 1)
  • StudentParentLink (parent ↔ Priya)
  • Fee admin: feeadmin@ekdant.edu / fee123 – FEE_ADMIN role
  • Lib admin:  libadmin@ekdant.edu / lib123 – LIB_ADMIN role
  • Fee structures (1300/mo for cs1, 1400/mo for cs2)
  • Transport route + stop
  • Notices (PARENT + ALL)
"""
import asyncio
from datetime import date
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker, AsyncSession
from sqlalchemy import select, func as sa_func

from config.database import DATABASE_URL
from app.models import (
    User, Role, UserRole, Permission, RolePermission,
    Admin, Teacher, Student,
    RoleNameEnum, TeacherStatusEnum, PermissionCode,
)
from app.models.academic import (
    AcademicSession, Class, Section, ClassSection,
    Subject, ClassSubject, EnrollmentStatusEnum,
)
from app.models.enrolment import (
    StudentAcademicEnrollment,
    StudentParentLink,
)
from app.models.accounting import StudentFeeStructure
from app.models.operations import BusRoute, BusStop
from app.models.notification import SystemNotice, NoticeTargetEnum
from app.models.teacher_assign import TeacherClassAssignment, TeacherSubjectAssignment
from config.security import hash_password

engine = create_async_engine(DATABASE_URL, echo=False)
async_session = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)

# ---------------------------------------------------------------------------
# Helper: idempotent upsert by unique key
# ---------------------------------------------------------------------------

async def _get_or_create(db: AsyncSession, model, defaults: dict, **unique) -> object:
    """Return existing row matching ``unique`` keys, or create and return new one."""
    filters = [getattr(model, k) == v for k, v in unique.items()]
    row = (await db.execute(select(model).where(*filters))).scalar_one_or_none()
    if row:
        return row
    row = model(**unique, **defaults)
    db.add(row)
    await db.flush()
    return row


# ---------------------------------------------------------------------------
# Seed functions
# ---------------------------------------------------------------------------

async def _seed_academic_structure(db: AsyncSession):
    """Classes, Sections, ClassSections, Subjects, ClassSubjects."""
    cls1 = (await db.execute(select(Class).where(Class.class_name == "Class 1"))).scalar_one_or_none()
    if cls1 is None:
        cls1 = Class(class_name="Class 1"); db.add(cls1); await db.flush()

    sec_a = (await db.execute(select(Section).where(Section.section_name == "A"))).scalar_one_or_none()
    if sec_a is None:
        sec_a = Section(section_name="A"); db.add(sec_a); await db.flush()

    s1 = (await db.execute(select(AcademicSession).where(AcademicSession.session_name == "2025-2026"))).scalar_one_or_none()
    if s1 is None:
        s1 = AcademicSession(session_name="2025-2026", start_date=date(2025, 4, 1), end_date=date(2026, 3, 31), is_current=False)
        db.add(s1); await db.flush()

    s2 = (await db.execute(select(AcademicSession).where(AcademicSession.session_name == "2026-2027"))).scalar_one_or_none()
    if s2 is None:
        s2 = AcademicSession(session_name="2026-2027", start_date=date(2026, 4, 1), end_date=date(2027, 3, 31), is_current=True)
        db.add(s2); await db.flush()

    cs1 = (await db.execute(select(ClassSection).where(
        ClassSection.academic_session_id == s1.id, ClassSection.class_id == cls1.id, ClassSection.section_id == sec_a.id
    ))).scalar_one_or_none()
    if cs1 is None:
        cs1 = ClassSection(academic_session_id=s1.id, class_id=cls1.id, section_id=sec_a.id)
        db.add(cs1); await db.flush()

    cs2 = (await db.execute(select(ClassSection).where(
        ClassSection.academic_session_id == s2.id, ClassSection.class_id == cls1.id, ClassSection.section_id == sec_a.id
    ))).scalar_one_or_none()
    if cs2 is None:
        cs2 = ClassSection(academic_session_id=s2.id, class_id=cls1.id, section_id=sec_a.id)
        db.add(cs2); await db.flush()

    # Subjects
    subjects_def = [("MAT", "Mathematics"), ("SCI", "Science"), ("ENG", "English"), ("HIN", "Hindi")]
    subjects = {}
    for code, name in subjects_def:
        s = (await db.execute(select(Subject).where(Subject.subject_code == code))).scalar_one_or_none()
        if s is None:
            s = Subject(subject_code=code, subject_name=name)
            db.add(s); await db.flush()
        subjects[code] = s

    # Link subjects to class_section 2 (current session)
    for code, subj in subjects.items():
        exists = (await db.execute(select(ClassSubject).where(
            ClassSubject.class_section_id == cs2.id, ClassSubject.subject_id == subj.id
        ))).scalar_one_or_none()
        if not exists:
            db.add(ClassSubject(class_section_id=cs2.id, subject_id=subj.id))
    await db.flush()

    return {"cls1": cls1, "sec_a": sec_a, "s1": s1, "s2": s2, "cs1": cs1, "cs2": cs2}


async def _seed_user(db: AsyncSession, email: str, password: str, phone: str, role_names: list[str], profile_cls=None, **profile_kwargs):
    """Create or find a User, assign roles, optionally create a profile row."""
    user = (await db.execute(select(User).where(User.email == email))).scalar_one_or_none()
    if user:
        # Ensure all requested roles are linked
        for rn in role_names:
            role = (await db.execute(select(Role).where(Role.role_name == rn))).scalar_one_or_none()
            if role:
                link = (await db.execute(select(UserRole).where(
                    UserRole.user_id == str(user.id), UserRole.role_id == role.id
                ))).scalar_one_or_none()
                if not link:
                    db.add(UserRole(user_id=str(user.id), role_id=role.id))
        await db.flush()
        return user

    user = User(email=email, phone_number=phone, password_hash=hash_password(password), is_active=True)
    db.add(user); await db.flush()

    for rn in role_names:
        role = (await db.execute(select(Role).where(Role.role_name == rn))).scalar_one()
        db.add(UserRole(user_id=str(user.id), role_id=role.id))

    if profile_cls:
        profile = profile_cls(id=str(user.id), **profile_kwargs)
        db.add(profile)

    await db.flush()
    return user


async def _seed_teacher(db: AsyncSession, acro: dict) -> dict:
    teacher_user = await _seed_user(
        db, "sunitaw@ekdant.edu", "teacher123", "9999990001", ["TEACHER"],
        profile_cls=Teacher,
        employee_code="EMP-001",
        first_name="Sunita", last_name="Rao", gender="F",
        date_of_birth=date(1985, 7, 15), joining_date=date(2020, 4, 1),
        qualification="M.Sc., B.Ed.", base_salary=45000.00,
    )

    # Link the demo teacher to Class 1-A (class_section 2 = current session
    # 2026-2027, where Priya Singh is enrolled) so the teacher workbench is
    # usable on a fresh seed. Both links are idempotent (skip existing rows).
    teacher_id_str = str(teacher_user.id)
    existing_ca = (await db.execute(select(TeacherClassAssignment).where(
        TeacherClassAssignment.teacher_id == teacher_id_str,
        TeacherClassAssignment.class_section_id == acro["cs2"].id,
    ))).scalar_one_or_none()
    if not existing_ca:
        db.add(TeacherClassAssignment(
            teacher_id=teacher_id_str,
            class_section_id=acro["cs2"].id,
            is_primary_class_teacher=True,
        ))

    # Subject assignment: Mathematics (MAT) mapped to the same class section.
    mat_subject = (await db.execute(select(Subject).where(Subject.subject_code == "MAT"))).scalar_one_or_none()
    if mat_subject:
        class_subject = (await db.execute(select(ClassSubject).where(
            ClassSubject.class_section_id == acro["cs2"].id,
            ClassSubject.subject_id == mat_subject.id,
        ))).scalar_one_or_none()
        if class_subject:
            existing_sa = (await db.execute(select(TeacherSubjectAssignment).where(
                TeacherSubjectAssignment.teacher_id == teacher_id_str,
                TeacherSubjectAssignment.class_subject_id == class_subject.id,
            ))).scalar_one_or_none()
            if not existing_sa:
                db.add(TeacherSubjectAssignment(
                    teacher_id=teacher_id_str,
                    class_subject_id=class_subject.id,
                ))
    await db.flush()
    return {"teacher_user": teacher_user}


async def _seed_parent_student(db: AsyncSession, acro: dict):
    # Parent user
    parent_user = await _seed_user(
        db, "parent@ekdant.edu", "parent123", "9876500001", ["PARENT"],
        profile_cls=Admin,   # reuse Admin profile for parent (same schema shape)
        first_name="Rajesh", last_name="Singh",
    )

    # Student user (for login)
    stu_user = (await db.execute(select(User).where(User.email == "priya.student@ekdant.edu"))).scalar_one_or_none()
    if not stu_user:
        stu_user = User(email="priya.student@ekdant.edu", phone_number="9876500002",
                        password_hash=hash_password("student123"), is_active=True)
        db.add(stu_user); await db.flush()
        student_role = (await db.execute(select(Role).where(Role.role_name == "STUDENT"))).scalar_one()
        db.add(UserRole(user_id=str(stu_user.id), role_id=student_role.id))

    # Student profile (only if not already present)
    stu_profile = (await db.execute(select(Student).where(Student.user_id == str(stu_user.id)))).scalar_one_or_none()
    if not stu_profile:
        stu_profile = Student(
            admission_number=f"EPS-{date.today().year}-{stu_user.id[:6].upper()}",
            first_name="Priya", last_name="Singh",
            date_of_birth=date(2019, 3, 10), gender="F",
            father_name="Rajesh Singh", mother_name="Anita Singh",
            guardian_phone="9876500001", address="45 Park Street, Kolkata",
            admission_date=date(2026, 4, 1), user_id=str(stu_user.id),
        )
        db.add(stu_profile); await db.flush()
    else:
        stu_user_id = str(stu_user.id)
        # Ensure student role is assigned
        student_role = (await db.execute(select(Role).where(Role.role_name == "STUDENT"))).scalar_one()
        link = (await db.execute(select(UserRole).where(
            UserRole.user_id == stu_user_id, UserRole.role_id == student_role.id
        ))).scalar_one_or_none()
        if not link:
            db.add(UserRole(user_id=stu_user_id, role_id=student_role.id))

    # Enrollment in current session (class_section 2)
    existing_enroll = (await db.execute(select(StudentAcademicEnrollment).where(
        StudentAcademicEnrollment.student_id == str(stu_profile.id),
        StudentAcademicEnrollment.class_section_id == acro["cs2"].id,
    ))).scalar_one_or_none()
    if not existing_enroll:
        db.add(StudentAcademicEnrollment(
            student_id=str(stu_profile.id), class_section_id=acro["cs2"].id,
            roll_number=1, enrollment_status=EnrollmentStatusEnum.ACTIVE.value,
        ))
    await db.flush()

    # Parent–student link
    existing_link = (await db.execute(select(StudentParentLink).where(
        StudentParentLink.parent_user_id == str(parent_user.id),
        StudentParentLink.student_id == str(stu_profile.id),
    ))).scalar_one_or_none()
    if not existing_link:
        db.add(StudentParentLink(
            parent_user_id=str(parent_user.id),
            student_id=str(stu_profile.id),
            relationship_type="GUARDIAN",
        ))
    await db.flush()
    return {"parent_user": parent_user, "stu_user": stu_user, "stu_profile": stu_profile}


async def _grant_role_permissions(db: AsyncSession, role_name: str, permission_codes: list[str]):
    """Grant the given permission codes to an existing role (idempotent)."""
    role = (await db.execute(select(Role).where(Role.role_name == role_name))).scalar_one_or_none()
    if not role:
        return
    for code in permission_codes:
        perm = (await db.execute(select(Permission).where(Permission.permission_code == code))).scalar_one_or_none()
        if not perm:
            continue
        link = (await db.execute(select(RolePermission).where(
            RolePermission.role_id == role.id, RolePermission.permission_id == perm.id
        ))).scalar_one_or_none()
        if not link:
            db.add(RolePermission(role_id=role.id, permission_id=perm.id))
    await db.flush()


async def _seed_fee_library_users(db: AsyncSession):
    fee_user = await _seed_user(
        db, "feeadmin@ekdant.edu", "fee123", "9999990002", ["FEE_ADMIN"],
        profile_cls=Admin, first_name="Fee", last_name="Admin",
    )
    lib_user = await _seed_user(
        db, "libadmin@ekdant.edu", "lib123", "9999990003", ["LIB_ADMIN"],
        profile_cls=Admin, first_name="Library", last_name="Admin",
    )
    # Grant granular permissions to the custom staff roles.
    await _grant_role_permissions(db, "FEE_ADMIN", [
        PermissionCode.FEE_READ.value, PermissionCode.FEE_WRITE.value,
        PermissionCode.DASHBOARD_READ.value,
    ])
    await _grant_role_permissions(db, "LIB_ADMIN", [
        PermissionCode.LIBRARY_READ.value, PermissionCode.LIBRARY_WRITE.value,
        PermissionCode.DASHBOARD_READ.value,
    ])
    return {"fee_user": fee_user, "lib_user": lib_user}


async def _seed_fee_structures(db: AsyncSession, acro: dict):
    """Monthly tuition fee structures for both class_sections."""
    for cs, amount in [(acro["cs1"], 1300), (acro["cs2"], 1400)]:
        exists = (await db.execute(select(StudentFeeStructure).where(
            StudentFeeStructure.class_section_id == cs.id
        ))).scalar_one_or_none()
        if not exists:
            db.add(StudentFeeStructure(
                class_section_id=cs.id,
                tuition_fee=amount, development_fee=0, other_charges=0,
            ))
    await db.flush()


async def _seed_transport(db: AsyncSession, acro: dict):
    route = (await db.execute(select(BusRoute).where(BusRoute.route_name == "Route A - Green Line"))).scalar_one_or_none()
    if not route:
        route = BusRoute(route_name="Route A - Green Line", vehicle_number="KA01ABC123",
                         driver_name="Suresh", monthly_fee=500)
        db.add(route); await db.flush()

    stop = (await db.execute(select(BusStop).where(BusStop.stop_name == "Central Market"))).scalar_one_or_none()
    if not stop:
        stop = BusStop(route_id=route.id, stop_name="Central Market", sequence=1)
        db.add(stop); await db.flush()

    return {"route": route, "stop": stop}


async def _seed_notices(db: AsyncSession):
    for title, content, target in [
        ("Welcome back", "School reopens on Monday. Please be punctual.", NoticeTargetEnum.ALL.value),
        ("Parent-Teacher Meeting", "Annual PTM this Saturday at 10 AM.", NoticeTargetEnum.PARENT.value),
    ]:
        exists = (await db.execute(select(SystemNotice).where(SystemNotice.title == title))).scalar_one_or_none()
        if not exists:
            db.add(SystemNotice(title=title, content=content, target_role=target))
    await db.flush()


async def seed_demo():
    print("⏳ Seeding demo data…")
    async with async_session() as db:
        async with db.begin():
            acro = await _seed_academic_structure(db)
            await _seed_teacher(db, acro)
            await _seed_parent_student(db, acro)
            await _seed_fee_library_users(db)
            await _seed_fee_structures(db, acro)
            await _seed_transport(db, acro)
            await _seed_notices(db)
    print("✅ Demo data seeded successfully.")


if __name__ == "__main__":
    asyncio.run(seed_demo())
