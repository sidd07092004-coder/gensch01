"""Phase 4B tests: Leave paid/unpaid classification defaults, normalization,
spoofing prevention, approver overrides & RBAC, approval/rejection/cancellation
audit metadata, finalized-state guards, and idempotent backfill verification.
"""
import json
import os
import secrets
import unittest
from datetime import date, datetime, timezone
from decimal import Decimal

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.api.rate_limit import _limiter
from app.models import (
    Admin,
    Permission,
    Role,
    RolePermission,
    SalaryHistory,
    StaffLeave,
    Teacher,
    TeacherSalaryLedger,
    User,
    UserRole,
)
from app.services.seed_permissions import seed_permissions
from app.services.staff_hr import (
    KNOWN_LEAVE_PAY_DEFAULTS,
    analyze_leave_classification_backfill,
    normalize_leave_type,
    resolve_default_leave_is_paid,
)
from config.database import get_async_db
from config.security import hash_password
from main import app
from tests.test_phase3_attendance_leave_self_service import asgi_request

TEST_DATABASE_URL = os.environ.get("TEST_DATABASE_URL")
PHASE4B_LEGACY_DB_URL = os.environ.get("PHASE4B_LEGACY_UPGRADE_DATABASE_URL")


class Phase4BLeaveClassificationUnitTests(unittest.TestCase):
    def test_default_mapping_and_normalization(self):
        self.assertEqual(
            KNOWN_LEAVE_PAY_DEFAULTS,
            {
                "CASUAL": True,
                "SICK": True,
                "ANNUAL": True,
                "EARNED": True,
                "UNPAID": False,
            },
        )
        self.assertTrue(resolve_default_leave_is_paid("CASUAL"))
        self.assertTrue(resolve_default_leave_is_paid("  casual  "))
        self.assertTrue(resolve_default_leave_is_paid("Sick"))
        self.assertTrue(resolve_default_leave_is_paid("annual"))
        self.assertTrue(resolve_default_leave_is_paid("  earned "))
        self.assertFalse(resolve_default_leave_is_paid("UNPAID"))
        self.assertFalse(resolve_default_leave_is_paid("  uNpAiD "))
        self.assertTrue(resolve_default_leave_is_paid("SABBATICAL"))

        self.assertEqual(normalize_leave_type("  unpaid "), "UNPAID")
        with self.assertRaises(HTTPException) as ctx_short:
            normalize_leave_type(" x ")
        self.assertEqual(ctx_short.exception.status_code, 400)

        with self.assertRaises(HTTPException) as ctx_long:
            normalize_leave_type("A" * 31)
        self.assertEqual(ctx_long.exception.status_code, 400)


@unittest.skipUnless(TEST_DATABASE_URL, "TEST_DATABASE_URL not set; skipping Phase 4B PG tests")
class Phase4BLeavePayAndAuditPostgresTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        _limiter.reset()
        self.engine = create_async_engine(TEST_DATABASE_URL, echo=False)
        self.session_factory = async_sessionmaker(
            bind=self.engine, class_=AsyncSession, expire_on_commit=False
        )

        async def _override_get_async_db():
            async with self.session_factory() as session:
                yield session

        app.dependency_overrides[get_async_db] = _override_get_async_db

        async with self.session_factory() as db:
            await seed_permissions(db)
            roles = (await db.execute(select(Role))).scalars().all()
            self.role_id_by_name = {r.role_name: r.id for r in roles}

        self.admin_token, _ = await self._login("admin@test.edu", "TestPassword123!")

    async def asyncTearDown(self):
        app.dependency_overrides.pop(get_async_db, None)
        await self.engine.dispose()

    async def _login(self, username: str, password: str) -> tuple[str, str]:
        _limiter.reset()
        code, body = await asgi_request(
            "POST",
            "/auth/login",
            json_body={"username": username, "password": password},
        )
        self.assertEqual(code, 200, f"Login failed for {username}: {body}")
        return body["access_token"], body["role"]

    async def _create_employee(
        self,
        *,
        suf: str,
        tag: str,
        staff_type: str,
        designation: str,
        first_name: str,
        role_names: list[str] | None = None,
    ) -> dict:
        payload: dict = {
            "employee_code": f"EMP-P4B-{tag}-{suf}",
            "staff_type": staff_type,
            "designation": designation,
            "login_enabled": True,
            "email": f"p4b.{tag.lower()}.{suf}@ekdant.edu",
            "password": "Password123!",
            "first_name": first_name,
            "joining_date": "2025-04-01",
            "base_salary": 30000.0,
        }
        if role_names is not None:
            payload["role_ids"] = [self.role_id_by_name[rn] for rn in role_names]
        code, body = await asgi_request(
            "POST", "/admin/teachers", json_body=payload, token=self.admin_token
        )
        self.assertEqual(code, 201, f"Employee create failed ({tag}): {body}")
        return body

    async def _create_custom_admin_user(
        self, *, suf: str, tag: str, permission_codes: list[str]
    ) -> tuple[str, str]:
        email = f"p4b.actor.{tag}.{suf}@ekdant.edu"
        phone = str(9100000000 + int(secrets.token_hex(3), 16) % 899999999)
        async with self.session_factory() as db:
            role = Role(
                role_name=f"P4B_{tag.upper()}_{suf}",
                role_label=f"Phase 4B test role {tag}",
            )
            db.add(role)
            await db.flush()

            perms = (
                await db.execute(
                    select(Permission).where(Permission.permission_code.in_(permission_codes))
                )
            ).scalars().all()
            self.assertEqual(len(perms), len(permission_codes))
            for p in perms:
                db.add(RolePermission(role_id=role.id, permission_id=p.id))

            user = User(
                email=email,
                phone_number=phone,
                password_hash=hash_password("Password123!"),
                is_active=True,
            )
            db.add(user)
            await db.flush()
            user_id_str = str(user.id)
            db.add(UserRole(user_id=user_id_str, role_id=role.id))
            db.add(Admin(id=user_id_str, first_name="Actor", last_name=tag, designation="HR"))
            await db.commit()

        token, _ = await self._login(email, "Password123!")
        return user_id_str, token

    async def test_default_classifications_normalization_and_spoofing_blocked(self):
        suf = secrets.token_hex(4)
        teach = await self._create_employee(
            suf=suf,
            tag="TCH1",
            staff_type="TEACHING",
            designation="Physics Teacher",
            first_name="Anita",
        )
        acc = await self._create_employee(
            suf=suf,
            tag="ACC1",
            staff_type="NON_TEACHING",
            designation="Accountant",
            first_name="Manoj",
            role_names=["ACCOUNTANT"],
        )
        writer_id, writer_token = await self._create_custom_admin_user(
            suf=suf, tag="WRITER", permission_codes=["staff_leave:read", "staff_leave:write"]
        )
        self.assertTrue(writer_id)

        teach_token, _ = await self._login(f"p4b.tch1.{suf}@ekdant.edu", "Password123!")
        acc_token, _ = await self._login(f"p4b.acc1.{suf}@ekdant.edu", "Password123!")

        # Teaching self-service across /staff/leaves and /teacher/leaves
        cases_teach = [
            ("/staff/leaves", "CASUAL", "2026-07-01", "2026-07-01", True, "CASUAL"),
            ("/staff/leaves", "SICK", "2026-07-02", "2026-07-02", True, "SICK"),
            ("/staff/leaves", "ANNUAL", "2026-07-03", "2026-07-03", True, "ANNUAL"),
            ("/staff/leaves", "  earned  ", "2026-07-04", "2026-07-04", True, "EARNED"),
            ("/teacher/leaves", "  unpaid  ", "2026-07-05", "2026-07-05", False, "UNPAID"),
        ]
        for endpoint, ltype, sd, ed, expected_paid, expected_norm in cases_teach:
            body_in = {
                "leave_type": ltype,
                "start_date": sd,
                "end_date": ed,
                "reason": "Phase 4B self-service leave test",
                # Spoofing attempts MUST be ignored
                "is_paid": not expected_paid,
                "status": "APPROVED",
                "reviewed_by_user_id": acc["id"],
                "cancelled_by_user_id": acc["id"],
            }
            code, res = await asgi_request("POST", endpoint, json_body=body_in, token=teach_token)
            self.assertEqual(code, 201, res)
            self.assertEqual(res["leave_type"], expected_norm)
            self.assertEqual(res["status"], "PENDING")
            self.assertIs(res["is_paid"], expected_paid)
            self.assertIsNone(res["reviewed_by_user_id"])
            self.assertIsNone(res["reviewed_at"])
            self.assertIsNone(res["cancelled_by_user_id"])
            self.assertIsNone(res["cancelled_at"])

        # Non-teaching self-service on /staff/leaves (cannot reach /teacher/leaves -> 403)
        for idx, (ltype, expected_paid, expected_norm) in enumerate(
            [("  Casual ", True, "CASUAL"), ("unpaid", False, "UNPAID")], start=10
        ):
            code, res = await asgi_request(
                "POST",
                "/staff/leaves",
                json_body={
                    "leave_type": ltype,
                    "start_date": f"2026-07-{idx}",
                    "end_date": f"2026-07-{idx}",
                    "reason": "Non-teaching leave test",
                    "is_paid": True,
                },
                token=acc_token,
            )
            self.assertEqual(code, 201, res)
            self.assertEqual(res["leave_type"], expected_norm)
            self.assertIs(res["is_paid"], expected_paid)

        c_forbidden, _ = await asgi_request(
            "POST",
            "/teacher/leaves",
            json_body={
                "leave_type": "CASUAL",
                "start_date": "2026-07-20",
                "end_date": "2026-07-20",
                "reason": "Should fail",
            },
            token=acc_token,
        )
        self.assertEqual(c_forbidden, 403)

        # Admin with staff_leave:write (without approve) creates UNPAID; spoofed is_paid/status rejected or ignored
        code_adm, res_adm = await asgi_request(
            "POST",
            "/admin/rstaff/leaves",
            json_body={
                "teacher_id": acc["id"],
                "leave_type": " unpaid ",
                "start_date": "2026-07-15",
                "end_date": "2026-07-15",
                "reason": "Admin recorded unpaid leave",
                "is_paid": True,
            },
            token=writer_token,
        )
        self.assertEqual(code_adm, 201, res_adm)
        self.assertEqual(res_adm["leave_type"], "UNPAID")
        self.assertIs(res_adm["is_paid"], False)

        # Validation: blank/short trimmed leave_type -> 400
        code_bad, _ = await asgi_request(
            "POST",
            "/staff/leaves",
            json_body={
                "leave_type": "   x  ",
                "start_date": "2026-07-22",
                "end_date": "2026-07-22",
                "reason": "Too short normalized",
            },
            token=teach_token,
        )
        self.assertEqual(code_bad, 400)

        # Verify GET list endpoints expose new audit/pay fields
        c_list_s, list_s = await asgi_request("GET", "/staff/leaves", token=teach_token)
        self.assertEqual(c_list_s, 200)
        self.assertTrue(all("is_paid" in item and "reviewed_by_user_id" in item for item in list_s))
        c_list_a, list_a = await asgi_request(
            "GET", "/admin/rstaff/leaves", query={"employee_id": teach["id"]}, token=writer_token
        )
        self.assertEqual(c_list_a, 200)
        unpaid_items = [x for x in list_a if x["leave_type"] == "UNPAID"]
        self.assertEqual(len(unpaid_items), 1)
        self.assertIs(unpaid_items[0]["is_paid"], False)

    async def test_approval_rejection_overrides_audit_fields_and_rbac(self):
        suf = secrets.token_hex(4)
        teach = await self._create_employee(
            suf=suf,
            tag="TCH2",
            staff_type="TEACHING",
            designation="English Teacher",
            first_name="Meera",
        )
        acc = await self._create_employee(
            suf=suf,
            tag="ACC2",
            staff_type="NON_TEACHING",
            designation="Librarian",
            first_name="Kavita",
            role_names=["LIBRARIAN"],
        )
        _, writer_token = await self._create_custom_admin_user(
            suf=suf, tag="WR2", permission_codes=["staff_leave:read", "staff_leave:write"]
        )
        approver_id, approver_token = await self._create_custom_admin_user(
            suf=suf, tag="APP2", permission_codes=["staff_leave:read", "staff_leave:approve"]
        )
        teach_token, _ = await self._login(f"p4b.tch2.{suf}@ekdant.edu", "Password123!")
        acc_token, _ = await self._login(f"p4b.acc2.{suf}@ekdant.edu", "Password123!")

        async def _submit(tok: str, ltype: str, day: int) -> int:
            c, b = await asgi_request(
                "POST",
                "/staff/leaves",
                json_body={
                    "leave_type": ltype,
                    "start_date": f"2026-08-{day:02d}",
                    "end_date": f"2026-08-{day:02d}",
                    "reason": "Review workflow test",
                },
                token=tok,
            )
            self.assertEqual(c, 201, b)
            return b["id"]

        l_casual_keep = await _submit(teach_token, "CASUAL", 1)
        l_unpaid_keep = await _submit(acc_token, "UNPAID", 2)
        l_unpaid_to_paid = await _submit(teach_token, "UNPAID", 3)
        l_casual_to_unpaid = await _submit(acc_token, "CASUAL", 4)
        l_reject_sick = await _submit(teach_token, "SICK", 5)
        l_reject_override = await _submit(acc_token, "EARNED", 6)

        # Writer-only cannot approve/override leaves -> 403
        c_no_perm, _ = await asgi_request(
            "PATCH",
            f"/admin/rstaff/leaves/{l_unpaid_to_paid}/review",
            json_body={"status": "APPROVED", "is_paid": True},
            token=writer_token,
        )
        self.assertEqual(c_no_perm, 403)

        # Approve without explicit is_paid preserves default True / False
        c1, r1 = await asgi_request(
            "PATCH",
            f"/admin/rstaff/leaves/{l_casual_keep}/review",
            json_body={"status": "APPROVED"},
            token=approver_token,
        )
        self.assertEqual(c1, 200, r1)
        self.assertEqual(r1["status"], "APPROVED")
        self.assertIs(r1["is_paid"], True)
        self.assertEqual(r1["reviewed_by_user_id"], approver_id)
        self.assertIsNotNone(r1["reviewed_at"])
        self.assertIsNone(r1["cancelled_by_user_id"])
        self.assertIsNone(r1["cancelled_at"])

        c2, r2 = await asgi_request(
            "PATCH",
            f"/admin/rstaff/leaves/{l_unpaid_keep}/review",
            json_body={"status": "APPROVED"},
            token=approver_token,
        )
        self.assertEqual(c2, 200, r2)
        self.assertIs(r2["is_paid"], False)
        self.assertEqual(r2["reviewed_by_user_id"], approver_id)
        self.assertIsNotNone(r2["reviewed_at"])

        # Approver overrides UNPAID -> is_paid=True and CASUAL -> is_paid=False
        c3, r3 = await asgi_request(
            "PATCH",
            f"/admin/rstaff/leaves/{l_unpaid_to_paid}/review",
            json_body={"status": "APPROVED", "is_paid": True},
            token=approver_token,
        )
        self.assertEqual(c3, 200, r3)
        self.assertEqual(r3["status"], "APPROVED")
        self.assertIs(r3["is_paid"], True)
        self.assertEqual(r3["reviewed_by_user_id"], approver_id)
        self.assertIsNotNone(r3["reviewed_at"])

        c4, r4 = await asgi_request(
            "PATCH",
            f"/admin/rstaff/leaves/{l_casual_to_unpaid}/review",
            json_body={"status": "APPROVED", "is_paid": False},
            token=approver_token,
        )
        self.assertEqual(c4, 200, r4)
        self.assertEqual(r4["status"], "APPROVED")
        self.assertIs(r4["is_paid"], False)
        self.assertEqual(r4["reviewed_by_user_id"], approver_id)

        # Reject populates reviewed_by_user_id + reviewed_at (and respects optional is_paid override)
        c5, r5 = await asgi_request(
            "PATCH",
            f"/admin/rstaff/leaves/{l_reject_sick}/review",
            json_body={"status": "REJECTED"},
            token=approver_token,
        )
        self.assertEqual(c5, 200, r5)
        self.assertEqual(r5["status"], "REJECTED")
        self.assertIs(r5["is_paid"], True)
        self.assertEqual(r5["reviewed_by_user_id"], approver_id)
        self.assertIsNotNone(r5["reviewed_at"])

        c6, r6 = await asgi_request(
            "PATCH",
            f"/admin/rstaff/leaves/{l_reject_override}/review",
            json_body={"status": "REJECTED", "is_paid": False},
            token=approver_token,
        )
        self.assertEqual(c6, 200, r6)
        self.assertEqual(r6["status"], "REJECTED")
        self.assertIs(r6["is_paid"], False)

        # Finalized leaves cannot be re-reviewed or mutated -> 400
        for lid, payload in [
            (l_casual_keep, {"status": "REJECTED", "is_paid": False}),
            (l_reject_sick, {"status": "APPROVED", "is_paid": False}),
        ]:
            c_fin, _ = await asgi_request(
                "PATCH",
                f"/admin/rstaff/leaves/{lid}/review",
                json_body=payload,
                token=approver_token,
            )
            self.assertEqual(c_fin, 400)

        # DB check confirms values persisted accurately
        async with self.session_factory() as db:
            row3 = await db.get(StaffLeave, l_unpaid_to_paid)
            row4 = await db.get(StaffLeave, l_casual_to_unpaid)
            row1 = await db.get(StaffLeave, l_casual_keep)
            self.assertIs(row3.is_paid, True)
            self.assertEqual(str(row3.reviewed_by_user_id), approver_id)
            self.assertIsNotNone(row3.reviewed_at)
            self.assertIs(row4.is_paid, False)
            self.assertIs(row1.is_paid, True)
            self.assertEqual(row1.status, "APPROVED")

        self.assertTrue(teach["id"] and acc["id"])

    async def test_cancellations_audit_fields_and_finalized_guards(self):
        suf = secrets.token_hex(4)
        teach = await self._create_employee(
            suf=suf,
            tag="TCH3",
            staff_type="TEACHING",
            designation="Chemistry Teacher",
            first_name="Sonia",
        )
        acc = await self._create_employee(
            suf=suf,
            tag="ACC3",
            staff_type="NON_TEACHING",
            designation="Accountant",
            first_name="Deepak",
            role_names=["ACCOUNTANT"],
        )
        writer_id, writer_token = await self._create_custom_admin_user(
            suf=suf, tag="WR3", permission_codes=["staff_leave:read", "staff_leave:write"]
        )
        approver_id, approver_token = await self._create_custom_admin_user(
            suf=suf, tag="APP3", permission_codes=["staff_leave:read", "staff_leave:approve"]
        )
        teach_token, _ = await self._login(f"p4b.tch3.{suf}@ekdant.edu", "Password123!")
        acc_token, _ = await self._login(f"p4b.acc3.{suf}@ekdant.edu", "Password123!")

        async def _submit(tok: str, ltype: str, day: int) -> int:
            c, b = await asgi_request(
                "POST",
                "/staff/leaves",
                json_body={
                    "leave_type": ltype,
                    "start_date": f"2026-09-{day:02d}",
                    "end_date": f"2026-09-{day:02d}",
                    "reason": "Cancel workflow test",
                },
                token=tok,
            )
            self.assertEqual(c, 201, b)
            return b["id"]

        l_acc_patch = await _submit(acc_token, "UNPAID", 1)
        l_teach_del = await _submit(teach_token, "CASUAL", 2)
        l_teach_patch = await _submit(teach_token, "SICK", 3)
        l_adm_del_t = await _submit(teach_token, "ANNUAL", 4)
        l_adm_del_nt = await _submit(acc_token, "UNPAID", 5)
        l_approved = await _submit(teach_token, "EARNED", 6)

        # Cross-employee cancel blocked (404) without touching audit metadata
        c_cross, _ = await asgi_request(
            "DELETE", f"/staff/leaves/{l_teach_del}", token=acc_token
        )
        self.assertEqual(c_cross, 404)

        # 1. Employee PATCH /staff/leaves/{id}/cancel
        c1, r1 = await asgi_request(
            "PATCH", f"/staff/leaves/{l_acc_patch}/cancel", token=acc_token
        )
        self.assertEqual(c1, 200, r1)
        self.assertEqual(r1["status"], "CANCELLED")
        self.assertIs(r1["is_paid"], False)
        self.assertEqual(r1["cancelled_by_user_id"], acc["id"])
        self.assertIsNotNone(r1["cancelled_at"])
        self.assertIsNone(r1["reviewed_by_user_id"])
        self.assertIsNone(r1["reviewed_at"])

        # 2. Employee DELETE /staff/leaves/{id}
        c2, r2 = await asgi_request(
            "DELETE", f"/staff/leaves/{l_teach_del}", token=teach_token
        )
        self.assertEqual(c2, 200, r2)
        self.assertEqual(r2["status"], "CANCELLED")
        self.assertEqual(r2["cancelled_by_user_id"], teach["id"])
        self.assertIsNotNone(r2["cancelled_at"])
        self.assertIsNone(r2["reviewed_by_user_id"])

        # 3. Teacher PATCH /teacher/leaves/{id}/cancel
        c3, r3 = await asgi_request(
            "PATCH", f"/teacher/leaves/{l_teach_patch}/cancel", token=teach_token
        )
        self.assertEqual(c3, 200, r3)
        self.assertEqual(r3["status"], "CANCELLED")
        self.assertEqual(r3["cancelled_by_user_id"], teach["id"])
        self.assertIsNotNone(r3["cancelled_at"])

        # 4. Approver without staff_leave:write blocked on admin delete -> 403
        c_no_w, _ = await asgi_request(
            "DELETE", f"/admin/rstaff/leaves/{l_adm_del_t}", token=approver_token
        )
        self.assertEqual(c_no_w, 403)

        # 5. Admin DELETE /admin/rstaff/leaves/{id} for TEACHING and NON_TEACHING
        for lid, expected_paid in [(l_adm_del_t, True), (l_adm_del_nt, False)]:
            ca, ra = await asgi_request(
                "DELETE", f"/admin/rstaff/leaves/{lid}", token=writer_token
            )
            self.assertEqual(ca, 200, ra)
            self.assertEqual(ra["status"], "CANCELLED")
            self.assertIs(ra["is_paid"], expected_paid)
            self.assertEqual(ra["cancelled_by_user_id"], writer_id)
            self.assertIsNotNone(ra["cancelled_at"])
            self.assertIsNone(ra["reviewed_by_user_id"])

        # Approve l_approved then verify finalized guards
        c_app, _ = await asgi_request(
            "PATCH",
            f"/admin/rstaff/leaves/{l_approved}/review",
            json_body={"status": "APPROVED"},
            token=approver_token,
        )
        self.assertEqual(c_app, 200)

        for method, path, tok in [
            ("PATCH", f"/staff/leaves/{l_approved}/cancel", teach_token),
            ("DELETE", f"/staff/leaves/{l_approved}", teach_token),
            ("PATCH", f"/teacher/leaves/{l_approved}/cancel", teach_token),
            ("DELETE", f"/admin/rstaff/leaves/{l_approved}", writer_token),
            ("DELETE", f"/staff/leaves/{l_teach_del}", teach_token),
            ("DELETE", f"/admin/rstaff/leaves/{l_adm_del_t}", writer_token),
        ]:
            c_err, _ = await asgi_request(method, path, token=tok)
            self.assertEqual(c_err, 400, f"Expected 400 for {method} {path}")

        # Approving a CANCELLED leave rejected cleanly (400)
        c_rev_canc, _ = await asgi_request(
            "PATCH",
            f"/admin/rstaff/leaves/{l_adm_del_t}/review",
            json_body={"status": "APPROVED"},
            token=approver_token,
        )
        self.assertEqual(c_rev_canc, 400)

        # Historical rows never physically deleted
        async with self.session_factory() as db:
            for lid in (
                l_acc_patch,
                l_teach_del,
                l_teach_patch,
                l_adm_del_t,
                l_adm_del_nt,
                l_approved,
            ):
                self.assertIsNotNone(await db.get(StaffLeave, lid))
            approved_row = await db.get(StaffLeave, l_approved)
            self.assertEqual(str(approved_row.reviewed_by_user_id), approver_id)
            self.assertIsNone(approved_row.cancelled_by_user_id)

        # Parent and Student remain forbidden (403)
        async with self.session_factory() as db:
            p_role = self.role_id_by_name["PARENT"]
            s_role = self.role_id_by_name["STUDENT"]
            p_user = User(
                email=f"p4b.parent.{suf}@ekdant.edu",
                phone_number=f"98{secrets.randbelow(90000000) + 10000000}",
                password_hash=hash_password("Password123!"),
                is_active=True,
            )
            s_user = User(
                email=f"p4b.student.{suf}@ekdant.edu",
                phone_number=f"97{secrets.randbelow(90000000) + 10000000}",
                password_hash=hash_password("Password123!"),
                is_active=True,
            )
            db.add_all([p_user, s_user])
            await db.flush()
            db.add_all([
                UserRole(user_id=str(p_user.id), role_id=p_role),
                UserRole(user_id=str(s_user.id), role_id=s_role),
            ])
            await db.commit()

        p_tok, _ = await self._login(f"p4b.parent.{suf}@ekdant.edu", "Password123!")
        s_tok, _ = await self._login(f"p4b.student.{suf}@ekdant.edu", "Password123!")
        for tok in (p_tok, s_tok):
            for method, path in [
                ("GET", "/staff/leaves"),
                ("POST", "/staff/leaves"),
                ("GET", "/teacher/leaves"),
                ("GET", "/admin/rstaff/leaves"),
            ]:
                body = (
                    {
                        "leave_type": "CASUAL",
                        "start_date": "2026-09-20",
                        "end_date": "2026-09-20",
                        "reason": "Blocked",
                    }
                    if method == "POST"
                    else None
                )
                c_blk, _ = await asgi_request(method, path, json_body=body, token=tok)
                self.assertEqual(c_blk, 403)


@unittest.skipUnless(
    PHASE4B_LEGACY_DB_URL,
    "PHASE4B_LEGACY_UPGRADE_DATABASE_URL not set; skipping Phase 4B backfill tests",
)
class Phase4BBackfillMigrationPostgresTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.engine = create_async_engine(PHASE4B_LEGACY_DB_URL, echo=False)
        self.session_factory = async_sessionmaker(
            bind=self.engine, class_=AsyncSession, expire_on_commit=False
        )

    async def asyncTearDown(self):
        await self.engine.dispose()

    async def test_backfill_classification_preserves_history_and_reports_unknowns(self):
        async with self.session_factory() as db:
            rows = (
                await db.execute(select(StaffLeave).order_by(StaffLeave.id.asc()))
            ).scalars().all()
            self.assertGreaterEqual(len(rows), 8)
            by_reason = {r.reason: r for r in rows}

            # Known UNPAID rows (trimmed + uppercased, across statuses) backfilled to False
            for key in ("legacy_unpaid_pending", "legacy_unpaid_approved_ws", "legacy_unpaid_cancelled"):
                row = by_reason[key]
                self.assertFalse(row.is_paid, f"Expected is_paid=False for {key}")

            self.assertEqual(by_reason["legacy_unpaid_pending"].status, "PENDING")
            self.assertEqual(by_reason["legacy_unpaid_approved_ws"].status, "APPROVED")
            self.assertEqual(by_reason["legacy_unpaid_approved_ws"].leave_type, "  unpaid ")
            self.assertEqual(by_reason["legacy_unpaid_cancelled"].status, "CANCELLED")

            # Known paid types preserved/normalized -> True
            for key in (
                "legacy_casual",
                "legacy_sick_ws",
                "legacy_annual",
                "legacy_earned_rejected",
            ):
                row = by_reason[key]
                self.assertTrue(row.is_paid, f"Expected is_paid=True for {key}")

            self.assertEqual(by_reason["legacy_earned_rejected"].status, "REJECTED")

            # Explicit reviewed Phase-4B override (CASUAL with is_paid=False and reviewed_by_user_id set) MUST survive reruns
            overridden = by_reason["reviewed_casual_override_unpaid"]
            self.assertFalse(overridden.is_paid)
            self.assertIsNotNone(overridden.reviewed_by_user_id)
            self.assertIsNotNone(overridden.reviewed_at)

            # Unknown leave_type NOT silently reclassified (keeps original True value)
            unknown_row = by_reason["legacy_unknown_sabbatical"]
            self.assertEqual(unknown_row.leave_type, "SABBATICAL")
            self.assertTrue(unknown_row.is_paid)

            # Payroll tables completely untouched
            hist = (await db.execute(select(SalaryHistory))).scalars().all()
            ledg = (await db.execute(select(TeacherSalaryLedger))).scalars().all()
            self.assertEqual(len(hist), 1)
            self.assertEqual(hist[0].net_salary, Decimal("30000.00"))
            self.assertEqual(len(ledg), 1)
            self.assertEqual(ledg[0].source, "LEGACY")

            # Read-only backfill inspection helper reports 0 pending known backfill and surfaces unknown type
            report = await analyze_leave_classification_backfill(db)
            print("\n=== PHASE 4B LEAVE BACKFILL REVIEW REPORT ===")
            print(json.dumps(report, indent=2))
            self.assertEqual(report["pending_known_backfill_total"], 0)
            self.assertEqual(len(report["unknown_leave_types"]), 1)
            self.assertEqual(
                report["unknown_leave_types"][0]["normalized_leave_type"],
                "SABBATICAL",
            )
            self.assertEqual(
                report["unknown_leave_types"][0]["row_ids"],
                [unknown_row.id],
            )
