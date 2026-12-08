"""Financial & salary ledger models.

Fee structures are scoped per class_section (normalized) and monthly fee status
is tracked per enrollment. Teacher salary is a normalized ledger + period history.
"""
import enum
from datetime import date, datetime
from decimal import Decimal
from typing import List, Optional

from sqlalchemy import (
    Integer,
    BigInteger,
    String,
    Numeric,
    Date,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    UniqueConstraint,
    CheckConstraint,
    DDL,
    Index,
    Text,
    event,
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
    PARTIAL = "PARTIAL"
    PROCESSED = "PROCESSED"


class SalaryLedgerSourceEnum(str, enum.Enum):
    LEGACY = "LEGACY"
    AUTO_PAYROLL = "AUTO_PAYROLL"
    MANUAL = "MANUAL"
    PAYOUT = "PAYOUT"


class SalarySettlementTypeEnum(str, enum.Enum):
    PAYOUT = "PAYOUT"
    MANUAL_DEDUCTION = "MANUAL_DEDUCTION"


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
        UniqueConstraint("id", "teacher_id", name="uq_teacher_salary_ledger_id_teacher"),
        ForeignKeyConstraint(
            ["salary_history_id", "teacher_id"],
            ["salary_history.id", "salary_history.teacher_id"],
            name="fk_teacher_salary_ledger_history_teacher",
            use_alter=True,
        ),
        CheckConstraint(
            "transaction_type IN ('CREDIT_BASE','BONUS','DEDUCTION','PAYOUT')",
            name="ck_teacher_salary_ledger_type",
        ),
        CheckConstraint(
            "source IN ('LEGACY','AUTO_PAYROLL','MANUAL','PAYOUT')",
            name="ck_teacher_salary_ledger_source",
        ),
        Index("ix_teacher_salary_ledger_teacher_id", "teacher_id"),
        Index("ix_teacher_salary_ledger_salary_history_id", "salary_history_id"),
        Index("ix_teacher_salary_ledger_source", "source"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    teacher_id: Mapped[str] = mapped_column(
        UUID(as_uuid=False), ForeignKey("teachers.id", ondelete="CASCADE"), nullable=False
    )
    transaction_type: Mapped[str] = mapped_column(String(15), nullable=False)
    amount: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    transaction_date: Mapped[date] = mapped_column(Date, nullable=False)
    description: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    salary_history_id: Mapped[Optional[int]] = mapped_column(
        BigInteger, ForeignKey("salary_history.id", ondelete="SET NULL"), nullable=True
    )
    source: Mapped[str] = mapped_column(
        String(20),
        default=SalaryLedgerSourceEnum.MANUAL.value,
        server_default=SalaryLedgerSourceEnum.MANUAL.value,
        nullable=False,
    )
    created_by_user_id: Mapped[Optional[str]] = mapped_column(
        UUID(as_uuid=False), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    teacher: Mapped["Teacher"] = relationship("Teacher")
    salary_history: Mapped[Optional["SalaryHistory"]] = relationship(
        "SalaryHistory",
        primaryjoin="TeacherSalaryLedger.salary_history_id == SalaryHistory.id",
        foreign_keys="[TeacherSalaryLedger.salary_history_id]",
    )
    created_by: Mapped[Optional["User"]] = relationship("User")
    settlements: Mapped[List["SalaryHistorySettlement"]] = relationship(
        "SalaryHistorySettlement",
        primaryjoin="TeacherSalaryLedger.id == SalaryHistorySettlement.ledger_entry_id",
        foreign_keys="[SalaryHistorySettlement.ledger_entry_id]",
        back_populates="ledger_entry",
        cascade="all, delete-orphan",
    )


class SalaryHistory(Base):
    __tablename__ = "salary_history"
    __table_args__ = (
        UniqueConstraint("teacher_id", "pay_period_end", name="uq_salary_teacher_period"),
        UniqueConstraint("id", "teacher_id", name="uq_salary_history_id_teacher"),
        CheckConstraint(
            "payout_status IN ('PENDING','PARTIAL','PROCESSED')",
            name="ck_salary_history_payout_status",
        ),
        CheckConstraint("paid_amount >= 0", name="ck_salary_history_paid_amount_ge_0"),
        CheckConstraint("adjusted_amount >= 0", name="ck_salary_history_adjusted_amount_ge_0"),
        CheckConstraint(
            "paid_amount + adjusted_amount <= GREATEST(net_salary, 0)",
            name="ck_salary_history_settled_le_net",
        ),
        Index("ix_salary_history_teacher_id", "teacher_id"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    teacher_id: Mapped[str] = mapped_column(
        UUID(as_uuid=False), ForeignKey("teachers.id", ondelete="CASCADE"), nullable=False
    )
    pay_period_end: Mapped[date] = mapped_column(Date, nullable=False)
    gross_salary: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    total_deductions: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    net_salary: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    paid_amount: Mapped[Decimal] = mapped_column(
        Numeric(12, 2), default=Decimal("0.00"), server_default="0.00", nullable=False
    )
    adjusted_amount: Mapped[Decimal] = mapped_column(
        Numeric(12, 2), default=Decimal("0.00"), server_default="0.00", nullable=False
    )
    payout_status: Mapped[str] = mapped_column(
        String(15),
        default=SalaryPayoutStatusEnum.PENDING.value,
        server_default=SalaryPayoutStatusEnum.PENDING.value,
        nullable=False,
    )
    paid_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    teacher: Mapped["Teacher"] = relationship("Teacher")
    settlements: Mapped[List["SalaryHistorySettlement"]] = relationship(
        "SalaryHistorySettlement",
        primaryjoin="SalaryHistory.id == SalaryHistorySettlement.salary_history_id",
        foreign_keys="[SalaryHistorySettlement.salary_history_id]",
        back_populates="salary_history",
        cascade="all, delete-orphan",
    )


class SalaryHistorySettlement(Base):
    """Normalized allocation linking cash payouts or manual deductions to SalaryHistory periods."""

    __tablename__ = "salary_history_settlements"
    __table_args__ = (
        CheckConstraint(
            "settlement_type IN ('PAYOUT','MANUAL_DEDUCTION')",
            name="ck_salary_settlement_type",
        ),
        CheckConstraint("amount > 0", name="ck_salary_settlement_amount_gt_0"),
        UniqueConstraint("salary_history_id", "ledger_entry_id", name="uq_salary_settlement_history_ledger"),
        ForeignKeyConstraint(
            ["salary_history_id", "teacher_id"],
            ["salary_history.id", "salary_history.teacher_id"],
            name="fk_salary_settlement_history_teacher",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["ledger_entry_id", "teacher_id"],
            ["teacher_salary_ledger.id", "teacher_salary_ledger.teacher_id"],
            name="fk_salary_settlement_ledger_teacher",
            ondelete="CASCADE",
        ),
        Index("ix_salary_settlements_teacher_id", "teacher_id"),
        Index("ix_salary_settlements_history_id", "salary_history_id"),
        Index("ix_salary_settlements_ledger_id", "ledger_entry_id"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    teacher_id: Mapped[str] = mapped_column(
        UUID(as_uuid=False), ForeignKey("teachers.id", ondelete="CASCADE"), nullable=False
    )
    salary_history_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("salary_history.id", ondelete="CASCADE"), nullable=False
    )
    ledger_entry_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("teacher_salary_ledger.id", ondelete="CASCADE"), nullable=False
    )
    settlement_type: Mapped[str] = mapped_column(String(20), nullable=False)
    amount: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    teacher: Mapped["Teacher"] = relationship(
        "Teacher",
        primaryjoin="Teacher.id == SalaryHistorySettlement.teacher_id",
        foreign_keys="[SalaryHistorySettlement.teacher_id]",
    )
    salary_history: Mapped["SalaryHistory"] = relationship(
        "SalaryHistory",
        primaryjoin="SalaryHistory.id == SalaryHistorySettlement.salary_history_id",
        foreign_keys="[SalaryHistorySettlement.salary_history_id]",
        back_populates="settlements",
    )
    ledger_entry: Mapped["TeacherSalaryLedger"] = relationship(
        "TeacherSalaryLedger",
        primaryjoin="TeacherSalaryLedger.id == SalaryHistorySettlement.ledger_entry_id",
        foreign_keys="[SalaryHistorySettlement.ledger_entry_id]",
        back_populates="settlements",
    )


# Ensure SQLAlchemy `Base.metadata.create_all()` on empty PostgreSQL DBs uses
# column-scoped ON DELETE SET NULL (salary_history_id) so deleting SalaryHistory
# clears salary_history_id without trying to null NOT NULL teacher_id.
event.listen(
    Base.metadata,
    "after_create",
    DDL(
        """
        DO $$
        DECLARE
            def TEXT;
        BEGIN
            SELECT pg_get_constraintdef(oid)
              INTO def
              FROM pg_constraint
             WHERE conrelid = 'teacher_salary_ledger'::regclass
               AND conname = 'fk_teacher_salary_ledger_history_teacher';

            IF def IS NULL OR POSITION('ON DELETE SET NULL (salary_history_id)' IN def) = 0 THEN
                IF def IS NOT NULL THEN
                    ALTER TABLE teacher_salary_ledger
                        DROP CONSTRAINT fk_teacher_salary_ledger_history_teacher;
                END IF;
                ALTER TABLE teacher_salary_ledger
                    ADD CONSTRAINT fk_teacher_salary_ledger_history_teacher
                    FOREIGN KEY (salary_history_id, teacher_id)
                    REFERENCES salary_history (id, teacher_id)
                    ON DELETE SET NULL (salary_history_id);
            END IF;
        END $$;
        """
    ).execute_if(dialect="postgresql"),
)
