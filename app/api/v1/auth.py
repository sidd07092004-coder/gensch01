from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, or_
from app.schemas.auth import LoginRequest, TokenResponse
from config.database import get_async_db
from app.models.user import User, Admin, Teacher, Student
from app.api.rate_limit import rate_limit
import jwt
from datetime import datetime, timedelta
from app.api.dependencies import get_current_user, _granted_permission_codes
from app.models.user import PermissionCode
from config.settings import SECRET_KEY, JWT_ALGORITHM, JWT_EXPIRY_HOURS
from config.security import (
    verify_password,
    hash_password,
    get_rsa_public_key_pem,
    resolve_incoming_password,
    validate_password_strength,
)
from app.api.dependencies import get_current_user
from app.schemas.auth import LoginRequest, TokenResponse, ChangePasswordRequest
router = APIRouter(prefix="/auth", tags=["Authentication Engine"])

# Pre-computed bcrypt hash of a random value. When the submitted username does
# not match any account we still run a full bcrypt verify against this hash so
# the "unknown user" and "wrong password" paths take the same time (mitigates
# user enumeration via response timing).
_DUMMY_PASSWORD_HASH = hash_password("timing-equalizer-unknown-user")

@router.get("/public-key")
async def get_auth_public_key():
    return {"algorithm": "RSA-OAEP-SHA256", "public_key": get_rsa_public_key_pem()}

def create_access_token(data: dict, expires_delta: timedelta) -> str:
    to_encode = data.copy()
    expire = datetime.utcnow() + expires_delta
    to_encode.update({"exp": expire})
    return jwt.encode(to_encode, SECRET_KEY, algorithm=JWT_ALGORITHM)

def _resolve_primary_role(user: User) -> str:
    """Resolve the most specific role granted to the user.

    System ADMIN/SUPER_ADMIN resolve to ADMIN. Custom staff roles (created by
    the super admin, e.g. FEE_ADMIN) resolve to their own role name so the
    frontend can route limited staff to the (permission-gated) admin console.
    Falls back through TEACHER / STUDENT / PARENT.
    """
    from app.models.user import RoleNameEnum

    role_names = {r.role_name for r in user.roles}
    if RoleNameEnum.SUPER_ADMIN.value in role_names or RoleNameEnum.ADMIN.value in role_names:
        return RoleNameEnum.ADMIN.value
    if RoleNameEnum.TEACHER.value in role_names:
        return RoleNameEnum.TEACHER.value
    if RoleNameEnum.STUDENT.value in role_names:
        return RoleNameEnum.STUDENT.value
    if RoleNameEnum.PARENT.value in role_names:
        return RoleNameEnum.PARENT.value
    custom = [r.role_name for r in user.roles if r.role_name not in {
        RoleNameEnum.ADMIN.value, RoleNameEnum.SUPER_ADMIN.value,
        RoleNameEnum.TEACHER.value, RoleNameEnum.STUDENT.value, RoleNameEnum.PARENT.value,
    }]
    if custom:
        return custom[0]
    return "unknown"


@router.post("/login", response_model=TokenResponse, dependencies=[Depends(rate_limit(10, 60, scope="login"))])
async def login(payload: LoginRequest, db: AsyncSession = Depends(get_async_db)):
    username = payload.username.strip()
    try:
        plain_password = resolve_incoming_password(payload.password)
    except ValueError:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid encrypted credential payload. Refresh and try again.",
        )

    user_query = select(User).where(
        or_(User.email == username, User.phone_number == username)
    )
    user = (await db.execute(user_query)).scalar_one_or_none()

    # Always run a bcrypt verify — against the real hash when the account
    # exists and is active, otherwise against the dummy hash — so the timing
    # and the 401 response are indistinguishable for both failure modes.
    password_hash = user.password_hash if (user and user.is_active) else _DUMMY_PASSWORD_HASH
    password_ok = verify_password(plain_password, password_hash)
    if not user or not user.is_active or not password_ok:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid credentials",
        )

    role = _resolve_primary_role(user)
    token = create_access_token(
        {"sub": str(user.id), "role": role},
        timedelta(hours=JWT_EXPIRY_HOURS),
    )
    return {"access_token": token, "token_type": "bearer", "role": role}

@router.post("/change-password", status_code=status.HTTP_200_OK, dependencies=[Depends(rate_limit(10, 60, scope="change_password"))])
async def change_password(
    payload: ChangePasswordRequest,
    db: AsyncSession = Depends(get_async_db),
    current_user: User = Depends(get_current_user),
):
    try:
        plain_old = resolve_incoming_password(payload.old_password)
        plain_new = resolve_incoming_password(payload.new_password)
    except ValueError:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid encrypted credential payload. Refresh and try again.",
        )

    if not verify_password(plain_old, current_user.password_hash):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Current password is incorrect",
        )

    if verify_password(plain_new, current_user.password_hash):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="New password must be different from the current password",
        )

    validate_password_strength(plain_new)

    current_user.password_hash = hash_password(plain_new)
    await db.commit()

    return {"status": "success", "message": "Password updated successfully"}

@router.get("/me/permissions")
async def get_my_roles_and_permissions(user: User = Depends(get_current_user)):
    """Return the authenticated user's assigned roles and effective permission codes."""
    effective_codes = sorted(_granted_permission_codes(user))
    is_wildcard = PermissionCode.ALL.value in effective_codes
    return {
        "user_id": str(user.id),
        "email": user.email,
        "primary_role": _resolve_primary_role(user),
        "has_all_permissions": is_wildcard,
        "roles": [
            {
                "id": r.id,
                "role_name": r.role_name,
                "role_label": r.role_label,
                "is_system": r.is_system,
                "permissions": [
                    {
                        "id": p.id,
                        "permission_code": p.permission_code,
                        "permission_name": p.permission_name,
                        "category": p.category,
                    }
                    for p in r.permissions
                ],
            }
            for r in user.roles
        ],
        "permissions": effective_codes,
    }