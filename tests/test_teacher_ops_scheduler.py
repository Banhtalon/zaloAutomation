from __future__ import annotations

from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from repositories.job_repository import JobQueueFullError, JobStateError
from services.teacher_ops_scheduler import (
    MAX_TEACHER_OPS_SCHEDULE_TIMES,
    TeacherOpsScheduler,
    compute_next_run_iso,
    parse_schedule_times,
)
from services.teacher_ops_service import TEACHER_OPS_JOB_TYPE


_VN_TZ = timezone(timedelta(hours=7))


class TeacherOpsSchedulerPureTests(unittest.TestCase):
    def test_parse_schedule_times_valid_and_invalid(self) -> None:
        self.assertEqual(parse_schedule_times("20:30, 08:00; 08:00"), ["08:00", "20:30"])
        self.assertEqual(parse_schedule_times(["09:15", "07:00"]), ["07:00", "09:15"])
        self.assertEqual(parse_schedule_times(""), [])

        with self.assertRaises(ValueError):
            parse_schedule_times("25:00")
        with self.assertRaises(ValueError):
            parse_schedule_times("8:00")
        with self.assertRaises(ValueError):
            parse_schedule_times("abc")
        with self.assertRaises(ValueError):
            parse_schedule_times(
                [f"0{i}:00" for i in range(MAX_TEACHER_OPS_SCHEDULE_TIMES + 1)]
            )

    def test_compute_next_run_iso(self) -> None:
        now_morning = datetime(2026, 12, 8, 7, 30, 0, tzinfo=_VN_TZ)
        self.assertEqual(
            compute_next_run_iso(True, ["08:00", "20:30"], now_vn=now_morning),
            "2026-12-08T08:00:00+07:00",
        )
        now_late = datetime(2026, 12, 8, 21, 0, 0, tzinfo=_VN_TZ)
        self.assertEqual(
            compute_next_run_iso(True, ["08:00", "20:30"], now_vn=now_late),
            "2026-12-09T08:00:00+07:00",
        )
        self.assertIsNone(compute_next_run_iso(False, ["08:00"], now_vn=now_morning))
        self.assertIsNone(compute_next_run_iso(True, [], now_vn=now_morning))


class TeacherOpsSchedulerBehaviorTests(unittest.IsolatedAsyncioTestCase):
    async def test_config_persistence_and_trigger_lifecycle(self) -> None:
        with tempfile.TemporaryDirectory() as root:
            scheduler = TeacherOpsScheduler(runtime_root=root, default_enabled=False)
            with patch.dict(os.environ, {"ZALO_QUALITY_ISOLATED": "0"}):
                initial = scheduler.get_status(
                    now_vn=datetime(2026, 12, 8, 7, 0, 0, tzinfo=_VN_TZ)
                )
                self.assertFalse(initial["enabled"])
                self.assertIsNone(initial["next_run_at"])

                with self.assertRaises(ValueError):
                    scheduler.update_config(enabled=True, times=[])

                updated = scheduler.update_config(
                    enabled=True,
                    times="20:30, 08:00",
                    now_vn=datetime(2026, 12, 8, 7, 0, 0, tzinfo=_VN_TZ),
                )
                self.assertTrue(updated["enabled"])
                self.assertEqual(updated["times"], ["08:00", "20:30"])
                self.assertEqual(updated["next_run_at"], "2026-12-08T08:00:00+07:00")

                # Persisted across fresh instance
                reloaded = TeacherOpsScheduler(runtime_root=root, default_enabled=False)
                self.assertTrue(reloaded.get_status()["enabled"])
                self.assertEqual(reloaded.get_status()["times"], ["08:00", "20:30"])

                job_repo = MagicMock()
                job_repo.get_latest_job = AsyncMock(return_value=None)
                job_repo.create_job = AsyncMock(return_value=701)
                job_repo.update_job = AsyncMock()
                dispatcher = MagicMock()
                dispatcher.schedule_job = MagicMock()
                workflow = MagicMock()
                workflow.is_running.return_value = False

                # Not due at 07:59
                r_not_due = await reloaded.maybe_trigger_once(
                    job_repo=job_repo,
                    dispatcher=dispatcher,
                    workflow_coordinator=workflow,
                    now_vn=datetime(2026, 12, 8, 7, 59, 0, tzinfo=_VN_TZ),
                )
                self.assertFalse(r_not_due["triggered"])
                self.assertEqual(r_not_due["reason"], "NOT_DUE")

                # Due at 08:00 -> creates read-only TEACHER_OPS_SYNC job & schedules it
                slot_dt = datetime(2026, 12, 8, 8, 0, 15, tzinfo=_VN_TZ)
                r_fire = await reloaded.maybe_trigger_once(
                    job_repo=job_repo,
                    dispatcher=dispatcher,
                    workflow_coordinator=workflow,
                    now_vn=slot_dt,
                )
                self.assertTrue(r_fire["triggered"])
                self.assertEqual(r_fire["job_id"], 701)
                job_repo.create_job.assert_awaited_once()
                call_args = job_repo.create_job.await_args
                self.assertEqual(call_args.args[0], TEACHER_OPS_JOB_TYPE)
                self.assertFalse(call_args.kwargs["mutates_external"])
                dispatcher.schedule_job.assert_called_once_with(701)

                # Same minute slot must not double-fire even after reload
                reloaded2 = TeacherOpsScheduler(runtime_root=root, default_enabled=False)
                r_dup = await reloaded2.maybe_trigger_once(
                    job_repo=job_repo,
                    dispatcher=dispatcher,
                    workflow_coordinator=workflow,
                    now_vn=datetime(2026, 12, 8, 8, 0, 45, tzinfo=_VN_TZ),
                )
                self.assertFalse(r_dup["triggered"])
                self.assertEqual(r_dup["reason"], "ALREADY_FIRED")

    async def test_fail_closed_isolated_busy_and_error_guards(self) -> None:
        with tempfile.TemporaryDirectory() as root:
            scheduler = TeacherOpsScheduler(runtime_root=root, default_enabled=True, default_times=["08:00", "20:30"])
            job_repo = MagicMock()
            job_repo.get_latest_job = AsyncMock(return_value=None)
            job_repo.create_job = AsyncMock(return_value=702)
            job_repo.update_job = AsyncMock()
            dispatcher = MagicMock()
            dispatcher.schedule_job = MagicMock()
            workflow = MagicMock()
            workflow.is_running.return_value = False

            # 1. Isolated quality mode -> fail closed
            with patch.dict(os.environ, {"ZALO_QUALITY_ISOLATED": "1"}):
                r_iso = await scheduler.maybe_trigger_once(
                    job_repo=job_repo,
                    dispatcher=dispatcher,
                    workflow_coordinator=workflow,
                    now_vn=datetime(2026, 12, 8, 8, 0, 0, tzinfo=_VN_TZ),
                )
                self.assertFalse(r_iso["triggered"])
                self.assertEqual(r_iso["reason"], "ISOLATED_MODE")
                self.assertTrue(scheduler.get_status()["isolated_blocked"])

            # 2. Workflow busy -> skips cleanly
            with patch.dict(os.environ, {"ZALO_QUALITY_ISOLATED": "0"}):
                workflow.is_running.return_value = True
                r_wf = await scheduler.maybe_trigger_once(
                    job_repo=job_repo,
                    dispatcher=dispatcher,
                    workflow_coordinator=workflow,
                    now_vn=datetime(2026, 12, 8, 8, 0, 0, tzinfo=_VN_TZ),
                )
                self.assertFalse(r_wf["triggered"])
                self.assertEqual(r_wf["reason"], "WORKFLOW_ACTIVE")

                # 3. Active job busy -> skips cleanly on next slot
                workflow.is_running.return_value = False
                job_repo.get_latest_job = AsyncMock(return_value={"id": 99, "status": "RUNNING"})
                r_busy = await scheduler.maybe_trigger_once(
                    job_repo=job_repo,
                    dispatcher=dispatcher,
                    workflow_coordinator=workflow,
                    now_vn=datetime(2026, 12, 8, 20, 30, 0, tzinfo=_VN_TZ),
                )
                self.assertFalse(r_busy["triggered"])
                self.assertEqual(r_busy["reason"], "ACTIVE_JOB_BUSY")

                # 4. JobStateError race -> skips cleanly
                job_repo.get_latest_job = AsyncMock(return_value=None)
                job_repo.create_job = AsyncMock(side_effect=JobStateError("race"))
                r_race = await scheduler.maybe_trigger_once(
                    job_repo=job_repo,
                    dispatcher=dispatcher,
                    workflow_coordinator=workflow,
                    now_vn=datetime(2026, 12, 9, 8, 0, 0, tzinfo=_VN_TZ),
                )
                self.assertFalse(r_race["triggered"])
                self.assertEqual(r_race["reason"], "ACTIVE_JOB_BUSY")

                # 5. JobQueueFullError -> marks job FAILED and skips cleanly
                job_repo.create_job = AsyncMock(return_value=703)
                dispatcher.schedule_job = MagicMock(side_effect=JobQueueFullError("full", limit=8))
                r_q = await scheduler.maybe_trigger_once(
                    job_repo=job_repo,
                    dispatcher=dispatcher,
                    workflow_coordinator=workflow,
                    now_vn=datetime(2026, 12, 9, 20, 30, 0, tzinfo=_VN_TZ),
                )
                self.assertFalse(r_q["triggered"])
                self.assertEqual(r_q["reason"], "QUEUE_FULL")
                job_repo.update_job.assert_awaited()

                # 6. Corrupted JSON falls back cleanly to defaults
                Path(root, "teacher_ops_schedule.json").write_text("{corrupt", encoding="utf-8")
                self.assertTrue(scheduler.get_status()["enabled"])


if __name__ == "__main__":
    unittest.main()
