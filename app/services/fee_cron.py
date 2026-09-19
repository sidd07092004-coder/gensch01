"""Monthly fee generation for active student enrollments.

For every ACTIVE enrollment in the current month, if no fee status record
exists yet for that month, the fee is charged based on the class_section's
configured fee structure (tuition + development + other charges) and an
UNPAID status row is created.
"""
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.enrolment import StudentAcademicEnrollment
from app.models.accounting import (
    StudentFeeStructure,
    StudentMonthlyFeeStatus,
    FeeStatusEnum,
)


async def generate_monthly_fees_job(db: AsyncSession, month_year: datetime | None = None) -> dict:
    target_month = (month_year or datetime.utcnow()).date().replace(day=1)

    # Active enrollments this month: those whose class_section belongs to the
    # current academic session. We simply pick all ACTIVE enrollments here;
    # filtering by current session is handled at call site when needed.
    query = select(StudentAcademicEnrollment).where(
        StudentAcademicEnrollment.enrollment_status == "ACTIVE"
    )
    result = await db.execute(query)
    enrollments = result.scalars().all()

    created = 0
    for enrollment in enrollments:
        check_query = select(StudentMonthlyFeeStatus).where(
            StudentMonthlyFeeStatus.enrollment_id == enrollment.id,
            StudentMonthlyFeeStatus.month_year == target_month,
        ).with_for_update()
        existing = (await db.execute(check_query)).scalar_one_or_none()
        if existing:
            continue

        structure_query = select(StudentFeeStructure).where(
            StudentFeeStructure.class_section_id == enrollment.class_section_id
        )
        structure = (await db.execute(structure_query)).scalar_one_or_none()

        tuition = float(structure.tuition_fee) if structure else 0.0
        development = float(structure.development_fee) if structure else 0.0
        other = float(structure.other_charges) if structure else 0.0
        total_due = tuition + development + other

        if total_due <= 0:
            continue

        fee_record = StudentMonthlyFeeStatus(
            enrollment_id=enrollment.id,
            month_year=target_month,
            total_due=total_due,
            total_paid=0.0,
            status=FeeStatusEnum.UNPAID.value,
        )
        db.add(fee_record)
        try:
            # Flush + commit inside the same try so a concurrent cron run that
            # inserted the same UNIQUE (enrollment_id, month_year) row between
            # our SELECT and INSERT surfaces here instead of as an unhandled
            # IntegrityError at a single trailing commit.
            await db.flush()
            await db.commit()
            created += 1
        except IntegrityError:
            # Lost the race — the fee status already exists (another cron run
            # or an on-the-fly collection). Roll back this enrollment's insert
            # and keep going; re-runs are idempotent.
            await db.rollback()

    return {"month": target_month.isoformat(), "fee_records_created": created}
