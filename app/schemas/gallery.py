from pydantic import BaseModel
from datetime import datetime
from typing import List, Optional

from app.models.gallery import MediaTypeEnum


class AlbumCreate(BaseModel):
    title: str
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
