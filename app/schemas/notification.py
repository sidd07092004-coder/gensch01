from pydantic import BaseModel
from datetime import datetime
from typing import Optional

from app.models.notification import NoticeTargetEnum


class NoticeCreate(BaseModel):
    title: str
    content: str
    target_role: Optional[NoticeTargetEnum] = NoticeTargetEnum.ALL


class NoticeUpdate(BaseModel):
    title: Optional[str] = None
    content: Optional[str] = None
    target_role: Optional[NoticeTargetEnum] = None


class NoticeResponse(BaseModel):
    id: int
    title: str
    content: str
    target_role: Optional[str] = None
    published_at: datetime

    class Config:
        from_attributes = True
