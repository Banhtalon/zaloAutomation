import asyncio
import tempfile
import unittest
from pathlib import Path

from db.database import database_context, init_db
from repositories.job_repository import JobRepository
from repositories.zalo_batch_repository import ZaloBatchRepository


def target(index: int) -> dict:
    return {
        "group_name": f"MindX - VT-JSB{index:02d}",
        "person": "Teacher",
        "class_code": f"VT-JSB{index:02d}",
        "lesson": "12",
        "class_date": "24/08/2026",
        "class_date_iso": "2026-08-24",
        "week": 35,
        "year": 2026,
    }


class ZaloBatchRepositoryTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.path = str(Path(self.directory.name) / "batch.sqlite3")
        init_db(self.path)
        self.context = database_context(self.path)
        self.context.__enter__()
        self.jobs = JobRepository()
        self.targets = ZaloBatchRepository()

    async def asyncTearDown(self):
        self.context.__exit__(None, None, None)
        self.directory.cleanup()

    async def _job(self) -> int:
        return await self.jobs.create_job("ZALO_SCAN", {"execution_mode": "dry-run"})

    async def test_duplicate_target_rolls_back_batch(self):
        job_id = await self._job()
        with self.assertRaises(ValueError):
            await self.targets.seed_targets(job_id, [target(1), target(1)])
        self.assertEqual(await self.targets.list_for_job(job_id), [])

    async def test_two_workers_claim_each_target_exactly_once(self):
        job_id = await self._job()
        await self.targets.seed_targets(job_id, [target(i) for i in range(50)])

        async def consume(owner: str) -> list[int]:
            claimed = []
            while True:
                item = await self.targets.claim_scan(job_id, owner)
                if item is None:
                    return claimed
                claimed.append(item["id"])
                await self.targets.complete_scan(
                    item["id"], status="VERIFIED", result={"owner": owner}
                )

        left, right = await asyncio.gather(consume("worker-1"), consume("worker-2"))
        claimed = left + right
        self.assertEqual(len(claimed), 50)
        self.assertEqual(len(set(claimed)), 50)
        summary = await self.targets.summary(job_id)
        self.assertEqual(summary["scan"], {"VERIFIED": 50})

    async def test_stress_twenty_batches_fifty_targets(self):
        for round_index in range(20):
            job_id = await self._job()
            await self.targets.seed_targets(job_id, [target(i) for i in range(50)])

            async def consume(owner: str) -> list[int]:
                claimed = []
                while item := await self.targets.claim_scan(job_id, owner):
                    claimed.append(item["id"])
                    await self.targets.complete_scan(
                        item["id"],
                        status="VERIFIED" if item["id"] % 2 else "SKIPPED",
                        result={"round": round_index, "owner": owner},
                    )
                return claimed

            claimed = sum(
                await asyncio.gather(consume("worker-a"), consume("worker-b")),
                [],
            )
            self.assertEqual(len(claimed), 50)
            self.assertEqual(len(set(claimed)), 50)
            summary = await self.targets.summary(job_id)
            self.assertEqual(sum(summary["scan"].values()), 50)

    async def test_interrupted_write_is_unknown_not_retried(self):
        job_id = await self._job()
        await self.targets.seed_targets(job_id, [target(1)])
        scan = await self.targets.claim_scan(job_id, "scan-worker")
        await self.targets.complete_scan(
            scan["id"], status="VERIFIED", result={}, write_ready=True
        )
        write = await self.targets.claim_write(job_id, "write-worker")
        self.assertIsNotNone(write)
        recovered = await self.targets.recover_interrupted(job_id)
        self.assertEqual(recovered["write_unknown"], 1)
        self.assertIsNone(await self.targets.claim_write(job_id, "other-worker"))
        item = (await self.targets.list_for_job(job_id))[0]
        self.assertEqual(item["write_status"], "OUTCOME_UNKNOWN")
        await self.jobs.update_job(job_id, status="FAILED", progress=100)
        self.assertEqual(await self.jobs.prepare_recovery(), [job_id])
        self.assertEqual((await self.jobs.get_job(job_id))["status"], "PENDING")

    async def test_production_recovery_requeues_only_durable_target_batch(self):
        job_id = await self.jobs.create_job(
            "ZALO_SCAN",
            {"execution_mode": "production", "scan_plan": {"version": 1}},
            recoverable=False,
            mutates_external=True,
        )
        await self.targets.seed_targets(job_id, [target(2)])
        self.assertTrue(await self.jobs.claim_lease(job_id, "worker-a", 30))
        scan = await self.targets.claim_scan(job_id, "scan-worker")
        await self.targets.complete_scan(
            scan["id"], status="VERIFIED", result={}, write_ready=True
        )
        self.assertIsNotNone(
            await self.targets.claim_write(job_id, "write-worker")
        )

        self.assertEqual(await self.jobs.prepare_recovery(), [job_id])
        self.assertEqual((await self.jobs.get_job(job_id))["status"], "PENDING")
        recovered = await self.targets.recover_interrupted(job_id)
        self.assertEqual(recovered["write_unknown"], 1)
        item = (await self.targets.list_for_job(job_id))[0]
        self.assertEqual(item["write_status"], "OUTCOME_UNKNOWN")

    async def test_complete_write_rejects_invalid_statuses_and_persists_valid_terminal_statuses(
        self,
    ):
        job_id = await self._job()
        terminal_statuses = (
            "DRY_RUN",
            "VERIFIED",
            "ALREADY_DONE",
            "FAILED_BEFORE_WRITE",
            "OUTCOME_UNKNOWN",
            "BLOCKED_BATCH_HALT",
        )
        await self.targets.seed_targets(
            job_id,
            [target(i) for i in range(1, len(terminal_statuses) + 1)],
        )

        claimed_writes: list[dict] = []
        for idx in range(1, len(terminal_statuses) + 1):
            scan = await self.targets.claim_scan(job_id, "scan-worker")
            self.assertIsNotNone(scan)
            await self.targets.complete_scan(
                scan["id"],
                status="VERIFIED",
                result={"scan_target": target(idx), "evidence_state": "SUBMITTED_VERIFIED"},
                write_ready=True,
            )
            write = await self.targets.claim_write(job_id, "write-worker")
            self.assertIsNotNone(write)
            claimed_writes.append(write)

        # Invalid or non-terminal write statuses must raise ValueError and leave row RUNNING
        first_write = claimed_writes[0]
        for bad_status in ("SKIPPED", "PENDING", "RUNNING", "NOT_READY", "INVALID_STATUS"):
            with self.assertRaises(ValueError, msg=f"bad_status={bad_status}"):
                await self.targets.complete_write(
                    first_write["id"],
                    status=bad_status,
                    result={"should_not_persist": True},
                )
        still_running = next(
            row
            for row in await self.targets.list_for_job(job_id)
            if row["id"] == first_write["id"]
        )
        self.assertEqual(still_running["write_status"], "RUNNING")
        self.assertEqual(still_running["claim_owner"], "write-worker")

        # Valid terminal write statuses persist cleanly with updated result and metadata
        for write_row, valid_status in zip(claimed_writes, terminal_statuses, strict=True):
            err_code = "TARGET_NOT_UPDATED" if valid_status == "FAILED_BEFORE_WRITE" else None
            err_msg = "Skipped before BCNB write" if valid_status == "FAILED_BEFORE_WRITE" else None
            await self.targets.complete_write(
                write_row["id"],
                status=valid_status,
                result={
                    "class_code": write_row["class_code"],
                    "persisted_write_status": valid_status,
                },
                error_code=err_code,
                error_message=err_msg,
            )

        rows_by_id = {row["id"]: row for row in await self.targets.list_for_job(job_id)}
        for write_row, valid_status in zip(claimed_writes, terminal_statuses, strict=True):
            persisted = rows_by_id[write_row["id"]]
            self.assertEqual(persisted["write_status"], valid_status)
            self.assertEqual(
                persisted["result"]["persisted_write_status"],
                valid_status,
            )
            self.assertIsNone(persisted["claim_owner"])
            self.assertIsNone(persisted["claim_phase"])
            if valid_status == "FAILED_BEFORE_WRITE":
                self.assertEqual(persisted["error_code"], "TARGET_NOT_UPDATED")
                self.assertEqual(persisted["error_message"], "Skipped before BCNB write")

        # Calling complete_write again on an already-terminal row fails closed
        with self.assertRaises(RuntimeError):
            await self.targets.complete_write(
                first_write["id"],
                status="VERIFIED",
                result={"duplicate": True},
            )


if __name__ == "__main__":
    unittest.main()
