from pydantic import BaseModel, EmailStr, Field, model_validator
from datetime import date, datetime
from typing import List, Optional
from uuid import UUID

from app.models.user import GenderEnum, TeacherStatusEnum, RoleNameEnum, StaffTypeEnum


class RoleOut(BaseModel):
    id: int
    role_name: str

    class Config:
        from_attributes = True


class UserOut(BaseModel):
    id: str
    email: str
    phone_number: Optional[str] = None
    profile_photo_url: Optional[str] = None
    id_document_url: Optional[str] = None
    is_active: bool
    roles: List[RoleOut] = []

    class Config:
        from_attributes = True


class AdminCreate(BaseModel):
    email: EmailStr
    password: str = Field(..., min_length=8, max_length=1024)
    phone_number: Optional[str] = None
    first_name: str
    last_name: str
    designation: Optional[str] = None


class AdminResponse(BaseModel):
    id: str
    first_name: str
    last_name: str
    designation: Optional[str] = None
    email: Optional[str] = None
    phone_number: Optional[str] = None
    profile_photo_url: Optional[str] = None
    id_document_url: Optional[str] = None
    is_active: bool

    class Config:
        from_attributes = True


class AdminUpdate(BaseModel):
    first_name: Optional[str] = None
    last_name: Optional[str] = None
    designation: Optional[str] = None
    email: Optional[EmailStr] = None
    phone_number: Optional[str] = None
    password: Optional[str] = Field(None, min_length=8, max_length=1024)


class TeacherCreate(BaseModel):
    email: Optional[EmailStr] = None
    password: Optional[str] = Field(None, min_length=8, max_length=1024)
    phone_number: Optional[str] = None
    employee_code: str = Field(..., min_length=1, max_length=50)
    staff_type: StaffTypeEnum = StaffTypeEnum.TEACHING
    designation: Optional[str] = Field(None, max_length=100)
    login_enabled: bool = True
    first_name: str = Field(..., min_length=1, max_length=100)
    last_name: Optional[str] = Field(None, max_length=100)
    gender: Optional[GenderEnum] = None
    date_of_birth: Optional[date] = None
    joining_date: date
    leaving_date: Optional[date] = None
    qualification: Optional[str] = Field(None, max_length=150)
    base_salary: float = Field(0.0, ge=0)
    per_day_leave_deduction: Optional[float] = Field(None, ge=0)
    role_ids: Optional[List[int]] = None

    @model_validator(mode="after")
    def _validate_login_requirements(self):
        if self.login_enabled:
            if not self.email:
                raise ValueError("email is required when login_enabled is true")
            if not self.password:
                raise ValueError("password is required when login_enabled is true")
        return self


class TeacherLinkExistingCreate(BaseModel):
    user_id: UUID
    employee_code: str = Field(..., min_length=1, max_length=50)
    staff_type: StaffTypeEnum = StaffTypeEnum.NON_TEACHING
    designation: Optional[str] = Field(None, max_length=100)
    first_name: str = Field(..., min_length=1, max_length=100)
    last_name: Optional[str] = Field(None, max_length=100)
    gender: Optional[GenderEnum] = None
    date_of_birth: Optional[date] = None
    joining_date: date
    leaving_date: Optional[date] = None
    qualification: Optional[str] = Field(None, max_length=150)
    base_salary: float = Field(0.0, ge=0)
    per_day_leave_deduction: Optional[float] = Field(None, ge=0)
    role_ids: Optional[List[int]] = None


class TeacherUpdate(BaseModel):
    email: Optional[EmailStr] = None
    phone_number: Optional[str] = None
    password: Optional[str] = Field(None, min_length=8, max_length=1024)
    staff_type: Optional[StaffTypeEnum] = None
    designation: Optional[str] = Field(None, max_length=100)
    login_enabled: Optional[bool] = None
    role_ids: Optional[List[int]] = None
    first_name: Optional[str] = Field(None, min_length=1, max_length=100)
    last_name: Optional[str] = Field(None, max_length=100)
    gender: Optional[GenderEnum] = None
    date_of_birth: Optional[date] = None
    joining_date: Optional[date] = None
    leaving_date: Optional[date] = None
    qualification: Optional[str] = Field(None, max_length=150)
    base_salary: Optional[float] = Field(None, ge=0)
    per_day_leave_deduction: Optional[float] = Field(None, ge=0)
    status: Optional[TeacherStatusEnum] = None


class TeacherResponse(BaseModel):
    id: str
    employee_code: str
    staff_type: StaffTypeEnum = StaffTypeEnum.TEACHING
    designation: Optional[str] = None
    first_name: str
    last_name: Optional[str] = None
    gender: Optional[str] = None
    date_of_birth: Optional[date] = None
    joining_date: date
    leaving_date: Optional[date] = None
    qualification: Optional[str] = None
    base_salary: float
    per_day_leave_deduction: Optional[float] = None
    status: TeacherStatusEnum
    unpaid_salary_balance: float
    email: Optional[str] = None
    phone_number: Optional[str] = None
    profile_photo_url: Optional[str] = None
    id_document_url: Optional[str] = None
    qualification_document_url: Optional[str] = None
    is_active: bool
    roles: List[str] = []

    class Config:
        from_attributes = True


def format_full_name(first_name: str, last_name: Optional[str] = None) -> str:
    """Format a person's full name safely when last_name is null or blank."""
    clean_last = last_name.strip() if isinstance(last_name, str) and last_name.strip() else ""
    return f"{first_name.strip()} {clean_last}".strip()


def build_teacher_response(teacher: object, user: Optional[object]) -> TeacherResponse:
    """Serialize a Teacher ORM instance and linked User into TeacherResponse."""
    raw_roles = getattr(user, "roles", None) if user else None
    role_names = sorted(
        {r.role_name if hasattr(r, "role_name") else str(r) for r in (raw_roles or [])}
    )
    return TeacherResponse(
        id=str(teacher.id),
        employee_code=teacher.employee_code,
        staff_type=getattr(teacher, "staff_type", StaffTypeEnum.TEACHING),
        designation=getattr(teacher, "designation", None),
        first_name=teacher.first_name,
        last_name=teacher.last_name,
        gender=teacher.gender,
        date_of_birth=teacher.date_of_birth,
        joining_date=teacher.joining_date,
        leaving_date=teacher.leaving_date,
        qualification=teacher.qualification,
        profile_photo_url=teacher.profile_photo_url,
        id_document_url=teacher.id_document_url,
        qualification_document_url=teacher.qualification_document_url,
        base_salary=float(teacher.base_salary),
        per_day_leave_deduction=(
            float(teacher.per_day_leave_deduction)
            if teacher.per_day_leave_deduction is not None
            else None
        ),
        status=teacher.status,
        unpaid_salary_balance=float(teacher.unpaid_salary_balance or 0),
        email=user.email if user else None,
        phone_number=user.phone_number if user else None,
        is_active=user.is_active if user else False,
        roles=role_names,
    )


class StudentCreate(BaseModel):
    first_name: str
    last_name: Optional[str] = None
    date_of_birth: date
    gender: GenderEnum
    father_name: Optional[str] = None
    mother_name: Optional[str] = None
    guardian_phone: str
    secondary_phone: Optional[str] = None
    address: str
    admission_date: date
    email: Optional[EmailStr] = None
    password: Optional[str] = Field(None, min_length=8, max_length=1024)
    phone_number: Optional[str] = None


class StudentUpdate(BaseModel):
    first_name: Optional[str] = None
    last_name: Optional[str] = None
    date_of_birth: Optional[date] = None
    gender: Optional[GenderEnum] = None
    father_name: Optional[str] = None
    mother_name: Optional[str] = None
    guardian_phone: Optional[str] = None
    secondary_phone: Optional[str] = None
    phone_number: Optional[str] = None
    address: Optional[str] = None
    email: Optional[EmailStr] = None
    password: Optional[str] = Field(None, min_length=8, max_length=1024)


class StudentResponse(BaseModel):
    id: str
    admission_number: str
    first_name: str
    last_name: Optional[str] = None
    date_of_birth: date
    gender: Optional[str] = None
    father_name: Optional[str] = None
    mother_name: Optional[str] = None
    guardian_phone: str
    secondary_phone: Optional[str] = None
    email: Optional[str] = None
    address: str
    admission_date: date
    outstanding_balance: float = 0.0
    profile_photo_url: Optional[str] = None
    id_document_url: Optional[str] = None
    birth_certificate_url: Optional[str] = None
    has_login: bool = False

    class Config:
        from_attributes = True