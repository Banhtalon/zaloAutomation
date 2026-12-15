from datetime import datetime
import hashlib
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from core.time_utils import BUSINESS_TIMEZONE
from db.database import database_context, init_db
from repositories.audit_repository import AuditRepository
from repositories.evidence_repository import EvidenceRepository
from repositories.job_repository import JobRepository
from services.bcnb_actions import (
    _CLICK_CHECKBOX_FALLBACK_JS,
    _UPDATE_CHECKER_NOTE_JS,
    BcnbBeforeWriteError,
    BcnbConflictAfterWriteError,
    BcnbOutcomeUnknownError,
    execute_verified_checkbox_action,
    execute_verified_checker_note_action,
    merge_checker_issue_note,
    split_checker_issue_note,
)


class BcnbActionTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        super().setUp()
        log_patcher = patch("services.bcnb_actions.log_message")
        self.mock_log_message = log_patcher.start()
        self.addCleanup(log_patcher.stop)
        bcnb_log_patcher = patch("services.zalo_bcnb_service.log_message")
        self.mock_bcnb_log_message = bcnb_log_patcher.start()
        self.addCleanup(bcnb_log_patcher.stop)

    def make_dependencies(self):
        checkbox = AsyncMock()
        checkbox.is_checked.return_value = False
        confirm = AsyncMock()
        confirm.count.return_value = 0
        page = MagicMock()
        page.locator.return_value.first = confirm
        audit_repo = AsyncMock()
        audit_repo.record_intent.return_value = (
            {"id": 7, "outcome": "INTENT_RECORDED"},
            True,
        )
        job_repo = AsyncMock()
        return page, checkbox, audit_repo, job_repo

    async def execute(self, persisted):
        page, checkbox, audit_repo, job_repo = self.make_dependencies()
        readback = AsyncMock()
        if isinstance(persisted, BaseException):
            readback.side_effect = persisted
        else:
            readback.return_value = persisted
        with (
            patch("services.bcnb_actions.verify_checkbox_persisted", readback),
            patch("services.bcnb_actions.asyncio.sleep", AsyncMock()),
        ):
            result = await execute_verified_checkbox_action(
                page=page,
                checkbox=checkbox,
                audit_repo=audit_repo,
                job_repo=job_repo,
                job_id=3,
                action_key="test-action",
                action_type="BCNB_REPORT_TICK",
                class_code="VT-JSB14",
                column_kind="report",
                week=27,
                year=2026,
                lesson="14",
                execution_mode="production",
                reason={"test": True},
            )
        return result, audit_repo

    async def test_verified_is_recorded_only_after_server_readback(self):
        result, audit_repo = await self.execute(True)
        self.assertEqual(result, "VERIFIED")
        self.assertEqual(
            audit_repo.complete_action.await_args.kwargs["outcome"], "VERIFIED"
        )

    async def test_unchecked_server_readback_is_failed(self):
        with self.assertRaises(RuntimeError):
            await self.execute(False)

    async def test_unreadable_server_state_is_unknown_not_verified(self):
        with self.assertRaises(RuntimeError):
            await self.execute(RuntimeError("reload failed"))
        # Exercise again to inspect the terminal audit call without hiding the exception.
        page, checkbox, audit_repo, job_repo = self.make_dependencies()
        with (
            patch(
                "services.bcnb_actions.verify_checkbox_persisted",
                AsyncMock(side_effect=RuntimeError("reload failed")),
            ),
            patch("services.bcnb_actions.asyncio.sleep", AsyncMock()),
        ):
            with self.assertRaises(RuntimeError):
                await execute_verified_checkbox_action(
                    page=page,
                    checkbox=checkbox,
                    audit_repo=audit_repo,
                    job_repo=job_repo,
                    job_id=3,
                    action_key="test-action",
                    action_type="BCNB_REPORT_TICK",
                    class_code="VT-JSB14",
                    column_kind="report",
                    week=27,
                    year=2026,
                    lesson="14",
                    execution_mode="production",
                    reason={"test": True},
                )
        outcomes = [call.kwargs["outcome"] for call in audit_repo.complete_action.await_args_list]
        self.assertEqual(outcomes, ["UNKNOWN"])

    async def test_evidence_path_without_sha256_is_rejected_before_intent(self):
        page, checkbox, audit_repo, job_repo = self.make_dependencies()
        with self.assertRaises(ValueError):
            await execute_verified_checkbox_action(
                page=page,
                checkbox=checkbox,
                audit_repo=audit_repo,
                job_repo=job_repo,
                job_id=3,
                action_key="test-action",
                action_type="BCNB_REPORT_TICK",
                class_code="VT-JSB14",
                column_kind="report",
                week=27,
                year=2026,
                lesson="14",
                execution_mode="dry-run",
                reason={"test": True},
                evidence_path="/static/proof.png",
            )
        audit_repo.record_intent.assert_not_awaited()

    async def test_sha256_is_written_directly_to_bcnb_audit(self):
        page, checkbox, audit_repo, job_repo = self.make_dependencies()
        evidence_repo = AsyncMock()
        evidence_repo.get_by_public_path.return_value = None
        with patch("services.bcnb_actions.EvidenceRepository", return_value=evidence_repo):
            await execute_verified_checkbox_action(
                page=page,
                checkbox=checkbox,
                audit_repo=audit_repo,
                job_repo=job_repo,
                job_id=3,
                action_key="test-action",
                action_type="BCNB_REPORT_TICK",
                class_code="VT-JSB14",
                column_kind="report",
                week=27,
                year=2026,
                lesson="14",
                execution_mode="dry-run",
                reason={"test": True},
                evidence_path="/static/proof.png",
                evidence_sha256="B" * 64,
            )
        self.assertEqual(
            audit_repo.record_intent.await_args.kwargs["evidence_sha256"],
            "B" * 64,
        )

    async def test_dry_run_never_clicks_checkbox(self):
        page, checkbox, audit_repo, job_repo = self.make_dependencies()

        result = await execute_verified_checkbox_action(
            page=page,
            checkbox=checkbox,
            audit_repo=audit_repo,
            job_repo=job_repo,
            job_id=3,
            action_key="dry-run-action",
            action_type="BCNB_REPORT_TICK",
            class_code="VT-JSB14",
            column_kind="report",
            week=27,
            year=2026,
            lesson="14",
            execution_mode="dry-run",
            reason={"test": True},
        )

        self.assertEqual(result, "DRY_RUN")
        checkbox.check.assert_not_awaited()
        job_repo.ensure_not_cancelled.assert_not_awaited()
        self.assertEqual(
            audit_repo.complete_action.await_args.kwargs,
            {"outcome": "DRY_RUN", "after_state": {"checked": False}},
        )

    async def test_already_checked_production_state_is_audited_without_clicking(self):
        page, checkbox, audit_repo, job_repo = self.make_dependencies()
        checkbox.is_checked.return_value = True
        result = await execute_verified_checkbox_action(
            page=page,
            checkbox=checkbox,
            audit_repo=audit_repo,
            job_repo=job_repo,
            job_id=3,
            action_key="lesson-14-observation",
            action_type="BCNB_REPORT_TICK",
            class_code="VT-JSB14",
            column_kind="report",
            week=27,
            year=2026,
            lesson="14",
            execution_mode="production",
            reason={"lesson_14_exemption": True},
        )
        self.assertEqual(result, "VERIFIED")
        checkbox.check.assert_not_awaited()
        self.assertEqual(
            audit_repo.complete_action.await_args.kwargs,
            {"outcome": "VERIFIED", "after_state": {"checked": True}},
        )

    async def test_check_state_unchanged_retries_and_falls_back_to_dom_click_with_readback(self):
        # Case A: First check(force=True) fails with "did not change its state", second check(force=True) succeeds
        page, checkbox, audit_repo, job_repo = self.make_dependencies()
        checkbox.check = AsyncMock(
            side_effect=[
                RuntimeError("Locator.check: Clicking the checkbox did not change its state"),
                None,
            ]
        )
        checkbox.evaluate = AsyncMock(return_value=None)
        with (
            patch("services.bcnb_actions.verify_checkbox_persisted", AsyncMock(return_value=True)),
            patch("services.bcnb_actions.asyncio.sleep", AsyncMock()),
        ):
            result_a = await execute_verified_checkbox_action(
                page=page,
                checkbox=checkbox,
                audit_repo=audit_repo,
                job_repo=job_repo,
                job_id=440,
                action_key="retry-check-ok",
                action_type="BCNB_REPORT_TICK",
                class_code="VT-ROB-PREI14",
                column_kind="report",
                week=44,
                year=2026,
                lesson="4",
                execution_mode="production",
                reason={"test": True},
            )
        self.assertEqual(result_a, "VERIFIED")
        self.assertEqual(checkbox.check.await_count, 2)

        # Case B: Both check(force=True) attempts fail with "did not change its state";
        # row-verified DOM click evaluate returns True and server readback confirms persistence
        page_b, checkbox_b, audit_repo_b, job_repo_b = self.make_dependencies()
        checkbox_b.check = AsyncMock(
            side_effect=[
                RuntimeError("Locator.check: Clicking the checkbox did not change its state"),
                RuntimeError("Locator.check: Clicking the checkbox did not change its state"),
            ]
        )
        checkbox_b.evaluate = AsyncMock(side_effect=[None, True])
        with (
            patch("services.bcnb_actions.verify_checkbox_persisted", AsyncMock(return_value=True)),
            patch("services.bcnb_actions.asyncio.sleep", AsyncMock()),
        ):
            result_b = await execute_verified_checkbox_action(
                page=page_b,
                checkbox=checkbox_b,
                audit_repo=audit_repo_b,
                job_repo=job_repo_b,
                job_id=440,
                action_key="dom-fallback-ok",
                action_type="BCNB_REPORT_TICK",
                class_code="VT-ROB-PREI14",
                column_kind="report",
                week=44,
                year=2026,
                lesson="4",
                execution_mode="production",
                reason={"test": True},
            )
        self.assertEqual(result_b, "VERIFIED")
        self.assertEqual(checkbox_b.check.await_count, 2)
        self.assertEqual(checkbox_b.evaluate.await_count, 2)

        # Case C: Both check(force=True) attempts fail and DOM fallback returns False -> fails closed
        page_c, checkbox_c, audit_repo_c, job_repo_c = self.make_dependencies()
        checkbox_c.check = AsyncMock(
            side_effect=[
                RuntimeError("Locator.check: Clicking the checkbox did not change its state"),
                RuntimeError("Locator.check: Clicking the checkbox did not change its state"),
            ]
        )
        checkbox_c.evaluate = AsyncMock(side_effect=[None, False])
        with (
            patch("services.bcnb_actions.verify_checkbox_persisted", AsyncMock(return_value=False)),
            patch("services.bcnb_actions.asyncio.sleep", AsyncMock()),
        ):
            with self.assertRaisesRegex(RuntimeError, "did not change its state"):
                await execute_verified_checkbox_action(
                    page=page_c,
                    checkbox=checkbox_c,
                    audit_repo=audit_repo_c,
                    job_repo=job_repo_c,
                    job_id=440,
                    action_key="dom-fallback-fail",
                    action_type="BCNB_REPORT_TICK",
                    class_code="VT-ROB-PREI14",
                    column_kind="report",
                    week=44,
                    year=2026,
                    lesson="4",
                    execution_mode="production",
                    reason={"test": True},
                )
        self.assertEqual(
            audit_repo_c.complete_action.await_args.kwargs["outcome"], "FAILED"
        )

        # Case D: Cancellation or should_halt triggered during the second check(force=True)
        # must abort BEFORE calling the DOM click fallback evaluate
        page_d1, checkbox_d1, audit_repo_d1, job_repo_d1 = self.make_dependencies()
        checkbox_d1.check = AsyncMock(
            side_effect=[
                RuntimeError("Locator.check: Clicking the checkbox did not change its state"),
                RuntimeError("Locator.check: Clicking the checkbox did not change its state"),
            ]
        )
        checkbox_d1.evaluate = AsyncMock(side_effect=[None, True])
        job_repo_d1.ensure_not_cancelled = AsyncMock(
            side_effect=[None, None, None, None, RuntimeError("Job cancelled before DOM fallback")]
        )
        with (
            patch("services.bcnb_actions.verify_checkbox_persisted", AsyncMock(return_value=False)),
            patch("services.bcnb_actions.asyncio.sleep", AsyncMock()),
        ):
            with self.assertRaisesRegex(RuntimeError, "Job cancelled before DOM fallback"):
                await execute_verified_checkbox_action(
                    page=page_d1,
                    checkbox=checkbox_d1,
                    audit_repo=audit_repo_d1,
                    job_repo=job_repo_d1,
                    job_id=440,
                    action_key="cancel-before-dom-fallback",
                    action_type="BCNB_REPORT_TICK",
                    class_code="VT-ROB-PREI14",
                    column_kind="report",
                    week=44,
                    year=2026,
                    lesson="4",
                    execution_mode="production",
                    reason={"test": True},
                )
        # Only scrollIntoView evaluate ran (1 call); DOM click evaluate was never called
        self.assertEqual(checkbox_d1.evaluate.await_count, 1)

        page_d2, checkbox_d2, audit_repo_d2, job_repo_d2 = self.make_dependencies()
        halt_checks = 0

        def _halt_on_fallback_check() -> bool:
            nonlocal halt_checks
            halt_checks += 1
            return halt_checks >= 4

        checkbox_d2.check = AsyncMock(
            side_effect=[
                RuntimeError("Locator.check: Clicking the checkbox did not change its state"),
                RuntimeError("Locator.check: Clicking the checkbox did not change its state"),
            ]
        )
        checkbox_d2.evaluate = AsyncMock(side_effect=[None, True])
        with (
            patch("services.bcnb_actions.verify_checkbox_persisted", AsyncMock(return_value=False)),
            patch("services.bcnb_actions.asyncio.sleep", AsyncMock()),
        ):
            with self.assertRaisesRegex(RuntimeError, "did not change its state"):
                await execute_verified_checkbox_action(
                    page=page_d2,
                    checkbox=checkbox_d2,
                    audit_repo=audit_repo_d2,
                    job_repo=job_repo_d2,
                    job_id=440,
                    action_key="halt-before-dom-fallback",
                    action_type="BCNB_REPORT_TICK",
                    class_code="VT-ROB-PREI14",
                    column_kind="report",
                    week=44,
                    year=2026,
                    lesson="4",
                    execution_mode="production",
                    reason={"test": True},
                    should_halt=_halt_on_fallback_check,
                )
        self.assertEqual(checkbox_d2.evaluate.await_count, 1)

        # Case E: Execute _CLICK_CHECKBOX_FALLBACK_JS directly in Node.js to verify strict
        # column-bound matching (preventing STT/ordinal 4 from matching expected lesson 4 when actual lesson is 5)
        js_harness = f"""
        const fn = {_CLICK_CHECKBOX_FALLBACK_JS};
        const makeCell = (text) => ({{ innerText: text, textContent: text }});
        const makeDom = ({{ headers, rowCells, hasRow = true, disabled = false }}) => {{
          let clicks = 0;
          const headerTr = {{
            querySelectorAll: (sel) => (sel.includes('th') ? headers.map(makeCell) : []),
          }};
          const dataTr = {{
            querySelectorAll: (sel) => (sel === 'td' ? rowCells.map(makeCell) : []),
          }};
          const table = {{
            querySelectorAll: (sel) => (sel === 'tr' ? [headerTr, dataTr] : []),
          }};
          dataTr.closest = (sel) => (sel === 'table' ? table : null);
          const el = {{
            disabled,
            checked: false,
            closest: (sel) => (sel === 'tr' && hasRow ? dataTr : null),
            click: () => {{
              clicks += 1;
              el.checked = true;
            }},
          }};
          return {{ el, getClicks: () => clicks }};
        }};

        const stdHeaders = ['STT', 'Mã lớp', 'Buổi', 'Ngày học', 'NX Zalo'];

        // 1) Exact match on Mã lớp and Buổi columns -> clicks once and returns true
        const c1 = makeDom({{ headers: stdHeaders, rowCells: ['13', 'VT-ROB-PREI14', '4', '31/10/2026', ''] }});
        const r1 = fn(c1.el, {{ classCode: 'VT-ROB-PREI14', lesson: '4' }});

        // 2) STT is '4', Mã lớp matches, but actual Buổi column is '5' -> MUST NOT click
        const c2 = makeDom({{ headers: stdHeaders, rowCells: ['4', 'VT-ROB-PREI14', '5', '31/10/2026', ''] }});
        const r2 = fn(c2.el, {{ classCode: 'VT-ROB-PREI14', lesson: '4' }});

        // 3) Class code mismatch -> MUST NOT click
        const c3 = makeDom({{ headers: stdHeaders, rowCells: ['4', 'VT-OTHER-01', '4', '31/10/2026', ''] }});
        const r3 = fn(c3.el, {{ classCode: 'VT-ROB-PREI14', lesson: '4' }});

        // 4) Missing containing <tr> -> MUST NOT click
        const c4 = makeDom({{ headers: stdHeaders, rowCells: ['4', 'VT-ROB-PREI14', '4', '31/10/2026', ''], hasRow: false }});
        const r4 = fn(c4.el, {{ classCode: 'VT-ROB-PREI14', lesson: '4' }});

        // 5) Missing Buổi header when lesson is specified -> MUST NOT click
        const c5 = makeDom({{ headers: ['STT', 'Mã lớp', 'Ngày học'], rowCells: ['4', 'VT-ROB-PREI14', '31/10/2026'] }});
        const r5 = fn(c5.el, {{ classCode: 'VT-ROB-PREI14', lesson: '4' }});

        // 6) Disabled checkbox -> MUST NOT click
        const c6 = makeDom({{ headers: stdHeaders, rowCells: ['13', 'VT-ROB-PREI14', '4', '31/10/2026', ''], disabled: true }});
        const r6 = fn(c6.el, {{ classCode: 'VT-ROB-PREI14', lesson: '4' }});

        console.log(JSON.stringify({{
          r1: {{ ok: r1, clicks: c1.getClicks() }},
          r2: {{ ok: r2, clicks: c2.getClicks() }},
          r3: {{ ok: r3, clicks: c3.getClicks() }},
          r4: {{ ok: r4, clicks: c4.getClicks() }},
          r5: {{ ok: r5, clicks: c5.getClicks() }},
          r6: {{ ok: r6, clicks: c6.getClicks() }},
        }}));
        """
        proc = subprocess.run(
            ["node", "-e", js_harness],
            capture_output=True,
            text=True,
            check=True,
            timeout=10,
        )
        js_out = json.loads(proc.stdout.strip())
        self.assertEqual(js_out["r1"], {"ok": True, "clicks": 1})
        self.assertEqual(js_out["r2"], {"ok": False, "clicks": 0})
        self.assertEqual(js_out["r3"], {"ok": False, "clicks": 0})
        self.assertEqual(js_out["r4"], {"ok": False, "clicks": 0})
        self.assertEqual(js_out["r5"], {"ok": False, "clicks": 0})
        self.assertEqual(js_out["r6"], {"ok": False, "clicks": 0})

    def test_merge_and_split_checker_issue_note_preserve_manual_and_nested_brackets(self):
        self.assertEqual(split_checker_issue_note("+ Ghi chú QC"), ("", []))
        sample_auto = [
            "[LMS] Chưa ghi nội dung bài học",
            "[Zalo] Báo cáo Zalo ghi sai ngày học (ghi 23/10/2026, lịch BCNB 24/10/2026)",
        ]
        merged_1 = merge_checker_issue_note(
            "GV báo xin nộp muộn [đã duyệt]",
            sample_auto,
        )
        self.assertEqual(
            merged_1,
            "GV báo xin nộp muộn [đã duyệt] | [LMS] Chưa ghi nội dung bài học; [Zalo] Báo cáo Zalo ghi sai ngày học (ghi 23/10/2026, lịch BCNB 24/10/2026)",
        )
        # Idempotent re-merge (even when proven_auto_issues is passed or deduplicated against existing)
        merged_2 = merge_checker_issue_note(
            merged_1,
            sample_auto,
            proven_auto_issues=sample_auto,
        )
        self.assertEqual(merged_2, merged_1)

        # Without provenance, direct [LMS]/[Zalo] segments are treated as manual and preserved
        manual_unproven, auto_unproven = split_checker_issue_note(merged_2)
        self.assertEqual(manual_unproven, merged_2)
        self.assertEqual(auto_unproven, [])
        self.assertEqual(merge_checker_issue_note(merged_2, []), merged_2)

        # With provenance (5.2.4), proven auto segments are split and can be cleared
        manual, auto_items = split_checker_issue_note(
            merged_2,
            proven_auto_issues=sample_auto,
        )
        self.assertEqual(manual, "GV báo xin nộp muộn [đã duyệt]")
        self.assertEqual(len(auto_items), 2)

        # Clearing resolved auto issues with provenance preserves manual note
        cleared = merge_checker_issue_note(
            merged_2,
            [],
            proven_auto_issues=sample_auto,
        )
        self.assertEqual(cleared, "GV báo xin nộp muộn [đã duyệt]")

        # Legacy [Auto QC: ...] note without provenance is preserved byte-for-byte; with provenance it is unwrapped
        legacy_unproven = merge_checker_issue_note(
            "[Auto QC: [LMS] Chưa ghi nội dung bài học]",
            [],
        )
        self.assertEqual(legacy_unproven, "[Auto QC: [LMS] Chưa ghi nội dung bài học]")
        legacy_cleared = merge_checker_issue_note(
            "[Auto QC: [LMS] Chưa ghi nội dung bài học]",
            [],
            proven_auto_issues=["[LMS] Chưa ghi nội dung bài học"],
        )
        self.assertEqual(legacy_cleared, "")
        legacy_mixed = merge_checker_issue_note(
            "[Auto QC: Câu không tag; [LMS] Chưa ghi nội dung bài học]",
            [],
            proven_auto_issues=["[LMS] Chưa ghi nội dung bài học"],
        )
        self.assertEqual(legacy_mixed, "[Auto QC: Câu không tag]")

        # Manual note containing "copy-paste trùng lặp" is never dropped by legacy auto-issue filter
        from repositories.report_repository import _resolve_row_issue_description

        manual_with_phrase = "QC: bỏ qua copy-paste trùng lặp; GV chưa nộp minh chứng"
        self.assertEqual(
            _resolve_row_issue_description({"qc_issue_note": manual_with_phrase}, st={}),
            manual_with_phrase,
        )
        self.assertEqual(
            _resolve_row_issue_description(
                {
                    "qc_issue_note": manual_with_phrase,
                    "lms_quality_issues": [
                        "[LMS] Nhận xét HS copy-paste trùng lặp (3/3 HS)",
                        "[LMS] Chưa ghi nội dung bài học",
                    ],
                },
                st={},
            ),
            f"{manual_with_phrase}; [LMS] Chưa ghi nội dung bài học",
        )
        self.assertEqual(
            _resolve_row_issue_description(
                {
                    "lms_quality_issues": [
                        "[LMS] Nhận xét HS sơ sài, thiếu đủ 3 ý (4/4 HS)",
                        "[LMS] Nhận xét Checkpoint chưa đủ cấu trúc năng lực (4/5 HS)",
                    ],
                    "zalo_content_issues": [
                        "[Zalo] Đã báo cáo nhưng ghi sai ngày/buổi trong mẫu — 'Bài số 6' khớp với BCNB W43/2026, ngày 25/10, buổi 6.",
                        "[Zalo] Đã báo cáo nhưng ghi sai ngày 22/10 — đã ghép theo BCNB W43/2026, ngày 21/10, buổi 13.",
                    ],
                },
                st={},
            ),
            "[LMS] Nhận xét HS sơ sài, thiếu đủ 3 ý (4/4 HS); [LMS] Nhận xét Checkpoint chưa đủ cấu trúc năng lực (4/5 HS); "
            "[Zalo] Đã báo cáo nhưng ghi sai ngày/buổi ( Bài số 6 ); "
            "[Zalo] Đã báo cáo nhưng ghi sai ngày ( ghi ngày 22/10 nhưng lịch là ngày 21/10, buổi 13)",
        )

        # Auto issue containing internal ; or | is sanitized so re-splitting stays idempotent
        merged_internal_delim = merge_checker_issue_note(
            "GV xin phép",
            ["[Zalo] Báo cáo sai ngày; sai buổi | cần kiểm tra"],
        )
        self.assertEqual(
            split_checker_issue_note(
                merged_internal_delim,
                proven_auto_issues=["[Zalo] Báo cáo sai ngày; sai buổi | cần kiểm tra"],
            ),
            ("GV xin phép", ["[Zalo] Báo cáo sai ngày, sai buổi, cần kiểm tra"]),
        )

        # Length bound preserves manual note and leading [LMS] tag
        bounded = merge_checker_issue_note(
            "Ghi chú tay quan trọng",
            ["[LMS] " + ("Nội dung rất dài " * 20)],
            max_length=80,
        )
        self.assertLessEqual(len(bounded), 80)
        self.assertTrue(bounded.startswith("Ghi chú tay quan trọng | [LMS] "))
        self.assertTrue(bounded.endswith("..."))

        # Long manual note (480+ chars) is never truncated and [LMS] tag is preserved
        long_manual = "A" * 485
        merged_long = merge_checker_issue_note(
            long_manual,
            ["[LMS] Chưa ghi nội dung bài học"],
            max_length=500,
        )
        manual_out, auto_out = split_checker_issue_note(
            merged_long,
            proven_auto_issues=[merged_long.split(" | ", 1)[1]],
        )
        self.assertEqual(manual_out, long_manual)
        self.assertEqual(len(auto_out), 1)
        self.assertTrue(auto_out[0].startswith("[LMS]"))

    async def test_checker_note_dry_run_and_production_verified_and_failures(self):
        page, _, audit_repo, job_repo = self.make_dependencies()
        page.evaluate = AsyncMock(
            return_value={"ok": True, "stage": "after_write", "http_status": 200, "error": ""}
        )

        # 1. Dry-run never calls page.evaluate
        dry_outcome = await execute_verified_checker_note_action(
            page=page,
            audit_repo=audit_repo,
            job_repo=job_repo,
            job_id=10,
            action_key="note-dry-1",
            class_code="VT-C4K-PTB16",
            week=43,
            year=2026,
            lesson="1",
            execution_mode="dry-run",
            existing_note="GV báo bận",
            auto_issues=["[LMS] Chưa ghi nội dung bài học"],
            session_id="6274",
            class_date_iso="2026-10-24",
            reason={"test": True},
        )
        self.assertEqual(dry_outcome, "DRY_RUN")
        page.evaluate.assert_not_awaited()
        self.assertEqual(
            audit_repo.record_intent.await_args.kwargs["action_type"],
            "BCNB_UPDATE_CHECKER_NOTE",
        )
        self.assertEqual(
            audit_repo.record_intent.await_args.kwargs["intended_state"]["qc_issue_note"],
            "GV báo bận | [LMS] Chưa ghi nội dung bài học",
        )

        # 2. Production VERIFIED after readback
        page, _, audit_repo, job_repo = self.make_dependencies()
        page.evaluate = AsyncMock(
            return_value={"ok": True, "stage": "after_write", "http_status": 200, "error": ""}
        )
        expected_merged = "GV báo bận | [LMS] Chưa ghi nội dung bài học"
        with (
            patch(
                "services.bcnb_actions.verify_checker_note_persisted",
                AsyncMock(return_value=(True, expected_merged)),
            ),
            patch("services.bcnb_actions.asyncio.sleep", AsyncMock()),
        ):
            prod_outcome = await execute_verified_checker_note_action(
                page=page,
                audit_repo=audit_repo,
                job_repo=job_repo,
                job_id=11,
                action_key="note-prod-1",
                class_code="VT-C4K-PTB16",
                week=43,
                year=2026,
                lesson="1",
                execution_mode="production",
                existing_note="GV báo bận",
                auto_issues=["[LMS] Chưa ghi nội dung bài học"],
                session_id="6274",
                class_date_iso="2026-10-24",
                reason={"test": True},
            )
        self.assertEqual(prod_outcome, "VERIFIED")
        page.evaluate.assert_awaited_once()
        self.assertEqual(
            audit_repo.complete_action.await_args.kwargs["outcome"],
            "VERIFIED",
        )

        # 3b. Production blank/zero lesson fails closed before write for note and checkbox actions
        for bad_lesson in ("", "   ", "0", "B0"):
            page_bad, cb_bad, audit_bad, job_bad = self.make_dependencies()
            page_bad.evaluate = AsyncMock()
            with self.assertRaises(BcnbBeforeWriteError):
                await execute_verified_checker_note_action(
                    page=page_bad,
                    audit_repo=audit_bad,
                    job_repo=job_bad,
                    job_id=12,
                    action_key=f"note-prod-bad-lesson-{bad_lesson!r}",
                    class_code="VT-C4K-PTB16",
                    week=43,
                    year=2026,
                    lesson=bad_lesson,
                    execution_mode="production",
                    existing_note="",
                    auto_issues=["[LMS] Chưa ghi nội dung bài học"],
                    session_id="6274",
                    reason={"test": True},
                )
            page_bad.evaluate.assert_not_awaited()
            with self.assertRaises(BcnbBeforeWriteError):
                await execute_verified_checkbox_action(
                    page=page_bad,
                    checkbox=cb_bad,
                    audit_repo=audit_bad,
                    job_repo=job_bad,
                    job_id=12,
                    action_key=f"cb-prod-bad-lesson-{bad_lesson!r}",
                    action_type="BCNB_ZALO_TICK",
                    class_code="VT-C4K-PTB16",
                    column_kind="report",
                    week=43,
                    year=2026,
                    execution_mode="production",
                    lesson=bad_lesson,
                    reason={"test": True},
                )
            cb_bad.check.assert_not_awaited()

        # 3. Production missing session_id fails closed before write
        page, _, audit_repo, job_repo = self.make_dependencies()
        page.evaluate = AsyncMock()
        with self.assertRaises(BcnbBeforeWriteError):
            await execute_verified_checker_note_action(
                page=page,
                audit_repo=audit_repo,
                job_repo=job_repo,
                job_id=12,
                action_key="note-prod-no-sid",
                class_code="VT-C4K-PTB16",
                week=43,
                year=2026,
                lesson="1",
                execution_mode="production",
                existing_note="",
                auto_issues=["[LMS] Chưa ghi nội dung bài học"],
                session_id="",
                reason={"test": True},
            )
        page.evaluate.assert_not_awaited()
        self.assertEqual(
            audit_repo.complete_action.await_args.kwargs["outcome"],
            "FAILED",
        )

        # 4. Production readback failure marks UNKNOWN
        page, _, audit_repo, job_repo = self.make_dependencies()
        page.evaluate = AsyncMock(
            return_value={"ok": True, "stage": "after_write", "http_status": 200, "error": ""}
        )
        with (
            patch(
                "services.bcnb_actions.verify_checker_note_persisted",
                AsyncMock(side_effect=RuntimeError("reload error")),
            ),
            patch("services.bcnb_actions.asyncio.sleep", AsyncMock()),
        ):
            with self.assertRaises(BcnbOutcomeUnknownError):
                await execute_verified_checker_note_action(
                    page=page,
                    audit_repo=audit_repo,
                    job_repo=job_repo,
                    job_id=13,
                    action_key="note-prod-unknown",
                    class_code="VT-C4K-PTB16",
                    week=43,
                    year=2026,
                    lesson="1",
                    execution_mode="production",
                    existing_note="",
                    auto_issues=["[LMS] Chưa ghi nội dung bài học"],
                    session_id="6274",
                    reason={"test": True},
                )
        self.assertEqual(
            audit_repo.complete_action.await_args.kwargs["outcome"],
            "UNKNOWN",
        )

        # 5. Unreadable existing_note (None) fails closed before page.evaluate
        page, _, audit_repo, job_repo = self.make_dependencies()
        page.evaluate = AsyncMock()
        with self.assertRaises(BcnbBeforeWriteError):
            await execute_verified_checker_note_action(
                page=page,
                audit_repo=audit_repo,
                job_repo=job_repo,
                job_id=14,
                action_key="note-prod-unreadable-existing",
                class_code="VT-C4K-PTB16",
                week=43,
                year=2026,
                lesson="1",
                execution_mode="production",
                existing_note=None,
                auto_issues=["[LMS] Chưa ghi nội dung bài học"],
                session_id="6274",
                reason={"test": True},
            )
        page.evaluate.assert_not_awaited()
        self.assertEqual(
            audit_repo.complete_action.await_args.kwargs["outcome"],
            "FAILED",
        )

    def test_update_checker_note_js_validates_dom_and_csrf_before_fetch(self):
        harness = f"""
        const fn = {_UPDATE_CHECKER_NOTE_JS};
        (async () => {{
          let fetchCalls = 0;
          global.window = {{ csrfToken: 'tok-123', location: {{ href: 'https://teaching.mindx.edu.vn/check_nhanxet.php' }} }};
          global.document = {{
            scripts: [],
            querySelector: () => null,
            querySelectorAll: () => [
              {{
                getAttribute: (k) => (k === 'data-session-id' ? '6274' : null),
                innerText: '1 VT-C4K-PTB16 1 24/10/2026',
              }},
            ],
          }};
          global.fetch = async (url, opts) => {{
            fetchCalls += 1;
            return {{
              ok: true,
              status: 200,
              text: async () => JSON.stringify({{ success: true, body: opts.body }}),
            }};
          }};
          const okRes = await fn({{ sessionId: '6274', classCode: 'VT-C4K-PTB16', note: '[Auto QC: test]' }});
          const prefixCollisionRes = await fn({{ sessionId: '6274', classCode: 'VT-C4K-PTB1', note: '[Auto QC: test]' }});
          const mismatchRes = await fn({{ sessionId: '6274', classCode: 'VT-OTHER', note: '[Auto QC: test]' }});
          global.window.csrfToken = '';
          const noCsrfRes = await fn({{ sessionId: '6274', classCode: 'VT-C4K-PTB16', note: '[Auto QC: test]' }});
          console.log(JSON.stringify({{ okRes, prefixCollisionRes, mismatchRes, noCsrfRes, fetchCalls }}));
        }})();
        """
        proc = subprocess.run(
            ["node", "-e", harness],
            capture_output=True,
            text=True,
            check=True,
            timeout=10,
        )
        out = json.loads(proc.stdout.strip())
        self.assertTrue(out["okRes"]["ok"])
        self.assertEqual(out["okRes"]["stage"], "after_write")
        self.assertFalse(out["prefixCollisionRes"]["ok"])
        self.assertEqual(out["prefixCollisionRes"]["stage"], "before_write")
        self.assertEqual(out["prefixCollisionRes"]["error"], "SESSION_ROW_CLASS_MISMATCH")
        self.assertFalse(out["mismatchRes"]["ok"])
        self.assertEqual(out["mismatchRes"]["stage"], "before_write")
        self.assertEqual(out["mismatchRes"]["error"], "SESSION_ROW_CLASS_MISMATCH")
        self.assertFalse(out["noCsrfRes"]["ok"])
        self.assertEqual(out["noCsrfRes"]["stage"], "before_write")
        self.assertEqual(out["noCsrfRes"]["error"], "MISSING_CSRF_TOKEN")
        self.assertEqual(out["fetchCalls"], 1)

    async def test_update_bcnb_reports_writes_checker_note_for_unsubmitted_and_submitted_rows(self):
        from services.zalo_bcnb_service import update_bcnb_reports

        audit_repo = AsyncMock()
        audit_repo.record_intent.return_value = (
            {"id": 99, "outcome": "INTENT_RECORDED"},
            True,
        )
        job_repo = AsyncMock()
        checkbox = AsyncMock()
        checkbox.count.return_value = 1
        checkbox.is_checked.return_value = True

        fake_cell = MagicMock()
        fake_cell.locator.return_value.first = checkbox

        fake_rows = [
            {
                "row": MagicMock(),
                "cells": [fake_cell] * 12,
                "week": 43,
                "year": 2026,
                "ma_lop": "VT-C4K-PTB16",
                "buoi_so": "1",
                "ngay_hoc": "24/10/2026",
                "ngay_hoc_iso": "2026-10-24",
                "zalo_deadline": "20:00 26/10/2026",
                "bcnb_session_id": "6274",
                "khoi": "Coding",
                "nx_zalo_checked": False,
                "nx_lms_checked": True,
                "qc_issue_note": "GV báo bận",
                "instructor_note": "Chưa nội dung bài học",
                "evaluation_status": "⏳ Đã hoàn tất nhận xét LMS, chưa nhận xét Zalo",
                "checker_note_unreadable": False,
            }
        ]
        scan_results = [
            {
                "group": "[MINDX] VT-C4K-PTB16",
                "person": "Đỗ Thị Thùy Trang",
                "status": "❌ Chưa tìm thấy trong khoảng đã kiểm chứng – Có minh chứng",
                "evidence_state": "NOT_FOUND_VERIFIED",
                "scan_target": {
                    "class_code": "VT-C4K-PTB16",
                    "lesson": "1",
                    "class_date": "24/10/2026",
                    "class_date_iso": "2026-10-24",
                    "week": 43,
                    "year": 2026,
                },
                "evidence": {
                    "date_context": {
                        "target_week": 43,
                        "target_year": 2026,
                        "target_lesson": "1",
                        "target_class_date": "2026-10-24",
                    }
                },
            }
        ]
        lms_slots = {
            "VT-C4K-PTB16": [
                {
                    "index": 0,
                    "date": "2026-10-23T17:00:00.000Z",
                    "startTime": "2026-10-24T01:00:00.000Z",
                    "summary": "",
                    "studentAttendance": [
                        {
                            "status": "ATTENDED",
                            "comment": "Con đi học đúng giờ, tập trung nghe giảng.",
                        }
                    ],
                }
            ]
        }
        scan_plan = {
            "selected_weeks": [{"week": 43, "year": 2026}, {"week": 42, "year": 2026}],
            "latest_week": {"week": 43, "year": 2026},
            "targets": [scan_results[0]["scan_target"]],
        }
        from services.lms_quality_service import evaluate_lms_slot_quality

        expected_note = merge_checker_issue_note(
            "GV báo bận",
            evaluate_lms_slot_quality(
                lms_slots["VT-C4K-PTB16"][0],
                class_code="VT-C4K-PTB16",
                lesson="1",
            )["issues"],
        )
        self.assertTrue(expected_note.startswith("GV báo bận | [LMS] "))
        page, _, _, _ = self.make_dependencies()
        page.evaluate = AsyncMock(
            return_value={"ok": True, "stage": "after_write", "http_status": 200, "error": ""}
        )
        with (
            patch(
                "services.zalo_bcnb_service._read_bcnb_schedule_rows",
                AsyncMock(return_value=fake_rows),
            ),
            patch(
                "services.zalo_bcnb_service.resolve_report_columns",
                AsyncMock(return_value=(1, 2, 8)),
            ),
            patch(
                "services.bcnb_actions.verify_checker_note_persisted",
                AsyncMock(return_value=(True, expected_note)),
            ),
            patch("services.bcnb_actions.asyncio.sleep", AsyncMock()),
        ):
            summary = await update_bcnb_reports(
                page,
                job_id=501,
                execution_mode="production",
                scan_results=scan_results,
                today=datetime(2026, 10, 29, tzinfo=BUSINESS_TIMEZONE),
                scan_plan=scan_plan,
                job_repo=job_repo,
                audit_repo=audit_repo,
                period_filter={(43, 2026)},
                lms_slots_by_class=lms_slots,
            )

        self.assertEqual(summary["checker_note_updated_count"], 1)
        self.assertEqual(scan_results[0]["checker_note_outcome"], "VERIFIED")
        self.assertEqual(scan_results[0]["qc_issue_note"], expected_note)
        self.assertEqual(
            audit_repo.record_intent.await_args.kwargs["action_type"],
            "BCNB_UPDATE_CHECKER_NOTE",
        )

    async def test_5_2_1_unreadable_checker_note_with_ten_verified_rows_ticks_all_ten_without_halt(self):
        """5.2.1(a): Unreadable note cell on 10 verified rows must not trigger policy halt; all 10 rows are ticked."""
        from services.zalo_bcnb_service import update_bcnb_reports
        from services.zalo_parallel_service import BatchFailurePolicy

        policy = BatchFailurePolicy(total_targets=10)
        audit_repo = AsyncMock()
        audit_repo.record_intent.return_value = (
            {"id": 100, "outcome": "INTENT_RECORDED"},
            True,
        )
        job_repo = AsyncMock()
        checkbox = AsyncMock()
        checkbox.count.return_value = 1
        checkbox.is_checked.return_value = False
        fake_cell = MagicMock()
        fake_cell.locator.return_value.first = checkbox

        fake_rows = []
        scan_results = []
        targets = []
        for idx in range(1, 11):
            code = f"VT-C4K-PTB{idx:02d}"
            fake_rows.append(
                {
                    "row": MagicMock(),
                    "cells": [fake_cell] * 12,
                    "week": 43,
                    "year": 2026,
                    "ma_lop": code,
                    "buoi_so": "1",
                    "ngay_hoc": "24/10/2026",
                    "ngay_hoc_iso": "2026-10-24",
                    "zalo_deadline": "20:00 26/10/2026",
                    "bcnb_session_id": f"62{idx:02d}",
                    "khoi": "Coding",
                    "nx_zalo_checked": False,
                    "nx_lms_checked": True,
                    "qc_issue_note": None,
                    "checker_note_unreadable": True,
                }
            )
            st = {
                "class_code": code,
                "lesson": "1",
                "class_date": "24/10/2026",
                "class_date_iso": "2026-10-24",
                "week": 43,
                "year": 2026,
            }
            targets.append(st)
            scan_results.append(
                {
                    "group": f"[MINDX] {code}",
                    "person": "GV Test",
                    "status": "🟢 Đã nộp đúng hạn – Có minh chứng",
                    "evidence_state": "SUBMITTED_VERIFIED",
                    "zalo_content_issues": ["[Zalo] Báo cáo ghi sai buổi"],
                    "scan_target": st,
                    "evidence": {
                        "screenshot_path": f"static/screenshots/ev_{idx}.png",
                        "artifact_sha256": "a" * 64,
                        "classifier_result": {
                            "matched_ui_sent_at": "24/10/2026",
                        },
                        "date_context": {
                            "target_week": 43,
                            "target_year": 2026,
                            "target_lesson": "1",
                            "target_class_date": "2026-10-24",
                            "content_lesson": "2",
                        },
                    },
                }
            )

        async def record_row_outcome(outcome):
            if str(outcome.get("action_type") or "") == "BCNB_UPDATE_CHECKER_NOTE":
                return
            status = str(outcome.get("status") or "")
            abnormal = status in {"FAILED_BEFORE_WRITE", "OUTCOME_UNKNOWN"}
            await policy.record(abnormal=abnormal, systemic=False, reason=str(outcome.get("error") or ""))

        page, _, _, _ = self.make_dependencies()
        with (
            patch(
                "services.zalo_bcnb_service._read_bcnb_schedule_rows",
                AsyncMock(return_value=fake_rows),
            ),
            patch(
                "services.zalo_bcnb_service.resolve_report_columns",
                AsyncMock(return_value=(1, 2, 8)),
            ),
            patch(
                "services.zalo_bcnb_service.execute_verified_checkbox_action",
                AsyncMock(return_value="VERIFIED"),
            ) as mock_tick,
        ):
            summary = await update_bcnb_reports(
                page,
                job_id=502,
                execution_mode="production",
                scan_results=scan_results,
                today=datetime(2026, 10, 29, tzinfo=BUSINESS_TIMEZONE),
                scan_plan={
                    "selected_weeks": [{"week": 43, "year": 2026}, {"week": 42, "year": 2026}],
                    "latest_week": {"week": 43, "year": 2026},
                    "targets": targets,
                },
                job_repo=job_repo,
                audit_repo=audit_repo,
                period_filter={(43, 2026)},
                should_halt=policy.halted.is_set,
                on_target_outcome=record_row_outcome,
            )

        self.assertEqual(mock_tick.await_count, 10)
        self.assertEqual(summary["updated_count"], 10)
        self.assertFalse(policy.halted.is_set())
        self.assertEqual(policy.abnormal_targets, 0)
        self.assertEqual(summary["checker_note_failure_count"], 10)
        self.assertEqual(len(summary["checker_note_failures"]), 10)
        self.assertEqual(len(summary["failed_targets"]), 0)
        self.assertTrue(
            all(item["status"] == "VERIFIED" for item in summary["target_outcomes"])
        )

    async def test_5_2_2_notes_only_skips_checkbox_actions_and_column_resolution(self):
        """5.2.2: When notes_only=True, update_bcnb_reports never calls execute_verified_checkbox_action."""
        from services.zalo_bcnb_service import update_bcnb_reports

        audit_repo = AsyncMock()
        audit_repo.record_intent.return_value = (
            {"id": 101, "outcome": "INTENT_RECORDED"},
            True,
        )
        job_repo = AsyncMock()
        fake_rows = [
            {
                "row": MagicMock(),
                "cells": [],
                "week": 43,
                "year": 2026,
                "ma_lop": "VT-C4K-PTB16",
                "buoi_so": "1",
                "ngay_hoc": "24/10/2026",
                "ngay_hoc_iso": "2026-10-24",
                "bcnb_session_id": "6274",
                "qc_issue_note": "Ghi chú tay",
                "checker_note_unreadable": False,
            }
        ]
        st = {
            "class_code": "VT-C4K-PTB16",
            "lesson": "1",
            "class_date": "24/10/2026",
            "class_date_iso": "2026-10-24",
            "week": 43,
            "year": 2026,
        }
        scan_results = [
            {
                "group": "[MINDX] VT-C4K-PTB16",
                "person": "GV Test",
                "status": "🟢 Đã nộp đúng hạn – Có minh chứng",
                "evidence_state": "SUBMITTED_VERIFIED",
                "zalo_content_issues": ["[Zalo] Báo cáo ghi sai buổi"],
                "scan_target": st,
                "evidence": {
                    "screenshot_path": "static/screenshots/ev_1.png",
                    "artifact_sha256": "b" * 64,
                    "classifier_result": {
                        "matched_ui_sent_at": "24/10/2026",
                    },
                    "date_context": {
                        "target_week": 43,
                        "target_year": 2026,
                        "target_lesson": "1",
                        "target_class_date": "2026-10-24",
                        "content_lesson": "2",
                    },
                },
            }
        ]
        from services.lms_quality_service import evaluate_zalo_content_issues

        expected_note = merge_checker_issue_note(
            "Ghi chú tay",
            evaluate_zalo_content_issues(scan_results[0]),
        )
        self.assertTrue(expected_note.startswith("Ghi chú tay | [Zalo] "))
        page, _, _, _ = self.make_dependencies()
        page.evaluate = AsyncMock(
            return_value={"ok": True, "stage": "after_write", "http_status": 200, "error": ""}
        )
        with (
            patch(
                "services.zalo_bcnb_service._read_bcnb_schedule_rows",
                AsyncMock(return_value=fake_rows),
            ),
            patch(
                "services.zalo_bcnb_service.resolve_report_columns",
                AsyncMock(side_effect=AssertionError("resolve_report_columns should not be called in notes_only mode")),
            ) as mock_resolve_cols,
            patch(
                "services.zalo_bcnb_service.execute_verified_checkbox_action",
                AsyncMock(),
            ) as mock_tick,
            patch(
                "services.bcnb_actions.verify_checker_note_persisted",
                AsyncMock(return_value=(True, expected_note)),
            ),
            patch("services.bcnb_actions.asyncio.sleep", AsyncMock()),
        ):
            summary = await update_bcnb_reports(
                page,
                job_id=503,
                execution_mode="production",
                scan_results=scan_results,
                today=datetime(2026, 10, 29, tzinfo=BUSINESS_TIMEZONE),
                scan_plan={
                    "selected_weeks": [{"week": 43, "year": 2026}, {"week": 42, "year": 2026}],
                    "latest_week": {"week": 43, "year": 2026},
                    "targets": [st],
                },
                job_repo=job_repo,
                audit_repo=audit_repo,
                period_filter={(43, 2026)},
                notes_only=True,
            )

        mock_resolve_cols.assert_not_awaited()
        mock_tick.assert_not_awaited()
        self.assertEqual(summary["updated_count"], 0)
        self.assertEqual(summary["checker_note_updated_count"], 1)
        self.assertEqual(scan_results[0]["checker_note_outcome"], "VERIFIED")

    async def test_5_2_3_optimistic_pre_read_blocks_post_and_post_readback_mismatch_flags_conflict(self):
        """5.2.3(b)&(c): Concurrent edit before POST blocks POST; mismatch after POST flags CONFLICT_AFTER_WRITE."""
        # Case (b1): read_checker_note_by_session detects concurrent QC edit before POST
        page, _, audit_repo, job_repo = self.make_dependencies()
        page.evaluate = AsyncMock()
        with patch(
            "services.bcnb_actions.read_checker_note_by_session",
            AsyncMock(return_value=(True, "QC vừa sửa tay tức thì")),
        ):
            with self.assertRaises(BcnbBeforeWriteError) as ctx:
                await execute_verified_checker_note_action(
                    page=page,
                    audit_repo=audit_repo,
                    job_repo=job_repo,
                    job_id=504,
                    action_key="note-pre-read-changed",
                    class_code="VT-C4K-PTB16",
                    week=43,
                    year=2026,
                    lesson="1",
                    execution_mode="production",
                    existing_note="Ghi chú cũ",
                    auto_issues=["[LMS] Chưa ghi nội dung bài học"],
                    session_id="6274",
                    reason={"test": True},
                )
        self.assertIn("QC vừa chỉnh sửa", str(ctx.exception))
        page.evaluate.assert_not_awaited()
        self.assertEqual(
            audit_repo.complete_action.await_args.kwargs["outcome"],
            "FAILED",
        )

        # Case (b2): _UPDATE_CHECKER_NOTE_JS detects concurrent DOM change before fetch()
        harness = f"""
        const fn = {_UPDATE_CHECKER_NOTE_JS};
        (async () => {{
          let fetchCalls = 0;
          global.window = {{ csrfToken: 'tok-123', location: {{ href: 'https://teaching.mindx.edu.vn/check_nhanxet.php' }} }};
          global.document = {{
            scripts: [],
            querySelector: () => null,
            querySelectorAll: () => [
              {{
                getAttribute: (k) => (k === 'data-session-id' ? '6274' : null),
                innerText: '1 VT-C4K-PTB16 1 24/10/2026',
                querySelector: () => ({{
                  getAttribute: (k) => (k === 'data-current-note' ? 'QC vừa sửa ngay trước fetch' : null),
                  innerText: 'QC vừa sửa ngay trước fetch',
                }}),
              }},
            ],
          }};
          global.fetch = async () => {{ fetchCalls += 1; return {{ ok: true, status: 200, text: async () => '{{}}' }}; }};
          const res = await fn({{
            sessionId: '6274',
            classCode: 'VT-C4K-PTB16',
            note: 'Ghi chú cũ | [LMS] Chưa ghi nội dung bài học',
            expectedExistingNote: 'Ghi chú cũ',
          }});
          console.log(JSON.stringify({{ res, fetchCalls }}));
        }})();
        """
        proc = subprocess.run(
            ["node", "-e", harness],
            capture_output=True,
            text=True,
            check=True,
            timeout=10,
        )
        out = json.loads(proc.stdout.strip())
        self.assertFalse(out["res"]["ok"])
        self.assertEqual(out["res"]["stage"], "before_write")
        self.assertEqual(out["res"]["error"], "CONCURRENT_NOTE_EDIT")
        self.assertEqual(out["fetchCalls"], 0)

        # Case (c): Note changed between POST and readback -> BcnbConflictAfterWriteError (CONFLICT_AFTER_WRITE)
        page, _, audit_repo, job_repo = self.make_dependencies()
        page.evaluate = AsyncMock(
            return_value={"ok": True, "stage": "after_write", "http_status": 200, "error": ""}
        )
        with (
            patch(
                "services.bcnb_actions.read_checker_note_by_session",
                AsyncMock(return_value=(True, "Ghi chú cũ")),
            ),
            patch(
                "services.bcnb_actions.verify_checker_note_persisted",
                AsyncMock(return_value=(False, "QC sửa đè giữa lúc reload")),
            ),
            patch("services.bcnb_actions.asyncio.sleep", AsyncMock()),
        ):
            with self.assertRaises(BcnbConflictAfterWriteError):
                await execute_verified_checker_note_action(
                    page=page,
                    audit_repo=audit_repo,
                    job_repo=job_repo,
                    job_id=505,
                    action_key="note-conflict-after-write",
                    class_code="VT-C4K-PTB16",
                    week=43,
                    year=2026,
                    lesson="1",
                    execution_mode="production",
                    existing_note="Ghi chú cũ",
                    auto_issues=["[LMS] Chưa ghi nội dung bài học"],
                    session_id="6274",
                    reason={"test": True},
                )
        page.evaluate.assert_awaited_once()
        self.assertEqual(
            audit_repo.complete_action.await_args.kwargs["outcome"],
            "UNKNOWN",
        )
        self.assertEqual(
            audit_repo.complete_action.await_args.kwargs["after_state"]["conflict_status"],
            "CONFLICT_AFTER_WRITE",
        )

    def test_5_2_4_table_driven_provenance_auto_vs_manual_note(self):
        """5.2.4: Table-driven verification of all 5 provenance conditions and byte-for-byte manual preservation."""
        row_id = {
            "class_code": "VT-C4K-PTB16",
            "lesson": "1",
            "week": 43,
            "year": 2026,
            "session_id": "6274",
            "class_date_iso": "2026-10-24",
        }
        auto_str = "[LMS] Chưa ghi nội dung bài học"
        valid_audit = {
            "action_type": "BCNB_UPDATE_CHECKER_NOTE",
            "target_id": "VT-C4K-PTB16",
            "mode": "production",
            "outcome": "VERIFIED",
            "before_state": {"qc_issue_note": "Ghi chú tay"},
            "intended_state": {"qc_issue_note": f"Ghi chú tay | {auto_str}"},
            "after_state": {
                "qc_issue_note": f"Ghi chú tay | {auto_str}",
                "bcnb_session_id": "6274",
                "post_verified": True,
            },
            "reason": {
                "week": 43,
                "year": 2026,
                "lesson": "1",
                "class_date": "2026-10-24",
                "bcnb_session_id": "6274",
                "auto_issues": [auto_str],
                "merged_note": f"Ghi chú tay | {auto_str}",
            },
        }

        cases = [
            (
                "1_manual_identical_to_auto_without_audit_preserved",
                auto_str,
                [],
                [],
                auto_str,
            ),
            (
                "2_matching_production_verified_audit_replaced",
                f"Ghi chú tay | {auto_str}",
                [valid_audit],
                ["[Zalo] Báo cáo ghi sai buổi"],
                "Ghi chú tay | [Zalo] Báo cáo ghi sai buổi",
            ),
            (
                "3a_negative_dry_run_audit_preserved",
                auto_str,
                [{**valid_audit, "mode": "dry-run", "outcome": "DRY_RUN"}],
                [],
                auto_str,
            ),
            (
                "3b_negative_failed_audit_preserved",
                auto_str,
                [{**valid_audit, "outcome": "FAILED"}],
                [],
                auto_str,
            ),
            (
                "3c_negative_outcome_unknown_audit_preserved",
                auto_str,
                [{**valid_audit, "outcome": "UNKNOWN"}],
                [],
                auto_str,
            ),
            (
                "3d_negative_pending_intent_audit_preserved",
                auto_str,
                [{**valid_audit, "outcome": "INTENT_RECORDED"}],
                [],
                auto_str,
            ),
            (
                "3e_negative_other_row_lesson_audit_preserved",
                auto_str,
                [
                    {
                        **valid_audit,
                        "reason": {**valid_audit["reason"], "lesson": "2"},
                    }
                ],
                [],
                auto_str,
            ),
            (
                "3f_negative_other_row_session_id_audit_preserved",
                auto_str,
                [
                    {
                        **valid_audit,
                        "after_state": {
                            **valid_audit["after_state"],
                            "bcnb_session_id": "9999",
                        },
                        "reason": {
                            **valid_audit["reason"],
                            "bcnb_session_id": "9999",
                        },
                    }
                ],
                [],
                auto_str,
            ),
            (
                "4_manual_segment_carried_in_merged_and_after_state_but_not_in_reason_auto_issues_preserved",
                f"{auto_str} | [Zalo] Báo cáo ghi sai buổi",
                [
                    {
                        **valid_audit,
                        "before_state": {"qc_issue_note": auto_str},
                        "after_state": {
                            "qc_issue_note": f"{auto_str} | [Zalo] Báo cáo ghi sai buổi",
                            "bcnb_session_id": "6274",
                            "post_verified": True,
                        },
                        "reason": {
                            **valid_audit["reason"],
                            "auto_issues": ["[Zalo] Báo cáo ghi sai buổi"],
                            "merged_note": f"{auto_str} | [Zalo] Báo cáo ghi sai buổi",
                        },
                    }
                ],
                [],
                auto_str,
            ),
            (
                "5_no_change_verified_audit_without_post_not_used_as_provenance",
                auto_str,
                [
                    {
                        **valid_audit,
                        "before_state": {"qc_issue_note": auto_str},
                        "after_state": {
                            "qc_issue_note": auto_str,
                            "bcnb_session_id": "6274",
                            "post_verified": False,
                            "no_change": True,
                        },
                    }
                ],
                [],
                auto_str,
            ),
            (
                "6_multiline_and_pipe_manual_note_preserved_byte_for_byte",
                f"  Dòng 1: QC kiểm tra  2 spaces\nDòng 2: có | dấu gạch và ; chấm phẩy\n | {auto_str}",
                [valid_audit],
                [],
                "  Dòng 1: QC kiểm tra  2 spaces\nDòng 2: có | dấu gạch và ; chấm phẩy\n",
            ),
            (
                "7_untagged_manual_segment_matching_proven_body_preserved",
                f"Chưa ghi nội dung bài học | {auto_str}",
                [valid_audit],
                [],
                "Chưa ghi nội dung bài học",
            ),
            (
                "8_different_tag_manual_segment_matching_proven_body_preserved",
                f"[Zalo] Chưa ghi nội dung bài học | {auto_str}",
                [valid_audit],
                [],
                "[Zalo] Chưa ghi nội dung bài học",
            ),
            (
                "9_manual_segment_ending_with_ellipsis_sharing_prefix_preserved",
                f"[LMS] Chưa ghi nội... | {auto_str}",
                [valid_audit],
                [],
                "[LMS] Chưa ghi nội...",
            ),
            (
                "10_audit_without_post_verified_true_rejected",
                auto_str,
                [
                    {
                        **valid_audit,
                        "after_state": {
                            "qc_issue_note": f"Ghi chú tay | {auto_str}",
                            "bcnb_session_id": "6274",
                        },
                    }
                ],
                [],
                auto_str,
            ),
            (
                "11_leading_trailing_whitespace_and_newline_preserved_when_no_auto_issues",
                "  QC\n",
                [],
                [],
                "  QC\n",
            ),
            (
                "12_untagged_template_phrase_never_gains_zalo_tag_or_matches_proven",
                "Đã báo cáo nhưng ghi sai ngày/buổi (Bài số 6) | [Zalo] Đã báo cáo nhưng ghi sai ngày/buổi ( Bài số 6 )",
                [
                    {
                        **valid_audit,
                        "before_state": {
                            "qc_issue_note": "Đã báo cáo nhưng ghi sai ngày/buổi (Bài số 6)"
                        },
                        "after_state": {
                            "qc_issue_note": "Đã báo cáo nhưng ghi sai ngày/buổi (Bài số 6) | [Zalo] Đã báo cáo nhưng ghi sai ngày/buổi ( Bài số 6 )",
                            "bcnb_session_id": "6274",
                            "post_verified": True,
                        },
                        "reason": {
                            **valid_audit["reason"],
                            "auto_issues": [
                                "[Zalo] Đã báo cáo nhưng ghi sai ngày/buổi ( Bài số 6 )"
                            ],
                        },
                    }
                ],
                [],
                "Đã báo cáo nhưng ghi sai ngày/buổi (Bài số 6)",
            ),
            (
                "13_manual_segment_A_in_before_state_when_audit_posts_A_and_B_is_not_treated_as_proven_auto",
                f"{auto_str} | [Zalo] Báo cáo ghi sai buổi",
                [
                    {
                        **valid_audit,
                        "before_state": {"qc_issue_note": auto_str},
                        "after_state": {
                            "qc_issue_note": f"{auto_str} | [Zalo] Báo cáo ghi sai buổi",
                            "bcnb_session_id": "6274",
                            "post_verified": True,
                        },
                        "reason": {
                            **valid_audit["reason"],
                            "auto_issues": [auto_str, "[Zalo] Báo cáo ghi sai buổi"],
                            "merged_note": f"{auto_str} | [Zalo] Báo cáo ghi sai buổi",
                        },
                    }
                ],
                [],
                auto_str,
            ),
            (
                "14_audit_missing_before_state_rejected",
                auto_str,
                [
                    {
                        **valid_audit,
                        "before_state": None,
                    }
                ],
                [],
                auto_str,
            ),
            (
                "15_audit_missing_before_qc_issue_note_rejected",
                auto_str,
                [
                    {
                        **valid_audit,
                        "before_state": {"bcnb_session_id": "6274"},
                    }
                ],
                [],
                auto_str,
            ),
        ]

        for name, existing, audits, new_auto, expected in cases:
            with self.subTest(case=name):
                result = merge_checker_issue_note(
                    existing,
                    new_auto,
                    audit_records=audits,
                    row_identity=row_id,
                )
                self.assertEqual(result, expected)

    async def test_5_2_4_integration_direct_issue_verified_then_clean_rescan_removes_auto_preserves_manual_bytes(self):
        """5.2.4 integration: Direct [LMS]/[Zalo] issue written VERIFIED -> clean rescan -> auto removed, manual preserved byte-for-byte."""
        from services.zalo_bcnb_service import update_bcnb_reports

        stored_audits: list[dict] = []

        class InMemoryCheckerAuditRepo:
            async def record_intent(self, **kwargs):
                rec = {
                    "id": len(stored_audits) + 1,
                    "action_key": kwargs["action_key"],
                    "job_id": kwargs["job_id"],
                    "action_type": kwargs["action_type"],
                    "target_type": kwargs["target_type"],
                    "target_id": kwargs["target_id"],
                    "mode": kwargs["mode"],
                    "outcome": "INTENT_RECORDED",
                    "before_state": kwargs.get("before_state"),
                    "intended_state": kwargs.get("intended_state"),
                    "after_state": None,
                    "reason": kwargs.get("reason"),
                }
                stored_audits.append(rec)
                return rec, True

            async def complete_action(self, audit_id, *, outcome, after_state=None):
                for rec in stored_audits:
                    if rec["id"] == audit_id:
                        rec["outcome"] = outcome
                        rec["after_state"] = after_state

            async def list_checker_note_audits_for_class(self, class_code: str, *, limit: int = 200):
                return [
                    rec
                    for rec in reversed(stored_audits)
                    if rec["action_type"] == "BCNB_UPDATE_CHECKER_NOTE"
                    and rec["target_id"].upper() == class_code.strip().upper()
                ][:limit]

        from services.lms_quality_service import evaluate_zalo_content_issues

        audit_repo = InMemoryCheckerAuditRepo()
        job_repo = AsyncMock()
        manual_note = "  QC dòng 1:  giữ nguyên 2 dấu cách\nQC dòng 2: giữ | pipe ; chấm phẩy\n"
        direct_auto = str(
            evaluate_zalo_content_issues(
                {
                    "evidence_state": "SUBMITTED_VERIFIED",
                    "evidence": {
                        "date_context": {
                            "target_week": 43,
                            "target_year": 2026,
                            "target_lesson": "1",
                            "target_class_date": "2026-10-24",
                            "content_lesson": "2",
                        }
                    },
                }
            )[0]
        )
        self.assertTrue(direct_auto.startswith("[Zalo] "))
        expected_after_run_1 = f"{manual_note} | {direct_auto}"

        row_state = {
            "row": MagicMock(),
            "cells": [],
            "week": 43,
            "year": 2026,
            "ma_lop": "VT-C4K-PTB16",
            "buoi_so": "1",
            "ngay_hoc": "24/10/2026",
            "ngay_hoc_iso": "2026-10-24",
            "bcnb_session_id": "6274",
            "qc_issue_note": manual_note,
            "checker_note_unreadable": False,
        }
        st = {
            "class_code": "VT-C4K-PTB16",
            "lesson": "1",
            "class_date": "24/10/2026",
            "class_date_iso": "2026-10-24",
            "week": 43,
            "year": 2026,
        }
        scan_plan = {
            "selected_weeks": [{"week": 43, "year": 2026}, {"week": 42, "year": 2026}],
            "latest_week": {"week": 43, "year": 2026},
            "targets": [st],
        }
        page, _, _, _ = self.make_dependencies()
        page.evaluate = AsyncMock(
            return_value={"ok": True, "stage": "after_write", "http_status": 200, "error": ""}
        )

        # Pass 1: Writes direct_auto with production VERIFIED
        scan_results_pass_1 = [
            {
                "group": "[MINDX] VT-C4K-PTB16",
                "person": "GV Test",
                "status": "🟢 Đã nộp đúng hạn – Có minh chứng",
                "evidence_state": "SUBMITTED_VERIFIED",
                "scan_target": dict(st),
                "evidence": {
                    "date_context": {
                        "target_week": 43,
                        "target_year": 2026,
                        "target_lesson": "1",
                        "target_class_date": "2026-10-24",
                        "content_lesson": "2",
                    }
                },
            }
        ]
        with (
            patch(
                "services.zalo_bcnb_service._read_bcnb_schedule_rows",
                AsyncMock(return_value=[dict(row_state)]),
            ),
            patch(
                "services.bcnb_actions.read_checker_note_by_session",
                AsyncMock(return_value=(True, manual_note)),
            ),
            patch(
                "services.bcnb_actions.verify_checker_note_persisted",
                AsyncMock(return_value=(True, expected_after_run_1)),
            ),
            patch("services.bcnb_actions.asyncio.sleep", AsyncMock()),
        ):
            summary_1 = await update_bcnb_reports(
                page,
                job_id=601,
                execution_mode="production",
                scan_results=scan_results_pass_1,
                today=datetime(2026, 10, 29, tzinfo=BUSINESS_TIMEZONE),
                scan_plan=scan_plan,
                job_repo=job_repo,
                audit_repo=audit_repo,
                period_filter={(43, 2026)},
                lms_slots_by_class={"VT-C4K-PTB16": []},
                notes_only=True,
            )
        self.assertEqual(summary_1["checker_note_updated_count"], 1)
        self.assertEqual(scan_results_pass_1[0]["qc_issue_note"], expected_after_run_1)

        # Pass 2: Clean rescan (no issues) -> direct_auto removed, manual_note preserved byte-for-byte
        row_state_pass_2 = {**row_state, "qc_issue_note": expected_after_run_1}
        scan_results_pass_2 = [
            {
                "group": "[MINDX] VT-C4K-PTB16",
                "person": "GV Test",
                "status": "🟢 Đã nộp đúng hạn – Có minh chứng",
                "evidence_state": "SUBMITTED_VERIFIED",
                "zalo_content_issues": [],
                "lms_quality_issues": [],
                "quality_issues": [],
                "scan_target": {**st, "qc_issue_note": expected_after_run_1},
                "evidence": {
                    "date_context": {
                        "target_week": 43,
                        "target_year": 2026,
                        "target_lesson": "1",
                        "target_class_date": "2026-10-24",
                    }
                },
            }
        ]
        with (
            patch(
                "services.zalo_bcnb_service._read_bcnb_schedule_rows",
                AsyncMock(return_value=[row_state_pass_2]),
            ),
            patch(
                "services.bcnb_actions.read_checker_note_by_session",
                AsyncMock(return_value=(True, expected_after_run_1)),
            ),
            patch(
                "services.bcnb_actions.verify_checker_note_persisted",
                AsyncMock(return_value=(True, manual_note)),
            ),
            patch("services.bcnb_actions.asyncio.sleep", AsyncMock()),
        ):
            summary_2 = await update_bcnb_reports(
                page,
                job_id=602,
                execution_mode="production",
                scan_results=scan_results_pass_2,
                today=datetime(2026, 10, 29, tzinfo=BUSINESS_TIMEZONE),
                scan_plan=scan_plan,
                job_repo=job_repo,
                audit_repo=audit_repo,
                period_filter={(43, 2026)},
                lms_slots_by_class={"VT-C4K-PTB16": []},
                notes_only=True,
            )
        self.assertEqual(summary_2["checker_note_updated_count"], 1)
        self.assertEqual(scan_results_pass_2[0]["qc_issue_note"], manual_note)

        # Pass 3: Resuming an interrupted INTENT_RECORDED (or no_change) never stamps post_verified=True
        interrupted_audit_repo = AsyncMock()
        interrupted_audit_repo.record_intent.return_value = (
            {"id": 777, "outcome": "INTENT_RECORDED"},
            False,
        )
        with patch(
            "services.bcnb_actions.verify_checker_note_persisted",
            AsyncMock(return_value=(True, f"Manual | {direct_auto}")),
        ):
            rec_outcome = await execute_verified_checker_note_action(
                page=page,
                audit_repo=interrupted_audit_repo,
                job_repo=job_repo,
                job_id=603,
                action_key="note-intent-reconcile",
                class_code="VT-C4K-PTB16",
                week=43,
                year=2026,
                lesson="1",
                execution_mode="production",
                existing_note="Manual",
                auto_issues=[direct_auto],
                session_id="6274",
                class_date_iso="2026-10-24",
                proven_auto_issues=[],
                reason={
                    "week": 43,
                    "year": 2026,
                    "lesson": "1",
                    "class_date": "2026-10-24",
                    "bcnb_session_id": "6274",
                    "auto_issues": [direct_auto],
                    "existing_note": "Manual",
                    "merged_note": f"Manual | {direct_auto}",
                },
            )
        self.assertEqual(rec_outcome, "VERIFIED")
        reconciled_after = interrupted_audit_repo.complete_action.await_args.kwargs["after_state"]
        self.assertIs(reconciled_after["post_verified"], False)
        self.assertTrue(reconciled_after.get("reconciled_from_intent"))

    async def test_5_2_5_checkbox_tick_failure_records_skipped_tick_failed_for_checker_note(self):
        """5.2.5: When checkbox tick fails, checker note is recorded as SKIPPED_TICK_FAILED instead of silent continue."""
        from services.zalo_bcnb_service import update_bcnb_reports

        audit_repo = AsyncMock()
        job_repo = AsyncMock()
        checkbox = AsyncMock()
        checkbox.count.return_value = 1
        checkbox.is_checked.return_value = False
        fake_cell = MagicMock()
        fake_cell.locator.return_value.first = checkbox

        fake_rows = [
            {
                "row": MagicMock(),
                "cells": [fake_cell] * 12,
                "week": 43,
                "year": 2026,
                "ma_lop": "VT-C4K-PTB16",
                "buoi_so": "1",
                "ngay_hoc": "24/10/2026",
                "ngay_hoc_iso": "2026-10-24",
                "zalo_deadline": "20:00 26/10/2026",
                "bcnb_session_id": "6274",
                "qc_issue_note": "",
                "checker_note_unreadable": False,
            }
        ]
        st = {
            "class_code": "VT-C4K-PTB16",
            "lesson": "1",
            "class_date": "24/10/2026",
            "class_date_iso": "2026-10-24",
            "week": 43,
            "year": 2026,
        }
        scan_results = [
            {
                "group": "[MINDX] VT-C4K-PTB16",
                "person": "GV Test",
                "status": "🟢 Đã nộp đúng hạn – Có minh chứng",
                "evidence_state": "SUBMITTED_VERIFIED",
                "zalo_content_issues": ["[Zalo] Báo cáo ghi sai buổi"],
                "scan_target": st,
                "evidence": {
                    "screenshot_path": "static/screenshots/ev_1.png",
                    "artifact_sha256": "c" * 64,
                    "classifier_result": {
                        "matched_ui_sent_at": "24/10/2026",
                    },
                    "date_context": {
                        "target_week": 43,
                        "target_year": 2026,
                        "target_lesson": "1",
                        "target_class_date": "2026-10-24",
                        "content_lesson": "2",
                    },
                },
            }
        ]
        page, _, _, _ = self.make_dependencies()
        with (
            patch(
                "services.zalo_bcnb_service._read_bcnb_schedule_rows",
                AsyncMock(return_value=fake_rows),
            ),
            patch(
                "services.zalo_bcnb_service.resolve_report_columns",
                AsyncMock(return_value=(1, 2, 8)),
            ),
            patch(
                "services.zalo_bcnb_service.execute_verified_checkbox_action",
                AsyncMock(side_effect=BcnbBeforeWriteError("Checkbox disabled")),
            ),
        ):
            summary = await update_bcnb_reports(
                page,
                job_id=506,
                execution_mode="production",
                scan_results=scan_results,
                today=datetime(2026, 10, 29, tzinfo=BUSINESS_TIMEZONE),
                scan_plan={
                    "selected_weeks": [{"week": 43, "year": 2026}, {"week": 42, "year": 2026}],
                    "latest_week": {"week": 43, "year": 2026},
                    "targets": [st],
                },
                job_repo=job_repo,
                audit_repo=audit_repo,
                period_filter={(43, 2026)},
            )

        self.assertEqual(scan_results[0]["checker_note_outcome"], "SKIPPED_TICK_FAILED")
        self.assertEqual(len(summary["checker_note_outcomes"]), 1)
        self.assertEqual(
            summary["checker_note_outcomes"][0]["status"],
            "SKIPPED_TICK_FAILED",
        )
        self.assertEqual(
            summary["checker_note_outcomes"][0]["action_type"],
            "BCNB_UPDATE_CHECKER_NOTE",
        )

    async def test_read_checker_note_by_session_and_verify_checker_note_persisted_dom_paths(self):
        """Direct DOM helper coverage for read_checker_note_by_session, verify_checker_note_persisted, and provenance edge cases."""
        from services.bcnb_safety import (
            extract_proven_auto_issues_from_audits,
            read_checker_note_by_session,
            verify_checker_note_persisted,
        )

        # 1. Edge cases of extract_proven_auto_issues_from_audits
        self.assertEqual(
            extract_proven_auto_issues_from_audits(
                [],
                class_code="VT-C4K-PTB16",
                lesson="1",
                week=43,
                year=2026,
            ),
            [],
        )
        self.assertEqual(
            extract_proven_auto_issues_from_audits(
                [{"action_type": "BCNB_UPDATE_CHECKER_NOTE"}],
                class_code="",
                lesson="1",
                week=43,
                year=2026,
            ),
            [],
        )
        self.assertEqual(
            extract_proven_auto_issues_from_audits(
                [{"action_type": "BCNB_UPDATE_CHECKER_NOTE"}],
                class_code="VT-C4K-PTB16",
                lesson="1",
                week=43,
                year=2026,
                session_id=None,
                class_date_iso=None,
            ),
            [],
        )

        # 2. read_checker_note_by_session with synthetic DOM rows
        def _make_cell(text: str, current_note: str | None = None):
            c = MagicMock()
            c.inner_text = AsyncMock(return_value=text)
            note_el = MagicMock()
            if current_note is not None:
                note_el.count = AsyncMock(return_value=1)
                note_el.get_attribute = AsyncMock(
                    side_effect=lambda k: current_note if k == "data-current-note" else None
                )
            else:
                note_el.count = AsyncMock(return_value=0)
            loc = MagicMock()
            loc.first = note_el
            c.locator.return_value = loc
            return c

        def _make_row(sid: str | None, cells: list):
            r = MagicMock()
            r.get_attribute = AsyncMock(
                side_effect=lambda k: sid if k == "data-session-id" else None
            )
            td_loc = MagicMock()
            td_loc.all = AsyncMock(return_value=cells)
            th_loc = MagicMock()
            th_loc.all = AsyncMock(return_value=cells)
            r.locator.side_effect = (
                lambda sel: td_loc if sel == "td" else th_loc
            )
            return r

        header_cells = [
            _make_cell("STT"),
            _make_cell("Mã lớp"),
            _make_cell("Buổi"),
            _make_cell("Ngày học"),
            _make_cell("Mô tả vấn đề (TE/TF/QC)"),
        ]
        header_row = _make_row(None, header_cells)
        data_row = _make_row(
            "6274",
            [
                _make_cell("1"),
                _make_cell("VT-C4K-PTB16"),
                _make_cell("1"),
                _make_cell("24/10/2026"),
                _make_cell("Ghi chú tay của QC", current_note="Ghi chú tay của QC"),
            ],
        )

        page = MagicMock()
        page.reload = AsyncMock()
        tr_loc = MagicMock()
        tr_loc.all = AsyncMock(return_value=[header_row, data_row])
        tr_loc.first = header_row
        page.locator.side_effect = lambda sel: tr_loc if sel == "table tr" else MagicMock()

        with (
            patch(
                "services.bcnb_safety.resolve_class_lesson_columns",
                AsyncMock(return_value=(1, 2)),
            ),
            patch(
                "services.bcnb_safety.resolve_extended_bcnb_columns",
                AsyncMock(return_value={"checker_note_index": 4}),
            ),
            patch(
                "services.bcnb_safety.select_week_checked",
                AsyncMock(return_value=(43, 2026)),
            ),
        ):
            inspected, note_val = await read_checker_note_by_session(
                page,
                session_id="6274",
                class_code="VT-C4K-PTB16",
                lesson="1",
            )
            self.assertEqual((inspected, note_val), (True, "Ghi chú tay của QC"))

            # Mismatched class_code returns (True, None)
            inspected_mm, note_mm = await read_checker_note_by_session(
                page,
                session_id="6274",
                class_code="VT-OTHER",
                lesson="1",
            )
            self.assertEqual((inspected_mm, note_mm), (True, None))

            # verify_checker_note_persisted returns (True, "Ghi chú tay của QC")
            persisted_ok, obs_val = await verify_checker_note_persisted(
                page,
                class_code="VT-C4K-PTB16",
                week=43,
                year=2026,
                expected_note="Ghi chú tay của QC",
                lesson="1",
                class_date_iso="2026-10-24",
                session_id="6274",
            )
            self.assertEqual((persisted_ok, obs_val), (True, "Ghi chú tay của QC"))

            # Whitespace mismatch ("  Ghi chú tay của QC\n" vs "Ghi chú tay của QC") returns False (conflict)
            persisted_ws_mismatch, obs_ws = await verify_checker_note_persisted(
                page,
                class_code="VT-C4K-PTB16",
                week=43,
                year=2026,
                expected_note="  Ghi chú tay của QC\n",
                lesson="1",
                class_date_iso="2026-10-24",
                session_id="6274",
            )
            self.assertEqual((persisted_ws_mismatch, obs_ws), (False, "Ghi chú tay của QC"))

            # Fallback inner_text path also preserves leading/trailing whitespace and newline
            ws_row = _make_row(
                "6274",
                [
                    _make_cell("1"),
                    _make_cell("VT-C4K-PTB16"),
                    _make_cell("1"),
                    _make_cell("24/10/2026"),
                    _make_cell("  QC fallback\n", current_note=None),
                ],
            )
            tr_loc.all = AsyncMock(return_value=[header_row, ws_row])
            inspected_ws, note_ws = await read_checker_note_by_session(
                page,
                session_id="6274",
                class_code="VT-C4K-PTB16",
                lesson="1",
            )
            self.assertEqual((inspected_ws, note_ws), (True, "  QC fallback\n"))
            persisted_ws_ok, obs_ws_ok = await verify_checker_note_persisted(
                page,
                class_code="VT-C4K-PTB16",
                week=43,
                year=2026,
                expected_note="  QC fallback\n",
                lesson="1",
                class_date_iso="2026-10-24",
                session_id="6274",
            )
            self.assertEqual((persisted_ws_ok, obs_ws_ok), (True, "  QC fallback\n"))

    def test_legacy_wave4_auto_qc_wrapped_audits_prove_and_clear_resolved_issues(self) -> None:
        from services.bcnb_safety import (
            extract_proven_auto_issues_from_audits,
            merge_checker_issue_note,
        )

        legacy_audits = [
            {
                "action_type": "BCNB_UPDATE_CHECKER_NOTE",
                "target_id": "VT-C4K-GB42-HB",
                "mode": "production",
                "outcome": "VERIFIED",
                "before_state": {"bcnb_session_id": "6052", "qc_issue_note": ""},
                "after_state": {
                    "bcnb_session_id": "6052",
                    "qc_issue_note": (
                        "[Auto QC: [Zalo] Có báo cáo gửi 18/10 trước ngày học target "
                        "BCNB W44/2026, ngày 28/10, buổi 12 — không dùng cho dòng này.]"
                    ),
                },
                "reason": {
                    "bcnb_session_id": "6052",
                    "class_date": "2026-10-28",
                    "lesson": "12",
                    "week": 44,
                    "year": 2026,
                    "auto_issues": [
                        "[Zalo] Có báo cáo gửi 18/10 trước ngày học target BCNB W44/2026, ngày 28/10, buổi 12 — không dùng cho dòng này."
                    ],
                },
            },
            {
                "action_type": "BCNB_UPDATE_CHECKER_NOTE",
                "target_id": "VT-C4K-GB42-HB",
                "mode": "production",
                "outcome": "VERIFIED",
                "before_state": {
                    "bcnb_session_id": "6052",
                    "qc_issue_note": (
                        "[Auto QC: [Zalo] Có báo cáo gửi 18/10 trước ngày học target "
                        "BCNB W44/2026, ngày 28/10, buổi 12 — không dùng cho dòng này.]"
                    ),
                },
                "after_state": {
                    "bcnb_session_id": "6052",
                    "qc_issue_note": (
                        "[Auto QC: [Zalo] Có báo cáo gửi 18/10 trước ngày học target "
                        "BCNB W44/2026, ngày 28/10, buổi 12 — không dùng cho dòng này.; "
                        "[LMS] Chưa ghi nội dung bài học; [LMS] Chưa nhận xét học viên (3/3 HS)]"
                    ),
                },
                "reason": {
                    "bcnb_session_id": "6052",
                    "class_date": "2026-10-28",
                    "lesson": "12",
                    "week": 44,
                    "year": 2026,
                    "auto_issues": [
                        "[Zalo] Có báo cáo gửi 18/10 trước ngày học target BCNB W44/2026, ngày 28/10, buổi 12 — không dùng cho dòng này.",
                        "[LMS] Chưa ghi nội dung bài học",
                        "[LMS] Chưa nhận xét học viên (3/3 HS)",
                    ],
                },
            },
        ]
        proven = extract_proven_auto_issues_from_audits(
            legacy_audits,
            class_code="VT-C4K-GB42-HB",
            lesson="12",
            week=44,
            year=2026,
            session_id="6052",
            class_date_iso="2026-10-28",
        )
        self.assertEqual(len(proven), 3)
        existing_unwrapped = (
            "[Zalo] Có báo cáo gửi 18/10 trước ngày học target BCNB W44/2026, ngày 28/10, buổi 12 — không dùng cho dòng này.; "
            "[LMS] Chưa ghi nội dung bài học; [LMS] Chưa nhận xét học viên (3/3 HS)"
        )
        merged = merge_checker_issue_note(
            existing_unwrapped,
            ["[LMS] Nhận xét thiếu ý"],
            proven_auto_issues=proven,
        )
        self.assertEqual(merged, "[LMS] Nhận xét thiếu ý")

    async def test_6_5_2_update_bcnb_reports_skips_future_lesson_14_and_processes_completed_lesson_14(
        self,
    ) -> None:
        from services.zalo_bcnb_service import update_bcnb_reports

        audit_repo = AsyncMock()
        audit_repo.record_intent.return_value = (
            {"id": 901, "outcome": "INTENT_RECORDED"},
            True,
        )
        job_repo = AsyncMock()
        checkbox = AsyncMock()
        checkbox.count.return_value = 1
        checkbox.is_checked.return_value = False
        fake_cell = MagicMock()
        fake_cell.locator.return_value.first = checkbox

        fake_rows = [
            {
                "row": MagicMock(),
                "cells": [fake_cell] * 12,
                "week": 46,
                "year": 2026,
                "ma_lop": "VT-C4K-GB42-HB",
                "buoi_so": "14",
                "ngay_hoc": "11/11/2026",
                "ngay_hoc_iso": "2026-11-11",
                "zalo_deadline": "20:00 12/11/2026",
                "bcnb_session_id": "6901",
                "khoi": "Coding",
                "nx_zalo_checked": False,
                "nx_lms_checked": True,
                "qc_issue_note": "",
                "checker_note_unreadable": False,
            },
            {
                "row": MagicMock(),
                "cells": [fake_cell] * 12,
                "week": 46,
                "year": 2026,
                "ma_lop": "VT-C4K-GI32",
                "buoi_so": "14",
                "ngay_hoc": "13/11/2026",
                "ngay_hoc_iso": "2026-11-13",
                "zalo_deadline": "20:00 14/11/2026",
                "bcnb_session_id": "6902",
                "khoi": "Coding",
                "nx_zalo_checked": False,
                "nx_lms_checked": False,
                "qc_issue_note": "",
                "checker_note_unreadable": False,
            },
        ]
        exempt_gb42 = {
            "class_code": "VT-C4K-GB42-HB",
            "lesson": "14",
            "class_date": "11/11/2026",
            "class_date_iso": "2026-11-11",
            "week": 46,
            "year": 2026,
            "target_kind": "EXEMPTION",
        }
        deferred_gi32 = {
            "class_code": "VT-C4K-GI32",
            "lesson": "14",
            "class_date": "13/11/2026",
            "class_date_iso": "2026-11-13",
            "week": 46,
            "year": 2026,
            "target_kind": "EXEMPTION",
        }
        scan_results = [
            {
                "group": "MindX - VT-C4K-GB42-HB",
                "person": "GV C",
                "status": "⚪ Miễn nhận xét Zalo (Buổi 14)",
                "evidence_state": "LESSON_14_EXEMPTION",
                "scan_target": exempt_gb42,
            }
        ]
        page, _, _, _ = self.make_dependencies()
        with (
            patch(
                "services.zalo_bcnb_service._read_bcnb_schedule_rows",
                AsyncMock(return_value=fake_rows),
            ),
            patch(
                "services.zalo_bcnb_service.resolve_report_columns",
                AsyncMock(return_value=(1, 2, 8)),
            ),
            patch(
                "services.zalo_bcnb_service.execute_verified_checkbox_action",
                AsyncMock(return_value="VERIFIED"),
            ) as mock_tick,
        ):
            summary = await update_bcnb_reports(
                page,
                job_id=901,
                execution_mode="production",
                scan_results=scan_results,
                today=datetime(2026, 11, 12, 10, 0, tzinfo=BUSINESS_TIMEZONE),
                scan_plan={
                    "selected_weeks": [{"week": 45, "year": 2026}, {"week": 46, "year": 2026}],
                    "latest_week": {"week": 46, "year": 2026},
                    "targets": [],
                    "exempt_targets": [exempt_gb42],
                    "deferred_targets": [deferred_gi32],
                },
                job_repo=job_repo,
                audit_repo=audit_repo,
                period_filter={(46, 2026)},
            )
        # Only GB42-HB (11/11) was ticked; GI32 (13/11 future) was skipped!
        self.assertEqual(mock_tick.await_count, 1)
        self.assertEqual(mock_tick.await_args.kwargs["class_code"], "VT-C4K-GB42-HB")
        self.assertEqual(summary["updated_count"], 1)

    def test_phase65_decoupled_comments_and_spck_verification_in_collect_auto_issues(self):
        from services.zalo_bcnb_service import _collect_row_verifiable_auto_issues

        # Case 1: lms_comments is COMPLETE (teacher added missing comment), lms_spck is UNVERIFIED
        # Old "[LMS] Chưa nhận xét học viên (1/1 HS)" must NOT be restored from existing_note!
        item_comments_fixed = {
            "evidence_state": "SUBMITTED_VERIFIED",
            "lms_comments": {"status": "COMPLETE"},
            "lms_spck": {"status": "UNVERIFIED", "reason": "spck_works_incomplete"},
            "lms_quality_issues": [
                {
                    "code": "LMS_MANUAL_CHECK",
                    "severity": "NOTE",
                    "text": "[LMS] Chưa kiểm tra được SPCK — danh sách nộp chưa đầy đủ, cần kiểm tra tay",
                }
            ],
            "zalo_content_issues": [],
        }
        issues_1, _ = _collect_row_verifiable_auto_issues(
            item_comments_fixed,
            lms_slots_by_class={},
            proven_auto_issues=[
                "[LMS] Chưa nhận xét học viên (1/1 HS)",
                "[LMS] Chưa nộp SPCK (1/1 HS)",
            ],
            existing_note="[LMS] Chưa nhận xét học viên (1/1 HS); [LMS] Chưa nộp SPCK (1/1 HS)",
        )
        self.assertNotIn("[LMS] Chưa nhận xét học viên (1/1 HS)", issues_1)
        self.assertIn("[LMS] Chưa nộp SPCK (1/1 HS)", issues_1)

        # Case 2: lms_spck is COMPLETE (teacher submitted SPCK), lms_comments is UNVERIFIED
        # Old "[LMS] Chưa nộp SPCK (1/1 HS)" must NOT be restored, while old comment issue stays preserved
        item_spck_fixed = {
            "evidence_state": "SUBMITTED_VERIFIED",
            "lms_comments": {"status": "UNVERIFIED"},
            "lms_spck": {"status": "COMPLETE"},
            "lms_quality_issues": [],
            "zalo_content_issues": [],
        }
        issues_2, _ = _collect_row_verifiable_auto_issues(
            item_spck_fixed,
            lms_slots_by_class={},
            proven_auto_issues=[
                "[LMS] Chưa nộp SPCK (1/1 HS)",
                "[LMS] Chưa nhận xét học viên (1/1 HS)",
            ],
            existing_note="[LMS] Chưa nộp SPCK (1/1 HS); [LMS] Chưa nhận xét học viên (1/1 HS)",
        )
        self.assertNotIn("[LMS] Chưa nộp SPCK (1/1 HS)", issues_2)
        self.assertIn("[LMS] Chưa nhận xét học viên (1/1 HS)", issues_2)

        # Case 3: Both lms_comments and lms_spck are UNVERIFIED -> both proven issues preserved
        item_both_unverified = {
            "evidence_state": "SUBMITTED_VERIFIED",
            "lms_comments": {"status": "UNVERIFIED"},
            "lms_spck": {"status": "UNVERIFIED", "reason": "spck_works_incomplete"},
            "lms_quality_issues": [],
            "zalo_content_issues": [],
        }
        issues_3, _ = _collect_row_verifiable_auto_issues(
            item_both_unverified,
            lms_slots_by_class={},
            proven_auto_issues=[
                "[LMS] Chưa nộp SPCK (1/1 HS)",
                "[LMS] Chưa nhận xét học viên (1/1 HS)",
            ],
            existing_note="[LMS] Chưa nộp SPCK (1/1 HS); [LMS] Chưa nhận xét học viên (1/1 HS)",
        )
        self.assertIn("[LMS] Chưa nộp SPCK (1/1 HS)", issues_3)
        self.assertIn("[LMS] Chưa nhận xét học viên (1/1 HS)", issues_3)

    async def test_production_dom_dirty_skips_reread_on_already_done_and_rereads_after_mutations(self):
        from services.zalo_bcnb_service import update_bcnb_reports

        def _build_row(code: str, sid: str, *, checked: bool) -> dict:
            cb = AsyncMock()
            cb.count.return_value = 1
            cb.is_checked.return_value = checked
            cell = MagicMock()
            cell.locator.return_value.first = cb
            return {
                "row": MagicMock(),
                "cells": [cell] * 12,
                "week": 43,
                "year": 2026,
                "ma_lop": code,
                "buoi_so": "2",
                "ngay_hoc": "24/10/2026",
                "ngay_hoc_iso": "2026-10-24",
                "zalo_deadline": "20:00 26/10/2026",
                "bcnb_session_id": sid,
                "khoi": "Coding",
                "nx_zalo_checked": checked,
                "nx_lms_checked": True,
                "qc_issue_note": "",
                "checker_note_unreadable": False,
            }

        def _build_scan_result(code: str, *, has_zalo_issue: bool = False) -> dict:
            st = {
                "class_code": code,
                "lesson": "2",
                "class_date": "24/10/2026",
                "class_date_iso": "2026-10-24",
                "week": 43,
                "year": 2026,
            }
            return {
                "group": f"[MINDX] {code}",
                "person": "GV Test",
                "status": "🟢 Đã nộp đúng hạn – Có minh chứng",
                "evidence_state": "SUBMITTED_VERIFIED",
                "zalo_content_issues": ["[Zalo] Sai số buổi"] if has_zalo_issue else [],
                "scan_target": st,
                "evidence": {
                    "screenshot_path": f"static/screenshots/{code}.png",
                    "artifact_sha256": "a" * 64,
                    "classifier_result": {"matched_ui_sent_at": "24/10/2026"},
                    "date_context": {
                        "target_week": 43,
                        "target_year": 2026,
                        "target_lesson": "2",
                        "target_class_date": "2026-10-24",
                        **({"content_lesson": "3"} if has_zalo_issue else {}),
                    },
                },
            }

        clean_slot = {
            "index": 1,
            "date": "2026-10-24T01:00:00.000Z",
            "startTime": "2026-10-24T01:00:00.000Z",
            "summary": "Ôn tập kiến thức vòng lặp và thực hành bài tập nhóm trên lớp.",
            "studentAttendance": [{"status": "ABSENT", "comment": ""}],
        }
        codes = ["VT-C4K-GA01", "VT-C4K-GA02", "VT-C4K-GA03"]
        lms_slots = {code: [dict(clean_slot)] for code in codes}

        # Case 1: 3 consecutive ALREADY_DONE + NO_CHANGE rows -> only 1 initial table read!
        rows_all_done = [
            _build_row(code, f"700{idx}", checked=True)
            for idx, code in enumerate(codes, start=1)
        ]
        results_all_done = [_build_scan_result(code) for code in codes]
        finalized_1: list[str] = []

        async def _on_finalized_1(item: dict) -> None:
            finalized_1.append(f"{item['class_code']}:{item['status']}")

        page, _, _, _ = self.make_dependencies()
        audit_repo = AsyncMock()
        job_repo = AsyncMock()
        read_mock_1 = AsyncMock(return_value=rows_all_done)
        resolve_cols_1 = AsyncMock(return_value=(1, 2, 8))
        with (
            patch("services.zalo_bcnb_service._read_bcnb_schedule_rows", read_mock_1),
            patch("services.zalo_bcnb_service.resolve_report_columns", resolve_cols_1),
        ):
            summary_1 = await update_bcnb_reports(
                page,
                job_id=710,
                execution_mode="production",
                scan_results=results_all_done,
                today=datetime(2026, 10, 29, tzinfo=BUSINESS_TIMEZONE),
                scan_plan={
                    "selected_weeks": [{"week": 43, "year": 2026}, {"week": 42, "year": 2026}],
                    "latest_week": {"week": 43, "year": 2026},
                    "targets": [r["scan_target"] for r in results_all_done],
                },
                job_repo=job_repo,
                audit_repo=audit_repo,
                period_filter={(43, 2026)},
                lms_slots_by_class=lms_slots,
                on_row_finalized=_on_finalized_1,
            )

        self.assertEqual(read_mock_1.await_count, 1)
        self.assertEqual(resolve_cols_1.await_count, 1)
        self.assertEqual(summary_1["updated_count"], 0)
        self.assertEqual(
            finalized_1,
            [
                "VT-C4K-GA01:ALREADY_DONE",
                "VT-C4K-GA02:ALREADY_DONE",
                "VT-C4K-GA03:ALREADY_DONE",
            ],
        )

        # Case 2: Row 1 ticks checkbox (Stage C refreshes once and clears dom_dirty),
        # Row 2 is ALREADY_DONE (0ms cache reuse) then POSTs checker note (sets dom_dirty=True),
        # Row 3 re-reads table at top of loop because Row 2 mutated DOM!
        snap_initial = [
            _build_row("VT-C4K-GA01", "7001", checked=False),
            _build_row("VT-C4K-GA02", "7002", checked=True),
            _build_row("VT-C4K-GA03", "7003", checked=True),
        ]
        snap_after_row1_tick = [
            _build_row("VT-C4K-GA01", "7001", checked=True),
            _build_row("VT-C4K-GA02", "7002", checked=True),
            _build_row("VT-C4K-GA03", "7003", checked=True),
        ]
        snap_after_row2_note = [
            _build_row("VT-C4K-GA01", "7001", checked=True),
            {**_build_row("VT-C4K-GA02", "7002", checked=True), "qc_issue_note": "[Zalo] Sai số buổi"},
            _build_row("VT-C4K-GA03", "7003", checked=True),
        ]
        read_mock_2 = AsyncMock(
            side_effect=[snap_initial, snap_after_row1_tick, snap_after_row2_note]
        )
        results_mixed = [
            _build_scan_result("VT-C4K-GA01", has_zalo_issue=False),
            _build_scan_result("VT-C4K-GA02", has_zalo_issue=True),
            _build_scan_result("VT-C4K-GA03", has_zalo_issue=False),
        ]
        tick_mock_2 = AsyncMock(return_value="VERIFIED")
        note_mock_2 = AsyncMock(return_value="VERIFIED")
        with (
            patch("services.zalo_bcnb_service._read_bcnb_schedule_rows", read_mock_2),
            patch(
                "services.zalo_bcnb_service.resolve_report_columns",
                AsyncMock(return_value=(1, 2, 8)),
            ),
            patch(
                "services.zalo_bcnb_service.execute_verified_checkbox_action",
                tick_mock_2,
            ),
            patch(
                "services.zalo_bcnb_service.execute_verified_checker_note_action",
                note_mock_2,
            ),
        ):
            summary_2 = await update_bcnb_reports(
                page,
                job_id=711,
                execution_mode="production",
                scan_results=results_mixed,
                today=datetime(2026, 10, 29, tzinfo=BUSINESS_TIMEZONE),
                scan_plan={
                    "selected_weeks": [{"week": 43, "year": 2026}, {"week": 42, "year": 2026}],
                    "latest_week": {"week": 43, "year": 2026},
                    "targets": [r["scan_target"] for r in results_mixed],
                },
                job_repo=job_repo,
                audit_repo=audit_repo,
                period_filter={(43, 2026)},
                lms_slots_by_class=lms_slots,
            )

        self.assertEqual(tick_mock_2.await_count, 1)
        self.assertEqual(note_mock_2.await_count, 1)
        # Exactly 3 reads: initial + post-Row1-tick before Stage C + pre-Row3 after Row2 note POST
        self.assertEqual(read_mock_2.await_count, 3)
        self.assertEqual(summary_2["updated_count"], 1)
        self.assertEqual(summary_2["checker_note_updated_count"], 1)

    async def test_read_bcnb_schedule_rows_playwright_fast_path_and_fallback(self):
        from types import SimpleNamespace
        from services.zalo_bcnb_service import _read_bcnb_schedule_rows

        class _FakeCellLoc:
            def __init__(self, idx: int):
                self.idx = idx

        class _FakeTdCollection:
            def nth(self, idx: int):
                return _FakeCellLoc(idx)

            async def all(self):
                raise AssertionError("Fast path must not call per-row locator('td').all()")

        class _FakeTrRow:
            def locator(self, selector: str):
                assert selector == "td"
                return _FakeTdCollection()

        header_tr = _FakeTrRow()
        data_tr = _FakeTrRow()

        class _FakeTableTrLoc:
            async def all(self):
                return [header_tr, data_tr]

        class _FakePlaywrightPage:
            __module__ = "playwright.async_api._generated"

            def __init__(self, eval_result):
                self._eval_result = eval_result
                self.evaluate_calls = 0

            def locator(self, selector: str):
                assert selector == "table tr"
                return _FakeTableTrLoc()

            async def evaluate(self, _script, _arg=None):
                self.evaluate_calls += 1
                if isinstance(self._eval_result, Exception):
                    raise self._eval_result
                return self._eval_result

        eval_payload = [
            {
                "cellCount": 0,
                "texts": [],
                "sessionId": "",
                "rowBlock": "",
                "nxZaloChecked": None,
                "nxLmsChecked": None,
                "checkerNote": {"present": False, "attrRaw": None, "fieldVal": None, "textRaw": None},
                "instructorNote": {"present": False, "attrRaw": None, "fieldVal": None, "textRaw": None},
            },
            {
                "cellCount": 9,
                "texts": [
                    "1",
                    "VT-C4K-PTA05",
                    "12",
                    "18:00\n24/10/2026",
                    "20:00 26/10/2026",
                    "Coding",
                    "",
                    "+ Ghi chú QC",
                    "⚠️ Chưa nộp SPCK",
                ],
                "sessionId": "8899",
                "rowBlock": "Coding",
                "nxZaloChecked": True,
                "nxLmsChecked": False,
                "checkerNote": {
                    "present": True,
                    "attrRaw": "  Ghi chú QC giữ nguyên  ",
                    "fieldVal": None,
                    "textRaw": "+ Ghi chú QC",
                },
                "instructorNote": {
                    "present": True,
                    "attrRaw": "",
                    "fieldVal": None,
                    "textRaw": "+ GV nhập giải trình",
                },
            },
        ]
        pw_page = _FakePlaywrightPage(eval_payload)
        job_repo = AsyncMock()
        ext_cols = {
            "block_index": 5,
            "zalo_checkbox_index": 6,
            "lms_deadline_index": None,
            "lms_checkbox_index": 6,
            "checker_note_index": 7,
            "instructor_note_index": 7,
            "evaluation_status_index": 8,
        }
        with (
            patch("services.zalo_bcnb_service.select_week_checked", AsyncMock(return_value=(43, 2026))),
            patch("services.zalo_bcnb_service.resolve_schedule_columns", AsyncMock(return_value=(1, 2, 3, 4))),
            patch("services.zalo_bcnb_service.resolve_extended_bcnb_columns", AsyncMock(return_value=ext_cols)),
        ):
            snap = await _read_bcnb_schedule_rows(
                pw_page,
                week=43,
                year=2026,
                job_id=10,
                today=datetime(2026, 10, 29, tzinfo=BUSINESS_TIMEZONE),
                job_repo=job_repo,
            )

        self.assertEqual(pw_page.evaluate_calls, 1)
        self.assertEqual(len(snap), 1)
        self.assertEqual(snap[0]["ma_lop"], "VT-C4K-PTA05")
        self.assertEqual(snap[0]["buoi_so"], "12")
        self.assertEqual(snap[0]["ngay_hoc_iso"], "2026-10-24")
        self.assertEqual(snap[0]["bcnb_session_id"], "8899")
        self.assertIs(snap[0]["nx_zalo_checked"], True)
        self.assertIs(snap[0]["nx_lms_checked"], False)
        self.assertEqual(snap[0]["qc_issue_note"], "  Ghi chú QC giữ nguyên  ")
        self.assertEqual(snap[0]["instructor_note"], "")
        self.assertFalse(snap[0]["checker_note_unreadable"])
        self.assertEqual(len(snap[0]["cells"]), 9)
        self.assertEqual(snap[0]["cells"][6].idx, 6)

        # Fallback path: when page.evaluate fails, per-row locator loop runs cleanly
        class _FallbackCell:
            def __init__(self, text: str):
                self._text = text

            async def inner_text(self):
                return self._text

        class _FallbackTr:
            def __init__(self, cells: list[_FallbackCell], sid: str = ""):
                self._cells = cells
                self._sid = sid

            async def get_attribute(self, name: str):
                return self._sid if name == "data-session-id" else None

            def locator(self, selector: str):
                assert selector == "td"
                return SimpleNamespace(all=AsyncMock(return_value=self._cells))

        fb_rows = [
            _FallbackTr([]),
            _FallbackTr(
                [
                    _FallbackCell("1"),
                    _FallbackCell("VT-C4K-PTA06"),
                    _FallbackCell("5"),
                    _FallbackCell("25/10/2026"),
                    _FallbackCell("20:00 27/10/2026"),
                ],
                sid="9001",
            ),
        ]

        class _FallbackPwPage(_FakePlaywrightPage):
            __module__ = "playwright.async_api._generated"

            def locator(self, selector: str):
                assert selector == "table tr"
                return SimpleNamespace(all=AsyncMock(return_value=fb_rows))

        fb_page = _FallbackPwPage(RuntimeError("evaluate unavailable"))
        with (
            patch("services.zalo_bcnb_service.select_week_checked", AsyncMock(return_value=(43, 2026))),
            patch("services.zalo_bcnb_service.resolve_schedule_columns", AsyncMock(return_value=(1, 2, 3, 4))),
            patch("services.zalo_bcnb_service.resolve_extended_bcnb_columns", AsyncMock(return_value={})),
        ):
            fb_snap = await _read_bcnb_schedule_rows(
                fb_page,
                week=43,
                year=2026,
                job_id=11,
                today=datetime(2026, 10, 29, tzinfo=BUSINESS_TIMEZONE),
                job_repo=job_repo,
            )

        self.assertEqual(fb_page.evaluate_calls, 1)
        self.assertEqual(len(fb_snap), 1)
        self.assertEqual(fb_snap[0]["ma_lop"], "VT-C4K-PTA06")
        self.assertEqual(fb_snap[0]["bcnb_session_id"], "9001")

    def test_spck_prefix_and_manual_check_markers_in_collect_auto_issues(self):
        from services.zalo_bcnb_service import (
            _collect_row_verifiable_auto_issues,
            _is_zalo_scan_indeterminate,
        )

        self.assertTrue(
            _is_zalo_scan_indeterminate(
                {"evidence_state": "SUBMITTED_VERIFIED"},
                ["[Zalo] Kiểm tra tay tin nhắn"],
            )
        )

        with patch(
            "services.zalo_bcnb_service.split_checker_issue_note",
            return_value=("Ghi chú tay QC", ["[SPCK] Chưa nộp (0/4)"]),
        ):
            issues_fixed, should_sync_fixed = _collect_row_verifiable_auto_issues(
                {
                    "evidence_state": "SUBMITTED_VERIFIED",
                    "lesson": "12",
                    "lms_comments": {"status": "COMPLETE"},
                    "lms_spck": {"status": "COMPLETE"},
                    "lms_quality_issues": [],
                    "zalo_content_issues": [],
                },
                existing_note="Ghi chú tay QC | [SPCK] Chưa nộp (0/4)",
                lms_slots_by_class={"VT-CSI01": [{}]},
                proven_auto_issues=["[SPCK] Chưa nộp (0/4)"],
            )
            self.assertEqual(issues_fixed, [])
            self.assertTrue(should_sync_fixed)

            issues_outage, _ = _collect_row_verifiable_auto_issues(
                {
                    "evidence_state": "SUBMITTED_VERIFIED",
                    "lesson": "12",
                    "lms_quality_issues": [],
                    "zalo_content_issues": [],
                },
                existing_note="Ghi chú tay QC | [SPCK] Chưa nộp (0/4)",
                lms_slots_by_class=None,
                proven_auto_issues=["[SPCK] Chưa nộp (0/4)"],
            )
            self.assertEqual(issues_outage, ["[SPCK] Chưa nộp (0/4)"])

    def test_missing_attendance_supersedes_legacy_notes_and_unverified_dedups_summary_in_collect(
        self,
    ):
        from services.bcnb_safety import merge_checker_issue_note
        from services.zalo_bcnb_service import _collect_row_verifiable_auto_issues

        proven_prior = [
            "[LMS] Chưa ghi nội dung bài học",
            "[LMS] Điền tóm tắt bài",
            "[LMS] Kiểm tra tay trên LMS",
            "[SPCK] Chưa nộp (0/6)",
        ]
        existing_teaching = (
            "QC ghi tay | [LMS] Chưa ghi nội dung bài học; "
            "[LMS] Điền tóm tắt bài; [LMS] Kiểm tra tay trên LMS; [SPCK] Chưa nộp (0/6)"
        )

        # 1. MISSING_ATTENDANCE replaces all prior LMS/SPCK notes with strictly [LMS] Chưa điểm danh
        row_missing_att = {
            "evidence_state": "SUBMITTED_VERIFIED",
            "lesson": "12",
            "lms_attendance": {"status": "MISSING_ATTENDANCE", "active_student_count": 6},
            "lms_comments": {"status": "MISSING_ATTENDANCE"},
            "lms_spck": {"status": "MISSING_ATTENDANCE"},
            "lms_quality_issues": [
                {"code": "LMS_QUALITY_FAIL", "severity": "FAIL", "text": "[LMS] Chưa điểm danh"}
            ],
            "quality_issues": [
                {"code": "LMS_QUALITY_FAIL", "severity": "FAIL", "text": "[LMS] Chưa điểm danh"}
            ],
            "zalo_content_issues": [],
            "scan_target": {"class_code": "VT-KIND-ROB4B04", "lesson": "12"},
        }
        effective, should_sync = _collect_row_verifiable_auto_issues(
            row_missing_att,
            existing_note=existing_teaching,
            lms_slots_by_class={"VT-KIND-ROB4B04": [{"activeClassStudentCount": 6}]},
            proven_auto_issues=proven_prior,
        )
        self.assertTrue(should_sync)
        self.assertEqual([str(x.get("text") if isinstance(x, dict) else x) for x in effective], ["[LMS] Chưa điểm danh"])
        merged_note = merge_checker_issue_note(
            existing_teaching, effective, proven_auto_issues=proven_prior
        )
        self.assertEqual(merged_note, "QC ghi tay | [LMS] Chưa điểm danh")

        # 2. When UNVERIFIED (e.g. partial fetch), legacy [LMS] Chưa ghi nội dung bài học is dropped
        #    when current raw_lms already has [LMS] Chưa có nội dung bài
        row_unverified = {
            "evidence_state": "SUBMITTED_VERIFIED",
            "lesson": "12",
            "lms_attendance": {"status": "UNVERIFIED", "unverified_count": 1},
            "lms_comments": {"status": "UNVERIFIED"},
            "lms_spck": {"status": "UNVERIFIED"},
            "lms_quality_issues": [
                {"code": "LMS_SUMMARY_NOTE", "severity": "NOTE", "text": "[LMS] Chưa có nội dung bài"},
                {"code": "LMS_MANUAL_CHECK", "severity": "NOTE", "text": "[LMS] Kiểm tra tay trên LMS"},
            ],
            "quality_issues": [
                "[LMS] Chưa ghi nội dung bài học",
                {"code": "LMS_SUMMARY_NOTE", "severity": "NOTE", "text": "[LMS] Chưa có nội dung bài"},
                {"code": "LMS_MANUAL_CHECK", "severity": "NOTE", "text": "[LMS] Kiểm tra tay trên LMS"},
            ],
            "zalo_content_issues": [],
            "scan_target": {"class_code": "VT-KIND-ROB4B04", "lesson": "12"},
        }
        eff_unv, sync_unv = _collect_row_verifiable_auto_issues(
            row_unverified,
            existing_note=(
                "QC ghi tay | [LMS] Chưa ghi nội dung bài học; "
                "[LMS] Không tải được đầy đủ dữ liệu buổi học từ LMS, cần kiểm tra thủ công"
            ),
            lms_slots_by_class={"VT-KIND-ROB4B04": [{"truncated": True}]},
            proven_auto_issues=[
                "[LMS] Chưa ghi nội dung bài học",
                "[LMS] Không tải được đầy đủ dữ liệu buổi học từ LMS, cần kiểm tra thủ công",
            ],
        )
        self.assertTrue(sync_unv)
        eff_texts = [x.get("text") if isinstance(x, dict) else str(x) for x in eff_unv]
        self.assertEqual(eff_texts, ["[LMS] Chưa có nội dung bài", "[LMS] Kiểm tra tay trên LMS"])
        self.assertNotIn(
            "[LMS] Chưa ghi nội dung bài học",
            [x.get("text") if isinstance(x, dict) else str(x) for x in row_unverified["quality_issues"]],
        )

        # 3. Prior verified [SPCK] Chưa nộp (0/6) + [SPCK] Kiểm tra tay trên LMS -> strips [SPCK] Kiểm tra tay trên LMS
        row_spck_dup = {
            "evidence_state": "NOT_FOUND_VERIFIED",
            "lesson": "12",
            "lms_attendance": {"status": "VERIFIED", "attended_count": 6},
            "lms_comments": {"status": "COMPLETE", "submitted_count": 6},
            "lms_spck": {"status": "UNVERIFIED", "submitted_count": 0},
            "lms_quality_issues": [
                {"code": "LMS_SUMMARY_NOTE", "severity": "NOTE", "text": "[LMS] Chưa có nội dung bài"},
                {"code": "LMS_MANUAL_CHECK", "severity": "NOTE", "text": "[SPCK] Kiểm tra tay trên LMS"},
                {"code": "LMS_SPCK_MISSING", "severity": "FAIL", "text": "[SPCK] Chưa nộp (0/6)"},
            ],
            "quality_issues": [
                {"code": "LMS_SUMMARY_NOTE", "severity": "NOTE", "text": "[LMS] Chưa có nội dung bài"},
                {"code": "LMS_MANUAL_CHECK", "severity": "NOTE", "text": "[SPCK] Kiểm tra tay trên LMS"},
                {"code": "LMS_SPCK_MISSING", "severity": "FAIL", "text": "[SPCK] Chưa nộp (0/6)"},
            ],
            "zalo_content_issues": [],
            "scan_target": {"class_code": "VT-ROB-SEMIA06", "lesson": "12"},
        }
        eff_spck_dup, sync_spck_dup = _collect_row_verifiable_auto_issues(
            row_spck_dup,
            existing_note="[LMS] Điền tóm tắt bài; [SPCK] Chưa nộp (0/6)",
            lms_slots_by_class={"VT-ROB-SEMIA06": [{"index": 11, "studentWorksFetchError": True}]},
            proven_auto_issues=["[LMS] Điền tóm tắt bài", "[SPCK] Chưa nộp (0/6)"],
        )
        self.assertTrue(sync_spck_dup)
        eff_spck_texts = [x.get("text") if isinstance(x, dict) else str(x) for x in eff_spck_dup]
        self.assertEqual(eff_spck_texts, ["[LMS] Chưa có nội dung bài", "[SPCK] Chưa nộp (0/6)"])
        self.assertNotIn("[SPCK] Kiểm tra tay trên LMS", eff_spck_texts)

    def test_teaching_2026_12_js_checkbox_fallback_and_update_note_string_success(self):
        # Execute the real embedded JS payloads in Node against a 13-col Teaching 2026-12 DOM mock
        harness = f"""
const clickFallback = {_CLICK_CHECKBOX_FALLBACK_JS};
const updateNote = {_UPDATE_CHECKER_NOTE_JS};

function makeCell(innerText, opts = {{}}) {{
  const attrs = opts.attrs || {{}};
  return {{
    innerText,
    textContent: innerText,
    getAttribute: (k) => (k in attrs ? attrs[k] : null),
    hasAttribute: (k) => (k in attrs),
    querySelector: (sel) => {{
      if (sel.includes('cnx-class-link') && opts.linkText) {{
        return {{ innerText: opts.linkText, textContent: opts.linkText }};
      }}
      return null;
    }},
  }};
}}

const headers = [
  '#', 'Mã lớp / Khối', 'Buổi', 'Giảng viên & Trợ giảng', 'ĐD LMS',
  'Deadline Zalo', 'NX Zalo', 'Deadline LMS', 'NX LMS',
  'Mô tả vấn đề (QC)', 'Ghi chú Giảng viên', 'Tình trạng', 'Thao tác'
].map(h => makeCell(h));

function buildDom(noteAttr, fetchPayload, opts = {{}}) {{
  const hasNoteCellClass = opts.hasNoteCellClass !== false;
  const linkCode = opts.linkCode || 'VT-ROB-ARMA15';
  const rowAttrCode = opts.rowAttrCode || 'vt-rob-arma15';
  const customHeaders = opts.headers ? opts.headers.map(h => makeCell(h)) : headers;
  const tds = [
    makeCell('1'),
    makeCell(linkCode + '\\nRobotics\\n4 HS', {{ linkText: linkCode }}),
    makeCell('B14\\n07/12'),
    makeCell('LEC\\nNguyễn Văn A\\nTA\\nTrần Văn B'),
    makeCell('4/4'),
    makeCell('20:00 10/12/2026'),
    makeCell(''),
    makeCell('20:00 10/12/2026'),
    makeCell('4/4 LMS'),
    makeCell(noteAttr === '""' ? '+ Ghi chú QC' : JSON.parse(noteAttr), {{
      attrs: {{
        'data-note-type': 'checker',
        'data-current-note': noteAttr,
        class: hasNoteCellClass ? 'cnx-note-cell note-cell is-editable' : 'cnx-note-cell is-editable',
      }},
    }}),
    makeCell('+ GV giải trình', {{
      attrs: {{ 'data-note-type': 'teacher', 'data-current-note': '""', class: 'cnx-note-cell note-cell' }},
    }}),
    makeCell('Đã hoàn tất nhận xét Zalo, chưa nhận xét LMS'),
    makeCell(''),
  ];
  const headerTr = {{
    getAttribute: () => null,
    querySelectorAll: (sel) => (sel.includes('th') ? customHeaders : []),
  }};
  const dataTr = {{
    getAttribute: (k) => ({{
      'data-session-id': '9012',
      'data-class-code': rowAttrCode,
      'data-session-num': '14',
    }}[k] ?? null),
    querySelectorAll: (sel) => (sel === 'td' ? tds : []),
    querySelector: (sel) => {{
      if (sel.includes('a.cnx-class-link')) {{
        return {{ innerText: linkCode, textContent: linkCode }};
      }}
      if (sel.includes('td[data-note-type="checker"]')) return tds[9];
      if (sel.includes('.note-cell[data-note-type="checker"]') && hasNoteCellClass) return tds[9];
      return null;
    }},
    closest: (sel) => (sel === 'table' ? table : null),
  }};
  const table = {{
    querySelectorAll: (sel) => (sel === 'tr' ? [headerTr, dataTr] : []),
  }};
  global.document = {{
    querySelectorAll: (sel) => (sel === 'table tr' ? [headerTr, dataTr] : []),
    querySelector: (sel) => (sel.includes('csrf_token') ? {{ value: 'tok_2026' }} : null),
    scripts: [],
  }};
  global.window = {{ location: {{ href: 'https://teachingmindx.top/check_nhanxet.php' }} }};
  global.fetch = async () => ({{
    ok: true,
    status: 200,
    text: async () => JSON.stringify(fetchPayload),
  }});
  const checkbox = {{
    disabled: false,
    checked: false,
    closest: (sel) => (sel === 'tr' ? dataTr : null),
    click() {{ this.checked = true; }},
  }};
  return {{ checkbox, dataTr }};
}}

(async () => {{
  // 1. Checkbox fallback matches merged Mã lớp / Khối and B14\\n07/12
  const d1 = buildDom('""', {{ success: 'Đã lưu ghi chú!' }});
  const clickOk = clickFallback(d1.checkbox, {{ classCode: 'VT-ROB-ARMA15', lesson: '14' }});
  const clickWrongLesson = clickFallback(
    {{ ...d1.checkbox, checked: false }},
    {{ classCode: 'VT-ROB-ARMA15', lesson: '13' }}
  );

  // 2. update_note accepts non-empty Vietnamese string data.success
  const noteStrOk = await updateNote({{
    sessionId: '9012',
    classCode: 'VT-ROB-ARMA15',
    lesson: '14',
    note: '[LMS] Thiếu xếp hạng',
    expectedExistingNote: '',
  }});

  // 3. update_note rejects string success if error is also present, and rejects empty string success
  buildDom('""', {{ success: 'ok', error: 'CSRF invalid' }});
  const noteWithError = await updateNote({{
    sessionId: '9012',
    classCode: 'VT-ROB-ARMA15',
    lesson: '14',
    note: '[LMS] Thiếu xếp hạng',
    expectedExistingNote: '',
  }});
  buildDom('""', {{ success: '   ' }});
  const noteBlankSuccess = await updateNote({{
    sessionId: '9012',
    classCode: 'VT-ROB-ARMA15',
    lesson: '14',
    note: '[LMS] Thiếu xếp hạng',
    expectedExistingNote: '',
  }});

  // 4. Direct <td> note-cell (even without .note-cell class) detects CONCURRENT_NOTE_EDIT
  buildDom(JSON.stringify('QC đã ghi tay'), {{ success: 'Đã lưu' }}, {{ hasNoteCellClass: false }});
  const noteConcurrent = await updateNote({{
    sessionId: '9012',
    classCode: 'VT-ROB-ARMA15',
    lesson: '14',
    note: '[LMS] Thiếu xếp hạng',
    expectedExistingNote: '',
  }});

  // 5. Invalid non-empty lesson inputs ("0", "B0") must fail closed (never bypass lesson guard)
  const dZero = buildDom('""', {{ success: 'Đã lưu' }});
  const clickZeroLesson = clickFallback(dZero.checkbox, {{ classCode: 'VT-ROB-ARMA15', lesson: '0' }});
  const clickB0Lesson = clickFallback({{ ...dZero.checkbox, checked: false }}, {{ classCode: 'VT-ROB-ARMA15', lesson: 'B0' }});
  const noteZeroLesson = await updateNote({{
    sessionId: '9012',
    classCode: 'VT-ROB-ARMA15',
    lesson: '0',
    note: '[LMS] Thiếu xếp hạng',
    expectedExistingNote: '',
  }});
  const noteB0Lesson = await updateNote({{
    sessionId: '9012',
    classCode: 'VT-ROB-ARMA15',
    lesson: 'B0',
    note: '[LMS] Thiếu xếp hạng',
    expectedExistingNote: '',
  }});

  // 6. Conflicting a.cnx-class-link vs tr[data-class-code] when class header is absent must fail closed
  buildDom('""', {{ success: 'Đã lưu' }}, {{
    headers: ['#', 'Khác', 'Buổi', 'GV', 'ĐD', 'DL', 'Z', 'DL2', 'L', 'Mô tả vấn đề (QC)', 'GC', 'TT', 'Act'],
    linkCode: 'VT-OTHER-99',
    rowAttrCode: 'vt-rob-arma15',
  }});
  const noteConflictLink = await updateNote({{
    sessionId: '9012',
    classCode: 'VT-ROB-ARMA15',
    lesson: '14',
    note: '[LMS] Thiếu xếp hạng',
    expectedExistingNote: '',
  }});

  // 7. Blank lesson string in JS guards & conflicting row attributes WITH standard headers must fail closed
  buildDom('""', {{ success: 'Đã lưu' }});
  const clickBlankLesson = clickFallback(global._cbEl, {{ classCode: 'VT-ROB-ARMA15', lesson: '' }});
  const noteBlankLesson = await updateNote({{
    sessionId: '9012',
    classCode: 'VT-ROB-ARMA15',
    lesson: '',
    note: '[LMS] Thiếu xếp hạng',
    expectedExistingNote: '',
  }});
  buildDom('""', {{ success: 'Đã lưu' }}, {{
    linkCode: 'VT-ROB-ARMA15',
    rowAttrCode: 'VT-OTHER-99',
  }});
  const clickConflictCodeStd = clickFallback(global._cbEl, {{ classCode: 'VT-ROB-ARMA15', lesson: '14' }});
  const noteConflictCodeStd = await updateNote({{
    sessionId: '9012',
    classCode: 'VT-ROB-ARMA15',
    lesson: '14',
    note: '[LMS] Thiếu xếp hạng',
    expectedExistingNote: '',
  }});

  console.log(JSON.stringify({{
    clickOk,
    clickWrongLesson,
    clickZeroLesson,
    clickB0Lesson,
    clickBlankLesson,
    clickConflictCodeStd,
    noteStrOk,
    noteWithError,
    noteBlankSuccess,
    noteConcurrent,
    noteZeroLesson,
    noteB0Lesson,
    noteBlankLesson,
    noteConflictLink,
    noteConflictCodeStd,
  }}));
}})();
"""
        proc = subprocess.run(
            ["node", "-e", harness],
            capture_output=True,
            text=True,
            check=True,
            timeout=15,
        )
        out = json.loads(proc.stdout.strip())
        self.assertTrue(out["clickOk"])
        self.assertFalse(out["clickWrongLesson"])
        self.assertFalse(out["clickZeroLesson"])
        self.assertFalse(out["clickB0Lesson"])
        self.assertFalse(out["clickBlankLesson"])
        self.assertFalse(out["clickConflictCodeStd"])
        self.assertTrue(out["noteStrOk"]["ok"])
        self.assertFalse(out["noteWithError"]["ok"])
        self.assertFalse(out["noteBlankSuccess"]["ok"])
        self.assertFalse(out["noteConcurrent"]["ok"])
        self.assertEqual(out["noteConcurrent"]["error"], "CONCURRENT_NOTE_EDIT")
        self.assertEqual(out["noteConcurrent"]["observed_note"], "QC đã ghi tay")
        self.assertFalse(out["noteZeroLesson"]["ok"])
        self.assertEqual(out["noteZeroLesson"]["error"], "SESSION_ROW_LESSON_MISMATCH")
        self.assertFalse(out["noteB0Lesson"]["ok"])
        self.assertEqual(out["noteB0Lesson"]["error"], "SESSION_ROW_LESSON_MISMATCH")
        self.assertFalse(out["noteBlankLesson"]["ok"])
        self.assertEqual(out["noteBlankLesson"]["error"], "SESSION_ROW_LESSON_MISMATCH")
        self.assertFalse(out["noteConflictLink"]["ok"])
        self.assertEqual(out["noteConflictLink"]["error"], "SESSION_ROW_CLASS_MISMATCH")
        self.assertFalse(out["noteConflictCodeStd"]["ok"])
        self.assertEqual(out["noteConflictCodeStd"]["error"], "SESSION_ROW_CLASS_MISMATCH")


def _make_fake_bcnb_cell():
    checkbox = MagicMock()
    checkbox.count = AsyncMock(return_value=1)
    checkbox.is_checked = AsyncMock(return_value=False)
    cell = MagicMock()
    cell.locator.return_value.first = checkbox
    return cell


def _make_fake_bcnb_row(
    *,
    class_code: str,
    lesson: str,
    date_str: str,
    date_iso: str,
    session_id: str,
    zalo_deadline: str = "15/11/2026",
    lms_deadline: str = "15/11/2026",
    nx_zalo_checked: bool = False,
    nx_lms_checked: bool = False,
) -> dict:
    return {
        "cells": [_make_fake_bcnb_cell() for _ in range(15)],
        "ma_lop": class_code,
        "buoi_so": lesson,
        "ngay_hoc": date_str,
        "ngay_hoc_iso": date_iso,
        "bcnb_session_id": session_id,
        "zalo_deadline": zalo_deadline,
        "lms_deadline": lms_deadline,
        "nx_zalo_checked": nx_zalo_checked,
        "nx_lms_checked": nx_lms_checked,
        "qc_issue_note": "",
        "instructor_note": "",
    }


class BcnbUpdateReportsStageAndSafetyTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.db_path = str(Path(self.tmpdir.name) / "bcnb_stage_safety.sqlite3")
        self.evidence_root = str(Path(self.tmpdir.name) / "screenshots")
        init_db(self.db_path)
        self.db_ctx = database_context(self.db_path)
        self.db_ctx.__enter__()
        self.job_repo = JobRepository()
        self.audit_repo = AuditRepository()
        self.evidence_repo = EvidenceRepository()

    async def asyncTearDown(self) -> None:
        self.db_ctx.__exit__(None, None, None)
        self.tmpdir.cleanup()

    async def test_update_bcnb_reports_tick_lms_3_stage_and_skips_unready(self) -> None:
        from services.zalo_bcnb_service import update_bcnb_reports

        now_dt = datetime(2026, 11, 14, 18, 0, tzinfo=BUSINESS_TIMEZONE)
        today = now_dt.replace(hour=0, minute=0, second=0, microsecond=0)
        page = MagicMock()
        audit_repo = AsyncMock()
        job_repo = AsyncMock()

        ready_res = {
            "group": "MindX - VT-PTA01 (08:00-10:00)",
            "status": "✅ Đã báo cáo",
            "evidence_state": "SUBMITTED_VERIFIED",
            "submitted_for_bcnb": True,
            "delay_days": 0,
            "lms_attendance": {"status": "VERIFIED", "unverified_count": 0, "attended_count": 5},
            "lms_comments": {"status": "COMPLETE", "submitted_count": 5},
            "lms_spck": {"status": "COMPLETE", "submitted_count": 5, "missing_comment_count": 0},
            "scan_target": {
                "week": 45,
                "year": 2026,
                "class_code": "VT-PTA01",
                "lesson": "12",
                "class_date": "14/11/2026",
                "class_date_iso": "2026-11-14",
                "bcnb_session_id": "sess-pta-12",
            },
            "evidence": {
                "date_context": {
                    "target_week": 45,
                    "target_year": 2026,
                    "target_class_code": "VT-PTA01",
                    "target_lesson": "12",
                    "target_class_date": "2026-11-14",
                },
                "classifier_result": {"matched_ui_sent_at": "14/11/2026"},
                "images": {"proof": {"path": "/api/evidence/1/a.png", "sha256": "ABC"}},
            },
        }
        unready_res = {
            "group": "MindX - VT-JS01 (10:00-12:00)",
            "status": "✅ Đã báo cáo",
            "evidence_state": "SUBMITTED_VERIFIED",
            "submitted_for_bcnb": True,
            "delay_days": 0,
            "lms_attendance": {"status": "VERIFIED", "unverified_count": 0, "attended_count": 4},
            "lms_comments": {"status": "MISSING", "submitted_count": 0},
            "lms_spck": {"status": "COMPLETE", "submitted_count": 4, "missing_comment_count": 0},
            "scan_target": {
                "week": 45,
                "year": 2026,
                "class_code": "VT-JS01",
                "lesson": "8",
                "class_date": "14/11/2026",
                "class_date_iso": "2026-11-14",
                "bcnb_session_id": "sess-js-8",
            },
            "evidence": {
                "date_context": {
                    "target_week": 45,
                    "target_year": 2026,
                    "target_class_code": "VT-JS01",
                    "target_lesson": "8",
                    "target_class_date": "2026-11-14",
                },
                "classifier_result": {"matched_ui_sent_at": "14/11/2026"},
                "images": {"proof": {"path": "/api/evidence/1/b.png", "sha256": "DEF"}},
            },
        }

        row_pta = _make_fake_bcnb_row(
            class_code="VT-PTA01",
            lesson="12",
            date_str="14/11/2026",
            date_iso="2026-11-14",
            session_id="sess-pta-12",
        )
        row_js = _make_fake_bcnb_row(
            class_code="VT-JS01",
            lesson="8",
            date_str="14/11/2026",
            date_iso="2026-11-14",
            session_id="sess-js-8",
        )
        read_rows = AsyncMock(return_value=[row_pta, row_js])
        tick_mock = AsyncMock(return_value="VERIFIED")
        note_mock = AsyncMock(return_value="NO_CHANGE")

        with (
            patch("services.zalo_bcnb_service._read_bcnb_schedule_rows", read_rows),
            patch("services.zalo_bcnb_service.resolve_report_columns", AsyncMock(return_value=(3, 4, 5))),
            patch("services.zalo_bcnb_service.resolve_lms_columns", AsyncMock(return_value=(0, 6))),
            patch("services.zalo_bcnb_service.execute_verified_checkbox_action", tick_mock),
            patch("services.zalo_bcnb_service.execute_verified_checker_note_action", note_mock),
            patch(
                "services.zalo_bcnb_service.fetch_and_evaluate_lms_quality",
                AsyncMock(return_value={"VT-PTA01": [{}], "VT-JS01": [{}]}),
            ),
            patch("services.zalo_bcnb_service.inspect_and_attach_quality_issues_async", AsyncMock()),
        ):
            summary = await update_bcnb_reports(
                page,
                job_id=77,
                execution_mode="production",
                scan_results=[ready_res, unready_res],
                today=today,
                now=now_dt,
                scan_plan={
                    "latest_week": {"week": 46, "year": 2026},
                    "required_week": {"week": 45, "year": 2026},
                    "selected_weeks": [{"week": 45, "year": 2026}, {"week": 46, "year": 2026}],
                },
                job_repo=job_repo,
                audit_repo=audit_repo,
                tick_lms=True,
            )

        self.assertEqual(summary["updated_count"], 2)
        self.assertEqual(summary["lms_updated_count"], 1)
        self.assertEqual(len(summary["lms_target_outcomes"]), 1)
        self.assertEqual(summary["lms_target_outcomes"][0]["class_code"], "VT-PTA01")
        self.assertEqual(summary["lms_target_outcomes"][0]["status"], "VERIFIED")
        self.assertTrue(ready_res.get("nx_zalo_checked"))
        self.assertTrue(ready_res.get("nx_lms_checked"))
        self.assertIs(unready_res.get("nx_lms_checked"), False)

        action_types = [call.kwargs["action_type"] for call in tick_mock.await_args_list]
        self.assertEqual(
            action_types,
            ["BCNB_REPORT_TICK", "BCNB_LMS_TICK", "BCNB_REPORT_TICK"],
        )
        lms_call_kwargs = tick_mock.await_args_list[1].kwargs
        self.assertEqual(lms_call_kwargs["column_kind"], "lms")
        self.assertEqual(lms_call_kwargs["session_id"], "sess-pta-12")
        self.assertEqual(lms_call_kwargs["class_date_iso"], "2026-11-14")
        self.assertFalse(lms_call_kwargs["require_evidence_registry"])

    async def test_update_bcnb_reports_excludes_missing_zalo_group_rows_from_bcnb_ticks_and_notes(
        self,
    ) -> None:
        from services.zalo_bcnb_service import update_bcnb_reports

        now_dt = datetime(2026, 11, 14, 15, 0, tzinfo=BUSINESS_TIMEZONE)
        today = now_dt.replace(hour=0, minute=0, second=0, microsecond=0)
        page = MagicMock()
        audit_repo = AsyncMock()
        job_repo = AsyncMock()

        ready_pta = {
            "group": "MindX - VT-PTA01 (08:00-10:00)",
            "status": "✅ Đã báo cáo",
            "evidence_state": "SUBMITTED_VERIFIED",
            "submitted_for_bcnb": True,
            "delay_days": 0,
            "missing_zalo_group": False,
            "lms_attendance": {"status": "VERIFIED", "unverified_count": 0, "attended_count": 4},
            "lms_comments": {"status": "COMPLETE", "submitted_count": 4},
            "lms_spck": {"status": "COMPLETE", "submitted_count": 4, "missing_comment_count": 0},
            "scan_target": {
                "week": 45,
                "year": 2026,
                "class_code": "VT-PTA01",
                "lesson": "12",
                "class_date": "14/11/2026",
                "class_date_iso": "2026-11-14",
                "bcnb_session_id": "sess-45-pta",
            },
            "evidence": {
                "date_context": {
                    "target_week": 45,
                    "target_year": 2026,
                    "target_class_code": "VT-PTA01",
                    "target_lesson": "12",
                    "target_class_date": "2026-11-14",
                },
                "classifier_result": {"matched_ui_sent_at": "14/11/2026"},
                "images": {"proof": {"path": "/api/evidence/78/pta.png", "sha256": "AAA"}},
            },
        }
        missing_group_res = {
            "group": "",
            "class_code": "VT-UNMATCHED-01",
            "status": "✅ Đã báo cáo",
            "evidence_state": "SUBMITTED_VERIFIED",
            "submitted_for_bcnb": True,
            "delay_days": 0,
            "missing_zalo_group": True,
            "zalo_content_issues": ["[Zalo] Thiếu ảnh buổi học"],
            "lms_attendance": {"status": "VERIFIED", "unverified_count": 0, "attended_count": 4},
            "lms_comments": {"status": "COMPLETE", "submitted_count": 4},
            "lms_spck": {"status": "NOT_APPLICABLE", "submitted_count": 0, "missing_comment_count": 0},
            "scan_target": {
                "week": 45,
                "year": 2026,
                "class_code": "VT-UNMATCHED-01",
                "lesson": "5",
                "class_date": "14/11/2026",
                "class_date_iso": "2026-11-14",
                "bcnb_session_id": "sess-45-unmatched",
                "missing_zalo_group": True,
            },
            "evidence": {
                "date_context": {
                    "target_week": 45,
                    "target_year": 2026,
                    "target_class_code": "VT-UNMATCHED-01",
                    "target_lesson": "5",
                    "target_class_date": "2026-11-14",
                },
                "classifier_result": {"matched_ui_sent_at": "14/11/2026"},
                "images": {"proof": {"path": "/api/evidence/78/unmatched.png", "sha256": "BBB"}},
            },
        }
        row_pta = _make_fake_bcnb_row(
            class_code="VT-PTA01",
            lesson="12",
            date_str="14/11/2026",
            date_iso="2026-11-14",
            session_id="sess-45-pta",
        )
        row_unmatched = _make_fake_bcnb_row(
            class_code="VT-UNMATCHED-01",
            lesson="5",
            date_str="14/11/2026",
            date_iso="2026-11-14",
            session_id="sess-45-unmatched",
        )
        tick_mock = AsyncMock(return_value="VERIFIED")
        note_mock = AsyncMock(return_value="VERIFIED")

        async def _read_w45_rows(*args, week=45, **kwargs):
            return [row_pta, row_unmatched] if int(week) == 45 else []

        with (
            patch("services.zalo_bcnb_service._read_bcnb_schedule_rows", AsyncMock(side_effect=_read_w45_rows)),
            patch("services.zalo_bcnb_service.resolve_report_columns", AsyncMock(return_value=(3, 4, 5))),
            patch("services.zalo_bcnb_service.resolve_lms_columns", AsyncMock(return_value=(0, 6))),
            patch("services.zalo_bcnb_service.execute_verified_checkbox_action", tick_mock),
            patch("services.zalo_bcnb_service.execute_verified_checker_note_action", note_mock),
            patch(
                "services.zalo_bcnb_service.fetch_and_evaluate_lms_quality",
                AsyncMock(return_value={"VT-PTA01": [{}], "VT-UNMATCHED-01": [{}]}),
            ),
            patch("services.zalo_bcnb_service.inspect_and_attach_quality_issues_async", AsyncMock()),
        ):
            summary = await update_bcnb_reports(
                page,
                job_id=78,
                execution_mode="production",
                scan_results=[ready_pta, missing_group_res],
                today=today,
                now=now_dt,
                scan_plan={
                    "latest_week": {"week": 46, "year": 2026},
                    "required_week": {"week": 45, "year": 2026},
                    "selected_weeks": [{"week": 45, "year": 2026}, {"week": 46, "year": 2026}],
                },
                job_repo=job_repo,
                audit_repo=audit_repo,
                tick_lms=True,
            )

        self.assertEqual(summary["updated_count"], 1)
        self.assertEqual(summary["lms_updated_count"], 1)
        ticked_classes = [(c.kwargs["class_code"], c.kwargs["action_type"]) for c in tick_mock.await_args_list]
        self.assertEqual(
            ticked_classes,
            [("VT-PTA01", "BCNB_REPORT_TICK"), ("VT-PTA01", "BCNB_LMS_TICK")],
        )
        self.assertTrue(all(cls != "VT-UNMATCHED-01" for cls, _ in ticked_classes))
        noted_classes = [c.kwargs.get("class_code") for c in note_mock.await_args_list]
        self.assertNotIn("VT-UNMATCHED-01", noted_classes)

        # Stage C notes_only mode also enforces _is_missing_zalo_group_result guard
        note_mock.reset_mock()
        with (
            patch("services.zalo_bcnb_service._read_bcnb_schedule_rows", AsyncMock(side_effect=_read_w45_rows)),
            patch("services.zalo_bcnb_service.execute_verified_checker_note_action", note_mock),
            patch(
                "services.zalo_bcnb_service.fetch_and_evaluate_lms_quality",
                AsyncMock(return_value={"VT-UNMATCHED-01": [{}]}),
            ),
            patch("services.zalo_bcnb_service.inspect_and_attach_quality_issues_async", AsyncMock()),
        ):
            await update_bcnb_reports(
                page,
                job_id=78,
                execution_mode="production",
                scan_results=[missing_group_res],
                today=today,
                now=now_dt,
                scan_plan={
                    "latest_week": {"week": 46, "year": 2026},
                    "required_week": {"week": 45, "year": 2026},
                    "selected_weeks": [{"week": 45, "year": 2026}, {"week": 46, "year": 2026}],
                },
                job_repo=job_repo,
                audit_repo=audit_repo,
                tick_lms=False,
                notes_only=True,
            )
        note_mock.assert_not_awaited()

    async def test_update_bcnb_reports_rejects_stage_b_lms_tick_when_reload_loses_session_id(
        self,
    ) -> None:
        from services.zalo_bcnb_service import update_bcnb_reports

        now_dt = datetime(2026, 11, 14, 15, 0, tzinfo=BUSINESS_TIMEZONE)
        today = now_dt.replace(hour=0, minute=0, second=0, microsecond=0)
        page = MagicMock()
        audit_repo = AsyncMock()
        job_repo = AsyncMock()

        ready_res = {
            "group": "MindX - VT-PTA01 (08:00-10:00)",
            "status": "✅ Đã báo cáo",
            "evidence_state": "SUBMITTED_VERIFIED",
            "submitted_for_bcnb": True,
            "delay_days": 0,
            "lms_attendance": {"status": "VERIFIED", "unverified_count": 0, "attended_count": 5},
            "lms_comments": {"status": "COMPLETE", "submitted_count": 5},
            "lms_spck": {"status": "COMPLETE", "submitted_count": 5, "missing_comment_count": 0},
            "scan_target": {
                "week": 45,
                "year": 2026,
                "class_code": "VT-PTA01",
                "lesson": "12",
                "class_date": "14/11/2026",
                "class_date_iso": "2026-11-14",
                "bcnb_session_id": "sess-A",
            },
            "evidence": {
                "date_context": {
                    "target_week": 45,
                    "target_year": 2026,
                    "target_class_code": "VT-PTA01",
                    "target_lesson": "12",
                    "target_class_date": "2026-11-14",
                },
                "classifier_result": {"matched_ui_sent_at": "14/11/2026"},
                "images": {"proof": {"path": "/api/evidence/1/a.png", "sha256": "ABC"}},
            },
        }
        initial_row = _make_fake_bcnb_row(
            class_code="VT-PTA01",
            lesson="12",
            date_str="14/11/2026",
            date_iso="2026-11-14",
            session_id="sess-A",
        )
        reloaded_missing_sid = _make_fake_bcnb_row(
            class_code="VT-PTA01",
            lesson="12",
            date_str="14/11/2026",
            date_iso="2026-11-14",
            session_id="",
        )
        w45_reads = 0

        async def _read_side_effect(*args, week=45, **kwargs):
            nonlocal w45_reads
            if int(week) != 45:
                return []
            w45_reads += 1
            return [initial_row] if w45_reads == 1 else [reloaded_missing_sid]

        read_rows = AsyncMock(side_effect=_read_side_effect)
        tick_mock = AsyncMock(return_value="VERIFIED")

        with (
            patch("services.zalo_bcnb_service._read_bcnb_schedule_rows", read_rows),
            patch("services.zalo_bcnb_service.resolve_report_columns", AsyncMock(return_value=(3, 4, 5))),
            patch("services.zalo_bcnb_service.resolve_lms_columns", AsyncMock(return_value=(0, 6))),
            patch("services.zalo_bcnb_service.execute_verified_checkbox_action", tick_mock),
            patch("services.zalo_bcnb_service.execute_verified_checker_note_action", AsyncMock(return_value="NO_CHANGE")),
            patch("services.zalo_bcnb_service.fetch_and_evaluate_lms_quality", AsyncMock(return_value={"VT-PTA01": [{}]})),
            patch("services.zalo_bcnb_service.inspect_and_attach_quality_issues_async", AsyncMock()),
        ):
            summary = await update_bcnb_reports(
                page,
                job_id=88,
                execution_mode="production",
                scan_results=[ready_res],
                today=today,
                now=now_dt,
                scan_plan={
                    "latest_week": {"week": 46, "year": 2026},
                    "required_week": {"week": 45, "year": 2026},
                    "selected_weeks": [{"week": 45, "year": 2026}, {"week": 46, "year": 2026}],
                },
                job_repo=job_repo,
                audit_repo=audit_repo,
                tick_lms=True,
            )

        self.assertEqual([c.kwargs["action_type"] for c in tick_mock.await_args_list], ["BCNB_REPORT_TICK"])
        self.assertEqual(summary["lms_updated_count"], 0)
        self.assertEqual(len(summary["lms_failed_targets"]), 1)

    async def test_update_bcnb_reports_sanitizes_raw_exceptions(self) -> None:
        from services.zalo_bcnb_service import update_bcnb_reports

        now_dt = datetime(2026, 11, 14, 15, 0, tzinfo=BUSINESS_TIMEZONE)
        today = now_dt.replace(hour=0, minute=0, second=0, microsecond=0)
        page = MagicMock()
        audit_repo = AsyncMock()
        job_repo = AsyncMock()

        ready_res = {
            "group": "MindX - VT-PTA01 (08:00-10:00)",
            "status": "✅ Đã báo cáo",
            "evidence_state": "SUBMITTED_VERIFIED",
            "submitted_for_bcnb": True,
            "delay_days": 0,
            "lms_attendance": {"status": "VERIFIED", "unverified_count": 0, "attended_count": 5},
            "lms_comments": {"status": "COMPLETE", "submitted_count": 5},
            "lms_spck": {"status": "COMPLETE", "submitted_count": 5, "missing_comment_count": 0},
            "scan_target": {
                "week": 45,
                "year": 2026,
                "class_code": "VT-PTA01",
                "lesson": "12",
                "class_date": "14/11/2026",
                "class_date_iso": "2026-11-14",
                "bcnb_session_id": "sess-pta-12",
            },
            "evidence": {
                "date_context": {
                    "target_week": 45,
                    "target_year": 2026,
                    "target_class_code": "VT-PTA01",
                    "target_lesson": "12",
                    "target_class_date": "2026-11-14",
                },
                "classifier_result": {"matched_ui_sent_at": "14/11/2026"},
                "images": {"proof": {"path": "/api/evidence/1/a.png", "sha256": "ABC"}},
            },
        }
        row_pta = _make_fake_bcnb_row(
            class_code="VT-PTA01",
            lesson="12",
            date_str="14/11/2026",
            date_iso="2026-11-14",
            session_id="sess-pta-12",
        )
        read_rows = AsyncMock(return_value=[row_pta])
        tick_mock = AsyncMock(side_effect=["VERIFIED", RuntimeError("SECRET_INTERNAL_RAW_ERR")])

        bcnb_logs: list[str] = []

        def _capture_bcnb_log(msg: str, *args, **kwargs):
            bcnb_logs.append(str(msg))

        with (
            patch("services.zalo_bcnb_service._read_bcnb_schedule_rows", read_rows),
            patch("services.zalo_bcnb_service.resolve_report_columns", AsyncMock(return_value=(3, 4, 5))),
            patch("services.zalo_bcnb_service.resolve_lms_columns", AsyncMock(return_value=(0, 6))),
            patch("services.zalo_bcnb_service.execute_verified_checkbox_action", tick_mock),
            patch("services.zalo_bcnb_service.execute_verified_checker_note_action", AsyncMock(return_value="NO_CHANGE")),
            patch("services.zalo_bcnb_service.fetch_and_evaluate_lms_quality", AsyncMock(return_value={"VT-PTA01": [{}]})),
            patch("services.zalo_bcnb_service.inspect_and_attach_quality_issues_async", AsyncMock()),
            patch("services.zalo_bcnb_service.log_message", side_effect=_capture_bcnb_log),
        ):
            summary = await update_bcnb_reports(
                page,
                job_id=89,
                execution_mode="production",
                scan_results=[ready_res],
                today=today,
                now=now_dt,
                scan_plan={
                    "latest_week": {"week": 46, "year": 2026},
                    "required_week": {"week": 45, "year": 2026},
                    "selected_weeks": [{"week": 45, "year": 2026}, {"week": 46, "year": 2026}],
                },
                job_repo=job_repo,
                audit_repo=audit_repo,
                tick_lms=True,
            )

        self.assertNotIn("SECRET_INTERNAL_RAW_ERR", json.dumps(summary, ensure_ascii=False))
        self.assertNotIn("SECRET_INTERNAL_RAW_ERR", "\n".join(bcnb_logs))
        self.assertEqual(summary["lms_failed_targets"][0]["error_code"], "BCNB_LMS_TICK_FAILED")

    async def test_update_bcnb_reports_lesson_14_exempt_row_ticks_report_and_lms(self) -> None:
        from services.zalo_bcnb_service import update_bcnb_reports

        now_dt = datetime(2026, 11, 14, 15, 0, tzinfo=BUSINESS_TIMEZONE)
        today = now_dt.replace(hour=0, minute=0, second=0, microsecond=0)
        page = MagicMock()
        audit_repo = AsyncMock()
        job_repo = AsyncMock()

        row_b14 = _make_fake_bcnb_row(
            class_code="VT-B14",
            lesson="14",
            date_str="14/11/2026",
            date_iso="2026-11-14",
            session_id="sess-45-b14",
        )
        row_b14["week"] = 45
        row_b14["year"] = 2026
        tick_mock = AsyncMock(return_value="VERIFIED")

        async def _attach_ready_lms(items, **_kwargs):
            for it in items:
                it["lms_attendance"] = {"status": "VERIFIED", "unverified_count": 0, "attended_count": 4}
                it["lms_comments"] = {"status": "COMPLETE", "submitted_count": 4}
                it["lms_spck"] = {"status": "COMPLETE", "submitted_count": 4, "missing_comment_count": 0}

        async def _read_w45_only(*args, week=45, **kwargs):
            return [row_b14] if int(week) == 45 else []

        scan_results: list[dict] = []
        with (
            patch("services.zalo_bcnb_service._read_bcnb_schedule_rows", AsyncMock(side_effect=_read_w45_only)),
            patch("services.zalo_bcnb_service.resolve_report_columns", AsyncMock(return_value=(3, 4, 5))),
            patch("services.zalo_bcnb_service.resolve_lms_columns", AsyncMock(return_value=(0, 6))),
            patch("services.zalo_bcnb_service.execute_verified_checkbox_action", tick_mock),
            patch("services.zalo_bcnb_service.execute_verified_checker_note_action", AsyncMock(return_value="NO_CHANGE")),
            patch("services.zalo_bcnb_service.fetch_and_evaluate_lms_quality", AsyncMock(return_value={"VT-B14": [{}]})),
            patch(
                "services.zalo_bcnb_service.inspect_and_attach_quality_issues_async",
                AsyncMock(side_effect=_attach_ready_lms),
            ),
        ):
            summary = await update_bcnb_reports(
                page,
                job_id=91,
                execution_mode="production",
                scan_results=scan_results,
                today=today,
                now=now_dt,
                scan_plan={
                    "latest_week": {"week": 46, "year": 2026},
                    "required_week": {"week": 45, "year": 2026},
                    "selected_weeks": [{"week": 45, "year": 2026}, {"week": 46, "year": 2026}],
                    "exempt_targets": [
                        {
                            "group_name": "MindX - VT-B14 (08:00-10:00)",
                            "person": "GV B14",
                            "class_code": "VT-B14",
                            "lesson": "14",
                            "class_date": "14/11/2026",
                            "class_date_iso": "2026-11-14",
                            "week": 45,
                            "year": 2026,
                            "khoi": "Coding",
                            "bcnb_session_id": "sess-45-b14",
                            "missing_zalo_group": False,
                        }
                    ],
                },
                job_repo=job_repo,
                audit_repo=audit_repo,
                tick_lms=True,
            )

        self.assertEqual(summary["updated_count"], 1)
        self.assertEqual(summary["lms_updated_count"], 1)
        self.assertEqual(len(scan_results), 1)
        self.assertEqual(scan_results[0]["evidence_state"], "LESSON_14_EXEMPTION")
        self.assertTrue(scan_results[0].get("nx_zalo_checked"))
        self.assertTrue(scan_results[0].get("nx_lms_checked"))
        ticked = [(c.kwargs["class_code"], c.kwargs["action_type"]) for c in tick_mock.await_args_list]
        self.assertEqual(
            ticked,
            [("VT-B14", "BCNB_REPORT_TICK"), ("VT-B14", "BCNB_LMS_TICK")],
        )

    async def test_update_bcnb_reports_selected_target_keys_matches_zero_padded_lesson_08(
        self,
    ) -> None:
        from services.zalo_bcnb_service import update_bcnb_reports

        now_dt = datetime(2026, 11, 14, 15, 0, tzinfo=BUSINESS_TIMEZONE)
        today = now_dt.replace(hour=0, minute=0, second=0, microsecond=0)
        page = MagicMock()
        audit_repo = AsyncMock()
        job_repo = AsyncMock()

        target_js08 = {
            "group_name": "MindX - VT-JS01 (08:00-10:00)",
            "person": "GV JS01",
            "class_code": "VT-JS01",
            "lesson": "08",
            "class_date": "14/11/2026",
            "class_date_iso": "2026-11-14",
            "week": 46,
            "year": 2026,
            "khoi": "Coding",
            "bcnb_session_id": "sess-46-js08",
        }
        target_other = {
            "group_name": "MindX - VT-OTHER01 (08:00-10:00)",
            "person": "GV Other",
            "class_code": "VT-OTHER01",
            "lesson": "09",
            "class_date": "14/11/2026",
            "class_date_iso": "2026-11-14",
            "week": 46,
            "year": 2026,
            "khoi": "Coding",
            "bcnb_session_id": "sess-46-other",
        }
        res_js08 = {
            "group": target_js08["group_name"],
            "person": target_js08["person"],
            "status": "✅ Đã báo cáo",
            "evidence_state": "SUBMITTED_VERIFIED",
            "submitted_for_bcnb": True,
            "delay_days": 0,
            "lms_attendance": {"status": "VERIFIED", "unverified_count": 0, "attended_count": 5},
            "lms_comments": {"status": "COMPLETE", "submitted_count": 5},
            "scan_target": dict(target_js08),
            "evidence": {
                "images": {"proof": {"path": "/api/evidence/92/js08.png", "sha256": "CCC"}},
                "date_context": {
                    "target_week": 46,
                    "target_year": 2026,
                    "target_class_code": "VT-JS01",
                    "target_lesson": "08",
                    "target_class_date": "2026-11-14",
                },
                "classifier_result": {"matched_ui_sent_at": "14/11/2026"},
            },
        }
        res_other = {
            "group": target_other["group_name"],
            "person": target_other["person"],
            "status": "✅ Đã báo cáo",
            "evidence_state": "SUBMITTED_VERIFIED",
            "submitted_for_bcnb": True,
            "delay_days": 0,
            "lms_attendance": {"status": "VERIFIED", "unverified_count": 0, "attended_count": 5},
            "lms_comments": {"status": "COMPLETE", "submitted_count": 5},
            "scan_target": dict(target_other),
            "evidence": {
                "images": {"proof": {"path": "/api/evidence/92/other.png", "sha256": "DDD"}},
                "date_context": {
                    "target_week": 46,
                    "target_year": 2026,
                    "target_class_code": "VT-OTHER01",
                    "target_lesson": "09",
                    "target_class_date": "2026-11-14",
                },
                "classifier_result": {"matched_ui_sent_at": "14/11/2026"},
            },
        }
        row_js08 = _make_fake_bcnb_row(
            class_code="VT-JS01",
            lesson="08",
            date_str="14/11/2026",
            date_iso="2026-11-14",
            session_id="sess-46-js08",
        )
        row_other = _make_fake_bcnb_row(
            class_code="VT-OTHER01",
            lesson="09",
            date_str="14/11/2026",
            date_iso="2026-11-14",
            session_id="sess-46-other",
        )
        tick_mock = AsyncMock(return_value="VERIFIED")

        async def _read_w46_only(*args, week=46, **kwargs):
            return [row_js08, row_other] if int(week) == 46 else []

        with (
            patch("services.zalo_bcnb_service._read_bcnb_schedule_rows", AsyncMock(side_effect=_read_w46_only)),
            patch("services.zalo_bcnb_service.resolve_report_columns", AsyncMock(return_value=(3, 4, 5))),
            patch("services.zalo_bcnb_service.resolve_lms_columns", AsyncMock(return_value=(0, 6))),
            patch("services.zalo_bcnb_service.execute_verified_checkbox_action", tick_mock),
            patch("services.zalo_bcnb_service.execute_verified_checker_note_action", AsyncMock(return_value="NO_CHANGE")),
            patch("services.zalo_bcnb_service.fetch_and_evaluate_lms_quality", AsyncMock(return_value={"VT-JS01": [{}]})),
            patch("services.zalo_bcnb_service.inspect_and_attach_quality_issues_async", AsyncMock()),
        ):
            summary = await update_bcnb_reports(
                page,
                job_id=92,
                execution_mode="production",
                scan_results=[res_js08, res_other],
                today=today,
                now=now_dt,
                scan_plan={
                    "latest_week": {"week": 46, "year": 2026},
                    "required_week": {"week": 45, "year": 2026},
                    "selected_weeks": [{"week": 45, "year": 2026}, {"week": 46, "year": 2026}],
                    "targets": [target_js08, target_other],
                    "selected_target_keys": ["2026-W46|VT-JS01|8|2026-11-14"],
                },
                job_repo=job_repo,
                audit_repo=audit_repo,
                tick_lms=True,
            )

        self.assertEqual(summary["updated_count"], 1)
        self.assertEqual(summary["lms_updated_count"], 1)
        ticked = [(c.kwargs["class_code"], c.kwargs["action_type"]) for c in tick_mock.await_args_list]
        self.assertEqual(
            ticked,
            [("VT-JS01", "BCNB_REPORT_TICK"), ("VT-JS01", "BCNB_LMS_TICK")],
        )

    async def test_stage_a_report_tick_rejects_session_id_or_date_mismatch_on_reload(
        self,
    ) -> None:
        from services.zalo_bcnb_service import update_bcnb_reports

        now_dt = datetime(2026, 11, 14, 15, 0, tzinfo=BUSINESS_TIMEZONE)
        today = now_dt.replace(hour=0, minute=0, second=0, microsecond=0)
        job_id = await self.job_repo.create_job(
            "ZALO_SCAN",
            {"execution_mode": "production"},
            mutates_external=True,
        )
        shot_bytes = b"\x89PNG\r\n\x1a\nstagea_proof"
        shot_sha = hashlib.sha256(shot_bytes).hexdigest().upper()
        shot_file = Path(self.evidence_root) / f"job-{job_id}" / "stagea.png"
        shot_file.parent.mkdir(parents=True, exist_ok=True)
        shot_file.write_bytes(shot_bytes)
        public_path = f"/api/evidence/{job_id}/stagea.png"
        await self.evidence_repo.register_artifact(
            job_id=job_id,
            public_path=public_path,
            stored_path=str(shot_file),
            capture_type="proof",
            expected_sha256=shot_sha,
        )

        ready_res = {
            "group": "MindX - VT-PTA01 (08:00-10:00)",
            "status": "✅ Đã báo cáo",
            "evidence_state": "SUBMITTED_VERIFIED",
            "submitted_for_bcnb": True,
            "delay_days": 0,
            "scan_target": {
                "week": 45,
                "year": 2026,
                "class_code": "VT-PTA01",
                "lesson": "12",
                "class_date": "14/11/2026",
                "class_date_iso": "2026-11-14",
                "bcnb_session_id": "sess-A",
            },
            "evidence": {
                "date_context": {
                    "target_week": 45,
                    "target_year": 2026,
                    "target_class_code": "VT-PTA01",
                    "target_lesson": "12",
                    "target_class_date": "2026-11-14",
                },
                "classifier_result": {"matched_ui_sent_at": "14/11/2026"},
                "images": {"proof": {"path": public_path, "sha256": shot_sha}},
            },
        }
        initial_row = _make_fake_bcnb_row(
            class_code="VT-PTA01",
            lesson="12",
            date_str="14/11/2026",
            date_iso="2026-11-14",
            session_id="sess-A",
        )

        class _FakeCell:
            def __init__(self, text: str = "", checkbox=None) -> None:
                self._text = text
                self._checkbox = checkbox

            async def inner_text(self) -> str:
                return self._text

            def locator(self, selector: str):
                cb = self._checkbox

                class _BoxLoc:
                    @property
                    def first(self):
                        return cb

                return _BoxLoc()

        class _FakeReloadCheckbox:
            async def count(self) -> int:
                return 1

            async def is_checked(self) -> bool:
                return True

        class _FakeRow:
            def __init__(self, cells: list[_FakeCell], sid: str, is_header: bool = False) -> None:
                self._cells = cells
                self._sid = sid
                self._is_header = is_header

            async def get_attribute(self, name: str) -> str:
                return self._sid if name == "data-session-id" else ""

            def locator(self, selector: str):
                row_ref = self

                class _CellLoc:
                    async def all(self):
                        if row_ref._is_header:
                            return row_ref._cells if selector == "th, td" else []
                        return [] if selector == "th, td" else row_ref._cells

                return _CellLoc()

        class _EmptyLoc:
            @property
            def first(self):
                return self

            async def count(self) -> int:
                return 0

            async def all(self):
                return []

        class _FakeReloadPage:
            async def reload(self, **kwargs) -> None:
                return None

            def locator(self, selector: str):
                if selector != "table tr":
                    return _EmptyLoc()
                header = _FakeRow(
                    [_FakeCell(h) for h in ("Mã lớp", "Buổi", "Ngày học", "NX Zalo", "NX LMS")],
                    sid="",
                    is_header=True,
                )
                # Same class_code & lesson, same date, checked=True, BUT wrong session_id after reload!
                reloaded_wrong_sid = _FakeRow(
                    [
                        _FakeCell("VT-PTA01"),
                        _FakeCell("12"),
                        _FakeCell("14/11/2026"),
                        _FakeCell("", checkbox=_FakeReloadCheckbox()),
                        _FakeCell(""),
                    ],
                    sid="sess-OTHER",
                )

                class _TableLoc:
                    @property
                    def first(self):
                        return header

                    async def all(self):
                        return [header, reloaded_wrong_sid]

                return _TableLoc()

        fake_page = _FakeReloadPage()
        with (
            patch("services.zalo_bcnb_service._read_bcnb_schedule_rows", AsyncMock(return_value=[initial_row])),
            patch("services.zalo_bcnb_service.resolve_report_columns", AsyncMock(return_value=(0, 1, 3))),
            patch("services.zalo_bcnb_service.execute_verified_checker_note_action", AsyncMock(return_value="NO_CHANGE")),
            patch("services.zalo_bcnb_service.fetch_and_evaluate_lms_quality", AsyncMock(return_value={"VT-PTA01": [{}]})),
            patch("services.zalo_bcnb_service.inspect_and_attach_quality_issues_async", AsyncMock()),
            patch("services.bcnb_safety.select_week_checked", AsyncMock(return_value=(45, 2026))),
            patch("services.bcnb_safety.resolve_report_columns", AsyncMock(return_value=(0, 1, 3))),
            patch("services.bcnb_actions.asyncio.sleep", AsyncMock()),
        ):
            summary = await update_bcnb_reports(
                fake_page,
                job_id=job_id,
                execution_mode="production",
                scan_results=[ready_res],
                today=today,
                now=now_dt,
                scan_plan={
                    "latest_week": {"week": 46, "year": 2026},
                    "required_week": {"week": 45, "year": 2026},
                    "selected_weeks": [{"week": 45, "year": 2026}, {"week": 46, "year": 2026}],
                },
                job_repo=self.job_repo,
                audit_repo=self.audit_repo,
                tick_lms=False,
            )

        self.assertEqual(summary["updated_count"], 0)
        self.assertEqual(len(summary["failed_targets"]), 1)
        self.assertEqual(summary["failed_targets"][0]["error_code"], "BCNB_REPORT_OUTCOME_UNKNOWN")
        self.assertIsNot(ready_res.get("nx_zalo_checked"), True)
        audits = await self.audit_repo.list_for_job(job_id)
        self.assertEqual(audits[0]["outcome"], "UNKNOWN")

    async def test_real_bcnb_actions_redact_exception_pii_from_logs_and_audit(self) -> None:
        from services.zalo_bcnb_service import update_bcnb_reports

        now_dt = datetime(2026, 11, 14, 15, 0, tzinfo=BUSINESS_TIMEZONE)
        today = now_dt.replace(hour=0, minute=0, second=0, microsecond=0)
        job_id = await self.job_repo.create_job(
            "ZALO_SCAN",
            {"execution_mode": "production"},
            mutates_external=True,
        )
        shot_bytes = b"\x89PNG\r\n\x1a\npii_proof"
        shot_sha = hashlib.sha256(shot_bytes).hexdigest().upper()
        shot_file = Path(self.evidence_root) / f"job-{job_id}" / "pii.png"
        shot_file.parent.mkdir(parents=True, exist_ok=True)
        shot_file.write_bytes(shot_bytes)
        public_path = f"/api/evidence/{job_id}/pii.png"
        await self.evidence_repo.register_artifact(
            job_id=job_id,
            public_path=public_path,
            stored_path=str(shot_file),
            capture_type="proof",
            expected_sha256=shot_sha,
        )

        ready_res = {
            "group": "MindX - VT-PTA01 (08:00-10:00)",
            "status": "✅ Đã báo cáo",
            "evidence_state": "SUBMITTED_VERIFIED",
            "submitted_for_bcnb": True,
            "delay_days": 0,
            "lms_attendance": {"status": "VERIFIED", "unverified_count": 0, "attended_count": 5},
            "lms_comments": {"status": "COMPLETE", "submitted_count": 5},
            "lms_spck": {"status": "COMPLETE", "submitted_count": 5, "missing_comment_count": 0},
            "zalo_content_issues": ["[Zalo] Thiếu ảnh buổi học"],
            "scan_target": {
                "week": 45,
                "year": 2026,
                "class_code": "VT-PTA01",
                "lesson": "12",
                "class_date": "14/11/2026",
                "class_date_iso": "2026-11-14",
                "bcnb_session_id": "sess-pii-12",
            },
            "evidence": {
                "date_context": {
                    "target_week": 45,
                    "target_year": 2026,
                    "target_class_code": "VT-PTA01",
                    "target_lesson": "12",
                    "target_class_date": "2026-11-14",
                },
                "classifier_result": {"matched_ui_sent_at": "14/11/2026"},
                "images": {"proof": {"path": public_path, "sha256": shot_sha}},
            },
        }
        failing_row = _make_fake_bcnb_row(
            class_code="VT-PTA01",
            lesson="12",
            date_str="14/11/2026",
            date_iso="2026-11-14",
            session_id="sess-pii-12",
        )
        # Stage A NX Zalo checkbox click fails with PII exception text before write completes
        failing_row["cells"][3].locator('input[type="checkbox"]').first.check = AsyncMock(
            side_effect=RuntimeError("PII teacher.zalo@mindx.example phone=0912345678")
        )
        # Stage B NX LMS checkbox fails with PII exception text too
        failing_row["cells"][5].locator('input[type="checkbox"]').first.check = AsyncMock(
            side_effect=RuntimeError("PII teacher.lms@mindx.example phone=0987654321")
        )

        # Also test notes_only=True so real execute_verified_checker_note_action runs and fails with PII
        note_row = _make_fake_bcnb_row(
            class_code="VT-PTA01",
            lesson="12",
            date_str="14/11/2026",
            date_iso="2026-11-14",
            session_id="sess-pii-12",
        )
        note_page = MagicMock()
        note_page.locator = MagicMock(return_value=MagicMock())

        captured_logs: list[str] = []

        def _capture_any_log(msg: str, *args, **kwargs) -> None:
            captured_logs.append(str(msg))

        dummy_page = MagicMock()
        with (
            patch("services.zalo_bcnb_service._read_bcnb_schedule_rows", AsyncMock(return_value=[failing_row])),
            patch("services.zalo_bcnb_service.resolve_report_columns", AsyncMock(return_value=(0, 1, 3))),
            patch("services.zalo_bcnb_service.resolve_lms_columns", AsyncMock(return_value=(0, 5))),
            patch(
                "services.bcnb_actions.verify_checkbox_persisted",
                AsyncMock(side_effect=RuntimeError("PII verify.secret@mindx.example 0900001111")),
            ),
            patch("services.zalo_bcnb_service.fetch_and_evaluate_lms_quality", AsyncMock(return_value={"VT-PTA01": [{}]})),
            patch("services.zalo_bcnb_service.inspect_and_attach_quality_issues_async", AsyncMock()),
            patch("services.bcnb_actions.asyncio.sleep", AsyncMock()),
            patch("services.bcnb_actions.log_message", side_effect=_capture_any_log),
            patch("services.zalo_bcnb_service.log_message", side_effect=_capture_any_log),
        ):
            summary_ticks = await update_bcnb_reports(
                dummy_page,
                job_id=job_id,
                execution_mode="production",
                scan_results=[ready_res],
                today=today,
                now=now_dt,
                scan_plan={
                    "latest_week": {"week": 46, "year": 2026},
                    "required_week": {"week": 45, "year": 2026},
                    "selected_weeks": [{"week": 45, "year": 2026}, {"week": 46, "year": 2026}],
                },
                job_repo=self.job_repo,
                audit_repo=self.audit_repo,
                tick_lms=True,
            )

        with (
            patch("services.zalo_bcnb_service._read_bcnb_schedule_rows", AsyncMock(return_value=[note_row])),
            patch("services.bcnb_actions.read_checker_note_by_session", AsyncMock(return_value=(True, ""))),
            patch(
                "services.bcnb_actions._post_checker_note_update",
                AsyncMock(side_effect=RuntimeError("PII teacher.note@mindx.example phone=0977778888")),
            ),
            patch(
                "services.bcnb_actions.verify_checker_note_persisted",
                AsyncMock(side_effect=RuntimeError("PII note.verify@mindx.example 0966665555")),
            ),
            patch("services.zalo_bcnb_service.fetch_and_evaluate_lms_quality", AsyncMock(return_value={"VT-PTA01": [{}]})),
            patch("services.zalo_bcnb_service.inspect_and_attach_quality_issues_async", AsyncMock()),
            patch("services.bcnb_actions.asyncio.sleep", AsyncMock()),
            patch("services.bcnb_actions.log_message", side_effect=_capture_any_log),
            patch("services.zalo_bcnb_service.log_message", side_effect=_capture_any_log),
        ):
            summary_notes = await update_bcnb_reports(
                note_page,
                job_id=job_id,
                execution_mode="production",
                scan_results=[ready_res],
                today=today,
                now=now_dt,
                scan_plan={
                    "latest_week": {"week": 46, "year": 2026},
                    "required_week": {"week": 45, "year": 2026},
                    "selected_weeks": [{"week": 45, "year": 2026}, {"week": 46, "year": 2026}],
                },
                job_repo=self.job_repo,
                audit_repo=self.audit_repo,
                tick_lms=False,
                notes_only=True,
            )

        audits = await self.audit_repo.list_for_job(job_id)
        joined_all = "\n".join(
            [
                "\n".join(captured_logs),
                json.dumps(summary_ticks, ensure_ascii=False),
                json.dumps(summary_notes, ensure_ascii=False),
                json.dumps(audits, ensure_ascii=False),
            ]
        )
        for pii in (
            "teacher.zalo@mindx.example",
            "0912345678",
            "teacher.lms@mindx.example",
            "0987654321",
            "verify.secret@mindx.example",
            "0900001111",
            "teacher.note@mindx.example",
            "0977778888",
            "note.verify@mindx.example",
            "0966665555",
        ):
            self.assertNotIn(pii, joined_all)
        self.assertGreaterEqual(len(audits), 3)


if __name__ == "__main__":
    unittest.main()
