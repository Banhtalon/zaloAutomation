from datetime import datetime, timedelta
import os
import tempfile
import unittest

from services.zalo_evidence import (
    HISTORY_BOUNDARY_SOURCE_ZALO_WEB_CUTOFF,
    INSUFFICIENT_EVIDENCE,
    LESSON_14_EXEMPTION,
    NOT_FOUND_VERIFIED,
    SUBMITTED_VERIFIED,
    apply_lesson_14_exemption,
    build_image_evidence,
    build_scan_result,
    get_evidence_reference,
)


class ZaloEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 7, 29, 16, 0)
        self.base = {
            "group": "MindX - VT-C4K-PTI09",
            "person": "Teacher",
            "actual_group_name": "MindX - VT-C4K-PTI09",
            "scanned_at": self.now,
            "messages_checked": 25,
            "classifier_result": {"report_found": False, "evaluated_messages": 25},
            "required_window_start": self.now - timedelta(days=10),
            "required_window_end": self.now,
            "oldest_message_date": self.now - timedelta(days=11),
            "newest_message_date": self.now,
            "images": {
                "report": None,
                "latest": {"path": "/latest.png", "sha256": "A"},
                "oldest": {
                    "path": "/oldest.png",
                    "sha256": "B",
                    "ui_date_text": "18/07/2026",
                },
                "oldest_message": {
                    "path": "/oldest-message.png",
                    "sha256": "C",
                },
            },
            "report_found": False,
        }

    def test_not_found_requires_complete_window_and_two_images(self):
        result = build_scan_result(**self.base)
        self.assertEqual(result["evidence_state"], NOT_FOUND_VERIFIED)
        self.assertIn("Chưa tìm thấy", result["status"])
        self.assertEqual(result["evidence"]["messages_checked"], 25)

    def test_incomplete_window_fails_closed(self):
        payload = dict(self.base)
        payload["oldest_message_date"] = self.now - timedelta(days=7)
        result = build_scan_result(**payload)
        self.assertEqual(result["evidence_state"], INSUFFICIENT_EVIDENCE)
        self.assertIn("Chưa tải đủ", result["status_detail"])

    def test_missing_negative_image_fails_closed(self):
        payload = dict(self.base)
        payload["images"] = dict(self.base["images"], oldest=None)
        result = build_scan_result(**payload)
        self.assertEqual(result["evidence_state"], INSUFFICIENT_EVIDENCE)
        self.assertIn("mốc tin nhắn cũ nhất", result["status_detail"])

    def test_oldest_image_without_ui_date_separator_fails_closed(self):
        payload = dict(self.base)
        payload["images"] = dict(
            self.base["images"],
            oldest={"path": "/oldest.png", "sha256": "B"},
        )
        result = build_scan_result(**payload)
        self.assertEqual(result["evidence_state"], INSUFFICIENT_EVIDENCE)
        self.assertIn("separator ngày", result["status_detail"])

    def test_ambiguous_undated_candidate_fails_closed(self):
        payload = dict(self.base)
        payload["extra_reasons"] = [
            "Có tin nhắn giống báo cáo nhưng không đọc được ngày gửi."
        ]
        result = build_scan_result(**payload)
        self.assertEqual(result["evidence_state"], INSUFFICIENT_EVIDENCE)
        self.assertIn("không đọc được ngày", result["status_detail"])

    def test_reversed_date_boundaries_fail_closed(self):
        payload = dict(self.base)
        payload["oldest_message_date"] = self.now
        payload["newest_message_date"] = self.now - timedelta(days=1)
        result = build_scan_result(**payload)
        self.assertEqual(result["evidence_state"], INSUFFICIENT_EVIDENCE)
        self.assertIn("Thứ tự mốc ngày", result["status_detail"])

    def test_submitted_requires_report_image(self):
        payload = dict(self.base)
        payload.update(
            report_found=True,
            report_detail="Nộp đúng hạn",
            submitted_for_bcnb=True,
            classifier_result={"report_found": True, "evaluated_messages": 3},
            images={
                "report": {"path": "/report.png", "sha256": "C"},
                "latest": None,
                "oldest": None,
            },
        )
        result = build_scan_result(**payload)
        self.assertEqual(result["evidence_state"], SUBMITTED_VERIFIED)
        self.assertTrue(result["submitted_for_bcnb"])

        payload["images"] = {"report": None, "latest": None, "oldest": None}
        result = build_scan_result(**payload)
        self.assertEqual(result["evidence_state"], INSUFFICIENT_EVIDENCE)
        self.assertFalse(result["submitted_for_bcnb"])

    def test_image_evidence_contains_sha256(self):
        with tempfile.TemporaryDirectory() as root:
            path = os.path.join(root, "proof.png")
            with open(path, "wb") as image:
                image.write(b"proof")
            evidence = build_image_evidence("/proof.png", path)
        self.assertIsNotNone(evidence)
        self.assertEqual(len(evidence["sha256"]), 64)

    def test_lesson_14_exemption_has_explicit_auditable_evidence(self):
        result = build_scan_result(**self.base)
        exempted = apply_lesson_14_exemption(
            result,
            class_code="VT-C4K-PTI08",
            applied_at=datetime.fromisoformat("2026-07-29T20:00:00+07:00"),
        )

        self.assertIs(exempted, result)
        self.assertEqual(exempted["evidence_state"], LESSON_14_EXEMPTION)
        self.assertTrue(exempted["submitted_for_bcnb"])
        self.assertEqual(
            exempted["evidence"]["business_rule"]["decision"],
            LESSON_14_EXEMPTION,
        )
        self.assertEqual(
            exempted["evidence"]["business_rule"]["source_evidence_state"],
            NOT_FOUND_VERIFIED,
        )
        self.assertEqual(
            exempted["evidence"]["business_rule"]["applied_at"],
            "2026-07-29T13:00:00+00:00",
        )

    def test_evidence_reference_returns_path_and_matching_sha(self):
        result = build_scan_result(**self.base)
        self.assertEqual(
            get_evidence_reference(result),
            ("/latest.png", "A"),
        )

    def test_lesson_14_without_zalo_match_still_has_complete_business_rule(self):
        exempted = apply_lesson_14_exemption(
            None,
            class_code="VT-C4K-PTI08",
            applied_at=datetime.fromisoformat("2026-07-29T20:00:00+07:00"),
        )
        self.assertEqual(exempted["evidence_state"], LESSON_14_EXEMPTION)
        self.assertTrue(exempted["submitted_for_bcnb"])
        self.assertEqual(
            exempted["evidence"]["classifier_result"]["decision"],
            LESSON_14_EXEMPTION,
        )
        self.assertEqual(
            exempted["evidence"]["business_rule"]["class_code"],
            "VT-C4K-PTI08",
        )
        self.assertEqual(get_evidence_reference(exempted), (None, None))

    def test_verified_history_boundary_satisfies_window_and_persists_metadata(self):
        payload = dict(self.base)
        payload["required_window_start"] = datetime(2026, 11, 26, 0, 0)
        payload["required_window_end"] = datetime(2026, 11, 30, 12, 0)
        payload["oldest_message_date"] = datetime(2026, 11, 27, 0, 0)
        payload["newest_message_date"] = datetime(2026, 11, 30, 0, 0)
        payload["history_boundary_date"] = datetime(2026, 11, 16, 0, 0)
        payload["history_boundary_source"] = HISTORY_BOUNDARY_SOURCE_ZALO_WEB_CUTOFF

        result = build_scan_result(**payload)
        self.assertEqual(result["evidence_state"], NOT_FOUND_VERIFIED)
        self.assertEqual(result["evidence"]["history_boundary_date"], "2026-11-16")
        self.assertEqual(
            result["evidence"]["history_boundary_source"],
            HISTORY_BOUNDARY_SOURCE_ZALO_WEB_CUTOFF,
        )

    def test_history_boundary_after_required_window_start_still_fails_closed(self):
        payload = dict(self.base)
        payload["required_window_start"] = datetime(2026, 11, 3, 0, 0)
        payload["required_window_end"] = datetime(2026, 11, 30, 12, 0)
        payload["oldest_message_date"] = datetime(2026, 11, 21, 0, 0)
        payload["newest_message_date"] = datetime(2026, 11, 30, 0, 0)
        payload["history_boundary_date"] = datetime(2026, 11, 16, 0, 0)
        payload["history_boundary_source"] = HISTORY_BOUNDARY_SOURCE_ZALO_WEB_CUTOFF

        result = build_scan_result(**payload)
        self.assertEqual(result["evidence_state"], INSUFFICIENT_EVIDENCE)
        self.assertIn("Chưa tải đủ", result["status_detail"])
        self.assertEqual(result["evidence"]["history_boundary_date"], "2026-11-16")
        self.assertEqual(
            result["evidence"]["history_boundary_source"],
            HISTORY_BOUNDARY_SOURCE_ZALO_WEB_CUTOFF,
        )

    def test_unallowlisted_or_inconsistent_history_boundary_fails_closed(self):
        base_payload = dict(self.base)
        base_payload["required_window_start"] = datetime(2026, 11, 26, 0, 0)
        base_payload["required_window_end"] = datetime(2026, 11, 30, 12, 0)
        base_payload["oldest_message_date"] = datetime(2026, 11, 27, 0, 0)
        base_payload["newest_message_date"] = datetime(2026, 11, 30, 0, 0)

        # 1. Unallowlisted source
        bad_source = build_scan_result(
            **base_payload,
            history_boundary_date=datetime(2026, 11, 16, 0, 0),
            history_boundary_source="untrusted_source",
        )
        self.assertEqual(bad_source["evidence_state"], INSUFFICIENT_EVIDENCE)
        self.assertIn("Chưa tải đủ", bad_source["status_detail"])
        self.assertIsNone(bad_source["evidence"]["history_boundary_date"])
        self.assertIsNone(bad_source["evidence"]["history_boundary_source"])

        # 2. Boundary after oldest_message_date
        after_oldest = build_scan_result(
            **base_payload,
            history_boundary_date=datetime(2026, 11, 28, 0, 0),
            history_boundary_source=HISTORY_BOUNDARY_SOURCE_ZALO_WEB_CUTOFF,
        )
        self.assertEqual(after_oldest["evidence_state"], INSUFFICIENT_EVIDENCE)
        self.assertIsNone(after_oldest["evidence"]["history_boundary_date"])
        self.assertIsNone(after_oldest["evidence"]["history_boundary_source"])

        # 3. Boundary after required_window_end
        after_end_payload = dict(
            base_payload,
            oldest_message_date=datetime(2026, 12, 2, 0, 0),
            newest_message_date=datetime(2026, 12, 2, 0, 0),
            history_boundary_date=datetime(2026, 12, 1, 0, 0),
            history_boundary_source=HISTORY_BOUNDARY_SOURCE_ZALO_WEB_CUTOFF,
        )
        after_end = build_scan_result(**after_end_payload)
        self.assertEqual(after_end["evidence_state"], INSUFFICIENT_EVIDENCE)
        self.assertIsNone(after_end["evidence"]["history_boundary_date"])
        self.assertIsNone(after_end["evidence"]["history_boundary_source"])

        # 4. Missing source (None)
        missing_source = build_scan_result(
            **base_payload,
            history_boundary_date=datetime(2026, 11, 16, 0, 0),
            history_boundary_source=None,
        )
        self.assertEqual(missing_source["evidence_state"], INSUFFICIENT_EVIDENCE)
        self.assertIsNone(missing_source["evidence"]["history_boundary_date"])

    def test_verified_history_boundary_still_enforces_other_negative_invariants(self):
        base_payload = dict(self.base)
        base_payload["required_window_start"] = datetime(2026, 11, 26, 0, 0)
        base_payload["required_window_end"] = datetime(2026, 11, 30, 12, 0)
        base_payload["oldest_message_date"] = datetime(2026, 11, 27, 0, 0)
        base_payload["newest_message_date"] = datetime(2026, 11, 30, 0, 0)
        base_payload["history_boundary_date"] = datetime(2026, 11, 16, 0, 0)
        base_payload["history_boundary_source"] = HISTORY_BOUNDARY_SOURCE_ZALO_WEB_CUTOFF

        # Missing oldest image
        no_oldest = dict(base_payload, images=dict(self.base["images"], oldest=None))
        self.assertEqual(build_scan_result(**no_oldest)["evidence_state"], INSUFFICIENT_EVIDENCE)

        # Missing ui_date_text on oldest image
        no_ui_date = dict(
            base_payload,
            images=dict(self.base["images"], oldest={"path": "/oldest.png", "sha256": "B"}),
        )
        self.assertEqual(build_scan_result(**no_ui_date)["evidence_state"], INSUFFICIENT_EVIDENCE)

        # Missing latest image
        no_latest = dict(base_payload, images=dict(self.base["images"], latest=None))
        self.assertEqual(build_scan_result(**no_latest)["evidence_state"], INSUFFICIENT_EVIDENCE)

        # Unresolved date candidate
        unresolved = dict(
            base_payload,
            classifier_result={
                "report_found": False,
                "evaluated_messages": 25,
                "candidates": [{"decision": "TARGET_SESSION_AMBIGUOUS"}],
            },
        )
        self.assertEqual(build_scan_result(**unresolved)["evidence_state"], INSUFFICIENT_EVIDENCE)


if __name__ == "__main__":
    unittest.main()
