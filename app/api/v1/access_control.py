"""Access Control / Role Management (Super Admin only).

Lets the system super administrator create custom staff roles with fine-grained
endpoint permissions, and assign those roles to users. This is what powers the
"fee management admin gets only fee endpoints" use-case.
"""
from typing import List, Optional
import uuid as _uuid
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, delete
from sqlalchemy.orm import selectinload
from pydantic import BaseModel, Field, field_validator

from config.database import get_async_db
from config.security import hash_password, validate_password_strength
from app.api.dependencies import require_admin, require_super_admin, get_current_user
from app.models.user import User, Role, RolePermission, UserRole, Permission, RoleNameEnum, PermissionCode
from app.models.enrolment import StudentParentLink
from app.models.user import Student


def _normalize_uuid(value: str) -> str:
    """Validate that a string is a well-formed UUID and return it normalized."""
    try:
        return str(_uuid.UUID(str(value)))
    except (ValueError, AttributeError, TypeError):
        raise ValueError("must be a valid UUID")

router = APIRouter(
    prefix="/admin/access",
    tags=["Access Control (Super Admin)"],
    # No blanket dependency: read-only catalog routes stay on require_admin,
    # mutating role/governance routes are individually gated by
    # require_super_admin (see AGENTS.md Known Issue #2).
)

SYSTEM_ROLE_NAMES = {RoleNameEnum.SUPER_ADMIN.value, RoleNameEnum.ADMIN.value,
                     RoleNameEnum.TEACHER.value, RoleNameEnum.STUDENT.value,
                     RoleNameEnum.PARENT.value}


# ---------------------------------------------------------------------------
# Schemas
# ---------------------------------------------------------------------------
class PermissionOut(BaseModel):
    id: int
    permission_code: str
    permission_name: str
    category: Optional[str]

    model_config = {"from_attributes": True}


class RoleOut(BaseModel):
    id: int
    role_name: str
    role_label: Optional[str]
    is_system: bool
    permissions: List[PermissionOut] = []

    model_config = {"from_attributes": True}


class RoleCreate(BaseModel):
    role_name: str = Field(..., min_length=2, max_length=50)
    role_label: str | None = None
    permission_codes: List[str] = []


class RoleUpdate(BaseModel):
    role_name: str | None = None
    role_label: str | None = None
    permission_codes: List[str] = []


class RoleBrief(BaseModel):
    id: int
    role_name: str


class UserAccessOut(BaseModel):
    id: str
    email: str
    phone_number: Optional[str]
    is_active: bool
    roles: List[RoleOut] = []


class AssignRoleRequest(BaseModel):
    role_ids: List[int]


class ParentLinkCreate(BaseModel):
    parent_user_id: str
    student_id: str
    relationship_type: str = "PARENT"

    @field_validator("parent_user_id", "student_id")
    @classmethod
    def _validate_uuid_field(cls, v: str) -> str:
        return _normalize_uuid(v)


class ParentLinkOut(BaseModel):
    id: int
    parent_user_id: str
    student_id: str
    relationship_type: str
    parent_email: Optional[str] = None
    student_name: Optional[str] = None


class UserAccessCreate(BaseModel):
    email: str = Field(..., min_length=3, max_length=255)
    phone_number: Optional[str] = None
    password: str = Field(..., min_length=8, max_length=128)
    role_ids: List[int] = []
    is_active: bool = True


# ---------------------------------------------------------------------------
# Permission catalog
# ---------------------------------------------------------------------------
def _all_permission_codes():
    # Helpers to avoid circular import at module load.
    from app.models.user import PermissionCode
    return [p.value for p in PermissionCode if p is not PermissionCode.ALL]


@router.get("/permissions", response_model=List[PermissionOut], dependencies=[Depends(require_admin)])
async def list_permissions(db: AsyncSession = Depends(get_async_db)):
    perms = (await db.execute(select(Permission).order_by(Permission.category, Permission.permission_code))).scalars().all()
    return perms


@router.get("/roles", response_model=List[RoleOut], dependencies=[Depends(require_admin)])
async def list_roles(db: AsyncSession = Depends(get_async_db)):
    roles = (
        await db.execute(
            select(Role).options(selectinload(Role.permissions)).order_by(Role.id)
        )
    ).scalars().all()
    return roles


@router.post("/roles", response_model=RoleOut, status_code=201, dependencies=[Depends(require_super_admin)])
async def create_role(payload: RoleCreate, db: AsyncSession = Depends(get_async_db)):
    name = payload.role_name.strip().upper()
    if not name:
        raise HTTPException(400, "role_name is required")
    existing = await db.execute(select(Role).where(Role.role_name == name))
    if existing.scalar_one_or_none():
        raise HTTPException(400, f"Role '{name}' already exists")

    role = Role(role_name=name, role_label=payload.role_label, is_system=False)
    db.add(role)
    await db.flush()

    await _set_role_permissions(db, role, payload.permission_codes)
    await db.commit()
    return (await db.execute(
        select(Role).where(Role.id == role.id)
        .options(selectinload(Role.permissions))
        .execution_options(populate_existing=True)
    )).scalar_one()


@router.put("/roles/{role_id}", response_model=RoleOut, dependencies=[Depends(require_super_admin)])
async def update_role(role_id: int, payload: RoleUpdate, db: AsyncSession = Depends(get_async_db)):
    role = await db.get(Role, role_id)
    if not role:
        raise HTTPException(404, "Role not found")
    if role.is_system:
        raise HTTPException(400, "System roles cannot be modified")

    if payload.role_name is not None:
        new_name = payload.role_name.strip().upper()
        if not new_name:
            raise HTTPException(400, "role_name is required")
        if new_name in SYSTEM_ROLE_NAMES:
            raise HTTPException(400, f"'{new_name}' is a system role name and cannot be used for custom roles")
        dup = (await db.execute(select(Role).where(Role.role_name == new_name, Role.id != role_id))).scalar_one_or_none()
        if dup:
            raise HTTPException(400, f"Role '{new_name}' already exists")
        role.role_name = new_name

    if payload.role_label is not None:
        role.role_label = payload.role_label
    await _set_role_permissions(db, role, payload.permission_codes)
    await db.commit()
    return (await db.execute(
        select(Role).where(Role.id == role_id)
        .options(selectinload(Role.permissions))
        .execution_options(populate_existing=True)
    )).scalar_one()


@router.delete("/roles/{role_id}", status_code=200, dependencies=[Depends(require_super_admin)])
async def delete_role(role_id: int, db: AsyncSession = Depends(get_async_db)):
    role = await db.get(Role, role_id)
    if not role:
        raise HTTPException(404, "Role not found")
    if role.is_system:
        raise HTTPException(400, "System roles cannot be deleted")
    # detach from users then delete
    await db.execute(delete(RolePermission).where(RolePermission.role_id == role_id))
    await db.execute(delete(Role).where(Role.id == role_id))
    await db.commit()
    return {"status": "success", "message": f"Role '{role.role_name}' deleted"}


@router.get("/users", response_model=List[UserAccessOut], dependencies=[Depends(require_admin)])
async def list_users_with_roles(db: AsyncSession = Depends(get_async_db)):
    users = (
        await db.execute(
            select(User)
            .options(selectinload(User.roles).selectinload(Role.permissions))
            .order_by(User.created_at.desc())
        )
    ).scalars().all()
    return users


@router.get("/users/{user_id}", response_model=UserAccessOut, dependencies=[Depends(require_admin)])
async def get_user_access(user_id: UUID, db: AsyncSession = Depends(get_async_db)):
    user_id = str(user_id)
    user = (
        await db.execute(
            select(User)
            .options(selectinload(User.roles).selectinload(Role.permissions))
            .where(User.id == user_id)
        )
    ).scalars().one_or_none()
    if not user:
        raise HTTPException(404, "User not found")
    return user


@router.post("/users", response_model=UserAccessOut, status_code=201, dependencies=[Depends(require_super_admin)])
async def create_user_with_roles(payload: UserAccessCreate, db: AsyncSession = Depends(get_async_db)):
    email = payload.email.strip().lower()
    validate_password_strength(payload.password)
    existing = await db.execute(select(User).where(User.email == email))
    if existing.scalar_one_or_none():
        raise HTTPException(400, "A user with this email already exists")
    if payload.phone_number:
        phone_existing = await db.execute(select(User).where(User.phone_number == payload.phone_number))
        if phone_existing.scalar_one_or_none():
            raise HTTPException(400, "A user with this phone number already exists")

    user = User(
        email=email,
        phone_number=payload.phone_number,
        password_hash=hash_password(payload.password),
        is_active=payload.is_active,
    )
    db.add(user)
    await db.flush()

    unique_role_ids = list(dict.fromkeys(payload.role_ids))
    if unique_role_ids:
        roles = (await db.execute(select(Role).where(Role.id.in_(unique_role_ids)))).scalars().all()
        if len(roles) < len(unique_role_ids):
            raise HTTPException(400, "One or more role_ids are invalid")
        for role in roles:
            db.add(UserRole(user_id=str(user.id), role_id=role.id))
    await db.commit()

    return (await db.execute(
        select(User).where(User.id == user.id)
        .options(selectinload(User.roles).selectinload(Role.permissions))
    )).scalars().one()


@router.post("/users/{user_id}/roles", status_code=200, dependencies=[Depends(require_super_admin)])
async def assign_roles(user_id: UUID, payload: AssignRoleRequest, db: AsyncSession = Depends(get_async_db)):
    user_id = str(user_id)
    user = (
        await db.execute(select(User).options(selectinload(User.roles)).where(User.id == user_id))
    ).scalars().one_or_none()
    if not user:
        raise HTTPException(404, "User not found")

    unique_role_ids = list(dict.fromkeys(payload.role_ids))
    if unique_role_ids:
        roles = (await db.execute(select(Role).where(Role.id.in_(unique_role_ids)))).scalars().all()
        if len(roles) < len(unique_role_ids):
            raise HTTPException(400, "One or more role_ids are invalid")
        for role in roles:
            if role not in user.roles:
                user.roles.append(role)
    await db.commit()

    # NOTE: returning a plain dict (not the raw ORM `User`) on purpose — the
    # `user.roles ↔ role.users` back-reference cycles make FastAPI's
    # jsonable_encoder recurse infinitely (500 RecursionError) if the model
    # object itself is returned.
    return {
        "status": "success",
        "message": "Roles assigned to user",
        "role_ids": unique_role_ids,
    }


@router.delete("/users/{user_id}/roles/{role_id}", status_code=200, dependencies=[Depends(require_super_admin)])
async def remove_role(user_id: UUID, role_id: int, db: AsyncSession = Depends(get_async_db)):
    user_id = str(user_id)
    user = (
        await db.execute(select(User).options(selectinload(User.roles)).where(User.id == user_id))
    ).scalars().one_or_none()
    if not user:
        raise HTTPException(404, "User not found")
    target = next((r for r in user.roles if r.id == role_id), None)
    if not target:
        raise HTTPException(404, "User does not have this role")
    if target.is_system and (target.role_name == RoleNameEnum.SUPER_ADMIN.value or target.role_name == RoleNameEnum.ADMIN.value):
        raise HTTPException(400, "Cannot remove system admin role")
    user.roles.remove(target)
    await db.commit()
    return {"status": "success", "message": "Role removed from user"}


async def _set_role_permissions(db: AsyncSession, role: Role, codes: List[str]) -> None:
    """Replace the permission set of a role using permission codes."""
    if not codes:
        await db.execute(delete(RolePermission).where(RolePermission.role_id == role.id))
        return
    if PermissionCode.ALL.value in codes:
        raise HTTPException(400, "Wildcard permission '*' cannot be assigned to custom roles")

    perms = (await db.execute(select(Permission).where(Permission.permission_code.in_(codes)))).scalars().all()
    if not perms:
        raise HTTPException(400, "None of the provided permission codes are valid")

    # reset then add the selected set
    await db.execute(delete(RolePermission).where(RolePermission.role_id == role.id))
    for p in perms:
        db.add(RolePermission(role_id=role.id, permission_id=p.id))


# ---------------------------------------------------------------------------
# Parent <-> Student linking (for the parent portal)
# ---------------------------------------------------------------------------

@router.get("/parent-links", response_model=List[ParentLinkOut], dependencies=[Depends(require_admin)])
async def list_parent_links(db: AsyncSession = Depends(get_async_db)):
    links = (
        await db.execute(select(StudentParentLink).order_by(StudentParentLink.id.desc()))
    ).scalars().all()
    result = []
    for link in links:
        parent = await db.get(User, link.parent_user_id)
        student = await db.get(Student, link.student_id)
        result.append(ParentLinkOut(
            id=link.id,
            parent_user_id=link.parent_user_id,
            student_id=link.student_id,
            relationship_type=link.relationship_type,
            parent_email=parent.email if parent else None,
            student_name=f"{student.first_name} {student.last_name}".strip() if student else None,
        ))
    return result


@router.post("/parent-links", status_code=201, response_model=ParentLinkOut, dependencies=[Depends(require_super_admin)])
async def create_parent_link(
    payload: ParentLinkCreate,
    db: AsyncSession = Depends(get_async_db),
):
    parent = await db.get(User, payload.parent_user_id)
    if not parent:
        raise HTTPException(404, "Parent user not found")
    if not await db.get(Student, payload.student_id):
        raise HTTPException(404, "Student not found")

    existing = (await db.execute(
        select(StudentParentLink).where(
            StudentParentLink.parent_user_id == payload.parent_user_id,
            StudentParentLink.student_id == payload.student_id,
        )
    )).scalar_one_or_none()
    if existing:
        raise HTTPException(400, "This parent is already linked to the student")

    link = StudentParentLink(
        parent_user_id=payload.parent_user_id,
        student_id=payload.student_id,
        relationship_type=payload.relationship_type,
    )
    db.add(link)
    await db.commit()
    await db.refresh(link)
    return ParentLinkOut(
        id=link.id,
        parent_user_id=link.parent_user_id,
        student_id=link.student_id,
        relationship_type=link.relationship_type,
        parent_email=parent.email,
        student_name=(
            f"{(await db.get(Student, link.student_id)).first_name} "
            f"{(await db.get(Student, link.student_id)).last_name}"
        ).strip(),
    )


@router.delete("/parent-links/{link_id}", status_code=200, dependencies=[Depends(require_super_admin)])
async def delete_parent_link(link_id: int, db: AsyncSession = Depends(get_async_db)):
    link = await db.get(StudentParentLink, link_id)
    if not link:
        raise HTTPException(404, "Parent link not found")
    await db.delete(link)
    await db.commit()
    return {"status": "success", "message": "Parent-student link removed"}
