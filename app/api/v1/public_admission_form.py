import uuid
from datetime import date
from typing import Optional
from fastapi import APIRouter, Depends, status, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from config.database import get_async_db
from app.models.enrolment import StudentApplication, ApplicationStatusEnum
from app.models.academic import Class
from app.schemas.application import StudentApplicationResponse

router = APIRouter(prefix="/public/admissions", tags=["Public Admission Portal"])


class AdmissionApplicationPayload(BaseModel):
    applicant_name: str = Field(..., min_length=2, max_length=150)
    parent_phone: str = Field(..., min_length=10, max_length=20)
    applied_class_id: int
    date_of_birth: Optional[date] = None
    gender: Optional[str] = None
    father_name: Optional[str] = None
    mother_name: Optional[str] = None
    guardian_phone: Optional[str] = None
    address: Optional[str] = None
    email: Optional[str] = None


@router.post("/apply", response_model=StudentApplicationResponse, status_code=status.HTTP_201_CREATED)
async def submit_public_admission_form(
    payload: AdmissionApplicationPayload,
    db: AsyncSession = Depends(get_async_db),
):
    applied_class = await db.get(Class, payload.applied_class_id)
    if not applied_class:
        raise HTTPException(status_code=400, detail="Invalid class selected")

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
        email=payload.email,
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
