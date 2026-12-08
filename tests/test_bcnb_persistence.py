import unittest
from unittest.mock import AsyncMock, patch

from services import bcnb_safety


class FakeCheckboxCell:
    def __init__(self, checkbox):
        self.checkbox = checkbox

    def locator(self, _selector):
        return type("FirstLocator", (), {"first": self.checkbox})()


class FakeTextCell:
    def __init__(self, value):
        self.value = value

    async def inner_text(self):
        return self.value


class FakeRow:
    def __init__(self, cells):
        self.cells = cells

    def locator(self, _selector):
        cells = self.cells

        class CellList:
            async def all(self):
                return cells

        return CellList()


class FakePage:
    def __init__(self, rows):
        self.rows = rows
        self.reload = AsyncMock()

    def locator(self, _selector):
        rows = self.rows

        class RowList:
            async def all(self):
                return rows

        return RowList()


def report_row(class_code, lesson, checked):
    checkbox = AsyncMock()
    checkbox.count.return_value = 1
    checkbox.is_checked.return_value = checked
    return FakeRow(
        [FakeTextCell(class_code), FakeTextCell(str(lesson)), FakeCheckboxCell(checkbox)]
    )


class BcnbPersistenceTests(unittest.IsolatedAsyncioTestCase):
    async def read_state(self, page):
        with (
            patch.object(
                bcnb_safety,
                "select_week_checked",
                AsyncMock(return_value=(27, 2026)),
            ),
            patch.object(
                bcnb_safety,
                "resolve_report_columns",
                AsyncMock(return_value=(0, 1, 2)),
            ),
        ):
            return await bcnb_safety.verify_checkbox_persisted(
                page,
                class_code="VT-JSB14",
                column_kind="report",
                week=27,
                year=2026,
                lesson="14",
            )

    async def test_server_readback_requires_hard_reload(self):
        page = FakePage([report_row("VT-JSB14", "14", True)])
        self.assertTrue(await self.read_state(page))
        page.reload.assert_awaited_once_with(wait_until="domcontentloaded")

    async def test_optimistic_dom_state_is_rejected_when_reload_is_unchecked(self):
        page = FakePage([report_row("VT-JSB14", "14", False)])
        self.assertFalse(await self.read_state(page))

    async def test_duplicate_class_and_lesson_fail_closed(self):
        page = FakePage(
            [
                report_row("VT-JSB14", "14", True),
                report_row("VT-JSB14", "14", True),
            ]
        )
        with self.assertRaises(RuntimeError):
            await self.read_state(page)

    async def test_week_readback_mismatch_fails_closed(self):
        page = FakePage([report_row("VT-JSB14", "14", True)])
        with (
            patch.object(
                bcnb_safety,
                "select_week_checked",
                AsyncMock(return_value=(26, 2026)),
            ),
            patch.object(
                bcnb_safety,
                "resolve_report_columns",
                AsyncMock(return_value=(0, 1, 2)),
            ),
        ):
            with self.assertRaises(RuntimeError):
                await bcnb_safety.verify_checkbox_persisted(
                    page,
                    class_code="VT-JSB14",
                    column_kind="report",
                    week=27,
                    year=2026,
                    lesson="14",
                )

    async def test_verify_checkbox_persisted_supports_teaching_2026_12_merged_13_columns(self):
        headers = [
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
        checkbox = AsyncMock()
        checkbox.count.return_value = 1
        checkbox.is_checked.return_value = True

        class _Row13:
            def __init__(self, cells, attrs):
                self._cells = cells
                self._attrs = attrs

            async def get_attribute(self, name):
                return self._attrs.get(name)

            def locator(self, _selector):
                cells = self._cells

                class _Cells:
                    async def all(self_inner):
                        return cells

                return _Cells()

        header_row = _Row13([FakeTextCell(h) for h in headers], {})
        data_row = _Row13(
            [
                FakeTextCell("1"),
                FakeTextCell("VT-ROB-ARMA15\nRobotics\n4 HS"),
                FakeTextCell("B14\n07/12"),
                FakeTextCell("LEC\nGV A"),
                FakeTextCell("4/4"),
                FakeTextCell("20:00 10/12/2026"),
                FakeCheckboxCell(checkbox),
                FakeTextCell("20:00 10/12/2026"),
                FakeCheckboxCell(checkbox),
                FakeTextCell("+ Ghi chú QC"),
                FakeTextCell("+ GV giải trình"),
                FakeTextCell("Đã hoàn thành nhận xét"),
                FakeTextCell(""),
            ],
            {
                "data-session-id": "8801",
                "data-class-code": "vt-rob-arma15",
                "data-session-num": "14",
            },
        )

        class _Page13:
            def __init__(self):
                self.reload = AsyncMock()

            def locator(self, selector):
                if selector != "table tr":
                    raise AssertionError(selector)

                class _Rows:
                    first = header_row

                    async def all(self_inner):
                        return [header_row, data_row]

                return _Rows()

        page = _Page13()
        with patch.object(
            bcnb_safety,
            "select_week_checked",
            AsyncMock(return_value=(50, 2026)),
        ):
            checked = await bcnb_safety.verify_checkbox_persisted(
                page,
                class_code="VT-ROB-ARMA15",
                column_kind="report",
                week=50,
                year=2026,
                lesson="14",
                class_date_iso="2026-12-07",
                session_id="8801",
            )
        self.assertTrue(checked)
        page.reload.assert_awaited_once_with(wait_until="domcontentloaded")

        # Blank/whitespace lesson must fail closed
        with patch.object(
            bcnb_safety,
            "select_week_checked",
            AsyncMock(return_value=(50, 2026)),
        ):
            with self.assertRaisesRegex(RuntimeError, "Số buổi"):
                await bcnb_safety.verify_checkbox_persisted(
                    page,
                    class_code="VT-ROB-ARMA15",
                    column_kind="report",
                    week=50,
                    year=2026,
                    lesson="   ",
                    class_date_iso="2026-12-07",
                    session_id="8801",
                )

        # verify_checker_note_persisted & read_checker_note_by_session reject blank/zero/date-only lessons
        with patch.object(
            bcnb_safety, "select_week_checked", AsyncMock(return_value=(50, 2026))
        ):
            for bad_lesson in ("", "   ", "0", "B0", "07/12"):
                with self.assertRaisesRegex(RuntimeError, "Số buổi"):
                    await bcnb_safety.verify_checker_note_persisted(
                        page,
                        class_code="VT-ROB-ARMA15",
                        week=50,
                        year=2026,
                        expected_note="[LMS] Thiếu xếp hạng",
                        lesson=bad_lesson,
                        class_date_iso="B14\n07/12",
                        session_id="8801",
                    )
            # Valid yearless merged class_date_iso ("B14\n07/12") resolves cleanly via ISO week
            ok_note, observed_note = await bcnb_safety.verify_checker_note_persisted(
                page,
                class_code="VT-ROB-ARMA15",
                week=50,
                year=2026,
                expected_note="",
                lesson="14",
                class_date_iso="B14\n07/12",
                session_id="8801",
            )
            self.assertTrue(ok_note)
            self.assertEqual(observed_note, "")

        for bad_lesson in ("", "   ", "0", "B0"):
            inspected, note_val = await bcnb_safety.read_checker_note_by_session(
                page,
                session_id="8801",
                class_code="VT-ROB-ARMA15",
                lesson=bad_lesson,
            )
            self.assertTrue(inspected)
            self.assertIsNone(note_val)


if __name__ == "__main__":
    unittest.main()
