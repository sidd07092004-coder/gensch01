from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select

from config.database import get_async_db
from app.models.notification import SystemNotice, NoticeTargetEnum
from app.schemas.notification import NoticeResponse

router = APIRouter(prefix="/notifications", tags=["Notification Engine"])


@router.get("/active", response_model=list[NoticeResponse])
async def get_active_notices(
    target_role: str = "ALL",
    db: AsyncSession = Depends(get_async_db),
):
    query = select(SystemNotice)
    if target_role:
        query = query.where(
            SystemNotice.target_role.in_([target_role, NoticeTargetEnum.ALL.value])
        )
    query = query.order_by(SystemNotice.id.desc())
    return (await db.execute(query)).scalars().all()


@router.get("/role/{role}", response_model=list[NoticeResponse])
async def get_notices_for_role(role: str, db: AsyncSession = Depends(get_async_db)):
    query = select(SystemNotice).where(
        SystemNotice.target_role.in_([role.upper(), NoticeTargetEnum.ALL.value])
    ).order_by(SystemNotice.id.desc())
    return (await db.execute(query)).scalars().all()
