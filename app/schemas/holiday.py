from pydantic import BaseModel
from datetime import date
from typing import Optional


class HolidayCreate(BaseModel):
    academic_session_id: int
    title: str
    start_date: date
    end_date: Optional[date] = None


class HolidayUpdate(BaseModel):
    title: Optional[str] = None
    start_date: Optional[date] = None
    end_date: Optional[date] = None


class HolidayResponse(BaseModel):
    id: int
    academic_session_id: int
    title: str
    start_date: date
    end_date: date

    class Config:
        from_attributes = True
