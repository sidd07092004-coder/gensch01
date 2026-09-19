from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select
from typing import List, Optional

from config.database import get_async_db
from app.api.rate_limit import rate_limit
from app.models.gallery import GalleryAlbum, GalleryAsset, MediaTypeEnum
from app.schemas.gallery import AlbumResponse, AssetResponse

public_router = APIRouter(prefix="/gallery", tags=["Public Gallery Portal"])


@public_router.get(
    "/public",
    response_model=List[AlbumResponse],
    dependencies=[Depends(rate_limit(120, 60, scope="gallery_public"))],
)
async def get_visitor_gallery_feed(
    limit: int = Query(10, ge=1, le=50),
    offset: int = Query(0, ge=0),
    db: AsyncSession = Depends(get_async_db),
):
    query = select(GalleryAlbum).order_by(GalleryAlbum.created_at.desc()).limit(limit).offset(offset)
    albums = (await db.execute(query)).scalars().all()

    response_payload = []
    for album in albums:
        assets = (
            await db.execute(select(GalleryAsset).where(GalleryAsset.album_id == album.id))
        ).scalars().all()
        images = [
            AssetResponse(id=a.id, media_url=a.media_url, media_type=a.media_type, uploaded_at=a.uploaded_at)
            for a in assets if a.media_type == MediaTypeEnum.IMAGE.value
        ]
        videos = [
            AssetResponse(id=a.id, media_url=a.media_url, media_type=a.media_type, uploaded_at=a.uploaded_at)
            for a in assets if a.media_type == MediaTypeEnum.VIDEO.value
        ]
        response_payload.append(
            AlbumResponse(
                id=album.id,
                title=album.title,
                description=album.description,
                created_at=album.created_at,
                images=images,
                videos=videos,
            )
        )
    return response_payload
