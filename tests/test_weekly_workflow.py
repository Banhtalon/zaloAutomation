import asyncio
import json
import os
import secrets
import tempfile
import unittest
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

from fastapi import HTTPException
from fastapi.testclient import TestClient

from api.workflow_routes import (
    cancel_active_workflow,
    get_workflow_status,
    start_plan_and_lms_workflow,
    start_smart_scan_workflow,
)
from core.auth import AuthUser, hash_password
from core.container import AppContainer
from core.settings import AppSettings
from core.time_utils import now_utc, utc_iso
from db import database
from main import create_app
from repositories.audit_repository import AuditRepository
from repositories.group_repository import GroupRepository
from repositories.job_repository import JobRepository
from repositories.lms_repository import LmsRepository
from repositories.report_repository import ReportRepository
from services.lms_plan import build_lms_plan
from services.weekly_workflow_service import (
    SMART_SCAN_MODE_ALL_CLEAR,
    SMART_SCAN_MODE_FULL_FIRST,
    SMART_SCAN_MODE_PLAN_REQUIRED,
    SMART_SCAN_MODE_RESCAN_FAILED,
    WeeklyWorkflowCoordinator,
    resolve_smart_scan_plan,
)


def _sample_snapshot_plan(
    *,
    req_week: int = 48,
    req_year: int = 2026,
    latest_week: int = 49,
    latest_year: int = 2026,
    targets: list[dict] | None = None,
    exempt_targets: list[dict] | None = None,
    required_rows: list[dict] | None = None,
) -> dict:
    default_targets = targets if targets is not None else [
        {
            "week": req_week,
            "year": req_year,
            "class_code": "VT-C4K-A01",
            "group_name": "VT-C4K-A01",
            "person": "GV A",
            "lesson": "2",
            "class_date": "28/11/2026",
            "class_date_iso": "2026-11-28",
            "bcnb_session_id": "sess-a01",
        },
        {
            "week": req_week,
            "year": req_year,
            "class_code": "VT-C4K-B02",
            "group_name": "VT-C4K-B02",
            "person": "GV B",
            "lesson": "3",
            "class_date": "28/11/2026",
            "class_date_iso": "2026-11-28",
            "bcnb_session_id": "sess-b02",
        },
        {
            "week": req_week,
            "year": req_year,
            "class_code": "VT-C4K-C03",
            "group_name": "VT-C4K-C03",
            "person": "GV C",
            "lesson": "4",
            "class_date": "28/11/2026",
            "class_date_iso": "2026-11-28",
            "bcnb_session_id": "sess-c03",
        },
    ]
    default_exempt = exempt_targets if exempt_targets is not None else [
        {
            "week": req_week,
            "year": req_year,
            "class_code": "VT-C4K-D14",
            "group_name": "VT-C4K-D14",
            "person": "GV D",
            "lesson": "14",
            "class_date": "28/11/2026",
            "class_date_iso": "2026-11-28",
            "bcnb_session_id": "sess-d14",
        }
    ]
    req_data = required_rows if required_rows is not None else [
        {
            "ma_lop": t["class_code"],
            "buoi_so": t["lesson"],
            "ngay_hoc": t["class_date"],
            "ngay_hoc_iso": t["class_date_iso"],
            "giao_vien": t["person"],
            "bcnb_session_id": t.get("bcnb_session_id", ""),
        }
        for t in [*default_targets, *default_exempt]
    ]
    return {
        "plan_version": 4,
        "reliable": True,
        "bcnb_week_plan": {
            "latest_week": {"week": latest_week, "year": latest_year},
            "required_week": {"week": req_week, "year": req_year},
            "selected_weeks": [
                {"week": req_week, "year": req_year},
                {"week": latest_week, "year": latest_year},
            ],
            "required_data": req_data,
            "latest_data": [],
        },
        "scan_targets": default_targets,
        "exempt_targets": default_exempt,
        "deferred_targets": [],
    }


async def _insert_snapshot(
    *,
    plan: dict,
    observed_at: str | None = None,
    status: str = "PROMOTED",
) -> int:
    ts = observed_at or utc_iso(now_utc())
    target_count = len(plan.get("scan_targets") or []) + len(plan.get("exempt_targets") or [])
    async with database.get_db_connection() as db:
        cur = await db.execute(
            """
            INSERT INTO discovery_snapshots (
                observed_at, source_count, recognized_count, expected_count,
                coverage, delta_count, fingerprint_sha256, status, plan_json, promoted_at
            )
            VALUES (?, ?, ?, ?, 1.0, 0, ?, ?, ?, ?)
            """,
            (
                ts,
                target_count,
                target_count,
                target_count,
                f"fp-{secrets.token_hex(8)}",
                status,
                json.dumps(plan, ensure_ascii=False),
                ts if status == "PROMOTED" else None,
            ),
        )
        await db.commit()
        assert cur.lastrowid is not None
        return int(cur.lastrowid)


async def _insert_zalo_scan_job(
    *,
    status: str = "SUCCESS",
    execution_mode: str = "dry-run",
    snapshot_id: int,
    items: list[dict],
    selective_rescan: bool = False,
    baseline_job_id: int | None = None,
    req_week: int = 48,
    req_year: int = 2026,
    job_type: str = "ZALO_SCAN",
) -> int:
    ts = utc_iso(now_utc())
    mutates = 1 if execution_mode == "production" else 0
    envelope: dict = {
        "snapshot_id": snapshot_id,
        "required_week": {"week": req_week, "year": req_year},
        "items": items,
    }
    if selective_rescan:
        envelope["selective_rescan"] = True
    if baseline_job_id is not None:
        envelope["baseline_job_id"] = baseline_job_id
    req_payload: dict = {
        "execution_mode": execution_mode,
        "dry_run": execution_mode != "production",
        "scan_plan": {
            "snapshot_id": snapshot_id,
            "required_week": {"week": req_week, "year": req_year},
            "selective_rescan": selective_rescan,
            **({"baseline_job_id": baseline_job_id} if baseline_job_id else {}),
        },
    }
    async with database.get_db_connection() as db:
        cur = await db.execute(
            """
            INSERT INTO scan_jobs (
                job_type, status, created_at, started_at, finished_at,
                progress, message, retryable, recoverable, mutates_external,
                cancel_requested, attempt, request_payload, results
            ) VALUES (?, ?, ?, ?, ?, 100, 'OK', 1, 1, ?, 0, 1, ?, ?)
            """,
            (
                job_type,
                status,
                ts,
                ts,
                ts,
                mutates,
                json.dumps(req_payload, ensure_ascii=False),
                json.dumps(envelope, ensure_ascii=False),
            ),
        )
        await db.commit()
        assert cur.lastrowid is not None
        return int(cur.lastrowid)


class WeeklyWorkflowTests(unittest.IsolatedAsyncioTestCase):
    def _make_settings(self, temp_dir: str, **overrides) -> AppSettings:
        params = {
            "database_path": os.path.join(temp_dir, "workflow.db"),
            "upload_root": os.path.join(temp_dir, "uploads"),
            "evidence_root": os.path.join(temp_dir, "evidence"),
            "log_dir": os.path.join(temp_dir, "logs"),
            "db_backup_root": os.path.join(temp_dir, "backups"),
            "min_free_disk_bytes": 1,
            "bcnb_dry_run": True,
            "google_form_mode": "dry-run",
        }
        params.update(overrides)
        return AppSettings.from_config().with_overrides(**params)

    def _make_fake_container(self, settings: AppSettings, *, dispatcher=None) -> SimpleNamespace:
        return SimpleNamespace(
            settings=settings,
            group_repo=GroupRepository(),
            report_repo=ReportRepository(),
            job_repo=JobRepository(),
            lms_repo=LmsRepository(),
            audit_repo=AuditRepository(),
            dispatcher=dispatcher or SimpleNamespace(schedule_job=lambda _jid: None),
            workflow_coordinator=WeeklyWorkflowCoordinator(poll_interval_seconds=0.01),
            production_readiness=SimpleNamespace(ready=True, blockers=()),
            worker_runtime=None,
            log_manager=None,
        )

    async def test_smart_scan_plan_required_when_missing_or_stale(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            settings = self._make_settings(temp_dir)
            with database.database_context(settings.database_path):
                database.init_db(settings.database_path)
                container = self._make_fake_container(settings)

                plan_none = await resolve_smart_scan_plan(container)
                self.assertFalse(plan_none["available"])
                self.assertEqual(plan_none["mode"], SMART_SCAN_MODE_PLAN_REQUIRED)

                stale_ts = utc_iso(now_utc() - timedelta(hours=3))
                await _insert_snapshot(plan=_sample_snapshot_plan(), observed_at=stale_ts)
                plan_stale = await resolve_smart_scan_plan(container)
                self.assertFalse(plan_stale["available"])
                self.assertEqual(plan_stale["mode"], SMART_SCAN_MODE_PLAN_REQUIRED)
                self.assertEqual(plan_stale["reason_code"], "SCAN_PLAN_STALE")

    async def test_smart_scan_first_scan_mode_isolation_and_today_sync_not_baseline(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            settings = self._make_settings(temp_dir, bcnb_dry_run=False, local_production_ack=True)
            with database.database_context(settings.database_path):
                database.init_db(settings.database_path)
                container = self._make_fake_container(settings)
                snap_id = await _insert_snapshot(plan=_sample_snapshot_plan())

                # Dry-run full scan must NOT satisfy production first-scan baseline.
                await _insert_zalo_scan_job(
                    execution_mode="dry-run",
                    snapshot_id=snap_id,
                    items=[
                        {
                            "group": "VT-C4K-A01",
                            "person": "GV A",
                            "status": "✅ Đã nộp – Có minh chứng",
                            "evidence_state": "SUBMITTED_VERIFIED",
                            "nx_lms_checked": True,
                            "scan_target": {
                                "week": 48,
                                "year": 2026,
                                "class_code": "VT-C4K-A01",
                                "lesson": "2",
                                "class_date_iso": "2026-11-28",
                                "bcnb_session_id": "sess-a01",
                            },
                        }
                    ],
                )
                # TODAY_REALTIME_SYNC (selective) must NOT satisfy full baseline either.
                await _insert_zalo_scan_job(
                    execution_mode="production",
                    snapshot_id=snap_id,
                    selective_rescan=True,
                    job_type="TODAY_REALTIME_SYNC",
                    items=[
                        {
                            "group": "VT-C4K-A01",
                            "person": "GV A",
                            "status": "✅ Đã nộp – Có minh chứng",
                            "evidence_state": "SUBMITTED_VERIFIED",
                            "nx_lms_checked": True,
                            "scan_target": {
                                "week": 48,
                                "year": 2026,
                                "class_code": "VT-C4K-A01",
                                "lesson": "2",
                                "class_date_iso": "2026-11-28",
                                "bcnb_session_id": "sess-a01",
                            },
                        }
                    ],
                )

                smart = await resolve_smart_scan_plan(container)
                self.assertTrue(smart["available"])
                self.assertEqual(smart["mode"], SMART_SCAN_MODE_FULL_FIRST)
                self.assertIsNone(smart["baseline_job_id"])
                self.assertEqual(smart["counts"]["total_in_plan"], 4)

    async def test_smart_scan_rescan_includes_zalo_lms_spck_b14_and_new_unscanned_targets(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            settings = self._make_settings(temp_dir, zalo_lms_check_enabled=True)
            with database.database_context(settings.database_path):
                database.init_db(settings.database_path)
                container = self._make_fake_container(settings)

                # Snapshot 1 had 4 classes; Snapshot 2 adds a 5th newly eligible class VT-C4K-E05.
                snap1 = await _insert_snapshot(plan=_sample_snapshot_plan())
                base_job_id = await _insert_zalo_scan_job(
                    execution_mode="dry-run",
                    snapshot_id=snap1,
                    items=[
                        # Passed class (DONE + LMS complete) -> must be skipped
                        {
                            "group": "VT-C4K-A01",
                            "person": "GV A",
                            "status": "✅ Đã nộp – Có minh chứng",
                            "evidence_state": "SUBMITTED_VERIFIED",
                            "nx_lms_checked": True,
                            "scan_target": {
                                "week": 48,
                                "year": 2026,
                                "class_code": "VT-C4K-A01",
                                "lesson": "2",
                                "class_date_iso": "2026-11-28",
                                "bcnb_session_id": "sess-a01",
                            },
                        },
                        # Zalo MISSING -> must be rescanned
                        {
                            "group": "VT-C4K-B02",
                            "person": "GV B",
                            "status": "❌ Chưa nhận xét",
                            "evidence_state": "NOT_FOUND_VERIFIED",
                            "nx_lms_checked": True,
                            "scan_target": {
                                "week": 48,
                                "year": 2026,
                                "class_code": "VT-C4K-B02",
                                "lesson": "3",
                                "class_date_iso": "2026-11-28",
                                "bcnb_session_id": "sess-b02",
                            },
                        },
                        # Zalo DONE but LMS MISSING_ATTENDANCE -> must be rescanned
                        {
                            "group": "VT-C4K-C03",
                            "person": "GV C",
                            "status": "✅ Đã nộp – Có minh chứng",
                            "evidence_state": "SUBMITTED_VERIFIED",
                            "lms_attendance": {"status": "MISSING_ATTENDANCE"},
                            "nx_lms_checked": False,
                            "scan_target": {
                                "week": 48,
                                "year": 2026,
                                "class_code": "VT-C4K-C03",
                                "lesson": "4",
                                "class_date_iso": "2026-11-28",
                                "bcnb_session_id": "sess-c03",
                            },
                        },
                        # Buổi 14 EXEMPT but SPCK MISSING -> is_failed=True -> must be rescanned
                        {
                            "group": "VT-C4K-D14",
                            "person": "GV D",
                            "status": "✅ Miễn báo cáo (Buổi 14)",
                            "evidence_state": "LESSON_14_EXEMPTION",
                            "lms_attendance": {"status": "VERIFIED", "attended_count": 5, "absent_count": 0},
                            "lms_comments": {"status": "EXEMPT"},
                            "lms_spck": {"status": "MISSING", "submitted_count": 0, "attended_count": 5, "exempt_count": 0},
                            "nx_lms_checked": True,
                            "scan_target": {
                                "week": 48,
                                "year": 2026,
                                "class_code": "VT-C4K-D14",
                                "lesson": "14",
                                "class_date_iso": "2026-11-28",
                                "bcnb_session_id": "sess-d14",
                            },
                        },
                    ],
                )

                # Snapshot 2 adds a 5th newly eligible class VT-C4K-E05
                snap2_plan = _sample_snapshot_plan()
                snap2_plan["scan_targets"].append(
                    {
                        "week": 48,
                        "year": 2026,
                        "class_code": "VT-C4K-E05",
                        "group_name": "VT-C4K-E05",
                        "person": "GV E",
                        "lesson": "5",
                        "class_date": "28/11/2026",
                        "class_date_iso": "2026-11-28",
                        "bcnb_session_id": "sess-e05",
                    }
                )
                snap2_plan["bcnb_week_plan"]["required_data"].append(
                    {
                        "ma_lop": "VT-C4K-E05",
                        "buoi_so": "5",
                        "ngay_hoc": "28/11/2026",
                        "ngay_hoc_iso": "2026-11-28",
                        "giao_vien": "GV E",
                        "bcnb_session_id": "sess-e05",
                    }
                )
                snap2 = await _insert_snapshot(plan=snap2_plan)

                smart = await resolve_smart_scan_plan(container, snapshot_id=snap2)
                self.assertTrue(smart["available"])
                self.assertEqual(smart["mode"], SMART_SCAN_MODE_RESCAN_FAILED)
                self.assertEqual(smart["baseline_job_id"], base_job_id)
                self.assertEqual(
                    smart["target_keys"],
                    [
                        "2026-W48|VT-C4K-B02|3|2026-11-28",
                        "2026-W48|VT-C4K-C03|4|2026-11-28",
                        "2026-W48|VT-C4K-D14|14|2026-11-28",
                        "2026-W48|VT-C4K-E05|5|2026-11-28",
                    ],
                )
                self.assertEqual(smart["counts"]["failed_count"], 3)
                self.assertEqual(smart["counts"]["unscanned_new_count"], 1)
                self.assertEqual(smart["counts"]["passed_carried_count"], 1)
                self.assertEqual(smart["counts"]["rescan_count"], 4)

    async def test_cross_snapshot_smart_rescan_merges_baseline_and_reaches_all_clear(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            settings = self._make_settings(temp_dir)
            with database.database_context(settings.database_path):
                database.init_db(settings.database_path)
                container = self._make_fake_container(settings)

                # Snapshot 1 -> Lần 1 Full scan: A01 passed, B02 failed, C03 deleted later
                plan1 = _sample_snapshot_plan(exempt_targets=[])
                snap1 = await _insert_snapshot(plan=plan1)
                job1 = await _insert_zalo_scan_job(
                    execution_mode="dry-run",
                    snapshot_id=snap1,
                    items=[
                        {
                            "group": "VT-C4K-A01",
                            "person": "GV A",
                            "status": "✅ Đã nộp – Có minh chứng",
                            "evidence_state": "SUBMITTED_VERIFIED",
                            "nx_lms_checked": True,
                            "scan_target": {
                                "week": 48,
                                "year": 2026,
                                "class_code": "VT-C4K-A01",
                                "lesson": "2",
                                "class_date_iso": "2026-11-28",
                                "bcnb_session_id": "sess-a01",
                            },
                        },
                        {
                            "group": "VT-C4K-B02",
                            "person": "GV B",
                            "status": "❌ Chưa nhận xét",
                            "evidence_state": "NOT_FOUND_VERIFIED",
                            "nx_lms_checked": True,
                            "scan_target": {
                                "week": 48,
                                "year": 2026,
                                "class_code": "VT-C4K-B02",
                                "lesson": "3",
                                "class_date_iso": "2026-11-28",
                                "bcnb_session_id": "sess-b02",
                            },
                        },
                        {
                            "group": "VT-C4K-C03",
                            "person": "GV C",
                            "status": "✅ Đã nộp – Có minh chứng",
                            "evidence_state": "SUBMITTED_VERIFIED",
                            "nx_lms_checked": True,
                            "scan_target": {
                                "week": 48,
                                "year": 2026,
                                "class_code": "VT-C4K-C03",
                                "lesson": "4",
                                "class_date_iso": "2026-11-28",
                                "bcnb_session_id": "sess-c03",
                            },
                        },
                    ],
                )

                # Snapshot 2 (newer snapshot_id!) removes C03, keeps A01 and B02.
                plan2 = _sample_snapshot_plan(
                    targets=plan1["scan_targets"][:2],
                    exempt_targets=[],
                )
                snap2 = await _insert_snapshot(plan=plan2)

                # Lần 2 Smart Rescan (linked to job1) rescans ONLY B02, which now passes.
                await _insert_zalo_scan_job(
                    execution_mode="dry-run",
                    snapshot_id=snap2,
                    selective_rescan=True,
                    baseline_job_id=job1,
                    items=[
                        {
                            "group": "VT-C4K-B02",
                            "person": "GV B",
                            "status": "✅ Đã nộp – Có minh chứng",
                            "evidence_state": "SUBMITTED_VERIFIED",
                            "nx_lms_checked": True,
                            "scan_target": {
                                "week": 48,
                                "year": 2026,
                                "class_code": "VT-C4K-B02",
                                "lesson": "3",
                                "class_date_iso": "2026-11-28",
                                "bcnb_session_id": "sess-b02",
                            },
                        }
                    ],
                )

                summary = await container.report_repo.get_weekly_summary(
                    week=48, year=2026, execution_mode="dry-run"
                )
                self.assertFalse(summary["is_selective_only"])
                codes = [r["class_code"] for r in summary["rows"]]
                # A01 carried over from job1, B02 updated from job2, C03 dropped because absent in snap2
                self.assertEqual(codes, ["VT-C4K-A01", "VT-C4K-B02"])
                self.assertTrue(all(not r["is_failed"] for r in summary["rows"]))

                # Smart scan now classifies the week as ALL_CLEAR!
                smart_after = await resolve_smart_scan_plan(container, snapshot_id=snap2)
                self.assertEqual(smart_after["mode"], SMART_SCAN_MODE_ALL_CLEAR)
                self.assertEqual(smart_after["counts"]["passed_carried_count"], 2)
                self.assertEqual(smart_after["counts"]["rescan_count"], 0)

                # Calling smart-scan route on ALL_CLEAR returns 200 without creating a job.
                res_clear = await start_smart_scan_workflow(
                    container=container,
                    snapshot_id=snap2,
                    confirm_yellow=False,
                    force_full=False,
                )
                self.assertEqual(res_clear["status"], "all_clear")
                self.assertIsNone(res_clear["job_id"])

    async def test_plan_and_lms_workflow_happy_path_and_no_token_leak(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            settings = self._make_settings(temp_dir, zalo_lms_check_enabled=True)
            with database.database_context(settings.database_path):
                database.init_db(settings.database_path)
                job_repo = JobRepository()
                lms_repo = LmsRepository()
                scheduled: list[int] = []

                async def _simulate_worker(job_id: int) -> None:
                    await asyncio.sleep(0.01)
                    with database.database_context(settings.database_path):
                        await job_repo.mark_running(job_id)
                        job = await job_repo.get_job(job_id)
                        assert job is not None
                        jtype = job["job_type"]
                        if jtype == "ZALO_DISCOVERY":
                            snap_id = await _insert_snapshot(plan=_sample_snapshot_plan())
                            await job_repo.update_job(
                                job_id,
                                status="SUCCESS",
                                progress=100,
                                message="Dò tìm xong.",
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
                        elif jtype == "LMS_ANALYSIS":
                            plan = build_lms_plan(
                                ["VT-C4K-B02"],
                                [
                                    {"class_code": "VT-C4K-A01", "checked": False},
                                    {"class_code": "VT-C4K-B02", "checked": False},
                                ],
                                48,
                                2026,
                                dry_run=True,
                                allow_unmatched_missing=True,
                                allow_empty_missing=True,
                                allow_checked_missing=True,
                                overdue_details={"VT-C4K-B02": "Buổi 3"},
                            )
                            token = secrets.token_urlsafe(24)
                            plan["analysis_job_id"] = job_id
                            stored = dict(plan)
                            await lms_repo.save_confirmation(
                                job_id, token, plan["plan_digest"], stored
                            )
                            plan["confirmation_token"] = token
                            await job_repo.update_job(
                                job_id,
                                status="SUCCESS",
                                progress=100,
                                message="Đã lập kế hoạch LMS.",
                                results=json.dumps(plan, ensure_ascii=False),
                            )
                        elif jtype == "LMS_AUTOMATION":
                            await job_repo.update_job(
                                job_id,
                                status="SUCCESS",
                                progress=100,
                                message="[DRY-RUN] Đã mô phỏng 1 lớp.",
                                results=json.dumps(
                                    {
                                        "kind": "lms_execution",
                                        "week": 48,
                                        "year": 2026,
                                        "dry_run": True,
                                        "verified_classes": ["VT-C4K-A01"],
                                        "failed_classes": [],
                                    },
                                    ensure_ascii=False,
                                ),
                            )

                def _schedule(job_id: int):
                    scheduled.append(job_id)
                    return asyncio.create_task(_simulate_worker(job_id))

                container = self._make_fake_container(
                    settings,
                    dispatcher=SimpleNamespace(schedule_job=_schedule),
                )
                started = await start_plan_and_lms_workflow(
                    container=container,
                    user=AuthUser("local-admin", "Admin", local=True),
                )
                self.assertEqual(started["status"], "started")
                self.assertTrue(started["workflow_id"].startswith("wf-"))

                # Wait for workflow task to complete
                task = container.workflow_coordinator._active_task
                if task is not None:
                    await asyncio.wait_for(task, timeout=5.0)

                status_payload = await get_workflow_status(container=container)
                wf = status_payload["workflow"]
                self.assertEqual(wf["status"], "SUCCESS")
                self.assertEqual(len(scheduled), 3)
                self.assertEqual([s["status"] for s in wf["steps"]], ["SUCCESS", "SUCCESS", "SUCCESS"])
                self.assertEqual(wf["lms_summary"]["verified_classes"], ["VT-C4K-A01"])
                self.assertEqual(wf["lms_summary"]["missing_classes"], ["VT-C4K-B02"])
                # Security invariant: confirmation_token must NEVER leak in /api/workflow/status!
                self.assertNotIn("confirmation_token", json.dumps(status_payload))
                self.assertEqual(status_payload["smart_scan"]["mode"], SMART_SCAN_MODE_FULL_FIRST)

    async def test_plan_and_lms_skips_tick_cleanly_when_all_already_checked(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            settings = self._make_settings(temp_dir, zalo_lms_check_enabled=True)
            with database.database_context(settings.database_path):
                database.init_db(settings.database_path)
                job_repo = JobRepository()
                scheduled: list[int] = []

                async def _simulate_worker(job_id: int) -> None:
                    await asyncio.sleep(0.01)
                    with database.database_context(settings.database_path):
                        await job_repo.mark_running(job_id)
                        job = await job_repo.get_job(job_id)
                        assert job is not None
                        if job["job_type"] == "ZALO_DISCOVERY":
                            snap_id = await _insert_snapshot(plan=_sample_snapshot_plan())
                            await job_repo.update_job(
                                job_id,
                                status="SUCCESS",
                                progress=100,
                                message="OK",
                                results=json.dumps(
                                    {
                                        "kind": "zalo_discovery",
                                        "snapshot_id": snap_id,
                                        "required_week": {"week": 48, "year": 2026},
                                        "latest_week": {"week": 49, "year": 2026},
                                    }
                                ),
                            )
                        elif job["job_type"] == "LMS_ANALYSIS":
                            plan = build_lms_plan(
                                [],
                                [{"class_code": "VT-C4K-A01", "checked": True}],
                                48,
                                2026,
                                dry_run=True,
                                allow_unmatched_missing=True,
                                allow_empty_missing=True,
                                allow_checked_missing=True,
                            )
                            plan["analysis_job_id"] = job_id
                            plan["confirmation_token"] = None
                            await job_repo.update_job(
                                job_id,
                                status="SUCCESS",
                                progress=100,
                                message=plan["info_message"],
                                results=json.dumps(plan, ensure_ascii=False),
                            )

                container = self._make_fake_container(
                    settings,
                    dispatcher=SimpleNamespace(
                        schedule_job=lambda jid: (
                            scheduled.append(jid),
                            asyncio.create_task(_simulate_worker(jid)),
                        )[1]
                    ),
                )
                await start_plan_and_lms_workflow(
                    container=container,
                    user=AuthUser("local-admin", "Admin", local=True),
                )
                task = container.workflow_coordinator._active_task
                if task is not None:
                    await asyncio.wait_for(task, timeout=5.0)

                wf = container.workflow_coordinator.snapshot()
                assert wf is not None
                self.assertEqual(wf["status"], "SUCCESS")
                self.assertEqual(len(scheduled), 2)
                self.assertEqual([s["status"] for s in wf["steps"]], ["SUCCESS", "SUCCESS", "SKIPPED"])

    async def test_plan_and_lms_fail_closed_on_blocking_issues_discovery_fail_and_cancel(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            settings = self._make_settings(temp_dir)
            with database.database_context(settings.database_path):
                database.init_db(settings.database_path)
                job_repo = JobRepository()

                # 1. Discovery failure stops steps 2 & 3
                worker_tasks: list[asyncio.Task] = []

                async def _fail_disc(job_id: int) -> None:
                    await asyncio.sleep(0.01)
                    with database.database_context(settings.database_path):
                        await job_repo.update_job(job_id, status="FAILED", progress=100, message="Lỗi BCNB")

                def _sched_fail(jid: int):
                    t = asyncio.create_task(_fail_disc(jid))
                    worker_tasks.append(t)
                    return t

                container = self._make_fake_container(
                    settings,
                    dispatcher=SimpleNamespace(schedule_job=_sched_fail),
                )
                await start_plan_and_lms_workflow(
                    container=container,
                    user=AuthUser("local-admin", "Admin", local=True),
                )
                if container.workflow_coordinator._active_task is not None:
                    await asyncio.wait_for(container.workflow_coordinator._active_task, timeout=5.0)
                wf1 = container.workflow_coordinator.snapshot()
                assert wf1 is not None
                self.assertEqual(wf1["status"], "FAILED")
                self.assertEqual([s["status"] for s in wf1["steps"]], ["FAILED", "SKIPPED", "SKIPPED"])

                # 2. Cancel mid-discovery cancels child job and marks workflow CANCELLED
                gate = asyncio.Event()

                async def _slow_disc(job_id: int) -> None:
                    await gate.wait()
                    with database.database_context(settings.database_path):
                        job = await job_repo.get_job(job_id)
                        if job and job.get("cancel_requested"):
                            await job_repo.update_job(job_id, status="CANCELLED", progress=100, message="Đã hủy")

                def _sched_slow(jid: int):
                    t = asyncio.create_task(_slow_disc(jid))
                    worker_tasks.append(t)
                    return t

                container2 = self._make_fake_container(
                    settings,
                    dispatcher=SimpleNamespace(schedule_job=_sched_slow),
                )
                await start_plan_and_lms_workflow(
                    container=container2,
                    user=AuthUser("local-admin", "Admin", local=True),
                )
                # Concurrent start must fail with 409 WORKFLOW_ALREADY_ACTIVE
                with self.assertRaises(HTTPException) as ctx:
                    await start_plan_and_lms_workflow(
                        container=container2,
                        user=AuthUser("local-admin", "Admin", local=True),
                    )
                self.assertEqual(ctx.exception.status_code, 409)
                self.assertEqual(ctx.exception.detail["code"], "WORKFLOW_ALREADY_ACTIVE")

                cancel_res = await cancel_active_workflow(container=container2)
                self.assertTrue(cancel_res["cancelled"])
                gate.set()
                if container2.workflow_coordinator._active_task is not None:
                    await asyncio.wait_for(container2.workflow_coordinator._active_task, timeout=5.0)
                await asyncio.gather(*worker_tasks, return_exceptions=True)
                wf2 = container2.workflow_coordinator.snapshot()
                assert wf2 is not None
                self.assertEqual(wf2["status"], "CANCELLED")
                self.assertEqual([s["status"] for s in wf2["steps"]], ["CANCELLED", "SKIPPED", "SKIPPED"])

    async def test_plan_and_lms_production_audit_pending_blocks_fail_closed(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            settings = self._make_settings(
                temp_dir,
                bcnb_dry_run=False,
                local_production_ack=True,
                zalo_lms_check_enabled=True,
            )
            with database.database_context(settings.database_path):
                database.init_db(settings.database_path)
                container = self._make_fake_container(settings)
                container.audit_repo = SimpleNamespace(count_unresolved=AsyncMock(return_value=1))
                with self.assertRaises(HTTPException) as ctx:
                    await start_plan_and_lms_workflow(
                        container=container,
                        user=AuthUser("local-admin", "Admin", local=True),
                    )
                self.assertEqual(ctx.exception.status_code, 409)
                self.assertEqual(ctx.exception.detail["code"], "AUDIT_PENDING")

    def test_web_rbac_operator_blocked_on_plan_and_lms_allowed_on_smart_scan(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            op_hash = hash_password("OpSecret123!", iterations=100_000)
            adm_hash = hash_password("AdmSecret123!", iterations=100_000)
            settings = self._make_settings(
                temp_dir,
                auth_mode="web",
                auth_users=(
                    ("op1", "Operator", op_hash),
                    ("adm1", "Admin", adm_hash),
                ),
                auth_allowed_hosts=("testserver",),
                auth_allowed_origins=("http://testserver",),
            )
            container = AppContainer(settings)
            app = create_app(container=container)
            with TestClient(app) as client:
                # Login as Operator
                r_login = client.post(
                    "/api/auth/login",
                    json={"username": "op1", "password": "OpSecret123!"},
                )
                self.assertEqual(r_login.status_code, 200)
                csrf_op = r_login.json()["csrf_token"]

                # Operator can read workflow status
                r_status = client.get("/api/workflow/status")
                self.assertEqual(r_status.status_code, 200)

                # Operator is FORBIDDEN (403) on plan-and-lms (auto-tick requires Admin)
                r_plan = client.post(
                    "/api/workflow/plan-and-lms",
                    headers={"x-csrf-token": csrf_op},
                )
                self.assertEqual(r_plan.status_code, 403)

                # Operator IS allowed on smart-scan (returns 409 SCAN_PLAN_REQUIRED, not 403)
                r_scan = client.post(
                    "/api/workflow/smart-scan",
                    json={},
                    headers={"x-csrf-token": csrf_op},
                )
                self.assertEqual(r_scan.status_code, 409)
                self.assertEqual(r_scan.json()["detail"]["code"], "SCAN_PLAN_REQUIRED")

    async def test_plan_and_lms_blocking_issues_halts_before_lms_automation(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            settings = self._make_settings(temp_dir, zalo_lms_check_enabled=True)
            with database.database_context(settings.database_path):
                database.init_db(settings.database_path)
                job_repo = JobRepository()
                scheduled: list[int] = []

                async def _simulate_worker(job_id: int) -> None:
                    await asyncio.sleep(0.01)
                    with database.database_context(settings.database_path):
                        await job_repo.mark_running(job_id)
                        job = await job_repo.get_job(job_id)
                        assert job is not None
                        if job["job_type"] == "ZALO_DISCOVERY":
                            snap_id = await _insert_snapshot(plan=_sample_snapshot_plan())
                            await job_repo.update_job(
                                job_id,
                                status="SUCCESS",
                                progress=100,
                                message="OK",
                                results=json.dumps(
                                    {
                                        "kind": "zalo_discovery",
                                        "snapshot_id": snap_id,
                                        "required_week": {"week": 48, "year": 2026},
                                        "latest_week": {"week": 49, "year": 2026},
                                    }
                                ),
                            )
                        elif job["job_type"] == "LMS_ANALYSIS":
                            plan = build_lms_plan(
                                ["VT-UNKNOWN-99"],
                                [{"class_code": "VT-C4K-A01", "checked": False}],
                                48,
                                2026,
                                dry_run=True,
                                allow_unmatched_missing=False,
                                allow_empty_missing=True,
                                allow_checked_missing=True,
                            )
                            plan["analysis_job_id"] = job_id
                            await job_repo.update_job(
                                job_id,
                                status="SUCCESS",
                                progress=100,
                                message="Cảnh báo chặn an toàn",
                                results=json.dumps(plan, ensure_ascii=False),
                            )

                container = self._make_fake_container(
                    settings,
                    dispatcher=SimpleNamespace(
                        schedule_job=lambda jid: (
                            scheduled.append(jid),
                            asyncio.create_task(_simulate_worker(jid)),
                        )[1]
                    ),
                )
                await start_plan_and_lms_workflow(
                    container=container,
                    user=AuthUser("local-admin", "Admin", local=True),
                )
                if container.workflow_coordinator._active_task is not None:
                    await asyncio.wait_for(container.workflow_coordinator._active_task, timeout=5.0)

                wf = container.workflow_coordinator.snapshot()
                assert wf is not None
                self.assertEqual(wf["status"], "FAILED")
                self.assertEqual(len(scheduled), 2)
                self.assertEqual([s["status"] for s in wf["steps"]], ["SUCCESS", "FAILED", "SKIPPED"])

    async def test_smart_scan_force_full_and_yellow_preflight_confirmation(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            settings = self._make_settings(
                temp_dir,
                bcnb_dry_run=False,
                local_production_ack=True,
            )
            with database.database_context(settings.database_path):
                database.init_db(settings.database_path)
                scheduled: list[int] = []
                container = self._make_fake_container(
                    settings,
                    dispatcher=SimpleNamespace(schedule_job=lambda jid: scheduled.append(jid)),
                )

                # Snapshot with 1 dropped row triggers YELLOW preflight in production
                plan = _sample_snapshot_plan(exempt_targets=[])
                plan["dropped_rows"] = {
                    "missing_zalo": [{"class_code": "VT-DROPPED-01", "reason": "NO_ZALO_GROUP"}],
                }
                snap_id = await _insert_snapshot(plan=plan)
                # Insert baseline production full scan where B02 failed -> RESCAN_FAILED
                await _insert_zalo_scan_job(
                    execution_mode="production",
                    snapshot_id=snap_id,
                    items=[
                        {
                            "group": "VT-C4K-A01",
                            "person": "GV A",
                            "status": "✅ Đã nộp – Có minh chứng",
                            "evidence_state": "SUBMITTED_VERIFIED",
                            "nx_lms_checked": True,
                            "scan_target": {
                                "week": 48,
                                "year": 2026,
                                "class_code": "VT-C4K-A01",
                                "lesson": "2",
                                "class_date_iso": "2026-11-28",
                                "bcnb_session_id": "sess-a01",
                            },
                        },
                        {
                            "group": "VT-C4K-B02",
                            "person": "GV B",
                            "status": "❌ Chưa nhận xét",
                            "evidence_state": "NOT_FOUND_VERIFIED",
                            "nx_lms_checked": True,
                            "scan_target": {
                                "week": 48,
                                "year": 2026,
                                "class_code": "VT-C4K-B02",
                                "lesson": "3",
                                "class_date_iso": "2026-11-28",
                                "bcnb_session_id": "sess-b02",
                            },
                        },
                    ],
                )

                # confirm_yellow=False must fail-closed with 409 on YELLOW preflight
                with self.assertRaises(HTTPException) as ctx_yellow:
                    await start_smart_scan_workflow(
                        container=container,
                        snapshot_id=snap_id,
                        confirm_yellow=False,
                        force_full=False,
                    )
                self.assertEqual(ctx_yellow.exception.status_code, 409)
                self.assertEqual(len(scheduled), 0)

                # Invalid baseline_job_id fails closed with 422
                from api.zalo_routes import admit_zalo_scan_job

                with self.assertRaises(HTTPException) as ctx_bad_base:
                    await admit_zalo_scan_job(
                        container,
                        snapshot_id=snap_id,
                        confirm_yellow=True,
                        selected_target_keys=["2026-W48|VT-C4K-B02|3|2026-11-28"],
                        baseline_job_id=-5,
                    )
                self.assertEqual(ctx_bad_base.exception.status_code, 422)
                self.assertEqual(ctx_bad_base.exception.detail["code"], "SCAN_BASELINE_JOB_INVALID")

                # confirm_yellow=True + force_full=False admits RESCAN_FAILED linked to baseline_job_id
                started_rescan = await start_smart_scan_workflow(
                    container=container,
                    snapshot_id=snap_id,
                    confirm_yellow=True,
                    force_full=False,
                )
                self.assertEqual(started_rescan["status"], "started")
                self.assertEqual(started_rescan["mode"], SMART_SCAN_MODE_RESCAN_FAILED)
                self.assertTrue(started_rescan["selective_rescan"])
                self.assertIsNotNone(started_rescan.get("baseline_job_id"))
                rescan_rec = await container.job_repo.get_job_record(started_rescan["job_id"])
                assert rescan_rec is not None
                rescan_payload = rescan_rec["request_payload"]
                if isinstance(rescan_payload, str):
                    rescan_payload = json.loads(rescan_payload)
                self.assertEqual(rescan_payload["scan_plan"].get("rescan_mode"), "smart_failed")
                self.assertEqual(
                    rescan_payload["scan_plan"].get("baseline_job_id"),
                    started_rescan["baseline_job_id"],
                )
                # Finish the selective job so force_full can be tested next
                await container.job_repo.mark_running(started_rescan["job_id"])
                await container.job_repo.update_job(
                    started_rescan["job_id"],
                    status="FAILED",
                    progress=100,
                    message="Done for test",
                )

                # confirm_yellow=True + force_full=True starts full non-selective ZALO_SCAN
                started = await start_smart_scan_workflow(
                    container=container,
                    snapshot_id=snap_id,
                    confirm_yellow=True,
                    force_full=True,
                )
                self.assertEqual(started["status"], "started")
                self.assertEqual(started["mode"], SMART_SCAN_MODE_FULL_FIRST)
                self.assertFalse(started["selective_rescan"])
                self.assertEqual(len(scheduled), 2)
                job_rec = await container.job_repo.get_job_record(started["job_id"])
                assert job_rec is not None
                req_payload = job_rec["request_payload"]
                if isinstance(req_payload, str):
                    req_payload = json.loads(req_payload)
                self.assertFalse(req_payload["scan_plan"].get("selective_rescan"))
                self.assertNotIn("baseline_job_id", req_payload["scan_plan"])

    async def test_week_rollover_prior_week_full_scan_never_becomes_baseline_for_next_week(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            settings = self._make_settings(temp_dir)
            with database.database_context(settings.database_path):
                database.init_db(settings.database_path)
                container = self._make_fake_container(settings)

                # Case A: Week 47 full scan declared selected_weeks=[W47, W48] with 0 W48 items.
                w47_plan = _sample_snapshot_plan(
                    req_week=47,
                    req_year=2026,
                    latest_week=48,
                    latest_year=2026,
                    exempt_targets=[],
                )
                w47_snap = await _insert_snapshot(plan=w47_plan)
                ts = utc_iso(now_utc())
                w47_env_zero_w48 = {
                    "snapshot_id": w47_snap,
                    "required_week": {"week": 47, "year": 2026},
                    "selected_weeks": [
                        {"week": 47, "year": 2026},
                        {"week": 48, "year": 2026},
                    ],
                    "items": [
                        {
                            "group": "VT-C4K-A01",
                            "person": "GV A",
                            "status": "✅ Đã nộp – Có minh chứng",
                            "evidence_state": "SUBMITTED_VERIFIED",
                            "nx_lms_checked": True,
                            "scan_target": {
                                "week": 47,
                                "year": 2026,
                                "class_code": "VT-C4K-A01",
                                "lesson": "1",
                                "class_date_iso": "2026-11-21",
                                "bcnb_session_id": "sess-w47-a01",
                            },
                        }
                    ],
                }
                w47_req_payload = {
                    "execution_mode": "dry-run",
                    "dry_run": True,
                    "scan_plan": {
                        "snapshot_id": w47_snap,
                        "required_week": {"week": 47, "year": 2026},
                        "selected_weeks": [
                            {"week": 47, "year": 2026},
                            {"week": 48, "year": 2026},
                        ],
                        "selective_rescan": False,
                    },
                }
                async with database.get_db_connection() as db:
                    await db.execute(
                        """
                        INSERT INTO scan_jobs (
                            job_type, status, created_at, started_at, finished_at,
                            progress, message, retryable, recoverable, mutates_external,
                            cancel_requested, attempt, request_payload, results
                        ) VALUES ('ZALO_SCAN', 'SUCCESS', ?, ?, ?, 100, 'OK', 1, 1, 0, 0, 1, ?, ?)
                        """,
                        (
                            ts,
                            ts,
                            ts,
                            json.dumps(w47_req_payload, ensure_ascii=False),
                            json.dumps(w47_env_zero_w48, ensure_ascii=False),
                        ),
                    )
                    await db.commit()

                # Now Week 48 arrives and Step 1 discovers Week 48 snapshot (populating unscanned rows in summary)
                w48_snap = await _insert_snapshot(
                    plan=_sample_snapshot_plan(
                        req_week=48,
                        req_year=2026,
                        latest_week=49,
                        latest_year=2026,
                    )
                )
                smart_a = await resolve_smart_scan_plan(container, snapshot_id=w48_snap)
                self.assertTrue(smart_a["available"])
                self.assertEqual(smart_a["mode"], SMART_SCAN_MODE_FULL_FIRST)
                self.assertIsNone(smart_a["baseline_job_id"])

                # Case B: Week 47 full scan ALSO incidentally scanned 1 early ended W48 class (target_count=1 > 0)
                w47_env_with_early_w48 = {
                    "snapshot_id": w47_snap,
                    "required_week": {"week": 47, "year": 2026},
                    "selected_weeks": [
                        {"week": 47, "year": 2026},
                        {"week": 48, "year": 2026},
                    ],
                    "items": [
                        *w47_env_zero_w48["items"],
                        {
                            "group": "VT-C4K-A01",
                            "person": "GV A",
                            "status": "✅ Đã nộp – Có minh chứng",
                            "evidence_state": "SUBMITTED_VERIFIED",
                            "nx_lms_checked": True,
                            "scan_target": {
                                "week": 48,
                                "year": 2026,
                                "class_code": "VT-C4K-A01",
                                "lesson": "2",
                                "class_date_iso": "2026-11-28",
                                "bcnb_session_id": "sess-a01",
                            },
                        },
                    ],
                }
                async with database.get_db_connection() as db:
                    await db.execute(
                        """
                        INSERT INTO scan_jobs (
                            job_type, status, created_at, started_at, finished_at,
                            progress, message, retryable, recoverable, mutates_external,
                            cancel_requested, attempt, request_payload, results
                        ) VALUES ('ZALO_SCAN', 'SUCCESS', ?, ?, ?, 100, 'OK', 1, 1, 0, 0, 1, ?, ?)
                        """,
                        (
                            ts,
                            ts,
                            ts,
                            json.dumps(w47_req_payload, ensure_ascii=False),
                            json.dumps(w47_env_with_early_w48, ensure_ascii=False),
                        ),
                    )
                    await db.commit()

                smart_b = await resolve_smart_scan_plan(container, snapshot_id=w48_snap)
                self.assertTrue(smart_b["available"])
                self.assertEqual(smart_b["mode"], SMART_SCAN_MODE_FULL_FIRST)
                self.assertIsNone(smart_b["baseline_job_id"])

    async def test_step2_create_job_exception_preserves_step1_success_and_skips_step3(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            settings = self._make_settings(temp_dir, zalo_lms_check_enabled=True)
            with database.database_context(settings.database_path):
                database.init_db(settings.database_path)
                job_repo = JobRepository()
                worker_tasks: list[asyncio.Task] = []

                async def _complete_disc(job_id: int) -> None:
                    await asyncio.sleep(0.01)
                    with database.database_context(settings.database_path):
                        await job_repo.mark_running(job_id)
                        snap_id = await _insert_snapshot(plan=_sample_snapshot_plan())
                        await job_repo.update_job(
                            job_id,
                            status="SUCCESS",
                            progress=100,
                            message="OK",
                            results=json.dumps(
                                {
                                    "kind": "zalo_discovery",
                                    "snapshot_id": snap_id,
                                    "required_week": {"week": 48, "year": 2026},
                                    "latest_week": {"week": 49, "year": 2026},
                                }
                            ),
                        )

                real_create = job_repo.create_job

                async def _flaky_create(job_type: str, *args, **kwargs):
                    if job_type == "LMS_ANALYSIS":
                        raise RuntimeError("Simulated Step 2 create_job failure")
                    return await real_create(job_type, *args, **kwargs)

                container = self._make_fake_container(
                    settings,
                    dispatcher=SimpleNamespace(
                        schedule_job=lambda jid: (
                            worker_tasks.append(asyncio.create_task(_complete_disc(jid))),
                            worker_tasks[-1],
                        )[1]
                    ),
                )
                container.job_repo = job_repo
                job_repo.create_job = _flaky_create  # type: ignore[method-assign]

                await start_plan_and_lms_workflow(
                    container=container,
                    user=AuthUser("local-admin", "Admin", local=True),
                )
                if container.workflow_coordinator._active_task is not None:
                    await asyncio.wait_for(container.workflow_coordinator._active_task, timeout=5.0)
                await asyncio.gather(*worker_tasks, return_exceptions=True)

                wf = container.workflow_coordinator.snapshot()
                assert wf is not None
                self.assertEqual(wf["status"], "FAILED")
                self.assertEqual(
                    [s["status"] for s in wf["steps"]],
                    ["SUCCESS", "FAILED", "SKIPPED"],
                )


if __name__ == "__main__":
    unittest.main()
