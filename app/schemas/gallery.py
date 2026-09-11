from pydantic import BaseModel, Field, StringConstraints
from datetime import datetime
from typing import Annotated, List, Optional

from app.models.gallery import MediaTypeEnum

NonBlankStr = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class AlbumCreate(BaseModel):
    title: NonBlankStr = Field(..., max_length=200)
    description: Optional[str] = None


class AlbumUpdate(BaseModel):
    title: Optional[str] = None
    description: Optional[str] = None


class YoutubeLinkPayload(BaseModel):
    youtube_url: str


class AssetResponse(BaseModel):
    id: int
    media_url: str
    media_type: MediaTypeEnum
    uploaded_at: datetime

    class Config:
        from_attributes = True


class AlbumResponse(BaseModel):
    id: int
    title: str
    description: Optional[str] = None
    created_at: datetime
    images: List[AssetResponse] = []
    videos: List[AssetResponse] = []

    class Config:
        from_attributes = True
