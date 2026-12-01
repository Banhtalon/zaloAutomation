"""Display-only regression cases for repeated Teaching and bot issue messages."""

import copy
import csv
from html.parser import HTMLParser
import io
import unittest

from repositories.report_repository import (
    _resolve_row_issue_description,
    _split_display_issues,
    build_weekly_summary_csv,
)
from services.bcnb_safety import split_checker_issue_note
from services.report_email_service import (
    _prepare_email_row_fields,
    build_failed_classes_email_package,
)


COMMENT = "[LMS] Nhận xét cần xem lại (4/4 nhận xét - chưa rõ điểm cần cải thiện: 4/4)"
MISSING = "[LMS] Chưa nộp SPCK (4/4 HS)"
PRODUCT_NOTES = [
    "[LMS] Chưa ghi nội dung bài học",
    "[LMS] Nhận xét cần xem lại (3/4 nhận xét - chưa rõ điểm cần cải thiện: 3/4, chưa rõ lời khuyên/giải pháp: 3/4)",
    "[LMS] SPCK thiếu ảnh thumbnail/ảnh chụp (1/4 HS)",
    "[LMS] SPCK thiếu file đính kèm (4/4 HS)",
    "[LMS] Nhận xét SPCK sơ sài (4/4 HS)",
]


def report_row(code, issues):
    structured = [
        {"text": issue, "code": "LMS_QUALITY_FAIL", "severity": "NOTE"} for issue in issues
    ]
    return {
        "class_code": code,
        "teacher": "Giảng viên mẫu",
        "lesson": "12",
        "class_date": "08/11/2026",
        "zalo_status": "✅ Đã nộp – Có minh chứng",
        "lms_status": "✅ Đã nhận xét",
        "qc_issue_note": "; ".join(issues),
        "quality_issues": structured,
        "lms_quality_issues": structured,
    }


class IssueListParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.styles = []
        self.items = []
        self.active_item = None

    def handle_starttag(self, tag, attrs):
        if tag == "li":
            self.active_item = []
            self.styles.append(dict(attrs).get("style", ""))

    def handle_data(self, data):
        if self.active_item is not None:
            self.active_item.append(data)

    def handle_endtag(self, tag):
        if tag == "li" and self.active_item is not None:
            self.items.append("".join(self.active_item))
            self.active_item = None


class ReportIssueDisplayTests(unittest.TestCase):
    def test_tagged_manual_follow_up_survives_legacy_auto_filter(self):
        manual = "QC đã trao đổi | [LMS] Nhận xét HS copy-paste trùng lặp (3/3 HS); cần theo dõi buổi sau"
        row = report_row("SYNTH-CSA03", [MISSING])
        row["qc_issue_note"] = manual
        row["lms_quality_issues"].append("[LMS] Nhận xét HS copy-paste trùng lặp (3/3 HS)")
        original = copy.deepcopy(row)
        description = _resolve_row_issue_description(row, st={})
        self.assertIn("QC đã trao đổi", description)
        self.assertIn(
            "[LMS] Nhận xét HS copy-paste trùng lặp (3/3 HS); cần theo dõi buổi sau", description
        )
        self.assertEqual(description.count("copy-paste trùng lặp"), 1)
        self.assertEqual(row, original)
        self.assertIn(
            "cần theo dõi buổi sau", _prepare_email_row_fields(1, row)["issue_description"]
        )
        self.assertIn("cần theo dõi buổi sau", build_weekly_summary_csv([row]))

    def test_grouped_teaching_note_and_structured_issues_appear_once(self):
        for issues in ([COMMENT, MISSING], PRODUCT_NOTES):
            row = report_row("SYNTH-CSA03", issues)
            before = copy.deepcopy(row)
            description = _resolve_row_issue_description(row, st={})
            self.assertEqual(_split_display_issues(description), issues)
            self.assertEqual(row, before)
            self.assertEqual(_resolve_row_issue_description({}, st=row), description)
            self.assertEqual(_resolve_row_issue_description({}, st={}, fb=row), description)

    def test_cached_repeated_description_is_cleaned_for_email_and_csv(self):
        row = report_row("SYNTH-CSA03", [COMMENT, MISSING])
        row["issue_description"] = "; ".join([COMMENT, MISSING, COMMENT, MISSING])
        fields = _prepare_email_row_fields(1, row)
        self.assertEqual(fields["issue_description"], "; ".join([COMMENT, MISSING]))
        csv_rows = list(csv.reader(io.StringIO(build_weekly_summary_csv([row]))))
        self.assertEqual(len(csv_rows[0]), 8)
        self.assertEqual(csv_rows[1][6], "; ".join([COMMENT, MISSING]))

    def test_reason_semicolons_and_manual_notes_keep_their_text(self):
        reason = "[LMS] Nhận xét cần xem lại (2/4 nhận xét; chưa rõ điểm mạnh: 1/4; chưa rõ lời khuyên: 2/4)"
        manual = "QC đã trao đổi; cần kiểm tra thêm & đối chiếu <bản gốc>"
        row = report_row("SYNTH-CSA03", [reason, MISSING])
        row["qc_issue_note"] = manual + " | " + row["qc_issue_note"]
        description = _resolve_row_issue_description(row, st={})
        self.assertEqual(_split_display_issues(description), [manual, reason, MISSING])
        self.assertEqual(split_checker_issue_note(row["qc_issue_note"]), (row["qc_issue_note"], []))

    def test_distinct_student_counts_and_reasons_are_not_merged(self):
        issues = [
            MISSING,
            MISSING.replace("4/4", "3/4"),
            COMMENT,
            COMMENT.replace("cải thiện", "lời khuyên"),
        ]
        row = report_row("SYNTH-CSA03", issues)
        self.assertEqual(_split_display_issues(_resolve_row_issue_description(row, st={})), issues)

    def test_email_has_one_bullet_per_issue_and_selective_warning_or_red_emphasis(self):
        rows = [
            report_row("SYNTH-CSA03", [COMMENT, MISSING]),
            report_row("SYNTH-ROB-ARMI12", PRODUCT_NOTES),
        ]
        package = build_failed_classes_email_package(
            week=45,
            year=2026,
            failed_rows=rows,
            total_rows_count=2,
            selected_job_id=None,
            recipients=["owner@example.com"],
        )
        parsed = IssueListParser()
        parsed.feed(package["html_table"])
        self.assertEqual(parsed.items, [COMMENT, MISSING, *PRODUCT_NOTES])
        red_items = [item for item, style in zip(parsed.items, parsed.styles) if "#dc2626" in style]
        warn_items = [item for item, style in zip(parsed.items, parsed.styles) if "#b45309" in style]
        self.assertEqual(red_items, [])
        self.assertEqual(warn_items, [MISSING])
        self.assertNotIn("background:#fef2f2", package["html_table"])

    def test_zalo_missing_is_red_error_while_spck_missing_and_comment_missing_are_warnings_in_email(
        self,
    ):
        spck_missing_row = {
            "class_code": "SYNTH-CSA03",
            "teacher": "Giảng viên A",
            "lesson": "12",
            "class_date": "08/11/2026",
            "zalo_status": "✅ Đã nộp – Có minh chứng",
            "lms_status": "✅ Đã nhận xét 4/4 HS đi học",
            "lms_quality_issues": [
                {
                    "code": "LMS_SPCK_MISSING",
                    "severity": "FAIL",
                    "text": "[LMS] Chưa nộp SPCK (4/4 HS)",
                }
            ],
        }
        spck_comment_missing_row = {
            "class_code": "SYNTH-GB42-HB",
            "teacher": "Giảng viên B",
            "lesson": "13",
            "class_date": "04/11/2026",
            "zalo_status": "✅ Đã nộp – Có minh chứng",
            "lms_status": "✅ Đã nhận xét 4/4 HS đi học",
            "lms_quality_issues": [
                {
                    "code": "LMS_SUMMARY_NOTE",
                    "severity": "NOTE",
                    "text": "[LMS] Chưa ghi nội dung bài học",
                },
                {
                    "code": "LMS_SPCK_COMMENT_MISSING",
                    "severity": "FAIL",
                    "text": "[LMS] SPCK chưa có nhận xét (4/4 HS)",
                },
            ],
        }
        zalo_missing_and_spck_row = {
            "class_code": "SYNTH-ROB-ARMI12",
            "teacher": "Giảng viên C",
            "lesson": "13",
            "class_date": "06/11/2026",
            "zalo_status": "❌ Chưa tìm thấy trong khoảng đã kiểm chứng – Có minh chứng",
            "evidence_state": "NOT_FOUND_VERIFIED",
            "scan_status": "VERIFIED",
            "write_status": "FAILED_BEFORE_WRITE",
            "bcnb_update_state": "FAILED_BEFORE_WRITE",
            "error_code": "EVIDENCE_NOT_READY",
            "category": "REVIEW",
            "lms_status": "✅ Đã nhận xét 4/4 HS đi học",
            "evaluation_status": "⚠️ Đã hoàn tất nhận xét LMS, Zalo cần kiểm tra",
            "lms_quality_issues": [
                {
                    "code": "LMS_SUMMARY_NOTE",
                    "severity": "NOTE",
                    "text": "[LMS] Chưa ghi nội dung bài học",
                },
                {
                    "code": "LMS_SPCK_COMMENT_MISSING",
                    "severity": "FAIL",
                    "text": "[LMS] SPCK chưa có nhận xét (4/4 HS)",
                },
                "[Zalo] Chưa gửi báo cáo nhận xét trên nhóm Zalo",
            ],
        }
        f1 = _prepare_email_row_fields(1, spck_missing_row)
        f2 = _prepare_email_row_fields(2, spck_comment_missing_row)
        f3 = _prepare_email_row_fields(3, zalo_missing_and_spck_row)
        self.assertEqual(f1["evaluation_status"], "⚠️ Chưa nộp SPCK trên LMS")
        self.assertEqual(f2["evaluation_status"], "⚠️ SPCK chưa có nhận xét trên LMS")
        self.assertEqual(f3["zalo_status"], "❌ Chưa nhận xét")
        self.assertEqual(f3["evaluation_status"], "❌ Đã hoàn tất nhận xét LMS, chưa nhận xét Zalo")
        self.assertEqual(f3["is_zalo_missing"], "1")
        zalo_missing_csv = build_weekly_summary_csv([zalo_missing_and_spck_row])
        self.assertIn("❌ Chưa nhận xét", zalo_missing_csv)
        self.assertNotIn("Tình trạng đánh giá", zalo_missing_csv)
        l14_stale_review = {
            **zalo_missing_and_spck_row,
            "lesson": "14",
            "lms_quality_issues": [],
        }
        self.assertEqual(
            _prepare_email_row_fields(4, l14_stale_review)["evaluation_status"],
            "✅ Đã hoàn thành nhận xét",
        )
        l14_csv = build_weekly_summary_csv([l14_stale_review])
        self.assertIn("✅ Miễn báo cáo (Buổi 14)", l14_csv)
        self.assertNotIn("Tình trạng đánh giá", l14_csv)
        manual_stale_review = {
            **zalo_missing_and_spck_row,
            "manual_approved": True,
            "zalo_status": "✅ Đã duyệt tay & Tích BCNB",
            "lms_quality_issues": [],
        }
        self.assertEqual(
            _prepare_email_row_fields(5, manual_stale_review)["evaluation_status"],
            "✅ Đã hoàn thành nhận xét",
        )
        manual_csv = build_weekly_summary_csv([manual_stale_review])
        self.assertIn("✅ Đã duyệt tay & Tích BCNB", manual_csv)
        self.assertNotIn("Tình trạng đánh giá", manual_csv)

        package = build_failed_classes_email_package(
            week=45,
            year=2026,
            failed_rows=[spck_missing_row, spck_comment_missing_row, zalo_missing_and_spck_row],
            total_rows_count=46,
            selected_job_id=501,
            recipients=["quangda@mindx.net.vn"],
        )
        html_tbl = package["html_table"]
        self.assertNotIn("Tình trạng đánh giá", html_tbl)
        self.assertEqual(package["nx_failed_count"], 1)
        self.assertEqual(package["spck_only_count"], 2)
        self.assertIn("Lưu ý lớp chưa hoàn tất SPCK trên LMS", html_tbl)
        self.assertIn(
            'color:#dc2626;font-weight:700;"><span style="color:#dc2626;font-weight:700;">❌ Chưa nhận xét</span></td>',
            html_tbl,
        )
        parsed = IssueListParser()
        parsed.feed(html_tbl)
        red_items = [item for item, style in zip(parsed.items, parsed.styles) if "#dc2626" in style]
        warn_items = [item for item, style in zip(parsed.items, parsed.styles) if "#b45309" in style]
        self.assertEqual(red_items, ["[Zalo] Chưa gửi báo cáo nhận xét trên nhóm Zalo"])
        self.assertEqual(
            warn_items,
            [
                "[LMS] SPCK chưa có nhận xét (4/4 HS)",
                "[LMS] Chưa nộp SPCK (4/4 HS)",
                "[LMS] SPCK chưa có nhận xét (4/4 HS)",
            ],
        )

    def test_html_escapes_user_text_and_handles_empty_issues(self):
        row = report_row("SYNTH-CSA03", [])
        row["issue_description"] = '<script>alert("QC")</script> & ghi chú'
        package = build_failed_classes_email_package(
            week=45,
            year=2026,
            failed_rows=[row, report_row("SYNTH-GA38", [])],
            total_rows_count=2,
            selected_job_id=None,
            recipients=["owner@example.com"],
        )
        self.assertNotIn("<script>", package["html_table"])
        self.assertIn("&lt;script&gt;", package["html_table"])
        self.assertIn("&amp; ghi chú", package["html_table"])
        parsed = IssueListParser()
        parsed.feed(package["html_table"])
        self.assertEqual(parsed.items, [row["issue_description"]])

    def test_muc_a_spck_lms_zalo_email_coloring_and_non_collision(self):
        muc_a_spck_missing = {
            "class_code": "SYNTH-CSI02",
            "teacher": "Giảng viên D",
            "lesson": "12",
            "class_date": "08/11/2026",
            "zalo_status": "✅ Đã nộp – Có minh chứng",
            "lms_status": "✅ Đã nhận xét 4/4 HS đi học",
            "lms_quality_issues": ["[SPCK] Chưa nộp (0/4)"],
        }
        muc_a_both_chua_nx = {
            "class_code": "SYNTH-JSB15",
            "teacher": "Giảng viên E",
            "lesson": "13",
            "class_date": "09/11/2026",
            "zalo_status": "✅ Đã nộp – Có minh chứng",
            "lms_status": "❌ Chưa nhận xét đủ HS",
            "qc_issue_note": "[LMS] Chưa NX (1/4); [SPCK] Chưa NX (1/4); [SPCK] Bổ sung tên SP, ảnh",
            "lms_quality_issues": [
                {"code": "LMS_QUALITY_FAIL", "severity": "FAIL", "text": "[LMS] Chưa NX (1/4)"},
                {
                    "code": "LMS_SPCK_COMMENT_MISSING",
                    "severity": "FAIL",
                    "text": "[SPCK] Chưa NX (1/4)",
                },
                {
                    "code": "LMS_SPCK_NOTE",
                    "severity": "NOTE",
                    "text": "[SPCK] Bổ sung tên SP, ảnh",
                },
            ],
        }
        muc_a_zalo_missing = {
            "class_code": "SYNTH-GA38",
            "teacher": "Giảng viên F",
            "lesson": "12",
            "class_date": "10/11/2026",
            "zalo_status": "❌ Chưa tìm thấy trong khoảng đã kiểm chứng – Có minh chứng",
            "evidence_state": "NOT_FOUND_VERIFIED",
            "scan_status": "VERIFIED",
            "write_status": "FAILED_BEFORE_WRITE",
            "bcnb_update_state": "FAILED_BEFORE_WRITE",
            "error_code": "EVIDENCE_NOT_READY",
            "category": "REVIEW",
            "lms_status": "✅ Đã nhận xét 4/4 HS đi học",
            "lms_quality_issues": [
                {"code": "LMS_SUMMARY_NOTE", "severity": "NOTE", "text": "[LMS] Điền tóm tắt bài"},
                "[Zalo] Chưa gửi báo cáo nhận xét trên nhóm Zalo",
            ],
        }

        f_spck = _prepare_email_row_fields(1, muc_a_spck_missing)
        self.assertEqual(f_spck["evaluation_status"], "⚠️ Chưa nộp SPCK trên LMS")

        # Both [LMS] Chưa NX (1/4) and [SPCK] Chưa NX (1/4) survive deduplication without colliding!
        desc_both = _resolve_row_issue_description(muc_a_both_chua_nx, st={})
        self.assertEqual(
            _split_display_issues(desc_both),
            ["[LMS] Chưa NX (1/4)", "[SPCK] Chưa NX (1/4)", "[SPCK] Bổ sung tên SP, ảnh"],
        )

        pkg = build_failed_classes_email_package(
            week=46,
            year=2026,
            failed_rows=[muc_a_spck_missing, muc_a_both_chua_nx, muc_a_zalo_missing],
            total_rows_count=10,
            selected_job_id=601,
            recipients=["owner@example.com"],
        )
        parsed = IssueListParser()
        parsed.feed(pkg["html_table"])
        red_items = [item for item, style in zip(parsed.items, parsed.styles) if "#dc2626" in style]
        warn_items = [item for item, style in zip(parsed.items, parsed.styles) if "#b45309" in style]
        self.assertEqual(
            red_items,
            ["[Zalo] Chưa gửi báo cáo nhận xét trên nhóm Zalo", "[LMS] Chưa NX (1/4)"],
        )
        self.assertEqual(
            warn_items,
            ["[SPCK] Chưa NX (1/4)", "[SPCK] Chưa nộp (0/4)"],
        )
        self.assertIn("[LMS] Chưa NX (1/4)", parsed.items)
        self.assertIn("[SPCK] Bổ sung tên SP, ảnh", parsed.items)
        self.assertIn("[LMS] Chưa có nội dung bài", parsed.items)

    def test_legacy_and_muc_a_dedup_and_missing_attendance_email_csv_display(self):
        from services.report_email_service import _short_url_issue

        self.assertEqual(_short_url_issue("[LMS] Chưa điểm danh"), "Chưa ĐD LMS")

        # 1. Legacy + Mức A summary & manual-check deduplicate cleanly, preferring Mức A regardless of order
        row_rob_dup = {
            "class_code": "VT-KIND-ROB4B04",
            "teacher": "Giảng viên R",
            "lesson": "12",
            "class_date": "15/11/2026",
            "zalo_status": "✅ Đã nộp – Có minh chứng",
            "lms_status": "⏳ Chờ xác minh điểm danh/nhận xét LMS",
            "qc_issue_note": (
                "QC nhắc riêng | [LMS] Chưa ghi nội dung bài học; "
                "[LMS] Không tải được đầy đủ dữ liệu buổi học từ LMS, cần kiểm tra thủ công; "
                "[Zalo] Báo cáo không ghi ngày/buổi"
            ),
            "lms_quality_issues": [
                {"code": "LMS_SUMMARY_NOTE", "severity": "NOTE", "text": "[LMS] Điền tóm tắt bài"},
                {"code": "LMS_MANUAL_CHECK", "severity": "NOTE", "text": "[LMS] Kiểm tra tay trên LMS"},
            ],
            "zalo_content_issues": [
                {"code": "ZALO_REPORT_NO_DATE", "severity": "NOTE", "text": "[Zalo] Thiếu ngày/buổi"}
            ],
        }
        self.assertEqual(
            _split_display_issues(_resolve_row_issue_description(row_rob_dup, st={})),
            [
                "QC nhắc riêng",
                "[LMS] Chưa có nội dung bài",
                "[LMS] Kiểm tra tay trên LMS",
                "[Zalo] Thiếu ngày/buổi",
            ],
        )

        # Reverse order + compound Mức A summary note ([LMS] Điền tóm tắt bài, viết kỹ NX) -> [LMS] Chưa có nội dung bài, viết kỹ NX
        row_compound = {
            "qc_issue_note": "[LMS] Chưa ghi nội dung bài học",
            "lms_quality_issues": ["[LMS] Điền tóm tắt bài, viết kỹ NX", "[LMS] Chưa ghi nội dung bài học"],
        }
        self.assertEqual(
            _resolve_row_issue_description(row_compound, st={}),
            "[LMS] Chưa có nội dung bài, viết kỹ NX",
        )

        # 2. MISSING_ATTENDANCE row renders ❌ Chưa điểm danh LMS and [LMS] Chưa điểm danh in Email & CSV
        missing_att_row = {
            "class_code": "VT-KIND-ROB4B04",
            "teacher": "Giảng viên R",
            "lesson": "12",
            "class_date": "15/11/2026",
            "zalo_status": "✅ Đã nộp – Có minh chứng",
            "evidence_state": "SUBMITTED_VERIFIED",
            "lms_attendance": {
                "status": "MISSING_ATTENDANCE",
                "attended_count": 0,
                "absent_count": 0,
                "unverified_count": 0,
                "exempt_count": 0,
                "total_count": 0,
                "active_student_count": 6,
            },
            "lms_comments": {"status": "MISSING_ATTENDANCE", "submitted_count": 0},
            "lms_spck": {"status": "MISSING_ATTENDANCE", "submitted_count": 0},
            "lms_quality_issues": [
                {"code": "LMS_QUALITY_FAIL", "severity": "FAIL", "text": "[LMS] Chưa điểm danh"}
            ],
        }
        fields = _prepare_email_row_fields(1, missing_att_row)
        self.assertEqual(fields["lms_status"], "❌ Chưa điểm danh LMS")
        self.assertEqual(fields["issue_description"], "[LMS] Chưa điểm danh")
        csv_text = build_weekly_summary_csv([missing_att_row])
        self.assertIn("❌ Chưa điểm danh LMS", csv_text)
        self.assertIn("[LMS] Chưa điểm danh", csv_text)

    def test_dec_056_8col_email_csv_red_lms_and_spck_separate_table_and_dedup(self) -> None:
        import csv
        import io
        from services.report_email_service import EMAIL_TABLE_HEADERS
        from repositories.report_repository import CSV_HEADERS

        self.assertEqual(len(EMAIL_TABLE_HEADERS), 8)
        self.assertNotIn("Tình trạng đánh giá", EMAIL_TABLE_HEADERS)
        self.assertEqual(len(CSV_HEADERS), 8)
        self.assertNotIn("Tình trạng đánh giá", CSV_HEADERS)

        pta15_row = {
            "class_code": "VT-C4K-PTA15",
            "teacher": "Giảng viên PTA15",
            "lesson": "1",
            "class_date": "22/11/2026",
            "zalo_status": "✅ Đã nộp – Có minh chứng",
            "evidence_state": "SUBMITTED_VERIFIED",
            "lms_attendance": {"status": "VERIFIED", "attended_count": 6, "absent_count": 0},
            "lms_comments": {"status": "MISSING", "submitted_count": 0},
            "lms_quality_issues": [
                {"code": "LMS_QUALITY_FAIL", "severity": "FAIL", "text": "[LMS] Chưa NX (6/6)"},
                {"code": "LMS_SUMMARY_NOTE", "severity": "NOTE", "text": "[LMS] Điền tóm tắt bài"},
            ],
        }
        partial_lms_row = {
            "class_code": "VT-C4K-PTB02",
            "teacher": "Giảng viên PTB02",
            "lesson": "3",
            "class_date": "22/11/2026",
            "zalo_status": "✅ Đã nộp – Có minh chứng",
            "evidence_state": "SUBMITTED_VERIFIED",
            "lms_attendance": {"status": "VERIFIED", "attended_count": 6, "absent_count": 0},
            "lms_comments": {"status": "MISSING", "submitted_count": 5},
            "lms_quality_issues": [
                {"code": "LMS_QUALITY_FAIL", "severity": "FAIL", "text": "[LMS] Chưa NX (1/6)"},
            ],
        }
        semia06_row = {
            "class_code": "VT-ROB-SEMIA06",
            "teacher": "Giảng viên SEMIA06",
            "lesson": "12",
            "class_date": "22/11/2026",
            "zalo_status": "❌ Chưa nhận xét",
            "evidence_state": "NOT_FOUND_VERIFIED",
            "lms_attendance": {"status": "VERIFIED", "attended_count": 6, "absent_count": 0},
            "lms_comments": {"status": "COMPLETE", "submitted_count": 6},
            "lms_spck": {"status": "UNVERIFIED", "submitted_count": 0},
            "qc_issue_note": "[SPCK] Chưa nộp (0/6); [LMS] Điền tóm tắt bài; [SPCK] Kiểm tra tay trên LMS",
            "lms_quality_issues": [
                {"code": "LMS_SUMMARY_NOTE", "severity": "NOTE", "text": "[LMS] Điền tóm tắt bài"},
                {"code": "LMS_MANUAL_CHECK", "severity": "NOTE", "text": "[SPCK] Kiểm tra tay trên LMS"},
                {"code": "LMS_SPCK_MISSING", "severity": "FAIL", "text": "[SPCK] Chưa nộp (0/6)"},
            ],
        }
        prea16_spck_only = {
            "class_code": "VT-ROB-PREA16",
            "teacher": "Giảng viên PREA16",
            "lesson": "12",
            "class_date": "17/11/2026",
            "zalo_status": "✅ Đã nộp – Có minh chứng",
            "evidence_state": "SUBMITTED_VERIFIED",
            "lms_attendance": {"status": "VERIFIED", "attended_count": 5, "absent_count": 0},
            "lms_comments": {"status": "COMPLETE", "submitted_count": 5},
            "lms_spck": {"status": "MISSING", "submitted_count": 0},
            "lms_quality_issues": [
                {"code": "LMS_SPCK_MISSING", "severity": "FAIL", "text": "[SPCK] Chưa nộp (0/5)"},
            ],
        }

        pkg = build_failed_classes_email_package(
            week=47,
            year=2026,
            failed_rows=[pta15_row, partial_lms_row, semia06_row, prea16_spck_only],
            total_rows_count=20,
            selected_job_id=580,
            recipients=["quangda@mindx.net.vn"],
        )
        self.assertEqual(pkg["nx_failed_count"], 3)
        self.assertEqual(pkg["spck_only_count"], 1)
        self.assertIn("3/20 buổi lỗi NX (3 lớp) · 1 buổi lưu ý SPCK", pkg["subject"])
        self.assertNotIn("Tình trạng đánh giá", pkg["html_body"])
        self.assertNotIn("Tình trạng đánh giá", pkg["text_table"])
        self.assertIn(
            '<span style="color:#dc2626;font-weight:700;">❌ Chưa nhận xét</span>',
            pkg["html_table"],
        )
        self.assertIn(
            '<span style="color:#dc2626;font-weight:700;">❌ Chưa nhận xét (thiếu 1/6 HS)</span>',
            pkg["html_table"],
        )
        self.assertIn("[LMS] Chưa có nội dung bài", pkg["html_table"])
        self.assertNotIn("[LMS] Điền tóm tắt bài", pkg["html_table"])
        self.assertNotIn("[SPCK] Kiểm tra tay trên LMS", pkg["html_table"])

        parsed_csv = list(csv.reader(io.StringIO(pkg["csv_text"].lstrip("\ufeff"))))
        self.assertEqual(parsed_csv[0], list(CSV_HEADERS))
        self.assertEqual(len(parsed_csv[0]), 8)
        self.assertEqual(len(parsed_csv), 5)

        # Zero NX errors + SPCK-only row still builds valid email
        pkg_spck_only = build_failed_classes_email_package(
            week=47,
            year=2026,
            failed_rows=[prea16_spck_only],
            total_rows_count=20,
            selected_job_id=581,
            recipients=["quangda@mindx.net.vn"],
        )
        self.assertEqual(pkg_spck_only["nx_failed_count"], 0)
        self.assertEqual(pkg_spck_only["spck_only_count"], 1)
        self.assertIn("0/20 buổi lỗi NX · 1 buổi lưu ý SPCK", pkg_spck_only["subject"])
        self.assertIn("Không có buổi học lỗi nhận xét Zalo / LMS", pkg_spck_only["html_table"])
        self.assertIn("VT-ROB-PREA16", pkg_spck_only["html_table"])

        # Missing attendance & legacy LMS comment-missing bullets are red (#dc2626) in NX LMS and issue list
        missing_att_pkg = build_failed_classes_email_package(
            week=47,
            year=2026,
            failed_rows=[
                {
                    "class_code": "VT-ROB-ATT01",
                    "teacher": "Giảng viên T",
                    "lesson": "12",
                    "class_date": "22/11/2026",
                    "zalo_status": "✅ Đã nộp – Có minh chứng",
                    "evidence_state": "SUBMITTED_VERIFIED",
                    "lms_attendance": {"status": "MISSING_ATTENDANCE", "attended_count": 0},
                    "lms_comments": {"status": "MISSING_ATTENDANCE", "submitted_count": 0},
                    "lms_quality_issues": [
                        {"code": "LMS_QUALITY_FAIL", "severity": "FAIL", "text": "[LMS] Chưa điểm danh"},
                    ],
                },
                {
                    "class_code": "VT-C4K-LEG01",
                    "teacher": "Giảng viên L",
                    "lesson": "4",
                    "class_date": "22/11/2026",
                    "zalo_status": "✅ Đã nộp – Có minh chứng",
                    "evidence_state": "SUBMITTED_VERIFIED",
                    "lms_status": "❌ Chưa nhận xét",
                    "issue_description": "[LMS] Thiếu nhận xét học viên (2/6 HS)",
                },
            ],
            total_rows_count=10,
            selected_job_id=582,
            recipients=["quangda@mindx.net.vn"],
        )
        self.assertIn(
            '<span style="color:#dc2626;font-weight:700;">❌ Chưa điểm danh LMS</span>',
            missing_att_pkg["html_table"],
        )
        parsed_att = IssueListParser()
        parsed_att.feed(missing_att_pkg["html_table"])
        red_att_items = [
            item for item, style in zip(parsed_att.items, parsed_att.styles) if "#dc2626" in style
        ]
        self.assertEqual(
            red_att_items,
            ["[LMS] Chưa điểm danh", "[LMS] Thiếu nhận xét học viên (2/6 HS)"],
        )

        # Lesson 14 ranking note is NOTE (not red ❌) and preserves SPCK-only table placement & dedup
        l14_ranking_pkg = build_failed_classes_email_package(
            week=47,
            year=2026,
            failed_rows=[
                {
                    "class_code": "VT-JSB16",
                    "teacher": "Giảng viên J",
                    "lesson": "14",
                    "class_date": "22/11/2026",
                    "zalo_status": "✅ Miễn báo cáo (Buổi 14)",
                    "evidence_state": "LESSON_14_EXEMPTION",
                    "lms_attendance": {"status": "VERIFIED", "attended_count": 4, "absent_count": 0},
                    "lms_comments": {"status": "EXEMPT", "submitted_count": 0},
                    "lms_spck": {"status": "MISSING", "submitted_count": 0, "attended_count": 4, "exempt_count": 0},
                    "qc_issue_note": "[LMS] Thiếu xếp hạng",
                    "lms_quality_issues": [
                        {"code": "LMS_SUMMARY_NOTE", "severity": "NOTE", "text": "[LMS] Thiếu xếp hạng, chưa đủ họ tên"},
                        {"code": "LMS_SPCK_MISSING", "severity": "FAIL", "text": "[SPCK] Chưa nộp (0/4)"},
                    ],
                }
            ],
            total_rows_count=10,
            selected_job_id=583,
            recipients=["quangda@mindx.net.vn"],
        )
        self.assertEqual(l14_ranking_pkg["nx_failed_count"], 0)
        self.assertEqual(l14_ranking_pkg["spck_only_count"], 1)
        self.assertIn("[LMS] Thiếu xếp hạng, chưa đủ họ tên", l14_ranking_pkg["html_table"])
        self.assertNotIn("[LMS] Thiếu xếp hạng; ", l14_ranking_pkg["html_table"])
        parsed_l14 = IssueListParser()
        parsed_l14.feed(l14_ranking_pkg["html_table"])
        red_l14 = [item for item, style in zip(parsed_l14.items, parsed_l14.styles) if "#dc2626" in style]
        self.assertEqual(red_l14, [])

    def test_manager_report_table_layout_badges_colors_fallback_and_summary_breakdown(
        self,
    ) -> None:
        rows = [
            {
                "class_code": "VT-JSI13-HB",
                "teacher": "Giảng viên A (1 lỗi trễ tháng này)",
                "lesson": "1",
                "class_date": "29/11/2026",
                "zalo_status": "❌ Chưa nhận xét",
                "evidence_state": "NOT_FOUND_VERIFIED",
                "lms_attendance": {"status": "VERIFIED", "attended_count": 5, "absent_count": 0},
                "lms_comments": {"status": "MISSING", "submitted_count": 0},
                "lms_quality_issues": [
                    {"code": "LMS_QUALITY_FAIL", "severity": "FAIL", "text": "[LMS] Chưa NX (5/5)"},
                    {"code": "LMS_SUMMARY_NOTE", "severity": "NOTE", "text": "[LMS] Chưa có nội dung bài"},
                ],
            },
            {
                "class_code": "VT-C4K-SI26",
                "teacher": "Giảng viên B (2 lỗi trễ tháng này)",
                "lesson": "2",
                "class_date": "28/11/2026",
                "zalo_status": "❌ Chưa nhận xét",
                "evidence_state": "NOT_FOUND_VERIFIED",
                "lms_attendance": {"status": "VERIFIED", "attended_count": 7, "absent_count": 0},
                "lms_comments": {"status": "COMPLETE", "submitted_count": 7},
                "lms_quality_issues": [],
            },
            {
                "class_code": "VT-ROB-ARMI14",
                "teacher": "Giảng viên <C>",
                "lesson": "3",
                "class_date": "29/11/2026",
                "zalo_status": "❌ Chưa nhận xét",
                "evidence_state": "NOT_FOUND_VERIFIED",
                "lms_attendance": {
                    "status": "VERIFIED",
                    "attended_count": 5,
                    "absent_count": 1,
                    "exempt_count": 1,
                },
                "lms_comments": {"status": "COMPLETE", "submitted_count": 5},
                "lms_quality_issues": [],
            },
        ]
        pkg = build_failed_classes_email_package(
            week=48,
            year=2026,
            failed_rows=rows,
            total_rows_count=25,
            selected_job_id=624,
            recipients=["quangda@mindx.net.vn"],
        )
        html_tbl = pkg["html_table"]
        html_body = pkg["html_body"]

        # 1. Explicit balanced column widths
        self.assertIn("<colgroup>", html_tbl)
        for pct in ('width="4%"', 'width="13%"', 'width="5%"', 'width="9%"', 'width="17%"', 'width="19%"', 'width="20%"'):
            self.assertIn(pct, html_tbl)

        # 2. Teacher late-count badges & HTML escaping
        self.assertIn("background:#fef3c7;color:#b45309", html_tbl)
        self.assertIn("⏱ 1 lỗi trễ tháng này", html_tbl)
        self.assertIn("background:#fee2e2;color:#b91c1c", html_tbl)
        self.assertIn("⏱ 2 lỗi trễ tháng này", html_tbl)
        self.assertIn("Giảng viên &lt;C&gt;", html_tbl)

        # 3. Completed LMS status rendered green, dual-fail row highlighted (#fff5f5, never #fef2f2)
        self.assertIn('<span style="color:#15803d;font-weight:600;">✅ Đã nhận xét 7/7 HS đi học</span>', html_tbl)
        self.assertIn("background:#fff5f5;", html_tbl)
        self.assertIn("border-left:3px solid #dc2626;", html_tbl)
        self.assertNotIn("background:#fef2f2", html_tbl)

        # 4. Missing-Zalo row with empty issue_description gets explicit red fallback bullet instead of blank dash
        self.assertEqual(html_tbl.count("[Zalo] Chưa gửi nhận xét"), 2)

        # 5. Summary breakdown in HTML & text
        self.assertIn("Thiếu Zalo: 3", html_body)
        self.assertIn("Thiếu LMS: 1", html_body)
        self.assertIn("Thiếu cả hai: 1", html_body)
        self.assertIn("Thiếu nội dung bài: 1", html_body)
        self.assertIn("Thiếu Zalo: 3 · Thiếu LMS: 1 · Thiếu cả hai: 1 · Thiếu nội dung bài: 1", pkg["text_body"])
        self.assertNotIn("HS nghỉ miễn", html_tbl)
        self.assertNotIn("HS nghỉ miễn", pkg["csv_text"])

    def test_report_priority_sorting_teaching_links_php_warning_sanitization_and_no_exempt_suffix(
        self,
    ) -> None:
        from repositories.report_repository import filter_failed_weekly_summary_rows
        from services.report_status import resolve_lms_status, resolve_spck_status, sanitize_teacher_display

        php_noise = (
            "Deprecated: htmlspecialchars(): Passing null to parameter #1 ($string) "
            "of type string is deprecated in /home/kvsvncco/public_html/check_nhanxet.php on line 1222"
        )
        self.assertEqual(sanitize_teacher_display(php_noise), "Chưa phân công")
        self.assertEqual(
            sanitize_teacher_display(f"{php_noise} (1 lỗi trễ tháng này)"),
            "Chưa phân công",
        )
        self.assertEqual(sanitize_teacher_display("Nguyễn Văn A"), "Nguyễn Văn A")

        zalo_only_1 = {
            "class_code": "VT-JSI13-HB",
            "teacher": "Nguyễn Lưu Quỳnh Như (1 lỗi trễ tháng này)",
            "lesson": "1",
            "class_date": "29/11/2026",
            "zalo_status": "❌ Chưa nhận xét",
            "evidence_state": "NOT_FOUND_VERIFIED",
            "lms_attendance": {"status": "VERIFIED", "attended_count": 5, "absent_count": 2},
            "lms_comments": {"status": "COMPLETE", "submitted_count": 5},
            "lms_spck": {"status": "COMPLETE", "submitted_count": 5, "attended_count": 5, "exempt_count": 2},
            "lms_quality_issues": [],
        }
        lms_only_row = {
            "class_code": "VT-C4K-LMS01",
            "teacher": "Trần Minh Quân",
            "lesson": "2",
            "class_date": "28/11/2026",
            "zalo_status": "✅ Đã nộp – Có minh chứng",
            "evidence_state": "SUBMITTED_VERIFIED",
            "lms_attendance": {"status": "VERIFIED", "attended_count": 6, "absent_count": 1},
            "lms_comments": {"status": "MISSING", "submitted_count": 4},
            "lms_quality_issues": [
                {"code": "LMS_QUALITY_FAIL", "severity": "FAIL", "text": "[LMS] Chưa NX (2/6)"},
            ],
        }
        review_row = {
            "class_code": "VT-REV-01",
            "teacher": "Giảng viên Review",
            "lesson": "3",
            "class_date": "28/11/2026",
            "zalo_status": "⚠️ Không đủ bằng chứng – Cần kiểm tra thủ công",
            "evidence_state": "INSUFFICIENT_EVIDENCE",
            "lms_attendance": {"status": "VERIFIED", "attended_count": 5, "absent_count": 0},
            "lms_comments": {"status": "COMPLETE", "submitted_count": 5},
            "lms_quality_issues": [],
        }
        both_failed_1 = {
            "class_code": "VT-C4K-SA28",
            "teacher": "Đỗ Thị Thùy Trang (2 lỗi trễ tháng này)",
            "lesson": "5",
            "class_date": "29/11/2026",
            "zalo_status": "❌ Chưa nhận xét",
            "evidence_state": "NOT_FOUND_VERIFIED",
            "lms_attendance": {"status": "VERIFIED", "attended_count": 5, "absent_count": 2},
            "lms_comments": {"status": "MISSING", "submitted_count": 0},
            "lms_quality_issues": [
                {"code": "LMS_QUALITY_FAIL", "severity": "FAIL", "text": "[LMS] Chưa NX (5/5)"},
            ],
        }
        both_failed_2_php = {
            "class_code": "VT-C4K-GI35",
            "teacher": php_noise,
            "lesson": "7",
            "class_date": "29/11/2026",
            "zalo_status": "❌ Chưa nhận xét",
            "evidence_state": "NOT_FOUND_VERIFIED",
            "lms_attendance": {"status": "VERIFIED", "attended_count": 6, "absent_count": 0},
            "lms_comments": {"status": "MISSING", "submitted_count": 0},
            "lms_quality_issues": [
                {"code": "LMS_QUALITY_FAIL", "severity": "FAIL", "text": "[LMS] Chưa NX (6/6)"},
            ],
        }
        spck_only_row = {
            "class_code": "VT-ROB-SPCK12",
            "teacher": "Lê Hoàng Anh",
            "lesson": "12",
            "class_date": "29/11/2026",
            "zalo_status": "✅ Đã nộp – Có minh chứng",
            "evidence_state": "SUBMITTED_VERIFIED",
            "lms_attendance": {"status": "VERIFIED", "attended_count": 4, "absent_count": 1},
            "lms_comments": {"status": "COMPLETE", "submitted_count": 4},
            "lms_spck": {"status": "MISSING", "submitted_count": 0, "attended_count": 4, "exempt_count": 1},
            "lms_quality_issues": [
                {"code": "LMS_SPCK_MISSING", "severity": "FAIL", "text": "[SPCK] Chưa nộp (0/4)"},
            ],
        }

        # Verify no "HS nghỉ miễn" suffix anywhere
        self.assertEqual(resolve_lms_status(zalo_only_1), "✅ Đã nhận xét 5/5 HS đi học")
        self.assertEqual(resolve_spck_status(zalo_only_1), "SPCK 5/5 HS đi học")
        self.assertEqual(resolve_lms_status(lms_only_row), "❌ Chưa nhận xét (thiếu 2/6 HS)")
        self.assertEqual(resolve_lms_status(both_failed_1), "❌ Chưa nhận xét")

        raw_input = [zalo_only_1, lms_only_row, review_row, spck_only_row, both_failed_1, both_failed_2_php]
        filtered = filter_failed_weekly_summary_rows(raw_input)
        self.assertEqual(
            [r["class_code"] for r in filtered],
            ["VT-C4K-SA28", "VT-C4K-GI35", "VT-JSI13-HB", "VT-C4K-LMS01", "VT-REV-01", "VT-ROB-SPCK12"],
        )

        pkg = build_failed_classes_email_package(
            week=48,
            year=2026,
            failed_rows=raw_input,
            total_rows_count=43,
            selected_job_id=637,
            recipients=["quangda@mindx.net.vn"],
            bcnb_base_url="https://teachingmindx.top/check_nhanxet.php?week=1&year=2020",
        )

        # CSV row ordering matches priority (both_failed first, preserving relative order) & PHP warning sanitized
        parsed_csv = list(csv.reader(io.StringIO(pkg["csv_text"].lstrip("\ufeff"))))
        self.assertEqual(
            [row[0] for row in parsed_csv[1:]],
            ["VT-C4K-SA28", "VT-C4K-GI35", "VT-JSI13-HB", "VT-C4K-LMS01", "VT-REV-01", "VT-ROB-SPCK12"],
        )
        self.assertEqual(parsed_csv[2][1], "Chưa phân công")
        self.assertNotIn("Deprecated:", pkg["csv_text"])
        self.assertNotIn("HS nghỉ miễn", pkg["csv_text"])

        # HTML table preserves exact sorted order & group anchors
        html_tbl = pkg["html_table"]
        html_body = pkg["html_body"]
        pos_sa28 = html_tbl.index("VT-C4K-SA28")
        pos_gi35 = html_tbl.index("VT-C4K-GI35")
        pos_jsi13 = html_tbl.index("VT-JSI13-HB")
        pos_lms01 = html_tbl.index("VT-C4K-LMS01")
        pos_rev01 = html_tbl.index("VT-REV-01")
        pos_spck = html_tbl.index("VT-ROB-SPCK12")
        self.assertTrue(pos_sa28 < pos_gi35 < pos_jsi13 < pos_lms01 < pos_rev01 < pos_spck)

        for anchor_id in ("group-both-failed", "group-zalo-only", "group-lms-only", "group-review", "group-spck-only"):
            self.assertIn(f'id="{anchor_id}"', html_tbl)
        self.assertIn('href="#group-both-failed"', html_body)
        self.assertIn('href="#group-zalo-only"', html_body)
        self.assertIn('href="#group-lms-only"', html_body)
        self.assertIn('href="#group-spck-only"', html_body)

        # Direction 2: Teaching week CTA button + clickable base teacher filter links (late suffix stripped)
        week_url = "https://teachingmindx.top/check_nhanxet.php?week=48&year=2026"
        self.assertIn(week_url, pkg["text_body"])
        self.assertIn('href="https://teachingmindx.top/check_nhanxet.php?week=48&amp;year=2026"', html_body)
        self.assertIn(
            'href="https://teachingmindx.top/check_nhanxet.php?week=48&amp;year=2026&amp;instructor=Nguy%E1%BB%85n%20L%C6%B0u%20Qu%E1%BB%B3nh%20Nh%C6%B0"',
            html_tbl,
        )
        self.assertNotIn("l%E1%BB%97i%20tr%E1%BB%85", html_tbl)
        # PHP warning cell becomes plain "Chưa phân công" with NO broken instructor link
        self.assertIn("Chưa phân công", html_tbl)
        self.assertNotIn("Deprecated:", html_tbl)
        self.assertNotIn("instructor=Ch%C6%B0a%20ph%C3%A2n%20c%C3%B4ng", html_tbl)
        self.assertNotIn("HS nghỉ miễn", html_body)


if __name__ == "__main__":
    unittest.main()
