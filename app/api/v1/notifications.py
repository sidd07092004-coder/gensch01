from datetime import date
from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, or_

from config.database import get_async_db
from app.models.notification import SystemNotice, NoticeTargetEnum
from app.schemas.notification import NoticeResponse

router = APIRouter(prefix="/notifications", tags=["Notification Engine"])

def _not_expired_filter():
    today = date.today()
    return or_(
        SystemNotice.deactivation_date.is_(None),
        SystemNotice.deactivation_date >= today,
    )

@router.get("/active", response_model=list[NoticeResponse])
async def get_active_notices(
    target_role: str = "ALL",
    db: AsyncSession = Depends(get_async_db),
):
    query = select(SystemNotice).where(_not_expired_filter())
    if target_role:
        query = query.where(
            SystemNotice.target_role.in_([target_role, NoticeTargetEnum.ALL.value])
        )
    query = query.order_by(SystemNotice.id.desc())
    return (await db.execute(query)).scalars().all()


@router.get("/role/{role}", response_model=list[NoticeResponse])
async def get_notices_for_role(role: str, db: AsyncSession = Depends(get_async_db)):
    query = (
        select(SystemNotice)
        .where(
            _not_expired_filter(),
            SystemNotice.target_role.in_([role.upper(), NoticeTargetEnum.ALL.value]),
        )
        .order_by(SystemNotice.id.desc())
    )
    return (await db.execute(query)).scalars().all()