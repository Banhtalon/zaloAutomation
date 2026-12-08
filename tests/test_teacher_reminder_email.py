from __future__ import annotations

import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from db import database as db_module
from repositories.audit_repository import AuditRepository
from services.report_email_service import MANAGER_EMAIL_ALLOWLIST, OWNER_TRIAL_EMAIL
from services.teacher_reminder_email_service import (
    MAX_BATCH_TEACHER_REMINDERS,
    TEACHER_EMAIL_ACTION_TYPE,
    TEACHER_MANAGER_EMAIL_ACTION_TYPE,
    TeacherReminderEmailError,
    build_teacher_batch_reminder_preview,
    build_teacher_manager_csv,
    build_teacher_manager_report_email_package,
    build_teacher_reminder_email_package,
    is_teacher_smtp_configured,
    resolve_teacher_manager_recipients,
    send_teacher_batch_reminder_emails,
    send_teacher_manager_report_email,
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
                "username": "alpha.gv",
                "blocks": ["CODING"],
                "email": "alpha.gv@mindx.net.vn",
                "email_verified_from_lms": True,
                "total_classes": 1,
                "class_count": 1,
                "classes_with_issues": 1,
                "att_summary_issues_classes": 1,
                "missing_lms_comments_classes": 1,
                "missing_zalo_classes": 0,
                "btvn_ungraded_total": 3,
                "checkpoint_ungraded_total": 1,
                "spck_issues_total": 0,
                "s14_missing_letters_total": 0,
                "teaching_issues_classes": 0,
                "total_issue_score": 28,
                "has_issues": True,
                "total_issues": 2,
            },
            {
                "teacher_key": "beta.gv@gmail.com",
                "teacher_name": "Tran Thi Beta",
                "username": "beta.gv",
                "blocks": ["ROBOTICS"],
                "email": "beta.gv@gmail.com",
                "email_verified_from_lms": True,
                "total_classes": 1,
                "class_count": 1,
                "classes_with_issues": 1,
                "att_summary_issues_classes": 0,
                "missing_lms_comments_classes": 0,
                "missing_zalo_classes": 0,
                "btvn_ungraded_total": 0,
                "checkpoint_ungraded_total": 0,
                "spck_issues_total": 1,
                "s14_missing_letters_total": 1,
                "teaching_issues_classes": 0,
                "total_issue_score": 6,
                "has_issues": True,
                "total_issues": 1,
            },
            {
                "teacher_key": "noemail.gv",
                "teacher_name": "Le Khong Email",
                "username": "noemail.gv",
                "blocks": ["CODING"],
                "email": "",
                "email_verified_from_lms": False,
                "total_classes": 1,
                "class_count": 1,
                "classes_with_issues": 1,
                "att_summary_issues_classes": 0,
                "missing_lms_comments_classes": 0,
                "missing_zalo_classes": 1,
                "btvn_ungraded_total": 0,
                "checkpoint_ungraded_total": 0,
                "spck_issues_total": 0,
                "s14_missing_letters_total": 0,
                "teaching_issues_classes": 0,
                "total_issue_score": 10,
                "has_issues": True,
                "total_issues": 1,
            },
            {
                "teacher_key": "clean.gv@mindx.com.vn",
                "teacher_name": "Pham Hoan Thanh",
                "username": "clean.gv",
                "blocks": ["CODING"],
                "email": "clean.gv@mindx.com.vn",
                "email_verified_from_lms": True,
                "total_classes": 1,
                "class_count": 1,
                "classes_with_issues": 0,
                "att_summary_issues_classes": 0,
                "missing_lms_comments_classes": 0,
                "missing_zalo_classes": 0,
                "btvn_ungraded_total": 0,
                "checkpoint_ungraded_total": 0,
                "spck_issues_total": 0,
                "s14_missing_letters_total": 0,
                "teaching_issues_classes": 0,
                "total_issue_score": 0,
                "has_issues": False,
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

    def test_manager_email_allowlist_modes_html_polish_and_csv_sanitization(self) -> None:
        mode_trial, rec_trial = resolve_teacher_manager_recipients("trial")
        self.assertEqual(mode_trial, "trial")
        self.assertEqual(rec_trial, [OWNER_TRIAL_EMAIL])

        mode_off, rec_off = resolve_teacher_manager_recipients("official")
        self.assertEqual(mode_off, "official")
        self.assertEqual(rec_off, list(MANAGER_EMAIL_ALLOWLIST))

        with self.assertRaises(TeacherReminderEmailError) as bad_mode:
            resolve_teacher_manager_recipients("unknown")
        self.assertEqual(bad_mode.exception.status_code, 422)
        self.assertEqual(bad_mode.exception.code, "INVALID_RECIPIENT_MODE")

        with self.assertRaises(TeacherReminderEmailError) as unauth_rec:
            resolve_teacher_manager_recipients("official", ["attacker@evil.example"])
        self.assertEqual(unauth_rec.exception.status_code, 422)
        self.assertEqual(unauth_rec.exception.code, "UNAUTHORIZED_EMAIL_RECIPIENT")

        # Trial mode MUST block sending to non-owner official manager
        with self.assertRaises(TeacherReminderEmailError) as trial_non_owner:
            resolve_teacher_manager_recipients("trial", [MANAGER_EMAIL_ALLOWLIST[-1]])
        self.assertEqual(trial_non_owner.exception.status_code, 422)
        self.assertEqual(trial_non_owner.exception.code, "UNAUTHORIZED_EMAIL_RECIPIENT")

        # Blank-only requested_recipients MUST raise 422 instead of silently downgrading official
        with self.assertRaises(TeacherReminderEmailError) as blank_rec:
            resolve_teacher_manager_recipients("official", ["", "   "])
        self.assertEqual(blank_rec.exception.status_code, 422)
        self.assertEqual(blank_rec.exception.code, "INVALID_EMAIL_RECIPIENTS")

        payload = _sample_report_payload()
        payload["kpis"]["s14_letter_issues_total"] = 2
        payload["classes"][0]["lms_url"] = "javascript:alert(1)"
        pkg = build_teacher_manager_report_email_package(
            payload,
            recipient_mode="official",
            only_issues=True,
            snapshot_job_id=505,
        )
        # Reversed official recipients MUST produce identical recipients_sha256 & preview_digest
        pkg_reversed = build_teacher_manager_report_email_package(
            payload,
            recipient_mode="official",
            requested_recipients=list(reversed(MANAGER_EMAIL_ALLOWLIST)),
            only_issues=True,
            snapshot_job_id=505,
        )
        self.assertEqual(pkg["recipients_sha256"], pkg_reversed["recipients_sha256"])
        self.assertEqual(pkg["preview_digest"], pkg_reversed["preview_digest"])
        self.assertEqual(pkg["recipients"], list(MANAGER_EMAIL_ALLOWLIST))
        self.assertEqual(pkg["teacher_row_count"], 3)
        self.assertEqual(pkg["clean_teacher_count"], 1)
        self.assertEqual(pkg["filename"], "Bao_Cao_Cong_Viec_GV_20261128.csv")
        # Visual Zalo-grade HTML polish assertions + s14_letter_issues_total + safe URL scheme
        html_out = pkg["html_body"]
        self.assertIn("<colgroup>", html_out)
        self.assertIn("#0f172a", html_out)
        self.assertIn("#fff5f5", html_out)
        self.assertIn('id="group-ops-urgent"', html_out)
        self.assertIn('id="group-grading-spck"', html_out)
        self.assertIn('id="group-clean-teachers"', html_out)
        self.assertIn('id="group-classes-detail"', html_out)
        self.assertIn("SPCK &amp; Teaching: 2", html_out)
        self.assertNotIn("javascript:alert", html_out)
        self.assertIn("check_nhanxet.php?instructor=", html_out)
        self.assertIn("Pham Hoan Thanh", html_out)

        # CSV formula injection safety
        csv_out = build_teacher_manager_csv(
            [
                {
                    "teacher_key": "x",
                    "teacher_name": "=CMD|' /C calc'!A0",
                    "username": "+evil",
                    "blocks": ["CODING"],
                    "total_classes": 1,
                    "has_issues": True,
                }
            ],
            [],
            only_issues=True,
        )
        self.assertTrue(csv_out.startswith("\ufeff"))
        self.assertIn("'=CMD|", csv_out)
        self.assertIn("'+evil", csv_out)

        # Clean campus report shows green banner
        clean_payload = {
            "kind": "teacher_ops_report",
            "generated_at": "2026-11-28T10:00:00+07:00",
            "kpis": {"total_teachers": 1, "teachers_with_issues": 0, "total_classes": 1},
            "teachers": [payload["teachers"][3]],
            "classes": [payload["classes"][3]],
        }
        clean_pkg = build_teacher_manager_report_email_package(
            clean_payload, recipient_mode="trial", only_issues=True, snapshot_job_id=506
        )
        self.assertIn("[THỬ NGHIỆM]", clean_pkg["subject"])
        self.assertIn("100% giáo viên đã hoàn thành đầy đủ", clean_pkg["html_body"])

    async def test_send_manager_email_confirm_digest_csv_duplicate_partial_refusal_and_redaction(self) -> None:
        payload = _sample_report_payload()
        pkg = build_teacher_manager_report_email_package(
            payload, recipient_mode="official", only_issues=True, snapshot_job_id=601
        )

        # confirm_send=False -> 400
        with self.assertRaises(TeacherReminderEmailError) as no_confirm:
            await send_teacher_manager_report_email(
                payload,
                recipient_mode="official",
                only_issues=True,
                snapshot_job_id=601,
                expected_preview_digest=pkg["preview_digest"],
                confirm_send=False,
                audit_repo=self.audit_repo,
            )
        self.assertEqual(no_confirm.exception.status_code, 400)

        # Wrong digest -> 409
        with self.assertRaises(TeacherReminderEmailError) as bad_digest:
            await send_teacher_manager_report_email(
                payload,
                recipient_mode="official",
                only_issues=True,
                snapshot_job_id=601,
                expected_preview_digest="f" * 64,
                confirm_send=True,
                audit_repo=self.audit_repo,
            )
        self.assertEqual(bad_digest.exception.status_code, 409)

        # Isolated mode -> DRY_RUN_PREVIEW, 0 SMTP calls
        with (
            patch.dict(os.environ, {"ZALO_QUALITY_ISOLATED": "1"}),
            patch("services.teacher_reminder_email_service._deliver_smtp_message") as deliver_mock,
        ):
            dry = await send_teacher_manager_report_email(
                payload,
                recipient_mode="official",
                only_issues=True,
                snapshot_job_id=601,
                expected_preview_digest=pkg["preview_digest"],
                confirm_send=True,
                smtp_host="smtp.gmail.com",
                smtp_username="sender@mindx.net.vn",
                smtp_password="secret",
                smtp_from="sender@mindx.net.vn",
                audit_repo=self.audit_repo,
            )
        deliver_mock.assert_not_called()
        self.assertEqual(dry["delivery_status"], "DRY_RUN_PREVIEW")

        # Verified send attaches CSV + duplicate guard + zero raw manager email in logs
        captured_messages = []
        logged_calls: list[tuple] = []

        def _fake_deliver(**kwargs):
            captured_messages.append(kwargs["message"])
            return {}

        with (
            patch.dict(os.environ, {"ZALO_QUALITY_ISOLATED": "0"}),
            patch("services.teacher_reminder_email_service._deliver_smtp_message", side_effect=_fake_deliver),
            patch("services.teacher_reminder_email_service.log_message", side_effect=lambda *a, **kw: logged_calls.append((a, kw))),
        ):
            sent = await send_teacher_manager_report_email(
                payload,
                recipient_mode="official",
                only_issues=True,
                snapshot_job_id=601,
                expected_preview_digest=pkg["preview_digest"],
                confirm_send=True,
                smtp_host="smtp.gmail.com",
                smtp_username="sender@mindx.net.vn",
                smtp_password="secret",
                smtp_from="sender@mindx.net.vn",
                audit_repo=self.audit_repo,
            )
            self.assertEqual(sent["delivery_status"], "SENT_SMTP")
            self.assertEqual(await self.audit_repo.count_unresolved(), 0)
            self.assertEqual(len(captured_messages), 1)
            attachments = list(captured_messages[0].iter_attachments())
            self.assertEqual(len(attachments), 1)
            self.assertEqual(attachments[0].get_filename(), pkg["filename"])

            # Duplicate within 300s -> 409
            with self.assertRaises(TeacherReminderEmailError) as dup:
                await send_teacher_manager_report_email(
                    payload,
                    recipient_mode="official",
                    only_issues=True,
                    snapshot_job_id=601,
                    expected_preview_digest=pkg["preview_digest"],
                    confirm_send=True,
                    confirm_duplicate=False,
                    smtp_host="smtp.gmail.com",
                    smtp_username="sender@mindx.net.vn",
                    smtp_password="secret",
                    smtp_from="sender@mindx.net.vn",
                    audit_repo=self.audit_repo,
                )
            self.assertEqual(dup.exception.code, "DUPLICATE_EMAIL_SEND")

            # Partial refusal records hashed accepted_recipients (0 raw emails in after_state)
            with patch(
                "services.teacher_reminder_email_service._deliver_smtp_message",
                return_value={MANAGER_EMAIL_ALLOWLIST[-1]: (550, b"Refused")},
            ):
                with self.assertRaises(TeacherReminderEmailError) as partial_err:
                    await send_teacher_manager_report_email(
                        payload,
                        recipient_mode="official",
                        only_issues=True,
                        snapshot_job_id=601,
                        expected_preview_digest=pkg["preview_digest"],
                        confirm_send=True,
                        confirm_duplicate=True,
                        smtp_host="smtp.gmail.com",
                        smtp_username="sender@mindx.net.vn",
                        smtp_password="secret",
                        smtp_from="sender@mindx.net.vn",
                        audit_repo=self.audit_repo,
                    )
            self.assertEqual(partial_err.exception.code, "SMTP_RECIPIENT_REFUSED")
            self.assertEqual(partial_err.exception.extra["outcome"], "FAILED_AFTER_WRITE")
            self.assertEqual(await self.audit_repo.count_unresolved(), 0)

            # All recipients refused -> FAILED_BEFORE_WRITE
            with patch(
                "services.teacher_reminder_email_service._deliver_smtp_message",
                return_value={r: (550, b"Refused") for r in MANAGER_EMAIL_ALLOWLIST},
            ):
                with self.assertRaises(TeacherReminderEmailError) as all_refused:
                    await send_teacher_manager_report_email(
                        payload,
                        recipient_mode="official",
                        only_issues=True,
                        snapshot_job_id=601,
                        expected_preview_digest=pkg["preview_digest"],
                        confirm_send=True,
                        confirm_duplicate=True,
                        smtp_host="smtp.gmail.com",
                        smtp_username="sender@mindx.net.vn",
                        smtp_password="secret",
                        smtp_from="sender@mindx.net.vn",
                        audit_repo=self.audit_repo,
                    )
            self.assertEqual(all_refused.exception.extra["outcome"], "FAILED_BEFORE_WRITE")
            self.assertEqual(await self.audit_repo.count_unresolved(), 0)

            # Before-write SMTP exception -> FAILED_BEFORE_WRITE
            before_err = RuntimeError("auth fail")
            setattr(before_err, "_smtp_before_write", True)
            with patch("services.teacher_reminder_email_service._deliver_smtp_message", side_effect=before_err):
                with self.assertRaises(TeacherReminderEmailError) as bw_err:
                    await send_teacher_manager_report_email(
                        payload,
                        recipient_mode="official",
                        only_issues=True,
                        snapshot_job_id=601,
                        expected_preview_digest=pkg["preview_digest"],
                        confirm_send=True,
                        confirm_duplicate=True,
                        smtp_host="smtp.gmail.com",
                        smtp_username="sender@mindx.net.vn",
                        smtp_password="secret",
                        smtp_from="sender@mindx.net.vn",
                        audit_repo=self.audit_repo,
                    )
            self.assertEqual(bw_err.exception.extra["outcome"], "FAILED_BEFORE_WRITE")
            self.assertEqual(await self.audit_repo.count_unresolved(), 0)

            # Mid-transfer unknown exception -> UNKNOWN
            with patch("services.teacher_reminder_email_service._deliver_smtp_message", side_effect=TimeoutError("reset")):
                with self.assertRaises(TeacherReminderEmailError) as unk_err:
                    await send_teacher_manager_report_email(
                        payload,
                        recipient_mode="official",
                        only_issues=True,
                        snapshot_job_id=601,
                        expected_preview_digest=pkg["preview_digest"],
                        confirm_send=True,
                        confirm_duplicate=True,
                        smtp_host="smtp.gmail.com",
                        smtp_username="sender@mindx.net.vn",
                        smtp_password="secret",
                        smtp_from="sender@mindx.net.vn",
                        audit_repo=self.audit_repo,
                    )
            self.assertEqual(unk_err.exception.extra["outcome"], "UNKNOWN")

        # Verify zero raw manager emails in logs or audit after_state
        for args, kwargs in logged_calls:
            for mgr_email in MANAGER_EMAIL_ALLOWLIST:
                self.assertNotIn(mgr_email, str(args))
                self.assertNotIn(mgr_email, str(kwargs))
        mgr_audits = await self.audit_repo.list_recent_smtp_send_audits(
            "teacher_mgr:official",
            action_type=TEACHER_MANAGER_EMAIL_ACTION_TYPE,
        )
        self.assertEqual(len(mgr_audits), 5)
        for audit in mgr_audits:
            for mgr_email in MANAGER_EMAIL_ALLOWLIST:
                self.assertNotIn(mgr_email, str(audit.get("after_state")))

    async def test_batch_reminder_preview_and_send_with_isolation_and_partial_failures(self) -> None:
        payload = _sample_report_payload()

        # 1. Default preview (teacher_keys=None) picks eligible LMS-verified teachers and lists skipped
        preview_all = build_teacher_batch_reminder_preview(payload, snapshot_job_id=701)
        self.assertEqual(preview_all["eligible_count"], 2)
        self.assertEqual(preview_all["skipped_count"], 1)
        self.assertEqual(preview_all["skipped_items"][0]["code"], "TEACHER_EMAIL_UNAVAILABLE")

        # Order-independent deterministic digest
        preview_rev = build_teacher_batch_reminder_preview(
            payload,
            teacher_keys=["beta.gv@gmail.com", "alpha.gv@mindx.net.vn"],
            snapshot_job_id=701,
        )
        preview_fwd = build_teacher_batch_reminder_preview(
            payload,
            teacher_keys=["alpha.gv@mindx.net.vn", "beta.gv@gmail.com"],
            snapshot_job_id=701,
        )
        self.assertEqual(preview_rev["batch_preview_digest"], preview_fwd["batch_preview_digest"])

        # Empty or >30 selection rejected with 422
        with self.assertRaises(TeacherReminderEmailError) as empty_err:
            build_teacher_batch_reminder_preview(payload, teacher_keys=[], snapshot_job_id=701)
        self.assertEqual(empty_err.exception.code, "EMPTY_TEACHER_SELECTION")
        with self.assertRaises(TeacherReminderEmailError) as over_err:
            build_teacher_batch_reminder_preview(
                payload,
                teacher_keys=[f"t{i}" for i in range(MAX_BATCH_TEACHER_REMINDERS + 1)],
                snapshot_job_id=701,
            )
        self.assertEqual(over_err.exception.code, "BATCH_LIMIT_EXCEEDED")

        # confirm_send=False -> 400; digest mismatch -> 409
        with self.assertRaises(TeacherReminderEmailError) as no_confirm:
            await send_teacher_batch_reminder_emails(
                payload,
                teacher_keys=["alpha.gv@mindx.net.vn"],
                snapshot_job_id=701,
                expected_batch_preview_digest=preview_fwd["batch_preview_digest"],
                confirm_send=False,
                audit_repo=self.audit_repo,
            )
        self.assertEqual(no_confirm.exception.code, "EMAIL_CONFIRMATION_REQUIRED")

        with self.assertRaises(TeacherReminderEmailError) as bad_digest:
            await send_teacher_batch_reminder_emails(
                payload,
                teacher_keys=["alpha.gv@mindx.net.vn", "beta.gv@gmail.com"],
                snapshot_job_id=701,
                expected_batch_preview_digest="wrong-digest",
                confirm_send=True,
                audit_repo=self.audit_repo,
            )
        self.assertEqual(bad_digest.exception.code, "PREVIEW_DIGEST_MISMATCH")

        # Isolated mode -> DRY_RUN_PREVIEW without network calls
        with patch.dict(os.environ, {"ZALO_QUALITY_ISOLATED": "1"}):
            dry_res = await send_teacher_batch_reminder_emails(
                payload,
                teacher_keys=["alpha.gv@mindx.net.vn", "beta.gv@gmail.com"],
                snapshot_job_id=701,
                expected_batch_preview_digest=preview_fwd["batch_preview_digest"],
                confirm_send=True,
                smtp_host="smtp.gmail.com",
                smtp_username="sender@mindx.net.vn",
                smtp_password="secret",
                smtp_from="sender@mindx.net.vn",
                audit_repo=self.audit_repo,
            )
        self.assertTrue(dry_res["ok"])
        self.assertEqual(dry_res["delivery_status"], "DRY_RUN_PREVIEW")
        self.assertEqual(dry_res["dry_run_count"], 2)

        # Live SMTP mode: first teacher succeeds, second fails -> PARTIAL isolated cleanly, zero raw emails in logs
        logged_calls: list[tuple] = []

        def _capture_log(*args, **kwargs):
            logged_calls.append((args, kwargs))

        call_num = 0

        def _fake_deliver(**kwargs):
            nonlocal call_num
            call_num += 1
            if call_num == 2:
                err = RuntimeError("temp smtp error")
                setattr(err, "_smtp_before_write", True)
                raise err
            return {}

        with patch.dict(os.environ, {"ZALO_QUALITY_ISOLATED": "0"}), patch(
            "services.teacher_reminder_email_service._deliver_smtp_message",
            side_effect=_fake_deliver,
        ), patch("services.teacher_reminder_email_service.log_message", side_effect=_capture_log):
            batch_res = await send_teacher_batch_reminder_emails(
                payload,
                teacher_keys=["alpha.gv@mindx.net.vn", "beta.gv@gmail.com"],
                snapshot_job_id=701,
                expected_batch_preview_digest=preview_fwd["batch_preview_digest"],
                confirm_send=True,
                smtp_host="smtp.gmail.com",
                smtp_username="sender@mindx.net.vn",
                smtp_password="secret",
                smtp_from="sender@mindx.net.vn",
                audit_repo=self.audit_repo,
            )
            self.assertFalse(batch_res["ok"])
            self.assertEqual(batch_res["delivery_status"], "PARTIAL")
            self.assertEqual(batch_res["sent_count"], 1)
            self.assertEqual(batch_res["failed_count"], 1)

            # Re-sending same batch without confirm_duplicate skips alpha (SKIPPED_DUPLICATE) and retries beta
            call_num = 0
            retry_res = await send_teacher_batch_reminder_emails(
                payload,
                teacher_keys=["alpha.gv@mindx.net.vn", "beta.gv@gmail.com"],
                snapshot_job_id=701,
                expected_batch_preview_digest=preview_fwd["batch_preview_digest"],
                confirm_send=True,
                confirm_duplicate=False,
                smtp_host="smtp.gmail.com",
                smtp_username="sender@mindx.net.vn",
                smtp_password="secret",
                smtp_from="sender@mindx.net.vn",
                audit_repo=self.audit_repo,
            )
            self.assertTrue(retry_res["ok"])
            self.assertEqual(retry_res["skipped_count"], 1)
            self.assertEqual(retry_res["sent_count"], 1)

        for args, kwargs in logged_calls:
            self.assertNotIn("alpha.gv@mindx.net.vn", str(args))
            self.assertNotIn("alpha.gv@mindx.net.vn", str(kwargs))
            self.assertNotIn("beta.gv@gmail.com", str(args))
            self.assertNotIn("beta.gv@gmail.com", str(kwargs))


if __name__ == "__main__":
    unittest.main()
