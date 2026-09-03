import os
from typing import AsyncGenerator
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker, AsyncSession

# DATABASE_URL is loaded via config/settings.py (which validates it on first
# import).  We read it directly from os.environ here to avoid circular
# imports, but the startup check in main.py guarantees it is set.
from dotenv import load_dotenv
load_dotenv()

DATABASE_URL = os.environ.get("DATABASE_URL")

engine = create_async_engine(DATABASE_URL, echo=False, future=True)

async_session_local = async_sessionmaker(
    bind=engine,
    class_=AsyncSession,
    expire_on_commit=False,
)


async def get_async_db() -> AsyncGenerator[AsyncSession, None]:
    """FastAPI dynamic dependency injector yielding database session instances."""
    async with async_session_local() as session:
        yield session
