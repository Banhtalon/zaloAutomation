"""Regression tests for Option A (DEC-065): Zalo-Only Mode via ZALO_LMS_CHECK_ENABLED."""

from __future__ import annotations

import asyncio
import json
import os
import tempfile
import unittest
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from fastapi import HTTPException

from api.job_routes import (
    get_job_status,
    get_job_targets,
    get_latest_active_job,
    get_latest_job,
    retry_terminal_job,
)
from api.lms_routes import (
    LMSAnalyzeRequest,
    LMSConfirmRequest,
    LMSLegacyUploadRequest,
    api_lms_analyze,
    api_lms_confirm,
    api_lms_legacy_analyze,
)
from api.today_routes import sync_today_sessions
from api.workflow_routes import get_workflow_status, start_plan_and_lms_workflow
from api.zalo_routes import (
    admit_zalo_scan_job,
    get_weekly_summary,
    get_zalo_scan_plan,
    send_failed_csv_email_report,
)
from core.auth import AuthUser
from core.settings import AppSettings
from core.time_utils import BUSINESS_TIMEZONE, now_utc, utc_iso
from db import database
from googleform_autosubmit.config import Config
from repositories.audit_repository import AuditRepository
from repositories.evidence_repository import EvidenceRepository
from repositories.group_repository import GroupRepository
from repositories.job_repository import JobRepository
from repositories.lms_repository import LmsRepository
from repositories.report_repository import ReportRepository
from repositories.zalo_batch_repository import ZaloBatchRepository
from services.external_gateways import ExternalGateways
from services.lms_quality_service import _resolve_active_lms_ai_reviewer
from services.report_status import LMS_CHECK_DISABLED_STATUS
from services.runtime import WorkerRuntime
from services.today_ops_service import (
    _normalize_row_issues,
    build_today_overview,
    run_today_realtime_sync,
)
from services.weekly_workflow_service import (
    WORKFLOW_LMS_DISABLED_SKIP_DETAIL,
    WeeklyWorkflowCoordinator,
    resolve_smart_scan_plan,
)
from services.zalo_bcnb_service import (
    _collect_row_verifiable_auto_issues,
    update_bcnb_reports,
)
import services.zalo_parallel_service as parallel_service
from tests.test_api_routes_unit import FakeContainer as RouteFakeContainer
from tests.test_weekly_workflow import _insert_snapshot, _sample_snapshot_plan


TEACHING_AI_QC_NOTE = (
    "[Nhận xét Đánh giá chung]\n"
    "• Chưa có nhận xét Đánh giá chung (1 HS): Nguyen Van A.\n"
    "• Thiếu Điểm cần cải thiện (1 HS): Tran Thi B.\n"
    "- Chính tả Summary: tìm hiều -> tìm hiểu."
)


class _FakeCheckbox:
    def __init__(self, checked: bool = False) -> None:
        self._checked = checked
        self.clicked = False

    async def count(self) -> int:
        return 1

    async def is_checked(self) -> bool:
        return self._checked

    async def click(self) -> None:
        self.clicked = True
        self._checked = True


class _FakeCell:
    def __init__(self, checkbox: _FakeCheckbox | None = None) -> None:
        self._checkbox = checkbox

    def locator(self, _selector: str):
        cb = self._checkbox
        return SimpleNamespace(first=cb if cb is not None else _FakeCheckbox())


class _FakeSession:
    def __init__(self, pages: list[MagicMock] | None = None) -> None:
        self._pages = list(pages or [])
        self.created_pages: list[MagicMock] = []
        self.closed_pages: list[MagicMock] = []

    async def new_page(self) -> MagicMock:
        page = self._pages.pop(0) if self._pages else MagicMock()
        page.goto = AsyncMock()
        self.created_pages.append(page)
        return page

    async def close_page(self, page: MagicMock) -> None:
        self.closed_pages.append(page)


class _FakeBrowserGateway:
    def __init__(self, session: _FakeSession) -> None:
        self._session = session

    @asynccontextmanager
    async def persistent_session(self):
        yield self._session


class ZaloOnlyOptionAConfigAndGuardsTests(unittest.IsolatedAsyncioTestCase):
    def test_defaults_and_env_example_and_ai_reviewer_guard(self) -> None:
        self.assertFalse(Config.ZALO_LMS_CHECK_ENABLED)
        self.assertFalse(Config.LMS_AI_COMMENT_CHECK)

        settings = AppSettings.from_config()
        self.assertFalse(settings.zalo_lms_check_enabled)

        env_example = Path(".env.example").read_text(encoding="utf-8")
        self.assertIn("ZALO_LMS_CHECK_ENABLED=false", env_example)
        self.assertIn("LMS_AI_COMMENT_CHECK=false", env_example)

        # Default config disables auto-created AI reviewer even if GEMINI_API_KEY is present
        with (
            patch.dict(
                os.environ,
                {"GEMINI_API_KEY": "synthetic-key", "ZALO_QUALITY_ISOLATED": "0"},
                clear=False,
            ),
            patch.object(Config, "ZALO_LMS_CHECK_ENABLED", False),
            patch.object(Config, "LMS_AI_COMMENT_CHECK", True),
        ):
            self.assertIsNone(_resolve_active_lms_ai_reviewer(None))

        # Explicitly injected test double still returns as-is for unit tests
        injected = object()
        self.assertIs(_resolve_active_lms_ai_reviewer(injected), injected)

        # Symmetric env override: ZALO_LMS_CHECK_ENABLED=true + LMS_AI_COMMENT_CHECK=true
        # honors runtime env even when Config defaults are False
        sentinel_gw = object()
        with (
            patch.dict(
                os.environ,
                {
                    "GEMINI_API_KEY": "synthetic-key",
                    "ZALO_QUALITY_ISOLATED": "0",
                    "ZALO_LMS_CHECK_ENABLED": "true",
                    "LMS_AI_COMMENT_CHECK": "true",
                },
                clear=False,
            ),
            patch.object(Config, "ZALO_LMS_CHECK_ENABLED", False),
            patch.object(Config, "LMS_AI_COMMENT_CHECK", False),
            patch("services.lms_quality_service._DEFAULT_AI_REVIEWER", None),
            patch(
                "services.external_gateways.GeminiLmsCommentReviewerGateway",
                return_value=sentinel_gw,
            ),
        ):
            self.assertIs(_resolve_active_lms_ai_reviewer(None), sentinel_gw)

        with (
            patch.dict(
                os.environ,
                {
                    "GEMINI_API_KEY": "synthetic-key",
                    "ZALO_QUALITY_ISOLATED": "0",
                    "ZALO_LMS_CHECK_ENABLED": "false",
                    "LMS_AI_COMMENT_CHECK": "true",
                },
                clear=False,
            ),
            patch.object(Config, "ZALO_LMS_CHECK_ENABLED", True),
            patch.object(Config, "LMS_AI_COMMENT_CHECK", True),
        ):
            self.assertIsNone(_resolve_active_lms_ai_reviewer(None))

    async def test_all_lms_routes_return_409_when_disabled_with_zero_side_effects(self) -> None:
        container = RouteFakeContainer()
        container.settings.zalo_lms_check_enabled = False
        container.upload_store.save = AsyncMock(
            side_effect=AssertionError("must not save upload when LMS check disabled")
        )
        container.lms_repo = SimpleNamespace(
            consume_confirmation=AsyncMock(
                side_effect=AssertionError("must not consume confirmation when disabled")
            )
        )

        with self.assertRaises(HTTPException) as err_analyze:
            await api_lms_analyze(None, container)
        self.assertEqual(err_analyze.exception.status_code, 409)
        self.assertEqual(err_analyze.exception.detail["code"], "LMS_CHECK_DISABLED")

        with self.assertRaises(HTTPException) as err_analyze_upload:
            await api_lms_analyze(LMSAnalyzeRequest(upload_id="u-1"), container)
        self.assertEqual(err_analyze_upload.exception.status_code, 409)
        self.assertEqual(err_analyze_upload.exception.detail["code"], "LMS_CHECK_DISABLED")

        with self.assertRaises(HTTPException) as err_legacy:
            await api_lms_legacy_analyze(
                LMSLegacyUploadRequest(image_base64="data:image/png;base64,AAAA"),
                container,
            )
        self.assertEqual(err_legacy.exception.status_code, 409)
        self.assertEqual(err_legacy.exception.detail["code"], "LMS_CHECK_DISABLED")
        container.upload_store.save.assert_not_awaited()

        with self.assertRaises(HTTPException) as err_confirm:
            await api_lms_confirm(
                LMSConfirmRequest(analysis_job_id=10, confirmation_token="tok"),
                container,
            )
        self.assertEqual(err_confirm.exception.status_code, 409)
        self.assertEqual(err_confirm.exception.detail["code"], "LMS_CHECK_DISABLED")
        container.lms_repo.consume_confirmation.assert_not_awaited()
        self.assertEqual(container.job_repo.created, [])

    async def test_zalo_routes_expose_and_forward_lms_check_enabled_false(self) -> None:
        container = RouteFakeContainer()
        container.settings.zalo_lms_check_enabled = False

        plan_resp = await get_zalo_scan_plan(container)
        self.assertIs(plan_resp["lms_check_enabled"], False)

        container.group_repo.snapshot = None
        empty_plan_resp = await get_zalo_scan_plan(container)
        self.assertIs(empty_plan_resp["lms_check_enabled"], False)

        # Fresh snapshot -> admit_zalo_scan_job embeds lms_check_enabled=False into scan_plan
        container2 = RouteFakeContainer()
        container2.settings.zalo_lms_check_enabled = False
        await admit_zalo_scan_job(container2)
        created_job = container2.job_repo.created[0]
        self.assertIs(created_job[1]["scan_plan"]["lms_check_enabled"], False)

        # Weekly summary & email routes pass include_lms=False cleanly when supported
        captured_summary_calls: list[dict] = []
        captured_filter_calls: list[dict] = []
        captured_csv_calls: list[dict] = []
        captured_email_calls: list[dict] = []

        async def _fake_get_summary(
            *,
            week=None,
            year=None,
            job_id=None,
            execution_mode=None,
            include_dry_run=False,
            include_lms=True,
        ):
            captured_summary_calls.append({"include_lms": include_lms})
            return {
                "week": 48,
                "year": 2026,
                "execution_mode": "production",
                "is_dry_run": False,
                "rows": [{"class_code": "VT-A01", "is_failed": True}],
            }

        def _fake_filter(rows, *, include_lms=True):
            captured_filter_calls.append({"include_lms": include_lms})
            return list(rows)

        def _fake_csv(rows, *, is_dry_run=False, execution_mode_badge=None, include_lms=True):
            captured_csv_calls.append({"include_lms": include_lms})
            return "\ufeffMã lớp\r\nVT-A01\r\n"

        async def _fake_send_email(**kwargs):
            captured_email_calls.append({"include_lms": kwargs.get("include_lms")})
            return {"ok": True}

        fake_report_container = SimpleNamespace(
            settings=SimpleNamespace(zalo_lms_check_enabled=False),
            report_repo=SimpleNamespace(
                get_weekly_summary=_fake_get_summary,
                get_active_mutation_jobs_for_week=AsyncMock(return_value=[]),
            ),
            audit_repo=None,
        )
        with (
            patch("api.zalo_routes.filter_failed_weekly_summary_rows", _fake_filter),
            patch("api.zalo_routes.build_weekly_summary_csv", _fake_csv),
            patch("api.zalo_routes.send_failed_classes_report_email", _fake_send_email),
        ):
            summary_json = await get_weekly_summary(
                week=48, year=2026, failed_only=True, container=fake_report_container
            )
            self.assertIs(summary_json["lms_check_enabled"], False)

            csv_resp = await get_weekly_summary(
                week=48, year=2026, format="csv", container=fake_report_container
            )
            self.assertEqual(csv_resp.status_code, 200)

            email_resp = await send_failed_csv_email_report(
                week=48, year=2026, container=fake_report_container
            )
            self.assertTrue(email_resp["ok"])

        self.assertEqual(captured_summary_calls, [{"include_lms": False}] * 3)
        self.assertEqual(captured_filter_calls, [{"include_lms": False}] * 2)
        self.assertEqual(captured_csv_calls, [{"include_lms": False}])
        self.assertEqual(captured_email_calls, [{"include_lms": False}])

        # Also works seamlessly with a legacy fake repo lacking include_lms param and key
        async def _legacy_get_summary(
            *, week=None, year=None, job_id=None, execution_mode=None, include_dry_run=False
        ):
            return {"week": week, "year": year, "rows": []}

        legacy_container = SimpleNamespace(
            settings=SimpleNamespace(zalo_lms_check_enabled=False),
            report_repo=SimpleNamespace(get_weekly_summary=_legacy_get_summary),
        )
        legacy_resp = await get_weekly_summary(week=48, year=2026, container=legacy_container)
        self.assertIs(legacy_resp["lms_check_enabled"], False)

    async def test_job_routes_strip_teaching_ai_qc_pii_fix_is_failed_and_block_lms_retry(
        self,
    ) -> None:
        raw_item = {
            "group": "VT-DONE01",
            "class_code": "VT-DONE01",
            "lesson": "5",
            "status": "✅ Đã nộp – Có minh chứng",
            "evidence_state": "SUBMITTED_VERIFIED",
            "nx_zalo_checked": True,
            "nx_lms_checked": False,
            "lms_attendance": {"status": "MISSING_ATTENDANCE"},
            "qc_issue_note": f"{TEACHING_AI_QC_NOTE} | [Zalo] Sai ngày (05/12)",
            "planned_qc_issue_note": TEACHING_AI_QC_NOTE,
            "scan_target": {
                "week": 49,
                "year": 2026,
                "class_code": "VT-DONE01",
                "lesson": "5",
                "class_date_iso": "2026-12-06",
                "qc_issue_note": TEACHING_AI_QC_NOTE,
            },
        }
        stored_job = {
            "id": 901,
            "job_type": "ZALO_SCAN",
            "status": "SUCCESS",
            "mutates_external": False,
            "results": json.dumps(
                {
                    "items": [raw_item],
                    "today_items": [dict(raw_item)],
                    "updated_item": dict(raw_item),
                },
                ensure_ascii=False,
            ),
        }
        stored_targets = [
            {
                "id": 11,
                "class_code": "VT-DONE01",
                "lesson": "5",
                "class_date": "06/12/2026",
                "scan_status": "VERIFIED",
                "write_status": "VERIFIED",
                "qc_issue_note": TEACHING_AI_QC_NOTE,
                "result": dict(raw_item),
            }
        ]

        container = SimpleNamespace(
            settings=SimpleNamespace(
                bcnb_dry_run=True,
                zalo_lms_check_enabled=False,
                zalo_scan_concurrency=2,
            ),
            job_repo=SimpleNamespace(
                get_job=AsyncMock(return_value=stored_job),
                get_latest_job=AsyncMock(return_value=stored_job),
                get_job_record=AsyncMock(return_value={"request_payload": {"execution_mode": "dry-run"}}),
            ),
            zalo_batch_repo=SimpleNamespace(
                list_for_job=AsyncMock(return_value=stored_targets),
                summary=AsyncMock(return_value={"total": 1, "scan": {"VERIFIED": 1}, "write": {"VERIFIED": 1}}),
            ),
            dispatcher=SimpleNamespace(retry_job=AsyncMock(return_value=999)),
        )

        # 1. GET /api/jobs/{id}, /latest, /active/latest strip PII & classify DONE Zalo as not failed
        for resp in (
            await get_job_status(901, container),
            await get_latest_job(container),
            await get_latest_active_job(container),
        ):
            assert resp is not None
            dumped = json.dumps(resp, ensure_ascii=False)
            self.assertNotIn("Nguyen Van A", dumped)
            self.assertNotIn("Tran Thi B", dumped)
            self.assertNotIn("Nhận xét Đánh giá chung", dumped)
            self.assertNotIn("Chính tả Summary", dumped)
            parsed = json.loads(resp["results"])
            for bucket in (parsed["items"][0], parsed["today_items"][0], parsed["updated_item"]):
                self.assertEqual(bucket["qc_issue_note"], "[Zalo] Sai ngày (05/12)")
                self.assertEqual(bucket["planned_qc_issue_note"], "")
                self.assertEqual(bucket["scan_target"]["qc_issue_note"], "")
                self.assertFalse(bucket["is_failed"])
                self.assertEqual(bucket["lms_status"], LMS_CHECK_DISABLED_STATUS)
                self.assertTrue(bucket["lms_check_disabled"])

        # Original stored_job string was NOT mutated in place!
        self.assertIn("Nguyen Van A", stored_job["results"])

        # 2. GET /api/jobs/{id}/targets strips PII & sets Zalo-only is_failed=False + paused LMS status
        targets_resp = await get_job_targets(901, container)
        targets_dump = json.dumps(targets_resp, ensure_ascii=False)
        self.assertNotIn("Nguyen Van A", targets_dump)
        self.assertNotIn("Tran Thi B", targets_dump)
        self.assertNotIn("Nhận xét Đánh giá chung", targets_dump)
        t0 = targets_resp["targets"][0]
        self.assertFalse(t0["is_failed"])
        self.assertTrue(t0["lms_check_disabled"])
        self.assertFalse(t0["result"]["is_failed"])
        self.assertEqual(t0["result"]["lms_status"], LMS_CHECK_DISABLED_STATUS)
        self.assertEqual(t0["result"]["qc_issue_note"], "[Zalo] Sai ngày (05/12)")
        # Stored target dict was NOT mutated!
        self.assertIn("Nguyen Van A", stored_targets[0]["qc_issue_note"])

        # 3. When zalo_lms_check_enabled=True, LMS MISSING_ATTENDANCE fails row, while PII is STILL stripped!
        container.settings.zalo_lms_check_enabled = True
        enabled_job = await get_job_status(901, container)
        assert enabled_job is not None
        self.assertNotIn("Nguyen Van A", json.dumps(enabled_job, ensure_ascii=False))
        enabled_item = json.loads(enabled_job["results"])["items"][0]
        self.assertTrue(enabled_item["is_failed"])
        self.assertNotEqual(enabled_item["lms_status"], LMS_CHECK_DISABLED_STATUS)

        # 4. POST /api/jobs/{id}/retry blocks LMS_ANALYSIS & LMS_AUTOMATION with 409 when disabled
        container.settings.zalo_lms_check_enabled = False
        for blocked_type in ("LMS_ANALYSIS", "LMS_AUTOMATION"):
            container.job_repo.get_job = AsyncMock(
                return_value={"id": 55, "job_type": blocked_type, "status": "FAILED"}
            )
            container.dispatcher.retry_job.reset_mock()
            with self.assertRaises(HTTPException) as err_retry:
                await retry_terminal_job(55, container)
            self.assertEqual(err_retry.exception.status_code, 409)
            self.assertEqual(err_retry.exception.detail["code"], "LMS_CHECK_DISABLED")
            container.dispatcher.retry_job.assert_not_awaited()

        # Retrying a ZALO_SCAN job STILL succeeds when disabled
        container.job_repo.get_job = AsyncMock(
            return_value={"id": 56, "job_type": "ZALO_SCAN", "status": "FAILED"}
        )
        retry_ok = await retry_terminal_job(56, container)
        self.assertEqual(retry_ok["job_id"], 999)

        # Re-enabling ZALO_LMS_CHECK_ENABLED allows retrying LMS_ANALYSIS again
        container.settings.zalo_lms_check_enabled = True
        container.job_repo.get_job = AsyncMock(
            return_value={"id": 55, "job_type": "LMS_ANALYSIS", "status": "FAILED"}
        )
        retry_lms_ok = await retry_terminal_job(55, container)
        self.assertEqual(retry_lms_ok["job_id"], 999)

    def test_today_normalize_row_issues_drops_structured_lms_codes_when_disabled(self) -> None:
        row = {
            "quality_issues": [
                {"code": "LMS_QUALITY_FAIL", "text": "Thiếu nhận xét 2/5 HS", "severity": "FAIL"},
                {"code": "LMS_SPCK_MISSING", "text": "Chưa nộp bài cuối khóa", "severity": "FAIL"},
                {"code": "ZALO_REPORT_WRONG_DATE", "text": "[Zalo] Sai ngày (05/12)", "severity": "NOTE"},
            ],
            "lms_quality_issues": [
                {"code": "LMS_SUMMARY_NOTE", "text": "Chưa ghi nội dung bài", "severity": "NOTE"},
            ],
            "zalo_content_issues": [],
        }
        zalo_only = _normalize_row_issues(row, include_lms=False)
        self.assertEqual(len(zalo_only), 1)
        self.assertEqual(zalo_only[0]["code"], "ZALO_REPORT_WRONG_DATE")
        self.assertEqual(zalo_only[0]["text"], "[Zalo] Sai ngày (05/12)")

        with_lms = _normalize_row_issues(row, include_lms=True)
        self.assertEqual(len(with_lms), 4)


class ZaloOnlyOptionAWorkflowTests(unittest.IsolatedAsyncioTestCase):
    def _make_settings(self, temp_dir: str, **overrides) -> AppSettings:
        params = {
            "database_path": os.path.join(temp_dir, "option_a_wf.db"),
            "upload_root": os.path.join(temp_dir, "uploads"),
            "evidence_root": os.path.join(temp_dir, "evidence"),
            "log_dir": os.path.join(temp_dir, "logs"),
            "db_backup_root": os.path.join(temp_dir, "backups"),
            "min_free_disk_bytes": 1,
            "bcnb_dry_run": False,
            "local_production_ack": "I_UNDERSTAND_LOCAL_BROAD_WRITES",
            "google_form_mode": "dry-run",
            "zalo_lms_check_enabled": False,
        }
        params.update(overrides)
        return AppSettings.from_config().with_overrides(**params)

    async def test_button1_skips_lms_jobs_and_allows_readonly_discovery_without_prod_audit_gates(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            settings = self._make_settings(temp_dir)
            with database.database_context(settings.database_path):
                database.init_db(settings.database_path)
                job_repo = JobRepository()
                scheduled: list[int] = []

                async def _simulate_discovery_only(job_id: int) -> None:
                    await asyncio.sleep(0.01)
                    with database.database_context(settings.database_path):
                        await job_repo.mark_running(job_id)
                        job = await job_repo.get_job(job_id)
                        assert job is not None
                        self.assertEqual(job["job_type"], "ZALO_DISCOVERY")
                        snap_id = await _insert_snapshot(plan=_sample_snapshot_plan())
                        await job_repo.update_job(
                            job_id,
                            status="SUCCESS",
                            progress=100,
                            message="Đã dò kế hoạch xong.",
                            results=json.dumps(
                                {
                                    "kind": "zalo_discovery",
                                    "snapshot_id": snap_id,
                                    "required_week": {"week": 48, "year": 2026},
                                    "latest_week": {"week": 49, "year": 2026},
                                },
                                ensure_ascii=False,
                            ),
                        )

                def _schedule(jid: int):
                    scheduled.append(jid)
                    return asyncio.create_task(_simulate_discovery_only(jid))

                container = SimpleNamespace(
                    settings=settings,
                    group_repo=GroupRepository(),
                    report_repo=ReportRepository(),
                    job_repo=job_repo,
                    lms_repo=LmsRepository(),
                    # Production NOT ready + unresolved audit MUST NOT block read-only Step 1 in Zalo-only mode!
                    audit_repo=SimpleNamespace(count_unresolved=AsyncMock(return_value=3)),
                    production_readiness=SimpleNamespace(ready=False, blockers=("TEST",)),
                    dispatcher=SimpleNamespace(schedule_job=_schedule),
                    workflow_coordinator=WeeklyWorkflowCoordinator(poll_interval_seconds=0.01),
                    worker_runtime=None,
                    log_manager=None,
                )

                # Empty plan message adapts to Zalo-only wording before discovery
                empty_smart = await resolve_smart_scan_plan(container)
                self.assertFalse(empty_smart["available"])

                started = await start_plan_and_lms_workflow(
                    container=container,
                    user=AuthUser("local-admin", "Admin", local=True),
                )
                self.assertEqual(started["status"], "started")
                self.assertIs(started["lms_check_enabled"], False)
                self.assertIn("Bước 1/1:", started["message"])

                task = container.workflow_coordinator._active_task
                if task is not None:
                    await asyncio.wait_for(task, timeout=5.0)

                status_payload = await get_workflow_status(container=container)
                self.assertIs(status_payload["lms_check_enabled"], False)
                wf = status_payload["workflow"]
                self.assertEqual(wf["status"], "SUCCESS")
                self.assertEqual(len(scheduled), 1)
                self.assertEqual(
                    [s["status"] for s in wf["steps"]],
                    ["SUCCESS", "SKIPPED", "SKIPPED"],
                )
                self.assertEqual(wf["steps"][1]["detail"], WORKFLOW_LMS_DISABLED_SKIP_DETAIL)
                self.assertEqual(wf["steps"][2]["detail"], WORKFLOW_LMS_DISABLED_SKIP_DETAIL)
                self.assertIsNone(wf["lms_summary"])

                # Confirm ZERO LMS_ANALYSIS or LMS_AUTOMATION rows exist in SQLite
                async with database.get_db_connection() as db:
                    async with db.execute(
                        "SELECT job_type FROM scan_jobs ORDER BY id ASC"
                    ) as cur:
                        job_types = [row[0] for row in await cur.fetchall()]
                self.assertEqual(job_types, ["ZALO_DISCOVERY"])


class ZaloOnlyOptionAScanAndBcnbTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.temp_dir.name, "zalo_only_bcnb.db")
        self.evidence_root = os.path.join(self.temp_dir.name, "evidence")
        os.makedirs(self.evidence_root, exist_ok=True)
        self.db_ctx = database.database_context(self.db_path)
        self.db_ctx.__enter__()
        database.init_db(self.db_path)
        self.job_repo = JobRepository()
        self.audit_repo = AuditRepository()
        self.evidence_repo = EvidenceRepository()

    async def asyncTearDown(self) -> None:
        self.db_ctx.__exit__(None, None, None)
        self.temp_dir.cleanup()

    def test_collect_row_verifiable_auto_issues_zalo_only_preserves_teaching_ai_qc_and_skips_post(
        self,
    ) -> None:
        # 1. Teaching AI QC note + NO [Zalo] issue + stale/injected [LMS]/[SPCK] issues -> ZERO sync!
        result_clean = {
            "evidence_state": "SUBMITTED_VERIFIED",
            "zalo_content_issues": [],
            "lms_quality_issues": [
                "[LMS] Chưa có nội dung bài",
                "[SPCK] Chưa nộp (0/6)",
            ],
            "quality_issues": ["[LMS] Chưa có nội dung bài"],
        }
        combined, should_sync = _collect_row_verifiable_auto_issues(
            result_clean,
            existing_note=TEACHING_AI_QC_NOTE,
            lms_slots_by_class=None,
            proven_auto_issues=[],
            lms_check_enabled=False,
        )
        self.assertEqual(combined, [])
        self.assertFalse(should_sync)

        # 2. Existing proven [LMS] note + NO [Zalo] issue -> preserved untouched, ZERO sync!
        combined_lms, should_sync_lms = _collect_row_verifiable_auto_issues(
            result_clean,
            existing_note="[LMS] Chưa nhận xét (2/6)",
            lms_slots_by_class=None,
            proven_auto_issues=["[LMS] Chưa nhận xét (2/6)"],
            lms_check_enabled=False,
        )
        self.assertEqual(combined_lms, ["[LMS] Chưa nhận xét (2/6)"])
        self.assertFalse(should_sync_lms)

        # 3. Teaching AI QC note + genuine [Zalo] wrong-date issue -> syncs ONLY [Zalo], keeps Teaching AI QC byte-for-byte!
        result_zalo_issue = {
            "evidence_state": "SUBMITTED_VERIFIED",
            "zalo_content_issues": ["[Zalo] Sai ngày (05/12)"],
            "lms_quality_issues": ["[LMS] Chưa có nội dung bài"],
        }
        combined_z, should_sync_z = _collect_row_verifiable_auto_issues(
            result_zalo_issue,
            existing_note=TEACHING_AI_QC_NOTE,
            lms_slots_by_class=None,
            proven_auto_issues=[],
            lms_check_enabled=False,
        )
        self.assertEqual(combined_z, ["[Zalo] Sai ngày (05/12)"])
        self.assertTrue(should_sync_z)

        from services.bcnb_safety import merge_checker_issue_note

        merged = merge_checker_issue_note(
            TEACHING_AI_QC_NOTE,
            combined_z,
            proven_auto_issues=[],
        )
        self.assertTrue(merged.startswith(TEACHING_AI_QC_NOTE))
        self.assertIn("[Zalo] Sai ngày (05/12)", merged)
        self.assertNotIn("[LMS]", merged)
        self.assertNotIn("[SPCK]", merged)

        # 4. Resolved [Zalo] issue cleans ONLY [Zalo] and preserves Teaching AI QC byte-for-byte!
        combined_resolved, should_sync_resolved = _collect_row_verifiable_auto_issues(
            result_clean,
            existing_note=f"{TEACHING_AI_QC_NOTE} | [Zalo] Sai ngày (05/12)",
            lms_slots_by_class=None,
            proven_auto_issues=["[Zalo] Sai ngày (05/12)"],
            lms_check_enabled=False,
        )
        self.assertEqual(combined_resolved, [])
        self.assertTrue(should_sync_resolved)
        cleaned_note = merge_checker_issue_note(
            f"{TEACHING_AI_QC_NOTE} | [Zalo] Sai ngày (05/12)",
            combined_resolved,
            proven_auto_issues=["[Zalo] Sai ngày (05/12)"],
        )
        self.assertEqual(cleaned_note, TEACHING_AI_QC_NOTE)

    async def test_update_bcnb_reports_zalo_only_hard_disables_lms_tick_and_preserves_teaching_note(
        self,
    ) -> None:
        job_id = await self.job_repo.create_job("ZALO_SCAN", {"dry_run": False})
        zalo_cb_1 = _FakeCheckbox(checked=False)
        lms_cb_1 = _FakeCheckbox(checked=False)
        zalo_cb_2 = _FakeCheckbox(checked=False)
        lms_cb_2 = _FakeCheckbox(checked=False)

        row_no_zalo_issue = {
            "ma_lop": "VT-CLEAN01",
            "buoi_so": "3",
            "ngay_hoc": "06/12/2026",
            "ngay_hoc_iso": "2026-12-06",
            "bcnb_session_id": "sess-clean-1",
            "zalo_deadline": "08/12/2026 23:59",
            "lms_deadline": "08/12/2026 23:59",
            "nx_zalo_checked": False,
            "nx_lms_checked": False,
            "qc_issue_note": TEACHING_AI_QC_NOTE,
            "checker_note_unreadable": False,
            "cells": [_FakeCell() for _ in range(5)]
            + [_FakeCell(zalo_cb_1), _FakeCell(lms_cb_1)],
        }
        row_with_zalo_issue = {
            "ma_lop": "VT-WRONGDATE02",
            "buoi_so": "4",
            "ngay_hoc": "06/12/2026",
            "ngay_hoc_iso": "2026-12-06",
            "bcnb_session_id": "sess-wrong-2",
            "zalo_deadline": "08/12/2026 23:59",
            "lms_deadline": "08/12/2026 23:59",
            "nx_zalo_checked": False,
            "nx_lms_checked": False,
            "qc_issue_note": TEACHING_AI_QC_NOTE,
            "checker_note_unreadable": False,
            "cells": [_FakeCell() for _ in range(5)]
            + [_FakeCell(zalo_cb_2), _FakeCell(lms_cb_2)],
        }
        scan_plan = {
            "selected_weeks": [{"week": 49, "year": 2026}, {"week": 50, "year": 2026}],
            "latest_week": {"week": 50, "year": 2026},
            "required_week": {"week": 49, "year": 2026},
            "targets": [],
            "exempt_targets": [],
            "deferred_targets": [],
            "lms_check_enabled": False,
        }
        scan_results = [
            {
                "group": "VT-CLEAN01",
                "class_code": "VT-CLEAN01",
                "lesson": "3",
                "evidence_state": "SUBMITTED_VERIFIED",
                "submitted_for_bcnb": True,
                "lms_attendance": {"status": "VERIFIED", "attended_count": 5, "absent_count": 0},
                "lms_comments": {"status": "COMPLETE", "submitted_count": 5, "attended_count": 5},
                "scan_target": {
                    "week": 49,
                    "year": 2026,
                    "class_code": "VT-CLEAN01",
                    "lesson": "3",
                    "class_date": "06/12/2026",
                    "class_date_iso": "2026-12-06",
                    "bcnb_session_id": "sess-clean-1",
                },
                "evidence": {
                    "date_context": {
                        "target_week": 49,
                        "target_year": 2026,
                        "target_class_code": "VT-CLEAN01",
                        "target_lesson": "3",
                        "target_class_date": "2026-12-06",
                        "matched_lesson_date": "2026-12-06",
                        "matched_lesson": "3",
                        "report_sent_at": "2026-12-06T20:00:00+07:00",
                    },
                    "classifier_result": {
                        "decision": "SUBMITTED",
                        "matched_ui_sent_at": "2026-12-06T20:00:00+07:00",
                    },
                },
            },
            {
                "group": "VT-WRONGDATE02",
                "class_code": "VT-WRONGDATE02",
                "lesson": "4",
                "evidence_state": "SUBMITTED_VERIFIED",
                "submitted_for_bcnb": True,
                "scan_target": {
                    "week": 49,
                    "year": 2026,
                    "class_code": "VT-WRONGDATE02",
                    "lesson": "4",
                    "class_date": "06/12/2026",
                    "class_date_iso": "2026-12-06",
                    "bcnb_session_id": "sess-wrong-2",
                },
                "evidence": {
                    "date_context": {
                        "target_week": 49,
                        "target_year": 2026,
                        "target_class_code": "VT-WRONGDATE02",
                        "target_lesson": "4",
                        "target_class_date": "2026-12-06",
                        "matched_lesson_date": "2026-12-06",
                        "reported_lesson_date": "2026-12-05",
                        "target_match_decision": "TARGET_SAME_DAY_WRONG_DATE",
                        "target_match_note": "Sai ngày (05/12)",
                        "matched_lesson": "4",
                        "report_sent_at": "2026-12-06T20:00:00+07:00",
                    },
                    "classifier_result": {
                        "decision": "SUBMITTED",
                        "matched_ui_sent_at": "2026-12-06T20:00:00+07:00",
                    },
                },
            },
        ]

        tick_mock = AsyncMock(return_value="VERIFIED")
        note_mock = AsyncMock(return_value="VERIFIED")
        lms_fetch_spy = AsyncMock(
            side_effect=AssertionError("fetch_and_evaluate_lms_quality must NEVER be called!")
        )
        lms_inspect_spy = AsyncMock(
            side_effect=AssertionError("inspect_and_attach_quality_issues_async must NEVER be called!")
        )
        lms_gw = SimpleNamespace(
            fetch_class_slots=AsyncMock(
                side_effect=AssertionError("LMS gateway must NEVER be called!")
            )
        )

        async def _fake_read_rows(_page, *, week, **_kwargs):
            return [row_no_zalo_issue, row_with_zalo_issue] if week == 49 else []

        with (
            patch("services.zalo_bcnb_service._read_bcnb_schedule_rows", side_effect=_fake_read_rows),
            patch("services.zalo_bcnb_service.resolve_report_columns", AsyncMock(return_value=(3, 4, 5))),
            patch("services.zalo_bcnb_service.resolve_lms_columns", AsyncMock(return_value=(0, 6))),
            patch("services.zalo_bcnb_service.execute_verified_checkbox_action", tick_mock),
            patch("services.zalo_bcnb_service.execute_verified_checker_note_action", note_mock),
            patch("services.zalo_bcnb_service.fetch_and_evaluate_lms_quality", lms_fetch_spy),
            patch("services.zalo_bcnb_service.inspect_and_attach_quality_issues_async", lms_inspect_spy),
        ):
            summary = await update_bcnb_reports(
                MagicMock(),
                job_id=job_id,
                execution_mode="production",
                scan_results=scan_results,
                today=datetime(2026, 12, 7, 0, 0, tzinfo=BUSINESS_TIMEZONE),
                now=datetime(2026, 12, 7, 10, 0, tzinfo=BUSINESS_TIMEZONE),
                scan_plan=scan_plan,
                job_repo=self.job_repo,
                audit_repo=self.audit_repo,
                lms_quality_gateway=lms_gw,
                tick_lms=True,  # MUST be hard-disabled by lms_check_enabled=False!
                lms_check_enabled=False,
            )

        lms_fetch_spy.assert_not_awaited()
        lms_inspect_spy.assert_not_awaited()
        lms_gw.fetch_class_slots.assert_not_awaited()

        # Stage A (NX Zalo) ticks BOTH rows; Stage B (NX LMS) ticks ZERO rows!
        tick_actions = [
            (call.kwargs["class_code"], call.kwargs["action_type"])
            for call in tick_mock.await_args_list
        ]
        self.assertEqual(
            tick_actions,
            [
                ("VT-CLEAN01", "BCNB_REPORT_TICK"),
                ("VT-WRONGDATE02", "BCNB_REPORT_TICK"),
            ],
        )
        self.assertEqual(summary["updated_count"], 2)
        self.assertEqual(summary["lms_updated_count"], 0)
        self.assertFalse(summary["lms_fetch_unavailable"])

        # Stage C: ZERO POST for VT-CLEAN01 (no [Zalo] issue), 1 POST for VT-WRONGDATE02 preserving Teaching AI QC!
        self.assertEqual(note_mock.await_count, 1)
        note_call = note_mock.await_args.kwargs
        self.assertEqual(note_call["class_code"], "VT-WRONGDATE02")
        self.assertEqual(note_call["existing_note"], TEACHING_AI_QC_NOTE)
        merged_sent = note_call["reason"]["merged_note"]
        self.assertTrue(merged_sent.startswith(TEACHING_AI_QC_NOTE))
        self.assertIn("[Zalo]", merged_sent)
        self.assertNotIn("[LMS]", merged_sent)
        self.assertNotIn("[SPCK]", merged_sent)

    async def test_parallel_zalo_batch_skips_all_lms_prefetch_and_passes_disabled_flags(
        self,
    ) -> None:
        job_id = await self.job_repo.create_job("ZALO_SCAN", {"dry_run": True})
        target = {
            "group_name": "MindX - VT-ZALO01 (08:00-10:00)",
            "person": "GV A",
            "class_code": "VT-ZALO01",
            "lesson": "3",
            "class_date": "06/12/2026",
            "class_date_iso": "2026-12-06",
            "week": 49,
            "year": 2026,
            "bcnb_session_id": "sess-z1",
        }
        scan_plan = {
            "snapshot_id": 1,
            "observed_at": utc_iso(now_utc()),
            "latest_week": {"week": 50, "year": 2026},
            "required_week": {"week": 49, "year": 2026},
            "selected_weeks": [{"week": 49, "year": 2026}, {"week": 50, "year": 2026}],
            "targets": [target],
            "deferred_targets": [],
            "exempt_targets": [],
            "lms_check_enabled": False,
        }

        lms_gateway = SimpleNamespace(
            fetch_class_slots=AsyncMock(
                side_effect=AssertionError("Phase 2 LMS prefetch must NOT run in Zalo-only mode")
            )
        )
        ai_reviewer = MagicMock()
        session = _FakeSession()
        gateways = ExternalGateways(
            browser=_FakeBrowserGateway(session),
            lms_ocr=MagicMock(),
            student_ocr_factory=MagicMock,
            lms_quality=lms_gateway,
        )
        gateways.lms_ai_reviewer = ai_reviewer  # type: ignore[attr-defined]
        runtime = WorkerRuntime(
            external=gateways,
            evidence_root=self.evidence_root,
            zalo_scan_concurrency=1,
            bcnb_write_concurrency=1,
        )

        async def _fake_scan_one(_page, *, target, **_kwargs):
            return {
                "group": target["group_name"],
                "class_code": target["class_code"],
                "lesson": target["lesson"],
                "status": "✅ Đã nộp – Có minh chứng",
                "evidence_state": "SUBMITTED_VERIFIED",
                "submitted_for_bcnb": True,
                "scan_target": dict(target),
                "evidence": {
                    "date_context": {
                        "target_week": 49,
                        "target_year": 2026,
                        "target_class_code": "VT-ZALO01",
                        "target_lesson": "3",
                        "target_class_date": "2026-12-06",
                        "matched_lesson_date": "2026-12-06",
                        "reported_lesson_date": "2026-12-05",
                        "target_match_decision": "TARGET_SAME_DAY_WRONG_DATE",
                        "target_match_note": "Sai ngày (05/12)",
                    },
                    "classifier_result": {"decision": "SUBMITTED"},
                },
            }

        captured_update_kwargs: list[dict] = []

        async def _fake_update_bcnb(
            _page,
            *,
            scan_results,
            lms_check_enabled=True,
            tick_lms=False,
            lms_slots_by_class=None,
            lms_quality_gateway=None,
            lms_ai_reviewer=None,
            **kwargs,
        ):
            captured_update_kwargs.append(
                {
                    "lms_check_enabled": lms_check_enabled,
                    "tick_lms": tick_lms,
                    "lms_slots_by_class": lms_slots_by_class,
                    "lms_quality_gateway": lms_quality_gateway,
                    "lms_ai_reviewer": lms_ai_reviewer,
                    "scan_results": scan_results,
                }
            )
            return {
                "updated_count": 1,
                "lms_updated_count": 0,
                "target_outcomes": [
                    {
                        "week": 49,
                        "year": 2026,
                        "class_code": "VT-ZALO01",
                        "lesson": "3",
                        "class_date_iso": "2026-12-06",
                        "status": "DRY_RUN",
                    }
                ],
                "failed_targets": [],
                "lms_fetch_unavailable": False,
            }

        with (
            patch.object(
                parallel_service,
                "_setup_scan_page",
                AsyncMock(return_value={"decision": "SYNC_VERIFIED", "verified": True}),
            ),
            patch.object(parallel_service, "_scan_one_target", AsyncMock(side_effect=_fake_scan_one)),
            patch.object(parallel_service, "_login_bcnb_if_needed", AsyncMock()),
            patch.object(parallel_service, "update_bcnb_reports", side_effect=_fake_update_bcnb),
            patch.object(
                parallel_service,
                "fetch_lms_slots_for_targets",
                AsyncMock(side_effect=AssertionError("must not fetch LMS slots")),
            ),
            patch.object(
                parallel_service,
                "fetch_and_evaluate_lms_quality",
                AsyncMock(side_effect=AssertionError("must not evaluate LMS quality")),
            ),
            patch.object(
                parallel_service,
                "inspect_and_attach_quality_issues_async",
                AsyncMock(side_effect=AssertionError("must not run full LMS inspect")),
            ),
        ):
            result = await parallel_service.run_parallel_zalo_batch(
                job_id=job_id,
                execution_mode="dry-run",
                scan_plan=scan_plan,
                today=datetime(2026, 12, 7, 0, 0, tzinfo=BUSINESS_TIMEZONE),
                scan_started_at=datetime(2026, 12, 7, 10, 0, tzinfo=BUSINESS_TIMEZONE),
                evidence_root=self.evidence_root,
                screenshots_dir=os.path.join(self.evidence_root, f"job-{job_id}"),
                runtime=runtime,
                job_repo=self.job_repo,
                audit_repo=self.audit_repo,
                evidence_repo=self.evidence_repo,
                reconciliation_only=False,
            )

        lms_gateway.fetch_class_slots.assert_not_awaited()
        self.assertFalse(result["lms_fetch_unavailable"])
        self.assertEqual(len(captured_update_kwargs), 1)
        call_info = captured_update_kwargs[0]
        self.assertIs(call_info["lms_check_enabled"], False)
        self.assertIs(call_info["tick_lms"], False)
        self.assertIsNone(call_info["lms_slots_by_class"])
        self.assertIsNone(call_info["lms_quality_gateway"])
        self.assertIsNone(call_info["lms_ai_reviewer"])

        # [Zalo] wrong date was STILL evaluated and attached without any [LMS]/[SPCK] tags!
        scanned = result["scan_results"][0]
        self.assertTrue(
            any("[Zalo]" in str(x) for x in (scanned.get("zalo_content_issues") or []))
        )
        self.assertFalse(scanned.get("lms_quality_issues"))
        self.assertTrue(
            all(
                not str(x).upper().startswith(("[LMS]", "[SPCK]"))
                for x in (scanned.get("quality_issues") or [])
            )
        )


class ZaloOnlyOptionATodayOpsTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.temp_dir.name, "today_option_a.db")
        self.evidence_root = os.path.join(self.temp_dir.name, "evidence")
        os.makedirs(self.evidence_root, exist_ok=True)
        self.db_ctx = database.database_context(self.db_path)
        self.db_ctx.__enter__()
        database.init_db(self.db_path)
        self.job_repo = JobRepository()
        self.group_repo = GroupRepository()
        self.audit_repo = AuditRepository()
        self.evidence_repo = EvidenceRepository()
        self.batch_repo = ZaloBatchRepository()

    async def asyncTearDown(self) -> None:
        self.db_ctx.__exit__(None, None, None)
        self.temp_dir.cleanup()

    async def test_today_sync_route_forces_tick_lms_false_and_zalo_only_copy(self) -> None:
        created: list[dict] = []

        async def _create_job(job_type, payload, **kwargs):
            created.append({"job_type": job_type, "payload": payload, **kwargs})
            return 777

        container = SimpleNamespace(
            settings=SimpleNamespace(
                bcnb_dry_run=True,
                zalo_lms_check_enabled=False,
                zalo_plan_max_age_minutes=30,
            ),
            job_repo=SimpleNamespace(create_job=_create_job),
            dispatcher=SimpleNamespace(schedule_job=MagicMock()),
        )
        with patch(
            "api.today_routes.assess_zalo_scan_preflight",
            AsyncMock(return_value={"status": "GREEN", "checks": []}),
        ):
            resp = await sync_today_sessions(
                container=container,
                target_date_iso="2026-12-07",
                scope="current_week",
                check_only=False,
                tick_lms=True,  # Must be forced to False!
            )

        self.assertIs(resp["lms_check_enabled"], False)
        self.assertIs(resp["tick_lms"], False)
        self.assertNotIn("LMS", resp["message"])
        self.assertIn("Zalo", resp["message"])
        self.assertIs(created[0]["payload"]["lms_check_enabled"], False)
        self.assertIs(created[0]["payload"]["tick_lms"], False)

    async def test_today_overview_and_realtime_sync_zalo_only_end_to_end(self) -> None:
        snap = {
            "version": 4,
            "reliable": True,
            "discovered_groups": [
                {"TenNhom": "MindX - VT-DONEZALO (08:00-10:00)", "MaLop": "VT-DONEZALO", "CohortKey": "K1"},
                {"TenNhom": "MindX - VT-ENDED02 (08:00-10:00)", "MaLop": "VT-ENDED02", "CohortKey": "K2"},
                {"TenNhom": "MindX - VT-UPCOMING03 (19:00-21:00)", "MaLop": "VT-UPCOMING03", "CohortKey": "K3"},
            ],
            "source_group_names": [
                "MindX - VT-DONEZALO (08:00-10:00)",
                "MindX - VT-ENDED02 (08:00-10:00)",
                "MindX - VT-UPCOMING03 (19:00-21:00)",
            ],
            "expected_count": 3,
            "bcnb_week_plan": {
                "latest_week": {"week": 50, "year": 2026},
                "required_week": {"week": 49, "year": 2026},
                "selected_weeks": [{"week": 49, "year": 2026}, {"week": 50, "year": 2026}],
                "required_data": [],
                "latest_data": [
                    {
                        "ma_lop": "VT-DONEZALO",
                        "buoi_so": "12",
                        "ngay_hoc": "07/12/2026",
                        "ngay_hoc_iso": "2026-12-07",
                        "giao_vien": "GV 1",
                        "khoi": "Coding",
                        "bcnb_session_id": "sess-50-1",
                        "nx_zalo_checked": True,
                        "nx_lms_checked": False,  # LMS unchecked, but Zalo checked -> completed in Zalo-only mode!
                    },
                    {
                        "ma_lop": "VT-ENDED02",
                        "buoi_so": "12",
                        "ngay_hoc": "07/12/2026",
                        "ngay_hoc_iso": "2026-12-07",
                        "giao_vien": "GV 2",
                        "khoi": "Coding",
                        "bcnb_session_id": "sess-50-2",
                        "nx_zalo_checked": False,
                        "nx_lms_checked": False,
                    },
                    {
                        "ma_lop": "VT-UPCOMING03",
                        "buoi_so": "13",
                        "ngay_hoc": "07/12/2026",
                        "ngay_hoc_iso": "2026-12-07",
                        "giao_vien": "GV 3",
                        "khoi": "Coding",
                        "bcnb_session_id": "sess-50-3",
                        "nx_zalo_checked": False,
                        "nx_lms_checked": False,
                    },
                ],
            },
            "scan_targets": [
                {
                    "group_name": "MindX - VT-DONEZALO (08:00-10:00)",
                    "person": "GV 1",
                    "class_code": "VT-DONEZALO",
                    "lesson": "12",
                    "class_date": "07/12/2026",
                    "class_date_iso": "2026-12-07",
                    "week": 50,
                    "year": 2026,
                    "khoi": "Coding",
                    "bcnb_session_id": "sess-50-1",
                    "nx_zalo_checked": True,
                    "nx_lms_checked": False,
                },
                {
                    "group_name": "MindX - VT-ENDED02 (08:00-10:00)",
                    "person": "GV 2",
                    "class_code": "VT-ENDED02",
                    "lesson": "12",
                    "class_date": "07/12/2026",
                    "class_date_iso": "2026-12-07",
                    "week": 50,
                    "year": 2026,
                    "khoi": "Coding",
                    "bcnb_session_id": "sess-50-2",
                    "nx_zalo_checked": False,
                    "nx_lms_checked": False,
                },
                {
                    "group_name": "MindX - VT-UPCOMING03 (19:00-21:00)",
                    "person": "GV 3",
                    "class_code": "VT-UPCOMING03",
                    "lesson": "13",
                    "class_date": "07/12/2026",
                    "class_date_iso": "2026-12-07",
                    "week": 50,
                    "year": 2026,
                    "khoi": "Coding",
                    "bcnb_session_id": "sess-50-3",
                    "nx_zalo_checked": False,
                    "nx_lms_checked": False,
                },
            ],
            "deferred_targets": [],
            "exempt_targets": [],
        }
        await self.group_repo.apply_discovery_snapshot(snap)
        now_dt = datetime(2026, 12, 7, 15, 0, tzinfo=BUSINESS_TIMEZONE)

        # 1. Overview reflects Zalo-only mode accurately
        overview_container = SimpleNamespace(
            settings=SimpleNamespace(
                bcnb_dry_run=True,
                zalo_plan_max_age_minutes=30,
                zalo_lms_check_enabled=False,
            ),
            group_repo=self.group_repo,
        )
        overview = await build_today_overview(
            overview_container,
            target_date_iso="2026-12-07",
            scope="current_week",
            now=now_dt,
        )
        self.assertIs(overview["lms_check_enabled"], False)
        by_code = {it["class_code"]: it for it in overview["items"]}
        self.assertTrue(by_code["VT-DONEZALO"]["bcnb_completed_both"])
        self.assertFalse(by_code["VT-ENDED02"]["bcnb_completed_both"])
        for it in overview["items"]:
            self.assertFalse(it["lms_ready_for_tick"])
            self.assertEqual(it["lms_status_text"], "⏸ Tạm tắt (Teaching theo dõi)")
        self.assertEqual(overview["kpis"]["lms"]["comment_issue_count"], 0)
        self.assertEqual(overview["kpis"]["lms"]["missing_attendance_count"], 0)
        self.assertEqual(overview["kpis"]["spck_b12_14"]["coding_incomplete"], 0)
        self.assertEqual(overview["kpis"]["bcnb_pending"]["need_nx_lms"], 0)

        # 2. run_today_realtime_sync skips VT-DONEZALO (by nx_zalo_checked), skips LMS prefetch,
        #    partitions by Zalo group time range (scans VT-ENDED02, defers VT-UPCOMING03),
        #    and passes tick_lms=False & lms_check_enabled=False to update_bcnb_reports.
        job_id = await self.job_repo.create_job(
            "TODAY_REALTIME_SYNC",
            {
                "scope": "current_week",
                "skip_completed_bcnb": True,
                "target_date_iso": "2026-12-07",
                "check_only": False,
                "tick_lms": True,
                "lms_check_enabled": False,
            },
        )
        scanned_codes: list[str] = []
        bcnb_calls: list[dict] = []

        async def _fake_scan_one(_page, *, target, **_kwargs):
            scanned_codes.append(target["class_code"])
            return {
                "group": target["group_name"],
                "class_code": target["class_code"],
                "lesson": target["lesson"],
                "status": "✅ Đã nộp – Có minh chứng",
                "evidence_state": "SUBMITTED_VERIFIED",
                "submitted_for_bcnb": True,
                "scan_target": dict(target),
                "evidence": {"date_context": {}, "classifier_result": {"decision": "SUBMITTED"}},
            }

        async def _fake_update_bcnb(_page, **kwargs):
            bcnb_calls.append(kwargs)
            return {
                "updated_count": 1,
                "lms_updated_count": 0,
                "target_outcomes": [
                    {
                        "week": 50,
                        "year": 2026,
                        "class_code": "VT-ENDED02",
                        "lesson": "12",
                        "class_date_iso": "2026-12-07",
                        "status": "DRY_RUN",
                    }
                ],
                "failed_targets": [],
                "lms_failed_targets": [],
                "lms_fetch_unavailable": False,
            }

        session = _FakeSession()
        lms_gateway = SimpleNamespace(
            fetch_class_slots=AsyncMock(
                side_effect=AssertionError("LMS gateway must NOT be called in Today Zalo-only mode")
            )
        )
        gateways = ExternalGateways(
            browser=_FakeBrowserGateway(session),
            lms_ocr=MagicMock(),
            student_ocr_factory=MagicMock,
            lms_quality=lms_gateway,
        )
        runtime = WorkerRuntime(external=gateways, evidence_root=self.evidence_root)

        with (
            patch(
                "services.today_ops_service._prefetch_lms_for_today",
                AsyncMock(side_effect=AssertionError("_prefetch_lms_for_today must NOT be called")),
            ),
            patch(
                "services.today_ops_service.inspect_and_attach_quality_issues_async",
                AsyncMock(side_effect=AssertionError("LMS inspect must NOT be called")),
            ),
            patch(
                "services.today_ops_service._setup_scan_page",
                AsyncMock(return_value={"decision": "SYNC_VERIFIED", "verified": True}),
            ),
            patch("services.today_ops_service._scan_one_target", AsyncMock(side_effect=_fake_scan_one)),
            patch("services.today_ops_service._login_bcnb_if_needed", AsyncMock()),
            patch("services.today_ops_service.update_bcnb_reports", AsyncMock(side_effect=_fake_update_bcnb)),
            patch("services.today_ops_service.Config.BCNB_URL", "https://bcnb.example.invalid"),
        ):
            await run_today_realtime_sync(
                job_id,
                {
                    "scope": "current_week",
                    "skip_completed_bcnb": True,
                    "target_date_iso": "2026-12-07",
                    "check_only": False,
                    "tick_lms": True,
                    "lms_check_enabled": False,
                    "refresh_discovery_if_stale": False,
                },
                "dry-run",
                runtime=runtime,
                external=gateways,
                job_repo=self.job_repo,
                group_repo=self.group_repo,
                audit_repo=self.audit_repo,
                evidence_repo=self.evidence_repo,
                batch_repo=self.batch_repo,
                now_override=now_dt,
            )

        lms_gateway.fetch_class_slots.assert_not_awaited()
        # Only VT-ENDED02 was scanned (VT-DONEZALO skipped by nx_zalo_checked=True; VT-UPCOMING03 deferred by 19:00-21:00)
        self.assertEqual(scanned_codes, ["VT-ENDED02"])
        self.assertEqual(len(bcnb_calls), 1)
        self.assertIs(bcnb_calls[0]["tick_lms"], False)
        self.assertIs(bcnb_calls[0]["lms_check_enabled"], False)
        self.assertIsNone(bcnb_calls[0]["lms_quality_gateway"])
        self.assertIsNone(bcnb_calls[0]["lms_slots_by_class"])
        self.assertIsNone(bcnb_calls[0]["lms_ai_reviewer"])

        job = await self.job_repo.get_job(job_id)
        assert job is not None
        self.assertEqual(job["status"], "SUCCESS")
        self.assertNotIn("NX LMS:", job["message"])
        self.assertIn("NX Zalo: 1", job["message"])
        self.assertIn("Bỏ qua 1 lớp đã tick NX Zalo BCNB", job["message"])
        envelope = json.loads(job["results"])
        self.assertIs(envelope["lms_check_enabled"], False)
        self.assertIs(envelope["tick_lms"], False)
        self.assertEqual(envelope["skipped_completed_count"], 1)

        # 3. When ALL classes have nx_zalo_checked=True (even with nx_lms_checked=False),
        #    skip_completed_bcnb finishes cleanly WITHOUT opening the browser!
        all_zalo_done_snap = {
            **snap,
            "bcnb_week_plan": {
                **snap["bcnb_week_plan"],
                "latest_data": [
                    {**row, "nx_zalo_checked": True, "nx_lms_checked": False}
                    for row in snap["bcnb_week_plan"]["latest_data"]
                ],
            },
            "scan_targets": [
                {**t, "nx_zalo_checked": True, "nx_lms_checked": False}
                for t in snap["scan_targets"]
            ],
        }
        await self.group_repo.apply_discovery_snapshot(all_zalo_done_snap)
        skip_job_id = await self.job_repo.create_job(
            "TODAY_REALTIME_SYNC",
            {
                "scope": "current_week",
                "skip_completed_bcnb": True,
                "lms_check_enabled": False,
            },
        )
        no_browser_gw = MagicMock()
        no_browser_gw.persistent_session.side_effect = AssertionError("must not open browser")
        no_browser_gateways = ExternalGateways(
            browser=no_browser_gw,
            lms_ocr=MagicMock(),
            student_ocr_factory=MagicMock,
            lms_quality=lms_gateway,
        )
        await run_today_realtime_sync(
            skip_job_id,
            {
                "scope": "current_week",
                "skip_completed_bcnb": True,
                "check_only": False,
                "lms_check_enabled": False,
                "refresh_discovery_if_stale": False,
            },
            "dry-run",
            runtime=WorkerRuntime(external=no_browser_gateways, evidence_root=self.evidence_root),
            external=no_browser_gateways,
            job_repo=self.job_repo,
            group_repo=self.group_repo,
            audit_repo=self.audit_repo,
            evidence_repo=self.evidence_repo,
            batch_repo=self.batch_repo,
            now_override=now_dt,
        )
        no_browser_gw.persistent_session.assert_not_called()
        skip_job = await self.job_repo.get_job(skip_job_id)
        assert skip_job is not None
        self.assertEqual(skip_job["status"], "SUCCESS")
        self.assertIn("tick NX Zalo", skip_job["message"])
        self.assertNotIn("NX LMS", skip_job["message"])


if __name__ == "__main__":
    unittest.main()
