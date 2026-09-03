from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, or_
from app.schemas.auth import LoginRequest, TokenResponse
from config.database import get_async_db
from config.security import verify_password
from app.models.user import User, Admin, Teacher, Student
import jwt
from datetime import datetime, timedelta

from config.settings import SECRET_KEY, JWT_ALGORITHM, JWT_EXPIRY_HOURS

router = APIRouter(prefix="/auth", tags=["Authentication Engine"])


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


@router.post("/login", response_model=TokenResponse)
async def login(payload: LoginRequest, db: AsyncSession = Depends(get_async_db)):
    username = payload.username.strip()

    user_query = select(User).where(
        or_(User.email == username, User.phone_number == username)
    )
    user = (await db.execute(user_query)).scalar_one_or_none()

    if not user or not user.is_active:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid credentials",
        )

    if not verify_password(payload.password, user.password_hash):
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
