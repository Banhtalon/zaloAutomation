import unittest
from unittest.mock import AsyncMock, patch

from googleform_autosubmit.form_submitter import (
    CaptchaDetectedError,
    FormSubmitter,
    SubmissionOutcomeUnknownError,
)


class BrokenPage:
    def locator(self, _selector):
        raise RuntimeError("selector changed")


class FormSubmitterTests(unittest.IsolatedAsyncioTestCase):
    async def test_fill_failure_is_not_swallowed(self):
        submitter = FormSubmitter({})
        with self.assertRaises(RuntimeError):
            await submitter.fill_field(
                BrokenPage(),
                "Tên của em là?",
                {"type": "text", "value": "Student"},
            )

    async def test_unknown_field_type_is_rejected(self):
        class VisibleContainer:
            @property
            def first(self):
                return self

            def filter(self, **_kwargs):
                return self

            async def count(self):
                return 1

            async def is_visible(self):
                return True

            async def scroll_into_view_if_needed(self):
                return None

        class Page:
            def locator(self, _selector):
                return VisibleContainer()

        submitter = FormSubmitter({})
        with self.assertRaises(RuntimeError):
            await submitter.fill_field(
                Page(), "Question", {"type": "unsupported", "value": "x"}
            )

    async def test_user_text_is_passed_as_filter_data_not_selector_syntax(self):
        class Locator:
            def __init__(self):
                self.filter_values = []
                self.filled = []

            @property
            def first(self):
                return self

            def filter(self, *, has_text):
                self.filter_values.append(has_text)
                return self

            async def count(self):
                return 1

            async def is_visible(self):
                return True

            async def scroll_into_view_if_needed(self):
                return None

            def locator(self, _selector):
                return self

            async def fill(self, value):
                self.filled.append(value)

        class Page:
            def __init__(self):
                self.selectors = []
                self.root = Locator()

            def locator(self, selector):
                self.selectors.append(selector)
                return self.root

        question = "Question ' ] //div[@role='button']"
        page = Page()
        await FormSubmitter({}).fill_field(
            page,
            question,
            {"type": "text", "value": "safe value"},
        )
        self.assertEqual(page.selectors, ["div[role='listitem']"])
        self.assertEqual(page.root.filter_values, [question])
        self.assertEqual(page.root.filled, ["safe value"])

    async def test_radio_uses_exact_accessible_name_and_verifies_checked_state(self):
        class Radio:
            def __init__(self):
                self.clicked = False

            async def count(self):
                return 1

            async def scroll_into_view_if_needed(self):
                return None

            async def click(self):
                self.clicked = True

            async def get_attribute(self, name):
                self.assert_name = name
                return "true"

        class Container:
            def __init__(self):
                self.radio = Radio()
                self.role_calls = []

            @property
            def first(self):
                return self

            def filter(self, **_kwargs):
                return self

            async def count(self):
                return 1

            async def is_visible(self):
                return True

            async def scroll_into_view_if_needed(self):
                return None

            def get_by_role(self, role, **kwargs):
                self.role_calls.append((role, kwargs))
                return self.radio

        class Page:
            def __init__(self):
                self.container = Container()

            def locator(self, _selector):
                return self.container

        page = Page()
        await FormSubmitter({}).fill_field(
            page,
            "Mã cơ sở của em là?",
            {"type": "radio", "value": "VT"},
        )

        self.assertEqual(
            page.container.role_calls,
            [("radio", {"name": "VT", "exact": True})],
        )
        self.assertTrue(page.container.radio.clicked)
        self.assertEqual(page.container.radio.assert_name, "aria-checked")

    async def test_radio_waits_for_delayed_checked_state(self):
        class Radio:
            def __init__(self):
                self.click_calls = 0
                self.attribute_values = iter(["false", "false", "true"])
                self.attribute_calls = 0

            async def count(self):
                return 1

            async def scroll_into_view_if_needed(self):
                return None

            async def click(self):
                self.click_calls += 1

            async def get_attribute(self, name):
                self.attribute_calls += 1
                if name != "aria-checked":
                    raise AssertionError(f"Unexpected attribute: {name}")
                return next(self.attribute_values)

        class Container:
            def __init__(self):
                self.radio = Radio()
                self.role_calls = []

            @property
            def first(self):
                return self

            def filter(self, **_kwargs):
                return self

            async def count(self):
                return 1

            async def is_visible(self):
                return True

            async def scroll_into_view_if_needed(self):
                return None

            def get_by_role(self, role, **kwargs):
                self.role_calls.append((role, kwargs))
                return self.radio

        class Page:
            def __init__(self):
                self.container = Container()

            def locator(self, _selector):
                return self.container

        page = Page()
        with patch(
            "asyncio.sleep",
            new=AsyncMock(),
        ) as mocked_sleep:
            await FormSubmitter({}).fill_field(
                page,
                "Campus question",
                {"type": "radio", "value": "VT"},
            )

        self.assertEqual(
            page.container.role_calls,
            [("radio", {"name": "VT", "exact": True})],
        )
        self.assertEqual(page.container.radio.click_calls, 1)
        self.assertEqual(page.container.radio.attribute_calls, 3)
        self.assertEqual(mocked_sleep.await_count, 2)

    async def test_radio_that_does_not_become_checked_is_rejected(self):
        class Radio:
            def __init__(self):
                self.click_calls = 0

            async def count(self):
                return 1

            async def scroll_into_view_if_needed(self):
                return None

            async def click(self):
                self.click_calls += 1

            async def get_attribute(self, _name):
                return "false"

        class Container:
            def __init__(self):
                self.radio = Radio()

            @property
            def first(self):
                return self

            def filter(self, **_kwargs):
                return self

            async def count(self):
                return 1

            async def is_visible(self):
                return True

            async def scroll_into_view_if_needed(self):
                return None

            def get_by_role(self, _role, **_kwargs):
                return self.radio

        class Page:
            def __init__(self):
                self.container = Container()

            def locator(self, _selector):
                return self.container

        page = Page()
        with patch(
            "asyncio.sleep",
            new=AsyncMock(),
        ):
            with self.assertRaisesRegex(RuntimeError, "Không thể điền câu hỏi"):
                await FormSubmitter({}).fill_field(
                    page,
                    "Mã cơ sở của em là?",
                    {"type": "radio", "value": "VT"},
                )

        self.assertEqual(
            page.container.radio.click_calls,
            2,
            "Radio retry must be bounded to one retry after the initial click",
        )

    async def test_missing_post_submit_confirmation_has_unknown_outcome_type(self):
        class Locator:
            @property
            def first(self):
                return self

            def filter(self, **_kwargs):
                return self

            async def count(self):
                return 1

            async def is_visible(self):
                return True

            async def scroll_into_view_if_needed(self, **_kwargs):
                return None

            async def click(self, **_kwargs):
                return None

            async def wait_for(self, **_kwargs):
                raise RuntimeError("confirmation missing")

        class Page:
            def __init__(self):
                self.wait_for_url_calls = 0

            async def goto(self, *_args, **_kwargs):
                return None

            def locator(self, _selector):
                return Locator()

            async def wait_for_url(self, *_args, **_kwargs):
                self.wait_for_url_calls += 1
                raise RuntimeError("url did not change")

            def get_by_text(self, _pattern):
                return Locator()

        page = Page()
        submitter = FormSubmitter({}, execution_mode="production")
        submitter.check_captcha = AsyncMock()
        submitter.fill_field = AsyncMock()
        with self.assertRaises(SubmissionOutcomeUnknownError):
            await submitter._execute_submission(page, "Student", "VT-CODE")
        self.assertEqual(page.wait_for_url_calls, 0)

    async def test_confirmation_dom_is_required_and_url_is_not_consulted(self):
        class Locator:
            def __init__(self, *, confirmation=False):
                self.confirmation = confirmation
                self.click_calls = []

            @property
            def first(self):
                return self

            def filter(self, **_kwargs):
                return self

            async def count(self):
                return 1

            async def is_visible(self):
                return True

            async def scroll_into_view_if_needed(self, **_kwargs):
                return None

            async def click(self, **kwargs):
                self.click_calls.append(kwargs)

            async def wait_for(self, **_kwargs):
                if not self.confirmation:
                    raise RuntimeError("not a confirmation")

        class Page:
            def __init__(self):
                self.submit = Locator()
                self.confirmation = Locator(confirmation=True)

            async def goto(self, *_args, **_kwargs):
                return None

            def locator(self, _selector):
                return self.submit

            async def wait_for_url(self, *_args, **_kwargs):
                raise AssertionError("URL must not be used as submission proof")

            def get_by_text(self, _pattern):
                return self.confirmation

        page = Page()
        submitter = FormSubmitter({}, execution_mode="production")
        submitter.check_captcha = AsyncMock()
        submitter.fill_field = AsyncMock()

        await submitter._execute_submission(page, "Student", "VT-CODE")

        self.assertEqual(len(page.submit.click_calls), 2)
        self.assertTrue(page.submit.click_calls[0]["trial"])
        self.assertNotIn("trial", page.submit.click_calls[1])

    async def test_dry_run_never_looks_for_or_clicks_submit(self):
        class Page:
            async def goto(self, *_args, **_kwargs):
                return None

            def locator(self, _selector):
                raise AssertionError("dry-run must not locate the submit button")

        submitter = FormSubmitter({}, execution_mode="dry-run")
        submitter.check_captcha = AsyncMock()
        submitter.fill_field = AsyncMock()

        await submitter._execute_submission(Page(), "Student", "VT-CODE")

    async def test_select_dropdown_field_type(self):
        class Listbox:
            def __init__(self):
                self.clicked = False

            @property
            def first(self):
                return self

            async def count(self):
                return 1

            async def scroll_into_view_if_needed(self):
                return None

            async def click(self):
                self.clicked = True

        class Option:
            def __init__(self):
                self.clicked = False

            @property
            def first(self):
                return self

            async def count(self):
                return 1

            async def scroll_into_view_if_needed(self):
                return None

            async def click(self):
                self.clicked = True

            async def wait_for(self, **_kwargs):
                return None

        class Container:
            def __init__(self):
                self.listbox = Listbox()

            @property
            def first(self):
                return self

            def filter(self, **_kwargs):
                return self

            async def count(self):
                return 1

            async def is_visible(self):
                return True

            async def scroll_into_view_if_needed(self):
                return None

            def locator(self, _selector):
                return self.listbox

        class Page:
            def __init__(self):
                self.container = Container()
                self.option = Option()
                self.role_calls = []

            def locator(self, _selector):
                return self.container

            def get_by_role(self, role, **kwargs):
                self.role_calls.append((role, kwargs))
                return self.option

        page = Page()
        submitter = FormSubmitter({})
        await submitter.fill_field(
            page,
            "Cơ sở trường MindX mà em đang học",
            {"type": "select", "value": "Vũng Tàu - 205A Lê Hồng Phong"},
        )

        self.assertTrue(page.container.listbox.clicked)
        self.assertTrue(page.option.clicked)
        self.assertEqual(
            page.role_calls,
            [("option", {"name": "Vũng Tàu - 205A Lê Hồng Phong", "exact": True})],
        )

    async def test_submit_form_and_screenshot_error_logs_never_leak_student_name(self):
        from unittest.mock import Mock
        import googleform_autosubmit.form_submitter as fs_mod

        secret_name = "StudentSecretName"
        button = Mock()
        button.first = button
        button.filter.return_value = button
        button.count = AsyncMock(return_value=1)
        button.is_visible = AsyncMock(return_value=True)
        button.scroll_into_view_if_needed = AsyncMock()
        button.click = AsyncMock(
            side_effect=RuntimeError(
                f"Locator.click: Call log: <div>{secret_name}</div> intercepts pointer events"
            )
        )
        page = Mock()
        page.goto = AsyncMock()
        page.locator.return_value = button
        page.screenshot = AsyncMock(return_value=b"not-a-valid-png")
        context = Mock()
        context.new_page = AsyncMock(return_value=page)
        context.close = AsyncMock()
        browser = Mock()
        browser.new_context = AsyncMock(return_value=context)

        submitter = FormSubmitter({}, execution_mode="production")
        with (
            patch.object(submitter, "fill_field", new_callable=AsyncMock),
            patch.object(submitter, "check_captcha", new_callable=AsyncMock),
            patch.object(fs_mod.logger, "error") as mock_err,
            patch.object(fs_mod.logger, "warning") as mock_warn,
        ):
            with self.assertRaises(RuntimeError):
                await submitter.submit_form(secret_name, "VT-CODE", browser=browser)
            for call in mock_err.call_args_list + mock_warn.call_args_list:
                self.assertNotIn(secret_name, str(call))

    async def test_pre_submit_retries_transient_goto_errors_with_bounded_backoff(self):
        import googleform_autosubmit.form_submitter as fs_mod

        class Page:
            def __init__(self):
                self.goto_calls = 0

            async def goto(self, *_args, **_kwargs):
                self.goto_calls += 1
                if self.goto_calls == 1:
                    raise RuntimeError(
                        "Page.goto: net::ERR_NETWORK_ACCESS_DENIED\n"
                        "Call log:\n  - navigating to form"
                    )
                if self.goto_calls == 2:
                    raise RuntimeError(
                        "Page.goto: net::ERR_CONNECTION_RESET\n"
                        "Call log:\n  - navigating to form"
                    )
                return None

        page = Page()
        submitter = FormSubmitter({}, execution_mode="dry-run")
        submitter.check_captcha = AsyncMock()
        submitter.fill_field = AsyncMock()
        with (
            patch("googleform_autosubmit.form_submitter.asyncio.sleep", new=AsyncMock()) as mocked_sleep,
            patch.object(fs_mod.logger, "warning") as mock_warn,
        ):
            await submitter._execute_submission(page, "Nguyễn Văn An", "VT-CODE")

        self.assertEqual(page.goto_calls, 3)
        self.assertEqual(
            [call.args[0] for call in mocked_sleep.await_args_list],
            [1.0, 2.0],
        )
        self.assertEqual(submitter.check_captcha.await_count, 1)
        self.assertEqual(submitter.fill_field.await_count, 2)
        self.assertEqual(mock_warn.call_count, 2)
        for call in mock_warn.call_args_list:
            text = str(call)
            self.assertNotIn("Nguyễn", text)
            self.assertNotIn("Call log:", text)

    async def test_pre_submit_exhausts_retry_budget_after_three_attempts(self):
        class Page:
            def __init__(self):
                self.goto_calls = 0

            async def goto(self, *_args, **_kwargs):
                self.goto_calls += 1
                raise RuntimeError("Page.goto: net::ERR_CONNECTION_RESET")

        page = Page()
        submitter = FormSubmitter({}, execution_mode="dry-run")
        submitter.check_captcha = AsyncMock()
        submitter.fill_field = AsyncMock()
        with patch("googleform_autosubmit.form_submitter.asyncio.sleep", new=AsyncMock()) as mocked_sleep:
            with self.assertRaisesRegex(RuntimeError, "ERR_CONNECTION_RESET"):
                await submitter._execute_submission(page, "Student", "VT-CODE")

        self.assertEqual(page.goto_calls, 3)
        self.assertEqual(
            [call.args[0] for call in mocked_sleep.await_args_list],
            [1.0, 2.0],
        )

    async def test_pre_submit_never_retries_captcha_detected_error(self):
        class Page:
            def __init__(self):
                self.goto_calls = 0

            async def goto(self, *_args, **_kwargs):
                self.goto_calls += 1
                return None

        page = Page()
        submitter = FormSubmitter({}, execution_mode="dry-run")
        submitter.check_captcha = AsyncMock(
            side_effect=CaptchaDetectedError("Đã phát hiện reCAPTCHA.")
        )
        submitter.fill_field = AsyncMock()
        with patch("googleform_autosubmit.form_submitter.asyncio.sleep", new=AsyncMock()) as mocked_sleep:
            with self.assertRaises(CaptchaDetectedError):
                await submitter._execute_submission(page, "Student", "VT-CODE")

        self.assertEqual(page.goto_calls, 1)
        self.assertEqual(mocked_sleep.await_count, 0)
        self.assertEqual(submitter.fill_field.await_count, 0)

    async def test_pre_submit_reloads_when_first_question_times_out_then_succeeds(self):
        class InputLocator:
            def __init__(self, page):
                self.page = page
                self.wait_calls = []
                self.fill_calls = []

            @property
            def first(self):
                return self

            async def wait_for(self, *, state="visible", timeout=None):
                self.wait_calls.append((state, timeout))

            async def fill(self, value, *, timeout=None):
                self.fill_calls.append((value, timeout))

        class ContainerLocator:
            def __init__(self, page, question_text):
                self.page = page
                self.question_text = question_text
                self.wait_calls = []
                self.input = InputLocator(page)

            @property
            def first(self):
                return self

            async def wait_for(self, *, state="visible", timeout=None):
                self.wait_calls.append((state, timeout))
                if self.question_text == "Tên của em là?" and self.page.goto_calls == 1:
                    raise TimeoutError(
                        "Locator.wait_for: Timeout 12000ms exceeded.\n"
                        "Call log:\n  - waiting for locator('listitem')"
                    )

            async def count(self):
                return 1

            async def is_visible(self):
                return True

            async def scroll_into_view_if_needed(self, *, timeout=None):
                return None

            def locator(self, selector):
                if "listbox" in selector:
                    class Empty:
                        async def count(self):
                            return 0
                    return Empty()
                return self.input

        class ListitemRoot:
            def __init__(self, page):
                self.page = page

            def filter(self, *, has_text):
                container = self.page.containers.get(has_text)
                if container is None:
                    container = ContainerLocator(self.page, has_text)
                    self.page.containers[has_text] = container
                return container

        class Page:
            def __init__(self):
                self.goto_calls = 0
                self.containers = {}

            async def goto(self, *_args, **_kwargs):
                self.goto_calls += 1

            def locator(self, selector):
                if selector == "div[role='listitem']":
                    return ListitemRoot(self)
                if 'recaptcha' in selector:
                    class NoCaptcha:
                        async def count(self):
                            return 0
                    return NoCaptcha()
                raise AssertionError(f"Unexpected selector: {selector}")

        page = Page()
        submitter = FormSubmitter({}, execution_mode="dry-run")
        with patch("googleform_autosubmit.form_submitter.asyncio.sleep", new=AsyncMock()) as mocked_sleep:
            await submitter._execute_submission(page, "Nguyễn Văn An", "VT-CODE")

        self.assertEqual(page.goto_calls, 2)
        self.assertEqual([call.args[0] for call in mocked_sleep.await_args_list], [1.0])
        first_q = page.containers["Tên của em là?"]
        self.assertEqual(len(first_q.wait_calls), 2)
        self.assertEqual(first_q.wait_calls[0], ("visible", 12000))
        self.assertEqual(first_q.input.wait_calls, [("visible", 12000)])
        self.assertEqual(first_q.input.fill_calls, [("Nguyễn Văn An", 12000)])
        second_q = page.containers["Mã lớp của em là?"]
        self.assertEqual(second_q.input.fill_calls, [("VT-CODE", 12000)])

    async def test_never_retries_after_first_question_succeeds(self):
        class Page:
            def __init__(self):
                self.goto_calls = 0

            async def goto(self, *_args, **_kwargs):
                self.goto_calls += 1

        page = Page()
        submitter = FormSubmitter({}, execution_mode="dry-run")
        submitter.check_captcha = AsyncMock()
        submitter.fill_field = AsyncMock(
            side_effect=[None, RuntimeError("Không thể điền câu hỏi [Mã lớp của em là?]: boom")]
        )
        with patch("googleform_autosubmit.form_submitter.asyncio.sleep", new=AsyncMock()) as mocked_sleep:
            with self.assertRaisesRegex(RuntimeError, "Mã lớp của em là"):
                await submitter._execute_submission(page, "Student", "VT-CODE")

        self.assertEqual(page.goto_calls, 1)
        self.assertEqual(mocked_sleep.await_count, 0)

    async def test_fill_field_preserves_sanitized_root_cause_and_scrubs_name_pii(self):
        import googleform_autosubmit.form_submitter as fs_mod

        class FailingInput:
            @property
            def first(self):
                return self

            async def fill(self, _value):
                raise TimeoutError(
                    'Locator.fill: Timeout 12000ms exceeded for "nguyễn văn an" / "Nguyễn  Văn  An"\n'
                    'Call log:\n  - filling "NGUYỄN VĂN AN"'
                )

        class Container:
            @property
            def first(self):
                return self

            def filter(self, **_kwargs):
                return self

            async def count(self):
                return 1

            async def is_visible(self):
                return True

            async def scroll_into_view_if_needed(self):
                return None

            def locator(self, selector):
                if "listbox" in selector:
                    class Empty:
                        async def count(self):
                            return 0
                    return Empty()
                return FailingInput()

        class Page:
            def locator(self, _selector):
                return Container()

        submitter = FormSubmitter({})
        with patch.object(fs_mod.logger, "error") as mock_err:
            with self.assertRaises(RuntimeError) as ctx:
                await submitter.fill_field(
                    Page(),
                    "Tên của em là?",
                    {"type": "text", "value": "  Nguyễn  Văn  An  "},
                )

        err_text = str(ctx.exception)
        self.assertTrue(err_text.startswith("Không thể điền câu hỏi [Tên của em là?]: "))
        self.assertIn("TimeoutError", err_text)
        self.assertIn("Timeout 12000ms exceeded", err_text)
        self.assertNotIn("Call log:", err_text)
        self.assertNotIn("\n", err_text)
        self.assertNotIn("nguyễn", err_text.casefold())
        self.assertIn("[REDACTED_STUDENT_NAME]", err_text)

        self.assertEqual(mock_err.call_count, 1)
        logged = str(mock_err.call_args_list[0])
        self.assertIn("Timeout 12000ms exceeded", logged)
        self.assertNotIn("Call log:", logged)
        self.assertNotIn("nguyễn", logged.casefold())

    async def test_first_question_minimal_mock_locator_without_timeout_kwargs(self):
        class MinimalLocator:
            def __init__(self):
                self.waited = 0
                self.scrolled = 0
                self.filled = []

            @property
            def first(self):
                return self

            def filter(self, **_kwargs):
                return self

            async def wait_for(self):
                self.waited += 1

            async def count(self):
                return 1

            async def is_visible(self):
                return True

            async def scroll_into_view_if_needed(self):
                self.scrolled += 1

            def locator(self, selector):
                if "listbox" in selector:
                    class Empty:
                        async def count(self):
                            return 0
                    return Empty()
                return self

            async def fill(self, value):
                self.filled.append(value)

        class Page:
            def __init__(self):
                self.loc = MinimalLocator()

            def locator(self, _selector):
                return self.loc

        page = Page()
        await FormSubmitter({}).fill_field(
            page,
            "Tên của em là?",
            {"type": "text", "value": "Student"},
        )
        self.assertEqual(page.loc.waited, 2)
        self.assertEqual(page.loc.scrolled, 1)
        self.assertEqual(page.loc.filled, ["Student"])

    async def test_later_question_failure_still_scrubs_student_name_and_never_retries_post_submit(self):
        import googleform_autosubmit.form_submitter as fs_mod

        secret_name = "Nguyễn Minh Anh"

        class ClassCodeInput:
            @property
            def first(self):
                return self

            async def fill(self, _value, **_kwargs):
                raise ValueError(
                    f'Input blocked near "{secret_name.lower()}" value'
                )

        class NameInput:
            @property
            def first(self):
                return self

            async def wait_for(self, **_kwargs):
                return None

            async def fill(self, _value, **_kwargs):
                return None

        class Container:
            def __init__(self, inp):
                self._inp = inp

            @property
            def first(self):
                return self

            async def wait_for(self, **_kwargs):
                return None

            async def count(self):
                return 1

            async def is_visible(self):
                return True

            async def scroll_into_view_if_needed(self, **_kwargs):
                return None

            def locator(self, selector):
                if "listbox" in selector:
                    class Empty:
                        async def count(self):
                            return 0
                    return Empty()
                return self._inp

        class ListRoot:
            def filter(self, *, has_text):
                if has_text == "Tên của em là?":
                    return Container(NameInput())
                return Container(ClassCodeInput())

        class Page:
            def __init__(self):
                self.goto_calls = 0

            async def goto(self, *_args, **_kwargs):
                self.goto_calls += 1

            def locator(self, selector):
                if selector == "div[role='listitem']":
                    return ListRoot()
                class Empty:
                    async def count(self):
                        return 0
                return Empty()

        page = Page()
        submitter = FormSubmitter({}, execution_mode="dry-run")
        with patch.object(fs_mod.logger, "error") as mock_err:
            with self.assertRaises(RuntimeError) as ctx:
                await submitter._execute_submission(page, secret_name, "VT-CODE")

        self.assertEqual(page.goto_calls, 1)
        self.assertNotIn("nguyễn", str(ctx.exception).casefold())
        self.assertIn("ValueError", str(ctx.exception))
        self.assertIn("[REDACTED_STUDENT_NAME]", str(ctx.exception))
        for call in mock_err.call_args_list:
            self.assertNotIn("nguyễn", str(call).casefold())

    async def test_post_submit_confirmation_timeout_never_retries_goto_or_click(self):
        class SubmitLocator:
            def __init__(self):
                self.clicks = 0

            @property
            def first(self):
                return self

            def filter(self, **_kwargs):
                return self

            async def count(self):
                return 1

            async def is_visible(self):
                return True

            async def scroll_into_view_if_needed(self, **_kwargs):
                return None

            async def click(self, **_kwargs):
                self.clicks += 1

            async def wait_for(self, **_kwargs):
                raise TimeoutError("Locator.wait_for: Timeout 10000ms exceeded")

        class Page:
            def __init__(self):
                self.goto_calls = 0
                self.loc = SubmitLocator()

            async def goto(self, *_args, **_kwargs):
                self.goto_calls += 1

            def locator(self, _selector):
                return self.loc

            def get_by_text(self, _pattern):
                return self.loc

        page = Page()
        submitter = FormSubmitter({}, execution_mode="production")
        submitter.check_captcha = AsyncMock()
        submitter.fill_field = AsyncMock()
        with patch("googleform_autosubmit.form_submitter.asyncio.sleep", new=AsyncMock()) as mocked_sleep:
            with self.assertRaises(SubmissionOutcomeUnknownError):
                await submitter._execute_submission(page, "Student", "VT-CODE")

        self.assertEqual(page.goto_calls, 1)
        self.assertEqual(page.loc.clicks, 2)  # 1 trial + 1 actual submit click, zero retry
        self.assertEqual(mocked_sleep.await_count, 0)


if __name__ == "__main__":
    unittest.main()
