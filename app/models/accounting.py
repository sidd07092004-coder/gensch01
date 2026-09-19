"""Financial & salary ledger models.

Fee structures are scoped per class_section (normalized) and monthly fee status
is tracked per enrollment. Teacher salary is a normalized ledger + period history.
"""
import enum
from datetime import date, datetime
from typing import Optional

from sqlalchemy import (
    Integer,
    BigInteger,
    String,
    Numeric,
    Date,
    DateTime,
    ForeignKey,
    UniqueConstraint,
    CheckConstraint,
    Index,
    Text,
    func,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base


class PaymentModeEnum(str, enum.Enum):
    CASH = "CASH"
    UPI = "UPI"
    CARD = "CARD"
    BANK_TRANSFER = "BANK_TRANSFER"
    CHEQUE = "CHEQUE"


class FeeStatusEnum(str, enum.Enum):
    UNPAID = "UNPAID"
    PARTIAL = "PARTIAL"
    PAID = "PAID"


class AdjustmentTypeEnum(str, enum.Enum):
    CONCESSION = "CONCESSION"
    FINE = "FINE"
    DISCOUNT = "DISCOUNT"


class SalaryTransactionTypeEnum(str, enum.Enum):
    CREDIT_BASE = "CREDIT_BASE"
    BONUS = "BONUS"
    DEDUCTION = "DEDUCTION"
    PAYOUT = "PAYOUT"


class SalaryPayoutStatusEnum(str, enum.Enum):
    PENDING = "PENDING"
    PROCESSED = "PROCESSED"


class StudentFeeStructure(Base):
    __tablename__ = "student_fee_structures"
    __table_args__ = (
        UniqueConstraint("class_section_id", name="uq_fee_structure_class_section"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    class_section_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("class_sections.id", ondelete="CASCADE"), nullable=False
    )
    tuition_fee: Mapped[float] = mapped_column(Numeric(10, 2), nullable=False, server_default="0.00")
    development_fee: Mapped[float] = mapped_column(Numeric(10, 2), nullable=False, server_default="0.00")
    other_charges: Mapped[float] = mapped_column(Numeric(10, 2), nullable=False, server_default="0.00")

    class_section: Mapped["ClassSection"] = relationship("ClassSection")


class StudentMonthlyFeeStatus(Base):
    __tablename__ = "student_monthly_fee_status"
    __table_args__ = (
        CheckConstraint(
            "status IN ('UNPAID','PARTIAL','PAID')",
            name="ck_student_monthly_fee_status_status",
        ),
        UniqueConstraint("enrollment_id", "month_year", name="uq_monthly_fee_enrollment_month"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    enrollment_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("student_academic_enrollments.id", ondelete="CASCADE"), nullable=False
    )
    month_year: Mapped[date] = mapped_column(Date, nullable=False)  # first day of month
    total_due: Mapped[float] = mapped_column(Numeric(10, 2), nullable=False)
    total_paid: Mapped[float] = mapped_column(
        Numeric(10, 2), nullable=False, server_default="0.00"
    )
    status: Mapped[str] = mapped_column(String(15), default=FeeStatusEnum.UNPAID.value, nullable=False)

    enrollment: Mapped["StudentAcademicEnrollment"] = relationship(
        "StudentAcademicEnrollment", back_populates="monthly_fee_statuses"
    )


class FeeLedgerAdjustment(Base):
    __tablename__ = "fee_ledger_adjustments"
    __table_args__ = (
        CheckConstraint(
            "adjustment_type IN ('CONCESSION','FINE','DISCOUNT')",
            name="ck_fee_ledger_adjustments_adjustment_type",
        ),
        Index("ix_fee_ledger_adjustments_enrollment_id", "enrollment_id"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    enrollment_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("student_academic_enrollments.id", ondelete="CASCADE"), nullable=False
    )
    adjustment_type: Mapped[str] = mapped_column(String(15), nullable=False)
    amount: Mapped[float] = mapped_column(Numeric(10, 2), nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    applied_date: Mapped[date] = mapped_column(Date, nullable=False)

    enrollment: Mapped["StudentAcademicEnrollment"] = relationship(
        "StudentAcademicEnrollment", back_populates="fee_adjustments"
    )


class FeeReceipt(Base):
    """A receipt issued for a single fee-collection transaction.

    One row per payment collected against a monthly fee record.  The running
    total is tracked on ``student_monthly_fee_status.total_paid``; this table
    records each discrete payment so a full receipt ledger can be reconstructed.
    """
    __tablename__ = "fee_receipts"
    __table_args__ = (
        CheckConstraint(
            "payment_mode IN ('CASH','UPI','CARD','BANK_TRANSFER','CHEQUE')",
            name="ck_fee_receipts_payment_mode",
        ),
        Index("ix_fee_receipts_enrollment_id", "enrollment_id"),
        Index("ix_fee_receipts_student_id", "student_id"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    receipt_number: Mapped[str] = mapped_column(String(30), unique=True, nullable=False)
    enrollment_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("student_academic_enrollments.id", ondelete="CASCADE"), nullable=False
    )
    fee_status_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("student_monthly_fee_status.id", ondelete="RESTRICT"), nullable=False
    )
    student_id: Mapped[str] = mapped_column(
        UUID(as_uuid=False), ForeignKey("students.id", ondelete="RESTRICT"), nullable=False
    )
    month_year: Mapped[date] = mapped_column(Date, nullable=False)  # month being paid
    amount_paid: Mapped[float] = mapped_column(Numeric(10, 2), nullable=False)
    payment_mode: Mapped[str] = mapped_column(String(20), default=PaymentModeEnum.CASH.value, nullable=False)
    remarks: Mapped[str | None] = mapped_column(Text, nullable=True)
    collected_by_user_id: Mapped[str | None] = mapped_column(
        UUID(as_uuid=False), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    payment_date: Mapped[date] = mapped_column(Date, server_default=func.current_date(), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    enrollment: Mapped["StudentAcademicEnrollment"] = relationship(
        "StudentAcademicEnrollment"
    )
    fee_status: Mapped["StudentMonthlyFeeStatus"] = relationship(
        "StudentMonthlyFeeStatus"
    )
    student: Mapped["Student"] = relationship("Student")
    collected_by: Mapped["User"] = relationship("User")


class TeacherSalaryLedger(Base):
    __tablename__ = "teacher_salary_ledger"
    __table_args__ = (
        Index("ix_teacher_salary_ledger_teacher_id", "teacher_id"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    teacher_id: Mapped[str] = mapped_column(
        UUID(as_uuid=False), ForeignKey("teachers.id", ondelete="CASCADE"), nullable=False
    )
    transaction_type: Mapped[str] = mapped_column(String(15), nullable=False)
    amount: Mapped[float] = mapped_column(Numeric(12, 2), nullable=False)
    transaction_date: Mapped[date] = mapped_column(Date, nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)

    teacher: Mapped["Teacher"] = relationship("Teacher")


class SalaryHistory(Base):
    __tablename__ = "salary_history"
    __table_args__ = (
        UniqueConstraint("teacher_id", "pay_period_end", name="uq_salary_teacher_period"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    teacher_id: Mapped[str] = mapped_column(
        UUID(as_uuid=False), ForeignKey("teachers.id", ondelete="CASCADE"), nullable=False
    )
    pay_period_end: Mapped[date] = mapped_column(Date, nullable=False)
    gross_salary: Mapped[float] = mapped_column(Numeric(12, 2), nullable=False)
    total_deductions: Mapped[float] = mapped_column(Numeric(12, 2), nullable=False)
    net_salary: Mapped[float] = mapped_column(Numeric(12, 2), nullable=False)
    payout_status: Mapped[str] = mapped_column(
        String(15), default=SalaryPayoutStatusEnum.PROCESSED.value, nullable=False
    )

    teacher: Mapped["Teacher"] = relationship("Teacher")
