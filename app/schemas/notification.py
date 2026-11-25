from pydantic import BaseModel, Field, StringConstraints
from datetime import datetime,date
from typing import Annotated, Optional

from app.models.notification import NoticeTargetEnum

NonBlankStr = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class NoticeCreate(BaseModel):
    title: NonBlankStr = Field(..., max_length=200)
    content: NonBlankStr
    target_role: Optional[NoticeTargetEnum] = NoticeTargetEnum.ALL
    deactivation_date: Optional[date] = None

class NoticeUpdate(BaseModel):
    title: Optional[str] = None
    content: Optional[str] = None
    target_role: Optional[NoticeTargetEnum] = None
    deactivation_date: Optional[date] = None

class NoticeResponse(BaseModel):
    id: int
    title: str
    content: str
    target_role: Optional[str] = None
    published_at: datetime
    deactivation_date: Optional[date] = None

    class Config:
        from_attributes = True
