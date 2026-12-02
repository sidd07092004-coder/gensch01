from pydantic import BaseModel, EmailStr, Field
from datetime import date, datetime
from typing import List, Optional

from app.models.user import GenderEnum, TeacherStatusEnum, RoleNameEnum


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
    email: EmailStr
    password: str = Field(..., min_length=8, max_length=1024)
    phone_number: Optional[str] = None
    employee_code: str
    first_name: str
    last_name: str
    gender: Optional[GenderEnum] = None
    date_of_birth: date
    joining_date: date
    leaving_date: Optional[date] = None
    qualification: Optional[str] = None
    base_salary: float = Field(0.0, ge=0)
    per_day_leave_deduction: Optional[float] = Field(None, ge=0)


class TeacherUpdate(BaseModel):
    email: Optional[EmailStr] = None
    phone_number: Optional[str] = None
    password: Optional[str] = Field(None, min_length=8, max_length=1024)
    first_name: Optional[str] = None
    last_name: Optional[str] = None
    gender: Optional[GenderEnum] = None
    date_of_birth: Optional[date] = None
    joining_date: Optional[date] = None
    leaving_date: Optional[date] = None
    qualification: Optional[str] = None
    base_salary: Optional[float] = Field(None, ge=0)
    per_day_leave_deduction: Optional[float] = Field(None, ge=0)
    status: Optional[TeacherStatusEnum] = None


class TeacherResponse(BaseModel):
    id: str
    employee_code: str
    first_name: str
    last_name: str
    gender: Optional[str] = None
    date_of_birth: date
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

    class Config:
        from_attributes = True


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