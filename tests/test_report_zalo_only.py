"""Unit tests for Option A (DEC-065): Teaching AI QC PII stripping and 7-column Zalo-only reports."""

from __future__ import annotations

import csv
from html.parser import HTMLParser
import io
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import time
from typing import Any
import unittest
from unittest.mock import AsyncMock, patch

from db.database import database_context, init_db
from repositories.group_repository import GroupRepository
from repositories.job_repository import JobRepository
from repositories.report_repository import (
    CSV_HEADERS,
    CSV_HEADERS_ZALO_ONLY,
    ReportRepository,
    WeeklySummaryError,
    _resolve_row_issue_description,
    build_weekly_summary_csv,
    filter_failed_weekly_summary_rows,
)
from services.report_email_service import (
    EMAIL_TABLE_HEADERS,
    EMAIL_TABLE_HEADERS_ZALO_ONLY,
    ReportEmailError,
    _EMAIL_TABLE_COL_SPECS_ZALO_ONLY,
    _prepare_email_row_fields,
    build_failed_classes_email_package,
    send_failed_classes_report_email,
)
from services.report_status import (
    CATEGORY_DONE,
    CATEGORY_MISSING,
    CATEGORY_NOT_SCANNED,
    ISSUE_CODE_LMS_SPCK_COMMENT_MISSING,
    ISSUE_CODE_LMS_SPCK_MISSING,
    LESSON_14_EXEMPTION,
    LESSON_14_STATUS,
    LMS_CHECK_DISABLED_STATUS,
    NOT_FOUND_STATUS,
    NOT_FOUND_VERIFIED,
    SEVERITY_FAIL,
    SUBMITTED_LATE_STATUS,
    SUBMITTED_LATE_VERIFIED,
    SUBMITTED_STATUS,
    SUBMITTED_VERIFIED,
    _row_issue_severities,
    is_failed,
    is_spck_only_warning_row,
    strip_teaching_ai_qc_notes,
)

SYNTHETIC_STUDENTS = (
    "Nguyen Van A",
    "Tran Thi B",
    "Le Van C",
    "Pham Thi D",
)

TEACHING_AI_QC_MULTILINE = (
    "[Nhận xét Đánh giá chung]\n"
    "• Chưa có nhận xét Đánh giá chung (1 HS): Nguyen Van A.\n"
    "• Thiếu Điểm cần cải thiện (4 HS): Nguyen Van A, Tran Thi B, Le Van C, Pham Thi D.\n"
    "• Thiếu Lời khuyên/Giải pháp (2 HS): Tran Thi B, Pham Thi D.\n"
    "- Chính tả Summary: tìm hiểu -> tìm hiểu.\n"
    "- Lỗi chính tả: Tran Thi B (Diễn học muộn -> Đi học muộn)."
)

TEACHING_AI_QC_INLINE = (
    "[Nhận xét Đánh giá chung] "
    "• Chưa có nhận xét Đánh giá chung (1 HS): Nguyen Van A. "
    "• Thiếu Điểm cần cải thiện (4 HS): Nguyen Van A, Tran Thi B. "
    "- Chính tả Summary: tìm hiểu -> tìm hiểu. "
    "- Lỗi chính tả: Tran Thi B (Diễn học muộn -> Đi học muộn)."
)


class _TableStructureParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.headers: list[str] = []
        self.col_widths: list[str] = []
        self.group_colspans: list[str] = []
        self.data_row_td_counts: list[int] = []
        self._in_th = False
        self._th_buf: list[str] = []
        self._in_tbody = False
        self._in_tr = False
        self._tr_is_group = False
        self._current_td_count = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr_map = dict(attrs)
        if tag == "col":
            style = str(attr_map.get("style") or "")
            if "width:" in style:
                self.col_widths.append(style.split("width:", 1)[1].split(";", 1)[0].strip())
        elif tag == "th":
            self._in_th = True
            self._th_buf = []
        elif tag == "tbody":
            self._in_tbody = True
        elif tag == "tr" and self._in_tbody:
            self._in_tr = True
            self._tr_is_group = bool(attr_map.get("id"))
            self._current_td_count = 0
        elif tag == "td" and self._in_tr:
            if self._tr_is_group and attr_map.get("colspan"):
                self.group_colspans.append(str(attr_map["colspan"]))
            else:
                self._current_td_count += 1

    def handle_data(self, data: str) -> None:
        if self._in_th:
            self._th_buf.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag == "th" and self._in_th:
            self.headers.append("".join(self._th_buf).strip())
            self._in_th = False
        elif tag == "tbody":
            self._in_tbody = False
        elif tag == "tr" and self._in_tr:
            if not self._tr_is_group and self._current_td_count > 0:
                self.data_row_td_counts.append(self._current_td_count)
            self._in_tr = False
            self._tr_is_group = False


class StripTeachingAiQcNotesTests(unittest.TestCase):
    def _assert_zero_student_pii(self, text: str) -> None:
        for student in SYNTHETIC_STUDENTS:
            self.assertNotIn(student, text)

    def test_strips_multiline_inline_unaccented_and_spell_variants(self) -> None:
        self.assertEqual(strip_teaching_ai_qc_notes(None), "")
        self.assertEqual(strip_teaching_ai_qc_notes(""), "")
        self.assertEqual(strip_teaching_ai_qc_notes(TEACHING_AI_QC_MULTILINE), "")
        self.assertEqual(strip_teaching_ai_qc_notes(TEACHING_AI_QC_INLINE), "")

        unaccented = (
            "[Nhan xet Danh gia chung]\n"
            "- Chua co nhan xet Danh gia chung (1 HS): Nguyen Van A.\n"
            "* Thieu Diem can cai thien (2 HS): Tran Thi B, Le Van C.\n"
            "- Chinh ta Summary: tim hieu -> tim hieu.\n"
            "• Loi chinh ta: Pham Thi D (Dien -> Di)."
        )
        self.assertEqual(strip_teaching_ai_qc_notes(unaccented), "")

        spell_only = (
            "- Chính tả Summary: tìm hiểu -> tìm hiểu.\n"
            "• Lỗi chính tả: Tran Thi B (Diễn học muộn -> Đi học muộn).\n"
            "* Lỗi chính tả: Nguyen Van A (học bài -> học bài)."
        )
        self.assertEqual(strip_teaching_ai_qc_notes(spell_only), "")

        standalone_bullets = (
            "• Chưa có nhận xét Đánh giá chung (1 HS): Nguyen Van A.\n"
            "- Thiếu Điểm mạnh (2 HS): Tran Thi B, Le Van C.\n"
            "• Thiếu Lời khuyên (1 HS): Pham Thi D."
        )
        self.assertEqual(strip_teaching_ai_qc_notes(standalone_bullets), "")

    def test_preserves_zalo_notes_and_genuine_manual_notes_with_zero_pii(self) -> None:
        pipe_zalo = f"{TEACHING_AI_QC_MULTILINE} | [Zalo] Sai ngày (05/12)"
        cleaned_pipe_zalo = strip_teaching_ai_qc_notes(pipe_zalo)
        self.assertEqual(cleaned_pipe_zalo, "[Zalo] Sai ngày (05/12)")
        self._assert_zero_student_pii(cleaned_pipe_zalo)

        manual_and_ai_and_zalo = (
            f"GV đổi lịch T5 | {TEACHING_AI_QC_MULTILINE} | [Zalo] Sai ngày (05/12)"
        )
        cleaned_all = strip_teaching_ai_qc_notes(manual_and_ai_and_zalo)
        self.assertEqual(cleaned_all, "GV đổi lịch T5 | [Zalo] Sai ngày (05/12)")
        self._assert_zero_student_pii(cleaned_all)

        multiline_manual_after = f"{TEACHING_AI_QC_MULTILINE}\nGV đổi lịch T5"
        self.assertEqual(strip_teaching_ai_qc_notes(multiline_manual_after), "GV đổi lịch T5")

        multiline_manual_after_blank = (
            "[Nhận xét Đánh giá chung]\n"
            "• Nhận xét tổng quan bất kỳ (1 HS): Nguyen Van A.\n\n"
            "GV đổi lịch T5"
        )
        self.assertEqual(
            strip_teaching_ai_qc_notes(multiline_manual_after_blank),
            "GV đổi lịch T5",
        )

        inline_with_zalo_no_pipe = f"{TEACHING_AI_QC_INLINE} [Zalo] Thiếu ngày/buổi"
        self.assertEqual(
            strip_teaching_ai_qc_notes(inline_with_zalo_no_pipe),
            "[Zalo] Thiếu ngày/buổi",
        )

        genuine_manual_bullet = "- GV xin dời buổi sang T6"
        self.assertEqual(
            strip_teaching_ai_qc_notes(genuine_manual_bullet),
            genuine_manual_bullet,
        )

        genuine_manual_no_colon = "GV còn lỗi chính tả nhẹ cần lưu ý"
        self.assertEqual(
            strip_teaching_ai_qc_notes(genuine_manual_no_colon),
            genuine_manual_no_colon,
        )

    def test_row_issue_severities_ignores_teaching_ai_qc_blocks(self) -> None:
        row_only_ai = {
            "qc_issue_note": TEACHING_AI_QC_MULTILINE,
            "issue_description": TEACHING_AI_QC_INLINE,
        }
        self.assertEqual(_row_issue_severities(row_only_ai), (False, False))

        row_ai_plus_zalo_note = {
            "qc_issue_note": f"{TEACHING_AI_QC_MULTILINE} | [Zalo] Sai ngày (05/12)",
        }
        self.assertEqual(_row_issue_severities(row_ai_plus_zalo_note), (False, True))

    def test_adversarial_pii_bypasses_and_linear_time_non_redos(self) -> None:
        # 1. Multiline spelling header-only blocks (Lỗi chính tả: / Chính tả Summary:)
        multiline_spell_only = (
            "- Lỗi chính tả:\n"
            "• Nguyen Van A (học bài -> học bài)\n"
            "- Tran Thi B (diễn -> đi)"
        )
        self.assertEqual(strip_teaching_ai_qc_notes(multiline_spell_only), "")
        self.assertEqual(
            strip_teaching_ai_qc_notes("- Chính tả Summary:\n• tìm hiểu -> tìm hiểu"),
            "",
        )
        multiline_spell_with_manual = (
            "- Lỗi chính tả:\n"
            "• Nguyen Van A (a -> b)\n\n"
            "GV đổi lịch T5"
        )
        self.assertEqual(strip_teaching_ai_qc_notes(multiline_spell_with_manual), "GV đổi lịch T5")

        # 2. Inline Teaching AI bullet / block / spelling after a leading bot tag
        after_bot_bullet = (
            "[Zalo] Sai ngày (05/12) • Chưa có nhận xét Đánh giá chung (1 HS): Nguyen Van A."
        )
        self.assertEqual(strip_teaching_ai_qc_notes(after_bot_bullet), "[Zalo] Sai ngày (05/12)")

        surrounded_bot_tag = (
            "[Nhận xét Đánh giá chung] • HS: Nguyen Van A. "
            "[Zalo] Sai ngày (05/12) - Lỗi chính tả: Tran Thi B (a -> b)"
        )
        self.assertEqual(strip_teaching_ai_qc_notes(surrounded_bot_tag), "[Zalo] Sai ngày (05/12)")

        # 3. No-space dash bullets inside [Nhận xét Đánh giá chung]
        no_space_bullets = (
            "[Nhận xét Đánh giá chung]\n"
            "-Chưa có nhận xét Đánh giá chung (1 HS): Nguyen Van A.\n"
            "-Học sinh nghỉ: Tran Thi B."
        )
        self.assertEqual(strip_teaching_ai_qc_notes(no_space_bullets), "")

        # 4. Pipe or semicolon inside an AI bullet must NOT leak the right side
        pipe_inside_ai = "• Thiếu Lời khuyên | Giải pháp (1 HS): Nguyen Van A."
        self.assertEqual(strip_teaching_ai_qc_notes(pipe_inside_ai), "")

        semicolon_inside_ai = (
            "GV đổi lịch T5 [Nhận xét Đánh giá chung] "
            "• Thiếu Điểm mạnh: Nguyen Van A; Tran Thi B"
        )
        self.assertEqual(strip_teaching_ai_qc_notes(semicolon_inside_ai), "GV đổi lịch T5")

        no_bullet_spell = "GV đổi lịch T5. Lỗi chính tả: Tran Thi B (a -> b)."
        self.assertEqual(strip_teaching_ai_qc_notes(no_bullet_spell), "GV đổi lịch T5.")

        # 5. Bot [LMS] message mentioning '- chưa rõ điểm cần cải thiện' stays intact
        lms_bot_msg = (
            "[LMS] Nhận xét cần xem lại "
            "(3/4 nhận xét - chưa rõ điểm cần cải thiện: 3/4, chưa rõ lời khuyên/giải pháp: 3/4)"
        )
        self.assertEqual(strip_teaching_ai_qc_notes(lms_bot_msg), lms_bot_msg)

        # 6. Linear-time non-ReDoS performance on 20,000 spaces / repeated punctuation
        for payload in (
            "• Chưa có nhận xét " + (" " * 20000) + "end",
            "-" + (" " * 20000) + "end",
            "[Nhận xét Đánh giá chung]" + (" " * 20000) + "end",
        ):
            t0 = time.perf_counter()
            out = strip_teaching_ai_qc_notes(payload)
            elapsed = time.perf_counter() - t0
            self.assertLess(
                elapsed,
                0.15,
                msg=f"Potential ReDoS: elapsed={elapsed:.3f}s on len={len(payload)}",
            )
            self._assert_zero_student_pii(out)


class IsFailedZaloOnlyTests(unittest.TestCase):
    def test_is_failed_include_lms_false_ignores_lms_and_spck_but_catches_zalo(self) -> None:
        lms_unsubmitted_row = {
            "status": SUBMITTED_STATUS,
            "evidence_state": SUBMITTED_VERIFIED,
            "nx_zalo_checked": True,
            "nx_lms_checked": False,
            "lms_status": "❌ Chưa nộp LMS",
        }
        missing_att_row = {
            "status": SUBMITTED_STATUS,
            "evidence_state": SUBMITTED_VERIFIED,
            "lms_attendance": {"status": "MISSING_ATTENDANCE", "attended_count": 0},
            "lms_comments": {"status": "MISSING_ATTENDANCE", "submitted_count": 0},
            "lms_quality_issues": ["[LMS] Chưa điểm danh"],
        }
        spck_missing_row = {
            "lesson": "12",
            "status": SUBMITTED_STATUS,
            "evidence_state": SUBMITTED_VERIFIED,
            "lms_status": "✅ Đã nhận xét 4/4 HS đi học",
            "lms_attendance": {"status": "VERIFIED", "attended_count": 4, "absent_count": 0},
            "lms_comments": {"status": "COMPLETE", "submitted_count": 4},
            "lms_spck": {"status": "MISSING", "submitted_count": 0, "attended_count": 4, "exempt_count": 0},
            "lms_quality_issues": [
                {"code": ISSUE_CODE_LMS_SPCK_MISSING, "severity": SEVERITY_FAIL, "text": "[SPCK] Chưa nộp (0/4)"}
            ],
        }
        spck_comment_missing_row = {
            **spck_missing_row,
            "lms_spck": {"status": "COMPLETE", "submitted_count": 4, "missing_comment_count": 2},
            "lms_quality_issues": [
                {
                    "code": ISSUE_CODE_LMS_SPCK_COMMENT_MISSING,
                    "severity": SEVERITY_FAIL,
                    "text": "[SPCK] Chưa NX (2/4)",
                }
            ],
        }
        zalo_missing_row = {
            "status": NOT_FOUND_STATUS,
            "evidence_state": NOT_FOUND_VERIFIED,
            "lms_status": "✅ Đã nộp LMS",
        }
        zalo_review_row = {
            "status": "⚠️ Không đủ bằng chứng – Cần kiểm tra thủ công",
            "evidence_state": "INSUFFICIENT_EVIDENCE",
            "lms_status": "✅ Đã nộp LMS",
        }
        zalo_late_row = {
            "status": SUBMITTED_LATE_STATUS,
            "evidence_state": SUBMITTED_LATE_VERIFIED,
            "nx_lms_checked": False,
        }
        lesson14_row = {
            "lesson": "14",
            "status": LESSON_14_STATUS,
            "evidence_state": LESSON_14_EXEMPTION,
            "lms_spck": {"status": "MISSING", "submitted_count": 0},
        }
        unscanned_row = {
            "zalo_status": "Chưa quét Zalo",
            "lms_status": "❌ Chưa nộp LMS",
        }
        deferred_row = {
            "status": NOT_FOUND_STATUS,
            "evidence_state": NOT_FOUND_VERIFIED,
            "session_deferred": True,
        }

        # include_lms=False ignores all LMS & SPCK failures
        self.assertFalse(is_failed(lms_unsubmitted_row, include_lms=False))
        self.assertFalse(is_failed(missing_att_row, include_lms=False))
        self.assertFalse(is_failed(spck_missing_row, include_lms=False))
        self.assertFalse(is_failed(spck_comment_missing_row, include_lms=False))
        self.assertFalse(is_failed(zalo_late_row, include_lms=False))
        self.assertFalse(is_failed(lesson14_row, include_lms=False))
        self.assertFalse(is_failed(unscanned_row, include_lms=False))
        self.assertFalse(is_failed(deferred_row, include_lms=False))

        # include_lms=False still catches Zalo MISSING and REVIEW
        self.assertTrue(is_failed(zalo_missing_row, include_lms=False))
        self.assertTrue(is_failed(zalo_review_row, include_lms=False))

        # is_spck_only_warning_row always False when include_lms=False
        self.assertFalse(is_spck_only_warning_row(spck_missing_row, include_lms=False))
        self.assertFalse(is_spck_only_warning_row(spck_comment_missing_row, include_lms=False))

        # include_lms=True retains 100% backward compatibility
        self.assertTrue(is_failed(lms_unsubmitted_row, include_lms=True))
        self.assertTrue(is_failed(missing_att_row, include_lms=True))
        self.assertTrue(is_failed(spck_missing_row, include_lms=True))
        self.assertTrue(is_spck_only_warning_row(spck_missing_row, include_lms=True))
        self.assertTrue(is_failed(unscanned_row, include_lms=True))


class ReportRepositoryAndCsvZaloOnlyTests(unittest.IsolatedAsyncioTestCase):
    def test_resolve_issue_description_sanitizes_pii_and_respects_include_lms(self) -> None:
        item = {
            "qc_issue_note": (
                f"GV đổi lịch T5 | {TEACHING_AI_QC_MULTILINE} | "
                "[LMS] Chưa có nội dung bài; [SPCK] Chưa nộp (0/4); [Zalo] Sai ngày (05/12)"
            ),
            "quality_issues": [
                {"code": "LMS_QUALITY_FAIL", "severity": "FAIL", "text": "[LMS] Chưa NX (4/4)"},
                {"code": "ZALO_REPORT_NO_DATE", "severity": "NOTE", "text": "[Zalo] Thiếu ngày/buổi"},
            ],
            "lms_quality_issues": [
                {"code": "LMS_SPCK_MISSING", "severity": "FAIL", "text": "[SPCK] Chưa nộp (0/4)"},
            ],
            "zalo_content_issues": [
                {"code": "ZALO_REPORT_WRONG_DATE", "severity": "NOTE", "text": "[Zalo] Sai ngày (05/12)"},
            ],
            "lms_lesson_summary": "Bài 5: Lập trình vòng lặp for",
            "evidence_state": SUBMITTED_VERIFIED,
            "evidence": {
                "matched_message_text": "Báo cáo buổi 5 ngày 05/12: Học về biến số",
                "date_context": {"target_lesson": "5", "content_lesson": "5"},
            },
        }

        desc_zalo_only = _resolve_row_issue_description(item, st={}, include_lms=False)
        self.assertIn("GV đổi lịch T5", desc_zalo_only)
        self.assertIn("[Zalo] Sai ngày (05/12)", desc_zalo_only)
        self.assertIn("[Zalo] Thiếu ngày/buổi", desc_zalo_only)
        self.assertNotIn("[LMS]", desc_zalo_only)
        self.assertNotIn("[SPCK]", desc_zalo_only)
        self.assertNotIn("Lệch tên bài", desc_zalo_only)
        for student in SYNTHETIC_STUDENTS:
            self.assertNotIn(student, desc_zalo_only)

        # Even with include_lms=True, Teaching AI QC PII MUST NEVER leak
        desc_full = _resolve_row_issue_description(item, st={}, include_lms=True)
        self.assertIn("GV đổi lịch T5", desc_full)
        self.assertIn("[LMS] Chưa có nội dung bài", desc_full)
        self.assertIn("[SPCK] Chưa nộp (0/4)", desc_full)
        self.assertIn("[Zalo] Sai ngày (05/12)", desc_full)
        for student in SYNTHETIC_STUDENTS:
            self.assertNotIn(student, desc_full)

        # LMS segment followed by pipe + manual note still preserves manual note in Zalo-only mode
        item_lms_then_manual = {
            "qc_issue_note": "[LMS] Chưa có nội dung bài | GV đổi lịch T5",
        }
        self.assertEqual(
            _resolve_row_issue_description(item_lms_then_manual, st={}, include_lms=False),
            "GV đổi lịch T5",
        )

    def test_build_weekly_summary_csv_7_columns_zalo_only_vs_8_columns_legacy(self) -> None:
        rows = [
            {
                "class_code": "VT-C4K-ZALO01",
                "teacher": "Giảng viên Z1",
                "lesson": "5",
                "class_date": "05/12/2026",
                "zalo_status": "❌ Chưa nhận xét",
                "lms_status": "❌ Chưa nộp LMS",
                "qc_issue_note": (
                    f"GV đổi lịch T5 | {TEACHING_AI_QC_MULTILINE} | "
                    "[LMS] Chưa có nội dung bài; [Zalo] Sai ngày (05/12)"
                ),
                "verified_at": "2026-12-06T10:00:00Z",
            }
        ]

        csv_zalo = build_weekly_summary_csv(rows, include_lms=False)
        parsed_zalo = list(csv.reader(io.StringIO(csv_zalo.lstrip("\ufeff"))))
        self.assertEqual(len(CSV_HEADERS_ZALO_ONLY), 7)
        self.assertEqual(parsed_zalo[0], list(CSV_HEADERS_ZALO_ONLY))
        self.assertEqual(len(parsed_zalo[0]), 7)
        self.assertEqual(len(parsed_zalo[1]), 7)
        self.assertNotIn("Trạng thái LMS", parsed_zalo[0])
        self.assertNotIn("NX LMS", parsed_zalo[0])
        self.assertNotIn("LMS", csv_zalo)
        self.assertIn("GV đổi lịch T5", parsed_zalo[1][5])
        self.assertIn("[Zalo] Sai ngày (05/12)", parsed_zalo[1][5])
        for student in SYNTHETIC_STUDENTS:
            self.assertNotIn(student, csv_zalo)

        csv_full = build_weekly_summary_csv(rows, include_lms=True)
        parsed_full = list(csv.reader(io.StringIO(csv_full.lstrip("\ufeff"))))
        self.assertEqual(len(CSV_HEADERS), 8)
        self.assertEqual(parsed_full[0], list(CSV_HEADERS))
        self.assertEqual(len(parsed_full[0]), 8)
        self.assertEqual(len(parsed_full[1]), 8)
        self.assertEqual(parsed_full[1][5], "❌ Chưa nộp LMS")
        for student in SYNTHETIC_STUDENTS:
            self.assertNotIn(student, csv_full)

    async def test_get_weekly_summary_sqlite_include_lms_false_and_true(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "test_zalo_only_summary.db"
            init_db(str(db_path))

            # Empty DB early return exposes lms_check_enabled accurately
            with database_context(str(db_path)):
                repo = ReportRepository()
                empty_zalo = await repo.get_weekly_summary(include_lms=False)
                self.assertFalse(empty_zalo["lms_check_enabled"])
                self.assertEqual(empty_zalo["summary"]["failed_count"], 0)

            plan_payload = {
                "snapshot_id": 1,
                "selected_weeks": [{"week": 49, "year": 2026}, {"week": 50, "year": 2026}],
                "required_week": {"week": 49, "year": 2026},
                "latest_week": {"week": 50, "year": 2026},
                "scan_targets": [
                    {
                        "class_code": "VT-C4K-ZMISS",
                        "group_name": "VT-C4K-ZMISS",
                        "person": "GV Zalo Missing",
                        "week": 50,
                        "year": 2026,
                        "lesson": "5",
                        "class_date": "05/12/2026",
                        "class_date_iso": "2026-12-05",
                        "nx_zalo_checked": False,
                        "nx_lms_checked": True,
                        "qc_issue_note": f"{TEACHING_AI_QC_MULTILINE} | [Zalo] Sai ngày (05/12)",
                    },
                    {
                        "class_code": "VT-C4K-LMSONLY",
                        "group_name": "VT-C4K-LMSONLY",
                        "person": "GV LMS Fail Only",
                        "week": 50,
                        "year": 2026,
                        "lesson": "6",
                        "class_date": "06/12/2026",
                        "class_date_iso": "2026-12-06",
                        "nx_zalo_checked": True,
                        "nx_lms_checked": False,
                        "qc_issue_note": f"GV đổi lịch T5 | {TEACHING_AI_QC_MULTILINE}",
                    },
                    {
                        "class_code": "VT-C4K-UNSCANNED",
                        "group_name": "VT-C4K-UNSCANNED",
                        "person": "GV Unscanned",
                        "week": 50,
                        "year": 2026,
                        "lesson": "7",
                        "class_date": "07/12/2026",
                        "class_date_iso": "2026-12-07",
                        "nx_zalo_checked": False,
                        "nx_lms_checked": False,
                        "qc_issue_note": TEACHING_AI_QC_MULTILINE,
                    },
                ],
                "deferred_targets": [],
                "bcnb_week_plan": {
                    "required_week": {"week": 49, "year": 2026},
                    "latest_week": {"week": 50, "year": 2026},
                    "selected_weeks": [{"week": 49, "year": 2026}, {"week": 50, "year": 2026}],
                },
            }
            job_results = {
                "snapshot_id": 1,
                "selected_weeks": [{"week": 49, "year": 2026}, {"week": 50, "year": 2026}],
                "required_week": {"week": 49, "year": 2026},
                "lms_fetch_unavailable": True,
                "items": [
                    {
                        "group": "VT-C4K-ZMISS",
                        "person": "GV Zalo Missing",
                        "status": NOT_FOUND_STATUS,
                        "evidence_state": NOT_FOUND_VERIFIED,
                        "nx_zalo_checked": False,
                        "nx_lms_checked": True,
                        "qc_issue_note": f"{TEACHING_AI_QC_MULTILINE} | [Zalo] Sai ngày (05/12)",
                        "lms_quality_issues": [
                            {"code": "LMS_SUMMARY_NOTE", "severity": "NOTE", "text": "[LMS] Chưa có nội dung bài"}
                        ],
                        "scan_target": {
                            "class_code": "VT-C4K-ZMISS",
                            "week": 50,
                            "year": 2026,
                            "lesson": "5",
                            "class_date": "05/12/2026",
                            "class_date_iso": "2026-12-05",
                        },
                        "evidence": {"scanned_at": "2026-12-06T08:00:00Z"},
                    },
                    {
                        "group": "VT-C4K-LMSONLY",
                        "person": "GV LMS Fail Only",
                        "status": SUBMITTED_STATUS,
                        "evidence_state": SUBMITTED_VERIFIED,
                        "nx_zalo_checked": True,
                        "nx_lms_checked": False,
                        "qc_issue_note": f"GV đổi lịch T5 | {TEACHING_AI_QC_MULTILINE}",
                        "lms_attendance": {"status": "MISSING_ATTENDANCE", "attended_count": 0},
                        "lms_comments": {"status": "MISSING_ATTENDANCE", "submitted_count": 0},
                        "lms_quality_issues": [
                            {"code": "LMS_QUALITY_FAIL", "severity": "FAIL", "text": "[LMS] Chưa điểm danh"}
                        ],
                        "scan_target": {
                            "class_code": "VT-C4K-LMSONLY",
                            "week": 50,
                            "year": 2026,
                            "lesson": "6",
                            "class_date": "06/12/2026",
                            "class_date_iso": "2026-12-06",
                        },
                        "evidence": {"scanned_at": "2026-12-06T08:05:00Z"},
                    },
                ],
            }

            conn = sqlite3.connect(db_path)
            try:
                conn.execute(
                    """
                    INSERT INTO discovery_snapshots (
                        id, observed_at, source_count, recognized_count, expected_count,
                        coverage, delta_count, fingerprint_sha256, status, plan_json, promoted_at
                    ) VALUES (
                        1, '2026-12-06T07:00:00Z', 3, 3, 3, 1.0, 0, 'fp_opt_a', 'PROMOTED', ?, '2026-12-06T07:00:00Z'
                    )
                    """,
                    (json.dumps(plan_payload, ensure_ascii=False),),
                )
                conn.execute(
                    """
                    INSERT INTO scan_jobs (
                        id, job_type, status, created_at, started_at, finished_at,
                        results, request_payload, mutates_external
                    ) VALUES (
                        101, 'ZALO_SCAN', 'SUCCESS',
                        '2026-12-06T07:30:00Z', '2026-12-06T07:31:00Z', '2026-12-06T08:10:00Z',
                        ?, ?, 1
                    )
                    """,
                    (
                        json.dumps(job_results, ensure_ascii=False),
                        json.dumps({"execution_mode": "production", "scan_plan": plan_payload}, ensure_ascii=False),
                    ),
                )
                conn.commit()
            finally:
                conn.close()

            with database_context(str(db_path)):
                repo = ReportRepository()
                summary_zalo = await repo.get_weekly_summary(
                    week=50, year=2026, execution_mode="production", include_lms=False
                )
                summary_full = await repo.get_weekly_summary(
                    week=50, year=2026, execution_mode="production", include_lms=True
                )

            # 1. Zalo-only summary assertions
            self.assertFalse(summary_zalo["lms_check_enabled"])
            self.assertFalse(summary_zalo["lms_fetch_unavailable"])
            self.assertEqual(summary_zalo["summary"]["failed_count"], 1)
            self.assertEqual(summary_zalo["summary"]["lms_overdue"], 0)
            self.assertEqual(summary_zalo["lms_summary"]["missing_count"], 0)

            zalo_rows = {r["class_code"]: r for r in summary_zalo["rows"]}
            for row in zalo_rows.values():
                self.assertEqual(row["lms_status"], LMS_CHECK_DISABLED_STATUS)
                self.assertTrue(row.get("lms_check_disabled"))

            self.assertTrue(zalo_rows["VT-C4K-ZMISS"]["is_failed"])
            self.assertEqual(zalo_rows["VT-C4K-ZMISS"]["category"], CATEGORY_MISSING)
            self.assertEqual(zalo_rows["VT-C4K-ZMISS"]["issue_description"], "[Zalo] Sai ngày (05/12)")

            self.assertFalse(zalo_rows["VT-C4K-LMSONLY"]["is_failed"])
            self.assertEqual(zalo_rows["VT-C4K-LMSONLY"]["category"], CATEGORY_DONE)
            self.assertIs(zalo_rows["VT-C4K-LMSONLY"]["nx_lms_checked"], False)
            self.assertEqual(zalo_rows["VT-C4K-LMSONLY"]["issue_description"], "GV đổi lịch T5")

            self.assertFalse(zalo_rows["VT-C4K-UNSCANNED"]["is_failed"])
            self.assertEqual(zalo_rows["VT-C4K-UNSCANNED"]["category"], CATEGORY_NOT_SCANNED)
            self.assertEqual(zalo_rows["VT-C4K-UNSCANNED"]["issue_description"], "")
            self.assertEqual(zalo_rows["VT-C4K-UNSCANNED"]["qc_issue_note"], "")

            # ZERO PII anywhere in the JSON payload (rows AND items)
            serialized_zalo = json.dumps(summary_zalo, ensure_ascii=False)
            for student in SYNTHETIC_STUDENTS:
                self.assertNotIn(student, serialized_zalo)

            # filter_failed_weekly_summary_rows with include_lms=False
            filtered_zalo = filter_failed_weekly_summary_rows(
                summary_zalo["rows"], include_lms=False
            )
            self.assertEqual([r["class_code"] for r in filtered_zalo], ["VT-C4K-ZMISS"])

            # 2. Legacy include_lms=True still classifies LMS failures & STILL strips PII
            self.assertTrue(summary_full["lms_check_enabled"])
            self.assertEqual(summary_full["summary"]["failed_count"], 3)
            full_rows = {r["class_code"]: r for r in summary_full["rows"]}
            self.assertTrue(full_rows["VT-C4K-LMSONLY"]["is_failed"])
            self.assertTrue(full_rows["VT-C4K-UNSCANNED"]["is_failed"])
            serialized_full = json.dumps(summary_full, ensure_ascii=False)
            for student in SYNTHETIC_STUDENTS:
                self.assertNotIn(student, serialized_full)


class ReportEmailZaloOnlyTests(unittest.IsolatedAsyncioTestCase):
    def _build_mixed_rows(self) -> list[dict[str, Any]]:
        return [
            {
                "class_code": "VT-C4K-REV01",
                "teacher": "Giảng viên Review",
                "lesson": "3",
                "class_date": "05/12/2026",
                "zalo_status": "⚠️ Không đủ bằng chứng – Cần kiểm tra thủ công",
                "evidence_state": "INSUFFICIENT_EVIDENCE",
                "lms_status": "✅ Đã nhận xét 5/5 HS đi học",
                "qc_issue_note": f"GV đổi lịch T5 | {TEACHING_AI_QC_MULTILINE}",
            },
            {
                "class_code": "VT-C4K-ZMISS01",
                "teacher": "Nguyễn Văn Test (2 lỗi trễ tháng này)",
                "lesson": "5",
                "class_date": "05/12/2026",
                "zalo_status": "❌ Chưa nhận xét",
                "evidence_state": NOT_FOUND_VERIFIED,
                "lms_attendance": {"status": "VERIFIED", "attended_count": 5, "absent_count": 0},
                "lms_comments": {"status": "MISSING", "submitted_count": 0},
                "qc_issue_note": f"{TEACHING_AI_QC_MULTILINE} | [LMS] Chưa có nội dung bài; [Zalo] Sai ngày (05/12)",
                "lms_quality_issues": [
                    {"code": "LMS_QUALITY_FAIL", "severity": "FAIL", "text": "[LMS] Chưa NX (5/5)"},
                    {"code": "LMS_SUMMARY_NOTE", "severity": "NOTE", "text": "[LMS] Chưa có nội dung bài"},
                ],
            },
            {
                "class_code": "VT-C4K-LMSONLY",
                "teacher": "Giảng viên LMS",
                "lesson": "4",
                "class_date": "05/12/2026",
                "zalo_status": SUBMITTED_STATUS,
                "evidence_state": SUBMITTED_VERIFIED,
                "lms_attendance": {"status": "VERIFIED", "attended_count": 4, "absent_count": 0},
                "lms_comments": {"status": "MISSING", "submitted_count": 0},
                "lms_quality_issues": [
                    {"code": "LMS_QUALITY_FAIL", "severity": "FAIL", "text": "[LMS] Chưa NX (4/4)"},
                ],
            },
            {
                "class_code": "VT-ROB-SPCKONLY",
                "teacher": "Giảng viên SPCK",
                "lesson": "12",
                "class_date": "05/12/2026",
                "zalo_status": SUBMITTED_STATUS,
                "evidence_state": SUBMITTED_VERIFIED,
                "lms_attendance": {"status": "VERIFIED", "attended_count": 4, "absent_count": 0},
                "lms_comments": {"status": "COMPLETE", "submitted_count": 4},
                "lms_spck": {"status": "MISSING", "submitted_count": 0, "attended_count": 4, "exempt_count": 0},
                "lms_quality_issues": [
                    {"code": ISSUE_CODE_LMS_SPCK_MISSING, "severity": SEVERITY_FAIL, "text": "[SPCK] Chưa nộp (0/4)"},
                ],
            },
        ]

    def test_7_col_zalo_only_email_package_vs_8_col_legacy(self) -> None:
        self.assertEqual(len(EMAIL_TABLE_HEADERS), 8)
        self.assertEqual(len(EMAIL_TABLE_HEADERS_ZALO_ONLY), 7)
        self.assertNotIn("NX LMS", EMAIL_TABLE_HEADERS_ZALO_ONLY)
        total_pct = sum(int(w.rstrip("%")) for w, _a in _EMAIL_TABLE_COL_SPECS_ZALO_ONLY)
        self.assertEqual(total_pct, 100)

        rows = self._build_mixed_rows()
        pkg = build_failed_classes_email_package(
            week=49,
            year=2026,
            failed_rows=rows,
            total_rows_count=20,
            selected_job_id=701,
            recipients=["quangda@mindx.net.vn"],
            include_lms=False,
        )

        self.assertFalse(pkg["lms_check_enabled"])
        self.assertEqual(pkg["nx_failed_count"], 2)
        self.assertEqual(pkg["spck_only_count"], 0)
        self.assertEqual(pkg["spck_only_classes_count"], 0)
        self.assertNotIn("VT-C4K-LMSONLY", pkg["html_body"])
        self.assertNotIn("VT-ROB-SPCKONLY", pkg["html_body"])
        self.assertNotIn("group-spck-only", pkg["html_table"])
        self.assertNotIn("Lưu ý lớp chưa hoàn tất SPCK", pkg["html_body"])
        self.assertNotIn("NX LMS", pkg["html_table"])
        self.assertNotIn("NX LMS", pkg["text_table"])

        # Exact 7-column HTML table structure + priority sorting (MISSING before REVIEW)
        parser = _TableStructureParser()
        parser.feed(pkg["html_table"])
        self.assertEqual(parser.headers, list(EMAIL_TABLE_HEADERS_ZALO_ONLY))
        self.assertEqual(len(parser.col_widths), 7)
        self.assertEqual(parser.group_colspans, ["7", "7"])
        self.assertEqual(parser.data_row_td_counts, [7, 7])
        self.assertLess(
            pkg["html_table"].index("VT-C4K-ZMISS01"),
            pkg["html_table"].index("VT-C4K-REV01"),
        )

        # Zalo-focused wording & breakdown (no misleading LMS labels)
        self.assertIn("Số buổi học lỗi nhận xét Zalo", pkg["html_body"])
        self.assertIn("Chưa nhận xét Zalo: 1", pkg["html_body"])
        self.assertIn("Cần kiểm tra thủ công: 1", pkg["html_body"])
        self.assertIn("Chưa nhận xét Zalo: 1 · Cần kiểm tra thủ công: 1", pkg["text_body"])
        for forbidden in (
            "Thiếu cả hai",
            "Thiếu LMS",
            "Thiếu nội dung bài",
            "đã xong LMS",
            "[LMS]",
            "[SPCK]",
            "Lưu ý SPCK",
        ):
            self.assertNotIn(forbidden, pkg["html_body"])
            self.assertNotIn(forbidden, pkg["text_body"])

        # BizFly inline <span> color & Teaching link & late badge preserved
        self.assertIn(
            '<span style="color:#dc2626;font-weight:700;">❌ Chưa nhận xét</span>',
            pkg["html_table"],
        )
        self.assertIn("⏱ 2 lỗi trễ tháng này", pkg["html_table"])
        self.assertIn("check_nhanxet.php?week=49&amp;year=2026", pkg["html_body"])
        self.assertIn("GV đổi lịch T5", pkg["html_table"])
        self.assertIn("[Zalo] Sai ngày (05/12)", pkg["html_table"])

        # Exact 7-column CSV
        parsed_csv = list(csv.reader(io.StringIO(pkg["csv_text"].lstrip("\ufeff"))))
        self.assertEqual(parsed_csv[0], list(CSV_HEADERS_ZALO_ONLY))
        self.assertEqual(len(parsed_csv[0]), 7)
        self.assertEqual([r[0] for r in parsed_csv[1:]], ["VT-C4K-ZMISS01", "VT-C4K-REV01"])

        # ZERO student PII across ALL output artifacts
        for surface in (
            pkg["html_table"],
            pkg["html_body"],
            pkg["text_table"],
            pkg["text_body"],
            pkg["csv_text"],
            pkg["gmail_compose_url"],
            pkg["mailto_url"],
        ):
            for student in SYNTHETIC_STUDENTS:
                self.assertNotIn(student, surface)

        # Legacy include_lms=True preserves 8-column output & Bảng 2 SPCK (with 0 PII)
        pkg_legacy = build_failed_classes_email_package(
            week=49,
            year=2026,
            failed_rows=rows,
            total_rows_count=20,
            selected_job_id=701,
            recipients=["quangda@mindx.net.vn"],
            include_lms=True,
        )
        self.assertTrue(pkg_legacy["lms_check_enabled"])
        self.assertEqual(pkg_legacy["nx_failed_count"], 3)
        self.assertEqual(pkg_legacy["spck_only_count"], 1)
        self.assertIn("NX LMS", pkg_legacy["html_table"])
        self.assertIn("group-spck-only", pkg_legacy["html_table"])
        self.assertIn("Thiếu cả hai: 1", pkg_legacy["html_body"])
        self.assertIn("Thiếu LMS: 2", pkg_legacy["html_body"])
        parsed_legacy_csv = list(csv.reader(io.StringIO(pkg_legacy["csv_text"].lstrip("\ufeff"))))
        self.assertEqual(parsed_legacy_csv[0], list(CSV_HEADERS))
        self.assertEqual(len(parsed_legacy_csv[0]), 8)
        for student in SYNTHETIC_STUDENTS:
            self.assertNotIn(student, pkg_legacy["html_body"])
            self.assertNotIn(student, pkg_legacy["csv_text"])

    async def test_send_failed_classes_report_email_zalo_only_filters_and_enforces_allowlist(
        self,
    ) -> None:
        fake_repo = AsyncMock()
        fake_repo.get_active_mutation_jobs_for_week = AsyncMock(return_value=[])
        rows = self._build_mixed_rows()

        # Only LMS/SPCK rows -> NO_FAILED_CLASSES when include_lms=False
        lms_spck_only = [rows[2], rows[3]]
        with self.assertRaises(ReportEmailError) as ctx_empty:
            await send_failed_classes_report_email(
                settings=None,
                week=49,
                year=2026,
                all_rows=rows,
                failed_rows=lms_spck_only,
                report_repo=fake_repo,
                include_lms=False,
            )
        self.assertEqual(ctx_empty.exception.code, "NO_FAILED_CLASSES")
        self.assertEqual(ctx_empty.exception.status_code, 409)

        # Unauthorized recipient still blocked by MANAGER_EMAIL_ALLOWLIST
        with self.assertRaises(ReportEmailError) as ctx_unauth:
            await send_failed_classes_report_email(
                settings=None,
                week=49,
                year=2026,
                all_rows=rows,
                failed_rows=rows,
                requested_recipients=["intruder@example.com"],
                report_repo=fake_repo,
                include_lms=False,
            )
        self.assertEqual(ctx_unauth.exception.code, "UNAUTHORIZED_EMAIL_RECIPIENT")
        self.assertEqual(ctx_unauth.exception.status_code, 422)

        # Preview delivery in Zalo-only mode produces 7-column CSV, 0 SPCK, 0 PII
        with patch.dict(os.environ, {"ZALO_QUALITY_ISOLATED": "1"}):
            resp = await send_failed_classes_report_email(
                settings=None,
                week=49,
                year=2026,
                all_rows=rows,
                failed_rows=rows,
                requested_recipients=["quangda@mindx.net.vn"],
                report_repo=fake_repo,
                include_lms=False,
            )
        self.assertTrue(resp["ok"])
        self.assertFalse(resp["lms_check_enabled"])
        self.assertEqual(resp["failed_count"], 2)
        self.assertEqual(resp["nx_failed_count"], 2)
        self.assertEqual(resp["spck_only_count"], 0)
        self.assertIn("bảng 7 cột", resp["message"])
        self.assertNotIn("NX LMS", resp["html_table"])
        for student in SYNTHETIC_STUDENTS:
            self.assertNotIn(student, resp["html_body"])
            self.assertNotIn(student, resp["csv_text"])

    def test_prepare_email_row_fields_zalo_only_sanitizes_cached_issue_description(self) -> None:
        row = {
            "class_code": "VT-C4K-CACHE01",
            "teacher": "Giảng viên C",
            "lesson": "5",
            "class_date": "05/12/2026",
            "zalo_status": "❌ Chưa nhận xét",
            "evidence_state": NOT_FOUND_VERIFIED,
            "issue_description": f"{TEACHING_AI_QC_INLINE} | [LMS] Chưa NX (4/4); [Zalo] Sai ngày (05/12)",
        }
        fields = _prepare_email_row_fields(1, row, include_lms=False)
        self.assertEqual(fields["issue_description"], "[Zalo] Sai ngày (05/12)")
        self.assertEqual(fields["is_lms_failed"], "")
        self.assertEqual(fields["nx_group"], "zalo_only")
        for student in SYNTHETIC_STUDENTS:
            self.assertNotIn(student, fields["issue_description"])

    def test_cached_issue_description_stripped_empty_falls_back_to_zalo_content_issues(
        self,
    ) -> None:
        row = {
            "class_code": "VT-C4K-FALLBACK01",
            "teacher": "Giảng viên F",
            "lesson": "5",
            "class_date": "05/12/2026",
            "zalo_status": "❌ Chưa nhận xét",
            "evidence_state": NOT_FOUND_VERIFIED,
            "issue_description": f"{TEACHING_AI_QC_MULTILINE} | [LMS] Chưa NX (4/4)",
            "zalo_content_issues": [
                {
                    "code": "ZALO_REPORT_WRONG_DATE",
                    "severity": "NOTE",
                    "text": "[Zalo] Sai ngày (05/12)",
                }
            ],
        }
        fields = _prepare_email_row_fields(1, row, include_lms=False)
        self.assertEqual(fields["issue_description"], "[Zalo] Sai ngày (05/12)")
        csv_text = build_weekly_summary_csv([row], include_lms=False)
        parsed_csv = list(csv.reader(io.StringIO(csv_text.lstrip("\ufeff"))))
        self.assertEqual(parsed_csv[1][5], "[Zalo] Sai ngày (05/12)")
        for student in SYNTHETIC_STUDENTS:
            self.assertNotIn(student, fields["issue_description"])
            self.assertNotIn(student, csv_text)


def _make_two_week_snapshot() -> dict[str, Any]:
    discovered = [
        {"TenNhom": "MindX - VT-PTA01 (08:00-10:00)", "MaLop": "VT-PTA01", "CohortKey": "VT-PTA01|K1"},
        {"TenNhom": "MindX - VT-PTB01 (10:00-12:00)", "MaLop": "VT-PTB01", "CohortKey": "VT-PTB01|K1"},
        {"TenNhom": "MindX - VT-ROBO01 (14:00-16:00)", "MaLop": "VT-ROBO01", "CohortKey": "VT-ROBO01|K1"},
        {"TenNhom": "MindX - VT-JS01 (18:00-20:00)", "MaLop": "VT-JS01", "CohortKey": "VT-JS01|K1"},
        {"TenNhom": "MindX - VT-CS02", "MaLop": "VT-CS02", "CohortKey": "VT-CS02|K1"},
    ]
    return {
        "version": 4,
        "reliable": True,
        "discovered_groups": discovered,
        "source_group_names": [d["TenNhom"] for d in discovered],
        "expected_count": len(discovered),
        "bcnb_week_plan": {
            "latest_week": {"week": 46, "year": 2026},
            "required_week": {"week": 45, "year": 2026},
            "selected_weeks": [
                {"week": 45, "year": 2026},
                {"week": 46, "year": 2026},
            ],
            "required_data": [
                {
                    "ma_lop": "VT-PTA01",
                    "buoi_so": "12",
                    "ngay_hoc": "14/11/2026",
                    "ngay_hoc_iso": "2026-11-14",
                    "giao_vien": "GV A",
                    "khoi": "Coding",
                    "bcnb_session_id": "sess-45-pta",
                },
                {
                    "ma_lop": "VT-UNMATCHED-01",
                    "buoi_so": "5",
                    "ngay_hoc": "14/11/2026",
                    "ngay_hoc_iso": "2026-11-14",
                    "giao_vien": "GV Unmatched",
                    "khoi": "Robotics",
                    "bcnb_session_id": "sess-45-unmatched",
                },
            ],
            "latest_data": [
                {
                    "ma_lop": "VT-PTB01",
                    "buoi_so": "13",
                    "ngay_hoc": "14/11/2026",
                    "ngay_hoc_iso": "2026-11-14",
                    "giao_vien": "GV B",
                    "khoi": "Coding",
                    "bcnb_session_id": "sess-46-ptb",
                },
                {
                    "ma_lop": "VT-ROBO01",
                    "buoi_so": "12",
                    "ngay_hoc": "14/11/2026",
                    "ngay_hoc_iso": "2026-11-14",
                    "giao_vien": "GV R",
                    "khoi": "Robotics",
                    "bcnb_session_id": "sess-46-robo",
                },
                {
                    "ma_lop": "VT-JS01",
                    "buoi_so": "08",
                    "ngay_hoc": "14/11/2026",
                    "ngay_hoc_iso": "2026-11-14",
                    "giao_vien": "GV Late",
                    "khoi": "Coding",
                    "bcnb_session_id": "sess-46-js",
                },
                {
                    "ma_lop": "VT-CS02",
                    "buoi_so": "04",
                    "ngay_hoc": "14/11/2026",
                    "ngay_hoc_iso": "2026-11-14",
                    "giao_vien": "GV Night",
                    "khoi": "Coding",
                    "bcnb_session_id": "sess-46-cs",
                },
            ],
        },
        "scan_targets": [
            {
                "group_name": "MindX - VT-PTA01 (08:00-10:00)",
                "person": "GV A",
                "class_code": "VT-PTA01",
                "lesson": "12",
                "class_date": "14/11/2026",
                "class_date_iso": "2026-11-14",
                "week": 45,
                "year": 2026,
                "khoi": "Coding",
                "bcnb_session_id": "sess-45-pta",
            },
            {
                "group_name": "MindX - VT-PTB01 (10:00-12:00)",
                "person": "GV B",
                "class_code": "VT-PTB01",
                "lesson": "13",
                "class_date": "14/11/2026",
                "class_date_iso": "2026-11-14",
                "week": 46,
                "year": 2026,
                "khoi": "Coding",
                "bcnb_session_id": "sess-46-ptb",
            },
        ],
        "deferred_targets": [
            {
                "group_name": "MindX - VT-ROBO01 (14:00-16:00)",
                "person": "GV R",
                "class_code": "VT-ROBO01",
                "lesson": "12",
                "class_date": "14/11/2026",
                "class_date_iso": "2026-11-14",
                "week": 46,
                "year": 2026,
                "khoi": "Robotics",
                "bcnb_session_id": "sess-46-robo",
            },
            {
                "group_name": "MindX - VT-JS01 (18:00-20:00)",
                "person": "GV Late",
                "class_code": "VT-JS01",
                "lesson": "08",
                "class_date": "14/11/2026",
                "class_date_iso": "2026-11-14",
                "week": 46,
                "year": 2026,
                "khoi": "Coding",
                "bcnb_session_id": "sess-46-js",
            },
            {
                "group_name": "MindX - VT-CS02",
                "person": "GV Night",
                "class_code": "VT-CS02",
                "lesson": "04",
                "class_date": "14/11/2026",
                "class_date_iso": "2026-11-14",
                "week": 46,
                "year": 2026,
                "khoi": "Coding",
                "bcnb_session_id": "sess-46-cs",
            },
        ],
        "exempt_targets": [],
        "dropped_rows": {
            "missing_zalo": [
                {
                    "class_code": "VT-UNMATCHED-01",
                    "lesson": "5",
                    "class_date": "14/11/2026",
                    "class_date_iso": "2026-11-14",
                    "week": 45,
                    "year": 2026,
                    "reason": "MISSING_ZALO_GROUP",
                    "candidate_group_names": ["MindX - VT-UNMATCHED"],
                }
            ],
            "counts": {"total": 1, "missing_zalo": 1},
        },
    }


class WeeklySummaryHistoricalTodayCompatTests(unittest.IsolatedAsyncioTestCase):
    """DB-B compatibility tests for historical TODAY_REALTIME_SYNC rows in ReportRepository."""

    async def asyncSetUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.db_path = str(Path(self.tmpdir.name) / "weekly_hist_compat.sqlite3")
        init_db(self.db_path)
        self.db_ctx = database_context(self.db_path)
        self.db_ctx.__enter__()
        self.job_repo = JobRepository()
        self.group_repo = GroupRepository()
        self.report_repo = ReportRepository()

    async def asyncTearDown(self) -> None:
        self.db_ctx.__exit__(None, None, None)
        self.tmpdir.cleanup()

    async def test_weekly_summary_merges_today_sync_and_ignores_check_only(self) -> None:
        snap = await self.group_repo.apply_discovery_snapshot(_make_two_week_snapshot())
        snap_id = snap["snapshot_id"]

        # Full-week baseline ZALO_SCAN on Monday W46/2026
        mon_job_id = await self.job_repo.create_job(
            "ZALO_SCAN",
            {
                "execution_mode": "dry-run",
                "scan_plan": {
                    "snapshot_id": snap_id,
                    "required_week": {"week": 45, "year": 2026},
                    "selected_weeks": [{"week": 45, "year": 2026}, {"week": 46, "year": 2026}],
                },
            },
        )
        await self.job_repo.update_job(mon_job_id, status="RUNNING", progress=10)
        await self.job_repo.update_job(
            mon_job_id,
            status="SUCCESS",
            progress=100,
            results=json.dumps(
                {
                    "snapshot_id": snap_id,
                    "required_week": {"week": 45, "year": 2026},
                    "selected_weeks": [{"week": 45, "year": 2026}, {"week": 46, "year": 2026}],
                    "items": [
                        {
                            "group": "MindX - VT-MON01 (08:00-10:00)",
                            "person": "GV Mon",
                            "status": "✅ Đã báo cáo",
                            "evidence_state": "SUBMITTED_VERIFIED",
                            "scan_target": {
                                "week": 46,
                                "year": 2026,
                                "class_code": "VT-MON01",
                                "lesson": "3",
                                "class_date": "10/11/2026",
                                "class_date_iso": "2026-11-10",
                            },
                        }
                    ],
                },
                ensure_ascii=False,
            ),
        )

        # Mutating (non-check-only) TODAY_REALTIME_SYNC on Saturday W46/2026
        today_sync_id = await self.job_repo.create_job(
            "TODAY_REALTIME_SYNC",
            {"execution_mode": "dry-run", "check_only": False, "target_date_iso": "2026-11-14"},
        )
        await self.job_repo.update_job(today_sync_id, status="RUNNING", progress=10)
        await self.job_repo.update_job(
            today_sync_id,
            status="SUCCESS",
            progress=100,
            results=json.dumps(
                {
                    "kind": "today_realtime_sync",
                    "selective_rescan": True,
                    "check_only": False,
                    "snapshot_id": snap_id,
                    "required_week": {"week": 45, "year": 2026},
                    "selected_weeks": [{"week": 45, "year": 2026}, {"week": 46, "year": 2026}],
                    "items": [
                        {
                            "group": "MindX - VT-PTB01 (10:00-12:00)",
                            "person": "GV B",
                            "status": "✅ Đã báo cáo",
                            "evidence_state": "SUBMITTED_VERIFIED",
                            "scan_target": {
                                "week": 46,
                                "year": 2026,
                                "class_code": "VT-PTB01",
                                "lesson": "13",
                                "class_date": "14/11/2026",
                                "class_date_iso": "2026-11-14",
                            },
                        }
                    ],
                },
                ensure_ascii=False,
            ),
        )

        # Read-only check_only=True job (both active and completed) must NEVER appear or block Weekly Summary
        check_done_id = await self.job_repo.create_job(
            "TODAY_REALTIME_SYNC",
            {"execution_mode": "dry-run", "check_only": True, "target_date_iso": "2026-11-14"},
        )
        await self.job_repo.update_job(check_done_id, status="RUNNING", progress=10)
        await self.job_repo.update_job(
            check_done_id,
            status="SUCCESS",
            progress=100,
            results=json.dumps(
                {
                    "kind": "today_realtime_sync",
                    "selective_rescan": True,
                    "check_only": True,
                    "snapshot_id": snap_id,
                    "items": [
                        {
                            "group": "MindX - SHOULD-NOT-APPEAR",
                            "status": "❌ Chưa báo cáo",
                            "evidence_state": "NOT_FOUND_VERIFIED",
                            "scan_target": {
                                "week": 46,
                                "year": 2026,
                                "class_code": "VT-SHOULD-NOT-APPEAR",
                                "lesson": "1",
                                "class_date_iso": "2026-11-14",
                            },
                        }
                    ],
                },
                ensure_ascii=False,
            ),
        )
        check_active_id = await self.job_repo.create_job(
            "TODAY_REALTIME_SYNC",
            {
                "execution_mode": "dry-run",
                "check_only": True,
                "target_date_iso": "2026-11-14",
                "week": 46,
                "year": 2026,
            },
        )
        await self.job_repo.update_job(check_active_id, status="RUNNING", progress=20)

        active_blocking = await self.report_repo.get_active_mutation_jobs_for_week(
            week=46, year=2026
        )
        self.assertEqual(active_blocking, [])

        # Non-check-only active sync SHOULD appear in get_active_mutation_jobs_for_week
        sync_active_id = await self.job_repo.create_job(
            "TODAY_REALTIME_SYNC",
            {
                "execution_mode": "dry-run",
                "check_only": False,
                "target_date_iso": "2026-11-14",
                "week": 46,
                "year": 2026,
            },
        )
        await self.job_repo.update_job(sync_active_id, status="RUNNING", progress=30)
        active_with_sync = await self.report_repo.get_active_mutation_jobs_for_week(
            week=46, year=2026
        )
        self.assertEqual([j["job_id"] for j in active_with_sync], [sync_active_id])
        await self.job_repo.update_job(sync_active_id, status="CANCELLED", progress=100)

        summary = await self.report_repo.get_weekly_summary(
            week=46,
            year=2026,
            execution_mode="dry-run",
        )
        row_codes = {row["class_code"] for row in summary["rows"]}
        self.assertIn("VT-MON01", row_codes)
        self.assertIn("VT-PTB01", row_codes)
        self.assertNotIn("VT-SHOULD-NOT-APPEAR", row_codes)

    async def test_weekly_summary_preserves_compatible_baseline_across_refreshed_snapshot(
        self,
    ) -> None:
        base_rows = [
            {
                "ma_lop": f"VT-BASE0{idx}",
                "buoi_so": str(idx),
                "ngay_hoc": f"1{idx}/11/2026",
                "ngay_hoc_iso": f"2026-11-1{idx}",
                "giao_vien": f"GV {idx}",
                "khoi": "Coding",
                "bcnb_session_id": f"sess-b-{idx}",
            }
            for idx in range(1, 6)
        ]
        snap1_payload = {
            "version": 4,
            "reliable": True,
            "discovered_groups": [
                {
                    "TenNhom": f"MindX - VT-BASE0{idx} (18:00-20:00)",
                    "MaLop": f"VT-BASE0{idx}",
                    "CohortKey": f"K{idx}",
                }
                for idx in range(1, 6)
            ],
            "source_group_names": [
                f"MindX - VT-BASE0{idx} (18:00-20:00)" for idx in range(1, 6)
            ],
            "expected_count": 5,
            "bcnb_week_plan": {
                "latest_week": {"week": 46, "year": 2026},
                "required_week": {"week": 45, "year": 2026},
                "selected_weeks": [{"week": 46, "year": 2026}],
                "latest_data": base_rows,
                "required_data": [],
            },
            "scan_targets": [
                {
                    "class_code": r["ma_lop"],
                    "group_name": f"MindX - {r['ma_lop']} (18:00-20:00)",
                    "person": r["giao_vien"],
                    "week": 46,
                    "year": 2026,
                    "lesson": r["buoi_so"],
                    "class_date": r["ngay_hoc"],
                    "class_date_iso": r["ngay_hoc_iso"],
                    "bcnb_session_id": r["bcnb_session_id"],
                }
                for r in base_rows
            ],
            "deferred_targets": [],
            "exempt_targets": [],
        }
        snap1 = await self.group_repo.apply_discovery_snapshot(snap1_payload)
        snap1_id = snap1["snapshot_id"]

        mon_job_id = await self.job_repo.create_job(
            "ZALO_SCAN",
            {
                "execution_mode": "production",
                "scan_plan": {
                    "snapshot_id": snap1_id,
                    "required_week": {"week": 45, "year": 2026},
                    "selected_weeks": [{"week": 46, "year": 2026}],
                },
            },
            mutates_external=True,
        )
        await self.job_repo.update_job(mon_job_id, status="RUNNING", progress=10)
        await self.job_repo.update_job(
            mon_job_id,
            status="SUCCESS",
            progress=100,
            results=json.dumps(
                {
                    "snapshot_id": snap1_id,
                    "selected_weeks": [{"week": 46, "year": 2026}],
                    "items": [
                        {
                            "group": f"MindX - {r['ma_lop']} (18:00-20:00)",
                            "person": r["giao_vien"],
                            "status": "✅ Đã báo cáo",
                            "evidence_state": "SUBMITTED_VERIFIED",
                            "bcnb_session_id": r["bcnb_session_id"],
                            "scan_target": {
                                "week": 46,
                                "year": 2026,
                                "class_code": r["ma_lop"],
                                "lesson": r["buoi_so"],
                                "class_date": r["ngay_hoc"],
                                "class_date_iso": r["ngay_hoc_iso"],
                                "bcnb_session_id": r["bcnb_session_id"],
                            },
                        }
                        for r in base_rows
                    ],
                },
                ensure_ascii=False,
            ),
        )

        # Snapshot 2 refreshes W46 keeping BASE01..04 and removing BASE05
        snap2_payload = {
            **snap1_payload,
            "discovered_groups": snap1_payload["discovered_groups"][:4],
            "source_group_names": snap1_payload["source_group_names"][:4],
            "expected_count": 4,
            "bcnb_week_plan": {
                **snap1_payload["bcnb_week_plan"],
                "latest_data": base_rows[:4],
            },
            "scan_targets": snap1_payload["scan_targets"][:4],
        }
        snap2 = await self.group_repo.apply_discovery_snapshot(snap2_payload)
        snap2_id = snap2["snapshot_id"]

        today_id = await self.job_repo.create_job(
            "TODAY_REALTIME_SYNC",
            {"execution_mode": "production", "check_only": False, "target_date_iso": "2026-11-12"},
            mutates_external=True,
        )
        await self.job_repo.update_job(today_id, status="RUNNING", progress=10)
        await self.job_repo.update_job(
            today_id,
            status="SUCCESS",
            progress=100,
            results=json.dumps(
                {
                    "kind": "today_realtime_sync",
                    "selective_rescan": True,
                    "check_only": False,
                    "snapshot_id": snap2_id,
                    "selected_weeks": [{"week": 46, "year": 2026}],
                    "items": [
                        {
                            "group": "MindX - VT-BASE02 (18:00-20:00)",
                            "person": "GV 2",
                            "status": "🟡 Đã báo cáo trễ",
                            "evidence_state": "SUBMITTED_LATE_VERIFIED",
                            "bcnb_session_id": "sess-b-2",
                            "scan_target": {
                                "week": 46,
                                "year": 2026,
                                "class_code": "VT-BASE02",
                                "lesson": "2",
                                "class_date": "12/11/2026",
                                "class_date_iso": "2026-11-12",
                                "bcnb_session_id": "sess-b-2",
                            },
                        }
                    ],
                },
                ensure_ascii=False,
            ),
        )

        summary = await self.report_repo.get_weekly_summary(
            week=46,
            year=2026,
            execution_mode="production",
        )
        row_by_code = {row["class_code"]: row for row in summary["rows"]}
        self.assertEqual(set(row_by_code), {"VT-BASE01", "VT-BASE02", "VT-BASE03", "VT-BASE04"})
        self.assertEqual(row_by_code["VT-BASE02"]["zalo_status"], "🟡 Đã báo cáo trễ")
        self.assertIsNone(summary["snapshot_id"])

    async def test_weekly_summary_rejects_cross_snapshot_result_missing_session_id(
        self,
    ) -> None:
        snap1 = _make_two_week_snapshot()
        snap1["bcnb_week_plan"]["required_data"] = [
            {
                "ma_lop": "VT-PTA01",
                "buoi_so": "12",
                "ngay_hoc": "14/11/2026",
                "ngay_hoc_iso": "2026-11-14",
                "giao_vien": "GV A",
                "khoi": "Coding",
                "bcnb_session_id": "",
            }
        ]
        snap1["scan_targets"] = [
            {
                "group_name": "MindX - VT-PTA01 (08:00-10:00)",
                "person": "GV A",
                "class_code": "VT-PTA01",
                "lesson": "12",
                "class_date": "14/11/2026",
                "class_date_iso": "2026-11-14",
                "week": 45,
                "year": 2026,
                "khoi": "Coding",
            }
        ]
        snap1_applied = await self.group_repo.apply_discovery_snapshot(snap1)
        old_scan_id = await self.job_repo.create_job(
            "ZALO_SCAN",
            {"execution_mode": "production", "snapshot_id": snap1_applied["snapshot_id"]},
            mutates_external=True,
        )
        await self.job_repo.update_job(old_scan_id, status="RUNNING", progress=10)
        await self.job_repo.update_job(
            old_scan_id,
            status="SUCCESS",
            progress=100,
            results=json.dumps(
                {
                    "kind": "zalo_scan",
                    "snapshot_id": snap1_applied["snapshot_id"],
                    "required_week": {"week": 45, "year": 2026},
                    "latest_week": {"week": 46, "year": 2026},
                    "selected_weeks": [{"week": 45, "year": 2026}, {"week": 46, "year": 2026}],
                    "items": [
                        {
                            "group": "MindX - VT-PTA01 (08:00-10:00)",
                            "person": "GV A",
                            "status": "✅ Đã báo cáo",
                            "evidence_state": "SUBMITTED_VERIFIED",
                            "submitted_for_bcnb": True,
                            "scan_target": {
                                "week": 45,
                                "year": 2026,
                                "class_code": "VT-PTA01",
                                "lesson": "12",
                                "class_date_iso": "2026-11-14",
                            },
                        }
                    ],
                },
                ensure_ascii=False,
            ),
        )

        # Snap 2 introduces single unique row for VT-PTA01 with NEW-SESSION, plus VT-OTHER01
        snap2 = _make_two_week_snapshot()
        snap2["bcnb_week_plan"]["required_data"] = [
            {
                "ma_lop": "VT-PTA01",
                "buoi_so": "12",
                "ngay_hoc": "14/11/2026",
                "ngay_hoc_iso": "2026-11-14",
                "giao_vien": "GV A",
                "khoi": "Coding",
                "bcnb_session_id": "NEW-SESSION",
                "nx_zalo_checked": False,
            },
            {
                "ma_lop": "VT-OTHER01",
                "buoi_so": "12",
                "ngay_hoc": "14/11/2026",
                "ngay_hoc_iso": "2026-11-14",
                "giao_vien": "GV O",
                "khoi": "Coding",
                "bcnb_session_id": "S-OTHER",
            },
        ]
        snap2["scan_targets"] = [
            {
                "group_name": "MindX - VT-PTA01 (08:00-10:00)",
                "person": "GV A",
                "class_code": "VT-PTA01",
                "lesson": "12",
                "class_date": "14/11/2026",
                "class_date_iso": "2026-11-14",
                "week": 45,
                "year": 2026,
                "khoi": "Coding",
                "bcnb_session_id": "NEW-SESSION",
            }
        ]
        snap2_applied = await self.group_repo.apply_discovery_snapshot(snap2)

        sync_id = await self.job_repo.create_job(
            "TODAY_REALTIME_SYNC",
            {"execution_mode": "production", "check_only": False, "target_date_iso": "2026-11-14"},
            mutates_external=True,
        )
        await self.job_repo.update_job(sync_id, status="RUNNING", progress=10)
        await self.job_repo.update_job(
            sync_id,
            status="SUCCESS",
            progress=100,
            results=json.dumps(
                {
                    "kind": "today_realtime_sync",
                    "selective_rescan": True,
                    "check_only": False,
                    "snapshot_id": snap2_applied["snapshot_id"],
                    "required_week": {"week": 45, "year": 2026},
                    "latest_week": {"week": 46, "year": 2026},
                    "selected_weeks": [{"week": 45, "year": 2026}, {"week": 46, "year": 2026}],
                    "items": [
                        {
                            "group": "MindX - VT-OTHER01",
                            "person": "GV O",
                            "status": "✅ Đã báo cáo",
                            "evidence_state": "SUBMITTED_VERIFIED",
                            "bcnb_session_id": "S-OTHER",
                            "scan_target": {
                                "week": 45,
                                "year": 2026,
                                "class_code": "VT-OTHER01",
                                "lesson": "12",
                                "class_date_iso": "2026-11-14",
                                "bcnb_session_id": "S-OTHER",
                            },
                        }
                    ],
                },
                ensure_ascii=False,
            ),
        )

        summary = await self.report_repo.get_weekly_summary(week=45, year=2026)
        by_code = {r["class_code"]: r for r in summary["rows"]}
        self.assertEqual(by_code["VT-PTA01"]["bcnb_session_id"], "NEW-SESSION")
        self.assertNotEqual(by_code["VT-PTA01"].get("zalo_category"), "DONE")
        self.assertNotIn("✅", str(by_code["VT-PTA01"].get("zalo_status") or ""))

    async def test_historical_live_only_week_summary_csv_explicit_job_id_and_check_only_rejection(
        self,
    ) -> None:
        w47_rows = [
            {
                "ma_lop": "VT-HIST-ZMISS",
                "buoi_so": "5",
                "ngay_hoc": "18/11/2026",
                "ngay_hoc_iso": "2026-11-18",
                "giao_vien": "GV ZMiss",
                "khoi": "Coding",
                "bcnb_session_id": "sess-47-zmiss",
                "nx_zalo_checked": False,
                "nx_lms_checked": True,
                "qc_issue_note": f"{TEACHING_AI_QC_MULTILINE} | [Zalo] Sai ngày (18/11)",
            },
            {
                "ma_lop": "VT-HIST-LMSONLY",
                "buoi_so": "6",
                "ngay_hoc": "19/11/2026",
                "ngay_hoc_iso": "2026-11-19",
                "giao_vien": "GV LmsOnly",
                "khoi": "Coding",
                "bcnb_session_id": "sess-47-lmsonly",
                "nx_zalo_checked": True,
                "nx_lms_checked": False,
                "qc_issue_note": f"GV xin đổi lịch | {TEACHING_AI_QC_INLINE}",
            },
            {
                "ma_lop": "VT-HIST-OK",
                "buoi_so": "7",
                "ngay_hoc": "20/11/2026",
                "ngay_hoc_iso": "2026-11-20",
                "giao_vien": "GV Ok",
                "khoi": "Coding",
                "bcnb_session_id": "sess-47-ok",
                "nx_zalo_checked": True,
                "nx_lms_checked": True,
                "qc_issue_note": "",
            },
        ]
        snap_payload = {
            "version": 4,
            "reliable": True,
            "discovered_groups": [
                {
                    "TenNhom": f"MindX - {r['ma_lop']} (18:00-20:00)",
                    "MaLop": r["ma_lop"],
                    "CohortKey": f"{r['ma_lop']}|K1",
                }
                for r in w47_rows
            ],
            "source_group_names": [
                f"MindX - {r['ma_lop']} (18:00-20:00)" for r in w47_rows
            ],
            "expected_count": len(w47_rows),
            "bcnb_week_plan": {
                "latest_week": {"week": 47, "year": 2026},
                "required_week": {"week": 46, "year": 2026},
                "selected_weeks": [{"week": 46, "year": 2026}, {"week": 47, "year": 2026}],
                "required_data": [],
                "latest_data": w47_rows,
            },
            "scan_targets": [
                {
                    "class_code": r["ma_lop"],
                    "group_name": f"MindX - {r['ma_lop']} (18:00-20:00)",
                    "person": r["giao_vien"],
                    "week": 47,
                    "year": 2026,
                    "lesson": r["buoi_so"],
                    "class_date": r["ngay_hoc"],
                    "class_date_iso": r["ngay_hoc_iso"],
                    "bcnb_session_id": r["bcnb_session_id"],
                    "nx_zalo_checked": r["nx_zalo_checked"],
                    "nx_lms_checked": r["nx_lms_checked"],
                    "qc_issue_note": r["qc_issue_note"],
                }
                for r in w47_rows
            ],
            "deferred_targets": [],
            "exempt_targets": [],
        }
        snap = await self.group_repo.apply_discovery_snapshot(snap_payload)
        snap_id = snap["snapshot_id"]

        # Historical week W47 has ONLY TODAY_REALTIME_SYNC (no ZALO_SCAN job at all)
        live_job_id = await self.job_repo.create_job(
            "TODAY_REALTIME_SYNC",
            {
                "execution_mode": "production",
                "check_only": False,
                "target_date_iso": "2026-11-20",
            },
            mutates_external=True,
        )
        await self.job_repo.update_job(live_job_id, status="RUNNING", progress=10)
        await self.job_repo.update_job(
            live_job_id,
            status="SUCCESS",
            progress=100,
            results=json.dumps(
                {
                    "kind": "today_realtime_sync",
                    "selective_rescan": True,
                    "check_only": False,
                    "snapshot_id": snap_id,
                    "required_week": {"week": 46, "year": 2026},
                    "latest_week": {"week": 47, "year": 2026},
                    "selected_weeks": [{"week": 46, "year": 2026}, {"week": 47, "year": 2026}],
                    "items": [
                        {
                            "group": "MindX - VT-HIST-ZMISS (18:00-20:00)",
                            "person": "GV ZMiss",
                            "status": NOT_FOUND_STATUS,
                            "evidence_state": NOT_FOUND_VERIFIED,
                            "nx_zalo_checked": False,
                            "nx_lms_checked": True,
                            "qc_issue_note": f"{TEACHING_AI_QC_MULTILINE} | [Zalo] Sai ngày (18/11)",
                            "bcnb_session_id": "sess-47-zmiss",
                            "scan_target": {
                                "week": 47,
                                "year": 2026,
                                "class_code": "VT-HIST-ZMISS",
                                "lesson": "5",
                                "class_date": "18/11/2026",
                                "class_date_iso": "2026-11-18",
                                "bcnb_session_id": "sess-47-zmiss",
                            },
                        },
                        {
                            "group": "MindX - VT-HIST-LMSONLY (18:00-20:00)",
                            "person": "GV LmsOnly",
                            "status": SUBMITTED_STATUS,
                            "evidence_state": SUBMITTED_VERIFIED,
                            "nx_zalo_checked": True,
                            "nx_lms_checked": False,
                            "lms_attendance": {"status": "MISSING_ATTENDANCE", "attended_count": 0},
                            "lms_comments": {"status": "MISSING_ATTENDANCE", "submitted_count": 0},
                            "lms_quality_issues": [
                                {"code": "LMS_QUALITY_FAIL", "severity": "FAIL", "text": "[LMS] Chưa điểm danh"}
                            ],
                            "qc_issue_note": f"GV xin đổi lịch | {TEACHING_AI_QC_INLINE}",
                            "bcnb_session_id": "sess-47-lmsonly",
                            "scan_target": {
                                "week": 47,
                                "year": 2026,
                                "class_code": "VT-HIST-LMSONLY",
                                "lesson": "6",
                                "class_date": "19/11/2026",
                                "class_date_iso": "2026-11-19",
                                "bcnb_session_id": "sess-47-lmsonly",
                            },
                        },
                        {
                            "group": "MindX - VT-HIST-OK (18:00-20:00)",
                            "person": "GV Ok",
                            "status": SUBMITTED_STATUS,
                            "evidence_state": SUBMITTED_VERIFIED,
                            "nx_zalo_checked": True,
                            "nx_lms_checked": True,
                            "bcnb_session_id": "sess-47-ok",
                            "scan_target": {
                                "week": 47,
                                "year": 2026,
                                "class_code": "VT-HIST-OK",
                                "lesson": "7",
                                "class_date": "20/11/2026",
                                "class_date_iso": "2026-11-20",
                                "bcnb_session_id": "sess-47-ok",
                            },
                        },
                    ],
                },
                ensure_ascii=False,
            ),
        )

        # Historical check_only=True Live job in the same week
        check_only_job_id = await self.job_repo.create_job(
            "TODAY_REALTIME_SYNC",
            {
                "execution_mode": "production",
                "check_only": True,
                "target_date_iso": "2026-11-20",
            },
            mutates_external=False,
        )
        await self.job_repo.update_job(check_only_job_id, status="RUNNING", progress=10)
        await self.job_repo.update_job(
            check_only_job_id,
            status="SUCCESS",
            progress=100,
            results=json.dumps(
                {
                    "kind": "today_realtime_sync",
                    "check_only": True,
                    "snapshot_id": snap_id,
                    "selected_weeks": [{"week": 47, "year": 2026}],
                    "items": [],
                },
                ensure_ascii=False,
            ),
        )

        # (a) Live-only historical week lookup -> summary + 7-col CSV + failed row filter
        summary = await self.report_repo.get_weekly_summary(
            week=47,
            year=2026,
            execution_mode="production",
            include_lms=False,
        )
        self.assertEqual(summary["selected_job_id"], live_job_id)
        self.assertFalse(summary["lms_check_enabled"])
        self.assertEqual(
            {row["class_code"] for row in summary["rows"]},
            {"VT-HIST-ZMISS", "VT-HIST-LMSONLY", "VT-HIST-OK"},
        )
        failed_zalo = filter_failed_weekly_summary_rows(summary["rows"], include_lms=False)
        self.assertEqual([row["class_code"] for row in failed_zalo], ["VT-HIST-ZMISS"])

        csv_text = build_weekly_summary_csv(summary["rows"], include_lms=False)
        parsed_csv = list(csv.reader(io.StringIO(csv_text.lstrip("\ufeff"))))
        self.assertEqual(parsed_csv[0], list(CSV_HEADERS_ZALO_ONLY))
        self.assertEqual(len(parsed_csv[0]), 7)
        self.assertEqual(len(parsed_csv), 4)  # header + 3 rows
        for row_vals in parsed_csv[1:]:
            self.assertEqual(len(row_vals), 7)
        for student in SYNTHETIC_STUDENTS:
            self.assertNotIn(student, csv_text)
            self.assertNotIn(student, json.dumps(summary, ensure_ascii=False))

        # (b) Direct explicit job_id lookup for historical Live job matches week lookup
        by_job = await self.report_repo.get_weekly_summary(
            week=47,
            year=2026,
            job_id=live_job_id,
            execution_mode="production",
            include_lms=False,
        )
        self.assertEqual(by_job["selected_job_id"], live_job_id)
        self.assertEqual(
            [r["class_code"] for r in by_job["rows"]],
            [r["class_code"] for r in summary["rows"]],
        )
        failed_by_job = filter_failed_weekly_summary_rows(by_job["rows"], include_lms=False)
        self.assertEqual([row["class_code"] for row in failed_by_job], ["VT-HIST-ZMISS"])

        # (c) Explicit check_only Live job_id is rejected fail-closed with 409 INVALID_SCAN_JOB
        with self.assertRaises(WeeklySummaryError) as err_check_only:
            await self.report_repo.get_weekly_summary(
                week=47,
                year=2026,
                job_id=check_only_job_id,
                execution_mode="production",
                include_lms=False,
            )
        self.assertEqual(err_check_only.exception.status_code, 409)
        self.assertEqual(err_check_only.exception.code, "INVALID_SCAN_JOB")


if __name__ == "__main__":
    unittest.main()
