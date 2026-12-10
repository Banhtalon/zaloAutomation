import json
import os
import tempfile
import unittest
from datetime import datetime, timezone
from unittest.mock import AsyncMock, patch

from fastapi import HTTPException

from api.job_routes import (
    get_job_status,
    get_job_targets,
    get_latest_active_job,
    get_latest_job,
)
from api.zalo_routes import (
    get_weekly_summary,
    get_zalo_scan_plan,
    get_zalo_scan_preflight,
    run_scan,
    send_failed_csv_email_report,
)
from db import database
from repositories.zalo_batch_repository import canonical_target_key
from services.bcnb_actions import _UPDATE_CHECKER_NOTE_JS
from services.bcnb_safety import (
    BCNB_CHECKER_NOTE_HEADER_SUBSTRINGS,
    extract_proven_auto_issues_from_audits,
    match_bcnb_column_indexes,
    merge_checker_issue_note,
    split_checker_issue_note,
)
from services.lms_quality_service import (
    evaluate_lms_slot_quality,
    evaluate_lms_student_comments,
    evaluate_zalo_content_issues,
    fetch_and_evaluate_lms_quality,
)
from services.report_status import (
    CATEGORY_DONE,
    CATEGORY_EXEMPT,
    CATEGORY_LATE,
    CATEGORY_MISSING,
    CATEGORY_NOT_SCANNED,
    CATEGORY_REVIEW,
    ISSUE_CODE_LMS_SUMMARY_NOTE,
    ISSUE_CODE_LEGACY_UNCLASSIFIED_FAIL,
    ISSUE_CODE_LMS_MANUAL_CHECK,
    ISSUE_CODE_LMS_QUALITY_FAIL,
    ISSUE_CODE_ZALO_MISSING_OR_WRONG_DATE_SAME_DAY,
    ISSUE_CODE_ZALO_REPORT_NO_DATE,
    ISSUE_CODE_ZALO_REPORT_WRONG_DATE,
    LESSON_14_EXEMPTION,
    LESSON_14_STATUS,
    NOT_FOUND_STATUS,
    NOT_FOUND_VERIFIED,
    SEVERITY_FAIL,
    SEVERITY_NOTE,
    SUBMITTED_LATE_STATUS,
    SUBMITTED_LATE_VERIFIED,
    SUBMITTED_STATUS,
    SUBMITTED_VERIFIED,
    categorize_row,
    coerce_structured_issue,
    identity_tokens,
    is_failed,
    is_lesson_14,
    issue_code,
    issue_severity,
    issue_text,
    make_structured_issue,
    normalize_class_code,
    normalize_lesson_number,
    validate_two_week_plan,
)
from services.zalo_bcnb_service import (
    _collect_row_verifiable_auto_issues,
    is_result_item_already_submitted,
)
from services.zalo_evidence import apply_lesson_14_exemption
from services.zalo_target_matching import parse_bcnb_scan_target
from tests.test_api_routes_unit import FakeContainer


class ReportStatusSingleSourceTests(unittest.IsolatedAsyncioTestCase):
    def test_5_5_1_table_driven_categorize_row_issue_severity_and_is_failed(self) -> None:
        note_lms_issue = make_structured_issue(
            ISSUE_CODE_LMS_MANUAL_CHECK,
            "[LMS] Không tải được đầy đủ dữ liệu buổi học từ LMS, cần kiểm tra thủ công",
        )
        note_zalo_no_date = make_structured_issue(
            ISSUE_CODE_ZALO_REPORT_NO_DATE,
            "[Zalo] Báo cáo không ghi ngày/buổi",
        )
        note_zalo_wrong_date = make_structured_issue(
            ISSUE_CODE_ZALO_REPORT_WRONG_DATE,
            "[Zalo] Báo cáo ghi sai ngày (15/10)",
        )
        fail_lms_issue = make_structured_issue(
            ISSUE_CODE_LMS_QUALITY_FAIL,
            "[LMS] Chưa ghi nội dung bài học",
        )

        self.assertEqual(issue_severity(note_lms_issue), SEVERITY_NOTE)
        self.assertEqual(issue_severity(note_zalo_no_date), SEVERITY_NOTE)
        self.assertEqual(issue_severity(note_zalo_wrong_date), SEVERITY_NOTE)
        self.assertEqual(issue_severity(fail_lms_issue), SEVERITY_FAIL)
        # Legacy string compatibility adapter: D4 & D2 texts and [NOTE:CODE] prefixes -> NOTE, other strings -> FAIL
        self.assertEqual(
            issue_severity(
                "[LMS] Không tải được đầy đủ dữ liệu buổi học từ LMS, cần kiểm tra thủ công"
            ),
            SEVERITY_NOTE,
        )
        self.assertEqual(
            issue_severity("[Zalo] Báo cáo không ghi ngày/buổi"),
            SEVERITY_NOTE,
        )
        self.assertEqual(
            issue_severity("[Zalo] Báo cáo ghi sai ngày (15/10)"),
            SEVERITY_NOTE,
        )
        prefixed_d4 = "[NOTE:LMS_MANUAL_CHECK] [LMS] Chưa kiểm tra được dữ liệu buổi học trên LMS, cần kiểm tra thủ công"
        self.assertEqual(issue_code(prefixed_d4), ISSUE_CODE_LMS_MANUAL_CHECK)
        self.assertEqual(issue_severity(prefixed_d4), SEVERITY_NOTE)
        self.assertEqual(
            issue_text(prefixed_d4),
            "[LMS] Chưa kiểm tra được dữ liệu buổi học trên LMS, cần kiểm tra thủ công",
        )
        prefixed_d2 = (
            "[NOTE:ZALO_MISSING_OR_WRONG_DATE_SAME_DAY] [Zalo] Báo cáo không ghi ngày/buổi"
        )
        self.assertEqual(
            issue_code(prefixed_d2),
            ISSUE_CODE_ZALO_MISSING_OR_WRONG_DATE_SAME_DAY,
        )
        self.assertEqual(issue_severity(prefixed_d2), SEVERITY_NOTE)
        self.assertEqual(
            issue_text(prefixed_d2),
            "[Zalo] Báo cáo không ghi ngày/buổi",
        )
        self.assertEqual(
            issue_severity("[LMS] Chưa ghi nội dung bài học"),
            SEVERITY_NOTE,
        )
        self.assertEqual(
            coerce_structured_issue("[LMS] Chưa ghi nội dung bài học")["code"],
            "LMS_SUMMARY_NOTE",
        )
        self.assertEqual(
            issue_severity("[LMS] Chưa nhận xét học viên (2/5 HS)"),
            SEVERITY_FAIL,
        )
        self.assertEqual(
            coerce_structured_issue("[LMS] Chưa nhận xét học viên (2/5 HS)")["code"],
            ISSUE_CODE_LEGACY_UNCLASSIFIED_FAIL,
        )

        cases = [
            (
                "D1_late_verified_not_failed",
                {
                    "status": SUBMITTED_LATE_STATUS,
                    "evidence_state": SUBMITTED_LATE_VERIFIED,
                    "lms_status": "✅ Đã nộp LMS",
                },
                CATEGORY_LATE,
                False,
            ),
            (
                "done_with_only_note_issues_not_failed",
                {
                    "status": SUBMITTED_STATUS,
                    "evidence_state": SUBMITTED_VERIFIED,
                    "lms_status": "✅ Đã nộp LMS",
                    "lms_quality_issues": [note_lms_issue],
                    "zalo_content_issues": [note_zalo_no_date, note_zalo_wrong_date],
                    "issue_description": (
                        "[LMS] Không tải được đầy đủ dữ liệu buổi học từ LMS, cần kiểm tra thủ công; "
                        "[Zalo] Báo cáo không ghi ngày/buổi"
                    ),
                },
                CATEGORY_DONE,
                False,
            ),
            (
                "done_with_quality_violation_not_failed_when_lms_completed",
                {
                    "status": SUBMITTED_STATUS,
                    "evidence_state": SUBMITTED_VERIFIED,
                    "lms_status": "✅ Đã nộp LMS",
                    "lms_quality_issues": [fail_lms_issue],
                },
                CATEGORY_DONE,
                False,
            ),
            (
                "done_with_stale_evaluation_status_not_failed_when_zalo_and_lms_completed",
                {
                    "status": SUBMITTED_STATUS,
                    "evidence_state": SUBMITTED_VERIFIED,
                    "lms_status": "✅ Đã nộp LMS",
                    "evaluation_status": "⚠️ Đã hoàn tất nhận xét LMS, Zalo cần kiểm tra",
                },
                CATEGORY_DONE,
                False,
            ),
            (
                "not_scanned_zalo_with_completed_lms_is_not_failed",
                {
                    "zalo_status": "Chưa quét Zalo",
                    "lms_status": "✅ Đã nộp LMS",
                    "evaluation_status": "⏳ Đã hoàn tất nhận xét LMS, chưa nhận xét Zalo",
                },
                CATEGORY_NOT_SCANNED,
                False,
            ),
            (
                "done_with_missing_lms_comment_is_failed",
                {
                    "status": SUBMITTED_STATUS,
                    "evidence_state": SUBMITTED_VERIFIED,
                    "lms_status": "❌ Chưa nhận xét (Buổi 2)",
                    "lms_quality_issues": [fail_lms_issue],
                },
                CATEGORY_DONE,
                True,
            ),
            (
                "not_found_verified_is_missing_and_failed",
                {
                    "status": NOT_FOUND_STATUS,
                    "evidence_state": NOT_FOUND_VERIFIED,
                    "lms_status": "✅ Đã nộp LMS",
                },
                CATEGORY_MISSING,
                True,
            ),
            (
                "lesson_14_is_exempt_and_not_failed",
                {
                    "lesson": "14",
                    "status": LESSON_14_STATUS,
                    "evidence_state": LESSON_14_EXEMPTION,
                    "lms_status": "✅ Đã nộp LMS",
                },
                CATEGORY_EXEMPT,
                False,
            ),
            (
                "done_zalo_plus_confirmed_lms_unsubmitted_no_qc_issue_is_failed",
                {
                    "status": SUBMITTED_STATUS,
                    "evidence_state": SUBMITTED_VERIFIED,
                    "lms_status": "❌ Chưa nộp LMS",
                },
                CATEGORY_DONE,
                True,
            ),
            (
                "late_zalo_plus_confirmed_lms_unsubmitted_via_checkbox_is_failed",
                {
                    "status": SUBMITTED_LATE_STATUS,
                    "evidence_state": SUBMITTED_LATE_VERIFIED,
                    "lms_status": "Chưa quét LMS",
                    "nx_lms_checked": False,
                },
                CATEGORY_LATE,
                True,
            ),
            (
                "unscanned_zalo_with_lms_done_is_not_scanned_and_not_failed",
                {
                    "zalo_status": "Chưa quét Zalo",
                    "lms_status": "✅ Đã nộp LMS",
                },
                CATEGORY_NOT_SCANNED,
                False,
            ),
            (
                "unscanned_zalo_with_confirmed_lms_unsubmitted_is_failed",
                {
                    "zalo_status": "Chưa quét Zalo",
                    "lms_status": "❌ Chưa nộp LMS",
                },
                CATEGORY_NOT_SCANNED,
                True,
            ),
        ]

        for name, row, expected_category, expected_failed in cases:
            with self.subTest(name=name):
                self.assertEqual(categorize_row(row), expected_category)
                self.assertEqual(is_failed(row), expected_failed)

    def test_5_5_2_is_lesson_14_variants_and_exemption_guards(self) -> None:
        for valid_val in ("14", "Buổi 14", "014", 14, "  buổi 014 "):
            with self.subTest(valid_val=valid_val):
                self.assertEqual(normalize_lesson_number(valid_val), 14)
                self.assertTrue(is_lesson_14(valid_val))

        for invalid_val in ("1", "4", "140", "2026-10-14", "", None, False, True):
            with self.subTest(invalid_val=invalid_val):
                self.assertFalse(is_lesson_14(invalid_val))

        # Spoofed LESSON_14_EXEMPTION on lesson 2 must be rejected
        spoofed = {
            "lesson": "2",
            "evidence_state": LESSON_14_EXEMPTION,
        }
        self.assertFalse(is_lesson_14(spoofed))

        # apply_lesson_14_exemption rejects non-14 lesson
        with self.assertRaises(ValueError):
            apply_lesson_14_exemption(
                None,
                class_code="VT-C4K-PTB16",
                applied_at=datetime.now(timezone.utc),
                lesson="12",
            )

        # evaluate_lms_slot_quality, evaluate_lms_student_comments, and evaluate_zalo_content_issues use is_lesson_14
        for variant in ("14", "Buổi 14", "014", 14):
            eval_res = evaluate_lms_slot_quality(
                {"summary": "", "studentAttendance": []},
                class_code="VT-JSB16",
                khoi="Coding",
                lesson=variant,
            )
            self.assertTrue(eval_res["is_exempt"])
            self.assertEqual(eval_res["lms_spck"]["status"], "UNVERIFIED")
            self.assertTrue(all(issue_severity(issue) == "NOTE" for issue in eval_res["issues"]))
            comments_res = evaluate_lms_student_comments(
                [],
                is_checkpoint=False,
                lesson=variant,
            )
            self.assertTrue(comments_res["is_exempt"])
            self.assertEqual(comments_res["issues"], [])
            zalo_issues = evaluate_zalo_content_issues(
                {
                    "evidence_state": SUBMITTED_VERIFIED,
                    "scan_target": {"lesson": variant},
                    "evidence": {
                        "date_context": {
                            "target_lesson": variant,
                            "content_lesson": "2",
                        }
                    },
                }
            )
            self.assertEqual(zalo_issues, [])

        # is_result_item_already_submitted uses evidence_state / categorize_row
        self.assertTrue(
            is_result_item_already_submitted({"evidence_state": SUBMITTED_LATE_VERIFIED})
        )
        self.assertTrue(is_result_item_already_submitted({"scan_target": {"lesson": "Buổi 14"}}))
        self.assertFalse(
            is_result_item_already_submitted(
                {"evidence_state": NOT_FOUND_VERIFIED, "status": NOT_FOUND_STATUS}
            )
        )

    async def test_5_5_1_and_5_5_3_and_5_5_4_db_summary_email_and_job_api_contracts(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            db_path = os.path.join(tmp_dir, "test_report_status.db")
            with patch.object(database, "DB_PATH", db_path):
                database.init_db()

                note_issue = make_structured_issue(
                    ISSUE_CODE_LMS_MANUAL_CHECK,
                    "[LMS] Không tải được đầy đủ dữ liệu buổi học từ LMS, cần kiểm tra thủ công",
                )
                d2_note_issue = make_structured_issue(
                    ISSUE_CODE_ZALO_REPORT_NO_DATE,
                    "[Zalo] Báo cáo không ghi ngày/buổi",
                )
                fail_issue = make_structured_issue(
                    ISSUE_CODE_LMS_QUALITY_FAIL,
                    "[LMS] Chưa ghi nội dung bài học",
                )

                scan_payload = {
                    "snapshot_id": 55,
                    "required_week": {"week": 42, "year": 2026},
                    "items": [
                        {
                            "group": "VT-C4K-NOTE01",
                            "person": "GV Note",
                            "status": SUBMITTED_STATUS,
                            "evidence_state": SUBMITTED_VERIFIED,
                            "nx_zalo_checked": True,
                            "nx_lms_checked": True,
                            "lms_quality_issues": [note_issue],
                            "zalo_content_issues": [d2_note_issue],
                            "quality_issues": [note_issue, d2_note_issue],
                            "scan_target": {
                                "week": 42,
                                "year": 2026,
                                "class_code": "VT-C4K-NOTE01",
                                "lesson": "3",
                                "class_date": "15/10/2026",
                                "class_date_iso": "2026-10-15",
                            },
                            "evidence": {"scanned_at": "2026-10-15T14:00:00Z"},
                        },
                        {
                            "group": "VT-C4K-LATE01",
                            "person": "GV Trễ",
                            "status": SUBMITTED_LATE_STATUS,
                            "evidence_state": SUBMITTED_LATE_VERIFIED,
                            "nx_zalo_checked": True,
                            "nx_lms_checked": True,
                            "scan_target": {
                                "week": 42,
                                "year": 2026,
                                "class_code": "VT-C4K-LATE01",
                                "lesson": "4",
                                "class_date": "16/10/2026",
                                "class_date_iso": "2026-10-16",
                            },
                            "evidence": {"scanned_at": "2026-10-17T09:00:00Z"},
                        },
                        {
                            "group": "VT-C4K-FAIL01",
                            "person": "GV Lỗi Nội Dung",
                            "status": SUBMITTED_STATUS,
                            "evidence_state": SUBMITTED_VERIFIED,
                            "nx_zalo_checked": True,
                            "nx_lms_checked": False,
                            "lms_quality_issues": [fail_issue],
                            "quality_issues": [fail_issue],
                            "scan_target": {
                                "week": 42,
                                "year": 2026,
                                "class_code": "VT-C4K-FAIL01",
                                "lesson": "5",
                                "class_date": "17/10/2026",
                                "class_date_iso": "2026-10-17",
                            },
                            "evidence": {"scanned_at": "2026-10-17T15:00:00Z"},
                        },
                        {
                            "group": "VT-C4K-EXEMPT14",
                            "person": "GV Miễn",
                            "status": LESSON_14_STATUS,
                            "evidence_state": LESSON_14_EXEMPTION,
                            "nx_zalo_checked": True,
                            "nx_lms_checked": True,
                            "scan_target": {
                                "week": 42,
                                "year": 2026,
                                "class_code": "VT-C4K-EXEMPT14",
                                "lesson": "Buổi 14",
                                "class_date": "18/10/2026",
                                "class_date_iso": "2026-10-18",
                            },
                            "evidence": {"scanned_at": "2026-10-18T15:00:00Z"},
                        },
                    ],
                }

                async with database.get_db_connection() as db:
                    await db.execute(
                        """
                        INSERT INTO scan_jobs (
                            id, job_type, status, created_at, finished_at,
                            results, request_payload, mutates_external
                        )
                        VALUES (
                            501, 'ZALO_SCAN', 'SUCCESS',
                            '2026-10-18T16:00:00Z', '2026-10-18T16:05:00Z',
                            ?, '{"execution_mode":"production"}', 1
                        )
                        """,
                        (json.dumps(scan_payload, ensure_ascii=False),),
                    )
                    await db.commit()

                container = FakeContainer()
                container.settings.zalo_lms_check_enabled = True
                from repositories.report_repository import ReportRepository

                container.report_repo = ReportRepository()
                summary_resp = await get_weekly_summary(week=42, year=2026, container=container)

                rows_by_code = {r["class_code"]: r for r in summary_resp["rows"]}
                items_by_code = {
                    it["scan_target"]["class_code"]: it for it in summary_resp["items"]
                }

                # 1. NOTE row: plain text in issue_description, structured issue preserved, is_failed=False
                note_row = rows_by_code["VT-C4K-NOTE01"]
                self.assertEqual(note_row["category"], CATEGORY_DONE)
                self.assertFalse(note_row["is_failed"])
                self.assertEqual(
                    note_row["issue_description"],
                    "[LMS] Không tải được đầy đủ dữ liệu buổi học từ LMS, cần kiểm tra thủ công; "
                    "[Zalo] Báo cáo không ghi ngày/buổi",
                )
                self.assertNotIn("{'code'", note_row["issue_description"])
                self.assertEqual(
                    note_row["lms_quality_issues"][0]["code"],
                    ISSUE_CODE_LMS_MANUAL_CHECK,
                )
                self.assertEqual(items_by_code["VT-C4K-NOTE01"]["category"], CATEGORY_DONE)
                self.assertFalse(items_by_code["VT-C4K-NOTE01"]["is_failed"])

                # 2. D1 LATE row: category=LATE, is_failed=False, counted in zalo_late and zalo_reported, NOT zalo_pending
                late_row = rows_by_code["VT-C4K-LATE01"]
                self.assertEqual(late_row["category"], CATEGORY_LATE)
                self.assertFalse(late_row["is_failed"])
                self.assertEqual(summary_resp["summary"]["zalo_completed"], 2)
                self.assertEqual(summary_resp["summary"]["zalo_reported"], 3)
                self.assertEqual(summary_resp["summary"]["zalo_late"], 1)
                self.assertEqual(summary_resp["summary"]["zalo_exempt"], 1)
                self.assertEqual(summary_resp["summary"]["zalo_pending"], 0)

                # 3. FAIL row: category=DONE, is_failed=True, only row included in failed email
                fail_row = rows_by_code["VT-C4K-FAIL01"]
                self.assertEqual(fail_row["category"], CATEGORY_DONE)
                self.assertTrue(fail_row["is_failed"])
                self.assertEqual(
                    fail_row["issue_description"],
                    "[LMS] Chưa ghi nội dung bài học",
                )

                email_resp = await send_failed_csv_email_report(
                    week=42,
                    year=2026,
                    container=container,
                )
                self.assertEqual(email_resp["failed_count"], 1)
                self.assertIn("VT-C4K-FAIL01", email_resp["text_body"])
                self.assertNotIn("VT-C4K-NOTE01", email_resp["text_body"])
                self.assertNotIn("VT-C4K-LATE01", email_resp["text_body"])
                self.assertIn("[LMS] Chưa ghi nội dung bài học", email_resp["text_body"])

                # 4. Audit provenance & Teaching note merge preserve plain text and structured metadata
                merged_note = merge_checker_issue_note(
                    "Ghi chú tay QC",
                    [d2_note_issue, fail_issue],
                )
                self.assertEqual(
                    merged_note,
                    "Ghi chú tay QC | [Zalo] Báo cáo không ghi ngày/buổi; [LMS] Chưa ghi nội dung bài học",
                )
                proven = extract_proven_auto_issues_from_audits(
                    [
                        {
                            "action_type": "BCNB_UPDATE_CHECKER_NOTE",
                            "target_id": "VT-C4K-NOTE01",
                            "mode": "production",
                            "outcome": "VERIFIED",
                            "reason": {
                                "class_code": "VT-C4K-NOTE01",
                                "lesson": "3",
                                "week": 42,
                                "year": 2026,
                                "bcnb_session_id": "9901",
                                "auto_issues": [d2_note_issue, fail_issue],
                            },
                            "before_state": {
                                "bcnb_session_id": "9901",
                                "qc_issue_note": "Ghi chú tay QC",
                            },
                            "after_state": {
                                "bcnb_session_id": "9901",
                                "post_verified": True,
                                "qc_issue_note": merged_note,
                            },
                        }
                    ],
                    class_code="VT-C4K-NOTE01",
                    lesson="3",
                    week=42,
                    year=2026,
                    session_id="9901",
                )
                self.assertEqual(
                    proven,
                    [
                        "[Zalo] Báo cáo không ghi ngày/buổi",
                        "[LMS] Chưa ghi nội dung bài học",
                    ],
                )
                self.assertEqual(issue_code(proven[0]), ISSUE_CODE_ZALO_REPORT_NO_DATE)
                self.assertEqual(issue_severity(proven[0]), SEVERITY_NOTE)
                self.assertEqual(issue_code(proven[1]), ISSUE_CODE_LMS_QUALITY_FAIL)
                self.assertEqual(issue_severity(proven[1]), SEVERITY_FAIL)

                # Full round-trip: audit -> split_checker_issue_note -> _collect_row_verifiable_auto_issues
                # -> inspect_and_attach_quality_issues -> DB -> get_weekly_summary
                from services.lms_quality_service import (
                    inspect_and_attach_quality_issues,
                )

                manual_part, split_auto = split_checker_issue_note(
                    "[Zalo] Báo cáo không ghi ngày/buổi",
                    proven_auto_issues=[proven[0]],
                )
                self.assertEqual(manual_part, "")
                self.assertEqual(len(split_auto), 1)
                self.assertEqual(issue_code(split_auto[0]), ISSUE_CODE_ZALO_REPORT_NO_DATE)
                self.assertEqual(issue_severity(split_auto[0]), SEVERITY_NOTE)

                restored_result: dict[str, object] = {
                    "group": "VT-C4K-RESTORE01",
                    "person": "GV Restore",
                    "status": "✅ Đã tích trên BCNB",
                    "evidence_state": "ALREADY_SUBMITTED_BCNB",
                    "nx_zalo_checked": True,
                    "nx_lms_checked": True,
                    "qc_issue_note": "[Zalo] Báo cáo không ghi ngày/buổi",
                    "scan_target": {
                        "week": 42,
                        "year": 2026,
                        "class_code": "VT-C4K-RESTORE01",
                        "lesson": "3",
                        "class_date": "15/10/2026",
                        "class_date_iso": "2026-10-15",
                    },
                    "evidence": {"scanned_at": "2026-10-15T14:00:00Z"},
                }
                eff_auto, _ = _collect_row_verifiable_auto_issues(
                    restored_result,
                    existing_note="[Zalo] Báo cáo không ghi ngày/buổi",
                    lms_slots_by_class=None,
                    proven_auto_issues=[proven[0]],
                )
                self.assertEqual(len(eff_auto), 1)
                self.assertEqual(issue_code(eff_auto[0]), ISSUE_CODE_ZALO_REPORT_NO_DATE)
                self.assertEqual(issue_severity(eff_auto[0]), SEVERITY_NOTE)
                inspect_and_attach_quality_issues(
                    [restored_result],
                    lms_slots_by_class=None,
                )
                restored_qi = restored_result.get("quality_issues")
                self.assertTrue(isinstance(restored_qi, list) and len(restored_qi) == 1)
                assert isinstance(restored_qi, list)
                self.assertEqual(
                    restored_qi[0],
                    {
                        "code": ISSUE_CODE_ZALO_REPORT_NO_DATE,
                        "severity": SEVERITY_NOTE,
                        "text": "[Zalo] Báo cáo không ghi ngày/buổi",
                    },
                )

                # Explicit [FAIL:CODE] prefix on issue_description is preserved by issue_severity,
                # while is_failed only triggers when Zalo or LMS is not completed (content quality violations are reminders).
                self.assertEqual(
                    issue_severity("[FAIL:ZALO_CONTENT_FAIL] [Zalo] Báo cáo không ghi ngày/buổi"),
                    SEVERITY_FAIL,
                )
                self.assertFalse(
                    is_failed(
                        {
                            "category": CATEGORY_DONE,
                            "zalo_status": SUBMITTED_STATUS,
                            "evidence_state": SUBMITTED_VERIFIED,
                            "lms_status": "✅ Đã tích trên BCNB",
                            "nx_zalo_checked": True,
                            "nx_lms_checked": True,
                            "qc_issue_note": "[Zalo] Báo cáo không ghi ngày/buổi",
                            "issue_description": "[FAIL:ZALO_CONTENT_FAIL] [Zalo] Báo cáo không ghi ngày/buổi",
                        }
                    )
                )
                self.assertTrue(
                    is_failed(
                        {
                            "category": CATEGORY_DONE,
                            "zalo_status": SUBMITTED_STATUS,
                            "evidence_state": SUBMITTED_VERIFIED,
                            "lms_status": "❌ Chưa nhận xét (Buổi 1)",
                            "nx_zalo_checked": True,
                            "nx_lms_checked": False,
                            "qc_issue_note": "[LMS] Chưa nhận xét học viên (6/6 HS)",
                            "issue_description": "[LMS] Chưa nhận xét học viên (6/6 HS)",
                        }
                    )
                )

                # Persist restored_result and ledger-failed target (VT-C4K-UNK01) into DB and verify weekly summary parity
                unk_item: dict[str, object] = {
                    "group": "VT-C4K-UNK01",
                    "person": "GV Unknown Write",
                    "status": SUBMITTED_STATUS,
                    "evidence_state": SUBMITTED_VERIFIED,
                    "bcnb_update_state": "VERIFIED",
                    "nx_zalo_checked": False,
                    "nx_lms_checked": True,
                    "scan_target": {
                        "week": 42,
                        "year": 2026,
                        "class_code": "VT-C4K-UNK01",
                        "lesson": "5",
                        "class_date": "17/10/2026",
                        "class_date_iso": "2026-10-17",
                    },
                    "evidence": {"scanned_at": "2026-10-17T16:00:00Z"},
                }
                roundtrip_payload = json.loads(json.dumps(scan_payload))
                roundtrip_payload["items"].append(restored_result)
                roundtrip_payload["items"].append(unk_item)
                async with database.get_db_connection() as db:
                    await db.execute(
                        "UPDATE scan_jobs SET results = ? WHERE id = 501",
                        (json.dumps(roundtrip_payload, ensure_ascii=False),),
                    )
                    await db.execute(
                        """
                        INSERT INTO zalo_batch_targets (
                            job_id, target_key, group_name, person, class_code,
                            week, year, lesson, class_date, class_date_iso,
                            source_json, scan_status, write_status, result_json,
                            created_at, updated_at
                        )
                        VALUES (
                            501, '2026-W42|VT-C4K-UNK01|5|2026-10-17',
                            'VT-C4K-UNK01', 'GV Unknown Write', 'VT-C4K-UNK01',
                            42, 2026, '5', '17/10/2026', '2026-10-17',
                            '{}', 'VERIFIED', 'OUTCOME_UNKNOWN', ?,
                            '2026-10-18T16:00:00Z', '2026-10-18T16:05:00Z'
                        )
                        """,
                        (json.dumps(unk_item, ensure_ascii=False),),
                    )
                    await db.commit()

                roundtrip_summary = await get_weekly_summary(
                    week=42, year=2026, container=container
                )
                rt_rows = {r["class_code"]: r for r in roundtrip_summary["rows"]}
                self.assertEqual(rt_rows["VT-C4K-RESTORE01"]["category"], CATEGORY_DONE)
                self.assertFalse(rt_rows["VT-C4K-RESTORE01"]["is_failed"])
                self.assertEqual(
                    rt_rows["VT-C4K-RESTORE01"]["quality_issues"],
                    [
                        {
                            "code": ISSUE_CODE_ZALO_REPORT_NO_DATE,
                            "severity": SEVERITY_NOTE,
                            "text": "[Zalo] Báo cáo không ghi ngày/buổi",
                        }
                    ],
                )
                self.assertEqual(rt_rows["VT-C4K-UNK01"]["category"], CATEGORY_REVIEW)
                self.assertTrue(rt_rows["VT-C4K-UNK01"]["is_failed"])

                # 5. Job API routes attach category and is_failed (including write_status override on targets)
                container.job_repo.get_job = AsyncMock(
                    return_value={
                        "id": 501,
                        "job_type": "ZALO_SCAN",
                        "status": "SUCCESS",
                        "results": json.loads(json.dumps(scan_payload)),
                    }
                )
                container.job_repo.get_latest_job = AsyncMock(
                    return_value={
                        "id": 501,
                        "job_type": "ZALO_SCAN",
                        "status": "SUCCESS",
                        "results": json.loads(json.dumps(scan_payload)),
                    }
                )
                container.zalo_batch_repo.list_for_job = AsyncMock(
                    return_value=[
                        {
                            "id": 1,
                            "class_code": "VT-C4K-LATE01",
                            "lesson": "4",
                            "class_date": "16/10/2026",
                            "scan_status": "DONE",
                            "write_status": "VERIFIED",
                            "result": {
                                "status": SUBMITTED_LATE_STATUS,
                                "evidence_state": SUBMITTED_LATE_VERIFIED,
                            },
                        },
                        {
                            "id": 2,
                            "class_code": "VT-C4K-UNK01",
                            "lesson": "5",
                            "class_date": "17/10/2026",
                            "scan_status": "SCANNED",
                            "write_status": "OUTCOME_UNKNOWN",
                            "result": {
                                "status": SUBMITTED_STATUS,
                                "evidence_state": SUBMITTED_VERIFIED,
                                "bcnb_update_state": "VERIFIED",
                            },
                        },
                    ]
                )
                for route_coro in (
                    get_job_status(501, container),
                    get_latest_job(container),
                    get_latest_active_job(container),
                ):
                    job_data = await route_coro
                    items = job_data["results"]["items"]
                    self.assertEqual(items[0]["category"], CATEGORY_DONE)
                    self.assertFalse(items[0]["is_failed"])
                    self.assertEqual(items[1]["category"], CATEGORY_LATE)
                    self.assertFalse(items[1]["is_failed"])
                    self.assertEqual(items[2]["category"], CATEGORY_DONE)
                    self.assertTrue(items[2]["is_failed"])
                    self.assertEqual(items[3]["category"], CATEGORY_EXEMPT)
                    self.assertFalse(items[3]["is_failed"])

                targets_data = await get_job_targets(501, container)
                self.assertEqual(targets_data["targets"][0]["category"], CATEGORY_LATE)
                self.assertFalse(targets_data["targets"][0]["is_failed"])
                self.assertEqual(targets_data["targets"][1]["category"], CATEGORY_REVIEW)
                self.assertTrue(targets_data["targets"][1]["is_failed"])
                self.assertEqual(
                    targets_data["targets"][1]["result"]["category"],
                    CATEGORY_REVIEW,
                )
                self.assertTrue(targets_data["targets"][1]["result"]["is_failed"])
                self.assertEqual(
                    targets_data["targets"][0]["result"]["category"],
                    CATEGORY_LATE,
                )

    async def test_5_5_5_validate_two_week_plan_shared_across_preflight_scan_plan_and_run_scan(
        self,
    ) -> None:
        from core.time_utils import utc_iso

        base_container = FakeContainer()
        valid_snap = json.loads(json.dumps(base_container.group_repo.snapshot))
        valid_snap["observed_at"] = utc_iso()

        def _mutated_snap(mutator):
            s = json.loads(json.dumps(valid_snap))
            mutator(s)
            return s

        invalid_cases = [
            ("SCAN_PLAN_REQUIRED", None),
            (
                "SCAN_PLAN_NOT_TRUSTED",
                _mutated_snap(lambda s: s.update({"status": "REJECTED"})),
            ),
            (
                "SCAN_PLAN_INCOMPLETE",
                _mutated_snap(
                    lambda s: s["plan"]["bcnb_week_plan"].update(
                        {"selected_weeks": [{"week": 32, "year": 2026}]}
                    )
                ),
            ),
            (
                "SCAN_PLAN_INVALID_TARGET",
                _mutated_snap(lambda s: s["plan"].update({"scan_targets": [{"week": 32}]})),
            ),
            (
                "SCAN_PLAN_DUPLICATE_TARGET",
                _mutated_snap(
                    lambda s: s["plan"]["scan_targets"].append(dict(s["plan"]["scan_targets"][0]))
                ),
            ),
            (
                "SCAN_PLAN_STALE",
                _mutated_snap(lambda s: s.update({"observed_at": "2020-01-01T00:00:00+00:00"})),
            ),
            (
                "SCAN_TARGETS_DEFERRED",
                _mutated_snap(
                    lambda s: s["plan"].update(
                        {
                            "scan_targets": [],
                            "deferred_targets": [
                                {
                                    **s["plan"]["scan_targets"][0],
                                    "week": 33,
                                    "year": 2026,
                                    "class_date": "31/12/2099",
                                    "class_date_iso": "2099-12-31",
                                }
                            ],
                        }
                    )
                ),
            ),
        ]

        for expected_code, snap in invalid_cases:
            with self.subTest(expected_code=expected_code):
                container = FakeContainer()
                container.settings.zalo_plan_max_age_minutes = 30
                container.group_repo.snapshot = snap

                val = validate_two_week_plan(snap, max_age_minutes=30)
                self.assertFalse(val["valid"])
                self.assertEqual(val["error_code"], expected_code)

                plan_resp = await get_zalo_scan_plan(container)
                self.assertFalse(plan_resp["available"])
                if snap is not None:
                    self.assertEqual(plan_resp["reason_code"], expected_code)

                preflight_resp = await get_zalo_scan_preflight(container)
                self.assertEqual(preflight_resp["status"], "RED")
                self.assertFalse(preflight_resp["run_allowed"])
                self.assertTrue(
                    any(
                        c["code"] == expected_code and c["status"] == "RED"
                        for c in preflight_resp["checks"]
                    )
                )

                with self.assertRaises(HTTPException) as caught:
                    await run_scan(container)
                self.assertEqual(caught.exception.status_code, 409)
                self.assertEqual(caught.exception.detail["code"], expected_code)

        # RED takes precedence over YELLOW in preflight
        red_and_yellow_container = FakeContainer()
        red_and_yellow_container.settings.bcnb_dry_run = False
        red_and_yellow_container.audit_repo.count_unresolved = AsyncMock(return_value=2)
        preflight_ry = await get_zalo_scan_preflight(red_and_yellow_container)
        self.assertEqual(preflight_ry["status"], "RED")
        self.assertFalse(preflight_ry["requires_confirmation"])

    def test_5_5_6_normalize_class_code_and_parse_bcnb_scan_target_prefers_iso(
        self,
    ) -> None:
        self.assertEqual(
            identity_tokens("  vt – c4k _ ptb16 "),
            ("VT", "C4K", "PTB16"),
        )
        self.assertEqual(
            normalize_class_code("  vt – c4k _ ptb16 "),
            "VT-C4K-PTB16",
        )
        self.assertEqual(
            canonical_target_key(
                {
                    "week": 42,
                    "year": 2026,
                    "class_code": " vt – c4k _ ptb16 ",
                    "lesson": "5",
                    "class_date_iso": "2026-10-17",
                }
            ),
            "2026-W42|VT-C4K-PTB16|5|2026-10-17",
        )

        # parse_bcnb_scan_target prefers class_date_iso over class_date
        tz = timezone.utc
        parsed = parse_bcnb_scan_target(
            {
                "week": 42,
                "year": 2026,
                "class_code": "vt_c4k_ptb16",
                "lesson": "5",
                "class_date": "01/01/2026",
                "class_date_iso": "2026-10-17",
                "zalo_deadline": "18/10/2026",
            },
            default_year=2026,
            timezone_info=tz,
        )
        self.assertIsNotNone(parsed)
        assert parsed is not None
        self.assertEqual(parsed.class_code, "VT-C4K-PTB16")
        self.assertEqual(
            parsed.class_date.strftime("%Y-%m-%d"),
            "2026-10-17",
        )

    async def test_5_5_7_shared_bcnb_column_matcher_and_lms_fetch_helper(self) -> None:
        headers = [
            "STT",
            "Mã lớp",
            "Giảng viên",
            "Buổi thứ",
            "Thời gian học",
            "Deadline nhận xét Zalo",
            "NX Zalo",
            "Deadline nhận xét LMS",
            "NX LMS",
            "Tình trạng đánh giá",
            "Mô tả vấn đề (TE/TF/QC)",
        ]
        matched_cols = match_bcnb_column_indexes(headers)
        self.assertEqual(matched_cols["class_indexes"], [1])
        self.assertEqual(matched_cols["checker_note_indexes"], [10])
        # JS script in bcnb_actions uses the exact shared constants from bcnb_safety
        for sub in BCNB_CHECKER_NOTE_HEADER_SUBSTRINGS:
            self.assertIn(sub, _UPDATE_CHECKER_NOTE_JS)

        # Shared fetch_and_evaluate_lms_quality helper
        fake_gw = AsyncMock()
        fake_gw.fetch_class_slots = AsyncMock(
            return_value={
                "VT-C4K-PTB16": [
                    {
                        "index": 0,
                        "date": "2026-10-16T17:00:00.000Z",
                        "summary": "",
                        "studentAttendance": [
                            {
                                "status": "ATTENDED",
                                "comment": (
                                    "Điểm mạnh: Con hiểu bài.\n"
                                    "Điểm cần cải thiện: Chú ý cú pháp.\n"
                                    "Lời khuyên: Ôn bài ở nhà."
                                ),
                            }
                        ],
                    }
                ]
            }
        )
        results = [
            {
                "scan_target": {
                    "class_code": "vt-c4k-ptb16",
                    "lesson": "1",
                    "class_date_iso": "2026-10-17",
                    "khoi": "Coding",
                }
            }
        ]
        resolved = await fetch_and_evaluate_lms_quality(
            page=None,
            scan_results=results,
            lms_quality_gateway=fake_gw,
        )
        self.assertIn("VT-C4K-PTB16", resolved or {})
        self.assertEqual(
            [issue_text(x) for x in results[0]["lms_quality_issues"]],
            ["[LMS] Chưa có nội dung bài"],
        )
        self.assertEqual(
            issue_severity(results[0]["lms_quality_issues"][0]),
            SEVERITY_NOTE,
        )

        # _collect_row_verifiable_auto_issues preserves structured D2 and D4 NOTE issues,
        # and suppresses LMS_MANUAL_CHECK only when LMS is unavailable system-wide (5.8.5)
        d2_note = make_structured_issue(
            ISSUE_CODE_ZALO_REPORT_NO_DATE,
            "[Zalo] Báo cáo không ghi ngày/buổi",
        )
        d4_note = make_structured_issue(
            ISSUE_CODE_LMS_MANUAL_CHECK,
            "[LMS] Không tải được đầy đủ dữ liệu buổi học từ LMS, cần kiểm tra thủ công",
        )
        effective_auto, should_sync = _collect_row_verifiable_auto_issues(
            {
                "evidence_state": SUBMITTED_VERIFIED,
                "zalo_content_issues": [d2_note],
                "lms_quality_issues": [d4_note],
            },
            existing_note="",
            lms_slots_by_class={"VT-C4K-PTB16": [{"index": 0, "date": "2026-10-17T17:00:00.000Z"}]},
        )
        self.assertTrue(should_sync)
        self.assertEqual(effective_auto, [d2_note, d4_note])

        effective_outage, should_sync_outage = _collect_row_verifiable_auto_issues(
            {
                "evidence_state": SUBMITTED_VERIFIED,
                "zalo_content_issues": [d2_note],
                "lms_quality_issues": [d4_note],
            },
            existing_note="",
            lms_slots_by_class={"VT-C4K-PTB16": [{"fetch_error": True}]},
        )
        self.assertTrue(should_sync_outage)
        self.assertEqual(effective_outage, [d2_note])

        # DEC-042 / DEC-046: LMS_SPCK_MISSING (0/N) stays included in manager email (is_failed=True)
        # as a warning ('⚠️ Chưa nộp SPCK trên LMS'); LMS_SPCK_NOTE is NOTE (is_failed=False)
        from repositories.report_repository import _resolve_row_evaluation_status
        from services.report_status import (
            ISSUE_CODE_LMS_SPCK_MISSING,
            ISSUE_CODE_LMS_SPCK_NOTE,
            has_spck_missing_fail,
        )

        spck_fail_issue = make_structured_issue(
            ISSUE_CODE_LMS_SPCK_MISSING,
            "[LMS] Chưa nộp SPCK (6/6 HS)",
            severity=SEVERITY_FAIL,
        )
        spck_note_issue = make_structured_issue(
            ISSUE_CODE_LMS_SPCK_NOTE,
            "[LMS] SPCK Buổi 14 thiếu link YouTube (6/6 HS)",
            severity=SEVERITY_NOTE,
        )
        row_spck_fail = {
            "lesson": "14",
            "status": LESSON_14_STATUS,
            "evidence_state": LESSON_14_EXEMPTION,
            "lms_status": "✅ Đã nộp LMS",
            "lms_quality_issues": [spck_fail_issue],
        }
        self.assertTrue(has_spck_missing_fail(row_spck_fail))
        self.assertTrue(is_failed(row_spck_fail))
        self.assertEqual(
            _resolve_row_evaluation_status(
                zalo_status=LESSON_14_STATUS,
                lms_status="✅ Đã nộp LMS",
                nx_zalo_checked=True,
                nx_lms_checked=True,
                row=row_spck_fail,
                category=CATEGORY_EXEMPT,
            ),
            "⚠️ Chưa nộp SPCK trên LMS",
        )

        row_spck_note = {
            "lesson": "14",
            "status": LESSON_14_STATUS,
            "evidence_state": LESSON_14_EXEMPTION,
            "lms_status": "✅ Đã nộp LMS",
            "lms_quality_issues": [spck_note_issue],
        }
        self.assertFalse(has_spck_missing_fail(row_spck_note))
        self.assertFalse(is_failed(row_spck_note))
        self.assertEqual(
            _resolve_row_evaluation_status(
                zalo_status=LESSON_14_STATUS,
                lms_status="✅ Đã nộp LMS",
                nx_zalo_checked=True,
                nx_lms_checked=True,
                row=row_spck_note,
                category=CATEGORY_EXEMPT,
            ),
            "✅ Đã hoàn thành nhận xét",
        )

    def test_6_5_2_validate_two_week_plan_defers_future_lesson_14_targets(self) -> None:
        from datetime import datetime
        from core.time_utils import BUSINESS_TIMEZONE, utc_iso

        now_b = datetime(2026, 11, 12, 10, 0, tzinfo=BUSINESS_TIMEZONE)
        snap = {
            "snapshot_id": 99,
            "status": "PROMOTED",
            "observed_at": utc_iso(),
            "plan": {
                "reliable": True,
                "group_reliable": True,
                "bcnb_week_plan": {
                    "latest_week": {"week": 46, "year": 2026},
                    "required_week": {"week": 45, "year": 2026},
                    "selected_weeks": [
                        {"week": 45, "year": 2026},
                        {"week": 46, "year": 2026},
                    ],
                },
                "scan_targets": [],
                "deferred_targets": [],
                "exempt_targets": [
                    {
                        "class_code": "VT-ROB-ARMB19",
                        "lesson": "14",
                        "class_date": "07/11/2026",
                        "class_date_iso": "2026-11-07",
                        "week": 45,
                        "year": 2026,
                        "target_kind": "EXEMPTION",
                    },
                    {
                        "class_code": "VT-C4K-GB42-HB",
                        "lesson": "14",
                        "class_date": "11/11/2026",
                        "class_date_iso": "2026-11-11",
                        "week": 46,
                        "year": 2026,
                        "target_kind": "EXEMPTION",
                    },
                    {
                        "class_code": "VT-C4K-GI32",
                        "lesson": "14",
                        "class_date": "13/11/2026",
                        "class_date_iso": "2026-11-13",
                        "week": 46,
                        "year": 2026,
                        "target_kind": "EXEMPTION",
                    },
                    {
                        "class_code": "VT-ROB-ARMI12",
                        "lesson": "14",
                        "class_date": "15/11/2026",
                        "class_date_iso": "2026-11-15",
                        "week": 46,
                        "year": 2026,
                        "target_kind": "EXEMPTION",
                    },
                ],
            },
        }
        val = validate_two_week_plan(snap, max_age_minutes=30, business_now=now_b)
        self.assertTrue(val["valid"])
        self.assertEqual(
            [item["class_code"] for item in val["exempt_targets"]],
            ["VT-ROB-ARMB19", "VT-C4K-GB42-HB"],
        )
        self.assertEqual(
            [item["class_code"] for item in val["deferred_targets"]],
            ["VT-C4K-GI32", "VT-ROB-ARMI12"],
        )

        # When all Lesson 14 targets are in the future and no scan_targets exist -> SCAN_TARGETS_DEFERRED
        all_future_snap = json.loads(json.dumps(snap))
        all_future_snap["plan"]["exempt_targets"] = [
            {
                "class_code": "VT-C4K-GI32",
                "lesson": "14",
                "class_date": "13/11/2026",
                "class_date_iso": "2026-11-13",
                "week": 46,
                "year": 2026,
                "target_kind": "EXEMPTION",
            }
        ]
        val_deferred = validate_two_week_plan(
            all_future_snap, max_age_minutes=30, business_now=now_b
        )
        self.assertFalse(val_deferred["valid"])
        self.assertEqual(val_deferred["error_code"], "SCAN_TARGETS_DEFERRED")

    async def test_6_5_2_weekly_summary_synthesized_deferred_row_not_failed(self) -> None:
        import sqlite3
        import tempfile
        from pathlib import Path
        from repositories.report_repository import ReportRepository
        from services.report_status import is_session_deferred

        # 1. Direct is_session_deferred check on deferred_reason
        self.assertTrue(is_session_deferred({"deferred_reason": "DEFERRED_FUTURE_DATE"}))
        self.assertTrue(
            is_session_deferred(
                {"scan_target": {"deferred_reason": "DEFERRED_SAME_DAY_BEFORE_CLASS_END"}}
            )
        )

        # 2. In-memory / temp SQLite ReportRepository.get_weekly_summary for deferred W46 B14 (15/11, nx_lms_checked=False)
        from db.database import database_context, init_db

        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "test_weekly_deferred.db"
            init_db(str(db_path))
            conn = sqlite3.connect(db_path)
            try:
                plan_payload = {
                    "snapshot_id": 1,
                    "selected_weeks": [
                        {"week": 45, "year": 2026},
                        {"week": 46, "year": 2026},
                    ],
                    "required_week": {"week": 45, "year": 2026},
                    "latest_week": {"week": 46, "year": 2026},
                    "scan_targets": [
                        {
                            "class_code": "VT-C4K-GB42-HB",
                            "group_name": "[Vũng Tàu] C4K-GB42-HB T4 (18h-20h)",
                            "person": "Nguyễn Văn A",
                            "week": 46,
                            "year": 2026,
                            "lesson": "13",
                            "class_date": "11/11/2026",
                            "class_date_iso": "2026-11-11",
                            "nx_zalo_checked": True,
                            "nx_lms_checked": True,
                        }
                    ],
                    "deferred_targets": [
                        {
                            "class_code": "VT-ROB-ARMI12",
                            "group_name": "[Vũng Tàu] ROB-ARMI12 CN (18h-20h)",
                            "person": "Trần Thị B",
                            "week": 46,
                            "year": 2026,
                            "lesson": "14",
                            "class_date": "15/11/2026",
                            "class_date_iso": "2026-11-15",
                            "target_kind": "EXEMPTION",
                            "deferred_reason": "DEFERRED_FUTURE_DATE",
                            "nx_zalo_checked": False,
                            "nx_lms_checked": False,
                        }
                    ],
                    "bcnb_week_plan": {
                        "required_week": {"week": 45, "year": 2026},
                        "latest_week": {"week": 46, "year": 2026},
                        "selected_weeks": [
                            {"week": 45, "year": 2026},
                            {"week": 46, "year": 2026},
                        ],
                        "latest_data": [
                            {
                                "ma_lop": "VT-ROB-ARMI12",
                                "buoi_so": "14",
                                "ngay_hoc": "15/11/2026",
                                "ngay_hoc_iso": "2026-11-15",
                                "giang_vien": "Trần Thị B",
                                "nx_zalo_checked": False,
                                "nx_lms_checked": False,
                            }
                        ],
                    },
                }
                conn.execute(
                    """
                    INSERT INTO discovery_snapshots (
                        id, observed_at, source_count, recognized_count, expected_count,
                        coverage, delta_count, fingerprint_sha256, status, plan_json, promoted_at
                    ) VALUES (
                        1, '2026-11-12T03:00:00Z', 2, 2, 2, 1.0, 0, 'fp1', 'PROMOTED', ?, '2026-11-12T03:00:00Z'
                    )
                    """,
                    (json.dumps(plan_payload, ensure_ascii=False),),
                )
                job_results = {
                    "snapshot_id": 1,
                    "selected_weeks": [
                        {"week": 45, "year": 2026},
                        {"week": 46, "year": 2026},
                    ],
                    "required_week": {"week": 45, "year": 2026},
                    "items": [
                        {
                            "group": "[Vũng Tàu] C4K-GB42-HB T4 (18h-20h)",
                            "person": "Nguyễn Văn A",
                            "status": "✅ Đã nộp báo cáo",
                            "evidence_state": "SUBMITTED_VERIFIED",
                            "nx_zalo_checked": True,
                            "nx_lms_checked": True,
                            "scan_target": {
                                "class_code": "VT-C4K-GB42-HB",
                                "week": 46,
                                "year": 2026,
                                "lesson": "13",
                                "class_date": "11/11/2026",
                                "class_date_iso": "2026-11-11",
                            },
                        }
                    ],
                }
                conn.execute(
                    "INSERT INTO scan_jobs (id, job_type, status, created_at, started_at, finished_at, results, request_payload, mutates_external) VALUES (10, 'ZALO_SCAN', 'SUCCESS', '2026-11-12T03:01:00Z', '2026-11-12T03:01:05Z', '2026-11-12T03:02:00Z', ?, ?, 1)",
                    (
                        json.dumps(job_results, ensure_ascii=False),
                        json.dumps(
                            {"execution_mode": "production", "scan_plan": plan_payload},
                            ensure_ascii=False,
                        ),
                    ),
                )
                conn.commit()
            finally:
                conn.close()

            with database_context(str(db_path)):
                repo = ReportRepository()
                summary = await repo.get_weekly_summary(
                    week=46, year=2026, execution_mode="production"
                )

            rows_by_code = {r["class_code"]: r for r in summary["rows"]}
            self.assertIn("VT-ROB-ARMI12", rows_by_code)
            deferred_row = rows_by_code["VT-ROB-ARMI12"]
            self.assertTrue(deferred_row.get("session_deferred"))
            self.assertEqual(deferred_row.get("deferred_reason"), "DEFERRED_FUTURE_DATE")
            self.assertEqual(deferred_row["lms_status"], "⏳ Chưa tới giờ kiểm tra")
            self.assertEqual(deferred_row["evaluation_status"], "⏳ Chưa tới giờ kiểm tra")
            self.assertFalse(deferred_row["is_failed"])

            # 3. Enriched deferred context from fallback_bcnb_meta on genuinely unscanned item
            from repositories.report_repository import _sanitize_dashboard_item

            sanitized_unscanned_def = _sanitize_dashboard_item(
                {
                    "group": "[Vũng Tàu] ROB-ARMI12 CN (18h-20h)",
                    "person": "Trần Thị B",
                    "status": "Chưa quét Zalo",
                    "nx_zalo_checked": True,
                    "nx_lms_checked": False,
                    "scan_target": {
                        "class_code": "VT-ROB-ARMI12",
                        "week": 46,
                        "year": 2026,
                        "lesson": "14",
                        "class_date": "15/11/2026",
                        "class_date_iso": "2026-11-15",
                    },
                },
                week=46,
                year=2026,
                source_job_id=10,
                lms_status="❌ Chưa nộp LMS",
                job_timestamp="2026-11-12T03:02:00Z",
                fallback_bcnb_meta={
                    "session_deferred": True,
                    "deferred_reason": "DEFERRED_FUTURE_DATE",
                },
            )
            self.assertTrue(sanitized_unscanned_def.get("session_deferred"))
            self.assertEqual(sanitized_unscanned_def["lms_status"], "⏳ Chưa tới giờ kiểm tra")
            self.assertEqual(
                sanitized_unscanned_def["evaluation_status"],
                "⏳ Chưa tới giờ kiểm tra",
            )
            self.assertFalse(sanitized_unscanned_def["is_failed"])

            # 4. Historical deferral in older snapshot/job MUST NOT mask newer executed scan failure (0/1 LMS comments)
            conn2 = sqlite3.connect(db_path)
            try:
                older_deferred_plan = {
                    **plan_payload,
                    "deferred_targets": [
                        *plan_payload["deferred_targets"],
                        {
                            "class_code": "VT-C4K-LATE1",
                            "group_name": "[Vũng Tàu] C4K-LATE1 T5 (18h-20h)",
                            "person": "Lê Văn C",
                            "week": 46,
                            "year": 2026,
                            "lesson": "5",
                            "class_date": "12/11/2026",
                            "class_date_iso": "2026-11-12",
                            "deferred_reason": "DEFERRED_SAME_DAY_BEFORE_CLASS_END",
                            "nx_zalo_checked": False,
                            "nx_lms_checked": False,
                        },
                    ],
                }
                conn2.execute(
                    "UPDATE discovery_snapshots SET plan_json = ? WHERE id = 1",
                    (json.dumps(older_deferred_plan, ensure_ascii=False),),
                )
                newer_plan = {
                    **plan_payload,
                    "snapshot_id": 2,
                    "scan_targets": [
                        *plan_payload["scan_targets"],
                        {
                            "class_code": "VT-C4K-LATE1",
                            "group_name": "[Vũng Tàu] C4K-LATE1 T5 (18h-20h)",
                            "person": "Lê Văn C",
                            "week": 46,
                            "year": 2026,
                            "lesson": "5",
                            "class_date": "12/11/2026",
                            "class_date_iso": "2026-11-12",
                            "nx_zalo_checked": True,
                            "nx_lms_checked": False,
                        },
                    ],
                }
                newer_job_results = {
                    "snapshot_id": 1,
                    "selected_weeks": [
                        {"week": 45, "year": 2026},
                        {"week": 46, "year": 2026},
                    ],
                    "required_week": {"week": 45, "year": 2026},
                    "items": [
                        *job_results["items"],
                        {
                            "group": "[Vũng Tàu] C4K-LATE1 T5 (18h-20h)",
                            "person": "Lê Văn C",
                            "status": "✅ Đã nộp báo cáo",
                            "evidence_state": "SUBMITTED_VERIFIED",
                            "scan_status": "COMPLETED",
                            "nx_zalo_checked": True,
                            "nx_lms_checked": False,
                            "lms_attendance": {
                                "status": "COMPLETE",
                                "attended_count": 1,
                                "absent_count": 0,
                                "total_students": 1,
                            },
                            "lms_comments": {
                                "status": "MISSING",
                                "submitted_count": 0,
                                "attended_count": 1,
                            },
                            "lms_quality_issues": [
                                {
                                    "code": "LMS_QUALITY_FAIL",
                                    "severity": "FAIL",
                                    "text": "[LMS] Chưa nhận xét học viên (1/1 HS)",
                                }
                            ],
                            "quality_issues": [
                                {
                                    "code": "LMS_QUALITY_FAIL",
                                    "severity": "FAIL",
                                    "text": "[LMS] Chưa nhận xét học viên (1/1 HS)",
                                }
                            ],
                            "scan_target": {
                                "class_code": "VT-C4K-LATE1",
                                "week": 46,
                                "year": 2026,
                                "lesson": "5",
                                "class_date": "12/11/2026",
                                "class_date_iso": "2026-11-12",
                            },
                        },
                    ],
                }
                conn2.execute(
                    "INSERT INTO scan_jobs (id, job_type, status, created_at, started_at, finished_at, results, request_payload, mutates_external) VALUES (11, 'ZALO_SCAN', 'SUCCESS', '2026-11-12T14:01:00Z', '2026-11-12T14:01:05Z', '2026-11-12T14:02:00Z', ?, ?, 1)",
                    (
                        json.dumps(newer_job_results, ensure_ascii=False),
                        json.dumps(
                            {"execution_mode": "production", "scan_plan": newer_plan},
                            ensure_ascii=False,
                        ),
                    ),
                )
                conn2.commit()
            finally:
                conn2.close()

            with database_context(str(db_path)):
                repo = ReportRepository()
                summary_after = await repo.get_weekly_summary(
                    week=46, year=2026, execution_mode="production"
                )

            rows_after = {r["class_code"]: r for r in summary_after["rows"]}
            self.assertIn("VT-C4K-LATE1", rows_after)
            executed_row = rows_after["VT-C4K-LATE1"]
            self.assertFalse(bool(executed_row.get("session_deferred")))
            self.assertEqual(executed_row["lms_status"], "❌ Chưa nhận xét")
            self.assertTrue(executed_row["is_failed"])

            # 5. Newer deferred snapshot (Snapshot 2) MUST override older non-deferred snapshot (Snapshot 1)
            conn3 = sqlite3.connect(db_path)
            try:
                snap1_non_deferred = {
                    **older_deferred_plan,
                    "exempt_targets": [
                        {
                            "class_code": "VT-C4K-B14-REPLAN",
                            "group_name": "[Vũng Tàu] C4K-B14-REPLAN CN (09h-11h)",
                            "person": "Phạm Thị D",
                            "week": 46,
                            "year": 2026,
                            "lesson": "14",
                            "class_date": "15/11/2026",
                            "class_date_iso": "2026-11-15",
                            "nx_zalo_checked": False,
                            "nx_lms_checked": False,
                        }
                    ],
                }
                conn3.execute(
                    "UPDATE discovery_snapshots SET plan_json = ? WHERE id = 1",
                    (json.dumps(snap1_non_deferred, ensure_ascii=False),),
                )
                snap2_deferred = {
                    **newer_plan,
                    "snapshot_id": 2,
                    "exempt_targets": [],
                    "deferred_targets": [
                        *newer_plan["deferred_targets"],
                        {
                            "class_code": "VT-C4K-B14-REPLAN",
                            "group_name": "[Vũng Tàu] C4K-B14-REPLAN CN (09h-11h)",
                            "person": "Phạm Thị D",
                            "week": 46,
                            "year": 2026,
                            "lesson": "14",
                            "class_date": "15/11/2026",
                            "class_date_iso": "2026-11-15",
                            "target_kind": "EXEMPTION",
                            "deferred_reason": "DEFERRED_FUTURE_DATE",
                            "nx_zalo_checked": False,
                            "nx_lms_checked": False,
                            "_ai_comment_verdicts": {"dummy_hash": "VALID_CONCISE"},
                        },
                    ],
                }
                conn3.execute(
                    """
                    INSERT INTO discovery_snapshots (
                        id, observed_at, source_count, recognized_count, expected_count,
                        coverage, delta_count, fingerprint_sha256, status, plan_json, promoted_at
                    ) VALUES (
                        2, '2026-11-12T15:00:00Z', 2, 2, 2, 1.0, 0, 'fp2', 'PROMOTED', ?, '2026-11-12T15:00:00Z'
                    )
                    """,
                    (json.dumps(snap2_deferred, ensure_ascii=False),),
                )
                conn3.commit()
            finally:
                conn3.close()

            with database_context(str(db_path)):
                repo = ReportRepository()
                summary_replan = await repo.get_weekly_summary(
                    week=46, year=2026, execution_mode="production"
                )

            rows_replan = {r["class_code"]: r for r in summary_replan["rows"]}
            self.assertIn("VT-C4K-B14-REPLAN", rows_replan)
            replan_row = rows_replan["VT-C4K-B14-REPLAN"]
            self.assertTrue(replan_row.get("session_deferred"))
            self.assertEqual(replan_row.get("deferred_reason"), "DEFERRED_FUTURE_DATE")
            self.assertEqual(replan_row["lms_status"], "⏳ Chưa tới giờ kiểm tra")
            self.assertEqual(replan_row["evaluation_status"], "⏳ Chưa tới giờ kiểm tra")
            self.assertFalse(replan_row["is_failed"])
            self.assertNotIn(
                "_ai_comment_verdicts",
                replan_row.get("scan_target") or {},
            )

    def test_not_found_verified_with_failed_before_write_stays_missing_unless_write_failed_or_manual(
        self,
    ) -> None:
        armi_row = {
            "class_code": "VT-ROB-ARMI12",
            "lesson": "13",
            "status": "❌ Chưa tìm thấy trong khoảng đã kiểm chứng – Có minh chứng",
            "evidence_state": NOT_FOUND_VERIFIED,
            "scan_status": "VERIFIED",
            "write_status": "FAILED_BEFORE_WRITE",
            "bcnb_update_state": "FAILED_BEFORE_WRITE",
            "error_code": "EVIDENCE_NOT_READY",
        }
        self.assertEqual(categorize_row(armi_row), CATEGORY_MISSING)
        self.assertEqual(
            categorize_row({**armi_row, "manual_approved": True}),
            CATEGORY_DONE,
        )
        self.assertEqual(
            categorize_row({**armi_row, "error_code": "BCNB_WRITE_FAILED"}),
            CATEGORY_REVIEW,
        )
        self.assertEqual(
            categorize_row({**armi_row, "lesson": "14"}),
            CATEGORY_EXEMPT,
        )

    def test_muc_a_legacy_adaptation_and_provenance_checker_note_replacement(self) -> None:
        from services.bcnb_safety import (
            extract_proven_auto_issues_from_audits,
            merge_checker_issue_note,
        )
        from services.report_status import (
            ISSUE_CODE_LMS_ATTENDANCE_CONFLICT_NOTE,
            ISSUE_CODE_LMS_COMMENT_NOTE,
            ISSUE_CODE_LMS_MANUAL_CHECK,
            ISSUE_CODE_LMS_SPCK_COMMENT_MISSING,
            ISSUE_CODE_LMS_SPCK_MISSING,
            ISSUE_CODE_LMS_SPCK_NOTE,
            ISSUE_CODE_LMS_SUMMARY_NOTE,
            ISSUE_CODE_ZALO_REPORT_NO_DATE,
            ISSUE_CODE_ZALO_REPORT_WRONG_DATE,
            SEVERITY_FAIL,
            SEVERITY_NOTE,
            _adapt_legacy_issue,
            has_spck_comment_missing_fail,
            has_spck_missing_fail,
            is_failed,
        )

        # 1. _adapt_legacy_issue maps all new Mức A strings to exact canonical codes & severities
        cases = [
            ("[SPCK] Chưa nộp (0/4)", ISSUE_CODE_LMS_SPCK_MISSING, SEVERITY_FAIL),
            ("[SPCK] Chưa NX (1/4)", ISSUE_CODE_LMS_SPCK_COMMENT_MISSING, SEVERITY_FAIL),
            (
                "[SPCK] Bổ sung nộp đủ bài, tên SP, ảnh",
                ISSUE_CODE_LMS_SPCK_NOTE,
                SEVERITY_NOTE,
            ),
            ("[SPCK] Kiểm tra tay trên LMS", ISSUE_CODE_LMS_MANUAL_CHECK, SEVERITY_NOTE),
            ("[LMS] Chưa NX (2/5)", ISSUE_CODE_LEGACY_UNCLASSIFIED_FAIL, SEVERITY_FAIL),
            (
                "[LMS] Điền tóm tắt bài, kiểm tra điểm danh-NX, viết kỹ NX",
                ISSUE_CODE_LMS_COMMENT_NOTE,
                SEVERITY_NOTE,
            ),
            (
                "[LMS] Chưa có nội dung bài, kiểm tra điểm danh-NX, viết kỹ NX",
                ISSUE_CODE_LMS_COMMENT_NOTE,
                SEVERITY_NOTE,
            ),
            (
                "[LMS] Điền tóm tắt bài, đủ khung Checkpoint",
                ISSUE_CODE_LMS_COMMENT_NOTE,
                SEVERITY_NOTE,
            ),
            (
                "[LMS] Chưa có nội dung bài, đủ khung Checkpoint",
                ISSUE_CODE_LMS_COMMENT_NOTE,
                SEVERITY_NOTE,
            ),
            (
                "[LMS] Điền tóm tắt bài, kiểm tra điểm danh-NX",
                ISSUE_CODE_LMS_ATTENDANCE_CONFLICT_NOTE,
                SEVERITY_NOTE,
            ),
            (
                "[LMS] Chưa có nội dung bài, kiểm tra điểm danh-NX",
                ISSUE_CODE_LMS_ATTENDANCE_CONFLICT_NOTE,
                SEVERITY_NOTE,
            ),
            ("[LMS] Điền tóm tắt bài", ISSUE_CODE_LMS_SUMMARY_NOTE, SEVERITY_NOTE),
            ("[LMS] Chưa có nội dung bài", ISSUE_CODE_LMS_SUMMARY_NOTE, SEVERITY_NOTE),
            ("[LMS] Kiểm tra tay trên LMS", ISSUE_CODE_LMS_MANUAL_CHECK, SEVERITY_NOTE),
            ("[Zalo] Thiếu ngày/buổi", ISSUE_CODE_ZALO_REPORT_NO_DATE, SEVERITY_NOTE),
            ("[Zalo] Sai ngày (04/11)", ISSUE_CODE_ZALO_REPORT_WRONG_DATE, SEVERITY_NOTE),
            (
                "[Zalo] Sai số buổi, lệch tên bài với LMS",
                ISSUE_CODE_LEGACY_UNCLASSIFIED_FAIL,
                SEVERITY_FAIL,
            ),
        ]
        for text_val, expected_code, expected_sev in cases:
            adapted = _adapt_legacy_issue(text_val)
            self.assertIsNotNone(adapted, msg=f"Failed to adapt: {text_val!r}")
            assert adapted is not None
            self.assertEqual(adapted["code"], expected_code, msg=text_val)
            self.assertEqual(adapted["severity"], expected_sev, msg=text_val)

        self.assertTrue(
            has_spck_missing_fail({"lms_quality_issues": ["[SPCK] Chưa nộp (0/4)"]})
        )
        self.assertTrue(
            has_spck_comment_missing_fail({"lms_quality_issues": ["[SPCK] Chưa NX (1/4)"]})
        )
        self.assertFalse(
            is_failed(
                {
                    "status": "✅ Đã báo cáo",
                    "evidence_state": SUBMITTED_VERIFIED,
                    "lms_status": "✅ Đã nộp LMS",
                    "lms_quality_issues": [
                        "[LMS] Điền tóm tắt bài, viết kỹ NX",
                        "[SPCK] Bổ sung tên SP, ảnh",
                    ],
                    "zalo_content_issues": ["[Zalo] Thiếu ngày/buổi"],
                }
            )
        )

        # 2. Provenance migration: historical long [LMS]/[Zalo] auto issues in external_action_audit
        #    are cleanly stripped and replaced with new concise Mức A [SPCK]/[LMS] notes (or ""),
        #    while manual QC notes stay preserved byte-for-byte!
        manual_note = "QC Minh đã nhắn GV bổ sung sớm (09:15) — kiểm tra lại ca tối!"
        existing_on_teaching = (
            f"{manual_note} | "
            "[LMS] Chưa ghi nội dung bài học; "
            "[LMS] Tiêu đề SPCK chưa ghi kèm tên học viên (2/4 HS); "
            "[LMS] SPCK thiếu ảnh đại diện (1/4 HS); "
            "[Zalo] Báo cáo không ghi ngày/buổi"
        )
        legacy_audit_rows = [
            {
                "action_type": "BCNB_UPDATE_CHECKER_NOTE",
                "mode": "production",
                "outcome": "VERIFIED",
                "target_id": "VT-C4K-CSI02",
                "reason": {
                    "class_code": "VT-C4K-CSI02",
                    "lesson": "12",
                    "week": 46,
                    "year": 2026,
                    "bcnb_session_id": "sess_csi02_12",
                    "auto_issues": [
                        "[LMS] Chưa ghi nội dung bài học",
                        "[LMS] Tiêu đề SPCK chưa ghi kèm tên học viên (2/4 HS)",
                        "[LMS] SPCK thiếu ảnh đại diện (1/4 HS)",
                        "[Zalo] Báo cáo không ghi ngày/buổi",
                    ],
                },
                "before_state": {"qc_issue_note": manual_note},
                "after_state": {
                    "qc_issue_note": existing_on_teaching,
                    "bcnb_session_id": "sess_csi02_12",
                    "post_verified": True,
                },
            }
        ]
        proven_legacy = extract_proven_auto_issues_from_audits(
            legacy_audit_rows,
            class_code="VT-C4K-CSI02",
            lesson="12",
            week=46,
            year=2026,
            session_id="sess_csi02_12",
        )
        self.assertEqual(len(proven_legacy), 4)
        replaced_with_muc_a = merge_checker_issue_note(
            existing_on_teaching,
            ["[LMS] Điền tóm tắt bài", "[SPCK] Bổ sung ảnh", "[Zalo] Thiếu ngày/buổi"],
            proven_auto_issues=proven_legacy,
        )
        self.assertEqual(
            replaced_with_muc_a,
            f"{manual_note} | [LMS] Điền tóm tắt bài; [SPCK] Bổ sung ảnh; [Zalo] Thiếu ngày/buổi",
        )

        # When all auto issues are fixed and row had manual note -> preserves manual note byte-for-byte
        cleared_keep_manual = merge_checker_issue_note(
            existing_on_teaching,
            [],
            proven_auto_issues=proven_legacy,
        )
        self.assertEqual(cleared_keep_manual, manual_note)

        # When row had ONLY historical auto notes and all are fixed -> returns ""
        only_legacy_on_teaching = (
            "[LMS] Tiêu đề SPCK chưa ghi kèm tên học viên (2/4 HS); "
            "[LMS] SPCK thiếu ảnh đại diện (1/4 HS)"
        )
        self.assertEqual(
            merge_checker_issue_note(
                only_legacy_on_teaching, [], proven_auto_issues=proven_legacy
            ),
            "",
        )

        # 3. Round-trip provenance on new [SPCK] & [LMS] Mức A notes + non-collision between
        #    [LMS] Chưa NX (1/4) and [SPCK] Chưa NX (1/4) on the same B12/B13 row
        both_chua_nx = merge_checker_issue_note(
            "",
            ["[LMS] Chưa NX (1/4)", "[SPCK] Chưa NX (1/4)", "[SPCK] Bổ sung tên SP"],
        )
        self.assertEqual(
            both_chua_nx,
            "[LMS] Chưa NX (1/4); [SPCK] Chưa NX (1/4); [SPCK] Bổ sung tên SP",
        )
        muc_a_audit = [
            {
                "action_type": "BCNB_UPDATE_CHECKER_NOTE",
                "mode": "production",
                "outcome": "VERIFIED",
                "target_id": "VT-C4K-CSI02",
                "reason": {
                    "class_code": "VT-C4K-CSI02",
                    "lesson": "12",
                    "week": 46,
                    "year": 2026,
                    "bcnb_session_id": "sess_csi02_12",
                    "auto_issues": [
                        "[LMS] Chưa NX (1/4)",
                        "[SPCK] Chưa NX (1/4)",
                        "[SPCK] Bổ sung tên SP",
                    ],
                },
                "before_state": {"qc_issue_note": ""},
                "after_state": {
                    "qc_issue_note": both_chua_nx,
                    "bcnb_session_id": "sess_csi02_12",
                    "post_verified": True,
                },
            }
        ]
        proven_muc_a = extract_proven_auto_issues_from_audits(
            muc_a_audit,
            class_code="VT-C4K-CSI02",
            lesson="12",
            week=46,
            year=2026,
            session_id="sess_csi02_12",
        )
        self.assertEqual(
            proven_muc_a,
            ["[LMS] Chưa NX (1/4)", "[SPCK] Chưa NX (1/4)", "[SPCK] Bổ sung tên SP"],
        )
        self.assertEqual(
            merge_checker_issue_note(both_chua_nx, [], proven_auto_issues=proven_muc_a),
            "",
        )

    def test_missing_attendance_status_is_failed_and_blocks_bcnb_lms_tick(self) -> None:
        from services.report_status import (
            ISSUE_CODE_LMS_QUALITY_FAIL,
            SEVERITY_FAIL,
            SUBMITTED_VERIFIED,
            _adapt_legacy_issue,
            is_failed,
            is_lms_ready_for_bcnb_tick,
            resolve_lms_status,
            resolve_spck_status,
        )

        adapted = _adapt_legacy_issue("[LMS] Chưa điểm danh")
        self.assertEqual(adapted["code"], ISSUE_CODE_LMS_QUALITY_FAIL)
        self.assertEqual(adapted["severity"], SEVERITY_FAIL)

        # Regular & SPCK sessions (including Lesson 14 when teacher hasn't taken attendance)
        for lesson in ("5", "12", "14"):
            row = {
                "class_code": "VT-KIND-ROB4B04",
                "lesson": lesson,
                "status": "✅ Đã báo cáo",
                "evidence_state": SUBMITTED_VERIFIED,
                "lms_attendance": {
                    "status": "MISSING_ATTENDANCE",
                    "attended_count": 0,
                    "absent_count": 0,
                    "unverified_count": 0,
                    "exempt_count": 0,
                    "total_count": 0,
                    "active_student_count": 6,
                },
                "lms_comments": {
                    "status": "EXEMPT" if lesson == "14" else "MISSING_ATTENDANCE",
                    "submitted_count": 0,
                },
                "lms_spck": {
                    "status": "MISSING_ATTENDANCE" if lesson in {"12", "14"} else "NOT_REQUIRED",
                    "submitted_count": 0,
                    "attended_count": 0,
                    "exempt_count": 0,
                },
                "lms_quality_issues": ["[LMS] Chưa điểm danh"],
            }
            self.assertEqual(resolve_lms_status(row), "❌ Chưa điểm danh LMS")
            self.assertTrue(is_failed(row))
            ready, _reason = is_lms_ready_for_bcnb_tick(row)
            self.assertFalse(ready)
            if lesson in {"12", "14"}:
                self.assertEqual(resolve_spck_status(row), "SPCK khóa (chưa điểm danh)")
            else:
                self.assertEqual(resolve_spck_status(row), "")

        # Deferred session still yields ⏳ Chưa tới giờ kiểm tra and is_failed=False
        deferred_row = {
            "class_code": "VT-KIND-ROB4B04",
            "lesson": "12",
            "session_deferred": True,
            "lms_attendance": {"status": "MISSING_ATTENDANCE"},
            "lms_comments": {"status": "MISSING_ATTENDANCE"},
        }
        self.assertEqual(resolve_lms_status(deferred_row), "⏳ Chưa tới giờ kiểm tra")
        self.assertFalse(is_failed(deferred_row))

    def test_dec_056_lms_missing_comment_wording_and_spck_only_classification(self) -> None:
        from services.report_status import (
            SUBMITTED_VERIFIED,
            has_spck_comment_missing_fail,
            has_spck_missing_fail,
            is_failed,
            is_spck_only_warning_row,
            resolve_lms_status,
        )

        # 1A: missing any LMS comment -> ❌ Chưa nhận xét (0/N) or ❌ Chưa nhận xét (thiếu k/N HS)
        row_0_of_6 = {
            "lms_attendance": {"status": "VERIFIED", "attended_count": 6, "absent_count": 0},
            "lms_comments": {"status": "MISSING", "submitted_count": 0},
        }
        self.assertEqual(resolve_lms_status(row_0_of_6), "❌ Chưa nhận xét")

        row_5_of_6 = {
            "lms_attendance": {"status": "VERIFIED", "attended_count": 6, "absent_count": 2},
            "lms_comments": {"status": "MISSING", "submitted_count": 5},
        }
        self.assertEqual(
            resolve_lms_status(row_5_of_6),
            "❌ Chưa nhận xét (thiếu 1/6 HS)",
        )
        self.assertNotIn("HS nghỉ miễn", resolve_lms_status(row_5_of_6))

        row_6_of_6 = {
            "lms_attendance": {"status": "VERIFIED", "attended_count": 6, "absent_count": 0},
            "lms_comments": {"status": "COMPLETE", "submitted_count": 6},
        }
        self.assertEqual(resolve_lms_status(row_6_of_6), "✅ Đã nhận xét 6/6 HS đi học")

        # 3A: UNVERIFIED lms_spck still preserves verified [SPCK] Chưa nộp / Chưa NX fail in issues
        row_spck_unverified_with_prior = {
            "status": "✅ Đã nộp – Có minh chứng",
            "evidence_state": SUBMITTED_VERIFIED,
            "lms_attendance": {"status": "VERIFIED", "attended_count": 6, "absent_count": 0},
            "lms_comments": {"status": "COMPLETE", "submitted_count": 6},
            "lms_spck": {"status": "UNVERIFIED", "submitted_count": 0},
            "lms_quality_issues": [
                {"code": "LMS_SPCK_MISSING", "severity": "FAIL", "text": "[SPCK] Chưa nộp (0/6)"},
            ],
        }
        self.assertTrue(has_spck_missing_fail(row_spck_unverified_with_prior))
        self.assertTrue(is_failed(row_spck_unverified_with_prior))
        self.assertTrue(is_spck_only_warning_row(row_spck_unverified_with_prior))

        row_spck_comm_unverified = {
            "status": "✅ Đã nộp – Có minh chứng",
            "evidence_state": SUBMITTED_VERIFIED,
            "lms_attendance": {"status": "VERIFIED", "attended_count": 4, "absent_count": 0},
            "lms_comments": {"status": "COMPLETE", "submitted_count": 4},
            "lms_spck": {"status": "UNVERIFIED", "submitted_count": 0, "missing_comment_count": 0},
            "lms_quality_issues": [
                {"code": "LMS_SPCK_COMMENT_MISSING", "severity": "FAIL", "text": "[SPCK] Chưa NX (1/4)"},
            ],
        }
        self.assertTrue(has_spck_comment_missing_fail(row_spck_comm_unverified))
        self.assertTrue(is_spck_only_warning_row(row_spck_comm_unverified))

        # Rows with Zalo or LMS error are NOT spck-only
        self.assertFalse(
            is_spck_only_warning_row(
                {
                    **row_spck_unverified_with_prior,
                    "status": "❌ Chưa nhận xét",
                    "evidence_state": "NOT_FOUND_VERIFIED",
                }
            )
        )
        self.assertFalse(
            is_spck_only_warning_row(
                {
                    **row_spck_unverified_with_prior,
                    "lms_comments": {"status": "MISSING", "submitted_count": 5},
                }
            )
        )
        self.assertFalse(is_spck_only_warning_row({**row_spck_unverified_with_prior, "session_deferred": True}))

        # Attendance UNVERIFIED / EXEMPT / MISSING_ATTENDANCE + UNVERIFIED lms_spck + stale SPCK issues -> False
        for att_st in ("UNVERIFIED", "EXEMPT", "MISSING_ATTENDANCE"):
            row_att_guard = {
                "status": "✅ Đã nộp – Có minh chứng",
                "evidence_state": SUBMITTED_VERIFIED,
                "lms_attendance": {"status": att_st, "attended_count": 0},
                "lms_comments": {"status": "EXEMPT" if att_st == "EXEMPT" else att_st, "submitted_count": 0},
                "lms_spck": {"status": "UNVERIFIED", "submitted_count": 0},
                "lms_quality_issues": [
                    {"code": "LMS_SPCK_MISSING", "severity": "FAIL", "text": "[SPCK] Chưa nộp (0/6)"},
                    {"code": "LMS_SPCK_COMMENT_MISSING", "severity": "FAIL", "text": "[SPCK] Chưa NX (1/4)"},
                ],
            }
            self.assertFalse(has_spck_missing_fail(row_att_guard), msg=f"att={att_st}")
            self.assertFalse(has_spck_comment_missing_fail(row_att_guard), msg=f"att={att_st}")

    def test_lesson_14_ranking_notes_classify_as_note_and_preserve_spck_only_warning(self) -> None:
        from services.report_status import (
            ISSUE_CODE_LMS_SPCK_MISSING,
            is_spck_only_warning_row,
        )
        from services.zalo_bcnb_service import _deferred_issue_family_keys

        for text in ("[LMS] Thiếu xếp hạng", "[LMS] Thiếu xếp hạng, chưa đủ họ tên"):
            coerced = coerce_structured_issue(text)
            self.assertEqual(coerced["code"], ISSUE_CODE_LMS_SUMMARY_NOTE)
            self.assertEqual(coerced["severity"], SEVERITY_NOTE)
            self.assertEqual(issue_code(text), ISSUE_CODE_LMS_SUMMARY_NOTE)
            self.assertEqual(issue_severity(text), SEVERITY_NOTE)
            self.assertIn("family:lms_summary", _deferred_issue_family_keys(text))

        row_l14_ranking_only = {
            "lesson": "14",
            "status": "✅ Miễn báo cáo (Buổi 14)",
            "evidence_state": LESSON_14_EXEMPTION,
            "lms_status": "✅ Đã hoàn tất (Buổi 14 miễn NX)",
            "lms_attendance": {"status": "VERIFIED", "attended_count": 4, "absent_count": 0},
            "lms_comments": {"status": "EXEMPT", "submitted_count": 0},
            "lms_spck": {"status": "NOT_REQUIRED"},
            "lms_quality_issues": [
                {"code": ISSUE_CODE_LMS_SUMMARY_NOTE, "severity": SEVERITY_NOTE, "text": "[LMS] Thiếu xếp hạng"}
            ],
        }
        self.assertFalse(is_failed(row_l14_ranking_only))
        self.assertFalse(is_spck_only_warning_row(row_l14_ranking_only))

        row_l14_spck_and_ranking = {
            **row_l14_ranking_only,
            "lms_spck": {"status": "MISSING", "submitted_count": 0, "attended_count": 4, "exempt_count": 0},
            "lms_quality_issues": [
                {"code": ISSUE_CODE_LMS_SUMMARY_NOTE, "severity": SEVERITY_NOTE, "text": "[LMS] Thiếu xếp hạng, chưa đủ họ tên"},
                {"code": ISSUE_CODE_LMS_SPCK_MISSING, "severity": SEVERITY_FAIL, "text": "[SPCK] Chưa nộp (0/4)"},
            ],
        }
        self.assertTrue(is_failed(row_l14_spck_and_ranking))
        self.assertTrue(is_spck_only_warning_row(row_l14_spck_and_ranking))


if __name__ == "__main__":
    unittest.main()
