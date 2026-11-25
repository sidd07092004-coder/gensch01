"""Scheduled maintenance tasks for the notification engine.

Given the redesigned notice model (no per-student expiry, notices target a role),
this service broadcasts a monthly fee-defaulters announcement to the STUDENT /
PARENT audience when there are outstanding dues.
"""
from datetime import date

from sqlalchemy import select, delete
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.enrolment import StudentAcademicEnrollment
from app.models.accounting import StudentMonthlyFeeStatus, FeeStatusEnum
from app.models.notification import SystemNotice, NoticeTargetEnum


class NotificationCronService:
    @staticmethod
    async def check_monthly_fee_defaulters(db: AsyncSession) -> dict:
        today = date.today()
        if today.day < 2:
            return {"status": "Skipped", "reason": "Fee checks activate from the 2nd day of the month."}

        current_month = today.replace(day=1)

        defaulter_query = (
            select(StudentMonthlyFeeStatus)
            .join(
                StudentAcademicEnrollment,
                StudentAcademicEnrollment.id == StudentMonthlyFeeStatus.enrollment_id,
            )
            .where(
                StudentMonthlyFeeStatus.month_year == current_month,
                StudentMonthlyFeeStatus.status.in_([FeeStatusEnum.UNPAID.value, FeeStatusEnum.PARTIAL.value]),
            )
        )
        defaulter_result = await db.execute(defaulter_query)
        defaulters = defaulter_result.scalars().all()

        # Deduplicate by enrollment that still has an outstanding balance.
        outstanding_count = 0
        if defaulters:
            enroll_ids = list({d.enrollment_id for d in defaulters})
            stmt = select(StudentAcademicEnrollment.id).where(
                StudentAcademicEnrollment.id.in_(enroll_ids)
            )
            outstanding_count = len((await db.execute(stmt)).scalars().all())

        month_label = today.strftime("%B %Y")
        title = f"Urgent Fee Reminder: {month_label}"

        notice_exist_query = select(SystemNotice).where(
            SystemNotice.title == title,
            SystemNotice.target_role.in_([NoticeTargetEnum.STUDENT.value, NoticeTargetEnum.PARENT.value]),
        )
        existing = (await db.execute(notice_exist_query)).scalar_one_or_none()

        if not existing and outstanding_count > 0:
            notice = SystemNotice(
                title=title,
                content=(
                    f"Dear Parents, please clear the outstanding school fees for the month of "
                    f"{month_label}. {outstanding_count} student account(s) currently have pending dues."
                ),
                target_role=NoticeTargetEnum.PARENT.value,
            )
            db.add(notice)
            await db.commit()
            return {
                "status": "Processed",
                "delinquent_enrollments_identified": outstanding_count,
                "fee_warnings_broadcasted": 1,
            }

        await db.commit()
        return {
            "status": "Processed",
            "delinquent_enrollments_identified": outstanding_count,
            "fee_warnings_broadcasted": 0,
        }

    @staticmethod
    async def maintenance_cleanup(db: AsyncSession) -> dict:
        today = date.today()
        stmt = delete(SystemNotice).where(
            SystemNotice.deactivation_date.is_not(None),
            SystemNotice.deactivation_date < today,
        )
        res = await db.execute(stmt)
        await db.commit()
        return {
            "status": "OK",
            "expired_notices_removed": res.rowcount or 0,
        }