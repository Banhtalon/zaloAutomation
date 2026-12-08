import json
import unittest

from unittest.mock import AsyncMock, patch

from services.bcnb_safety import (
    clean_bcnb_note_text,
    extract_bcnb_class_code,
    extract_bcnb_extended_row_fields,
    extract_bcnb_lesson_number,
    extract_bcnb_main_instructor,
    read_checker_note_by_session,
    resolve_bcnb_date_iso_for_week,
    resolve_class_lesson_columns,
    resolve_extended_bcnb_columns,
    resolve_instructor_column,
    resolve_lms_columns,
    resolve_report_columns,
    resolve_schedule_columns,
    verify_checker_note_persisted,
)


class FakeCell:
    def __init__(self, text):
        self.text = text

    async def inner_text(self):
        return self.text


class FakeHeaderRow:
    def __init__(self, headers):
        self.cells = [FakeCell(text) for text in headers]

    def locator(self, _selector):
        return self

    async def all(self):
        return self.cells


class FakeTableRows:
    def __init__(self, headers):
        self.first = FakeHeaderRow(headers)


class FakePage:
    def __init__(self, headers):
        self.headers = headers

    def locator(self, selector):
        if selector != "table tr":
            raise AssertionError(f"unexpected selector: {selector}")
        return FakeTableRows(self.headers)


class BcnbColumnResolutionTests(unittest.IsolatedAsyncioTestCase):
    async def test_current_bcnb_headers_select_comment_not_deadline_columns(self):
        page = FakePage(
            [
                "Mã lớp",
                "Buổi số",
                "Ngày học",
                "Giảng viên chính",
                "Giảng viên trợ giảng",
                "Khối",
                "Deadline Zalo",
                "Nhận xét Zalo",
                "Deadline LMS",
                "Nhận xét LMS",
                "Tình trạng kiểm tra",
                "Hành động",
            ]
        )

        self.assertEqual(await resolve_report_columns(page), (0, 1, 7))
        self.assertEqual(await resolve_schedule_columns(page), (0, 1, 2, 6))
        self.assertEqual(await resolve_lms_columns(page), (0, 9))
        self.assertEqual(await resolve_class_lesson_columns(page), (0, 1))
        self.assertEqual(await resolve_instructor_column(page), 3)

    async def test_bcnb_2026_10_abbreviated_nx_headers(self):
        page = FakePage(
            [
                "STT",
                "Mã lớp",
                "Buổi",
                "Ngày học",
                "Giảng viên chính",
                "Trợ giảng",
                "Khối",
                "Deadline Zalo",
                "NX Zalo",
                "Deadline LMS",
                "NX LMS",
                "Mô tả vấn đề (TE/TF/QC)",
                "Ghi chú Giảng viên",
                "Tình trạng đánh giá",
                "Thao tác",
            ]
        )

        self.assertEqual(await resolve_report_columns(page), (1, 2, 8))
        self.assertEqual(await resolve_schedule_columns(page), (1, 2, 3, 7))
        self.assertEqual(await resolve_lms_columns(page), (1, 10))
        self.assertEqual(await resolve_class_lesson_columns(page), (1, 2))
        self.assertEqual(await resolve_instructor_column(page), 4)

    async def test_instructor_column_ignores_assistant_and_note_headers(self):
        page_with_fallback = FakePage(["STT", "Mã lớp", "Buổi", "Ngày học", "Giảng viên", "Trợ giảng", "Ghi chú Giảng viên"])
        self.assertEqual(await resolve_instructor_column(page_with_fallback), 4)

        page_missing = FakePage(
            [
                "STT",
                "Mã lớp",
                "Buổi",
                "Ngày học",
                "Trợ giảng",
                "Ghi chú Giảng viên",
                "Ghi chú Giảng viên chính",
            ]
        )
        self.assertIsNone(await resolve_instructor_column(page_missing))

        page_duplicate = FakePage(["Mã lớp", "Giảng viên chính", "Giảng viên chính"])
        self.assertIsNone(await resolve_instructor_column(page_duplicate))

    async def test_nx_prefix_does_not_match_unrelated_headers(self):
        page = FakePage(["Mã lớp", "Buổi", "NX Zalo cũ (tham khảo)", "Deadline LMS"])

        with self.assertRaisesRegex(RuntimeError, "báo cáo"):
            await resolve_report_columns(page)
        with self.assertRaisesRegex(RuntimeError, "LMS"):
            await resolve_lms_columns(page)

    async def test_legacy_report_and_lms_headers_remain_supported(self):
        page = FakePage(["Mã lớp", "Buổi", "Đã nộp báo cáo", "LMS"])

        self.assertEqual(await resolve_report_columns(page), (0, 1, 2))
        self.assertEqual(await resolve_lms_columns(page), (0, 3))

    async def test_missing_action_column_fails_closed(self):
        page = FakePage(["Mã lớp", "Buổi số", "Deadline Zalo", "Deadline LMS"])

        with self.assertRaisesRegex(RuntimeError, "báo cáo"):
            await resolve_report_columns(page)
        with self.assertRaisesRegex(RuntimeError, "LMS"):
            await resolve_lms_columns(page)

    async def test_extended_bcnb_columns_and_row_extraction(self):
        page = FakePage(
            [
                "STT",
                "Mã lớp",
                "Buổi",
                "Ngày học",
                "Giảng viên chính",
                "Trợ giảng",
                "Khối",
                "Deadline Zalo",
                "NX Zalo",
                "Deadline LMS",
                "NX LMS",
                "Mô tả vấn đề (TE/TF/QC)",
                "Ghi chú Giảng viên",
                "Tình trạng đánh giá",
                "Thao tác",
            ]
        )
        ext = await resolve_extended_bcnb_columns(page)
        self.assertEqual(
            ext,
            {
                "block_index": 6,
                "zalo_checkbox_index": 8,
                "lms_deadline_index": 9,
                "lms_checkbox_index": 10,
                "checker_note_index": 11,
                "instructor_note_index": 12,
                "evaluation_status_index": 13,
            },
        )
        self.assertEqual(clean_bcnb_note_text("+ Ghi chú QC"), "")
        self.assertEqual(clean_bcnb_note_text("+ GV nhập giải trình"), "")
        self.assertEqual(
            clean_bcnb_note_text('"Chưa nội dung bài học"'),
            "Chưa nội dung bài học",
        )

        class _FakeCheckbox:
            def __init__(self, checked: bool):
                self._checked = checked

            async def count(self) -> int:
                return 1

            async def is_checked(self) -> bool:
                return self._checked

        class _FakeCellWithExtras(FakeCell):
            def __init__(self, text: str, *, checked: bool | None = None, note_attr: str | None = None):
                super().__init__(text)
                self._checked = checked
                self._note_attr = note_attr

            def locator(self, selector: str):
                cell = self

                class _Loc:
                    @property
                    def first(self_inner):
                        return self_inner

                    async def count(self_inner) -> int:
                        if "checkbox" in selector and cell._checked is not None:
                            return 1
                        if "note-cell" in selector and cell._note_attr is not None:
                            return 1
                        return 0

                    async def is_checked(self_inner) -> bool:
                        return bool(cell._checked)

                    async def get_attribute(self_inner, name: str):
                        if name == "data-current-note":
                            return cell._note_attr
                        return None

                return _Loc()

        class _FakeRow:
            async def get_attribute(self, name: str):
                if name == "data-session-id":
                    return "6274"
                if name == "data-block":
                    return "Coding"
                return None

        cells = [
            _FakeCellWithExtras("1"),
            _FakeCellWithExtras("VT-C4K-PTB16"),
            _FakeCellWithExtras("1"),
            _FakeCellWithExtras("24/10/2026"),
            _FakeCellWithExtras("Đỗ Thị Thùy Trang"),
            _FakeCellWithExtras("Không có"),
            _FakeCellWithExtras("Coding"),
            _FakeCellWithExtras("20:00 26/10/2026"),
            _FakeCellWithExtras("", checked=False),
            _FakeCellWithExtras("20:00 26/10/2026"),
            _FakeCellWithExtras("", checked=True),
            _FakeCellWithExtras("+ Ghi chú QC", note_attr='""'),
            _FakeCellWithExtras("Chưa nội dung bài học", note_attr='"Chưa nội dung bài học"'),
            _FakeCellWithExtras("⏳ Đã hoàn tất nhận xét LMS, chưa nhận xét Zalo"),
            _FakeCellWithExtras(""),
        ]
        fields = await extract_bcnb_extended_row_fields(_FakeRow(), cells, ext)
        self.assertEqual(fields["bcnb_session_id"], "6274")
        self.assertEqual(fields["khoi"], "Coding")
        self.assertIs(fields["nx_zalo_checked"], False)
        self.assertIs(fields["nx_lms_checked"], True)
        self.assertEqual(fields["lms_deadline"], "20:00 26/10/2026")
        self.assertEqual(fields["qc_issue_note"], "")
        self.assertEqual(fields["instructor_note"], "Chưa nội dung bài học")
        self.assertEqual(
            fields["evaluation_status"],
            "⏳ Đã hoàn tất nhận xét LMS, chưa nhận xét Zalo",
        )

        class _UnreadableCell:
            async def inner_text(self) -> str:
                raise RuntimeError("DOM detached while reading note cell")

        broken_cells = list(cells)
        broken_cells[11] = _UnreadableCell()  # type: ignore[call-overload]
        fields_unreadable_inc = await extract_bcnb_extended_row_fields(
            _FakeRow(), broken_cells, ext, include_empty=True
        )
        self.assertIsNone(fields_unreadable_inc["qc_issue_note"])
        self.assertEqual(fields_unreadable_inc["instructor_note"], "Chưa nội dung bài học")
        fields_unreadable_exc = await extract_bcnb_extended_row_fields(
            _FakeRow(), broken_cells, ext, include_empty=False
        )
        self.assertNotIn("qc_issue_note", fields_unreadable_exc)
        self.assertEqual(fields_unreadable_exc["instructor_note"], "Chưa nội dung bài học")

        # Verify verify_checker_note_persisted readback and unreadable cell fail-closed
        expected_note = "GV báo bận | [Auto QC: [LMS] Chưa ghi nội dung bài học]"
        persisted_cells = list(cells)
        persisted_cells[11] = _FakeCellWithExtras(
            expected_note, note_attr=json.dumps(expected_note, ensure_ascii=False)
        )

        class _DataRow(_FakeRow):
            def __init__(self, row_cells):
                self._cells = row_cells

            def locator(self, _sel):
                row_self = self

                class _RowLoc:
                    async def all(self_inner):
                        return row_self._cells

                return _RowLoc()

        class _ReloadPage:
            def __init__(self, headers, data_rows):
                self._header = FakeHeaderRow(headers)
                self._rows = [self._header, *data_rows]
                self.reload = AsyncMock()

            def locator(self, selector):
                if selector != "table tr":
                    raise AssertionError(f"unexpected selector: {selector}")
                page_self = self

                class _TableLoc:
                    first = page_self._header

                    async def all(self_inner):
                        return page_self._rows

                return _TableLoc()

        reload_page = _ReloadPage(page.headers, [_DataRow(persisted_cells)])
        with patch(
            "services.bcnb_safety.select_week_checked",
            AsyncMock(return_value=(43, 2026)),
        ):
            ok, obs = await verify_checker_note_persisted(
                reload_page,
                class_code="VT-C4K-PTB16",
                week=43,
                year=2026,
                expected_note=expected_note,
                lesson="1",
                class_date_iso="2026-10-24",
                session_id="6274",
            )
            self.assertTrue(ok)
            self.assertEqual(obs, expected_note)

            unreadable_page = _ReloadPage(page.headers, [_DataRow(broken_cells)])
            with self.assertRaisesRegex(RuntimeError, "không đọc được ô Mô tả vấn đề"):
                await verify_checker_note_persisted(
                    unreadable_page,
                    class_code="VT-C4K-PTB16",
                    week=43,
                    year=2026,
                    expected_note="",
                    lesson="1",
                    class_date_iso="2026-10-24",
                    session_id="6274",
                )

    async def test_bcnb_2026_12_merged_13_columns_and_helpers(self):
        headers_2026_12 = [
            "#",
            "Mã lớp / Khối",
            "Buổi",
            "Giảng viên & Trợ giảng",
            "ĐD LMS",
            "Deadline Zalo",
            "NX Zalo",
            "Deadline LMS",
            "NX LMS",
            "Mô tả vấn đề (QC)",
            "Ghi chú Giảng viên",
            "Tình trạng",
            "Thao tác",
        ]
        page = FakePage(headers_2026_12)
        self.assertEqual(await resolve_report_columns(page), (1, 2, 6))
        self.assertEqual(await resolve_schedule_columns(page), (1, 2, 2, 5))
        self.assertEqual(await resolve_lms_columns(page), (1, 8))
        self.assertEqual(await resolve_class_lesson_columns(page), (1, 2))
        self.assertEqual(await resolve_instructor_column(page), 3)

        ext = await resolve_extended_bcnb_columns(page)
        self.assertEqual(
            ext,
            {
                "block_index": 1,
                "zalo_checkbox_index": 6,
                "lms_deadline_index": 7,
                "lms_checkbox_index": 8,
                "checker_note_index": 9,
                "instructor_note_index": 10,
                "evaluation_status_index": 11,
            },
        )

        # Legacy table missing Ngày học without 2026-12 merged signature still fails closed.
        legacy_missing_date = FakePage(
            ["STT", "Mã lớp", "Buổi", "Giảng viên chính", "Deadline Zalo", "NX Zalo"]
        )
        with self.assertRaisesRegex(RuntimeError, "mã lớp/buổi/ngày học/deadline Zalo"):
            await resolve_schedule_columns(legacy_missing_date)

        # Pure extraction helpers
        self.assertEqual(
            extract_bcnb_class_code("VT-ROB-ARMA15\nRobotics\n4 HS"),
            "VT-ROB-ARMA15",
        )
        self.assertEqual(
            extract_bcnb_class_code(
                "VT-ROB-ARMA15 Robotics 4 HS",
                attr_class_code="vt-rob-arma15",
                link_text="VT-ROB-ARMA15",
            ),
            "VT-ROB-ARMA15",
        )
        # Conflicting a.cnx-class-link vs data-class-code must fail closed
        self.assertEqual(
            extract_bcnb_class_code(
                "VT-ROB-ARMA15\nRobotics",
                attr_class_code="VT-OTHER-99",
                link_text="VT-ROB-ARMA15",
            ),
            "",
        )
        self.assertEqual(extract_bcnb_lesson_number("B14\n07/12"), "14")
        self.assertEqual(extract_bcnb_lesson_number("B13\n08/12\nChưa học"), "13")
        self.assertEqual(
            extract_bcnb_lesson_number("B13\n08/12", attr_session_num="13"),
            "13",
        )
        # Conflicting data-session-num vs cell lesson (or explicit B0) must fail closed
        self.assertEqual(
            extract_bcnb_lesson_number("B14\n07/12", attr_session_num="13"),
            "",
        )
        self.assertEqual(
            extract_bcnb_lesson_number("B0\n07/12", attr_session_num="14"),
            "",
        )
        from services.bcnb_safety import (
            extract_proven_auto_issues_from_audits,
            format_bcnb_date_display_from_iso,
        )
        self.assertEqual(format_bcnb_date_display_from_iso("2026-12-08"), "08/12/2026")
        self.assertEqual(format_bcnb_date_display_from_iso("invalid"), "")
        proven = extract_proven_auto_issues_from_audits(
            [
                {
                    "action_type": "BCNB_UPDATE_CHECKER_NOTE",
                    "target_id": "VT-ROB-ARMA15",
                    "mode": "production",
                    "outcome": "VERIFIED",
                    "reason": {
                        "class_code": "VT-ROB-ARMA15",
                        "lesson": "13",
                        "week": 50,
                        "year": 2026,
                        "class_date_iso": "2026-12-08",
                        "bcnb_session_id": "9012",
                        "auto_issues": ["[LMS] Chưa ghi nội dung bài học"],
                    },
                    "before_state": {"qc_issue_note": "", "bcnb_session_id": "9012"},
                    "after_state": {
                        "qc_issue_note": "[LMS] Chưa ghi nội dung bài học",
                        "bcnb_session_id": "9012",
                        "post_verified": True,
                    },
                }
            ],
            class_code="VT-ROB-ARMA15",
            lesson="13",
            week=50,
            year=2026,
            session_id="9012",
            class_date_iso="B13\n08/12",
        )
        self.assertEqual(proven, ["[LMS] Chưa ghi nội dung bài học"])
        self.assertEqual(extract_bcnb_lesson_number("14"), "14")
        # Date/time tokens without B/Buổi prefix MUST NOT be misparsed as lesson numbers
        self.assertEqual(extract_bcnb_lesson_number("14/12"), "14/12")
        self.assertEqual(extract_bcnb_lesson_number("14/12/2026"), "14/12/2026")
        self.assertEqual(extract_bcnb_lesson_number("14.12"), "14.12")
        self.assertEqual(extract_bcnb_lesson_number("14-12"), "14-12")
        self.assertEqual(extract_bcnb_lesson_number("14:00"), "14:00")
        self.assertEqual(extract_bcnb_lesson_number("0"), "")
        self.assertEqual(extract_bcnb_lesson_number("B0"), "")
        self.assertEqual(
            extract_bcnb_main_instructor("LEC\nNguyễn Văn A\nTA\nTrần Văn B"),
            "Nguyễn Văn A",
        )
        self.assertEqual(
            extract_bcnb_main_instructor("LEC Nguyễn Văn A TA Trần Văn B"),
            "Nguyễn Văn A",
        )
        # Unaccented Vietnamese "Ta" surname/middle name must NOT be dropped/truncated as TA badge
        self.assertEqual(
            extract_bcnb_main_instructor("Ta Minh Hoang"),
            "Ta Minh Hoang",
        )
        self.assertEqual(
            extract_bcnb_main_instructor("LEC\nTa Minh Hoang\nTA\nTran Van B"),
            "Ta Minh Hoang",
        )
        self.assertEqual(
            extract_bcnb_main_instructor("LEC Nguyen Ta Minh TA Tran Van B"),
            "Nguyen Ta Minh",
        )
        self.assertEqual(
            extract_bcnb_main_instructor("TA\nTrần Văn B"),
            "",
        )
        self.assertEqual(
            extract_bcnb_main_instructor(
                "LEC\nIgnored", attr_main_instructor="Lê Thị C"
            ),
            "Lê Thị C",
        )
        self.assertEqual(clean_bcnb_note_text("+ GV giải trình"), "")
        self.assertEqual(clean_bcnb_note_text("GV giải trình"), "")

        # ISO week date resolution including Dec/Jan year rollover and >14d fail-closed
        self.assertEqual(
            resolve_bcnb_date_iso_for_week("B14\n07/12", week=50, year=2026),
            "2026-12-07",
        )
        # ISO W53/2026 runs 2026-12-28 .. 2027-01-03
        self.assertEqual(
            resolve_bcnb_date_iso_for_week("B1\n28/12", week=53, year=2026),
            "2026-12-28",
        )
        self.assertEqual(
            resolve_bcnb_date_iso_for_week("B2\n02/01", week=53, year=2026),
            "2027-01-02",
        )
        # ISO W01/2026 runs 2025-12-29 .. 2026-01-04
        self.assertEqual(
            resolve_bcnb_date_iso_for_week("B1\n30/12", week=1, year=2026),
            "2025-12-30",
        )
        self.assertEqual(
            resolve_bcnb_date_iso_for_week("B2\n03/01", week=1, year=2026),
            "2026-01-03",
        )
        # Out-of-window date (>14 days away) fails closed to None
        self.assertIsNone(
            resolve_bcnb_date_iso_for_week("B1\n15/06", week=50, year=2026)
        )

    async def test_bcnb_2026_12_direct_td_note_cell_and_merged_block(self):
        headers_2026_12 = [
            "#",
            "Mã lớp / Khối",
            "Buổi",
            "Giảng viên & Trợ giảng",
            "ĐD LMS",
            "Deadline Zalo",
            "NX Zalo",
            "Deadline LMS",
            "NX LMS",
            "Mô tả vấn đề (QC)",
            "Ghi chú Giảng viên",
            "Tình trạng",
            "Thao tác",
        ]
        ext = await resolve_extended_bcnb_columns(FakePage(headers_2026_12))

        class _DirectCell(FakeCell):
            def __init__(
                self,
                text: str,
                *,
                checked: bool | None = None,
                attrs: dict[str, str] | None = None,
                link_text: str | None = None,
                badge_text: str | None = None,
            ):
                super().__init__(text)
                self._checked = checked
                self._attrs = attrs or {}
                self._link_text = link_text
                self._badge_text = badge_text

            async def get_attribute(self, name: str):
                return self._attrs.get(name)

            def locator(self, selector: str):
                cell = self

                class _Loc:
                    @property
                    def first(self_inner):
                        return self_inner

                    async def count(self_inner) -> int:
                        if "checkbox" in selector and cell._checked is not None:
                            return 1
                        if "cnx-class-link" in selector and cell._link_text is not None:
                            return 1
                        if "cs-badge" in selector and cell._badge_text is not None:
                            return 1
                        return 0

                    async def is_checked(self_inner) -> bool:
                        return bool(cell._checked)

                    async def inner_text(self_inner) -> str:
                        if "cnx-class-link" in selector and cell._link_text is not None:
                            return cell._link_text
                        if "cs-badge" in selector and cell._badge_text is not None:
                            return cell._badge_text
                        return ""

                return _Loc()

        class _Row202612:
            def __init__(self, row_cells):
                self._cells = row_cells

            async def get_attribute(self, name: str):
                return {
                    "data-session-id": "9012",
                    "data-class-code": "vt-rob-arma15",
                    "data-session-num": "14",
                    "data-block": "Robotics",
                }.get(name)

            def locator(self, _sel):
                row_self = self

                class _RowLoc:
                    async def all(self_inner):
                        return row_self._cells

                return _RowLoc()

        row_cells = [
            _DirectCell("1"),
            _DirectCell(
                "VT-ROB-ARMA15\nRobotics\n4 HS",
                link_text="VT-ROB-ARMA15",
                badge_text="Robotics",
            ),
            _DirectCell("B14\n07/12"),
            _DirectCell("LEC\nNguyễn Văn A\nTA\nTrần Văn B"),
            _DirectCell("4/4"),
            _DirectCell("20:00 10/12/2026\nCòn 2d"),
            _DirectCell("", checked=True),
            _DirectCell("20:00 10/12/2026\nCòn 2d"),
            _DirectCell("4/4 LMS", checked=False),
            _DirectCell(
                "[Auto QC: [LMS] Thiếu xếp hạng]",
                attrs={
                    "data-note-type": "checker",
                    "data-current-note": json.dumps(
                        "[Auto QC: [LMS] Thiếu xếp hạng]", ensure_ascii=False
                    ),
                },
            ),
            _DirectCell(
                "+ GV giải trình",
                attrs={
                    "data-note-type": "teacher",
                    "data-current-note": '""',
                },
            ),
            _DirectCell("Đã hoàn tất nhận xét Zalo, chưa nhận xét LMS"),
            _DirectCell("Trễ LMS"),
        ]
        row = _Row202612(row_cells)
        fields = await extract_bcnb_extended_row_fields(
            row, row_cells, ext, class_index=1
        )
        self.assertEqual(fields["bcnb_session_id"], "9012")
        self.assertEqual(fields["khoi"], "Robotics")
        # Even when caller omits class_index and td[1] has no <a> link, multiline td[1] still resolves tr[data-block]
        plain_cells = list(row_cells)
        plain_cells[1] = _DirectCell("VT-ROB-ARMA15\nRobotics\n4 HS")
        fields_no_cls_idx = await extract_bcnb_extended_row_fields(
            _Row202612(plain_cells), plain_cells, ext
        )
        self.assertEqual(fields_no_cls_idx["khoi"], "Robotics")
        self.assertIs(fields["nx_zalo_checked"], True)
        self.assertIs(fields["nx_lms_checked"], False)
        self.assertEqual(fields["qc_issue_note"], "[Auto QC: [LMS] Thiếu xếp hạng]")
        self.assertEqual(fields["instructor_note"], "")
        self.assertEqual(
            fields["evaluation_status"],
            "Đã hoàn tất nhận xét Zalo, chưa nhận xét LMS",
        )

        # Also verify read_checker_note_by_session and verify_checker_note_persisted on 13-col DOM
        class _Page202612:
            def __init__(self, headers, data_rows):
                self._header = FakeHeaderRow(headers)
                self._rows = [self._header, *data_rows]
                self.reload = AsyncMock()

            def locator(self, selector):
                if selector != "table tr":
                    raise AssertionError(f"unexpected selector: {selector}")
                page_self = self

                class _TableLoc:
                    first = page_self._header

                    async def all(self_inner):
                        return page_self._rows

                return _TableLoc()

        page_2026_12 = _Page202612(headers_2026_12, [row])
        inspected, observed = await read_checker_note_by_session(
            page_2026_12,
            session_id="9012",
            class_code="VT-ROB-ARMA15",
            lesson="14",
        )
        self.assertTrue(inspected)
        self.assertEqual(observed, "[Auto QC: [LMS] Thiếu xếp hạng]")

        with patch(
            "services.bcnb_safety.select_week_checked",
            AsyncMock(return_value=(50, 2026)),
        ):
            ok, obs = await verify_checker_note_persisted(
                page_2026_12,
                class_code="VT-ROB-ARMA15",
                week=50,
                year=2026,
                expected_note="[Auto QC: [LMS] Thiếu xếp hạng]",
                lesson="14",
                class_date_iso="2026-12-07",
                session_id="9012",
            )
            self.assertTrue(ok)
            self.assertEqual(obs, "[Auto QC: [LMS] Thiếu xếp hạng]")



if __name__ == "__main__":
    unittest.main()
