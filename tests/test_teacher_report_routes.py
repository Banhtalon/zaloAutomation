from __future__ import annotations

import json
import os
import tempfile
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from fastapi import HTTPException
from fastapi.testclient import TestClient

from api.teacher_report_routes import (
    get_teachers_overview,
    preview_teacher_manager_email,
    preview_teacher_reminder_email,
    send_teacher_manager_email_route,
    send_teacher_reminder_email_route,
    sync_teachers_report,
)
from core.auth import hash_password
from core.settings import AppSettings
from main import create_app
from repositories.job_repository import JobQueueFullError, JobStateError
from services.job_dispatcher import JobDispatcher
from services.runtime import WorkerRuntime
from services.teacher_ops_service import TEACHER_OPS_JOB_TYPE, TEACHER_OPS_RESULT_KIND


def _sample_snapshot_job(job_id: int = 301) -> dict:
    payload = {
        "kind": TEACHER_OPS_RESULT_KIND,
        "generated_at": "2026-11-28T10:00:00+07:00",
        "kpis": {
            "total_teachers": 1,
            "teachers_with_issues": 1,
            "total_classes": 1,
            "coding_classes": 1,
            "robotics_classes": 0,
        },
        "teachers": [
            {
                "teacher_key": "alpha.gv@mindx.net.vn",
                "teacher_name": "Nguyen Van Alpha",
                "email": "alpha.gv@mindx.net.vn",
                "email_verified_from_lms": True,
                "class_count": 1,
                "classes_with_issues": 1,
                "total_issues": 2,
            }
        ],
        "classes": [
            {
                "class_code": "VT-C-JSA01",
                "block": "Coding",
                "current_session": 6,
                "main_teacher_key": "alpha.gv@mindx.net.vn",
                "has_issues": True,
                "issue_tags": ["Thiếu điểm danh B6"],
                "lms_url": "https://lms.mindx.edu.vn/class/c1",
                "teaching_url": "https://teachingmindx.top/hocsinh.php?class_code=VT-C-JSA01",
            }
        ],
        "warnings": [],
    }
    return {
        "id": job_id,
        "job_type": TEACHER_OPS_JOB_TYPE,
        "status": "SUCCESS",
        "finished_at": "2026-11-28T10:00:00+07:00",
        "results": json.dumps(payload, ensure_ascii=False),
    }


def _make_fake_container(*, snapshot_job: dict | None = None, active_job: dict | None = None) -> MagicMock:
    container = MagicMock()
    container.settings = MagicMock()
    container.settings.smtp_host = "smtp.gmail.com"
    container.settings.smtp_port = 587
    container.settings.smtp_username = "sender@mindx.net.vn"
    container.settings.smtp_password = "secret"
    container.settings.smtp_from = "sender@mindx.net.vn"
    container.settings.smtp_use_tls = True

    container.workflow_coordinator = MagicMock()
    container.workflow_coordinator.is_running.return_value = False

    container.job_repo = MagicMock()
    container.job_repo.get_latest_completed_job_by_type = AsyncMock(return_value=snapshot_job)
    container.job_repo.get_active_job_by_type = AsyncMock(return_value=active_job)
    container.job_repo.get_job = AsyncMock(return_value=snapshot_job)
    container.job_repo.create_job = AsyncMock(return_value=401)
    container.job_repo.update_job = AsyncMock()

    container.audit_repo = MagicMock()
    container.audit_repo.list_recent_verified_teacher_reminders = AsyncMock(
        return_value={"teacher:alpha.gv@mindx.net.vn": {"audit_id": 12, "sent_at": "2026-11-28T09:00:00Z"}}
    )
    container.audit_repo.list_recent_smtp_send_audits = AsyncMock(return_value=[])

    container.dispatcher = MagicMock()
    container.dispatcher.schedule_job = MagicMock()
    return container


class TeacherReportRoutesTests(unittest.IsolatedAsyncioTestCase):
    async def test_overview_empty_and_populated(self) -> None:
        empty_container = _make_fake_container(snapshot_job=None)
        with patch.dict(os.environ, {"ZALO_QUALITY_ISOLATED": "1"}):
            empty_res = await get_teachers_overview(container=empty_container)
        self.assertFalse(empty_res["has_snapshot"])
        self.assertEqual(empty_res["teachers"], [])
        self.assertFalse(empty_res["smtp_ready"])

        pop_container = _make_fake_container(snapshot_job=_sample_snapshot_job(301))
        with patch.dict(os.environ, {"ZALO_QUALITY_ISOLATED": "0"}):
            pop_res = await get_teachers_overview(container=pop_container)
        self.assertTrue(pop_res["has_snapshot"])
        self.assertEqual(pop_res["snapshot_job_id"], 301)
        self.assertTrue(pop_res["smtp_ready"])
        self.assertEqual(pop_res["teachers"][0]["last_reminded_at"], "2026-11-28T09:00:00Z")

    async def test_sync_enqueues_job_and_handles_workflow_job_and_queue_conflicts(self) -> None:
        container = _make_fake_container()
        res = await sync_teachers_report(container=container)
        self.assertEqual(res["job_id"], 401)
        self.assertEqual(res["job_type"], TEACHER_OPS_JOB_TYPE)
        container.dispatcher.schedule_job.assert_called_once_with(401)

        # Workflow active -> 409
        container.workflow_coordinator.is_running.return_value = True
        with self.assertRaises(HTTPException) as wf_err:
            await sync_teachers_report(container=container)
        self.assertEqual(wf_err.exception.status_code, 409)
        self.assertEqual(wf_err.exception.detail["code"], "WORKFLOW_ALREADY_ACTIVE")
        container.workflow_coordinator.is_running.return_value = False

        # Active job exists -> 409
        container.job_repo.create_job = AsyncMock(side_effect=JobStateError("busy"))
        with self.assertRaises(HTTPException) as job_err:
            await sync_teachers_report(container=container)
        self.assertEqual(job_err.exception.status_code, 409)
        self.assertEqual(job_err.exception.detail["code"], "ACTIVE_JOB_EXISTS")

        # Queue full -> 429
        container.job_repo.create_job = AsyncMock(return_value=402)
        with patch(
            "api.teacher_report_routes.enqueue_job",
            AsyncMock(side_effect=JobQueueFullError("full", limit=16)),
        ):
            with self.assertRaises(HTTPException) as q_err:
                await sync_teachers_report(container=container)
        self.assertEqual(q_err.exception.status_code, 429)
        self.assertEqual(q_err.exception.detail["code"], "JOB_QUEUE_FULL")

    async def test_preview_and_send_routes_enforce_snapshot_and_confirmation(self) -> None:
        no_snap = _make_fake_container(snapshot_job=None)
        with self.assertRaises(HTTPException) as missing_snap:
            await preview_teacher_reminder_email(
                teacher_key="alpha.gv@mindx.net.vn",
                snapshot_job_id=None,
                container=no_snap,
            )
        self.assertEqual(missing_snap.exception.status_code, 409)
        self.assertEqual(missing_snap.exception.detail["code"], "TEACHER_REPORT_NOT_READY")

        container = _make_fake_container(snapshot_job=_sample_snapshot_job(301))
        with patch.dict(os.environ, {"ZALO_QUALITY_ISOLATED": "1"}):
            preview = await preview_teacher_reminder_email(
                teacher_key="alpha.gv@mindx.net.vn",
                snapshot_job_id=301,
                container=container,
            )
            self.assertTrue(preview["ok"])
            self.assertEqual(preview["recipient_email"], "alpha.gv@mindx.net.vn")

            # Send without confirm_send -> 400
            with self.assertRaises(HTTPException) as no_confirm:
                await send_teacher_reminder_email_route(
                    teacher_key="alpha.gv@mindx.net.vn",
                    preview_digest=preview["preview_digest"],
                    confirm_send=False,
                    confirm_duplicate=False,
                    snapshot_job_id=301,
                    container=container,
                )
            self.assertEqual(no_confirm.exception.status_code, 400)

            # Send with confirm_send=True in isolated mode -> DRY_RUN_PREVIEW
            sent = await send_teacher_reminder_email_route(
                teacher_key="alpha.gv@mindx.net.vn",
                preview_digest=preview["preview_digest"],
                confirm_send=True,
                confirm_duplicate=False,
                snapshot_job_id=301,
                container=container,
            )
            self.assertTrue(sent["ok"])
            self.assertEqual(sent["delivery_status"], "DRY_RUN_PREVIEW")

    async def test_manager_email_preview_and_send_routes(self) -> None:
        no_snap = _make_fake_container(snapshot_job=None)
        with self.assertRaises(HTTPException) as missing_snap:
            await preview_teacher_manager_email(
                recipient_mode="trial",
                only_issues=True,
                snapshot_job_id=None,
                recipients=None,
                container=no_snap,
            )
        self.assertEqual(missing_snap.exception.status_code, 409)
        self.assertEqual(missing_snap.exception.detail["code"], "TEACHER_REPORT_NOT_READY")

        container = _make_fake_container(snapshot_job=_sample_snapshot_job(301))
        with patch.dict(os.environ, {"ZALO_QUALITY_ISOLATED": "1"}):
            # Reject unauthorized recipient -> 422
            with self.assertRaises(HTTPException) as unauth_err:
                await preview_teacher_manager_email(
                    recipient_mode="official",
                    only_issues=True,
                    snapshot_job_id=301,
                    recipients=["external@example.com"],
                    container=container,
                )
            self.assertEqual(unauth_err.exception.status_code, 422)
            self.assertEqual(unauth_err.exception.detail["code"], "UNAUTHORIZED_EMAIL_RECIPIENT")

            preview = await preview_teacher_manager_email(
                recipient_mode="trial",
                only_issues=True,
                snapshot_job_id=301,
                recipients=None,
                container=container,
            )
            self.assertTrue(preview["ok"])
            self.assertEqual(preview["recipient_mode"], "trial")
            self.assertIn(".csv", preview["filename"])

            sent = await send_teacher_manager_email_route(
                recipient_mode="trial",
                only_issues=True,
                preview_digest=preview["preview_digest"],
                confirm_send=True,
                confirm_duplicate=False,
                snapshot_job_id=301,
                recipients=None,
                container=container,
            )
            self.assertTrue(sent["ok"])
            self.assertEqual(sent["delivery_status"], "DRY_RUN_PREVIEW")

    async def test_job_dispatcher_routes_teacher_ops_sync(self) -> None:
        job_repo = MagicMock()
        dispatcher = JobDispatcher(job_repo=job_repo, worker_runtime=WorkerRuntime())
        with patch(
            "services.teacher_ops_service.run_teacher_ops_sync",
            AsyncMock(return_value={"kind": TEACHER_OPS_RESULT_KIND}),
        ) as runner_mock:
            await dispatcher._dispatch(
                {
                    "id": 909,
                    "job_type": TEACHER_OPS_JOB_TYPE,
                    "request_payload": {"scope": "campus_all", "exclude_makeup": True},
                }
            )
        runner_mock.assert_awaited_once()


class TeacherRoutesRbacTests(unittest.TestCase):
    def test_rbac_viewer_allowed_overview_and_blocked_from_sync_and_email(self) -> None:
        with tempfile.TemporaryDirectory() as root:
            settings = AppSettings.from_config().with_overrides(
                database_path=os.path.join(root, "teachers_rbac.db"),
                upload_root=os.path.join(root, "uploads"),
                log_dir=os.path.join(root, "logs"),
                evidence_root=os.path.join(root, "screenshots"),
                min_free_disk_bytes=1,
                bcnb_dry_run=True,
                google_form_mode="dry-run",
                auth_mode="web",
                auth_allowed_hosts=("testserver", "127.0.0.1", "localhost"),
                auth_allowed_origins=(),
                auth_users=(
                    ("viewer", "Viewer", hash_password("viewer-pass", iterations=100_000)),
                    ("operator", "Operator", hash_password("operator-pass", iterations=100_000)),
                ),
            )
            with patch.dict(os.environ, {"ZALO_QUALITY_ISOLATED": "1"}):
                app = create_app(settings)
                with TestClient(app) as client:
                    # Unauthenticated -> 401
                    self.assertEqual(client.get("/api/teachers/overview").status_code, 401)
                    self.assertEqual(client.post("/api/teachers/sync").status_code, 401)

                    # Viewer login -> GET overview allowed, POST mutations forbidden (403)
                    login = client.post(
                        "/api/auth/login",
                        json={"username": "viewer", "password": "viewer-pass"},
                    )
                    self.assertEqual(login.status_code, 200)
                    csrf = login.json()["csrf_token"]
                    self.assertEqual(client.get("/api/teachers/overview").status_code, 200)
                    self.assertEqual(
                        client.post("/api/teachers/sync", headers={"X-CSRF-Token": csrf}).status_code,
                        403,
                    )
                    self.assertEqual(
                        client.post(
                            "/api/teachers/remind-email/preview",
                            headers={"X-CSRF-Token": csrf},
                            json={"teacher_key": "alpha.gv@mindx.net.vn"},
                        ).status_code,
                        403,
                    )
                    self.assertEqual(
                        client.post(
                            "/api/teachers/remind-email/send",
                            headers={"X-CSRF-Token": csrf},
                            json={
                                "teacher_key": "alpha.gv@mindx.net.vn",
                                "preview_digest": "x",
                                "confirm_send": True,
                            },
                        ).status_code,
                        403,
                    )
                    self.assertEqual(
                        client.post(
                            "/api/teachers/manager-email/preview",
                            headers={"X-CSRF-Token": csrf},
                            json={"recipient_mode": "trial", "only_issues": True},
                        ).status_code,
                        403,
                    )
                    self.assertEqual(
                        client.post(
                            "/api/teachers/manager-email/send",
                            headers={"X-CSRF-Token": csrf},
                            json={
                                "recipient_mode": "trial",
                                "only_issues": True,
                                "preview_digest": "x",
                                "confirm_send": True,
                            },
                        ).status_code,
                        403,
                    )


if __name__ == "__main__":
    unittest.main()
