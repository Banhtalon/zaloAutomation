from __future__ import annotations

import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from db import database as db_module
from repositories.audit_repository import AuditRepository
from services.report_email_service import MANAGER_EMAIL_ALLOWLIST
from services.teacher_reminder_email_service import (
    TEACHER_EMAIL_ACTION_TYPE,
    TeacherReminderEmailError,
    build_teacher_reminder_email_package,
    is_teacher_smtp_configured,
    send_teacher_reminder_email,
)


def _sample_report_payload() -> dict:
    return {
        "kind": "teacher_ops_report",
        "generated_at": "2026-11-28T10:00:00+07:00",
        "kpis": {"total_teachers": 4, "teachers_with_issues": 3, "total_classes": 4},
        "teachers": [
            {
                "teacher_key": "alpha.gv@mindx.net.vn",
                "teacher_name": "Nguyen Van Alpha",
                "email": "alpha.gv@mindx.net.vn",
                "email_verified_from_lms": True,
                "class_count": 1,
                "classes_with_issues": 1,
                "total_issues": 2,
            },
            {
                "teacher_key": "beta.gv@gmail.com",
                "teacher_name": "Tran Thi Beta",
                "email": "beta.gv@gmail.com",
                "email_verified_from_lms": True,
                "class_count": 1,
                "classes_with_issues": 1,
                "total_issues": 1,
            },
            {
                "teacher_key": "noemail.gv",
                "teacher_name": "Le Khong Email",
                "email": "",
                "email_verified_from_lms": False,
                "class_count": 1,
                "classes_with_issues": 1,
                "total_issues": 1,
            },
            {
                "teacher_key": "clean.gv@mindx.com.vn",
                "teacher_name": "Pham Hoan Thanh",
                "email": "clean.gv@mindx.com.vn",
                "email_verified_from_lms": True,
                "class_count": 1,
                "classes_with_issues": 0,
                "total_issues": 0,
            },
        ],
        "classes": [
            {
                "class_code": "VT-C-JSA01",
                "block": "Coding",
                "current_session": 6,
                "main_teacher_key": "alpha.gv@mindx.net.vn",
                "has_issues": True,
                "issue_tags": ["Thiếu điểm danh B6", "Chưa chấm 3 BTVN"],
                "lms_url": "https://lms.mindx.edu.vn/class/c1",
                "teaching_url": "https://teachingmindx.top/hocsinh.php?class_code=VT-C-JSA01",
            },
            {
                "class_code": "VT-R-ARM02",
                "block": "Robotics",
                "current_session": 14,
                "main_teacher_key": "beta.gv@gmail.com",
                "has_issues": True,
                "issue_tags": ["Thiếu thư cuối khóa B14"],
                "lms_url": "https://lms.mindx.edu.vn/class/c2",
                "teaching_url": "https://teachingmindx.top/hocsinh.php?class_code=VT-R-ARM02",
            },
            {
                "class_code": "VT-C-NOEMAIL",
                "block": "Coding",
                "current_session": 3,
                "main_teacher_key": "noemail.gv",
                "has_issues": True,
                "issue_tags": ["Chưa NX Zalo"],
            },
            {
                "class_code": "VT-C-CLEAN",
                "block": "Coding",
                "current_session": 5,
                "main_teacher_key": "clean.gv@mindx.com.vn",
                "has_issues": False,
                "issue_tags": [],
            },
        ],
    }


class TeacherReminderEmailTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self._orig_db_path = db_module.DB_PATH
        db_module.DB_PATH = str(Path(self._tmpdir.name) / "test_teacher_email.db")
        db_module.init_db()
        self.audit_repo = AuditRepository()

    async def asyncTearDown(self) -> None:
        db_module.DB_PATH = self._orig_db_path
        self._tmpdir.cleanup()

    def test_manager_email_allowlist_remains_untouched(self) -> None:
        self.assertGreaterEqual(len(MANAGER_EMAIL_ALLOWLIST), 1)
        self.assertNotIn("alpha.gv@mindx.net.vn", MANAGER_EMAIL_ALLOWLIST)
        self.assertNotIn("beta.gv@gmail.com", MANAGER_EMAIL_ALLOWLIST)

    def test_build_package_supports_mindx_and_verified_gmail_and_rejects_unverified_or_clean(self) -> None:
        payload = _sample_report_payload()

        pkg_mindx = build_teacher_reminder_email_package(
            payload,
            teacher_key="alpha.gv@mindx.net.vn",
            snapshot_job_id=55,
        )
        self.assertEqual(pkg_mindx["recipient_email"], "alpha.gv@mindx.net.vn")
        self.assertEqual(pkg_mindx["issue_class_count"], 1)
        self.assertEqual(len(pkg_mindx["preview_digest"]), 64)
        self.assertIn("VT-C-JSA01", pkg_mindx["html_body"])

        # Verified LMS teacher with @gmail.com is allowed
        pkg_gmail = build_teacher_reminder_email_package(
            payload,
            teacher_key="beta.gv@gmail.com",
            snapshot_job_id=55,
        )
        self.assertEqual(pkg_gmail["recipient_email"], "beta.gv@gmail.com")

        # Unverified / missing email -> 422
        with self.assertRaises(TeacherReminderEmailError) as missing_err:
            build_teacher_reminder_email_package(payload, teacher_key="noemail.gv", snapshot_job_id=55)
        self.assertEqual(missing_err.exception.status_code, 422)
        self.assertEqual(missing_err.exception.code, "TEACHER_EMAIL_UNAVAILABLE")

        # Zero issues -> 422
        with self.assertRaises(TeacherReminderEmailError) as clean_err:
            build_teacher_reminder_email_package(
                payload, teacher_key="clean.gv@mindx.com.vn", snapshot_job_id=55
            )
        self.assertEqual(clean_err.exception.status_code, 422)
        self.assertEqual(clean_err.exception.code, "TEACHER_NO_ISSUES_TO_REMIND")

        # Unknown teacher -> 404
        with self.assertRaises(TeacherReminderEmailError) as not_found_err:
            build_teacher_reminder_email_package(payload, teacher_key="nobody@mindx.net.vn")
        self.assertEqual(not_found_err.exception.status_code, 404)

    async def test_send_requires_confirm_and_matching_digest_and_respects_isolated_mode(self) -> None:
        payload = _sample_report_payload()
        pkg = build_teacher_reminder_email_package(
            payload, teacher_key="alpha.gv@mindx.net.vn", snapshot_job_id=77
        )

        # confirm_send=False -> 400
        with self.assertRaises(TeacherReminderEmailError) as no_confirm:
            await send_teacher_reminder_email(
                payload,
                teacher_key="alpha.gv@mindx.net.vn",
                snapshot_job_id=77,
                expected_preview_digest=pkg["preview_digest"],
                confirm_send=False,
                audit_repo=self.audit_repo,
            )
        self.assertEqual(no_confirm.exception.status_code, 400)
        self.assertEqual(no_confirm.exception.code, "EMAIL_CONFIRMATION_REQUIRED")

        # Wrong preview_digest -> 409
        with self.assertRaises(TeacherReminderEmailError) as bad_digest:
            await send_teacher_reminder_email(
                payload,
                teacher_key="alpha.gv@mindx.net.vn",
                snapshot_job_id=77,
                expected_preview_digest="0" * 64,
                confirm_send=True,
                audit_repo=self.audit_repo,
            )
        self.assertEqual(bad_digest.exception.status_code, 409)
        self.assertEqual(bad_digest.exception.code, "PREVIEW_DIGEST_MISMATCH")

        # Isolated quality mode -> DRY_RUN_PREVIEW, 0 SMTP calls
        with (
            patch.dict(os.environ, {"ZALO_QUALITY_ISOLATED": "1"}),
            patch("services.teacher_reminder_email_service._deliver_smtp_message") as deliver_mock,
        ):
            self.assertFalse(
                is_teacher_smtp_configured(
                    smtp_host="smtp.gmail.com",
                    smtp_username="sender@mindx.net.vn",
                    smtp_password="secret",
                    smtp_from="sender@mindx.net.vn",
                )
            )
            res = await send_teacher_reminder_email(
                payload,
                teacher_key="alpha.gv@mindx.net.vn",
                snapshot_job_id=77,
                expected_preview_digest=pkg["preview_digest"],
                confirm_send=True,
                smtp_host="smtp.gmail.com",
                smtp_username="sender@mindx.net.vn",
                smtp_password="secret",
                smtp_from="sender@mindx.net.vn",
                audit_repo=self.audit_repo,
            )
        deliver_mock.assert_not_called()
        self.assertEqual(res["delivery_status"], "DRY_RUN_PREVIEW")

    async def test_send_verified_duplicate_guard_and_log_redaction(self) -> None:
        payload = _sample_report_payload()
        pkg = build_teacher_reminder_email_package(
            payload, teacher_key="alpha.gv@mindx.net.vn", snapshot_job_id=88
        )
        logged_calls: list[tuple] = []

        def _capture_log(*args, **kwargs):
            logged_calls.append((args, kwargs))

        with (
            patch.dict(os.environ, {"ZALO_QUALITY_ISOLATED": "0"}),
            patch("services.teacher_reminder_email_service._deliver_smtp_message", return_value={}),
            patch("services.teacher_reminder_email_service.log_message", side_effect=_capture_log),
        ):
            first = await send_teacher_reminder_email(
                payload,
                teacher_key="alpha.gv@mindx.net.vn",
                snapshot_job_id=88,
                expected_preview_digest=pkg["preview_digest"],
                confirm_send=True,
                smtp_host="smtp.gmail.com",
                smtp_username="sender@mindx.net.vn",
                smtp_password="secret",
                smtp_from="sender@mindx.net.vn",
                audit_repo=self.audit_repo,
            )
            self.assertEqual(first["delivery_status"], "SENT_SMTP")
            self.assertEqual(await self.audit_repo.count_unresolved(), 0)

            # Verify recent verified lookup finds it
            recent = await self.audit_repo.list_recent_verified_teacher_reminders()
            self.assertIn("teacher:alpha.gv@mindx.net.vn", recent)

            # Duplicate send within 300s without confirm_duplicate -> 409
            with self.assertRaises(TeacherReminderEmailError) as dup_err:
                await send_teacher_reminder_email(
                    payload,
                    teacher_key="alpha.gv@mindx.net.vn",
                    snapshot_job_id=88,
                    expected_preview_digest=pkg["preview_digest"],
                    confirm_send=True,
                    confirm_duplicate=False,
                    smtp_host="smtp.gmail.com",
                    smtp_username="sender@mindx.net.vn",
                    smtp_password="secret",
                    smtp_from="sender@mindx.net.vn",
                    audit_repo=self.audit_repo,
                )
            self.assertEqual(dup_err.exception.status_code, 409)
            self.assertEqual(dup_err.exception.code, "DUPLICATE_EMAIL_SEND")

            # Explicit confirm_duplicate=True succeeds
            second = await send_teacher_reminder_email(
                payload,
                teacher_key="alpha.gv@mindx.net.vn",
                snapshot_job_id=88,
                expected_preview_digest=pkg["preview_digest"],
                confirm_send=True,
                confirm_duplicate=True,
                smtp_host="smtp.gmail.com",
                smtp_username="sender@mindx.net.vn",
                smtp_password="secret",
                smtp_from="sender@mindx.net.vn",
                audit_repo=self.audit_repo,
            )
            self.assertEqual(second["delivery_status"], "SENT_SMTP")
            self.assertNotEqual(first["audit_id"], second["audit_id"])
            self.assertEqual(await self.audit_repo.count_unresolved(), 0)

        # Raw email must NOT leak into log message text OR structured kwargs
        self.assertGreaterEqual(len(logged_calls), 2)
        for args, kwargs in logged_calls:
            self.assertNotIn("alpha.gv@mindx.net.vn", str(args))
            self.assertNotIn("alpha.gv@mindx.net.vn", str(kwargs))

    async def test_send_closes_audit_on_before_write_refused_and_unknown_failures(self) -> None:
        payload = _sample_report_payload()
        pkg = build_teacher_reminder_email_package(
            payload, teacher_key="beta.gv@gmail.com", snapshot_job_id=99
        )

        # 1. Before-write failure -> FAILED_BEFORE_WRITE (unresolved remains 0)
        before_err = RuntimeError("auth failed")
        setattr(before_err, "_smtp_before_write", True)
        with (
            patch.dict(os.environ, {"ZALO_QUALITY_ISOLATED": "0"}),
            patch("services.teacher_reminder_email_service._deliver_smtp_message", side_effect=before_err),
        ):
            with self.assertRaises(TeacherReminderEmailError) as exc1:
                await send_teacher_reminder_email(
                    payload,
                    teacher_key="beta.gv@gmail.com",
                    snapshot_job_id=99,
                    expected_preview_digest=pkg["preview_digest"],
                    confirm_send=True,
                    smtp_host="smtp.gmail.com",
                    smtp_username="sender@mindx.net.vn",
                    smtp_password="secret",
                    smtp_from="sender@mindx.net.vn",
                    audit_repo=self.audit_repo,
                )
        self.assertEqual(exc1.exception.extra["outcome"], "FAILED_BEFORE_WRITE")
        self.assertEqual(await self.audit_repo.count_unresolved(), 0)

        # 2. Refused recipient -> FAILED_AFTER_WRITE (unresolved remains 0)
        with (
            patch.dict(os.environ, {"ZALO_QUALITY_ISOLATED": "0"}),
            patch(
                "services.teacher_reminder_email_service._deliver_smtp_message",
                return_value={"beta.gv@gmail.com": (550, b"No such user")},
            ),
        ):
            with self.assertRaises(TeacherReminderEmailError) as exc2:
                await send_teacher_reminder_email(
                    payload,
                    teacher_key="beta.gv@gmail.com",
                    snapshot_job_id=99,
                    expected_preview_digest=pkg["preview_digest"],
                    confirm_send=True,
                    smtp_host="smtp.gmail.com",
                    smtp_username="sender@mindx.net.vn",
                    smtp_password="secret",
                    smtp_from="sender@mindx.net.vn",
                    audit_repo=self.audit_repo,
                )
        self.assertEqual(exc2.exception.code, "SMTP_RECIPIENT_REFUSED")
        self.assertEqual(exc2.exception.extra["outcome"], "FAILED_AFTER_WRITE")
        self.assertEqual(await self.audit_repo.count_unresolved(), 0)

        # 3. Unknown mid-transfer error -> UNKNOWN audit recorded
        with (
            patch.dict(os.environ, {"ZALO_QUALITY_ISOLATED": "0"}),
            patch(
                "services.teacher_reminder_email_service._deliver_smtp_message",
                side_effect=TimeoutError("socket reset"),
            ),
        ):
            with self.assertRaises(TeacherReminderEmailError) as exc3:
                await send_teacher_reminder_email(
                    payload,
                    teacher_key="beta.gv@gmail.com",
                    snapshot_job_id=99,
                    expected_preview_digest=pkg["preview_digest"],
                    confirm_send=True,
                    smtp_host="smtp.gmail.com",
                    smtp_username="sender@mindx.net.vn",
                    smtp_password="secret",
                    smtp_from="sender@mindx.net.vn",
                    audit_repo=self.audit_repo,
                )
        self.assertEqual(exc3.exception.extra["outcome"], "UNKNOWN")
        audits = await self.audit_repo.list_recent_smtp_send_audits(
            "teacher:beta.gv@gmail.com",
            action_type=TEACHER_EMAIL_ACTION_TYPE,
        )
        self.assertEqual(len(audits), 3)


if __name__ == "__main__":
    unittest.main()
