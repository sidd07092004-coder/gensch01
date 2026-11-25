"""School notices / notifications broadcast to a target role."""
import enum
from datetime import datetime, date
from typing import Optional

from sqlalchemy import String, Integer, Text, DateTime, Date,func
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base


class NoticeTargetEnum(str, enum.Enum):
    ALL = "ALL"
    ADMIN = "ADMIN"
    TEACHER = "TEACHER"
    STUDENT = "STUDENT"
    PARENT = "PARENT"


class SystemNotice(Base):
    __tablename__ = "system_notices"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    target_role: Mapped[Optional[str]] = mapped_column(String(20), nullable=True)
    published_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.current_timestamp(), nullable=False
    )
    deactivation_date: Mapped[Optional[date]] = mapped_column(Date, nullable=True)
