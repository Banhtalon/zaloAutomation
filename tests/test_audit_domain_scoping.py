"""Tests for domain-scoped AUDIT_PENDING isolation and manual Google Form UNKNOWN resolution."""

from __future__ import annotations

import ast
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from fastapi import HTTPException
from fastapi.testclient import TestClient

from api.googleform_routes import _split_googleform_target_id
from api.zalo_routes import manual_approve_zalo_report
from core.auth import AuthUser, hash_password
from core.settings import AppSettings
from core.time_utils import now_utc
from db import database
from main import create_app
from repositories.audit_repository import (
    AUDIT_ACTION_TYPES_BY_DOMAIN,
    BCNB_AUDIT_ACTION_TYPES,
    EMAIL_AUDIT_ACTION_TYPES,
    GOOGLE_FORM_AUDIT_ACTION_TYPES,
    AuditRepository,
    AuditResolutionError,
    count_unresolved_audits,
)
from repositories.group_repository import GroupRepository
from repositories.job_repository import JobRepository
from services.weekly_workflow_service import (
    WeeklyWorkflowCoordinator,
    WorkflowConflictError,
)
from services.zalo_preflight import assess_zalo_scan_preflight


PROJECT_ROOT = Path(__file__).resolve().parents[1]


def _make_settings(temp_dir: str, **overrides) -> AppSettings:
    root = Path(temp_dir)
    base = AppSettings.from_config().with_overrides(
        database_path=str(root / "audit_scope.db"),
        upload_root=str(root / "uploads"),
        log_dir=str(root / "logs"),
        evidence_root=str(root / "evidence"),
        runtime_root=str(root / "runtime"),
        browser_profile_path=str(root / "zalo_session"),
        lock_root=str(root / "locks"),
        db_backup_root=str(root / "backups"),
        min_free_disk_bytes=1,
        bcnb_dry_run=True,
        google_form_mode="dry-run",
    )
    return base.with_overrides(**overrides) if overrides else base


class AuditActionTypeRegistryTests(unittest.TestCase):
    def test_domains_are_disjoint_and_cover_all_codebase_action_types(self):
        bcnb = set(BCNB_AUDIT_ACTION_TYPES)
        gf = set(GOOGLE_FORM_AUDIT_ACTION_TYPES)
        email = set(EMAIL_AUDIT_ACTION_TYPES)

        self.assertTrue(bcnb)
        self.assertTrue(gf)
        self.assertTrue(email)
        self.assertEqual(bcnb & gf, set())
        self.assertEqual(bcnb & email, set())
        self.assertEqual(gf & email, set())
        self.assertEqual(
            set(AUDIT_ACTION_TYPES_BY_DOMAIN.keys()),
            {"bcnb", "googleform", "email"},
        )

        all_registered = bcnb | gf | email
        discovered: set[str] = set()

        for folder in ("api", "services"):
            for py_path in sorted((PROJECT_ROOT / folder).glob("*.py")):
                tree = ast.parse(py_path.read_text(encoding="utf-8-sig"), filename=str(py_path))
                string_constants: dict[str, str] = {}
                for node in ast.walk(tree):
                    if isinstance(node, ast.Assign) and isinstance(node.value, ast.Constant) and isinstance(node.value.value, str):
                        for target in node.targets:
                            if isinstance(target, ast.Name):
                                string_constants[target.id] = node.value.value
                for node in ast.walk(tree):
                    if not isinstance(node, ast.Call):
                        continue
                    func_name = (
                        node.func.attr
                        if isinstance(node.func, ast.Attribute)
                        else (node.func.id if isinstance(node.func, ast.Name) else "")
                    )
                    if func_name not in {
                        "record_intent",
                        "begin_smtp_send_intent",
                        "execute_verified_checkbox_action",
                        "execute_verified_checker_note_action",
                    }:
                        continue
                    for kw in node.keywords:
                        if kw.arg != "action_type":
                            continue
                        if isinstance(kw.value, ast.Constant) and isinstance(kw.value.value, str):
                            discovered.add(kw.value.value)
                        elif isinstance(kw.value, ast.Name) and kw.value.id in string_constants:
                            discovered.add(string_constants[kw.value.id])

        self.assertTrue(discovered, "Phải quét được ít nhất một action_type trong source.")
        unregistered = discovered - all_registered
        self.assertEqual(
            unregistered,
            set(),
            f"Phát hiện action_type chưa đăng ký vào domain audit: {sorted(unregistered)}",
        )


class AuditDomainScopingTests(unittest.IsolatedAsyncioTestCase):
    async def test_count_unresolved_and_list_unresolved_filter_by_domain(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            settings = _make_settings(temp_dir)
            with database.database_context(settings.database_path):
                database.init_db(settings.database_path)
                job_repo = JobRepository()
                audit_repo = AuditRepository()

                gf_job_id = await job_repo.create_job(
                    "GOOGLEFORM_SUBMIT", {"version": 4}, mutates_external=True
                )
                await job_repo.update_job(gf_job_id, status="FAILED", progress=100)
                gf_audit, _ = await audit_repo.record_intent(
                    action_key="gf:unknown:1",
                    job_id=gf_job_id,
                    action_type="GOOGLE_FORM_SUBMIT",
                    target_type="STUDENT_CLASS",
                    target_id="Nguyen Van A | VT-JSB01",
                    mode="production",
                    before_state=None,
                    intended_state={"submitted": True},
                )
                await audit_repo.complete_action(
                    gf_audit["id"],
                    outcome="UNKNOWN",
                    error_message="Không tìm thấy xác nhận Google Form.",
                )

                email_job_id = await job_repo.create_job(
                    "REPORT_EMAIL", {"version": 1}, mutates_external=True
                )
                await job_repo.update_job(email_job_id, status="FAILED", progress=100)
                email_audit, _ = await audit_repo.record_intent(
                    action_key="email:unknown:1",
                    job_id=email_job_id,
                    action_type="REPORT_EMAIL_SMTP_SEND",
                    target_type="weekly_report_email",
                    target_id="W52/2026",
                    mode="production",
                    before_state=None,
                    intended_state={"sent": True},
                )
                await audit_repo.complete_action(email_audit["id"], outcome="UNKNOWN")

                # Global count still sees both; BCNB count sees 0; Google Form sees 1
                self.assertEqual(await audit_repo.count_unresolved(), 2)
                self.assertEqual(
                    await audit_repo.count_unresolved(action_types=BCNB_AUDIT_ACTION_TYPES),
                    0,
                )
                self.assertEqual(
                    await audit_repo.count_unresolved(action_types=GOOGLE_FORM_AUDIT_ACTION_TYPES),
                    1,
                )
                self.assertEqual(
                    await audit_repo.count_unresolved(action_types=EMAIL_AUDIT_ACTION_TYPES),
                    1,
                )

                # Empty action_types must fail closed
                with self.assertRaises(ValueError):
                    await audit_repo.count_unresolved(action_types=())
                with self.assertRaises(ValueError):
                    await audit_repo.list_unresolved(action_types=())
                with self.assertRaises(TypeError):
                    await audit_repo.count_unresolved(action_types="BCNB_REPORT_TICK")

                gf_rows = await audit_repo.list_unresolved(
                    action_types=GOOGLE_FORM_AUDIT_ACTION_TYPES, limit=10
                )
                self.assertEqual([row["id"] for row in gf_rows], [gf_audit["id"]])

                # Every BCNB action type blocks BCNB domain
                bcnb_job_id = await job_repo.create_job(
                    "ZALO_SCAN", {"version": 4}, mutates_external=True
                )
                await job_repo.update_job(bcnb_job_id, status="FAILED", progress=100)
                for idx, bcnb_type in enumerate(BCNB_AUDIT_ACTION_TYPES, start=1):
                    row, _ = await audit_repo.record_intent(
                        action_key=f"bcnb:{bcnb_type}:{idx}",
                        job_id=bcnb_job_id,
                        action_type=bcnb_type,
                        target_type="CLASS",
                        target_id=f"VT-JSB0{idx}",
                        mode="production",
                        before_state=None,
                        intended_state={"checked": True},
                    )
                    self.assertEqual(
                        await audit_repo.count_unresolved(action_types=BCNB_AUDIT_ACTION_TYPES),
                        idx,
                    )
                    await audit_repo.complete_action(row["id"], outcome="UNKNOWN")
                    self.assertEqual(
                        await audit_repo.count_unresolved(action_types=BCNB_AUDIT_ACTION_TYPES),
                        idx,
                    )

    async def test_count_unresolved_audits_helper_supports_real_mock_and_legacy_stub(self):
        mock_repo = SimpleNamespace(count_unresolved=AsyncMock(return_value=3))
        self.assertEqual(
            await count_unresolved_audits(mock_repo, action_types=BCNB_AUDIT_ACTION_TYPES),
            3,
        )
        mock_repo.count_unresolved.assert_awaited_once_with(
            action_types=BCNB_AUDIT_ACTION_TYPES
        )

        class LegacyZeroArgStub:
            async def count_unresolved(self) -> int:
                return 2

        self.assertEqual(
            await count_unresolved_audits(
                LegacyZeroArgStub(), action_types=BCNB_AUDIT_ACTION_TYPES
            ),
            2,
        )

        with self.assertRaises(ValueError):
            await count_unresolved_audits(mock_repo, action_types=())

    async def test_googleform_unknown_does_not_block_zalo_preflight_manual_approve_or_workflow(
        self,
    ):
        with tempfile.TemporaryDirectory() as temp_dir:
            settings = _make_settings(
                temp_dir,
                bcnb_dry_run=False,
                local_production_ack="I_UNDERSTAND_LOCAL_BROAD_WRITES",
                zalo_lms_check_enabled=True,
            )
            with database.database_context(settings.database_path):
                database.init_db(settings.database_path)
                job_repo = JobRepository()
                audit_repo = AuditRepository()
                group_repo = GroupRepository()

                # Seed a valid fresh 2-week snapshot
                plan_payload = {
                    "bcnb_week_plan": {
                        "required_week": {"week": 51, "year": 2026},
                        "latest_week": {"week": 52, "year": 2026},
                        "selected_weeks": [
                            {"week": 51, "year": 2026},
                            {"week": 52, "year": 2026},
                        ],
                    },
                    "scan_targets": [
                        {
                            "target_key": "2026:W51:VT-JSB01:L1:2026-12-15",
                            "week": 51,
                            "year": 2026,
                            "class_code": "VT-JSB01",
                            "lesson": "1",
                            "class_date": "15/12/2026",
                            "class_date_iso": "2026-12-15",
                            "group_name": "MindX VT-JSB01",
                        }
                    ],
                    "deferred_targets": [],
                    "exempt_targets": [],
                    "dropped_rows": {"counts": {"total": 0}, "groups": {}},
                }
                async with database.get_db_connection() as db:
                    cursor = await db.execute(
                        """
                        INSERT INTO discovery_snapshots (
                            observed_at, source_count, recognized_count, expected_count,
                            coverage, delta_count, fingerprint_sha256, status,
                            trust_reason, plan_json
                        ) VALUES (?, 1, 1, 1, 1.0, 0, 'abc123', 'OBSERVED_ONLY', 'test', ?)
                        """,
                        (
                            now_utc().isoformat(timespec="seconds"),
                            json.dumps(plan_payload, ensure_ascii=False),
                        ),
                    )
                    snap_id = int(cursor.lastrowid)
                    await db.commit()

                # Create an unresolved GOOGLE_FORM_SUBMIT audit row
                gf_job_id = await job_repo.create_job(
                    "GOOGLEFORM_SUBMIT", {"version": 4}, mutates_external=True
                )
                await job_repo.update_job(gf_job_id, status="FAILED", progress=100)
                gf_audit, _ = await audit_repo.record_intent(
                    action_key="gf:unknown:cross-domain",
                    job_id=gf_job_id,
                    action_type="GOOGLE_FORM_SUBMIT",
                    target_type="STUDENT_CLASS",
                    target_id="Tran Thi B | VT-JSB01",
                    mode="production",
                    before_state=None,
                    intended_state={"submitted": True},
                )
                await audit_repo.complete_action(gf_audit["id"], outcome="UNKNOWN")

                container = SimpleNamespace(
                    settings=settings,
                    group_repo=group_repo,
                    job_repo=job_repo,
                    audit_repo=audit_repo,
                    production_readiness=SimpleNamespace(ready=True, blockers=()),
                    worker_runtime=None,
                    dispatcher=SimpleNamespace(schedule_job=MagicMock()),
                )

                # 1. Zalo preflight must NOT report AUDIT_PENDING for Google Form UNKNOWN
                preflight = await assess_zalo_scan_preflight(container, snapshot_id=snap_id)
                codes = {item["code"] for item in preflight["checks"]}
                self.assertNotIn("AUDIT_PENDING", codes)
                self.assertIn("AUDIT_CLEAR", codes)
                self.assertTrue(preflight["run_allowed"])

                # 2. Manual approve must NOT raise AUDIT_PENDING for Google Form UNKNOWN
                source_job_id = await job_repo.create_job("ZALO_SCAN", {"version": 4})
                await job_repo.update_job(source_job_id, status="RUNNING", progress=50)
                await job_repo.update_job(
                    source_job_id,
                    status="PARTIAL_SUCCESS",
                    progress=100,
                    results=json.dumps({"items": []}),
                )
                with self.assertRaises(HTTPException) as approve_ctx:
                    await manual_approve_zalo_report(
                        container=container,
                        user=AuthUser("local-admin", "Admin", local=True),
                        job_id=source_job_id,
                        group_name="MindX VT-JSB01",
                        class_code="VT-JSB01",
                        week=51,
                        year=2026,
                        lesson="1",
                        class_date_iso="2026-12-15",
                        evidence_path="/api/evidence/1/test.png",
                    )
                self.assertEqual(
                    approve_ctx.exception.detail["code"],
                    "MANUAL_APPROVE_TARGET_NOT_IN_JOB",
                )

                # 3. WeeklyWorkflow must NOT raise AUDIT_PENDING for Google Form UNKNOWN
                coordinator = WeeklyWorkflowCoordinator()
                with patch.object(coordinator, "_run_plan_and_lms", new=AsyncMock()):
                    wf_res = await coordinator.start_plan_and_lms(
                        container, actor="local-admin"
                    )
                    self.assertIn("workflow_id", wf_res)
                    if coordinator._active_task is not None:
                        await coordinator._active_task

                # 4. Now add a BCNB UNKNOWN audit -> ALL 3 gates MUST block with AUDIT_PENDING
                bcnb_audit, _ = await audit_repo.record_intent(
                    action_key="bcnb:unknown:blocker",
                    job_id=source_job_id,
                    action_type="BCNB_REPORT_TICK",
                    target_type="CLASS",
                    target_id="VT-JSB01",
                    mode="production",
                    before_state={"checked": False},
                    intended_state={"checked": True},
                )
                await audit_repo.complete_action(bcnb_audit["id"], outcome="UNKNOWN")

                # Clear discovery job created by workflow step above
                latest_job = await job_repo.get_latest_job(active_only=True)
                if latest_job:
                    await job_repo.update_job(latest_job["id"], status="RUNNING", progress=50)
                    await job_repo.update_job(latest_job["id"], status="SUCCESS", progress=100)

                preflight_blocked = await assess_zalo_scan_preflight(
                    container, snapshot_id=snap_id
                )
                self.assertEqual(preflight_blocked["status"], "RED")
                self.assertFalse(preflight_blocked["run_allowed"])
                self.assertIn(
                    "AUDIT_PENDING",
                    {item["code"] for item in preflight_blocked["checks"]},
                )

                with self.assertRaises(HTTPException) as approve_blocked:
                    await manual_approve_zalo_report(
                        container=container,
                        user=AuthUser("local-admin", "Admin", local=True),
                        job_id=source_job_id,
                        group_name="MindX VT-JSB01",
                        class_code="VT-JSB01",
                        week=51,
                        year=2026,
                        lesson="1",
                        class_date_iso="2026-12-15",
                        evidence_path="/api/evidence/1/test.png",
                    )
                self.assertEqual(approve_blocked.exception.status_code, 409)
                self.assertEqual(approve_blocked.exception.detail["code"], "AUDIT_PENDING")

                coordinator2 = WeeklyWorkflowCoordinator()
                with self.assertRaises(WorkflowConflictError) as wf_blocked:
                    await coordinator2.start_plan_and_lms(
                        container, actor="local-admin"
                    )
                self.assertEqual(wf_blocked.exception.code, "AUDIT_PENDING")

    async def test_manual_resolve_googleform_audit_transitions_and_guards(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            settings = _make_settings(temp_dir)
            with database.database_context(settings.database_path):
                database.init_db(settings.database_path)
                job_repo = JobRepository()
                audit_repo = AuditRepository()

                # Active job guard
                active_job_id = await job_repo.create_job(
                    "GOOGLEFORM_SUBMIT", {"version": 4}, mutates_external=True
                )
                await job_repo.update_job(active_job_id, status="RUNNING", progress=50)
                active_audit, _ = await audit_repo.record_intent(
                    action_key="gf:active:1",
                    job_id=active_job_id,
                    action_type="GOOGLE_FORM_SUBMIT",
                    target_type="STUDENT_CLASS",
                    target_id="Le Van C | VT-JSB02",
                    mode="production",
                    before_state=None,
                    intended_state={"submitted": True},
                )
                with self.assertRaises(AuditResolutionError) as active_err:
                    await audit_repo.resolve_manual_googleform_audit(
                        active_audit["id"],
                        resolution="CONFIRMED_SUBMITTED",
                        resolved_by="operator:Operator",
                    )
                self.assertEqual(active_err.exception.code, "JOB_STILL_ACTIVE")
                self.assertEqual(active_err.exception.status_code, 409)

                # Once terminal, CONFIRMED_SUBMITTED -> VERIFIED
                await job_repo.update_job(active_job_id, status="FAILED", progress=100)
                resolved_ok = await audit_repo.resolve_manual_googleform_audit(
                    active_audit["id"],
                    resolution="CONFIRMED_SUBMITTED",
                    resolved_by="operator:Operator",
                    note="Đã kiểm tra sheet phản hồi.",
                )
                assert resolved_ok is not None
                self.assertEqual(resolved_ok["outcome"], "VERIFIED")
                self.assertIsNone(resolved_ok["error_message"])
                self.assertEqual(resolved_ok["after_state"]["submitted"], True)
                self.assertEqual(resolved_ok["after_state"]["manual_review"], True)
                self.assertEqual(
                    resolved_ok["after_state"]["resolution"], "CONFIRMED_SUBMITTED"
                )
                self.assertEqual(
                    resolved_ok["after_state"]["previous_outcome"], "INTENT_RECORDED"
                )

                # Second resolve must fail closed with AUDIT_ALREADY_RESOLVED
                with self.assertRaises(AuditResolutionError) as dup_err:
                    await audit_repo.resolve_manual_googleform_audit(
                        active_audit["id"],
                        resolution="CONFIRMED_NOT_SUBMITTED",
                        resolved_by="operator:Operator",
                    )
                self.assertEqual(dup_err.exception.code, "AUDIT_ALREADY_RESOLVED")
                self.assertEqual(dup_err.exception.status_code, 409)

                # CONFIRMED_NOT_SUBMITTED -> FAILED
                term_job_id = await job_repo.create_job(
                    "GOOGLEFORM_SUBMIT", {"version": 4}, mutates_external=True
                )
                await job_repo.update_job(term_job_id, status="RUNNING", progress=50)
                await job_repo.update_job(term_job_id, status="PARTIAL_SUCCESS", progress=100)
                unk_audit, _ = await audit_repo.record_intent(
                    action_key="gf:unk:2",
                    job_id=term_job_id,
                    action_type="GOOGLE_FORM_SUBMIT",
                    target_type="STUDENT_CLASS",
                    target_id="Pham Thi D | VT-JSB03",
                    mode="production",
                    before_state=None,
                    intended_state={"submitted": True},
                )
                await audit_repo.complete_action(
                    unk_audit["id"],
                    outcome="UNKNOWN",
                    error_message="Không tìm thấy xác nhận Google Form.",
                )
                resolved_fail = await audit_repo.resolve_manual_googleform_audit(
                    unk_audit["id"],
                    resolution="CONFIRMED_NOT_SUBMITTED",
                    resolved_by="admin:Admin",
                )
                assert resolved_fail is not None
                self.assertEqual(resolved_fail["outcome"], "FAILED")
                self.assertEqual(resolved_fail["after_state"]["submitted"], False)
                self.assertEqual(
                    resolved_fail["after_state"]["resolution"], "CONFIRMED_NOT_SUBMITTED"
                )
                self.assertEqual(
                    resolved_fail["after_state"]["previous_outcome"], "UNKNOWN"
                )

                # Non-GoogleForm audit must be rejected with AUDIT_ACTION_TYPE_MISMATCH
                bcnb_job_id = await job_repo.create_job(
                    "ZALO_SCAN", {"version": 4}, mutates_external=True
                )
                await job_repo.update_job(bcnb_job_id, status="FAILED", progress=100)
                bcnb_audit, _ = await audit_repo.record_intent(
                    action_key="bcnb:cant-resolve-via-gf",
                    job_id=bcnb_job_id,
                    action_type="BCNB_REPORT_TICK",
                    target_type="CLASS",
                    target_id="VT-JSB03",
                    mode="production",
                    before_state=None,
                    intended_state={"checked": True},
                )
                await audit_repo.complete_action(bcnb_audit["id"], outcome="UNKNOWN")
                with self.assertRaises(AuditResolutionError) as type_err:
                    await audit_repo.resolve_manual_googleform_audit(
                        bcnb_audit["id"],
                        resolution="CONFIRMED_SUBMITTED",
                        resolved_by="admin:Admin",
                    )
                self.assertEqual(type_err.exception.code, "AUDIT_ACTION_TYPE_MISMATCH")
                self.assertEqual(type_err.exception.status_code, 409)

                # Non-existent audit returns None
                self.assertIsNone(
                    await audit_repo.resolve_manual_googleform_audit(
                        999999,
                        resolution="CONFIRMED_SUBMITTED",
                        resolved_by="admin:Admin",
                    )
                )

                # Invalid resolution or audit_id raises ValueError
                with self.assertRaises(ValueError):
                    await audit_repo.resolve_manual_googleform_audit(
                        unk_audit["id"],
                        resolution="INVALID_VALUE",
                        resolved_by="admin:Admin",
                    )
                with self.assertRaises(ValueError):
                    await audit_repo.resolve_manual_googleform_audit(
                        True,
                        resolution="CONFIRMED_SUBMITTED",
                        resolved_by="admin:Admin",
                    )
                self.assertEqual(
                    _split_googleform_target_id("Only Student Name"),
                    ("Only Student Name", ""),
                )
                self.assertEqual(
                    _split_googleform_target_id("A | B | vt-jsb01"),
                    ("A | B", "VT-JSB01"),
                )

    async def test_workflow_step3_lms_tick_blocks_only_bcnb_unresolved_audits(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            settings = _make_settings(
                temp_dir,
                bcnb_dry_run=False,
                local_production_ack="I_UNDERSTAND_LOCAL_BROAD_WRITES",
                zalo_lms_check_enabled=True,
            )
            with database.database_context(settings.database_path):
                database.init_db(settings.database_path)
                job_repo = JobRepository()
                audit_repo = AuditRepository()

                # Seed finished discovery & LMS analysis jobs and a Google Form UNKNOWN audit
                disc_id = await job_repo.create_job("ZALO_DISCOVERY", {"version": 4})
                await job_repo.update_job(disc_id, status="RUNNING", progress=50)
                await job_repo.update_job(
                    disc_id,
                    status="SUCCESS",
                    progress=100,
                    results=json.dumps({"snapshot_id": 1}),
                )

                gf_job = await job_repo.create_job(
                    "GOOGLEFORM_SUBMIT", {"version": 4}, mutates_external=True
                )
                await job_repo.update_job(gf_job, status="FAILED", progress=100)
                gf_audit, _ = await audit_repo.record_intent(
                    action_key="gf:step3:unknown",
                    job_id=gf_job,
                    action_type="GOOGLE_FORM_SUBMIT",
                    target_type="STUDENT_CLASS",
                    target_id="Student X | VT-JSB01",
                    mode="production",
                    before_state=None,
                    intended_state={"submitted": True},
                )
                await audit_repo.complete_action(gf_audit["id"], outcome="UNKNOWN")

                lms_plan = {
                    "kind": "lms_preview",
                    "week": 51,
                    "year": 2026,
                    "can_confirm": True,
                    "confirmation_token": "secret-token-never-leaked",
                    "classes_to_tick": ["VT-JSB01"],
                    "missing_classes": [],
                    "all_eligible_already_checked": False,
                    "blocking_issues": [],
                }

                # Case A: only GOOGLE_FORM_SUBMIT UNKNOWN exists -> Step 3 proceeds to consume_confirmation
                lms_repo = SimpleNamespace(
                    consume_confirmation=AsyncMock(side_effect=RuntimeError("REACHED_CONSUME"))
                )
                container = SimpleNamespace(
                    settings=settings,
                    job_repo=job_repo,
                    audit_repo=audit_repo,
                    lms_repo=lms_repo,
                    production_readiness=SimpleNamespace(ready=True, blockers=()),
                    dispatcher=SimpleNamespace(schedule_job=MagicMock()),
                    log_manager=None,
                )

                async def _wait_job_stub(_container, job_id):
                    job = await job_repo.get_job(job_id)
                    if job and job["job_type"] == "LMS_ANALYSIS":
                        await job_repo.update_job(job_id, status="RUNNING", progress=50)
                        await job_repo.update_job(
                            job_id,
                            status="SUCCESS",
                            progress=100,
                            results=json.dumps(lms_plan),
                        )
                    return await job_repo.get_job(job_id)

                coordinator = WeeklyWorkflowCoordinator()
                coordinator._current = {
                    "workflow_id": "wf-step3-a",
                    "kind": "PLAN_AND_LMS",
                    "status": "RUNNING",
                    "current_step": "discovery",
                    "cancel_requested": False,
                    "execution_mode": "production",
                    "lms_check_enabled": True,
                    "steps": [
                        {"key": "discovery", "status": "RUNNING", "job_id": disc_id, "detail": ""},
                        {"key": "lms_analysis", "status": "PENDING", "job_id": None, "detail": ""},
                        {"key": "lms_tick", "status": "PENDING", "job_id": None, "detail": ""},
                    ],
                }
                with patch.object(
                    coordinator, "_wait_for_job_terminal", side_effect=_wait_job_stub
                ):
                    await coordinator._run_plan_and_lms(
                        container,
                        workflow_id="wf-step3-a",
                        discovery_job_id=disc_id,
                        dry_run=False,
                        execution_mode="production",
                        lms_enabled=True,
                    )
                lms_repo.consume_confirmation.assert_awaited_once()

                # Case B: add a BCNB_LMS_TICK UNKNOWN -> Step 3 MUST halt before consume_confirmation
                bcnb_job = await job_repo.create_job(
                    "LMS_AUTOMATION", {"version": 4}, mutates_external=True
                )
                await job_repo.update_job(bcnb_job, status="FAILED", progress=100)
                bcnb_audit, _ = await audit_repo.record_intent(
                    action_key="bcnb:step3:unknown",
                    job_id=bcnb_job,
                    action_type="BCNB_LMS_TICK",
                    target_type="CLASS",
                    target_id="VT-JSB01",
                    mode="production",
                    before_state={"checked": False},
                    intended_state={"checked": True},
                )
                await audit_repo.complete_action(bcnb_audit["id"], outcome="UNKNOWN")

                lms_repo_b = SimpleNamespace(consume_confirmation=AsyncMock())
                container_b = SimpleNamespace(
                    settings=settings,
                    job_repo=job_repo,
                    audit_repo=audit_repo,
                    lms_repo=lms_repo_b,
                    production_readiness=SimpleNamespace(ready=True, blockers=()),
                    dispatcher=SimpleNamespace(schedule_job=MagicMock()),
                    log_manager=None,
                )
                coordinator_b = WeeklyWorkflowCoordinator()
                coordinator_b._current = {
                    "workflow_id": "wf-step3-b",
                    "kind": "PLAN_AND_LMS",
                    "status": "RUNNING",
                    "current_step": "discovery",
                    "cancel_requested": False,
                    "execution_mode": "production",
                    "lms_check_enabled": True,
                    "steps": [
                        {"key": "discovery", "status": "RUNNING", "job_id": disc_id, "detail": ""},
                        {"key": "lms_analysis", "status": "PENDING", "job_id": None, "detail": ""},
                        {"key": "lms_tick", "status": "PENDING", "job_id": None, "detail": ""},
                    ],
                }
                with patch.object(
                    coordinator_b, "_wait_for_job_terminal", side_effect=_wait_job_stub
                ):
                    await coordinator_b._run_plan_and_lms(
                        container_b,
                        workflow_id="wf-step3-b",
                        discovery_job_id=disc_id,
                        dry_run=False,
                        execution_mode="production",
                        lms_enabled=True,
                    )
                lms_repo_b.consume_confirmation.assert_not_awaited()
                snap_b = coordinator_b.snapshot()
                assert snap_b is not None
                self.assertEqual(snap_b["status"], "FAILED")
                self.assertIn("audit BCNB", snap_b["message"])


class GoogleFormAuditApiTests(unittest.TestCase):
    def test_googleform_unresolved_audits_api_rbac_resolution_and_pii_log_hygiene(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            viewer_hash = hash_password("ViewerPass123!", iterations=100_000)
            op_hash = hash_password("OperatorPass123!", iterations=100_000)
            settings = _make_settings(
                temp_dir,
                auth_mode="web",
                auth_users=(
                    ("viewer1", "Viewer", viewer_hash),
                    ("op1", "Operator", op_hash),
                ),
                auth_allowed_hosts=("testserver",),
                auth_allowed_origins=("http://testserver",),
            )
            app = create_app(settings)
            with TestClient(app) as client:
                container = app.state.container

                import asyncio

                async def _seed():
                    with database.database_context(settings.database_path):
                        term_job = await container.job_repo.create_job(
                            "GOOGLEFORM_SUBMIT", {"version": 4}, mutates_external=True
                        )
                        await container.job_repo.update_job(
                            term_job, status="FAILED", progress=100
                        )
                        a1, _ = await container.audit_repo.record_intent(
                            action_key="gf:api:1",
                            job_id=term_job,
                            action_type="GOOGLE_FORM_SUBMIT",
                            target_type="STUDENT_CLASS",
                            target_id="Nguyễn Văn Minh Trí | VT-JSB16",
                            mode="production",
                            before_state=None,
                            intended_state={"submitted": True},
                        )
                        await container.audit_repo.complete_action(
                            a1["id"],
                            outcome="UNKNOWN",
                            error_message="Không tìm thấy xác nhận Google Form đã ghi nhận câu trả lời.",
                        )

                        running_job = await container.job_repo.create_job(
                            "GOOGLEFORM_SUBMIT", {"version": 4}, mutates_external=True
                        )
                        await container.job_repo.update_job(
                            running_job, status="RUNNING", progress=25
                        )
                        a2, _ = await container.audit_repo.record_intent(
                            action_key="gf:api:2",
                            job_id=running_job,
                            action_type="GOOGLE_FORM_SUBMIT",
                            target_type="STUDENT_CLASS",
                            target_id="Trần Minh Anh | VT-JSB16",
                            mode="production",
                            before_state=None,
                            intended_state={"submitted": True},
                        )

                        bcnb_job = await container.job_repo.create_job(
                            "ZALO_SCAN", {"version": 4}, mutates_external=True
                        )
                        await container.job_repo.update_job(
                            bcnb_job, status="FAILED", progress=100
                        )
                        bcnb_a, _ = await container.audit_repo.record_intent(
                            action_key="bcnb:api:3",
                            job_id=bcnb_job,
                            action_type="BCNB_REPORT_TICK",
                            target_type="CLASS",
                            target_id="VT-JSB16",
                            mode="production",
                            before_state=None,
                            intended_state={"checked": True},
                        )
                        await container.audit_repo.complete_action(
                            bcnb_a["id"], outcome="UNKNOWN"
                        )
                        return a1["id"], a2["id"], bcnb_a["id"], term_job

                audit1_id, audit2_id, bcnb_audit_id, term_job_id = asyncio.run(_seed())

                # Unauthenticated -> 401
                self.assertEqual(client.get("/api/googleform/unresolved-audits").status_code, 401)

                # Viewer login
                login_v = client.post(
                    "/api/auth/login",
                    json={"username": "viewer1", "password": "ViewerPass123!"},
                    headers={"Origin": "http://testserver"},
                )
                self.assertEqual(login_v.status_code, 200)
                csrf_v = login_v.json()["csrf_token"]

                res_list = client.get("/api/googleform/unresolved-audits")
                self.assertEqual(res_list.status_code, 200)
                body = res_list.json()
                self.assertEqual(body["count"], 2)
                by_id = {item["audit_id"]: item for item in body["items"]}
                self.assertNotIn(bcnb_audit_id, by_id)
                self.assertEqual(by_id[audit1_id]["student_name"], "Nguyễn Văn Minh Trí")
                self.assertEqual(by_id[audit1_id]["class_code"], "VT-JSB16")
                self.assertEqual(by_id[audit1_id]["job_id"], term_job_id)
                self.assertTrue(by_id[audit1_id]["can_resolve"])
                self.assertFalse(by_id[audit2_id]["can_resolve"])

                # Viewer cannot resolve -> 403
                res_v_post = client.post(
                    f"/api/googleform/audits/{audit1_id}/resolve",
                    json={
                        "resolution": "CONFIRMED_SUBMITTED",
                        "confirm_manual_check": True,
                    },
                    headers={"Origin": "http://testserver", "X-CSRF-Token": csrf_v},
                )
                self.assertEqual(res_v_post.status_code, 403)

                # Operator login
                client.post(
                    "/api/auth/logout",
                    headers={"Origin": "http://testserver", "X-CSRF-Token": csrf_v},
                )
                login_op = client.post(
                    "/api/auth/login",
                    json={"username": "op1", "password": "OperatorPass123!"},
                    headers={"Origin": "http://testserver"},
                )
                self.assertEqual(login_op.status_code, 200)
                csrf_op = login_op.json()["csrf_token"]
                op_headers = {"Origin": "http://testserver", "X-CSRF-Token": csrf_op}

                # Missing confirmation -> 400
                res_no_confirm = client.post(
                    f"/api/googleform/audits/{audit1_id}/resolve",
                    json={
                        "resolution": "CONFIRMED_SUBMITTED",
                        "confirm_manual_check": False,
                    },
                    headers=op_headers,
                )
                self.assertEqual(res_no_confirm.status_code, 400)
                self.assertEqual(
                    res_no_confirm.json()["detail"]["code"], "CONFIRMATION_REQUIRED"
                )

                # Invalid audit_id -> 422
                res_bad_id = client.post(
                    "/api/googleform/audits/0/resolve",
                    json={
                        "resolution": "CONFIRMED_SUBMITTED",
                        "confirm_manual_check": True,
                    },
                    headers=op_headers,
                )
                self.assertEqual(res_bad_id.status_code, 422)
                self.assertEqual(res_bad_id.json()["detail"]["code"], "INVALID_AUDIT_ID")

                # Active job audit -> 409 JOB_STILL_ACTIVE
                res_active = client.post(
                    f"/api/googleform/audits/{audit2_id}/resolve",
                    json={
                        "resolution": "CONFIRMED_NOT_SUBMITTED",
                        "confirm_manual_check": True,
                    },
                    headers=op_headers,
                )
                self.assertEqual(res_active.status_code, 409)
                self.assertEqual(res_active.json()["detail"]["code"], "JOB_STILL_ACTIVE")

                # BCNB audit -> 409 AUDIT_ACTION_TYPE_MISMATCH
                res_bcnb = client.post(
                    f"/api/googleform/audits/{bcnb_audit_id}/resolve",
                    json={
                        "resolution": "CONFIRMED_SUBMITTED",
                        "confirm_manual_check": True,
                    },
                    headers=op_headers,
                )
                self.assertEqual(res_bcnb.status_code, 409)
                self.assertEqual(
                    res_bcnb.json()["detail"]["code"], "AUDIT_ACTION_TYPE_MISMATCH"
                )

                # Not found -> 404
                res_404 = client.post(
                    "/api/googleform/audits/888888/resolve",
                    json={
                        "resolution": "CONFIRMED_SUBMITTED",
                        "confirm_manual_check": True,
                    },
                    headers=op_headers,
                )
                self.assertEqual(res_404.status_code, 404)
                self.assertEqual(res_404.json()["detail"]["code"], "AUDIT_NOT_FOUND")

                # Valid resolution -> 200 and zero PII in log_message
                logged_messages: list[str] = []
                with patch(
                    "api.googleform_routes.log_message",
                    side_effect=lambda msg, *a, **kw: logged_messages.append(str(msg)),
                ):
                    res_ok = client.post(
                        f"/api/googleform/audits/{audit1_id}/resolve",
                        json={
                            "resolution": "CONFIRMED_SUBMITTED",
                            "confirm_manual_check": True,
                            "note": "Đã thấy phản hồi trên sheet.",
                        },
                        headers=op_headers,
                    )
                self.assertEqual(res_ok.status_code, 200)
                ok_data = res_ok.json()
                self.assertEqual(ok_data["audit_id"], audit1_id)
                self.assertEqual(ok_data["resolution"], "CONFIRMED_SUBMITTED")
                self.assertEqual(ok_data["outcome"], "VERIFIED")
                self.assertTrue(logged_messages)
                for msg in logged_messages:
                    self.assertNotIn("Nguyễn Văn Minh Trí", msg)
                    self.assertNotIn("Minh Trí", msg)

                # Re-resolving returns 409 AUDIT_ALREADY_RESOLVED
                res_dup = client.post(
                    f"/api/googleform/audits/{audit1_id}/resolve",
                    json={
                        "resolution": "CONFIRMED_NOT_SUBMITTED",
                        "confirm_manual_check": True,
                    },
                    headers=op_headers,
                )
                self.assertEqual(res_dup.status_code, 409)
                self.assertEqual(
                    res_dup.json()["detail"]["code"], "AUDIT_ALREADY_RESOLVED"
                )

                # List now only has the running job audit
                res_after = client.get("/api/googleform/unresolved-audits")
                self.assertEqual(res_after.status_code, 200)
                self.assertEqual(res_after.json()["count"], 1)
                self.assertEqual(res_after.json()["items"][0]["audit_id"], audit2_id)

                # Once running job finishes, operator can resolve it as CONFIRMED_NOT_SUBMITTED -> FAILED
                async def _finish_running():
                    with database.database_context(settings.database_path):
                        await container.job_repo.update_job(
                            res_after.json()["items"][0]["job_id"],
                            status="FAILED",
                            progress=100,
                        )

                asyncio.run(_finish_running())
                res_not_sub = client.post(
                    f"/api/googleform/audits/{audit2_id}/resolve",
                    json={
                        "resolution": "CONFIRMED_NOT_SUBMITTED",
                        "confirm_manual_check": True,
                    },
                    headers=op_headers,
                )
                self.assertEqual(res_not_sub.status_code, 200)
                self.assertEqual(res_not_sub.json()["outcome"], "FAILED")
                self.assertEqual(
                    res_not_sub.json()["resolution"], "CONFIRMED_NOT_SUBMITTED"
                )
                res_empty = client.get("/api/googleform/unresolved-audits")
                self.assertEqual(res_empty.status_code, 200)
                self.assertEqual(res_empty.json()["count"], 0)


if __name__ == "__main__":
    unittest.main()
