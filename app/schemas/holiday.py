from pydantic import BaseModel, Field, StringConstraints
from datetime import date
from typing import Annotated, Optional

from app.models.holiday import HolidayTargetEnum

NonBlankStr = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class HolidayCreate(BaseModel):
    academic_session_id: int
    title: NonBlankStr = Field(..., max_length=100)
    start_date: date
    end_date: Optional[date] = None
    applicable_to: HolidayTargetEnum = HolidayTargetEnum.ALL


class HolidayUpdate(BaseModel):
    title: Optional[str] = None
    start_date: Optional[date] = None
    end_date: Optional[date] = None
    applicable_to: Optional[HolidayTargetEnum] = None


class HolidayResponse(BaseModel):
    id: int
    academic_session_id: int
    title: str
    start_date: date
    end_date: date
    applicable_to: str = HolidayTargetEnum.ALL.value

    class Config:
        from_attributes = True