import unittest
from unittest.mock import patch

from services import bcnb_safety


class FakeWeekPage:
    def __init__(self):
        self.evaluate_calls = []

    async def wait_for_selector(self, _selector, *, timeout):
        self.timeout = timeout

    async def evaluate(self, script, args=None):
        self.evaluate_calls.append(script)
        if args is not None:
            return True
        return {"week": 30, "year": 2026}

    async def wait_for_load_state(self, _state, *, timeout):
        self.timeout = timeout


class CurrentWeekPage(FakeWeekPage):
    async def evaluate(self, script, args=None):
        self.evaluate_calls.append(script)
        if args is not None:
            return True
        return {
            "selectedWeek": 33,
            "selectedYear": 2026,
            "currentWeek": 33,
            "currentYear": 2026,
        }


class NoticeLocator:
    def __init__(self, *, count=1, text="Tuần bạn đang xem có thể có buổi học chưa diễn ra. Đã hiểu", confirm_count=1, wait_error=None):
        self._count = count
        self._text = text
        self._confirm_count = confirm_count
        self._wait_error = wait_error
        self.clicked = False

    @property
    def first(self):
        return self

    async def count(self):
        return self._count

    async def inner_text(self):
        return self._text

    def locator(self, _selector):
        return NoticeConfirm(self, self._confirm_count)

    async def wait_for(self, *, state, timeout):
        if self._wait_error:
            raise self._wait_error


class NoticeConfirm:
    def __init__(self, notice, count):
        self.notice = notice
        self._count = count

    @property
    def first(self):
        return self

    async def count(self):
        return self._count

    async def click(self):
        self.notice.clicked = True


class NoticePage:
    def __init__(self, notice):
        self.notice = notice

    def locator(self, _selector):
        return self.notice


class BcnbWeekSelectorTests(unittest.IsolatedAsyncioTestCase):
    async def test_accepts_current_bcnb_filter_button_label(self):
        page = FakeWeekPage()

        result = await bcnb_safety.select_week_checked(page, 30, 2026)

        self.assertEqual(result, (30, 2026))
        self.assertIn("lọc lịch", page.evaluate_calls[0].lower())
        self.assertIn("xem", page.evaluate_calls[0].lower())

    async def test_accepts_single_submit_of_week_year_form(self):
        page = FakeWeekPage()

        await bcnb_safety.select_week_checked(page, 30, 2026)

        script = page.evaluate_calls[0]
        self.assertIn("weekInput.form === yearInput.form", script)
        self.assertIn("formSubmits.length === 1", script)

    async def test_last_week_uses_business_clock_not_host_clock(self):
        seen = {}

        async def fake_select(_page, week, year):
            seen.update(week=week, year=year)
            return week, year

        with patch.object(bcnb_safety, "previous_business_week", return_value=(52, 2023)):
            with patch.object(bcnb_safety, "select_week_checked", new=fake_select):
                result = await bcnb_safety.select_last_week_checked(FakeWeekPage())

        self.assertEqual(result, (52, 2023))
        self.assertEqual(seen, {"week": 52, "year": 2023})

    async def test_reads_current_period_from_bcnb_page(self):
        page = CurrentWeekPage()
        result = await bcnb_safety.read_current_week_checked(page)
        self.assertEqual(result, (33, 2026))
        script = page.evaluate_calls[0]
        self.assertIn(".join('\\n')", script)
        self.assertIn("new RegExp(String.raw`", script)

    async def test_current_period_validation_is_fail_closed(self):
        for values, message in (
            ({"currentWeek": None, "currentYear": 2026, "selectedWeek": 33, "selectedYear": 2026}, "không cung cấp"),
            ({"currentWeek": 33, "currentYear": 2026, "selectedWeek": 32, "selectedYear": 2026}, "không đúng"),
            ({"currentWeek": 54, "currentYear": 2026, "selectedWeek": 54, "selectedYear": 2026}, "không hợp lệ"),
        ):
            page = CurrentWeekPage()
            page.evaluate = lambda script, args=None, values=values: _evaluate_current(page, script, args, values)
            with self.assertRaisesRegex(RuntimeError, message):
                await bcnb_safety.read_current_week_checked(page)

    async def test_dismisses_only_known_current_week_notice(self):
        notice = NoticeLocator(wait_error=bcnb_safety.PlaywrightTimeoutError("hidden timeout"))
        self.assertTrue(await bcnb_safety.dismiss_current_week_notice(NoticePage(notice)))
        self.assertTrue(notice.clicked)
        self.assertFalse(
            await bcnb_safety.dismiss_current_week_notice(
                NoticePage(NoticeLocator(text="Một thông báo khác"))
            )
        )
        self.assertFalse(await bcnb_safety.dismiss_current_week_notice(FakeWeekPage()))

    async def test_reads_current_period_from_teaching_2026_12_notice_without_current_week_var(self):
        class _Teaching202612Page(FakeWeekPage):
            def __init__(self, payloads):
                super().__init__()
                self._payloads = list(payloads)
                self.goto_urls = []
                self.clicked_reset = False

            def locator(self, selector):
                page_self = self

                class _ResetLoc:
                    @property
                    def first(self_inner):
                        return self_inner

                    async def count(self_inner):
                        return 1 if "Tuần này" in selector else 0

                    async def click(self_inner):
                        page_self.clicked_reset = True

                return _ResetLoc()

            async def goto(self, url, **_kwargs):
                self.goto_urls.append(url)

            async def evaluate(self, script, args=None):
                self.evaluate_calls.append(script)
                return self._payloads.pop(0)

        # Case 1: Already on current week with #currentWeekNotice matching selectedWeek/Year
        page_ok = _Teaching202612Page(
            [
                {
                    "selectedWeek": 50,
                    "selectedYear": 2026,
                    "serverWeek": 50,
                    "serverYear": 2026,
                    "currentWeek": None,
                    "currentYear": None,
                    "currentWeekNoticeText": "Đang xem Tuần 50 (07/12/2026 - 13/12/2026)",
                    "hasCurrentWeekLink": False,
                    "hasWeekQuery": False,
                    "cleanBaseUrl": "https://teachingmindx.top/check_nhanxet.php",
                }
            ]
        )
        self.assertEqual(await bcnb_safety.read_current_week_checked(page_ok), (50, 2026))
        self.assertFalse(page_ok.clicked_reset)

        # Case 2: Persistent session left on W49 -> clicks "Tuần này" and verifies W50
        page_reset = _Teaching202612Page(
            [
                {
                    "selectedWeek": 49,
                    "selectedYear": 2026,
                    "serverWeek": 49,
                    "serverYear": 2026,
                    "currentWeek": None,
                    "currentYear": None,
                    "currentWeekNoticeText": "",
                    "hasCurrentWeekLink": True,
                    "hasWeekQuery": True,
                    "cleanBaseUrl": "https://teachingmindx.top/check_nhanxet.php",
                },
                {
                    "selectedWeek": 50,
                    "selectedYear": 2026,
                    "serverWeek": 50,
                    "serverYear": 2026,
                    "currentWeek": None,
                    "currentYear": None,
                    "currentWeekNoticeText": "Đang xem Tuần 50 (07/12/2026 - 13/12/2026)",
                    "hasCurrentWeekLink": False,
                    "hasWeekQuery": False,
                    "cleanBaseUrl": "https://teachingmindx.top/check_nhanxet.php",
                },
            ]
        )
        self.assertEqual(
            await bcnb_safety.read_current_week_checked(page_reset), (50, 2026)
        )
        self.assertTrue(page_reset.clicked_reset)

        # Case 3: Missing #currentWeekNotice or mismatched week fails closed
        for bad_payload in (
            {
                "selectedWeek": 50,
                "selectedYear": 2026,
                "serverWeek": 50,
                "serverYear": 2026,
                "currentWeek": None,
                "currentYear": None,
                "currentWeekNoticeText": "",
                "hasCurrentWeekLink": False,
                "hasWeekQuery": False,
                "cleanBaseUrl": "https://teachingmindx.top/check_nhanxet.php",
            },
            {
                "selectedWeek": 49,
                "selectedYear": 2026,
                "serverWeek": 50,
                "serverYear": 2026,
                "currentWeek": None,
                "currentYear": None,
                "currentWeekNoticeText": "Đang xem Tuần 50 (07/12/2026 - 13/12/2026)",
                "hasCurrentWeekLink": False,
                "hasWeekQuery": False,
                "cleanBaseUrl": "https://teachingmindx.top/check_nhanxet.php",
            },
            # Impossible ISO W53/2025 must fail closed
            {
                "selectedWeek": 53,
                "selectedYear": 2025,
                "serverWeek": 53,
                "serverYear": 2025,
                "currentWeek": None,
                "currentYear": None,
                "currentWeekNoticeText": "Đang xem Tuần 53 (2025)",
                "hasCurrentWeekLink": False,
                "hasWeekQuery": False,
                "cleanBaseUrl": "https://teachingmindx.top/check_nhanxet.php",
            },
            # Boolean selectedWeek must fail closed
            {
                "selectedWeek": True,
                "selectedYear": 2026,
                "serverWeek": 1,
                "serverYear": 2026,
                "currentWeek": None,
                "currentYear": None,
                "currentWeekNoticeText": "Đang xem Tuần 1 (2026)",
                "hasCurrentWeekLink": False,
                "hasWeekQuery": False,
                "cleanBaseUrl": "https://teachingmindx.top/check_nhanxet.php",
            },
        ):
            page_bad = _Teaching202612Page([bad_payload])
            with self.assertRaisesRegex(RuntimeError, "không cung cấp"):
                await bcnb_safety.read_current_week_checked(page_bad)


async def _evaluate_current(page, script, args, values):
    page.evaluate_calls.append(script)
    return values


if __name__ == "__main__":
    unittest.main()
