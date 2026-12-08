from contextlib import asynccontextmanager
from datetime import datetime
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from core.time_utils import BUSINESS_TIMEZONE
from services.external_gateways import ExternalGateways
from services.runtime import WorkerRuntime
from services.zalo_discovery_plan import _build_bcnb_finished_groups
import services.zalo_discovery_service as service


class FakeJobRepository:
    def __init__(self):
        self.updates = []
        self.cancel_checks = 0

    async def update_job(self, job_id, **changes):
        self.updates.append({"job_id": job_id, **changes})

    async def ensure_not_cancelled(self, _job_id):
        self.cancel_checks += 1


class FakeGroupRepository:
    def __init__(self, *, ignored=None, existing=None, save_error=None):
        self.ignored = list(ignored or [])
        self.existing = list(existing or [])
        self.save_error = save_error
        self.saved = []
        self.ignored_added = []
        self.ignored_removed = []
        self.applied_plans = []
        self.get_all_groups_calls = 0
        self.get_scan_groups_calls = 0

    async def get_all_ignored_groups(self, *, include_archived=False):
        return list(self.ignored)

    async def get_all_groups(self):
        self.get_all_groups_calls += 1
        return list(self.existing)

    async def get_scan_groups(self):
        self.get_scan_groups_calls += 1
        return list(self.existing)

    async def save_groups(self, groups):
        if self.save_error:
            raise self.save_error
        self.saved.append(groups)

    async def add_ignored_group(self, name):
        self.ignored_added.append(name)

    async def remove_ignored_group(self, name):
        self.ignored_removed.append(name)

    async def apply_discovery_snapshot(self, plan):
        if self.save_error:
            raise self.save_error
        self.applied_plans.append(plan)
        self.saved.append(plan["discovered_groups"])
        self.ignored_added.extend(plan["ignored_to_add"])
        self.ignored_removed.extend(plan["ignored_to_remove"])
        return {
            "snapshot_id": 12,
            "status": "OBSERVED_ONLY",
            "diff": {},
        }


class FakeBrowserGateway:
    def __init__(self, *, error=None):
        self.error = error
        self.page = object()
        self.enter_count = 0
        self.exit_count = 0

    @asynccontextmanager
    async def persistent_page(self, *, viewport=None):
        self.enter_count += 1
        if self.error:
            raise self.error
        try:
            yield self.page
        finally:
            self.exit_count += 1


class FakeClassStatusPage:
    def __init__(self, result):
        self.result = result
        self.calls = []

    async def evaluate(self, script, url):
        self.calls.append((script, url))
        return self.result


class ZaloDiscoveryServiceTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.original_job_repo = service.job_repo
        self.original_group_repo = service.group_repo
        self.job_repo = FakeJobRepository()
        self.group_repo = FakeGroupRepository()
        service.job_repo = self.job_repo
        service.group_repo = self.group_repo

    def tearDown(self):
        service.job_repo = self.original_job_repo
        service.group_repo = self.original_group_repo

    def runtime(self, browser):
        return WorkerRuntime(
            external=ExternalGateways(
                browser=browser,
                lms_ocr=object(),
                student_ocr_factory=lambda: object(),
            )
        )

    def test_build_discovery_plan_matches_full_codes_and_tracks_ignored_groups(self):
        plan = service._build_discovery_plan(
            group_names=[
                "MindX - VT-JSB14 - Teacher A",
                "MindX - VT-C4K-SI24 - Teacher B",
                "MindX - UNKNOWN",
            ],
            bcnb_data=[
                {"ma_lop": "VT-JSB14", "giao_vien": "A", "ngay_hoc": "T2"},
                {"ma_lop": "VT-C4K-SI24", "giao_vien": "B", "ngay_hoc": "T3"},
            ],
            ignored_groups=["MindX - VT-JSB14 - Teacher A"],
            existing_groups=[],
        )

        self.assertTrue(plan["reliable"])
        self.assertEqual(len(plan["discovered_groups"]), 2)
        self.assertEqual(plan["ignored_to_add"], ["MindX - UNKNOWN"])
        self.assertEqual(
            plan["ignored_to_remove"],
            ["MindX - VT-JSB14 - Teacher A"],
        )

    def test_build_discovery_plan_fails_closed_for_empty_low_match_or_shrink(self):
        empty = service._build_discovery_plan([], [], [], [])
        self.assertFalse(empty["reliable"])

        low_match = service._build_discovery_plan(
            ["MindX - VT-JSB14", "MindX - UNKNOWN1", "MindX - UNKNOWN2"],
            [{"ma_lop": "VT-JSB14", "giao_vien": "A", "ngay_hoc": "T2"}],
            [],
            [],
        )
        self.assertFalse(low_match["reliable"])

        shrink = service._build_discovery_plan(
            ["MindX - VT-JSB14"],
            [{"ma_lop": "VT-JSB14", "giao_vien": "A", "ngay_hoc": "T2"}],
            [],
            [
                {"TenNhom": "old-1"},
                {"TenNhom": "old-2"},
                {"TenNhom": "old-3"},
                {"TenNhom": "old-4"},
            ],
        )
        self.assertFalse(shrink["reliable"])

    def test_half_snapshot_with_many_existing_groups_is_not_trusted(self):
        known = [f"MindX - VT-C4K-PTB{index:02d}" for index in range(1, 26)]
        unknown = [f"MindX - UNKNOWN{index:02d}" for index in range(1, 26)]
        plan = service._build_discovery_plan(
            group_names=known + unknown,
            bcnb_data=[
                {
                    "ma_lop": f"VT-C4K-PTB{index:02d}",
                    "giao_vien": "Teacher",
                    "ngay_hoc": "T2",
                }
                for index in range(1, 26)
            ],
            ignored_groups=[],
            existing_groups=[{"TenNhom": f"Existing {index:02d}"} for index in range(45)],
        )
        self.assertFalse(plan["reliable"])
        self.assertEqual(plan["source_count"], 50)
        self.assertEqual(plan["recognized_count"], 25)
        self.assertEqual(plan["expected_count"], 45)
        self.assertEqual(plan["delta_count"], -20)
        self.assertEqual(plan["coverage"], 0.5)
        self.assertEqual(len(plan["fingerprint_sha256"]), 64)

    def test_discovery_matches_unique_short_code_but_rejects_ambiguous_alias(self):
        pti09_group = "MindX - Lập trình App -PTI09 CN (14H-16H)"
        unique = service._build_discovery_plan(
            group_names=[pti09_group],
            bcnb_data=[
                {
                    "ma_lop": "VT-C4K-PTI09",
                    "giao_vien": "Teacher A",
                    "ngay_hoc": "12/07/2026",
                }
            ],
            ignored_groups=[pti09_group],
            existing_groups=[],
        )

        self.assertTrue(unique["reliable"])
        self.assertEqual(unique["discovered_groups"][0]["TenNhom"], pti09_group)
        self.assertEqual(unique["ignored_to_remove"], [pti09_group])

        ambiguous = service._build_discovery_plan(
            group_names=[pti09_group],
            bcnb_data=[
                {
                    "ma_lop": "VT-C4K-PTI09",
                    "giao_vien": "Teacher A",
                    "ngay_hoc": "12/07/2026",
                },
                {
                    "ma_lop": "HN-C4K-PTI09",
                    "giao_vien": "Teacher B",
                    "ngay_hoc": "12/07/2026",
                },
            ],
            ignored_groups=[],
            existing_groups=[],
        )

        self.assertFalse(ambiguous["reliable"])
        self.assertEqual(ambiguous["discovered_groups"], [])
        self.assertEqual(ambiguous["ignored_to_add"], [pti09_group])

    def test_finished_bcnb_status_auto_ends_only_exact_non_current_group(self):
        old_group = "MindX - Lập trình Scratch SI25 T7 (10H-12H)"
        current_group = "MindX - VT-C4K-SA26"
        plan = service._build_discovery_plan(
            group_names=[old_group, current_group],
            bcnb_data=[
                {
                    "ma_lop": "VT-C4K-SA26",
                    "giao_vien": "Teacher",
                    "ngay_hoc": "T7",
                }
            ],
            ignored_groups=[old_group],
            existing_groups=[],
            bcnb_class_states=[
                {"class_code": "VT-C4K-SI25", "class_status": "Finished"},
                {"class_code": "VT-C4K-SA26", "class_status": "Running"},
            ],
        )

        self.assertEqual(
            plan["bcnb_finished_groups"],
            [
                {
                    "group_name": old_group,
                    "class_code": "VT-C4K-SI25",
                    "cohort_key": "VT-C4K|S|25",
                    "bcnb_status": "FINISHED",
                    "evidence_source": "BCNB_STUDENT_CLASS_STATUS",
                }
            ],
        )
        self.assertEqual(
            plan["bcnb_finished_source"]["date_semantics"],
            "FIRST_FINISHED_OBSERVATION",
        )

    def test_finished_bcnb_status_fails_closed_for_ambiguous_or_conflicting_state(self):
        group = "MindX - Lập trình App - PTI09 CN"
        ambiguous = _build_bcnb_finished_groups(
            [group],
            [
                {"class_code": "VT-C4K-PTI09", "class_status": "Finished"},
                {"class_code": "HCM-C4K-PTI09", "class_status": "Running"},
            ],
        )
        conflicting = _build_bcnb_finished_groups(
            ["MindX - VT-C4K-SI25"],
            [
                {"class_code": "VT-C4K-SI25", "class_status": "Finished"},
                {"class_code": "VT-C4K-SI25", "class_status": "Running"},
            ],
        )

        self.assertEqual(ambiguous, [])
        self.assertEqual(conflicting, [])

    def test_unknown_status_from_null_bcnb_row_blocks_finished(self):
        result = _build_bcnb_finished_groups(
            ["MindX - VT-C4K-SI25"],
            [
                {"class_code": "VT-C4K-SI25", "class_status": "FINISHED"},
                {"class_code": "VT-C4K-SI25", "class_status": "UNKNOWN"},
            ],
        )

        self.assertEqual(result, [])

    def test_class_status_url_requests_one_complete_datatables_page(self):
        from urllib.parse import parse_qs, urlsplit

        from services.zalo_discovery_collection import (
            MAX_CLASS_STATUS_ROWS,
            complete_class_status_url,
        )

        url = complete_class_status_url(
            "https://bcnb.example.test/hocsinh.php?datatable=students&start=30&length=15"
        )
        query = parse_qs(urlsplit(url).query)

        self.assertEqual(urlsplit(url).path, "/hocsinh.php")
        self.assertEqual(query["datatable"], ["students"])
        self.assertEqual(query["start"], ["0"])
        self.assertEqual(query["length"], [str(MAX_CLASS_STATUS_ROWS)])

    async def test_collect_class_states_maps_null_status_to_unknown_in_script(self):
        page = FakeClassStatusPage(
            {
                "body_size_bytes": 128,
                "received_count": 1,
                "valid_row_count": 1,
                "total_count": 1,
                "rows": [{"class_code": "VT-C4K-SI25", "class_status": "UNKNOWN"}],
            }
        )

        await service._collect_bcnb_class_states(page, 39)

        script, arguments = page.calls[0]
        self.assertIn("row.class_status !== null", script)
        self.assertIn("'UNKNOWN'", script)
        self.assertIn("length=", arguments["url"])
        self.assertIn("INCOMPLETE_CLASS_STATUS_PAYLOAD", script)

    async def test_collect_class_states_returns_only_aggregate_identity_and_status(self):
        page = FakeClassStatusPage(
            {
                "body_size_bytes": 4096,
                "received_count": 58,
                "valid_row_count": 58,
                "total_count": 58,
                "rows": [
                    {"class_code": "VT-C4K-SI25", "class_status": "FINISHED"},
                    {"class_code": "VT-C4K-SA26", "class_status": "RUNNING"},
                ],
            }
        )

        result = await service._collect_bcnb_class_states(page, 33)

        self.assertEqual(
            result,
            [
                {"class_code": "VT-C4K-SI25", "class_status": "FINISHED"},
                {"class_code": "VT-C4K-SA26", "class_status": "RUNNING"},
            ],
        )
        self.assertEqual(self.job_repo.cancel_checks, 1)
        self.assertEqual(len(page.calls), 1)
        self.assertNotIn("student_name", str(result).lower())
        script, arguments = page.calls[0]
        self.assertIn("INVALID_CLASS_STATUS_ROW", script)
        self.assertNotIn("if (!code || !status) continue", script)
        self.assertEqual(arguments["maxCodeLength"], 100)
        self.assertEqual(arguments["maxStatusLength"], 50)

    async def test_collect_class_states_rejects_empty_payload(self):
        with self.assertRaises(service.DiscoverySafetyError):
            await service._collect_bcnb_class_states(
                FakeClassStatusPage(
                    {
                        "body_size_bytes": 10,
                        "received_count": 0,
                        "valid_row_count": 0,
                        "total_count": 0,
                        "rows": [],
                    }
                ),
                34,
            )

    async def test_collect_class_states_rejects_incomplete_page(self):
        with self.assertRaises(service.DiscoverySafetyError):
            await service._collect_bcnb_class_states(
                FakeClassStatusPage(
                    {
                        "body_size_bytes": 4096,
                        "received_count": 10,
                        "valid_row_count": 10,
                        "total_count": 58,
                        "rows": [
                            {
                                "class_code": "VT-C4K-SI25",
                                "class_status": "FINISHED",
                            }
                        ],
                    }
                ),
                35,
            )

    async def test_collect_class_states_rejects_mixed_valid_and_invalid_rows(self):
        with self.assertRaises(service.DiscoverySafetyError):
            await service._collect_bcnb_class_states(
                FakeClassStatusPage(
                    {
                        "body_size_bytes": 512,
                        "received_count": 2,
                        "valid_row_count": 1,
                        "total_count": 2,
                        "rows": [
                            {
                                "class_code": "VT-C4K-SI25",
                                "class_status": "FINISHED",
                            }
                        ],
                    }
                ),
                36,
            )

    async def test_collect_class_states_rejects_oversized_or_invalid_status(self):
        invalid_results = [
            {
                "body_size_bytes": 2_000_001,
                "received_count": 1,
                "valid_row_count": 1,
                "total_count": 1,
                "rows": [
                    {"class_code": "VT-C4K-SI25", "class_status": "FINISHED"}
                ],
            },
            {
                "body_size_bytes": 512,
                "received_count": 1,
                "valid_row_count": 1,
                "total_count": 1,
                "rows": [
                    {
                        "class_code": "VT-C4K-SI25",
                        "class_status": "X" * 51,
                    }
                ],
            },
            {
                "body_size_bytes": 512,
                "received_count": 1,
                "valid_row_count": 1,
                "total_count": 1,
                "rows": [
                    {"class_code": "", "class_status": "FINISHED"}
                ],
            },
        ]
        for result in invalid_results:
            with self.subTest(result=result):
                with self.assertRaises(service.DiscoverySafetyError):
                    await service._collect_bcnb_class_states(
                        FakeClassStatusPage(result),
                        37,
                    )

    async def test_collect_class_states_enforces_stream_limit_before_body_materialization(self):
        page = FakeClassStatusPage(
            {
                "body_size_bytes": 128,
                "received_count": 1,
                "valid_row_count": 1,
                "total_count": 1,
                "rows": [
                    {"class_code": "VT-C4K-SI25", "class_status": "FINISHED"}
                ],
            }
        )

        await service._collect_bcnb_class_states(page, 38)

        script, _ = page.calls[0]
        self.assertIn("response.body.getReader", script)
        self.assertIn("await reader.read()", script)
        self.assertIn("bodySizeBytes += value.byteLength", script)
        self.assertIn("await reader.cancel", script)
        self.assertNotIn("response.text()", script)
        counted = script.index("bodySizeBytes += value.byteLength")
        rejected = script.index("if (bodySizeBytes > maxBodyBytes)")
        materialized = script.index("new TextDecoder")
        self.assertLess(counted, rejected)
        self.assertLess(rejected, materialized)

    def test_progression_alias_is_not_mistaken_for_an_ended_class(self):
        old_group = "MindX - Lập trình Game - GB02 CN"
        current_group = "MindX - Lập trình Game - GA02 CN"
        plan = service._build_discovery_plan(
            group_names=[old_group, current_group],
            bcnb_data=[
                {
                    "ma_lop": "VT-C4K-GA02",
                    "giao_vien": "Teacher G",
                    "ngay_hoc": "T2",
                    "buoi_so": "1",
                }
            ],
            ignored_groups=[old_group],
            existing_groups=[{"TenNhom": old_group}],
        )

        self.assertTrue(plan["reliable"])
        self.assertEqual(plan["ignored_to_add"], [])
        self.assertEqual(plan["ignored_to_remove"], [])
        self.assertEqual(plan["discovered_groups"][0]["CohortKey"], "VT-C4K|G|02")
        self.assertEqual(plan["discovered_groups"][0]["BuoiSo"], 1)
        self.assertEqual(plan["lifecycle_aliases"][0]["class_code"], "GB02")

    def test_scan_plan_contains_exact_targets_for_both_bcnb_weeks(self):
        group = "MindX - VT-JSB14 - Teacher A"
        plan = service._build_discovery_plan(
            group_names=[group],
            bcnb_data=[
                {"ma_lop": "VT-JSB14", "giao_vien": "A", "ngay_hoc": "11/08/2026", "buoi_so": "12"}
            ],
            ignored_groups=[],
            existing_groups=[],
            bcnb_week_plan={
                "latest_week": {"week": 33, "year": 2026},
                "required_week": {"week": 32, "year": 2026},
                "selected_weeks": [
                    {"week": 32, "year": 2026},
                    {"week": 33, "year": 2026},
                ],
                "latest_data": [
                    {"ma_lop": "VT-JSB14", "giao_vien": "A", "ngay_hoc": "11/08/2026", "ngay_hoc_iso": "2026-08-11", "buoi_so": "12"},
                    {"ma_lop": "VT-JSB14", "giao_vien": "A", "ngay_hoc": "20/08/2026", "ngay_hoc_iso": "2026-08-20", "buoi_so": "13"},
                ],
                "required_data": [
                    {"ma_lop": "VT-JSB14", "giao_vien": "A", "ngay_hoc": "04/08/2026", "buoi_so": "11"}
                ],
            },
            now=datetime(2026, 8, 15, 9, 0, tzinfo=BUSINESS_TIMEZONE),
        )
        self.assertEqual(
            {(target["week"], target["year"], target["lesson"]) for target in plan["scan_targets"]},
            {(32, 2026, "11"), (33, 2026, "12")},
        )
        target = next(item for item in plan["scan_targets"] if item["lesson"] == "12")
        self.assertEqual(target["class_date_iso"], "2026-08-11")
        self.assertEqual(target["week_source"], "BCNB_SERVER")

    def test_bcnb_zalo_coverage_reports_missing_ambiguous_and_transition(self):
        week_plan = {
            "latest_week": {"week": 33, "year": 2026},
            "required_week": {"week": 32, "year": 2026},
            "selected_weeks": [
                {"week": 32, "year": 2026},
                {"week": 33, "year": 2026},
            ],
            "latest_data": [
                {"ma_lop": "VT-C4K-GA01", "giao_vien": "A", "ngay_hoc": "14/08/2026", "ngay_hoc_iso": "2026-08-14", "buoi_so": "8"},
                {"ma_lop": "VT-C4K-GA02", "giao_vien": "B", "ngay_hoc": "14/08/2026", "ngay_hoc_iso": "2026-08-14", "buoi_so": "8"},
                {"ma_lop": "VT-C4K-PTI09", "giao_vien": "C", "ngay_hoc": "15/08/2026", "ngay_hoc_iso": "2026-08-15", "buoi_so": "8"},
                {"ma_lop": "HCM-C4K-PTI09", "giao_vien": "D", "ngay_hoc": "15/08/2026", "ngay_hoc_iso": "2026-08-15", "buoi_so": "8"},
                {"ma_lop": "VT-C4K-SA03", "giao_vien": "E", "ngay_hoc": "16/08/2026", "ngay_hoc_iso": "2026-08-16", "buoi_so": "8"},
            ],
            "required_data": [
                {"ma_lop": "VT-C4K-GA01", "giao_vien": "A", "ngay_hoc": "07/08/2026", "ngay_hoc_iso": "2026-08-07", "buoi_so": "7"},
            ],
        }
        plan = service._build_discovery_plan(
            group_names=[
                "MindX - VT-C4K-GA01",
                "MindX - VT-C4K-GB02",
                "MindX - PTI09",
            ],
            bcnb_data=week_plan["latest_data"],
            ignored_groups=[],
            existing_groups=[],
            bcnb_week_plan=week_plan,
            now=datetime(2026, 8, 17, 9, 0, tzinfo=BUSINESS_TIMEZONE),
        )

        coverage = plan["bcnb_zalo_coverage"]
        by_code = {item["class_code"]: item for item in coverage["records"]}
        self.assertEqual(plan["plan_version"], 4)
        self.assertEqual(by_code["VT-C4K-GA01"]["status"], "MATCHED")
        self.assertEqual(len(by_code["VT-C4K-GA01"]["periods"]), 2)
        self.assertEqual(by_code["VT-C4K-GA02"]["status"], "TRANSITION_REVIEW")
        self.assertEqual(by_code["VT-C4K-PTI09"]["status"], "AMBIGUOUS_ZALO_GROUP")
        self.assertEqual(by_code["HCM-C4K-PTI09"]["status"], "AMBIGUOUS_ZALO_GROUP")
        self.assertEqual(by_code["VT-C4K-SA03"]["status"], "MISSING_ZALO_GROUP")
        self.assertEqual(coverage["matched_count"], 1)
        self.assertEqual(coverage["missing_count"], 1)
        self.assertEqual(coverage["ambiguous_count"], 2)
        self.assertEqual(coverage["transition_review_count"], 1)
        self.assertEqual(
            {target["class_code"] for target in plan["scan_targets"]},
            {"VT-C4K-GA01"},
        )

    def test_scan_plan_defers_same_day_class_until_its_end_time(self):
        group = "MindX -LEGO-VT-KIND-ROB4I01 T6 18H-19H30"
        week_plan = {
            "latest_week": {"week": 33, "year": 2026},
            "required_week": {"week": 32, "year": 2026},
            "selected_weeks": [
                {"week": 32, "year": 2026},
                {"week": 33, "year": 2026},
            ],
            "latest_data": [
                {
                    "ma_lop": "VT-KIND-ROB4I01",
                    "giao_vien": "Lê Thị Dương",
                    "ngay_hoc": "14/08/2026",
                    "ngay_hoc_iso": "2026-08-14",
                    "buoi_so": "2",
                }
            ],
            "required_data": [
                {
                    "ma_lop": "VT-KIND-ROB4I01",
                    "giao_vien": "Lê Thị Dương",
                    "ngay_hoc": "07/08/2026",
                    "ngay_hoc_iso": "2026-08-07",
                    "buoi_so": "1",
                }
            ],
        }
        plan = service._build_discovery_plan(
            group_names=[group],
            bcnb_data=week_plan["latest_data"],
            ignored_groups=[],
            existing_groups=[],
            bcnb_week_plan=week_plan,
            now=datetime(2026, 8, 14, 16, 5, tzinfo=BUSINESS_TIMEZONE),
        )

        self.assertEqual(
            {(target["week"], target["lesson"]) for target in plan["scan_targets"]},
            {(32, "1")},
        )
        self.assertEqual(
            {(target["week"], target["lesson"]) for target in plan["deferred_targets"]},
            {(33, "2")},
        )

    async def test_success_uses_gateway_persists_plan_and_releases_lock(self):
        browser = FakeBrowserGateway()
        runtime = self.runtime(browser)
        self.group_repo = FakeGroupRepository(
            ignored=["MindX - VT-JSB14"],
            existing=[],
        )
        service.group_repo = self.group_repo
        with (
            patch.object(
                service,
                "_collect_bcnb_week_plan",
                AsyncMock(
                    return_value={
                        "latest_week": {"week": 33, "year": 2026},
                        "required_week": {"week": 32, "year": 2026},
                        "selected_weeks": [
                            {"week": 32, "year": 2026},
                            {"week": 33, "year": 2026},
                        ],
                        "latest_data": [
                            {"ma_lop": "VT-JSB14", "giao_vien": "A", "ngay_hoc": "T2", "buoi_so": "12"},
                            {"ma_lop": "VT-C4K", "giao_vien": "B", "ngay_hoc": "T3", "buoi_so": "12"},
                        ],
                        "required_data": [
                            {"ma_lop": "VT-JSB14", "giao_vien": "A", "ngay_hoc": "T2", "buoi_so": "11"},
                            {"ma_lop": "VT-C4K", "giao_vien": "B", "ngay_hoc": "T3", "buoi_so": "11"},
                        ],
                    }
                ),
            ),
            patch.object(
                service,
                "_collect_zalo_group_names",
                AsyncMock(return_value=["MindX - VT-JSB14", "MindX - VT-C4K"]),
            ),
            patch.object(
                service,
                "_collect_bcnb_class_states",
                AsyncMock(
                    return_value=[
                        {"class_code": "VT-JSB14", "class_status": "RUNNING"},
                        {"class_code": "VT-C4K", "class_status": "RUNNING"},
                    ]
                ),
            ),
        ):
            await service.run_auto_discovery(10, runtime=runtime)

        self.assertEqual(browser.enter_count, 1)
        self.assertEqual(browser.exit_count, 1)
        self.assertFalse(runtime.browser_lock.locked())
        self.assertEqual(len(self.group_repo.saved[0]), 2)
        self.assertEqual(self.group_repo.ignored_removed, ["MindX - VT-JSB14"])
        self.assertEqual(self.group_repo.get_scan_groups_calls, 1)
        self.assertEqual(self.group_repo.get_all_groups_calls, 0)
        self.assertEqual(self.job_repo.updates[-1]["status"], "SUCCESS")

    async def test_bcnb_navigation_failure_becomes_actionable_safety_error(self):
        page = MagicMock()
        page.goto = AsyncMock(side_effect=RuntimeError("raw browser detail"))

        with self.assertRaisesRegex(
            service.DiscoverySafetyError,
            "Không thể mở hoặc đọc BCNB",
        ):
            await service._collect_bcnb_week_plan(page, 22)

        self.assertEqual(self.job_repo.cancel_checks, 1)

    async def test_unexpected_zalo_error_fails_job_without_raw_exception(self):
        browser = FakeBrowserGateway()
        runtime = self.runtime(browser)
        with (
            patch.object(
                service,
                "_collect_bcnb_week_plan",
                AsyncMock(
                    return_value={
                        "latest_data": [],
                        "required_data": [],
                        "latest_week": {"week": 33, "year": 2026},
                        "required_week": {"week": 32, "year": 2026},
                        "selected_weeks": [],
                    }
                ),
            ),
            patch.object(
                service,
                "_collect_bcnb_class_states",
                AsyncMock(return_value=None),
            ),
            patch.object(
                service,
                "_collect_zalo_group_names",
                AsyncMock(side_effect=RuntimeError("raw browser detail")),
            ),
        ):
            await service.run_auto_discovery(23, runtime=runtime)

        self.assertEqual(self.job_repo.updates[-1]["status"], "FAILED")
        self.assertIn("danh sách nhóm Zalo", self.job_repo.updates[-1]["message"])
        self.assertNotIn("raw browser detail", self.job_repo.updates[-1]["message"])

    async def test_launch_and_persistence_failures_release_resources(self):
        launch_browser = FakeBrowserGateway(error=RuntimeError("launch failed"))
        launch_runtime = self.runtime(launch_browser)
        with self.assertRaisesRegex(RuntimeError, "launch failed"):
            await service.run_auto_discovery(20, runtime=launch_runtime)
        self.assertFalse(launch_runtime.browser_lock.locked())

        browser = FakeBrowserGateway()
        runtime = self.runtime(browser)
        self.group_repo = FakeGroupRepository(save_error=RuntimeError("db secret"))
        service.group_repo = self.group_repo
        with (
            patch.object(
                service,
                "_collect_bcnb_week_plan",
                AsyncMock(
                    return_value={
                        "latest_week": {"week": 33, "year": 2026},
                        "required_week": {"week": 32, "year": 2026},
                        "selected_weeks": [
                            {"week": 32, "year": 2026},
                            {"week": 33, "year": 2026},
                        ],
                        "latest_data": [
                            {"ma_lop": "VT-JSB14", "giao_vien": "A", "ngay_hoc": "T2", "buoi_so": "12"}
                        ],
                        "required_data": [
                            {"ma_lop": "VT-JSB14", "giao_vien": "A", "ngay_hoc": "T2", "buoi_so": "11"}
                        ],
                    }
                ),
            ),
            patch.object(
                service,
                "_collect_zalo_group_names",
                AsyncMock(return_value=["MindX - VT-JSB14"]),
            ),
            patch.object(
                service,
                "_collect_bcnb_class_states",
                AsyncMock(
                    return_value=[
                        {"class_code": "VT-JSB14", "class_status": "RUNNING"}
                    ]
                ),
            ),
        ):
            await service.run_auto_discovery(21, runtime=runtime)
        self.assertEqual(self.job_repo.updates[-1]["status"], "FAILED")
        self.assertEqual(self.job_repo.updates[-1]["message"], "Lỗi: Không thể ghi Database.")
        self.assertEqual(browser.exit_count, 1)

    async def test_login_bcnb_if_needed_noop_when_not_login_page(self):
        page = MagicMock()
        username_locator = AsyncMock()
        username_locator.count.return_value = 0
        page.locator.return_value.first = username_locator

        await service._login_bcnb_if_needed(page)
        username_locator.fill.assert_not_called()

    async def test_login_bcnb_if_needed_success(self):
        page = MagicMock()
        page.url = "https://teachingmindx.top/check_nhanxet.php"
        page.wait_for_url = AsyncMock()
        page.wait_for_load_state = AsyncMock()

        username_locator = AsyncMock()
        username_locator.count.return_value = 1
        username_locator.is_visible.return_value = True

        password_locator = AsyncMock()
        password_locator.count.return_value = 1

        submit_locator = AsyncMock()
        submit_locator.count.return_value = 1

        remember_locator = AsyncMock()
        remember_locator.count.return_value = 1
        remember_locator.is_checked.return_value = False

        def locator_side_effect(selector):
            mock = MagicMock()
            if "username" in selector:
                mock.first = username_locator
            elif "password" in selector:
                mock.first = password_locator
            elif "submit" in selector:
                mock.first = submit_locator
            elif "remember" in selector:
                mock.first = remember_locator
            else:
                mock.first = AsyncMock()
            return mock

        page.locator.side_effect = locator_side_effect

        await service._login_bcnb_if_needed(page)
        username_locator.fill.assert_called_once()
        password_locator.fill.assert_called_once()
        remember_locator.check.assert_called_once()
        submit_locator.click.assert_called_once()
        page.wait_for_url.assert_called_once()

    async def test_login_bcnb_if_needed_fails_when_still_on_login_page(self):
        page = MagicMock()
        page.url = "https://teachingmindx.top/login.php"
        page.wait_for_url = AsyncMock()
        page.wait_for_load_state = AsyncMock()

        username_locator = AsyncMock()
        username_locator.count.return_value = 1
        username_locator.is_visible.return_value = True

        password_locator = AsyncMock()
        password_locator.count.return_value = 1

        submit_locator = AsyncMock()
        submit_locator.count.return_value = 1

        remember_locator = AsyncMock()
        remember_locator.count.return_value = 0

        def locator_side_effect(selector):
            mock = MagicMock()
            if "username" in selector:
                mock.first = username_locator
            elif "password" in selector:
                mock.first = password_locator
            elif "submit" in selector:
                mock.first = submit_locator
            elif "remember" in selector:
                mock.first = remember_locator
            else:
                mock.first = AsyncMock()
            return mock

        page.locator.side_effect = locator_side_effect

        with self.assertRaises(service.DiscoverySafetyError):
            await service._login_bcnb_if_needed(page)

    async def test_read_bcnb_week_rows_resolves_instructor_by_header_not_position(self):
        class _Cell:
            def __init__(self, text: str):
                self.text = text

            async def inner_text(self) -> str:
                return self.text

        class _Row:
            def __init__(self, values: list[str], *, is_header: bool = False):
                self.cells = [_Cell(value) for value in values]
                self.is_header = is_header

            def locator(self, selector: str):
                row = self

                class _Locator:
                    async def all(self_inner):
                        if selector == "td" and row.is_header:
                            return []
                        return row.cells

                return _Locator()

        header_row = _Row(
            [
                "STT",
                "Mã lớp",
                "Buổi",
                "Ngày học",
                "Giảng viên chính",
                "Trợ giảng",
                "Deadline Zalo",
                "Ghi chú Giảng viên",
            ],
            is_header=True,
        )
        data_row = _Row(
            [
                "1",
                "VT-C4K-SI25",
                "5",
                "28/10/2026",
                "Lê Thị Dương",
                "Trợ giảng A",
                "22:00 29/10/2026",
                "Ghi chú lớp",
            ]
        )

        class _TableRows:
            first = header_row

            async def all(self):
                return [header_row, data_row]

        page = MagicMock()
        page.wait_for_selector = AsyncMock()
        page.locator = MagicMock(
            side_effect=lambda selector: _TableRows()
            if selector == "table tr"
            else MagicMock(first=MagicMock(count=AsyncMock(return_value=0)))
        )

        rows = await service._read_bcnb_week_rows(
            page,
            99,
            week=44,
            year=2026,
            already_selected=True,
        )

        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["ma_lop"], "VT-C4K-SI25")
        self.assertEqual(rows[0]["buoi_so"], "5")
        self.assertEqual(rows[0]["ngay_hoc"], "28/10/2026")
        self.assertEqual(rows[0]["ngay_hoc_iso"], "2026-10-28")
        self.assertEqual(rows[0]["giao_vien"], "Lê Thị Dương")
        self.assertEqual(rows[0]["zalo_deadline"], "22:00 29/10/2026")
        self.assertEqual(rows.skipped_empty, [])

    def test_scan_plan_tracks_dropped_rows_and_exempt_lesson_14_without_zalo_group(self):
        week_plan = {
            "latest_week": {"week": 33, "year": 2026},
            "required_week": {"week": 32, "year": 2026},
            "selected_weeks": [
                {"week": 32, "year": 2026},
                {"week": 33, "year": 2026},
            ],
            "latest_data": [
                {"ma_lop": "VT-C4K-GA01", "giao_vien": "A", "ngay_hoc": "14/08/2026", "ngay_hoc_iso": "2026-08-14", "buoi_so": "8"},
                {"ma_lop": "VT-C4K-GA01", "giao_vien": "A", "ngay_hoc": "14/08/2026", "ngay_hoc_iso": "2026-08-14", "buoi_so": "8"},
                {"ma_lop": "VT-C4K-GA01", "giao_vien": "A", "ngay_hoc": "99/99/2026", "ngay_hoc_iso": "", "buoi_so": "9"},
                {"ma_lop": "VT-C4K-GA02", "giao_vien": "B", "ngay_hoc": "14/08/2026", "ngay_hoc_iso": "2026-08-14", "buoi_so": "8"},
                {"ma_lop": "VT-C4K-PTI09", "giao_vien": "C", "ngay_hoc": "15/08/2026", "ngay_hoc_iso": "2026-08-15", "buoi_so": "8"},
                {"ma_lop": "VT-C4K-SA03", "giao_vien": "E", "ngay_hoc": "16/08/2026", "ngay_hoc_iso": "2026-08-16", "buoi_so": "8"},
                {"ma_lop": "VT-C4K-L14NOZALO", "giao_vien": "F", "ngay_hoc": "16/08/2026", "ngay_hoc_iso": "2026-08-16", "buoi_so": "14"},
            ],
            "required_data": [
                {"ma_lop": "VT-C4K-GA01", "giao_vien": "A", "ngay_hoc": "07/08/2026", "ngay_hoc_iso": "2026-08-07", "buoi_so": "7"},
                {"ma_lop": "VT-C4K-L14ZALO", "giao_vien": "G", "ngay_hoc": "07/08/2026", "ngay_hoc_iso": "2026-08-07", "buoi_so": "Buổi 14"},
            ],
            "skipped_empty": [
                {
                    "week": 33,
                    "year": 2026,
                    "row_index": 9,
                    "class_code": "",
                    "lesson": "5",
                    "class_date": "14/08/2026",
                    "person": "Teacher X",
                    "drop_reason": "SKIPPED_EMPTY_BCNB_ROW",
                }
            ],
        }
        plan = service._build_discovery_plan(
            group_names=[
                "MindX - VT-C4K-GA01",
                "MindX - VT-C4K-GB02",
                "MindX - PTI09 A",
                "MindX - PTI09 B",
                "MindX - VT-C4K-L14ZALO",
            ],
            bcnb_data=week_plan["latest_data"],
            ignored_groups=[],
            existing_groups=[],
            bcnb_week_plan=week_plan,
            now=datetime(2026, 8, 17, 9, 0, tzinfo=BUSINESS_TIMEZONE),
        )

        self.assertEqual(len(plan["exempt_targets"]), 2)
        exempt_by_code = {item["class_code"]: item for item in plan["exempt_targets"]}
        self.assertEqual(exempt_by_code["VT-C4K-L14NOZALO"]["group_name"], "")
        self.assertEqual(exempt_by_code["VT-C4K-L14NOZALO"]["target_kind"], "EXEMPTION")
        self.assertEqual(exempt_by_code["VT-C4K-L14ZALO"]["group_name"], "MindX - VT-C4K-L14ZALO")
        self.assertEqual(plan["exempt_target_count"], 2)

        dropped = plan["dropped_rows"]
        self.assertEqual(dropped["counts"]["transition_review"], 1)
        self.assertEqual(dropped["counts"]["missing_zalo"], 1)
        self.assertEqual(dropped["counts"]["ambiguous_zalo"], 1)
        self.assertEqual(dropped["counts"]["deduped"], 1)
        self.assertEqual(dropped["counts"]["deduped_targets"], 1)
        self.assertEqual(dropped["counts"]["invalid_date"], 1)
        self.assertEqual(dropped["counts"]["skipped_empty"], 1)
        self.assertEqual(dropped["counts"]["total"], 6)
        self.assertEqual(len(dropped["groups"]["deduped_targets"]), 1)
        self.assertEqual(len(dropped["groups"]["invalid_date"]), 1)

        # Exemption-only snapshot without any Zalo group match remains reliable
        from repositories.group_repository import GroupRepository

        exempt_only_week_plan = {
            "latest_week": {"week": 33, "year": 2026},
            "required_week": {"week": 32, "year": 2026},
            "selected_weeks": [
                {"week": 32, "year": 2026},
                {"week": 33, "year": 2026},
            ],
            "latest_data": [
                {
                    "ma_lop": "VT-C4K-L14NOZALO",
                    "giao_vien": "F",
                    "ngay_hoc": "16/08/2026",
                    "ngay_hoc_iso": "2026-08-16",
                    "buoi_so": "14",
                }
            ],
            "required_data": [],
            "skipped_empty": [],
        }
        exempt_only_plan = service._build_discovery_plan(
            group_names=["MindX - Other Unmatched Group"],
            bcnb_data=exempt_only_week_plan["latest_data"],
            ignored_groups=[],
            existing_groups=[{"TenNhom": "MindX - Existing Group", "MaLop": "VT-C4K-GA01"}],
            bcnb_week_plan=exempt_only_week_plan,
            now=datetime(2026, 8, 17, 9, 0, tzinfo=BUSINESS_TIMEZONE),
        )
        self.assertTrue(exempt_only_plan["reliable"])
        self.assertFalse(exempt_only_plan["group_reliable"])
        self.assertEqual(len(exempt_only_plan["exempt_targets"]), 1)
        meta = GroupRepository._snapshot_metadata(exempt_only_plan)
        self.assertTrue(meta["reliable"])
        self.assertFalse(meta["group_reliable"])

    def test_5_8_1_js_transition_same_cohort_and_cross_track_pre_to_arm_requires_review(self):
        week_plan = {
            "latest_week": {"week": 33, "year": 2026},
            "required_week": {"week": 32, "year": 2026},
            "selected_weeks": [
                {"week": 32, "year": 2026},
                {"week": 33, "year": 2026},
            ],
            "latest_data": [
                {
                    "ma_lop": "VT-JSA17",
                    "giao_vien": "GV JS",
                    "ngay_hoc": "29/08/2026",
                    "ngay_hoc_iso": "2026-08-29",
                    "buoi_so": "1",
                },
                {
                    "ma_lop": "VT-ROB-ARMB16",
                    "giao_vien": "GV ROB",
                    "ngay_hoc": "30/08/2026",
                    "ngay_hoc_iso": "2026-08-30",
                    "buoi_so": "1",
                },
            ],
            "required_data": [],
            "skipped_empty": [],
        }
        plan = service._build_discovery_plan(
            group_names=[
                "MindX - VT-JSB17 T7 17h30-19h30",
                "MindX - HN-JSB17 T7 17h30-19h30",
                "MindX - HN-VT-JSB17 T7 17h30-19h30",
                "MindX - HN VT-JSB17 T7 17h30-19h30",
                "HN - JSB17",
                "HN JSB17",
                "MindX - VT-JSA17 T7 17h30-19h30",
                "MindX - VT-ROB-PREI16 CN 09h00-11h00",
            ],
            bcnb_data=week_plan["latest_data"],
            ignored_groups=[],
            existing_groups=[
                {
                    "TenNhom": "MindX - VT-JSB17 T7 17h30-19h30",
                    "MaLop": "VT-JSB17",
                    "CohortKey": "VT-J|S|17",
                },
                {
                    "TenNhom": "MindX - VT-ROB-PREI16 CN 09h00-11h00",
                    "MaLop": "VT-ROB-PREI16",
                    "CohortKey": "VT-ROB|PRE|16",
                },
            ],
            bcnb_week_plan=week_plan,
            now=datetime(2026, 8, 17, 9, 0, tzinfo=BUSINESS_TIMEZONE),
        )
        # JSB17 -> JSA17 shares cohort VT|JS|17 and links VT-JSB17 in lifecycle_aliases
        by_code = {item["MaLop"]: item for item in plan["discovered_groups"]}
        self.assertIn("VT-JSA17", by_code)
        self.assertEqual(
            by_code["VT-JSA17"]["TenNhom"],
            "MindX - VT-JSA17 T7 17h30-19h30",
        )
        self.assertEqual(by_code["VT-JSA17"]["CohortKey"], "VT|JS|17")
        aliases_by_group = {
            item["group_name"]: item for item in plan["lifecycle_aliases"]
        }
        self.assertIn("MindX - VT-JSB17 T7 17h30-19h30", aliases_by_group)
        self.assertEqual(
            aliases_by_group["MindX - VT-JSB17 T7 17h30-19h30"]["cohort_key"],
            "VT|JS|17",
        )
        self.assertEqual(
            aliases_by_group["MindX - VT-JSB17 T7 17h30-19h30"]["class_code"],
            "VT-JSB17",
        )
        # Cross-center HN-JSB17, HN-VT-JSB17, HN VT-JSB17, HN - JSB17, and HN JSB17 must never be aliased to VT|JS|17
        self.assertNotIn("MindX - HN-JSB17 T7 17h30-19h30", aliases_by_group)
        self.assertNotIn("MindX - HN-VT-JSB17 T7 17h30-19h30", aliases_by_group)
        self.assertNotIn("MindX - HN VT-JSB17 T7 17h30-19h30", aliases_by_group)
        self.assertNotIn("HN - JSB17", aliases_by_group)
        self.assertNotIn("HN JSB17", aliases_by_group)
        # Coverage check: if only cross-center groups exist, VT-JSA17 is MISSING_ZALO_GROUP (not TRANSITION_REVIEW)
        cross_center_only_plan = service._build_discovery_plan(
            group_names=[
                "MindX - HN-JSB17 T7 17h30-19h30",
                "MindX - HN-VT-JSB17 T7 17h30-19h30",
                "MindX - HN VT-JSB17 T7 17h30-19h30",
                "HN - JSB17",
                "HN JSB17",
            ],
            bcnb_data=[week_plan["latest_data"][0]],
            ignored_groups=[],
            existing_groups=[],
            bcnb_week_plan={
                **week_plan,
                "latest_data": [week_plan["latest_data"][0]],
            },
            now=datetime(2026, 8, 17, 9, 0, tzinfo=BUSINESS_TIMEZONE),
        )
        cov_by_code = {
            item["class_code"]: item
            for item in cross_center_only_plan["bcnb_zalo_coverage"]["records"]
        }
        self.assertEqual(cov_by_code["VT-JSA17"]["status"], "MISSING_ZALO_GROUP")
        # PREI16 -> ARMB16 is cross-track and must NOT auto-connect or alias
        self.assertNotIn("VT-ROB-ARMB16", by_code)
        self.assertNotIn("MindX - VT-ROB-PREI16 CN 09h00-11h00", aliases_by_group)
        missing_codes = {
            item["class_code"] for item in plan["dropped_rows"]["groups"]["missing_zalo"]
        }
        self.assertIn("VT-ROB-ARMB16", missing_codes)

        # Lesson 13 and Lesson 14 on the same group and date must mark Lesson 13 as same_day_target_ambiguous
        same_day_13_14_plan = service._build_discovery_plan(
            group_names=["MindX - VT-JSA17 T7 17h30-19h30"],
            bcnb_data=[
                {
                    "ma_lop": "VT-JSA17",
                    "giao_vien": "GV JS",
                    "ngay_hoc": "14/08/2026",
                    "ngay_hoc_iso": "2026-08-14",
                    "buoi_so": "13",
                },
                {
                    "ma_lop": "VT-JSA17",
                    "giao_vien": "GV JS",
                    "ngay_hoc": "14/08/2026",
                    "ngay_hoc_iso": "2026-08-14",
                    "buoi_so": "14",
                },
            ],
            ignored_groups=[],
            existing_groups=[],
            bcnb_week_plan={
                "latest_week": {"week": 33, "year": 2026},
                "required_week": {"week": 32, "year": 2026},
                "selected_weeks": [{"week": 33, "year": 2026}],
                "latest_data": [
                    {
                        "ma_lop": "VT-JSA17",
                        "giao_vien": "GV JS",
                        "ngay_hoc": "14/08/2026",
                        "ngay_hoc_iso": "2026-08-14",
                        "buoi_so": "13",
                    },
                    {
                        "ma_lop": "VT-JSA17",
                        "giao_vien": "GV JS",
                        "ngay_hoc": "14/08/2026",
                        "ngay_hoc_iso": "2026-08-14",
                        "buoi_so": "14",
                    },
                ],
                "required_data": [],
            },
            now=datetime(2026, 8, 17, 9, 0, tzinfo=BUSINESS_TIMEZONE),
        )
        self.assertEqual(len(same_day_13_14_plan["scan_targets"]), 1)
        self.assertEqual(len(same_day_13_14_plan["exempt_targets"]), 1)
        self.assertTrue(same_day_13_14_plan["scan_targets"][0].get("same_day_target_ambiguous"))
        self.assertEqual(same_day_13_14_plan["scan_targets"][0].get("same_day_target_count"), 2)

    def test_6_5_2_week_45_and_week_46_lesson_14_deferral_of_future_sessions(self):
        week_plan = {
            "latest_week": {"week": 46, "year": 2026},
            "required_week": {"week": 45, "year": 2026},
            "selected_weeks": [
                {"week": 45, "year": 2026},
                {"week": 46, "year": 2026},
            ],
            "required_data": [
                {
                    "ma_lop": "VT-ROB-ARMB19",
                    "giao_vien": "GV A",
                    "ngay_hoc": "07/11/2026",
                    "ngay_hoc_iso": "2026-11-07",
                    "buoi_so": "14",
                },
                {
                    "ma_lop": "VT-C4K-CSI02",
                    "giao_vien": "GV B",
                    "ngay_hoc": "09/11/2026",
                    "ngay_hoc_iso": "2026-11-09",
                    "buoi_so": "14",
                },
            ],
            "latest_data": [
                {
                    "ma_lop": "VT-C4K-GB42-HB",
                    "giao_vien": "GV C",
                    "ngay_hoc": "11/11/2026",
                    "ngay_hoc_iso": "2026-11-11",
                    "buoi_so": "14",
                },
                {
                    "ma_lop": "VT-C4K-GI32",
                    "giao_vien": "GV D",
                    "ngay_hoc": "13/11/2026",
                    "ngay_hoc_iso": "2026-11-13",
                    "buoi_so": "14",
                },
                {
                    "ma_lop": "VT-ROB-ARMI12",
                    "giao_vien": "GV E",
                    "ngay_hoc": "13/11/2026",
                    "ngay_hoc_iso": "2026-11-13",
                    "buoi_so": "14",
                },
                {
                    "ma_lop": "VT-ROB-PREI15",
                    "giao_vien": "GV F",
                    "ngay_hoc": "15/11/2026",
                    "ngay_hoc_iso": "2026-11-15",
                    "buoi_so": "14",
                },
                {
                    "ma_lop": "VT-ROB-SEMI10",
                    "giao_vien": "GV G",
                    "ngay_hoc": "15/11/2026",
                    "ngay_hoc_iso": "2026-11-15",
                    "buoi_so": "14",
                },
                {
                    "ma_lop": "VT-C4K-GB37",
                    "giao_vien": "GV H",
                    "ngay_hoc": "15/11/2026",
                    "ngay_hoc_iso": "2026-11-15",
                    "buoi_so": "14",
                },
            ],
        }
        plan = service._build_discovery_plan(
            group_names=["MindX - VT-C4K-GB42-HB"],
            bcnb_data=week_plan["latest_data"],
            ignored_groups=[],
            existing_groups=[],
            bcnb_week_plan=week_plan,
            now=datetime(2026, 11, 12, 10, 0, tzinfo=BUSINESS_TIMEZONE),
        )
        exempt_codes = [item["class_code"] for item in plan["exempt_targets"]]
        deferred_codes = [item["class_code"] for item in plan["deferred_targets"]]
        self.assertEqual(
            set(exempt_codes),
            {"VT-ROB-ARMB19", "VT-C4K-CSI02", "VT-C4K-GB42-HB"},
        )
        self.assertEqual(
            set(deferred_codes),
            {
                "VT-C4K-GI32",
                "VT-ROB-ARMI12",
                "VT-ROB-PREI15",
                "VT-ROB-SEMI10",
                "VT-C4K-GB37",
            },
        )
        for item in plan["deferred_targets"]:
            self.assertEqual(item.get("target_kind"), "EXEMPTION")
            self.assertEqual(
                item.get("deferred_reason"),
                "DEFERRED_FUTURE_CLASS_DATE",
            )

    async def test_build_grouped_url_and_read_bcnb_week_rows_teaching_2026_12(self):
        from urllib.parse import parse_qs, urlsplit
        from services.zalo_discovery_collection import (
            GROUPED_CLASS_STATUS_PER_PAGE,
            build_grouped_class_status_url,
            is_grouped_class_status_url,
        )

        grouped_url = build_grouped_class_status_url(
            "https://bcnb.example.test/hocsinh.php?datatable=students",
            page=2,
            per_page=500,
        )
        self.assertTrue(is_grouped_class_status_url(grouped_url))
        self.assertFalse(
            is_grouped_class_status_url("https://bcnb.example.test/hocsinh.php?datatable=students")
        )
        q = parse_qs(urlsplit(grouped_url).query)
        self.assertEqual(q["get_classes_grouped"], ["1"])
        self.assertEqual(q["class_status"], ["all"])
        self.assertEqual(q["page"], ["2"])
        self.assertEqual(q["per_page"], [str(GROUPED_CLASS_STATUS_PER_PAGE)])

        headers = [
            "#", "Mã lớp / Khối", "Buổi", "Giảng viên & Trợ giảng",
            "ĐD LMS", "Deadline Zalo", "NX Zalo", "Deadline LMS",
            "NX LMS", "Mô tả vấn đề (QC)", "Ghi chú Giảng viên",
            "Tình trạng", "Thao tác",
        ]

        class _Cell13:
            def __init__(self, text, *, link=None, badge=None, attrs=None):
                self._text = text
                self._link = link
                self._badge = badge
                self._attrs = attrs or {}

            async def inner_text(self):
                return self._text

            async def get_attribute(self, name):
                return self._attrs.get(name)

            def locator(self, selector):
                cell = self

                class _Loc:
                    @property
                    def first(self_inner):
                        return self_inner

                    async def count(self_inner):
                        if "cnx-class-link" in selector and cell._link:
                            return 1
                        if "cs-badge" in selector and cell._badge:
                            return 1
                        return 0

                    async def inner_text(self_inner):
                        if "cnx-class-link" in selector and cell._link:
                            return cell._link
                        if "cs-badge" in selector and cell._badge:
                            return cell._badge
                        return ""

                return _Loc()

        class _Row13:
            def __init__(self, cells, attrs=None, *, is_header=False):
                self._cells = cells
                self._attrs = attrs or {}
                self._is_header = is_header

            async def get_attribute(self, name):
                return self._attrs.get(name)

            def locator(self, selector):
                cells = [] if (self._is_header and selector == "td") else self._cells

                class _Cells:
                    async def all(self_inner):
                        return cells

                return _Cells()

        header_row = _Row13([_Cell13(h) for h in headers], is_header=True)
        data_row = _Row13(
            [
                _Cell13("1"),
                _Cell13("VT-ROB-ARMA15\nRobotics\n4 HS", link="VT-ROB-ARMA15", badge="Robotics"),
                _Cell13("B14\n02/01"),
                _Cell13("LEC\nTa Minh Hoang\nTA\nTrần Văn B"),
                _Cell13("4/4"),
                _Cell13("20:00 05/01/2027"),
                _Cell13(""),
                _Cell13("20:00 05/01/2027"),
                _Cell13(""),
                _Cell13("+ Ghi chú QC", attrs={"data-note-type": "checker", "data-current-note": '""'}),
                _Cell13("+ GV giải trình", attrs={"data-note-type": "teacher", "data-current-note": '""'}),
                _Cell13("Chưa kiểm tra"),
                _Cell13(""),
            ],
            {
                "data-session-id": "9012",
                "data-class-code": "vt-rob-arma15",
                "data-session-num": "14",
                "data-block": "Robotics",
            },
        )

        class _Page13:
            async def wait_for_selector(self, _sel, **_kw):
                return None

            def locator(self, selector):
                if selector == ".swal2-container:visible":
                    class _Empty:
                        @property
                        def first(self_inner):
                            return self_inner

                        async def count(self_inner):
                            return 0

                    return _Empty()
                if selector != "table tr":
                    raise AssertionError(selector)

                class _Rows:
                    first = header_row

                    async def all(self_inner):
                        return [header_row, data_row]

                return _Rows()

        with patch.object(service.asyncio, "sleep", AsyncMock()):
            rows = await service._read_bcnb_week_rows(
                _Page13(), 77, week=53, year=2026, already_selected=True
            )
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["ma_lop"], "VT-ROB-ARMA15")
        self.assertEqual(rows[0]["buoi_so"], "14")
        self.assertEqual(rows[0]["ngay_hoc"], "02/01/2027")
        self.assertEqual(rows[0]["ngay_hoc_iso"], "2027-01-02")
        self.assertEqual(rows[0]["giao_vien"], "Ta Minh Hoang")
        self.assertEqual(rows[0]["khoi"], "Robotics")
        self.assertEqual(rows[0]["instructor_note"], "")

        # Malformed merged Buoi cells ("07/12" date-only or "B0\n07/12") must route to skipped_empty
        bad_row_date_only = _Row13(
            [
                _Cell13("2"),
                _Cell13("VT-ROB-ARMA16\nRobotics", link="VT-ROB-ARMA16", badge="Robotics"),
                _Cell13("07/12"),
                _Cell13("LEC\nGV B"),
                _Cell13("4/4"),
                _Cell13("20:00 05/01/2027"),
                _Cell13(""),
                _Cell13("20:00 05/01/2027"),
                _Cell13(""),
                _Cell13("+ Ghi chú QC"),
                _Cell13("+ GV giải trình"),
                _Cell13("Chưa kiểm tra"),
                _Cell13(""),
            ],
            {"data-class-code": "VT-ROB-ARMA16"},
        )
        bad_row_zero = _Row13(
            [
                _Cell13("3"),
                _Cell13("VT-ROB-ARMA17\nRobotics", link="VT-ROB-ARMA17", badge="Robotics"),
                _Cell13("B0\n07/12"),
                _Cell13("LEC\nGV C"),
                _Cell13("4/4"),
                _Cell13("20:00 05/01/2027"),
                _Cell13(""),
                _Cell13("20:00 05/01/2027"),
                _Cell13(""),
                _Cell13("+ Ghi chú QC"),
                _Cell13("+ GV giải trình"),
                _Cell13("Chưa kiểm tra"),
                _Cell13(""),
            ],
            {"data-class-code": "VT-ROB-ARMA17"},
        )

        class _Page13Bad(_Page13):
            def locator(self, selector):
                if selector == "table tr":
                    class _BadRows:
                        first = header_row

                        async def all(self_inner):
                            return [header_row, data_row, bad_row_date_only, bad_row_zero]

                    return _BadRows()
                return super().locator(selector)

        with patch.object(service.asyncio, "sleep", AsyncMock()):
            mixed_rows = await service._read_bcnb_week_rows(
                _Page13Bad(), 78, week=53, year=2026, already_selected=True
            )
        self.assertEqual(len(mixed_rows), 1)
        self.assertEqual(len(mixed_rows.skipped_empty), 2)
        self.assertEqual(
            {item["ma_lop"] for item in mixed_rows.skipped_empty},
            {"VT-ROB-ARMA16", "VT-ROB-ARMA17"},
        )
        self.assertTrue(all(item["buoi_so"] == "" for item in mixed_rows.skipped_empty))

    async def test_collect_grouped_js_fail_closed_validation_cases(self):
        import json as _json
        import subprocess as _subprocess

        captured = {}

        class _CapturePage:
            async def evaluate(self, script, arg):
                captured["script"] = script
                captured["arg"] = arg
                return {
                    "mode": "grouped",
                    "body_size_bytes": 100,
                    "received_count": 1,
                    "valid_row_count": 1,
                    "total_count": 1,
                    "rows": [{"class_code": "VT-A01", "class_status": "RUNNING"}],
                }

        with patch.object(
            service.Config,
            "BCNB_CLASS_STATUS_URL",
            "https://bcnb.example.test/hocsinh.php?get_classes_grouped=1",
        ):
            await service._collect_bcnb_class_states(_CapturePage(), 79)
        js_fn = captured["script"]
        base_arg = dict(captured["arg"])
        base_arg["groupedBaseUrl"] = "/hocsinh.php?get_classes_grouped=1"

        def _run_case(responses):
            harness = f"""
const fn = {js_fn};
const responses = {_json.dumps(responses)};
let idx = 0;
global.window = {{ location: {{ href: 'https://bcnb.example.test/check_nhanxet.php' }} }};
global.fetch = async (_url) => {{
  const spec = responses[idx++] || responses[responses.length - 1];
  const bytes = Buffer.from(spec.body, 'utf-8');
  let sent = false;
  return {{
    ok: spec.ok !== false,
    status: spec.status || 200,
    headers: {{ get: (k) => k.toLowerCase() === 'content-type' ? (spec.ct || 'application/json') : null }},
    body: {{
      getReader: () => ({{
        read: async () => sent ? {{ done: true, value: undefined }} : ((sent = true), {{ done: false, value: new Uint8Array(bytes) }}),
        cancel: async () => {{}},
      }}),
    }},
  }};
}};
fn({_json.dumps(base_arg)})
  .then(res => console.log('OK:' + JSON.stringify(res)))
  .catch(err => console.log('ERR:' + err.message));
"""
            proc = _subprocess.run(
                ["node", "-e", harness],
                capture_output=True,
                text=True,
                check=True,
                timeout=15,
            )
            return proc.stdout.strip()

        # 1) Relative URL + valid grouped payload + explicit null status -> UNKNOWN
        ok_out = _run_case([
            {
                "body": _json.dumps({
                    "success": True,
                    "classes": [{"id": 10, "class_code": "VT-A01", "status": None}],
                    "pagination": {"page": 1, "total_pages": 1, "total_classes": 1},
                })
            }
        ])
        self.assertTrue(ok_out.startswith("OK:"), ok_out)
        self.assertEqual(
            _json.loads(ok_out[3:])["rows"],
            [{"class_code": "VT-A01", "class_status": "UNKNOWN"}],
        )

        # 2) Missing both status and class_status -> INVALID_CLASS_STATUS_ROW
        self.assertEqual(
            _run_case([
                {
                    "body": _json.dumps({
                        "success": True,
                        "classes": [{"id": 10, "class_code": "VT-A01"}],
                        "pagination": {"page": 1, "total_pages": 1, "total_classes": 1},
                    })
                }
            ]),
            "ERR:INVALID_CLASS_STATUS_ROW",
        )

        # 3) Conflicting status vs class_status -> INVALID_CLASS_STATUS_ROW
        self.assertEqual(
            _run_case([
                {
                    "body": _json.dumps({
                        "success": True,
                        "classes": [{"id": 10, "class_code": "VT-A01", "status": "Running", "class_status": "Finished"}],
                        "pagination": {"page": 1, "total_pages": 1, "total_classes": 1},
                    })
                }
            ]),
            "ERR:INVALID_CLASS_STATUS_ROW",
        )

        # 4) Same id across different class_codes -> INCOMPLETE_CLASS_STATUS_PAYLOAD
        self.assertEqual(
            _run_case([
                {
                    "body": _json.dumps({
                        "success": True,
                        "classes": [
                            {"id": 10, "class_code": "VT-A01", "status": "Running"},
                            {"id": 10, "class_code": "VT-B02", "status": "Running"},
                        ],
                        "pagination": {"page": 1, "total_pages": 1, "total_classes": 2},
                    })
                }
            ]),
            "ERR:INCOMPLETE_CLASS_STATUS_PAYLOAD",
        )

        # 5) Mixed id + null id for same class_code -> INCOMPLETE_CLASS_STATUS_PAYLOAD
        self.assertEqual(
            _run_case([
                {
                    "body": _json.dumps({
                        "success": True,
                        "classes": [
                            {"id": 10, "class_code": "VT-A01", "status": "Running"},
                            {"id": None, "class_code": "VT-A01", "status": "Finished"},
                        ],
                        "pagination": {"page": 1, "total_pages": 1, "total_classes": 2},
                    })
                }
            ]),
            "ERR:INCOMPLETE_CLASS_STATUS_PAYLOAD",
        )

        # 6) Non-primitive/boolean/blank id -> INVALID_CLASS_STATUS_ROW
        for bad_id in ({}, [], True, "   "):
            self.assertEqual(
                _run_case([
                    {
                        "body": _json.dumps({
                            "success": True,
                            "classes": [{"id": bad_id, "class_code": "VT-A01", "status": "Running"}],
                            "pagination": {"page": 1, "total_pages": 1, "total_classes": 1},
                        })
                    }
                ]),
                "ERR:INVALID_CLASS_STATUS_ROW",
            )

        # 7) Boolean pagination values must be rejected
        self.assertEqual(
            _run_case([
                {
                    "body": _json.dumps({
                        "success": True,
                        "classes": [{"id": 10, "class_code": "VT-A01", "status": "Running"}],
                        "pagination": {"page": True, "total_pages": True, "total_classes": True},
                    })
                }
            ]),
            "ERR:INCOMPLETE_CLASS_STATUS_PAYLOAD",
        )


if __name__ == "__main__":
    unittest.main()
