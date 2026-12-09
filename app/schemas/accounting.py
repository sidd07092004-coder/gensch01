from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from pydantic import BaseModel, Field, field_validator
from typing import Optional, List
from datetime import date, datetime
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

def _normalize_employee_uuid(value: str) -> str:
    try:
        return str(_UUID(str(value)))
    except (ValueError, AttributeError, TypeError):
        raise ValueError("teacher_id must be a valid UUID")


def _parse_positive_money(value: object) -> Decimal:
    if isinstance(value, bool):
        raise ValueError("amount must be a positive numeric value")
    try:
        raw = Decimal(str(value).strip())
    except (InvalidOperation, ValueError, TypeError):
        raise ValueError("amount must be a valid decimal number")
    if not raw.is_finite():
        raise ValueError("amount must be finite")
    if raw <= Decimal("0"):
        raise ValueError("amount must be greater than 0")
    quantized = raw.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    if quantized <= Decimal("0.00"):
        raise ValueError("amount must be at least 0.01")
    return quantized


class SalaryPayoutRequest(BaseModel):
    teacher_id: str
    amount: Decimal = Field(..., gt=Decimal("0"))
    transaction_date: date
    description: Optional[str] = None

    @field_validator("teacher_id")
    @classmethod
    def _validate_teacher_id(cls, v: str) -> str:
        return _normalize_employee_uuid(v)

    @field_validator("amount", mode="before")
    @classmethod
    def _validate_amount(cls, v: object) -> Decimal:
        return _parse_positive_money(v)


class SalaryAdjustmentRequest(BaseModel):
    teacher_id: str
    transaction_type: SalaryTransactionTypeEnum  # BONUS / DEDUCTION / CREDIT_BASE
    amount: Decimal = Field(..., gt=Decimal("0"))
    transaction_date: date
    description: Optional[str] = None

    @field_validator("teacher_id")
    @classmethod
    def _validate_teacher_id(cls, v: str) -> str:
        return _normalize_employee_uuid(v)

    @field_validator("amount", mode="before")
    @classmethod
    def _validate_amount(cls, v: object) -> Decimal:
        return _parse_positive_money(v)


class SalaryLedgerEntryResponse(BaseModel):
    id: int
    teacher_id: str
    transaction_type: str
    amount: float
    transaction_date: date
    description: Optional[str] = None
    salary_history_id: Optional[int] = None
    source: Optional[str] = None
    created_by_user_id: Optional[str] = None
    created_at: Optional[datetime] = None

    class Config:
        from_attributes = True


class TeacherSalaryStatusResponse(BaseModel):
    teacher_id: str
    teacher_name: str
    employee_code: str
    staff_type: Optional[str] = None
    designation: Optional[str] = None
    status: Optional[str] = None
    login_enabled: Optional[bool] = None
    base_salary: float
    unpaid_salary_balance: float
    latest_pay_period_end: Optional[date] = None
    latest_payout_status: Optional[str] = None
    outstanding_periods_count: int = 0

    class Config:
        from_attributes = True


class SalaryHistoryResponse(BaseModel):
    id: int
    teacher_id: str
    pay_period_end: date
    gross_salary: float
    total_deductions: float
    net_salary: float
    paid_amount: float = 0.0
    adjusted_amount: float = 0.0
    payout_status: str
    paid_at: Optional[datetime] = None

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
    payout_status: Optional[str] = Field(None, pattern="^(PENDING|PARTIAL|PROCESSED)$")
