from __future__ import annotations

import ast
import os
from pathlib import Path
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from repositories.job_repository import JobCancelledError
from services.external_gateways import QualityIsolationViolation
from services.teacher_ops_service import (
    TEACHER_OPS_RESULT_KIND,
    _build_lms_teacher_index,
    build_group_zalo_reminder_text,
    build_teacher_ops_report,
    build_teacher_zalo_reminder_text,
    compute_teacher_ops_delta,
    evaluate_teaching_score_sync,
    evaluate_teaching_spck_project,
    is_lego_robotics_class,
    is_robotics_class,
    is_spck_exempt_class,
    is_ta_role_name,
    parse_teaching_bcnb_rows,
    parse_teaching_index_cards,
    resolve_main_teacher_for_class,
    run_teacher_ops_sync,
)


def _sample_lms_teachers() -> list[dict]:
    return [
        {
            "id": "t-1",
            "fullName": "Nguyen Van Alpha",
            "username": "alpha.gv",
            "email": "alpha.gv@mindx.net.vn",
            "phoneNumber": "0900000001",
            "isActive": True,
        },
        {
            "id": "t-2",
            "fullName": "Tran Thi Beta",
            "username": "beta.gv",
            "email": "beta.gv@gmail.com",
            "phoneNumber": "0900000002",
            "isActive": True,
        },
        {
            "id": "t-ta",
            "fullName": "Le Tro Giang",
            "username": "ta.gv",
            "email": "ta.gv@mindx.net.vn",
            "phoneNumber": "0900000003",
            "isActive": True,
        },
        {
            "id": "t-sub",
            "fullName": "Pham Day Thay",
            "username": "sub.gv",
            "email": "sub.gv@mindx.com.vn",
            "phoneNumber": "0900000004",
            "isActive": True,
        },
    ]


class TeacherOpsPureHelpersTests(unittest.TestCase):
    def test_classification_helpers(self) -> None:
        self.assertTrue(is_robotics_class("VT-ROB-ARMB01"))
        self.assertFalse(is_robotics_class("VT-C-JSA01"))
        self.assertTrue(is_spck_exempt_class("VT-C-CSB01"))
        self.assertTrue(is_spck_exempt_class("VT-C-PTB02"))
        self.assertFalse(is_spck_exempt_class("VT-C-JSA01"))
        self.assertTrue(is_lego_robotics_class("KIND-ROB-PREA01"))
        self.assertTrue(is_ta_role_name("TA"))
        self.assertTrue(is_ta_role_name("Trợ giảng"))
        self.assertFalse(is_ta_role_name("Lecturer"))

    def test_parse_teaching_index_cards_extracts_instructor_and_special_events(self) -> None:
        cards = [
            {
                "classCode": "VT-C-JSA01",
                "block": "Coding",
                "instructor": "Alpha.GV",
                "ta": "ta.gv",
                "sessionNumber": "Buổi 12",
                "specialEvent": "Thuyết trình",
            },
            {
                "classCode": "",
                "text": "Lớp VT-ROB-ARMB02 Buổi 14",
                "block": "Robotics",
                "instructor": "beta.gv",
                "sessionNumber": "14",
                "specialEvent": "Bảo vệ SPCK",
            },
        ]
        parsed = parse_teaching_index_cards(cards)
        self.assertIn("VT-C-JSA01", parsed)
        self.assertEqual(parsed["VT-C-JSA01"]["instructor_username"], "alpha.gv")
        self.assertEqual(parsed["VT-C-JSA01"]["assistant_username"], "ta.gv")
        self.assertEqual(parsed["VT-C-JSA01"]["session_number"], 12)
        self.assertEqual(parsed["VT-C-JSA01"]["block"], "CODING")
        self.assertIn("VT-ROB-ARMB02", parsed)
        self.assertEqual(parsed["VT-ROB-ARMB02"]["block"], "ROBOTICS")

    def test_parse_teaching_bcnb_rows_sanitizes_php_deprecated_noise_and_merges_weeks(self) -> None:
        rows = [
            {
                "class_code": "VT-C-JSA01",
                "session_number": "11",
                "main_teacher": "Nguyen Van Alpha",
                "assistant_teacher": "Le Tro Giang",
                "nx_zalo_checked": True,
                "nx_lms_checked": True,
                "week": 47,
                "year": 2026,
            },
            {
                "class_code": "VT-C-JSA01",
                "session_number": "12",
                "main_teacher": (
                    "Deprecated: htmlspecialchars(): Passing null to parameter #1 ($string) "
                    "of type string is deprecated in /var/www/check_nhanxet.php on line 42"
                ),
                "assistant_teacher": "",
                "nx_zalo_checked": False,
                "nx_lms_checked": True,
                "zalo_overdue": True,
                "lms_overdue": False,
                "week": 48,
                "year": 2026,
            },
        ]
        parsed = parse_teaching_bcnb_rows(rows)
        entry = parsed["VT-C-JSA01"]
        # Newer week preserved, fallback main_teacher rescued from clean older week
        self.assertEqual(entry["week"], 48)
        self.assertEqual(entry["main_teacher"], "Nguyen Van Alpha")
        self.assertEqual(entry["assistant_teacher"], "Le Tro Giang")
        self.assertFalse(entry["nx_zalo_checked"])
        self.assertTrue(entry["zalo_overdue"])
        self.assertNotIn("Deprecated", entry["main_teacher"])

    def test_resolve_main_teacher_priority_ta_exclusion_and_substitute_detection(self) -> None:
        by_u, by_n = _build_lms_teacher_index(_sample_lms_teachers())
        latest_att = [
            {"teacher": {"fullName": "Le Tro Giang", "username": "ta.gv"}},
            {"teacher": {"fullName": "Pham Day Thay", "username": "sub.gv"}},
        ]

        # 1. Teaching /index.php username takes priority + detects substitute on latest slot
        res_idx = resolve_main_teacher_for_class(
            class_code="VT-C-JSA01",
            teaching_index={"instructor_username": "alpha.gv", "assistant_username": "ta.gv"},
            teaching_bcnb={"main_teacher": "Nguyen Van Alpha", "assistant_teacher": "Le Tro Giang"},
            lms_class_teachers=[],
            lms_future_slot_teachers=[],
            lms_latest_slot_attendance=latest_att,
            lms_all_slot_attendance=latest_att,
            lms_teachers_by_username=by_u,
            lms_teachers_by_name=by_n,
        )
        self.assertEqual(res_idx["teacher_name"], "Nguyen Van Alpha")
        self.assertEqual(res_idx["email"], "alpha.gv@mindx.net.vn")
        self.assertTrue(res_idx["email_verified_from_lms"])
        self.assertTrue(res_idx["substitute_latest_session"])
        self.assertEqual(res_idx["latest_session_teacher"], "Pham Day Thay")

        # 2. Teaching BCNB fallback when index username absent
        res_bcnb = resolve_main_teacher_for_class(
            class_code="VT-ROB-ARMB02",
            teaching_index=None,
            teaching_bcnb={"main_teacher": "Tran Thi Beta", "assistant_teacher": "Le Tro Giang"},
            lms_class_teachers=[],
            lms_future_slot_teachers=[],
            lms_latest_slot_attendance=[],
            lms_all_slot_attendance=[],
            lms_teachers_by_username=by_u,
            lms_teachers_by_name=by_n,
        )
        self.assertEqual(res_bcnb["teacher_name"], "Tran Thi Beta")
        self.assertEqual(res_bcnb["email"], "beta.gv@gmail.com")
        self.assertTrue(res_bcnb["email_verified_from_lms"])

        # 3. LMS future_slot_teachers skips TA role
        res_lms = resolve_main_teacher_for_class(
            class_code="VT-C-JSB03",
            teaching_index=None,
            teaching_bcnb=None,
            lms_class_teachers=[],
            lms_future_slot_teachers=[
                {"isActive": True, "role": {"name": "TA"}, "teacher": {"fullName": "Le Tro Giang", "username": "ta.gv"}},
                {"isActive": True, "role": {"name": "Lecturer"}, "teacher": {"fullName": "Pham Day Thay", "username": "sub.gv"}},
            ],
            lms_latest_slot_attendance=[],
            lms_all_slot_attendance=[],
            lms_teachers_by_username=by_u,
            lms_teachers_by_name=by_n,
        )
        self.assertEqual(res_lms["teacher_name"], "Pham Day Thay")
        self.assertEqual(res_lms["email"], "sub.gv@mindx.com.vn")

        # 4. Fallback teacherAttendance excludes assistant_teacher
        res_att = resolve_main_teacher_for_class(
            class_code="VT-C-JSB04",
            teaching_index=None,
            teaching_bcnb={"main_teacher": "", "assistant_teacher": "Le Tro Giang"},
            lms_class_teachers=[],
            lms_future_slot_teachers=[],
            lms_latest_slot_attendance=latest_att,
            lms_all_slot_attendance=latest_att,
            lms_teachers_by_username=by_u,
            lms_teachers_by_name=by_n,
        )
        self.assertEqual(res_att["teacher_name"], "Pham Day Thay")

        # 5. Teaching /index.php username NOT in LMS directory must NEVER be overwritten by substitute
        res_unlisted = resolve_main_teacher_for_class(
            class_code="VT-C-JSB05",
            teaching_index={"instructor_username": "new.teacher", "assistant_username": "ta.gv"},
            teaching_bcnb={"main_teacher": "", "assistant_teacher": "Le Tro Giang"},
            lms_class_teachers=[],
            lms_future_slot_teachers=[],
            lms_latest_slot_attendance=latest_att,
            lms_all_slot_attendance=latest_att,
            lms_teachers_by_username=by_u,
            lms_teachers_by_name=by_n,
        )
        self.assertEqual(res_unlisted["username"], "new.teacher")
        self.assertEqual(res_unlisted["teacher_name"], "new.teacher")
        self.assertTrue(res_unlisted["substitute_latest_session"])
        self.assertEqual(res_unlisted["latest_session_teacher"], "Pham Day Thay")

    def test_evaluate_teaching_spck_project_and_score_sync(self) -> None:
        # Session 9 -> NOT_ELIGIBLE
        self.assertEqual(
            evaluate_teaching_spck_project(
                9, spck_exempt=False, active_student_count=5, project=None, tasks=[]
            )["status"],
            "NOT_ELIGIBLE",
        )
        # Exempt CSB/PTB -> NOT_ELIGIBLE
        self.assertEqual(
            evaluate_teaching_spck_project(
                12, spck_exempt=True, active_student_count=5, project=None, tasks=[]
            )["status"],
            "NOT_ELIGIBLE",
        )
        # Session 11 no project -> MISSING_PROJECT
        self.assertEqual(
            evaluate_teaching_spck_project(
                11, spck_exempt=False, active_student_count=5, project=None, tasks=[]
            )["status"],
            "MISSING_PROJECT",
        )
        # Session 11 < 5 tasks -> INCOMPLETE_TASKS
        self.assertEqual(
            evaluate_teaching_spck_project(
                11,
                spck_exempt=False,
                active_student_count=2,
                project={"id": 10},
                tasks=[{"id": 1, "weight_percent": 50, "assigned_students": ["1", "2"]}],
            )["status"],
            "INCOMPLETE_TASKS",
        )
        # 5 tasks totaling 100% but only 1 of 2 students assigned -> NEEDS_STUDENT_ASSIGN
        five_tasks = [
            {"id": idx, "weight_percent": 20, "assigned_students": '["1"]'} for idx in range(1, 6)
        ]
        self.assertEqual(
            evaluate_teaching_spck_project(
                12,
                spck_exempt=False,
                active_student_count=2,
                project={"id": 10},
                tasks=five_tasks,
                progress_map={},
            )["status"],
            "NEEDS_STUDENT_ASSIGN",
        )
        # With progress_map covering student 2 -> READY
        self.assertEqual(
            evaluate_teaching_spck_project(
                12,
                spck_exempt=False,
                active_student_count=2,
                project={"id": 10},
                tasks=five_tasks,
                progress_map={"task_2": "done"},
            )["status"],
            "READY",
        )

        # Teaching score sync
        self.assertEqual(
            evaluate_teaching_score_sync(
                is_coding=False, lms_graded_btvn_cells=10, teaching_scores=[], teaching_exercises=[]
            )["status"],
            "NOT_APPLICABLE",
        )
        self.assertEqual(
            evaluate_teaching_score_sync(
                is_coding=True,
                lms_graded_btvn_cells=10,
                teaching_scores=[{"raw_score": 9}],
                teaching_exercises=[{"id": 1}, {"id": 2}],
            )["status"],
            "OUT_OF_SYNC",
        )
        self.assertEqual(
            evaluate_teaching_score_sync(
                is_coding=True,
                lms_graded_btvn_cells=10,
                teaching_scores=[{"raw_score": 9} for _ in range(8)],
                teaching_exercises=[{"id": 1}],
            )["status"],
            "SYNCED",
        )

    def test_build_teacher_ops_report_aggregates_all_8_tasks_with_zero_pii_and_zero_makeup(self) -> None:
        classes_raw = [
            {
                "class_code": "VT-C-JSA01",
                "lms_class_id": "cls-1",
                "course_name": "JS Advance",
                "current_session": 12,
                "latest_slot_date_iso": "2026-11-26",
                "active_student_count": 6,
                "attended_count": 5,
                "attendance_status": "PARTIAL",
                "attendance_unmarked_count": 1,
                "latest_summary_raw": "",  # missing summary
                "missing_lms_comments_count": 2,
                "outer_only_comments_count": 1,
                "btvn_ungraded_count": 4,
                "btvn_redo_count": 1,
                "checkpoint_ungraded_count": 2,
                "lms_graded_btvn_cells": 10,
                "spck_missing_upload_count": 1,
                "spck_missing_comment_count": 1,
                "s14_missing_letter_count": 0,
                "lms_class_teachers": [],
                "lms_future_slot_teachers": [],
                "lms_latest_slot_attendance": [],
                "lms_all_slot_attendance": [],
            },
            {
                "class_code": "VT-ROB-ARMB02",
                "lms_class_id": "cls-2",
                "course_name": "Robotics ARM Basic",
                "current_session": 14,
                "latest_slot_date_iso": "2026-11-27",
                "active_student_count": 4,
                "attended_count": 4,
                "attendance_status": "OK",
                "attendance_unmarked_count": 0,
                "lesson14_ranking": {
                    "presentRanks": [],
                    "fullNameRanks": [],
                    "incompleteNameRanks": [],
                    "hasExplicitRanking": False,
                    "rosterNameCount": 4,
                },
                "missing_lms_comments_count": 0,
                "outer_only_comments_count": 0,
                "btvn_ungraded_count": 0,
                "checkpoint_ungraded_count": 0,
                "spck_missing_upload_count": 0,
                "spck_missing_comment_count": 0,
                "s14_missing_letter_count": 2,
                "lms_class_teachers": [],
                "lms_future_slot_teachers": [],
                "lms_latest_slot_attendance": [],
                "lms_all_slot_attendance": [],
            },
        ]
        teaching_index = {
            "VT-C-JSA01": {"block": "CODING", "instructor_username": "alpha.gv", "special_event": ""},
            "VT-ROB-ARMB02": {"block": "ROBOTICS", "instructor_username": "beta.gv", "special_event": "SPCK"},
        }
        teaching_bcnb = {
            "VT-C-JSA01": {
                "main_teacher": "Nguyen Van Alpha",
                "assistant_teacher": "Le Tro Giang",
                "nx_zalo_checked": False,
                "nx_lms_checked": False,
                "zalo_overdue": True,
                "lms_overdue": True,
            },
            "VT-ROB-ARMB02": {
                "main_teacher": "Tran Thi Beta",
                "assistant_teacher": "",
                "nx_zalo_checked": True,
                "nx_lms_checked": True,
                "zalo_overdue": False,
                "lms_overdue": False,
            },
        }
        teaching_details = {
            "VT-C-JSA01": {
                "active_teaching_students_count": 6,
                "project": None,
                "tasks": [],
                "task_progress": {},
                "exercises": [{"id": 1}],
                "scores": [],
                "fetch_error": False,
            },
            "VT-ROB-ARMB02": {
                "fetch_error": True,
            },
        }

        report = build_teacher_ops_report(
            classes_raw=classes_raw,
            lms_teachers=_sample_lms_teachers(),
            teaching_index_by_class=teaching_index,
            teaching_bcnb_by_class=teaching_bcnb,
            teaching_details_by_class=teaching_details,
            generated_at="2026-11-28T10:00:00Z",
        )

        self.assertEqual(report["kind"], TEACHER_OPS_RESULT_KIND)
        kpis = report["kpis"]
        self.assertEqual(kpis["total_classes"], 2)
        self.assertEqual(kpis["coding_classes"], 1)
        self.assertEqual(kpis["robotics_classes"], 1)
        self.assertEqual(kpis["total_teachers"], 2)
        self.assertEqual(kpis["teachers_with_issues"], 2)
        self.assertEqual(kpis["btvn_ungraded_total"], 4)
        self.assertEqual(kpis["checkpoint_ungraded_total"], 2)
        self.assertEqual(kpis["spck_issues_total"], 2)
        self.assertEqual(kpis["s14_letter_issues_total"], 2)
        self.assertEqual(kpis["zalo_issues"], 1)
        self.assertEqual(kpis["teaching_spck_tasks_issues"], 1)
        self.assertEqual(kpis["teaching_scores_sync_issues"], 1)

        # Single-class Teaching fetch_error stays isolated and does not crash report
        robo_cls = next(c for c in report["classes"] if c["class_code"] == "VT-ROB-ARMB02")
        self.assertTrue(robo_cls["teaching_fetch_error"])
        self.assertEqual(robo_cls["teaching_spck_status"], "FETCH_ERROR")

        # summary_issue_label must be plain display text (never raw Python dict repr)
        coding_cls = next(c for c in report["classes"] if c["class_code"] == "VT-C-JSA01")
        self.assertNotIn("{'", coding_cls["summary_issue_label"])
        self.assertNotIn("{'", robo_cls["summary_issue_label"])
        self.assertTrue(len(coding_cls["summary_issue_label"]) > 0)
        self.assertTrue(len(robo_cls["summary_issue_label"]) > 0)

        # Zero hocbu references in report
        self.assertNotIn("hocbu", str(report).lower())

        # Concise Zalo copy text
        alpha = next(t for t in report["teachers"] if t["username"] == "alpha.gv")
        alpha_classes = [c for c in report["classes"] if c["main_teacher_key"] == alpha["teacher_key"]]
        zalo_text = build_teacher_zalo_reminder_text(alpha, alpha_classes)
        self.assertIn("VT-C-JSA01", zalo_text)
        self.assertIn("4 BTVN chờ chấm", zalo_text)

    def test_service_source_never_calls_hocbu_endpoint(self) -> None:
        source = (Path(__file__).resolve().parents[1] / "services" / "teacher_ops_service.py").read_text(
            encoding="utf-8"
        )
        tree = ast.parse(source)
        docstring_nodes: set[int] = set()
        for node in ast.walk(tree):
            if isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                if (
                    node.body
                    and isinstance(node.body[0], ast.Expr)
                    and isinstance(node.body[0].value, ast.Constant)
                    and isinstance(node.body[0].value.value, str)
                ):
                    docstring_nodes.add(id(node.body[0].value))
        executable_hocbu = [
            node.value
            for node in ast.walk(tree)
            if isinstance(node, ast.Constant)
            and isinstance(node.value, str)
            and id(node) not in docstring_nodes
            and "hocbu" in node.value.lower()
        ]
        self.assertEqual(executable_hocbu, [])
        # GraphQL safety contracts (auth normalization, per-session SPCK DEC-043, endTime DEC-045)
        self.assertIn("'authorization': bearerHeader", source)
        self.assertIn("'token': rawTokenHeader", source)
        self.assertIn("classSessionId_equals:$sessionId", source)
        self.assertNotIn("findAllStudentWorks(payload:{classId_equals:", source)
        self.assertIn("parseSlotCompletionMs", source)
        self.assertIn("past.sort(", source)


class TeacherOpsWorkerTests(unittest.IsolatedAsyncioTestCase):
    async def test_run_teacher_ops_sync_fails_closed_in_isolated_quality_mode_even_with_runtime(self) -> None:
        job_repo = MagicMock()
        job_repo.update_job = AsyncMock()
        runtime = MagicMock()

        with patch.dict(os.environ, {"ZALO_QUALITY_ISOLATED": "1"}):
            with self.assertRaises(QualityIsolationViolation):
                await run_teacher_ops_sync(
                    101,
                    {"scope": "campus_all", "exclude_makeup": True},
                    runtime=runtime,
                    job_repo=job_repo,
                )

        job_repo.update_job.assert_awaited()
        last_call = job_repo.update_job.await_args_list[-1]
        self.assertEqual(last_call.kwargs.get("status"), "FAILED")

    async def test_run_teacher_ops_sync_with_collector_success_partial_and_cancelled(self) -> None:
        job_repo = MagicMock()
        job_repo.update_job = AsyncMock()
        job_repo.ensure_not_cancelled = AsyncMock()

        async def _fake_collector(_job_id, _repo, warnings):
            warnings.append("Single class warning")
            return {
                "teaching_origin": "https://teachingmindx.top",
                "teaching_index_by_class": {
                    "VT-C-JSA01": {"block": "CODING", "instructor_username": "alpha.gv"}
                },
                "teaching_bcnb_by_class": {},
                "lms_teachers": _sample_lms_teachers(),
                "classes_raw": [
                    {
                        "class_code": "VT-C-JSA01",
                        "lms_class_id": "cls-1",
                        "current_session": 4,
                        "active_student_count": 5,
                        "attended_count": 5,
                        "attendance_status": "OK",
                        "summary_ok": True,
                    }
                ],
                "teaching_details_by_class": {},
            }

        report = await run_teacher_ops_sync(
            202,
            {"scope": "campus_all", "exclude_makeup": True},
            job_repo=job_repo,
            collector=_fake_collector,
        )
        self.assertEqual(report["kind"], TEACHER_OPS_RESULT_KIND)
        self.assertEqual(report["kpis"]["total_classes"], 1)
        last_call = job_repo.update_job.await_args_list[-1]
        self.assertEqual(last_call.kwargs.get("status"), "PARTIAL_SUCCESS")

        # Cancellation transitions cleanly to CANCELLED
        job_repo.ensure_not_cancelled = AsyncMock(side_effect=JobCancelledError("cancelled"))
        with self.assertRaises(JobCancelledError):
            await run_teacher_ops_sync(
                203,
                {"scope": "campus_all", "exclude_makeup": True},
                job_repo=job_repo,
                collector=_fake_collector,
            )
        cancel_call = job_repo.update_job.await_args_list[-1]
        self.assertEqual(cancel_call.kwargs.get("status"), "CANCELLED")

    def test_extract_bcnb_table_js_parses_teaching_2026_12_13_columns(self):
        import json as _json
        import subprocess as _subprocess
        from services.teacher_ops_service import _EXTRACT_BCNB_TABLE_JS

        harness = f"""
const extractFn = {_EXTRACT_BCNB_TABLE_JS};
function makeEl(text, opts = {{}}) {{
  const attrs = opts.attrs || {{}};
  const classes = new Set(opts.classes || []);
  return {{
    nodeType: 1,
    tagName: (opts.tagName || 'SPAN').toUpperCase(),
    classList: {{ contains: (c) => classes.has(c) }},
    innerText: text,
    textContent: text,
    checked: Boolean(opts.checked),
    nextSibling: opts.nextSibling || null,
    nextElementSibling: opts.nextSibling || null,
    getAttribute: (k) => (k in attrs ? attrs[k] : null),
    hasAttribute: (k) => (k in attrs),
    querySelector: (sel) => {{
      if (opts.children) {{
        for (const [key, val] of Object.entries(opts.children)) {{
          if (sel.includes(key)) return val;
        }}
      }}
      return null;
    }},
  }};
}}
const headers = [
  '#', 'Mã lớp / Khối', 'Buổi', 'Giảng viên & Trợ giảng', 'ĐD LMS',
  'Deadline Zalo', 'NX Zalo', 'Deadline LMS', 'NX LMS',
  'Mô tả vấn đề (QC)', 'Ghi chú Giảng viên', 'Tình trạng', 'Thao tác'
].map(h => makeEl(h));
const tds1 = [
  makeEl('1'),
  makeEl('VT-ROB-ARMA15\\nRobotics\\n4 HS', {{
    children: {{
      'cnx-class-link': makeEl('VT-ROB-ARMA15'),
      'cs-badge': makeEl('Robotics'),
    }},
  }}),
  makeEl('B14\\n07/12'),
  makeEl('LEC\\nTa Minh Hoang\\nTA\\nTrần Văn B', {{
    children: {{
      'role-lec': makeEl('LEC', {{ nextSibling: makeEl('Ta Minh Hoang') }}),
      'role-ta': makeEl('TA', {{ nextSibling: makeEl('Trần Văn B') }}),
    }},
  }}),
  makeEl('4/4'),
  makeEl('20:00 10/12/2026\\nHết hạn', {{
    children: {{ 'data-deadline': makeEl('Hết hạn', {{ attrs: {{ 'data-deadline': '1700000000' }} }}) }},
  }}),
  makeEl('', {{ children: {{ checkbox: makeEl('', {{ checked: false }}) }} }}),
  makeEl('20:00 10/12/2026\\nCòn 2d', {{
    children: {{ 'data-deadline': makeEl('Còn 2d', {{ attrs: {{ 'data-deadline': '4102444800' }} }}) }},
  }}),
  makeEl('4/4 LMS', {{ children: {{ checkbox: makeEl('', {{ checked: true }}) }} }}),
  makeEl('[LMS] Thiếu xếp hạng', {{
    attrs: {{ 'data-note-type': 'checker', 'data-current-note': '"[LMS] Thiếu xếp hạng"' }},
  }}),
  makeEl('+ GV giải trình', {{
    attrs: {{ 'data-note-type': 'teacher', 'data-current-note': '""' }},
  }}),
  makeEl('Đã hoàn tất nhận xét LMS, chưa nhận xét Zalo'),
  makeEl(''),
];
const tr1 = {{
  getAttribute: (k) => ({{
    'data-session-id': '9012',
    'data-class-code': 'vt-rob-arma15',
    'data-session-num': '14',
    'data-block': 'Robotics',
    'data-zalo-late': '1',
    'data-lms-late': '0',
  }}[k] ?? null),
  querySelectorAll: (sel) => (sel === 'td' ? tds1 : []),
}};
global.document = {{
  querySelectorAll: (sel) => {{
    if (sel.includes('th')) return headers;
    if (sel.includes('tbody tr')) return [tr1];
    return [];
  }},
}};
console.log(JSON.stringify(extractFn()));
"""
        proc = _subprocess.run(
            ["node", "-e", harness],
            capture_output=True,
            text=True,
            check=True,
            timeout=15,
        )
        rows = _json.loads(proc.stdout.strip())
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual(row["class_code"], "VT-ROB-ARMA15")
        self.assertEqual(row["session_number"], "14")
        self.assertEqual(row["main_teacher"], "Ta Minh Hoang")
        self.assertEqual(row["assistant_teacher"], "Trần Văn B")
        self.assertEqual(row["block"], "Robotics")
        self.assertIs(row["nx_zalo_checked"], False)
        self.assertIs(row["nx_lms_checked"], True)
        self.assertTrue(row["zalo_overdue"])
        self.assertFalse(row["lms_overdue"])
        self.assertEqual(row["qc_issue_note"], "[LMS] Thiếu xếp hạng")
        self.assertEqual(
            row["evaluation_status"],
            "Đã hoàn tất nhận xét LMS, chưa nhận xét Zalo",
        )

    def test_extract_bcnb_table_js_edge_cases_and_date_session_guard(self):
        import json as _json
        import subprocess as _subprocess
        from services.teacher_ops_service import (
            _EXTRACT_BCNB_TABLE_JS,
            parse_teaching_bcnb_rows,
        )

        # parse_teaching_bcnb_rows must NOT parse "14/12" as session 14
        parsed_map = parse_teaching_bcnb_rows(
            [{"class_code": "VT-ROB-ARMA15", "session_number": "14/12"}]
        )
        self.assertEqual(parsed_map["VT-ROB-ARMA15"]["session_number"], 0)

        harness = f"""
const extractFn = {_EXTRACT_BCNB_TABLE_JS};
function makeText(text, nextSibling = null) {{
  return {{ nodeType: 3, textContent: text, nextSibling }};
}}
function makeEl(text, opts = {{}}) {{
  const attrs = opts.attrs || {{}};
  const classes = new Set(opts.classes || []);
  return {{
    nodeType: 1,
    tagName: (opts.tagName || 'SPAN').toUpperCase(),
    classList: {{ contains: (c) => classes.has(c) }},
    innerText: text,
    textContent: text,
    checked: Boolean(opts.checked),
    nextSibling: opts.nextSibling || null,
    nextElementSibling: opts.nextElementSibling || opts.nextSibling || null,
    getAttribute: (k) => (k in attrs ? attrs[k] : null),
    hasAttribute: (k) => (k in attrs),
    querySelector: (sel) => {{
      if (opts.children) {{
        for (const [key, val] of Object.entries(opts.children)) {{
          if (sel.includes(key)) return val;
        }}
      }}
      return null;
    }},
  }};
}}
// Renamed/missing 13-col headers: "Giảng viên" without "Trợ giảng", missing "NX Zalo", "Ghi chú QC"
const headers = [
  '#', 'Mã lớp / Khối', 'Buổi', 'Giảng viên', 'ĐD LMS',
  'Deadline Zalo', 'Deadline LMS', 'NX LMS',
  'Ghi chú QC', 'Ghi chú Giảng viên', 'Tình trạng', 'Thao tác'
].map(h => makeEl(h));

// Row 1: bare text nodes after .role-pill.role-lec and .role-pill.role-ta
const taText1 = makeText(' Trần Văn B');
const taPill1 = makeEl('TA', {{ classes: ['role-pill', 'role-ta'], nextSibling: taText1 }});
const lecText1 = makeText(' Ta Minh Hoang ', taPill1);
const lecPill1 = makeEl('LEC', {{ classes: ['role-pill', 'role-lec'], nextSibling: lecText1, nextElementSibling: taPill1 }});
const tds1 = [
  makeEl('1'),
  makeEl('VT-ROB-ARMA15\\nRobotics', {{ children: {{ 'cnx-class-link': makeEl('VT-ROB-ARMA15'), 'cs-badge': makeEl('Robotics') }} }}),
  makeEl('B14\\n07/12'),
  makeEl('LEC Ta Minh Hoang TA Trần Văn B', {{ children: {{ 'role-lec': lecPill1, 'role-ta': taPill1 }} }}),
  makeEl('4/4'),
  makeEl('20:00 10/12/2026 Hết hạn'),
  makeEl('20:00 10/12/2026 Còn 2d'),
  makeEl('4/4 LMS', {{ children: {{ checkbox: makeEl('', {{ checked: true }}) }} }}),
  makeEl('[LMS] Thiếu tóm tắt', {{ attrs: {{ 'data-note-type': 'checker', 'data-current-note': '"[LMS] Thiếu tóm tắt"' }} }}),
  makeEl('+ GV giải trình'),
  makeEl('Chưa kiểm tra'),
  makeEl(''),
];
const tr1 = {{
  getAttribute: () => null,
  querySelectorAll: (sel) => (sel === 'td' ? tds1 : []),
}};

// Row 2: empty name between LEC pill and TA pill, and explicit empty data-current-note=""
const taText2 = makeText(' Nguyễn Trợ Giảng');
const taPill2 = makeEl('TA', {{ classes: ['role-pill', 'role-ta'], nextSibling: taText2 }});
const lecPill2 = makeEl('LEC', {{ classes: ['role-pill', 'role-lec'], nextSibling: taPill2, nextElementSibling: taPill2 }});
const tds2 = [
  makeEl('2'),
  makeEl('VT-C4K-SI25\\nCoding', {{ children: {{ 'cnx-class-link': makeEl('VT-C4K-SI25'), 'cs-badge': makeEl('Coding') }} }}),
  makeEl('B9\\n07/12'),
  makeEl('LEC TA Nguyễn Trợ Giảng', {{ children: {{ 'role-lec': lecPill2, 'role-ta': taPill2 }} }}),
  makeEl('4/4'),
  makeEl('20:00 10/12/2026'),
  makeEl('20:00 10/12/2026'),
  makeEl('4/4 LMS', {{ children: {{ checkbox: makeEl('', {{ checked: false }}) }} }}),
  makeEl('Stale inner text that must be ignored', {{ attrs: {{ 'data-note-type': 'checker', 'data-current-note': '' }} }}),
  makeEl('+ GV giải trình'),
  makeEl('Chưa kiểm tra'),
  makeEl(''),
];
const tr2 = {{
  getAttribute: (k) => (k === 'data-session-num' ? '13' : null),
  querySelectorAll: (sel) => (sel === 'td' ? tds2 : []),
}};

// Row 3: conflicting a.cnx-class-link vs tr[data-class-code] must fail closed (skipped)
const tds3 = [
  makeEl('3'),
  makeEl('VT-C4K-OK01\\nCoding', {{ children: {{ 'cnx-class-link': makeEl('VT-C4K-OK01') }} }}),
  makeEl('B9\\n07/12'),
  makeEl('GV A'),
  makeEl('4/4'),
  makeEl('20:00 10/12/2026'),
  makeEl('20:00 10/12/2026'),
  makeEl('4/4 LMS'),
  makeEl(''),
  makeEl(''),
  makeEl('Chưa kiểm tra'),
  makeEl(''),
];
const tr3 = {{
  getAttribute: (k) => (k === 'data-class-code' ? 'VT-OTHER-99' : null),
  querySelectorAll: (sel) => (sel === 'td' ? tds3 : []),
}};

global.document = {{
  querySelectorAll: (sel) => {{
    if (sel.includes('th')) return headers;
    if (sel.includes('tbody tr')) return [tr1, tr2, tr3];
    return [];
  }},
}};
console.log(JSON.stringify(extractFn()));
"""
        proc = _subprocess.run(
            ["node", "-e", harness],
            capture_output=True,
            text=True,
            check=True,
            timeout=15,
        )
        rows = _json.loads(proc.stdout.strip())
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["main_teacher"], "Ta Minh Hoang")
        self.assertEqual(rows[0]["assistant_teacher"], "Trần Văn B")
        self.assertIsNone(rows[0]["nx_zalo_checked"])
        self.assertIs(rows[0]["nx_lms_checked"], True)
        self.assertEqual(rows[0]["qc_issue_note"], "[LMS] Thiếu tóm tắt")
        self.assertEqual(rows[1]["main_teacher"], "")
        self.assertEqual(rows[1]["assistant_teacher"], "Nguyễn Trợ Giảng")
        self.assertEqual(rows[1]["qc_issue_note"], "")
        # Row 2 had data-session-num="13" conflicting with cell "B9\n07/12" -> fail closed ""
        self.assertEqual(rows[1]["session_number"], "")

    def test_detailed_spck_breakdown_early_score_drift_delta_and_group_zalo(self) -> None:
        # Early Coding class B4 with 0 Teaching scores -> EARLY_DRIFT (info_tags only, has_issues=False)
        early_eval = evaluate_teaching_score_sync(
            is_coding=True,
            lms_graded_btvn_cells=14,
            teaching_scores=[],
            teaching_exercises=[],
            current_session=4,
            min_session=7,
        )
        self.assertEqual(early_eval["status"], "EARLY_DRIFT")
        self.assertEqual(early_eval["sync_severity"], "EARLY")

        # Session 7 partial Teaching scores -> OUT_OF_SYNC (PARTIAL)
        partial_eval = evaluate_teaching_score_sync(
            is_coding=True,
            lms_graded_btvn_cells=20,
            teaching_scores=[{"raw_score": 8}, {"raw_score": 9}],
            teaching_exercises=[{"id": 1}],
            current_session=7,
            min_session=7,
        )
        self.assertEqual(partial_eval["status"], "OUT_OF_SYNC")
        self.assertEqual(partial_eval["sync_severity"], "PARTIAL")

        classes_raw = [
            {
                "class_code": "VT-C4K-GB43",
                "lms_class_id": "cls-gb43",
                "course_name": "Game Basic",
                "current_session": 13,
                "active_student_count": 6,
                "attended_count": 6,
                "attendance_status": "OK",
                "summary_ok": True,
                "btvn_ungraded_count": 3,
                "lms_graded_btvn_cells": 20,
                "spck_missing_upload_count": 12,
                "spck_missing_upload_by_session": {"12": 6, "13": 6},
                "spck_missing_comment_count": 2,
                "spck_missing_comment_by_session": {"12": 2},
                "is_lego_robotics": False,
            },
            {
                "class_code": "VT-C4K-GI36",
                "lms_class_id": "cls-gi36",
                "course_name": "Game Intro",
                "current_session": 4,
                "active_student_count": 5,
                "attended_count": 5,
                "attendance_status": "OK",
                "summary_ok": True,
                "btvn_ungraded_count": 0,
                "lms_graded_btvn_cells": 10,
            },
            {
                "class_code": "VT-ROB-PREA16",
                "lms_class_id": "cls-prea16",
                "course_name": "Robotics PreA",
                "current_session": 14,
                "active_student_count": 6,
                "attended_count": 6,
                "attendance_status": "OK",
                "lesson14_ranking": {
                    "presentRanks": [1, 2, 3],
                    "fullNameRanks": [1, 2, 3],
                    "incompleteNameRanks": [],
                    "hasExplicitRanking": True,
                    "rosterNameCount": 6,
                },
                "spck_missing_upload_count": 6,
                "is_lego_robotics": True,
            },
        ]
        teaching_index = {
            "VT-C4K-GB43": {"block": "CODING", "instructor_username": "alpha.gv"},
            "VT-C4K-GI36": {"block": "CODING", "instructor_username": "alpha.gv"},
            "VT-ROB-PREA16": {"block": "ROBOTICS", "instructor_username": "beta.gv"},
        }
        teaching_details = {
            "VT-C4K-GB43": {
                "active_teaching_students_count": 6,
                "project": {"id": 11},
                "tasks": [{"id": i, "weight_percent": 20, "assigned_students": ["1", "2"]} for i in range(1, 6)],
                "task_progress": {},
                "exercises": [{"id": 1}],
                "scores": [{"raw_score": 9}, {"raw_score": 8}],
                "fetch_error": False,
            },
            "VT-C4K-GI36": {
                "active_teaching_students_count": 5,
                "project": None,
                "tasks": [],
                "task_progress": {},
                "exercises": [],
                "scores": [],
                "fetch_error": False,
            },
            "VT-ROB-PREA16": {
                "active_teaching_students_count": 6,
                "project": None,
                "tasks": [],
                "task_progress": {},
                "exercises": [],
                "scores": [],
                "fetch_error": False,
            },
        }

        curr_report = build_teacher_ops_report(
            classes_raw=classes_raw,
            lms_teachers=_sample_lms_teachers(),
            teaching_index_by_class=teaching_index,
            teaching_bcnb_by_class={},
            teaching_details_by_class=teaching_details,
            generated_at="2026-12-08T15:00:00Z",
            score_sync_min_session=7,
        )
        by_code = {c["class_code"]: c for c in curr_report["classes"]}
        gb43 = by_code["VT-C4K-GB43"]
        gi36 = by_code["VT-C4K-GI36"]
        prea16 = by_code["VT-ROB-PREA16"]

        self.assertIn("Thiếu 12 nộp SPCK (B12: 6, B13: 6)", gb43["issue_tags"])
        self.assertIn("Thiếu 2 NX SPCK (B12: 2)", gb43["issue_tags"])
        self.assertIn("Chưa gán đủ HV Dự án SPCK (2/6 HV)", gb43["issue_tags"])
        self.assertIn("Lệch Điểm Teaching (2/20 ô LMS)", gb43["issue_tags"])

        # Early Coding B4 must NOT be flagged as blocking issue
        self.assertEqual(gi36["teaching_scores_status"], "EARLY_DRIFT")
        self.assertFalse(gi36["has_issues"])
        self.assertEqual(gi36["issue_tags"], [])
        self.assertEqual(gi36["info_tags"], ["Theo dõi Điểm Teaching (0/10 ô LMS · <B7)"])

        # LEGO Robotics shows (B13–14)
        self.assertIn("Thiếu 6 nộp SPCK (B13–14)", prea16["issue_tags"])

        # Group Zalo summary text includes both teachers with @username and zero student PII
        group_text = curr_report["group_zalo_reminder_text"]
        self.assertIn("@alpha.gv", group_text)
        self.assertIn("VT-C4K-GB43 (B13)", group_text)
        self.assertIn("@beta.gv", group_text)
        self.assertIn("VT-ROB-PREA16 (B14)", group_text)
        all_clear_text = build_group_zalo_reminder_text([], [], generated_at="2026-12-08T15:00:00Z")
        self.assertIn("đã hoàn thành đủ", all_clear_text)

        # Delta calculation comparing previous snapshot with higher BTVN count
        prev_report = {
            "generated_at": "2026-12-08T01:00:00Z",
            "kpis": {
                **curr_report["kpis"],
                "btvn_ungraded_total": 10,
                "teachers_with_issues": 2,
            },
            "teachers": [
                {
                    **t,
                    "btvn_ungraded_total": 10 if t["username"] == "alpha.gv" else 0,
                }
                for t in curr_report["teachers"]
            ],
        }
        delta = compute_teacher_ops_delta(curr_report, prev_report, previous_job_id=500)
        self.assertIsNotNone(delta)
        assert delta is not None
        self.assertEqual(delta["previous_job_id"], 500)
        self.assertEqual(delta["kpis"]["btvn_ungraded_total"], -7)
        alpha_key = next(t["teacher_key"] for t in curr_report["teachers"] if t["username"] == "alpha.gv")
        self.assertEqual(delta["by_teacher"][alpha_key]["btvn_ungraded_total"], -7)
        self.assertIsNone(compute_teacher_ops_delta(curr_report, None))


if __name__ == "__main__":
    unittest.main()
