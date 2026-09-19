from datetime import date, datetime, timedelta, timezone
from typing import Optional
from fastapi import APIRouter, Depends, status, HTTPException
from pydantic import BaseModel, EmailStr, Field, field_validator
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from config.database import get_async_db
from app.api.rate_limit import rate_limit
from app.models.enrolment import StudentApplication, ApplicationStatusEnum
from app.models.academic import Class
from app.schemas.application import StudentApplicationResponse

router = APIRouter(prefix="/public/admissions", tags=["Public Admission Portal"])

# Applications from the same contact within this window are rejected to stop
# scripted re-submission abuse (in-memory dedupe is complemented by the DB
# rows themselves; a schema-level throttle table would be the clean fix).
DEDUPE_WINDOW_HOURS = 24


class AdmissionApplicationPayload(BaseModel):
    applicant_name: str = Field(..., min_length=2, max_length=150)
    parent_phone: str = Field(..., min_length=10, max_length=20)
    applied_class_id: int
    date_of_birth: Optional[date] = None
    gender: Optional[str] = Field(None, max_length=15)
    father_name: Optional[str] = Field(None, max_length=100)
    mother_name: Optional[str] = Field(None, max_length=100)
    guardian_phone: Optional[str] = Field(None, min_length=10, max_length=20)
    address: Optional[str] = Field(None, max_length=2000)
    email: Optional[EmailStr] = Field(None, max_length=255)

    @field_validator("gender")
    @classmethod
    def _validate_gender(cls, v: Optional[str]) -> Optional[str]:
        if v is not None:
            if v not in {"Male", "Female", "Other"}:
                raise ValueError("gender must be one of Male, Female, Other")
        return v

    @field_validator("date_of_birth")
    @classmethod
    def _validate_date_of_birth(cls, v: Optional[date]) -> Optional[date]:
        if v is not None:
            today = date.today()
            if v > today:
                raise ValueError("date_of_birth cannot be in the future")
            if v < today.replace(year=today.year - 100):
                raise ValueError("date_of_birth is out of range")
        return v


@router.post(
    "/apply",
    response_model=StudentApplicationResponse,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(rate_limit(5, 60, scope="admission_apply"))],
)
async def submit_public_admission_form(
    payload: AdmissionApplicationPayload,
    db: AsyncSession = Depends(get_async_db),
):
    applied_class = await db.get(Class, payload.applied_class_id)
    if not applied_class:
        raise HTTPException(status_code=400, detail="Invalid class selected")

    # Dedupe: block repeat submissions from the same contact inside the window.
    since = datetime.now(timezone.utc) - timedelta(hours=DEDUPE_WINDOW_HOURS)
    dup_query = select(StudentApplication).where(
        StudentApplication.applied_at >= since,
        StudentApplication.status.notin_(
            [ApplicationStatusEnum.REJECTED.value, ApplicationStatusEnum.WITHDRAWN.value]
        ),
    )
    if payload.email:
        dup_query = dup_query.where(StudentApplication.email == payload.email.lower())
    else:
        dup_query = dup_query.where(StudentApplication.parent_phone == payload.parent_phone)

    existing = (await db.execute(dup_query.limit(1))).scalar_one_or_none()
    if existing:
        raise HTTPException(
            status_code=409,
            detail=(
                f"An application from this {'email' if payload.email else 'phone number'} "
                "was already submitted recently. Please contact the school office."
            ),
        )

    application = StudentApplication(
        applicant_name=payload.applicant_name,
        parent_phone=payload.parent_phone,
        applied_class_id=payload.applied_class_id,
        date_of_birth=payload.date_of_birth,
        gender=payload.gender,
        father_name=payload.father_name,
        mother_name=payload.mother_name,
        guardian_phone=payload.guardian_phone,
        address=payload.address,
        email=payload.email.lower() if payload.email else None,
        status=ApplicationStatusEnum.APPLIED.value,
    )
    db.add(application)
    await db.commit()
    await db.refresh(application)

    return StudentApplicationResponse(
        id=str(application.id),
        applicant_name=application.applicant_name,
        parent_phone=application.parent_phone,
        applied_class_id=application.applied_class_id,
        status=application.status,
        applied_at=application.applied_at,
    )