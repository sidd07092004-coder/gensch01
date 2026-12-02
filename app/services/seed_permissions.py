"""Seed the RBAC permission catalog and grant system admins every permission.

This must run after tables are created. It is idempotent.
"""
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.user import Permission, Role, RolePermission, RoleNameEnum, PermissionCode

# Human-readable labels grouped by category.
PERMISSION_LABELS = {
    PermissionCode.USER_READ: ("View user accounts & documents", "Users"),
    PermissionCode.USER_WRITE: ("Create / edit user accounts & documents", "Users"),
    PermissionCode.ACADEMIC_READ: ("View academic structure", "Academic"),
    PermissionCode.ACADEMIC_WRITE: ("Create / edit academic structure", "Academic"),
    PermissionCode.ACADEMIC_SESSION_ACTIVATE: ("Switch / activate academic session", "Academic"),
    PermissionCode.ACADEMIC_PROMOTE: ("Promote students between sessions", "Academic"),
    PermissionCode.TIMETABLE_READ: ("View timetables", "Academic"),
    PermissionCode.TIMETABLE_WRITE: ("Manage timetables", "Academic"),
    PermissionCode.STUDENT_READ: ("View student records", "Student"),
    PermissionCode.STUDENT_WRITE: ("Create / edit student records & enrollments", "Student"),
    PermissionCode.ADMISSION_READ: ("View admission applications", "Admission"),
    PermissionCode.ADMISSION_REVIEW: ("Approve / reject admission applications", "Admission"),
    PermissionCode.TEACHER_READ: ("View staff records", "Staff"),
    PermissionCode.TEACHER_WRITE: ("Manage staff & assignments", "Staff"),
    PermissionCode.TEACHER_ATTENDANCE_READ: ("View teacher attendance logs", "Staff"),
    PermissionCode.TEACHER_ATTENDANCE_WRITE: ("Mark / edit teacher attendance", "Staff"),
    PermissionCode.EXAM_READ: ("View exams", "Exams"),
    PermissionCode.EXAM_WRITE: ("Manage exam terms & schedules", "Exams"),
    PermissionCode.FEE_READ: ("View fee structures, dues & receipts", "Fees"),
    PermissionCode.FEE_WRITE: ("Manage fees, collections & adjustments", "Fees"),
    PermissionCode.PAYROLL_READ: ("View payroll & salary ledgers", "Payroll"),
    PermissionCode.PAYROLL_WRITE: ("Run payroll, payouts & adjustments", "Payroll"),
    PermissionCode.NOTICE_READ: ("View notices", "Notices"),
    PermissionCode.NOTICE_WRITE: ("Publish / manage notices", "Notices"),
    PermissionCode.HOLIDAY_READ: ("View holidays", "Holidays"),
    PermissionCode.HOLIDAY_WRITE: ("Manage holidays", "Holidays"),
    PermissionCode.GALLERY_READ: ("View gallery", "Gallery"),
    PermissionCode.GALLERY_WRITE: ("Manage gallery albums & media", "Gallery"),
    PermissionCode.TRANSPORT_READ: ("View transport routes & allocation", "Transport"),
    PermissionCode.TRANSPORT_WRITE: ("Manage transport", "Transport"),
    PermissionCode.LIBRARY_READ: ("View library", "Library"),
    PermissionCode.LIBRARY_WRITE: ("Manage library books & issues", "Library"),
    PermissionCode.INVENTORY_READ: ("View inventory", "Inventory"),
    PermissionCode.INVENTORY_WRITE: ("Manage inventory & stock", "Inventory"),
    PermissionCode.DASHBOARD_READ: ("View dashboard & reports", "Dashboard"),
}


async def seed_permissions(db: AsyncSession) -> None:
    """Insert all PermissionCode rows that don't exist yet, and return code->id."""
    existing = (await db.execute(select(Permission))).scalars().all()
    known = {p.permission_code: p for p in existing}

    for code in PermissionCode:
        if code is PermissionCode.ALL:
            continue
        if code.value not in known:
            label, category = PERMISSION_LABELS.get(code, (code.value, None))
            perm = Permission(permission_code=code.value, permission_name=label, category=category)
            db.add(perm)
            known[code.value] = perm

    # Also ensure the system ADMIN + SUPER_ADMIN roles exist and hold everything.
    admin_role = (await db.execute(select(Role).where(Role.role_name == RoleNameEnum.ADMIN.value))).scalar_one_or_none()
    if not admin_role:
        admin_role = Role(role_name=RoleNameEnum.ADMIN.value, role_label="System Administrator",
                          is_system=True)
        db.add(admin_role)
        await db.flush()
    admin_role.is_system = True

    super_role = (await db.execute(select(Role).where(Role.role_name == RoleNameEnum.SUPER_ADMIN.value))).scalar_one_or_none()
    if not super_role:
        super_role = Role(role_name=RoleNameEnum.SUPER_ADMIN.value, role_label="Super Administrator",
                          is_system=True)
        db.add(super_role)
        await db.flush()
    super_role.is_system = True

    # Update is_system on the legacy system roles.
    for name in (RoleNameEnum.TEACHER.value, RoleNameEnum.STUDENT.value, RoleNameEnum.PARENT.value):
        r = (await db.execute(select(Role).where(Role.role_name == name))).scalar_one_or_none()
        if r:
            r.is_system = True

    await db.flush()

    # Grant every permission to ADMIN and SUPER_ADMIN (super = wildcard semantics,
    # but we also record explicit rows so the UI shows the full set).
    all_perms = (await db.execute(select(Permission))).scalars().all()
    for role in (admin_role, super_role):
        granted = {(rp.role_id, rp.permission_id) for rp in
                   (await db.execute(select(RolePermission).where(RolePermission.role_id == role.id))).scalars().all()}
        for p in all_perms:
            if (role.id, p.id) not in granted:
                db.add(RolePermission(role_id=role.id, permission_id=p.id))

    await db.commit()
