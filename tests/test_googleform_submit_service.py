from contextlib import asynccontextmanager
import json
import unittest
from unittest.mock import AsyncMock, patch

from googleform_autosubmit.form_submitter import SubmissionOutcomeUnknownError
from services.external_gateways import ExternalGateways
import services.googleform_service as service


class FakeJobRepository:
    def __init__(self):
        self.updates = []

    async def update_job(self, job_id, **changes):
        self.updates.append({"job_id": job_id, **changes})

    async def ensure_not_cancelled(self, _job_id):
        return None

    async def is_cancel_requested(self, _job_id):
        return False


class FakeReportRepository:
    def __init__(self):
        self.submissions = []

    async def get_form_mapping_dict(self):
        return {"Question": {"type": "radio", "value": "Answer"}}

    async def add_form_submission(self, *args, **kwargs):
        self.submissions.append((args, kwargs))


class FakeAuditRepository:
    def __init__(self, *, existing=None):
        self.existing = existing
        self.completions = []

    async def record_intent(self, **kwargs):
        if self.existing:
            return self.existing, False
        return {"id": 7, "action_key": kwargs["action_key"], "outcome": "INTENDED"}, True

    async def complete_action(self, audit_id, **kwargs):
        self.completions.append((audit_id, kwargs))


class FakeFormBatch:
    def __init__(self, error=None):
        self.error = error
        self.calls = []

    async def submit_form(self, student_name, class_code):
        self.calls.append((student_name, class_code))
        if self.error:
            raise self.error


class FakeBrowserGateway:
    def __init__(self, batch):
        self.batch = batch
        self.enter_count = 0
        self.exit_count = 0

    @asynccontextmanager
    async def form_batch(self, *_args, **_kwargs):
        self.enter_count += 1
        try:
            yield self.batch
        finally:
            self.exit_count += 1


class GoogleFormSubmitServiceTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.original_job_repo = service.job_repo
        self.original_report_repo = service.report_repo
        self.original_audit_repo = service.audit_repo
        self.job_repo = FakeJobRepository()
        self.report_repo = FakeReportRepository()
        self.audit_repo = FakeAuditRepository()
        service.job_repo = self.job_repo
        service.report_repo = self.report_repo
        service.audit_repo = self.audit_repo

    def tearDown(self):
        service.job_repo = self.original_job_repo
        service.report_repo = self.original_report_repo
        service.audit_repo = self.original_audit_repo

    def external(self, batch):
        browser = FakeBrowserGateway(batch)
        return (
            ExternalGateways(
                browser=browser,
                lms_ocr=object(),
                student_ocr_factory=lambda: object(),
            ),
            browser,
        )

    async def test_ambiguous_confirmation_is_audited_unknown(self):
        batch = FakeFormBatch(
            SubmissionOutcomeUnknownError("confirmation missing")
        )
        external, browser = self.external(batch)
        with patch.object(service.asyncio, "sleep", AsyncMock()):
            await service._background_submit_forms(
                1,
                [{"name": "Student", "class_code": "vt-code"}],
                "batch-1",
                "production",
                external,
            )

        self.assertEqual(browser.enter_count, 1)
        self.assertEqual(browser.exit_count, 1)
        self.assertEqual(self.audit_repo.completions[0][1]["outcome"], "UNKNOWN")
        self.assertEqual(self.job_repo.updates[-1]["status"], "FAILED")
        outcomes = json.loads(self.job_repo.updates[-1]["results"])["outcomes"]
        self.assertEqual(outcomes[0]["outcome"], "UNKNOWN")
        self.assertEqual(self.report_repo.submissions[0][0][2], "Thất bại")

    async def test_verified_duplicate_is_not_submitted_again(self):
        self.audit_repo = FakeAuditRepository(
            existing={
                "id": 8,
                "action_key": "existing",
                "outcome": "VERIFIED",
            }
        )
        service.audit_repo = self.audit_repo
        batch = FakeFormBatch()
        external, _browser = self.external(batch)
        with patch.object(service.asyncio, "sleep", AsyncMock()):
            await service._background_submit_forms(
                2,
                [{"name": "Student", "class_code": "vt-code"}],
                "batch-2",
                "production",
                external,
            )

        self.assertEqual(batch.calls, [])
        self.assertEqual(self.job_repo.updates[-1]["status"], "SUCCESS")
        outcomes = json.loads(self.job_repo.updates[-1]["results"])["outcomes"]
        self.assertEqual(outcomes[0]["outcome"], "VERIFIED")
        self.assertEqual(self.audit_repo.completions, [])

    async def test_safe_failure_is_explicit_in_results_for_selective_retry(self):
        batch = FakeFormBatch(
            RuntimeError('fill("StudentSecretName") failed: radio was not checked')
        )
        external, _browser = self.external(batch)
        logged_messages = []
        with (
            patch.object(service.asyncio, "sleep", AsyncMock()),
            patch.object(
                service,
                "log_message",
                side_effect=lambda msg, *a, **k: logged_messages.append(str(msg)),
            ),
        ):
            await service._background_submit_forms(
                3,
                [{"name": "StudentSecretName", "class_code": "vt-code"}],
                "batch-3",
                "dry-run",
                external,
            )

        outcomes = json.loads(self.job_repo.updates[-1]["results"])["outcomes"]
        self.assertEqual(outcomes[0]["outcome"], "FAILED")
        self.assertFalse(outcomes[0]["success"])
        self.assertNotIn("StudentSecretName", outcomes[0]["error"])
        for msg in logged_messages:
            self.assertNotIn("StudentSecretName", msg)

    async def test_default_concurrency_limit_is_two_and_env_example_matches(self):
        import os
        from pathlib import Path
        import subprocess
        import sys

        repo_root = Path(__file__).resolve().parents[1]
        env_example = (repo_root / ".env.example").read_text(encoding="utf-8")
        self.assertIn("GOOGLE_FORM_CONCURRENCY_LIMIT=2", env_example)

        base_env = os.environ.copy()
        base_env.pop("GOOGLE_FORM_CONCURRENCY_LIMIT", None)
        out_default = subprocess.check_output(
            [
                sys.executable,
                "-c",
                "from googleform_autosubmit.config import Config; print(Config.CONCURRENCY_LIMIT)",
            ],
            cwd=str(repo_root),
            env=base_env,
            text=True,
        ).strip()
        self.assertEqual(out_default, "2")

        zero_env = {**base_env, "GOOGLE_FORM_CONCURRENCY_LIMIT": "0"}
        out_clamped = subprocess.check_output(
            [
                sys.executable,
                "-c",
                "from googleform_autosubmit.config import Config; print(Config.CONCURRENCY_LIMIT)",
            ],
            cwd=str(repo_root),
            env=zero_env,
            text=True,
        ).strip()
        self.assertEqual(out_clamped, "1")

    async def test_error_redacts_student_name_variants_and_includes_sanitized_cause(self):
        root_cause = TimeoutError(
            'Locator.fill: Timeout 12000ms exceeded for "nguyễn văn an" / "NGUYỄN   VĂN AN"\n'
            'Call log:\n  - filling "Nguyễn Văn An"'
        )
        wrapped = RuntimeError("Không thể điền câu hỏi [Tên của em là?]")
        wrapped.__cause__ = root_cause

        batch = FakeFormBatch(wrapped)
        external, _browser = self.external(batch)
        logged_messages = []
        with (
            patch.object(service.asyncio, "sleep", AsyncMock()),
            patch.object(
                service,
                "log_message",
                side_effect=lambda msg, *a, **k: logged_messages.append(str(msg)),
            ),
        ):
            await service._background_submit_forms(
                4,
                [{"name": "  Nguyễn   Văn  An ", "class_code": "vt-code"}],
                "batch-4",
                "dry-run",
                external,
            )

        outcomes = json.loads(self.job_repo.updates[-1]["results"])["outcomes"]
        err = outcomes[0]["error"]
        self.assertIn("Không thể điền câu hỏi [Tên của em là?]", err)
        self.assertIn("TimeoutError", err)
        self.assertIn("Timeout 12000ms exceeded", err)
        self.assertNotIn("Call log:", err)
        self.assertNotIn("nguyễn", err.casefold())
        self.assertIn("[REDACTED_STUDENT_NAME]", err)

        audit_err = self.audit_repo.completions[0][1]["error_message"]
        self.assertEqual(audit_err, err[:500])
        self.assertNotIn("nguyễn", audit_err.casefold())
        for msg in logged_messages:
            self.assertNotIn("nguyễn", msg.casefold())

    async def test_error_does_not_duplicate_cause_when_already_present(self):
        root_cause = TimeoutError("Locator.fill: Timeout 12000ms exceeded")
        wrapped = RuntimeError(
            "Không thể điền câu hỏi [Tên của em là?]: TimeoutError: Locator.fill: Timeout 12000ms exceeded"
        )
        wrapped.__cause__ = root_cause

        batch = FakeFormBatch(wrapped)
        external, _browser = self.external(batch)
        with patch.object(service.asyncio, "sleep", AsyncMock()):
            await service._background_submit_forms(
                5,
                [{"name": "Student", "class_code": "vt-code"}],
                "batch-5",
                "dry-run",
                external,
            )

        outcomes = json.loads(self.job_repo.updates[-1]["results"])["outcomes"]
        err = outcomes[0]["error"]
        self.assertEqual(err.count("Timeout 12000ms exceeded"), 1)

    async def test_single_student_and_duplicate_skip_trailing_rate_limit_sleep(self):
        # Single student: zero stagger sleep AND zero trailing RATE_LIMIT sleep
        batch = FakeFormBatch()
        external, _browser = self.external(batch)
        with (
            patch.object(service.Config, "CONCURRENCY_LIMIT", 2),
            patch.object(service.Config, "RATE_LIMIT", 5),
            patch.object(service.asyncio, "sleep", new=AsyncMock()) as mocked_sleep,
        ):
            await service._background_submit_forms(
                6,
                [{"name": "Student One", "class_code": "vt-code"}],
                "batch-6",
                "dry-run",
                external,
            )
        self.assertEqual(mocked_sleep.await_count, 0)

        # Duplicates with multiple students: no real submission attempted -> no RATE_LIMIT sleep
        self.audit_repo = FakeAuditRepository(
            existing={"id": 9, "action_key": "existing", "outcome": "VERIFIED"}
        )
        service.audit_repo = self.audit_repo
        batch2 = FakeFormBatch()
        external2, _browser2 = self.external(batch2)
        with (
            patch.object(service.Config, "CONCURRENCY_LIMIT", 2),
            patch.object(service.Config, "RATE_LIMIT", 5),
            patch.object(service.asyncio, "sleep", new=AsyncMock()) as mocked_sleep2,
        ):
            await service._background_submit_forms(
                7,
                [
                    {"name": "S1", "class_code": "vt-1"},
                    {"name": "S2", "class_code": "vt-1"},
                    {"name": "S3", "class_code": "vt-1"},
                ],
                "batch-7",
                "production",
                external2,
            )
        sleep_args = [call.args[0] for call in mocked_sleep2.await_args_list]
        self.assertNotIn(5, sleep_args)

    async def test_stagger_runs_before_semaphore_and_rate_limit_only_for_waiting_students(self):
        import asyncio

        class TrackingBatch:
            def __init__(self):
                self.active = 0
                self.max_active = 0
                self.calls = []

            async def submit_form(self, student_name, class_code):
                self.active += 1
                self.max_active = max(self.max_active, self.active)
                self.calls.append((student_name, class_code))
                await asyncio.sleep(0)
                self.active -= 1

        real_sleep = asyncio.sleep
        recorded_sleeps = []

        async def fake_sleep(delay):
            if delay > 0:
                recorded_sleeps.append(delay)
            await real_sleep(0)

        batch = TrackingBatch()
        external, _browser = self.external(batch)
        students = [
            {"name": f"Student {i}", "class_code": "vt-code"} for i in range(4)
        ]
        with (
            patch.object(service.Config, "CONCURRENCY_LIMIT", 2),
            patch.object(service.Config, "RATE_LIMIT", 5),
            patch.object(service.asyncio, "sleep", side_effect=fake_sleep),
        ):
            await service._background_submit_forms(
                8,
                students,
                "batch-8",
                "dry-run",
                external,
            )

        self.assertEqual(len(batch.calls), 4)
        self.assertLessEqual(batch.max_active, 2)
        # No linear idx * 1.5 sleep (3.0 or 4.5)
        self.assertNotIn(1.5, recorded_sleeps)
        self.assertNotIn(3.0, recorded_sleeps)
        self.assertNotIn(4.5, recorded_sleeps)
        # Rate limit (5) must NOT run for the final 2 students once all are acquired
        rate_limit_sleeps = [s for s in recorded_sleeps if s == 5]
        self.assertLessEqual(len(rate_limit_sleeps), 2)
        self.assertGreaterEqual(len(rate_limit_sleeps), 1)

    async def test_form_batch_bounds_browser_close_timeout_without_failing_batch(self):
        import asyncio
        import services.external_gateways as eg_mod
        from services.external_gateways import PlaywrightBrowserGateway

        class HangingBrowser:
            def __init__(self):
                self.close_started = False

            async def close(self):
                self.close_started = True
                await asyncio.Future()

        class FakeChromium:
            def __init__(self, browser):
                self.browser = browser

            async def launch(self, **_kwargs):
                return self.browser

        class FakePlaywright:
            def __init__(self, browser):
                self.chromium = FakeChromium(browser)

        browser = HangingBrowser()

        @asynccontextmanager
        async def fake_playwright_factory():
            yield FakePlaywright(browser)

        class DummySubmitter:
            def __init__(self, mapping, execution_mode=None):
                self.mapping = mapping
                self.execution_mode = execution_mode

            async def submit_form(self, student_name, class_code, browser=None):
                return None

        gateway = PlaywrightBrowserGateway(
            playwright_factory=fake_playwright_factory,
            form_submitter_factory=DummySubmitter,
        )

        real_wait_for = asyncio.wait_for
        observed_timeouts = []

        async def fast_wait_for(aw, timeout=None):
            observed_timeouts.append(timeout)
            return await real_wait_for(aw, timeout=0.02)

        with (
            patch.object(eg_mod.asyncio, "wait_for", side_effect=fast_wait_for),
            patch("logger_utils.logger.warning") as mock_warn,
        ):
            async def run_batch():
                async with gateway.form_batch({}, "dry-run", headless=True) as batch:
                    await batch.submit_form("StudentSecret", "VT-CODE")

            await real_wait_for(run_batch(), timeout=0.5)

        self.assertTrue(browser.close_started)
        self.assertIn(15.0, observed_timeouts)
        self.assertEqual(mock_warn.call_count, 1)
        self.assertNotIn("StudentSecret", str(mock_warn.call_args_list[0]))

    async def test_cancellation_during_pre_sem_stagger_marks_cancelled_without_submitting(self):
        import asyncio
        from repositories.job_repository import JobCancelledError

        class CancelOnSecondJobRepo(FakeJobRepository):
            def __init__(self):
                super().__init__()
                self.cancelled = False

            async def ensure_not_cancelled(self, _job_id):
                if self.cancelled:
                    raise JobCancelledError("Job đã dừng theo yêu cầu của người vận hành.")

            async def is_cancel_requested(self, _job_id):
                return self.cancelled

        cancel_repo = CancelOnSecondJobRepo()
        service.job_repo = cancel_repo
        batch = FakeFormBatch()
        external, _browser = self.external(batch)
        real_sleep = asyncio.sleep
        recorded_sleeps = []

        async def cancel_during_stagger(delay):
            recorded_sleeps.append(delay)
            cancel_repo.cancelled = True
            await real_sleep(0)

        with (
            patch.object(service.Config, "CONCURRENCY_LIMIT", 2),
            patch.object(service.Config, "RATE_LIMIT", 5),
            patch.object(service.asyncio, "sleep", side_effect=cancel_during_stagger),
        ):
            await service._background_submit_forms(
                9,
                [
                    {"name": "Student 0", "class_code": "vt-1"},
                    {"name": "Student 1", "class_code": "vt-1"},
                ],
                "batch-9",
                "dry-run",
                external,
            )

        self.assertEqual(batch.calls, [("Student 0", "vt-1")])
        self.assertEqual(self.job_repo.updates, [])
        self.assertEqual(cancel_repo.updates[-1]["status"], "PARTIAL_SUCCESS")
        outcomes = json.loads(cancel_repo.updates[-1]["results"])["outcomes"]
        self.assertEqual(outcomes[0]["outcome"], "DRY_RUN")
        self.assertEqual(outcomes[1]["outcome"], "CANCELLED_BEFORE_WRITE")
        self.assertNotIn(5, recorded_sleeps)

    async def test_immediate_validation_error_skips_rate_limit_sleep(self):
        batch = FakeFormBatch()
        external, _browser = self.external(batch)
        with (
            patch.object(service.Config, "CONCURRENCY_LIMIT", 1),
            patch.object(service.Config, "RATE_LIMIT", 5),
            patch.object(service.asyncio, "sleep", new=AsyncMock()) as mocked_sleep,
        ):
            await service._background_submit_forms(
                10,
                [
                    {"name": "", "class_code": "vt-1"},
                    {"name": "Valid Student", "class_code": "vt-1"},
                ],
                "batch-10",
                "dry-run",
                external,
            )

        # Student 0 fails validation before submit_form -> no RATE_LIMIT sleep;
        # Student 1 is the last student -> no trailing RATE_LIMIT sleep.
        self.assertEqual(mocked_sleep.await_count, 0)
        self.assertEqual(batch.calls, [("Valid Student", "vt-1")])


if __name__ == "__main__":
    unittest.main()
