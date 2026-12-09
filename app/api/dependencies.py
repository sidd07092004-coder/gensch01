from fastapi import Depends, HTTPException, status
from fastapi.security import APIKeyHeader
from jose import jwt, JWTError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select
from sqlalchemy.orm import selectinload

from config.database import get_async_db
from app.models.user import (
    User,
    Role,
    Teacher,
    RoleNameEnum,
    PermissionCode,
    StaffTypeEnum,
    TeacherStatusEnum,
)
from config.settings import SECRET_KEY, JWT_ALGORITHM

oauth2_scheme = APIKeyHeader(name="Authorization", auto_error=False)

# Reject non-Bearer auth schemes crisply while still accepting a plain token
# (the frontend historically sends both "Bearer <jwt>" and a raw "<jwt>").
# A raw JWT payload always starts with the header's base64url (letters/digits
# and '-', '_', '.'), so it can never collide with a real scheme keyword.
_DISALLOWED_AUTH_SCHEMES = ("basic", "digest", "negotiate", "ntlm")


def _extract_bearer_token(header_value: str) -> str:
    """Normalize an Authorization header into a raw token.

    Accepts "Bearer <token>" (any case) and a bare "<token>" for backward
    compatibility.  Explicitly rejects other auth schemes and empty tokens.
    """
    parts = header_value.split(None, 1)
    if len(parts) == 2:
        scheme, rest = parts[0], parts[1].strip()
        if scheme.lower() == "bearer":
            return rest
        if scheme.lower() in _DISALLOWED_AUTH_SCHEMES:
            return ""
        # Unknown scheme prefix (e.g. "Foo abc") — treat the whole value as a
        # token so the JWT decode below decides; this keeps raw-token support.
    return header_value.strip()


async def get_current_user(
    token: str = Depends(oauth2_scheme),
    db: AsyncSession = Depends(get_async_db),
) -> User:
    credentials_exception = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Could not validate credentials",
        headers={"WWW-Authenticate": "Bearer"},
    )
    if not token:
        raise credentials_exception
    token = _extract_bearer_token(token)
    if not token:
        raise credentials_exception

    try:
        # python-jose verifies the signature against `algorithms` and validates
        # the `exp` claim when present. `require_exp=True` hardens issuance so
        # tokens without an expiry are rejected outright.
        payload = jwt.decode(
            token,
            SECRET_KEY,
            algorithms=[JWT_ALGORITHM],
            options={"require_exp": True, "verify_exp": True},
        )
        user_id: str = payload.get("sub")
        if user_id is None:
            raise credentials_exception
    except JWTError:
        raise credentials_exception

    query = (
        select(User)
        .options(selectinload(User.roles).selectinload(Role.permissions))
        .where(User.id == user_id)
    )
    user = (await db.execute(query)).scalars().unique().one_or_none()
    if user is None or not user.is_active:
        raise credentials_exception
    return user


def _has_role(user: User, role: RoleNameEnum) -> bool:
    role_names = {r.role_name for r in user.roles}
    return role.value in role_names


def _role_names(user: User) -> set:
    return {r.role_name for r in user.roles}


def _granted_permission_codes(user: User, db: AsyncSession | None = None) -> set:
    """Return the set of permission codes the user's roles grant.

    The system ADMIN / SUPER_ADMIN roles implicitly grant every permission.
    A role holding the ``*`` wildcard permission also grants everything.
    """
    codes: set = set()
    for role in user.roles:
        if role.role_name in (RoleNameEnum.ADMIN.value, RoleNameEnum.SUPER_ADMIN.value):
            codes.add(PermissionCode.ALL.value)
        for perm in role.permissions:
            codes.add(perm.permission_code)
    return codes


def user_has_permission(user: User, permission: str) -> bool:
    """Non-async helper: is the user allowed to perform `permission`?"""
    codes = _granted_permission_codes(user)
    return PermissionCode.ALL.value in codes or permission in codes


def user_has_any_staff_access(user: User) -> bool:
    """True if the user is any kind of privileged staff (system admin OR a
    role that has been granted at least one permission)."""
    if _has_role(user, RoleNameEnum.ADMIN) or _has_role(user, RoleNameEnum.SUPER_ADMIN):
        return True
    return len(_granted_permission_codes(user)) > 0


def user_is_system_admin(user: User) -> bool:
    """True if the user holds the system ADMIN or SUPER_ADMIN role."""
    return _has_role(user, RoleNameEnum.ADMIN) or _has_role(user, RoleNameEnum.SUPER_ADMIN)


def user_is_super_admin(user: User) -> bool:
    """True only when the user holds the SUPER_ADMIN role (not plain ADMIN)."""
    return _has_role(user, RoleNameEnum.SUPER_ADMIN)


def require_permission(permission: str):
    """Dependency factory: require the caller to hold `permission`.

    Grants access to system admins and to any role (custom staff) that has
    been granted the permission (or the ``*`` wildcard).
    """
    async def _dependency(user: User = Depends(get_current_user)):
        if not user_has_permission(user, permission):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Missing permission: {permission}",
            )
        return user
    return _dependency


async def require_any_staff(user: User = Depends(get_current_user)):
    """Gate the admin workspace: any privileged staff member may reach the
    console, but individual endpoints enforce granular permissions."""
    if not user_has_any_staff_access(user):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You do not have administrative access",
        )
    return user


async def require_role(*allowed_roles: RoleNameEnum):
    async def _dependency(user: User = Depends(get_current_user)):
        if not any(_has_role(user, r) for r in allowed_roles):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="You do not have the required permissions",
            )
        return user
    return _dependency


async def require_admin(user: User = Depends(get_current_user)):
    if not (_has_role(user, RoleNameEnum.ADMIN) or _has_role(user, RoleNameEnum.SUPER_ADMIN)):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You do not have the required administrative permissions",
        )
    return user


async def require_super_admin(user: User = Depends(get_current_user)):
    """Strict gate: only SUPER_ADMIN may pass (plain ADMIN is denied).

    Reserved for access-control / role-governance routes where granting
    another user the SUPER_ADMIN (or system) role must not be performable
    by a regular administrator.
    """
    if not _has_role(user, RoleNameEnum.SUPER_ADMIN):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You do not have the required administrative permissions",
        )
    return user


async def require_teacher(user: User = Depends(get_current_user)):
    if not _has_role(user, RoleNameEnum.TEACHER):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access Denied",
        )
    return user


async def require_teaching_staff(
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_async_db),
) -> User:
    """Require TEACHER role AND an active TEACHING employee profile."""
    if not _has_role(user, RoleNameEnum.TEACHER):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access Denied",
        )
    teacher = await db.get(Teacher, str(user.id))
    if not teacher:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Teacher profile not found for account",
        )
    if teacher.staff_type != StaffTypeEnum.TEACHING.value:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access Denied. Teaching staff classification required.",
        )
    if teacher.status != TeacherStatusEnum.ACTIVE:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access Denied. Employee profile is not active.",
        )
    return user


async def require_staff_profile(
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_async_db),
) -> Teacher:
    """Resolve and verify an active employee profile (TEACHING or NON_TEACHING) from the authenticated user."""
    if _has_role(user, RoleNameEnum.PARENT) or _has_role(user, RoleNameEnum.STUDENT):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access Denied. Employee profile required.",
        )
    teacher = (
        await db.execute(
            select(Teacher)
            .options(selectinload(Teacher.user).selectinload(User.roles))
            .where(Teacher.id == str(user.id))
        )
    ).scalar_one_or_none()
    if not teacher:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access Denied. Employee profile not found for account.",
        )
    if teacher.staff_type not in (StaffTypeEnum.TEACHING.value, StaffTypeEnum.NON_TEACHING.value):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access Denied. Invalid employee classification.",
        )
    if teacher.status != TeacherStatusEnum.ACTIVE:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access Denied. Employee profile is not active.",
        )
    return teacher


async def require_student(user: User = Depends(get_current_user)):
    if not _has_role(user, RoleNameEnum.STUDENT):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access Denied",
        )
    return user


async def require_parent(user: User = Depends(get_current_user)):
    if not _has_role(user, RoleNameEnum.PARENT):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access Denied",
        )
    return user
