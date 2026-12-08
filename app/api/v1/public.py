from typing import List, Optional
from fastapi import APIRouter, Depends, status
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select

from config.database import get_async_db
from app.models.holiday import Holiday, HolidayTargetEnum
from app.models.academic import AcademicSession
from app.schemas.holiday import HolidayResponse

router = APIRouter(tags=["Public / Common"])


@router.get("/holidays", response_model=List[HolidayResponse], status_code=status.HTTP_200_OK)
async def get_public_holidays(
    academic_session_id: Optional[int] = None,
    db: AsyncSession = Depends(get_async_db),
):
    if academic_session_id is None:
        # Default to the current academic session if one is flagged as current
        current = (
            await db.execute(select(AcademicSession).where(AcademicSession.is_current == True).limit(1))
        ).scalar_one_or_none()
        if current:
            academic_session_id = current.id

    query = select(Holiday).where(
        Holiday.applicable_to.in_(
            [HolidayTargetEnum.ALL.value, HolidayTargetEnum.STUDENT.value]
        )
    )
    if academic_session_id:
        query = query.where(Holiday.academic_session_id == academic_session_id)
    query = query.order_by(Holiday.start_date.asc())
    return (await db.execute(query)).scalars().all()
