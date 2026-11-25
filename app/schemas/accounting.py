from pydantic import BaseModel, Field, field_validator
from typing import Optional, List
from datetime import date
from uuid import UUID as _UUID

from app.models.accounting import (
    FeeStatusEnum,
    AdjustmentTypeEnum,
    PaymentModeEnum,
    SalaryTransactionTypeEnum,
)


# --- Fee structure ---

class FeeStructureCreate(BaseModel):
    class_section_id: int
    tuition_fee: float = Field(0.0, ge=0)
    development_fee: float = Field(0.0, ge=0)
    other_charges: float = Field(0.0, ge=0)


class FeeStructureUpdate(BaseModel):
    tuition_fee: Optional[float] = Field(None, ge=0)
    development_fee: Optional[float] = Field(None, ge=0)
    other_charges: Optional[float] = Field(None, ge=0)


class FeeStructureResponse(BaseModel):
    id: int
    class_section_id: int
    tuition_fee: float
    development_fee: float
    other_charges: float
    total_monthly: float = 0.0

    class Config:
        from_attributes = True


# --- Monthly fee status ---

class MonthlyFeeStatusResponse(BaseModel):
    id: int
    enrollment_id: int
    student_id: str
    student_name: str
    class_name: Optional[str] = None
    section_name: Optional[str] = None
    roll_number: int
    month_year: date
    total_due: float
    total_paid: float
    status: FeeStatusEnum

    class Config:
        from_attributes = True


class FeePaymentRequest(BaseModel):
    amount_paid: float = Field(..., gt=0)
    remarks: Optional[str] = None
    payment_mode: PaymentModeEnum = PaymentModeEnum.CASH


# --- Fee receipt ---

class FeeReceiptResponse(BaseModel):
    id: int
    receipt_number: str
    enrollment_id: int
    fee_status_id: int
    student_id: str
    student_name: Optional[str] = None
    month_year: date
    amount_paid: float
    payment_mode: str
    remarks: Optional[str] = None
    collected_by: Optional[str] = None
    payment_date: date
    created_at: Optional[str] = None

    class Config:
        from_attributes = True


# --- Fee adjustments (ledger) ---

class FeeAdjustmentRequest(BaseModel):
    enrollment_id: int
    adjustment_type: AdjustmentTypeEnum
    amount: float = Field(..., gt=0)
    reason: str


class FeeAdjustmentUpdate(BaseModel):
    adjustment_type: Optional[AdjustmentTypeEnum] = None
    amount: Optional[float] = Field(None, gt=0)
    reason: Optional[str] = None
    applied_date: Optional[date] = None


class FeeAdjustmentResponse(BaseModel):
    id: int
    enrollment_id: int
    adjustment_type: str
    amount: float
    reason: str
    applied_date: date

    class Config:
        from_attributes = True


# --- Teacher salary ledger ---

class SalaryPayoutRequest(BaseModel):
    teacher_id: str
    amount: float = Field(..., gt=0)
    transaction_date: date
    description: Optional[str] = None


class SalaryAdjustmentRequest(BaseModel):
    teacher_id: str
    transaction_type: SalaryTransactionTypeEnum  # BONUS / DEDUCTION / CREDIT_BASE
    amount: float = Field(..., gt=0)
    transaction_date: date
    description: Optional[str] = None


class SalaryLedgerEntryResponse(BaseModel):
    id: int
    teacher_id: str
    transaction_type: str
    amount: float
    transaction_date: date
    description: Optional[str] = None

    class Config:
        from_attributes = True


class TeacherSalaryStatusResponse(BaseModel):
    teacher_id: str
    teacher_name: str
    employee_code: str
    base_salary: float
    unpaid_salary_balance: float

    class Config:
        from_attributes = True


class SalaryHistoryResponse(BaseModel):
    id: int
    teacher_id: str
    pay_period_end: date
    gross_salary: float
    total_deductions: float
    net_salary: float
    payout_status: str

    class Config:
        from_attributes = True

class TeacherMySalarySummaryResponse(BaseModel):
    teacher_id: str
    employee_code: str
    teacher_name: str
    base_salary: float
    per_day_leave_deduction: Optional[float] = None
    unpaid_salary_balance: float
    total_credited: float
    total_deductions: float
    total_paid_out: float
    ledger_transactions: List[SalaryLedgerEntryResponse]
    salary_periods: List[SalaryHistoryResponse]

# --- Payroll update payloads (ledger rows stay immutable; metadata only) ---

class SalaryLedgerUpdate(BaseModel):
    """Metadata-only update for a salary ledger entry.

    Amount / transaction_type are intentionally excluded: mutating them would
    desynchronize the teacher's unpaid_salary_balance and break the audit trail.
    """
    transaction_date: Optional[date] = None
    description: Optional[str] = None


class SalaryHistoryUpdate(BaseModel):
    payout_status: Optional[str] = Field(None, pattern="^(PENDING|PROCESSED)$")
