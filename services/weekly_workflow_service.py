"""Server-side weekly workflow coordinator and smart First-Scan / Rescan-Failed planner.

Implements the approved 2-button weekly flow (Phương án A):
  1. Plan & Tick LMS: ZALO_DISCOVERY -> LMS_ANALYSIS -> LMS_AUTOMATION (auto-confirm via
     standard one-time lms_confirmations + digest verification, fail-closed on blocking issues).
  2. Smart Scan: Inspects the latest required_week weekly summary for the active execution_mode
     and chooses FULL_FIRST_SCAN (first run), RESCAN_FAILED (all is_failed + newly eligible
     unscanned targets with cross-snapshot baseline linking), or ALL_CLEAR (0 targets left).
"""

from __future__ import annotations

import asyncio
import contextlib
from copy import deepcopy
import inspect
import json
import re
from typing import Any
import uuid

from core.time_utils import now_business, now_utc, utc_iso
from db.database import database_context
from logger_utils import log_context, log_message, use_log_manager
from repositories.audit_repository import (
    BCNB_AUDIT_ACTION_TYPES,
    count_unresolved_audits,
)
from repositories.job_repository import (
    JobNotFoundError,
    JobStateError,
    TERMINAL_STATUSES,
)
from repositories.lms_repository import ConfirmationError
from repositories.report_repository import WeeklySummaryError
from repositories.zalo_batch_repository import canonical_target_key
from services.lms_plan import compute_plan_digest
from services.report_status import (
    CATEGORY_NOT_SCANNED,
    normalize_class_code,
    normalize_lesson_number,
    validate_two_week_plan,
)


WORKFLOW_KIND_PLAN_AND_LMS = "PLAN_AND_LMS"
WORKFLOW_TERMINAL_STATUSES = frozenset(
    {"SUCCESS", "PARTIAL_SUCCESS", "FAILED", "CANCELLED"}
)

SMART_SCAN_MODE_PLAN_REQUIRED = "PLAN_REQUIRED"
SMART_SCAN_MODE_FULL_FIRST = "FULL_FIRST_SCAN"
SMART_SCAN_MODE_RESCAN_FAILED = "RESCAN_FAILED"
SMART_SCAN_MODE_ALL_CLEAR = "ALL_CLEAR"


class WorkflowConflictError(RuntimeError):
    """Typed fail-closed conflict raised when a workflow cannot be admitted."""

    def __init__(self, code: str, message: str, *, status_code: int = 409):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code


def _parse_json_object(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str) and raw.strip():
        try:
            parsed = json.loads(raw)
        except (TypeError, ValueError):
            return {}
        if isinstance(parsed, dict):
            return parsed
    return {}


def _target_period(target: dict[str, Any]) -> tuple[int, int] | None:
    try:
        week = int(str(target.get("week")))
        year = int(str(target.get("year")))
    except (TypeError, ValueError):
        return None
    if 1 <= week <= 53 and 2000 < year <= 2100:
        return week, year
    return None


def _normalize_date_iso(raw_value: Any) -> str:
    text = str(raw_value or "").strip()
    if not text:
        return ""
    iso_m = re.search(r"(\d{4})-(\d{1,2})-(\d{1,2})", text)
    if iso_m:
        return f"{int(iso_m.group(1)):04d}-{int(iso_m.group(2)):02d}-{int(iso_m.group(3)):02d}"
    dmy_m = re.search(r"(\d{1,2})[/.-](\d{1,2})[/.-](\d{2,4})", text)
    if dmy_m:
        day, month, year = int(dmy_m.group(1)), int(dmy_m.group(2)), int(dmy_m.group(3))
        if year < 100:
            year += 2000
        return f"{year:04d}-{month:02d}-{day:02d}"
    return ""


def _normalized_lesson_str(raw_lesson: Any) -> str:
    num = normalize_lesson_number(raw_lesson)
    if num is not None:
        return str(num)
    return str(raw_lesson or "").strip()


def _normalized_lookup_key(
    *,
    week: int,
    year: int,
    class_code: Any,
    lesson: Any,
    class_date: Any,
) -> str:
    code = normalize_class_code(class_code)
    lesson_token = _normalized_lesson_str(lesson)
    date_iso = _normalize_date_iso(class_date)
    if not code or not lesson_token or not date_iso:
        return ""
    return f"{year:04d}-W{week:02d}|{code}|{lesson_token}|{date_iso}"


def _sanitize_lms_summary(
    plan: dict[str, Any] | None,
    *,
    analysis_job_id: int | None = None,
    execution_job_id: int | None = None,
    verified_classes: list[str] | None = None,
    failed_classes: list[dict[str, Any]] | None = None,
) -> dict[str, Any] | None:
    """Return a token-free public LMS summary safe for GET /api/workflow/status."""
    if not isinstance(plan, dict):
        return None
    missing_classes = [
        str(code).strip()
        for code in (plan.get("missing_classes") or [])
        if str(code or "").strip()
    ]
    overdue_raw = plan.get("overdue_details")
    overdue_details = (
        {
            str(k).strip(): str(v).strip()
            for k, v in overdue_raw.items()
            if str(k or "").strip() and str(v or "").strip()
        }
        if isinstance(overdue_raw, dict)
        else {}
    )
    classes_to_tick = [
        str(code).strip()
        for code in (plan.get("classes_to_tick") or [])
        if str(code or "").strip()
    ]
    already_checked = [
        str(code).strip()
        for code in (plan.get("already_checked_classes") or [])
        if str(code or "").strip()
    ]
    missing_checked = [
        str(code).strip()
        for code in (plan.get("missing_but_checked_classes") or [])
        if str(code or "").strip()
    ]
    blocking_issues = [
        str(item).strip()
        for item in (plan.get("blocking_issues") or [])
        if str(item or "").strip()
    ]
    summary: dict[str, Any] = {
        "analysis_job_id": analysis_job_id or plan.get("analysis_job_id"),
        "execution_job_id": execution_job_id,
        "week": plan.get("week"),
        "year": plan.get("year"),
        "dry_run": bool(plan.get("dry_run", True)),
        "missing_classes": missing_classes,
        "overdue_details": overdue_details,
        "classes_to_tick": classes_to_tick,
        "already_checked_classes": already_checked,
        "missing_but_checked_classes": missing_checked,
        "blocking_issues": blocking_issues,
        "all_eligible_already_checked": bool(plan.get("all_eligible_already_checked")),
        "info_message": str(plan.get("info_message") or "").strip(),
        "verified_classes": list(verified_classes or []),
        "failed_classes": [
            {
                "class_code": str(item.get("class_code") or "").strip(),
                "error": str(item.get("error") or "").strip(),
            }
            for item in (failed_classes or [])
            if isinstance(item, dict)
        ],
    }
    return summary


WORKFLOW_LMS_DISABLED_SKIP_DETAIL = (
    "Tạm tắt kiểm tra & tích LMS (Phương án A — chỉ kiểm tra Zalo)."
)


def _supports_kwarg(func: Any, name: str) -> bool:
    try:
        params = inspect.signature(func).parameters
    except (TypeError, ValueError):
        return False
    return name in params or any(
        p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()
    )


async def resolve_smart_scan_plan(
    container: Any,
    *,
    snapshot_id: int | None = None,
) -> dict[str, Any]:
    """Classify the active required_week into PLAN_REQUIRED, FULL_FIRST_SCAN, RESCAN_FAILED, or ALL_CLEAR."""
    settings = getattr(container, "settings", None)
    dry_run = bool(getattr(settings, "bcnb_dry_run", True))
    lms_enabled = bool(getattr(settings, "zalo_lms_check_enabled", False))
    execution_mode = "dry-run" if dry_run else "production"
    max_age_minutes = int(getattr(settings, "zalo_plan_max_age_minutes", 30))

    empty_counts = {
        "total_in_plan": 0,
        "required_week_eligible": 0,
        "failed_count": 0,
        "unscanned_new_count": 0,
        "passed_carried_count": 0,
        "rescan_count": 0,
        "unmatched_failed_count": 0,
    }

    snapshot = (
        await container.group_repo.get_discovery_snapshot(snapshot_id)
        if snapshot_id is not None
        else await container.group_repo.get_latest_discovery_snapshot()
    )
    validation = validate_two_week_plan(
        snapshot,
        max_age_minutes=max_age_minutes,
        now=now_utc(),
        business_now=now_business(),
    )
    if not validation["valid"] or not isinstance(snapshot, dict):
        return {
            "available": False,
            "mode": SMART_SCAN_MODE_PLAN_REQUIRED,
            "reason_code": str(validation.get("error_code") or "SCAN_PLAN_REQUIRED"),
            "message": str(
                validation.get("message")
                or (
                    "Chưa có kế hoạch tuần BCNB hợp lệ; hãy bấm Kế hoạch & Tick LMS."
                    if lms_enabled
                    else "Chưa có kế hoạch tuần BCNB hợp lệ; hãy bấm Dò kế hoạch tuần."
                )
            ),
            "snapshot_id": validation.get("snapshot_id"),
            "required_week": validation.get("required_week"),
            "latest_week": validation.get("latest_week"),
            "execution_mode": execution_mode,
            "dry_run": dry_run,
            "baseline_job_id": None,
            "target_keys": None,
            "counts": empty_counts,
        }

    req_week_obj = validation["required_week"]
    req_w = int(req_week_obj["week"])
    req_y = int(req_week_obj["year"])
    eff_snapshot_id = validation["snapshot_id"]

    all_eligible = [
        *list(validation.get("scan_targets") or []),
        *list(validation.get("exempt_targets") or []),
    ]
    req_eligible = [
        target
        for target in all_eligible
        if isinstance(target, dict) and _target_period(target) == (req_w, req_y)
    ]

    try:
        summary_kwargs: dict[str, Any] = {
            "week": req_w,
            "year": req_y,
            "execution_mode": execution_mode,
        }
        if _supports_kwarg(container.report_repo.get_weekly_summary, "include_lms"):
            summary_kwargs["include_lms"] = lms_enabled
        weekly_summary = await container.report_repo.get_weekly_summary(**summary_kwargs)
    except WeeklySummaryError as exc:
        return {
            "available": False,
            "mode": SMART_SCAN_MODE_PLAN_REQUIRED,
            "reason_code": exc.code,
            "message": str(exc),
            "snapshot_id": eff_snapshot_id,
            "required_week": req_week_obj,
            "latest_week": validation.get("latest_week"),
            "execution_mode": execution_mode,
            "dry_run": dry_run,
            "baseline_job_id": None,
            "target_keys": None,
            "counts": empty_counts,
        }

    summary_jobs = list(weekly_summary.get("jobs") or [])
    summary_rows = list(weekly_summary.get("rows") or [])
    summary_items = list(weekly_summary.get("items") or [])

    def _is_full_baseline_for_required_week(job_entry: Any) -> bool:
        if not isinstance(job_entry, dict):
            return False
        if str(job_entry.get("job_type") or "ZALO_SCAN") != "ZALO_SCAN":
            return False
        if bool(job_entry.get("selective_rescan")):
            return False
        if str(job_entry.get("status") or "") not in {"SUCCESS", "PARTIAL_SUCCESS"}:
            return False
        if int(job_entry.get("target_count") or 0) <= 0:
            return False
        explicit_rw = job_entry.get("required_week")
        if isinstance(explicit_rw, dict):
            rw_pair = _target_period(explicit_rw)
            if rw_pair is not None and rw_pair != (req_w, req_y):
                return False
        return True

    full_baseline_jobs = [j for j in summary_jobs if _is_full_baseline_for_required_week(j)]

    if not full_baseline_jobs:
        total_plan_targets = len(all_eligible)
        return {
            "available": True,
            "mode": SMART_SCAN_MODE_FULL_FIRST,
            "reason_code": None,
            "message": (
                f"Lần đầu tuần W{req_w}/{req_y}: sẽ quét toàn bộ "
                f"{total_plan_targets} lớp trong kế hoạch."
            ),
            "snapshot_id": eff_snapshot_id,
            "required_week": req_week_obj,
            "latest_week": validation.get("latest_week"),
            "execution_mode": execution_mode,
            "dry_run": dry_run,
            "baseline_job_id": None,
            "target_keys": None,
            "counts": {
                "total_in_plan": total_plan_targets,
                "required_week_eligible": len(req_eligible),
                "failed_count": 0,
                "unscanned_new_count": len(req_eligible),
                "passed_carried_count": 0,
                "rescan_count": total_plan_targets,
                "unmatched_failed_count": 0,
            },
        }

    latest_full_baseline = max(
        full_baseline_jobs,
        key=lambda item: int(item.get("job_id") or 0),
    )
    baseline_job_id = int(latest_full_baseline["job_id"])

    # Index latest merged summary rows by normalized key so both "01" and "1" lessons match cleanly.
    rows_by_norm_key: dict[str, list[dict[str, Any]]] = {}
    for row in summary_rows:
        if not isinstance(row, dict):
            continue
        nk = _normalized_lookup_key(
            week=req_w,
            year=req_y,
            class_code=row.get("class_code"),
            lesson=row.get("lesson"),
            class_date=row.get("class_date"),
        )
        if nk:
            rows_by_norm_key.setdefault(nk, []).append(row)

    # Fallback index from sanitized items when a row's formatted date lacked year/ISO.
    if summary_items and len(summary_rows) >= len(summary_items):
        for item, row in zip(summary_items, summary_rows[: len(summary_items)], strict=True):
            if not isinstance(item, dict) or not isinstance(row, dict):
                continue
            raw_st = item.get("scan_target")
            st: dict[str, Any] = raw_st if isinstance(raw_st, dict) else {}
            nk = _normalized_lookup_key(
                week=req_w,
                year=req_y,
                class_code=st.get("class_code") or row.get("class_code"),
                lesson=st.get("lesson") or row.get("lesson"),
                class_date=st.get("class_date_iso") or st.get("class_date") or row.get("class_date"),
            )
            if nk and row not in rows_by_norm_key.get(nk, ()):
                rows_by_norm_key.setdefault(nk, []).append(row)

    failed_keys: list[str] = []
    unscanned_new_keys: list[str] = []
    passed_carried_count = 0
    matched_norm_keys: set[str] = set()

    for target in req_eligible:
        try:
            canon_key = canonical_target_key(target)
        except ValueError:
            continue
        nk = _normalized_lookup_key(
            week=req_w,
            year=req_y,
            class_code=target.get("class_code"),
            lesson=target.get("lesson"),
            class_date=target.get("class_date_iso") or target.get("class_date"),
        )
        if nk:
            matched_norm_keys.add(nk)
        candidates = rows_by_norm_key.get(nk, []) if nk else []
        target_sid = str(target.get("bcnb_session_id") or "").strip()
        matched_row: dict[str, Any] | None = None
        ambiguous = False
        if len(candidates) == 1:
            cand = candidates[0]
            cand_sid = str(cand.get("bcnb_session_id") or "").strip()
            if target_sid and cand_sid and target_sid != cand_sid:
                matched_row = None
            else:
                matched_row = cand
        elif len(candidates) > 1:
            if target_sid:
                sid_matches = [
                    c for c in candidates if str(c.get("bcnb_session_id") or "").strip() == target_sid
                ]
                if len(sid_matches) == 1:
                    matched_row = sid_matches[0]
                else:
                    ambiguous = True
            else:
                ambiguous = True

        if ambiguous:
            failed_keys.append(canon_key)
        elif matched_row is None:
            unscanned_new_keys.append(canon_key)
        elif (
            str(matched_row.get("category") or "").strip().upper() == CATEGORY_NOT_SCANNED
            or bool(matched_row.get("session_deferred"))
        ):
            unscanned_new_keys.append(canon_key)
        elif bool(matched_row.get("is_failed")):
            failed_keys.append(canon_key)
        else:
            passed_carried_count += 1

    unmatched_failed_count = 0
    for row in summary_rows:
        if not isinstance(row, dict) or not bool(row.get("is_failed")):
            continue
        nk = _normalized_lookup_key(
            week=req_w,
            year=req_y,
            class_code=row.get("class_code"),
            lesson=row.get("lesson"),
            class_date=row.get("class_date"),
        )
        if not nk or nk not in matched_norm_keys:
            unmatched_failed_count += 1

    rescan_keys = list(dict.fromkeys([*failed_keys, *unscanned_new_keys]))
    counts = {
        "total_in_plan": len(all_eligible),
        "required_week_eligible": len(req_eligible),
        "failed_count": len(dict.fromkeys(failed_keys)),
        "unscanned_new_count": len(dict.fromkeys(unscanned_new_keys)),
        "passed_carried_count": passed_carried_count,
        "rescan_count": len(rescan_keys),
        "unmatched_failed_count": unmatched_failed_count,
    }

    if not rescan_keys:
        if not req_eligible:
            return {
                "available": False,
                "mode": SMART_SCAN_MODE_PLAN_REQUIRED,
                "reason_code": "NO_REQUIRED_WEEK_TARGETS",
                "message": (
                    f"Kế hoạch tuần W{req_w}/{req_y} chưa có lớp đủ điều kiện quét; "
                    + (
                        "hãy kiểm tra lại hoặc bấm Kế hoạch & Tick LMS."
                        if lms_enabled
                        else "hãy kiểm tra lại hoặc bấm Dò kế hoạch tuần."
                    )
                ),
                "snapshot_id": eff_snapshot_id,
                "required_week": req_week_obj,
                "latest_week": validation.get("latest_week"),
                "execution_mode": execution_mode,
                "dry_run": dry_run,
                "baseline_job_id": baseline_job_id,
                "target_keys": None,
                "counts": counts,
            }
        unmatched_suffix = (
            f" (Lưu ý: có {unmatched_failed_count} dòng lỗi cũ không còn trong kế hoạch BCNB hiện tại.)"
            if unmatched_failed_count > 0
            else ""
        )
        return {
            "available": True,
            "mode": SMART_SCAN_MODE_ALL_CLEAR,
            "reason_code": None,
            "message": (
                f"✅ Tuần W{req_w}/{req_y} đã hoàn thành "
                f"({passed_carried_count} lớp đạt chuẩn/miễn báo cáo), "
                f"không còn lớp lỗi cần quét lại.{unmatched_suffix}"
            ),
            "snapshot_id": eff_snapshot_id,
            "required_week": req_week_obj,
            "latest_week": validation.get("latest_week"),
            "execution_mode": execution_mode,
            "dry_run": dry_run,
            "baseline_job_id": baseline_job_id,
            "target_keys": [],
            "counts": counts,
        }

    detail_parts: list[str] = []
    if counts["failed_count"] > 0:
        detail_parts.append(f"{counts['failed_count']} lớp lỗi")
    if counts["unscanned_new_count"] > 0:
        detail_parts.append(f"{counts['unscanned_new_count']} lớp mới/chưa quét")
    detail_text = ", ".join(detail_parts) or f"{len(rescan_keys)} lớp"
    return {
        "available": True,
        "mode": SMART_SCAN_MODE_RESCAN_FAILED,
        "reason_code": None,
        "message": (
            f"Lần 2+ tuần W{req_w}/{req_y}: sẽ quét lại {len(rescan_keys)} lớp "
            f"({detail_text}; giữ nguyên {passed_carried_count} lớp đã đạt chuẩn)."
        ),
        "snapshot_id": eff_snapshot_id,
        "required_week": req_week_obj,
        "latest_week": validation.get("latest_week"),
        "execution_mode": execution_mode,
        "dry_run": dry_run,
        "baseline_job_id": baseline_job_id,
        "target_keys": rescan_keys,
        "counts": counts,
    }


class WeeklyWorkflowCoordinator:
    """In-process sequential workflow runner backed by standard JobDispatcher jobs."""

    def __init__(self, *, poll_interval_seconds: float = 0.25):
        self.poll_interval_seconds = max(0.01, float(poll_interval_seconds))
        self._lock = asyncio.Lock()
        self._active_task: asyncio.Task[None] | None = None
        self._current: dict[str, Any] | None = None

    def is_running(self) -> bool:
        return bool(
            self._active_task is not None
            and not self._active_task.done()
            and self._current is not None
            and self._current.get("status") == "RUNNING"
        )

    def snapshot(self) -> dict[str, Any] | None:
        if self._current is None:
            return None
        snap = deepcopy(self._current)
        lms_summary = snap.get("lms_summary")
        if isinstance(lms_summary, dict):
            lms_summary.pop("confirmation_token", None)
        return snap

    def _update_step(
        self,
        step_key: str,
        *,
        status: str | None = None,
        job_id: int | None = None,
        detail: str | None = None,
    ) -> None:
        if self._current is None:
            return
        for step in self._current.get("steps") or []:
            if step.get("key") == step_key:
                if status is not None:
                    step["status"] = status
                if job_id is not None:
                    step["job_id"] = job_id
                if detail is not None:
                    step["detail"] = detail
                break

    def _finish_workflow(self, *, status: str, message: str) -> None:
        if self._current is None:
            return
        self._current["status"] = status
        self._current["message"] = message
        self._current["current_step"] = None
        self._current["active_job_id"] = None
        self._current["finished_at"] = utc_iso(now_utc())

    @staticmethod
    async def _schedule_or_fail_job(
        container: Any,
        job_id: int,
        *,
        fail_message: str,
    ) -> None:
        try:
            container.dispatcher.schedule_job(job_id)
        except Exception:
            with contextlib.suppress(Exception):
                await container.job_repo.update_job(
                    job_id,
                    status="FAILED",
                    progress=100,
                    message=fail_message,
                )
            raise

    async def start_plan_and_lms(
        self,
        container: Any,
        *,
        actor: str = "admin",
    ) -> dict[str, Any]:
        """Atomically admit and start ZALO_DISCOVERY -> LMS_ANALYSIS -> LMS_AUTOMATION."""
        async with self._lock:
            if self.is_running():
                raise WorkflowConflictError(
                    "WORKFLOW_ALREADY_ACTIVE",
                    "Đang có một chuỗi Kế hoạch & Tick LMS hoạt động; hãy chờ hoàn tất hoặc bấm Hủy.",
                )
            active_job = await container.job_repo.get_latest_job(active_only=True)
            if isinstance(active_job, dict) and active_job.get("status") in {
                "PENDING",
                "RUNNING",
            }:
                raise WorkflowConflictError(
                    "ACTIVE_JOB_PRESENT",
                    "Đang có một job khác hoạt động; hãy chờ job đó kết thúc rồi thử lại.",
                )

            dry_run = bool(container.settings.bcnb_dry_run)
            lms_enabled = bool(
                getattr(getattr(container, "settings", None), "zalo_lms_check_enabled", False)
            )
            execution_mode = "dry-run" if dry_run else "production"
            if lms_enabled and not dry_run:
                readiness = getattr(container, "production_readiness", None)
                if readiness is not None and not bool(getattr(readiness, "ready", False)):
                    raise WorkflowConflictError(
                        "PRODUCTION_NOT_READY",
                        "Cấu hình production chưa đủ an toàn để chạy tự tích LMS.",
                    )
                audit_repo = getattr(container, "audit_repo", None)
                if audit_repo is not None and hasattr(audit_repo, "count_unresolved"):
                    if (
                        await count_unresolved_audits(
                            audit_repo,
                            action_types=BCNB_AUDIT_ACTION_TYPES,
                        )
                        > 0
                    ):
                        raise WorkflowConflictError(
                            "AUDIT_PENDING",
                            "Còn thao tác BCNB chưa được đối soát; hãy kiểm tra audit trước khi chạy.",
                        )

            step1_message = (
                "Bước 1/3: Đang dò kế hoạch 2 tuần BCNB & nhóm Zalo..."
                if lms_enabled
                else "Bước 1/1: Đang dò kế hoạch 2 tuần BCNB & nhóm Zalo..."
            )
            try:
                discovery_job_id = await container.job_repo.create_job(
                    "ZALO_DISCOVERY",
                    {"version": 4},
                    retryable=True,
                    recoverable=True,
                    mutates_external=False,
                    message=step1_message,
                    reject_if_active=True,
                )
            except JobStateError as exc:
                raise WorkflowConflictError(
                    "ACTIVE_JOB_PRESENT",
                    "Một job khác vừa được bắt đầu; hãy chờ job đó kết thúc rồi thử lại.",
                ) from exc

            await self._schedule_or_fail_job(
                container,
                discovery_job_id,
                fail_message="Không thể đưa bước Dò kế hoạch vào hàng đợi worker.",
            )

            workflow_id = f"wf-{uuid.uuid4().hex[:12]}"
            self._current = {
                "workflow_id": workflow_id,
                "kind": WORKFLOW_KIND_PLAN_AND_LMS,
                "status": "RUNNING",
                "execution_mode": execution_mode,
                "dry_run": dry_run,
                "lms_check_enabled": lms_enabled,
                "actor": str(actor or "admin").strip() or "admin",
                "started_at": utc_iso(now_utc()),
                "finished_at": None,
                "cancel_requested": False,
                "current_step": "discovery",
                "active_job_id": discovery_job_id,
                "message": step1_message,
                "steps": [
                    {
                        "key": "discovery",
                        "label": "Dò kế hoạch 2 tuần",
                        "job_type": "ZALO_DISCOVERY",
                        "status": "RUNNING",
                        "job_id": discovery_job_id,
                        "detail": "Đang đọc 2 tuần BCNB và danh sách nhóm Zalo...",
                    },
                    {
                        "key": "lms_analysis",
                        "label": "Quét LMS & đối chiếu",
                        "job_type": "LMS_ANALYSIS",
                        "status": "PENDING" if lms_enabled else "SKIPPED",
                        "job_id": None,
                        "detail": (
                            "Chờ bước Dò kế hoạch hoàn tất."
                            if lms_enabled
                            else WORKFLOW_LMS_DISABLED_SKIP_DETAIL
                        ),
                    },
                    {
                        "key": "lms_tick",
                        "label": "Tự động tích NX LMS",
                        "job_type": "LMS_AUTOMATION",
                        "status": "PENDING" if lms_enabled else "SKIPPED",
                        "job_id": None,
                        "detail": (
                            "Chờ kết quả đối chiếu LMS."
                            if lms_enabled
                            else WORKFLOW_LMS_DISABLED_SKIP_DETAIL
                        ),
                    },
                ],
                "discovery_summary": None,
                "lms_summary": None,
            }

            task = asyncio.create_task(
                self._run_plan_and_lms_with_context(
                    container,
                    workflow_id=workflow_id,
                    discovery_job_id=discovery_job_id,
                    dry_run=dry_run,
                    execution_mode=execution_mode,
                    lms_enabled=lms_enabled,
                ),
                name=f"workflow-{workflow_id}",
            )
            self._active_task = task

            def _clear_done(_task: asyncio.Task[None]) -> None:
                if self._active_task is _task:
                    self._active_task = None

            task.add_done_callback(_clear_done)
            return {
                "status": "started",
                "workflow_id": workflow_id,
                "initial_job_id": discovery_job_id,
                "dry_run": dry_run,
                "execution_mode": execution_mode,
                "lms_check_enabled": lms_enabled,
                "message": self._current["message"],
                "workflow": self.snapshot(),
            }

    async def _wait_for_job_terminal(
        self,
        container: Any,
        job_id: int,
    ) -> dict[str, Any]:
        cancel_forwarded = False
        while True:
            if (
                self._current is not None
                and self._current.get("cancel_requested")
                and not cancel_forwarded
            ):
                cancel_forwarded = True
                with contextlib.suppress(JobNotFoundError, JobStateError):
                    await container.job_repo.request_cancel(job_id)
            job = await container.job_repo.get_job(job_id)
            if not isinstance(job, dict):
                return {
                    "id": job_id,
                    "status": "FAILED",
                    "message": "Không tìm thấy trạng thái job con.",
                    "results": None,
                }
            if str(job.get("status") or "") in TERMINAL_STATUSES:
                return job
            await asyncio.sleep(self.poll_interval_seconds)

    async def _run_plan_and_lms_with_context(
        self,
        container: Any,
        *,
        workflow_id: str,
        discovery_job_id: int,
        dry_run: bool,
        execution_mode: str,
        lms_enabled: bool = True,
    ) -> None:
        db_path = getattr(getattr(container, "settings", None), "database_path", None)
        manager = getattr(container, "log_manager", None)
        db_scope = database_context(db_path) if db_path else contextlib.nullcontext()
        log_scope = use_log_manager(manager) if manager is not None else contextlib.nullcontext()
        with db_scope, log_scope, log_context(component="weekly_workflow"):
            await self._run_plan_and_lms(
                container,
                workflow_id=workflow_id,
                discovery_job_id=discovery_job_id,
                dry_run=dry_run,
                execution_mode=execution_mode,
                lms_enabled=lms_enabled,
            )

    async def _run_plan_and_lms(
        self,
        container: Any,
        *,
        workflow_id: str,
        discovery_job_id: int,
        dry_run: bool,
        execution_mode: str,
        lms_enabled: bool = True,
    ) -> None:
        try:
            # --- STEP 1: ZALO_DISCOVERY ---
            disc_job = await self._wait_for_job_terminal(container, discovery_job_id)
            disc_status = str(disc_job.get("status") or "FAILED")
            disc_results = _parse_json_object(disc_job.get("results"))
            if self._current is None or self._current.get("workflow_id") != workflow_id:
                return
            if disc_status == "CANCELLED" or self._current.get("cancel_requested"):
                self._update_step("discovery", status="CANCELLED", detail="Đã hủy theo yêu cầu.")
                self._update_step("lms_analysis", status="SKIPPED", detail="Bỏ qua do đã hủy chuỗi.")
                self._update_step("lms_tick", status="SKIPPED", detail="Bỏ qua do đã hủy chuỗi.")
                self._finish_workflow(
                    status="CANCELLED",
                    message="Đã hủy chuỗi Kế hoạch & Tick LMS theo yêu cầu.",
                )
                return
            if disc_status != "SUCCESS":
                disc_msg = str(disc_job.get("message") or "Dò kế hoạch thất bại.")
                self._update_step("discovery", status="FAILED", detail=disc_msg)
                self._update_step("lms_analysis", status="SKIPPED", detail="Không chạy do bước Dò kế hoạch lỗi.")
                self._update_step("lms_tick", status="SKIPPED", detail="Không chạy do bước Dò kế hoạch lỗi.")
                self._finish_workflow(
                    status="FAILED",
                    message=f"Dừng ở bước 1 (Dò kế hoạch): {disc_msg}",
                )
                return

            self._current["discovery_summary"] = {
                "job_id": discovery_job_id,
                "snapshot_id": disc_results.get("snapshot_id"),
                "required_week": disc_results.get("required_week"),
                "latest_week": disc_results.get("latest_week"),
                "auto_finished_count": int(disc_results.get("auto_finished_count") or 0),
            }
            req_w_obj = disc_results.get("required_week")
            req_label = (
                f"W{req_w_obj.get('week')}/{req_w_obj.get('year')}"
                if isinstance(req_w_obj, dict) and req_w_obj.get("week") and req_w_obj.get("year")
                else "2 tuần BCNB"
            )
            self._update_step(
                "discovery",
                status="SUCCESS",
                detail=f"Đã đồng bộ kế hoạch {req_label}.",
            )

            if not lms_enabled:
                self._update_step(
                    "lms_analysis",
                    status="SKIPPED",
                    detail=WORKFLOW_LMS_DISABLED_SKIP_DETAIL,
                )
                self._update_step(
                    "lms_tick",
                    status="SKIPPED",
                    detail=WORKFLOW_LMS_DISABLED_SKIP_DETAIL,
                )
                self._finish_workflow(
                    status="SUCCESS",
                    message=(
                        f"✅ Hoàn tất Dò kế hoạch {req_label} "
                        "(tạm tắt kiểm tra & tích LMS — chỉ kiểm tra Zalo). "
                        "Sẵn sàng bấm Quét hoàn thành."
                    ),
                )
                return

            # --- STEP 2: LMS_ANALYSIS ---
            self._current["current_step"] = "lms_analysis"
            if self._current.get("cancel_requested"):
                self._update_step("lms_analysis", status="SKIPPED", detail="Đã hủy trước khi quét LMS.")
                self._update_step("lms_tick", status="SKIPPED", detail="Đã hủy trước khi tích LMS.")
                self._finish_workflow(
                    status="CANCELLED",
                    message="Đã hủy chuỗi Kế hoạch & Tick LMS sau bước Dò kế hoạch.",
                )
                return

            analysis_job_id = await container.job_repo.create_job(
                "LMS_ANALYSIS",
                {
                    "version": 4,
                    "source": "lms_web",
                    "dry_run": dry_run,
                    "execution_mode": execution_mode,
                },
                retryable=True,
                recoverable=True,
                mutates_external=False,
                message="Bước 2/3: Đang quét trang LMS và đối chiếu BCNB...",
                reject_if_active=True,
            )
            self._current["active_job_id"] = analysis_job_id
            self._current["message"] = "Bước 2/3: Đang quét trang LMS và đối chiếu BCNB..."
            self._update_step(
                "lms_analysis",
                status="RUNNING",
                job_id=analysis_job_id,
                detail="Đang quét lớp quá hạn LMS và đối chiếu tuần kiểm tra BCNB...",
            )
            await self._schedule_or_fail_job(
                container,
                analysis_job_id,
                fail_message="Không thể đưa bước Quét LMS vào hàng đợi worker.",
            )

            analysis_job = await self._wait_for_job_terminal(container, analysis_job_id)
            analysis_status = str(analysis_job.get("status") or "FAILED")
            lms_plan = _parse_json_object(analysis_job.get("results"))
            self._current["lms_summary"] = _sanitize_lms_summary(
                lms_plan if lms_plan.get("kind") == "lms_preview" else None,
                analysis_job_id=analysis_job_id,
            )

            if analysis_status == "CANCELLED" or self._current.get("cancel_requested"):
                self._update_step("lms_analysis", status="CANCELLED", detail="Đã hủy theo yêu cầu.")
                self._update_step("lms_tick", status="SKIPPED", detail="Bỏ qua do đã hủy chuỗi.")
                self._finish_workflow(
                    status="CANCELLED",
                    message="Đã hủy chuỗi ở bước Quét LMS (kế hoạch bước 1 vẫn được lưu).",
                )
                return

            if analysis_status != "SUCCESS" or lms_plan.get("kind") != "lms_preview":
                analysis_msg = str(
                    analysis_job.get("message") or "Quét LMS thất bại và đã dừng an toàn."
                )
                self._update_step("lms_analysis", status="FAILED", detail=analysis_msg)
                self._update_step("lms_tick", status="SKIPPED", detail="Không tích do bước Quét LMS lỗi.")
                self._finish_workflow(
                    status="FAILED",
                    message=f"Đã xong Dò kế hoạch, nhưng bước 2 (Quét LMS) dừng an toàn: {analysis_msg}",
                )
                return

            lms_week = lms_plan.get("week")
            lms_year = lms_plan.get("year")
            lms_period_label = (
                f"W{lms_week}/{lms_year}" if lms_week and lms_year else req_label
            )
            missing_count = len(lms_plan.get("missing_classes") or [])
            to_tick = list(lms_plan.get("classes_to_tick") or [])
            blocking_issues = list(lms_plan.get("blocking_issues") or [])

            if lms_plan.get("all_eligible_already_checked") and not blocking_issues:
                info_msg = str(
                    lms_plan.get("info_message")
                    or f"Tất cả lớp hợp lệ tuần {lms_period_label} đều đã tích NX LMS trước đó."
                )
                self._update_step(
                    "lms_analysis",
                    status="SUCCESS",
                    detail=f"Đối chiếu xong ({missing_count} quá hạn LMS · 0 lớp cần tích mới).",
                )
                self._update_step("lms_tick", status="SKIPPED", detail=info_msg)
                self._finish_workflow(
                    status="SUCCESS",
                    message=f"Hoàn tất Kế hoạch & Tick LMS {lms_period_label}: {info_msg}",
                )
                return

            if (
                not lms_plan.get("can_confirm")
                or blocking_issues
                or not lms_plan.get("confirmation_token")
                or not to_tick
            ):
                block_msg = (
                    "; ".join(str(x) for x in blocking_issues)
                    if blocking_issues
                    else "Kế hoạch LMS không đủ điều kiện tự xác nhận."
                )
                self._update_step("lms_analysis", status="FAILED", detail=block_msg)
                self._update_step("lms_tick", status="SKIPPED", detail="Dừng an toàn trước khi tích.")
                self._finish_workflow(
                    status="FAILED",
                    message=f"Dừng an toàn trước bước Tự tích LMS: {block_msg}",
                )
                return

            self._update_step(
                "lms_analysis",
                status="SUCCESS",
                detail=f"{len(to_tick)} lớp đủ điều kiện tích · {missing_count} lớp quá hạn LMS.",
            )

            # --- STEP 3: LMS_AUTOMATION (auto-confirm with full digest/mode/audit guards) ---
            self._current["current_step"] = "lms_tick"
            if self._current.get("cancel_requested"):
                self._update_step("lms_tick", status="SKIPPED", detail="Đã hủy trước khi tích NX LMS.")
                self._finish_workflow(
                    status="CANCELLED",
                    message="Đã hủy chuỗi trước bước Tự tích NX LMS.",
                )
                return

            if bool(container.settings.bcnb_dry_run) != dry_run:
                drift_msg = "Chế độ BCNB đã thay đổi trong lúc chạy; dừng an toàn trước khi tích LMS."
                self._update_step("lms_tick", status="FAILED", detail=drift_msg)
                self._finish_workflow(status="FAILED", message=drift_msg)
                return

            if not dry_run:
                readiness = getattr(container, "production_readiness", None)
                if readiness is not None and not bool(getattr(readiness, "ready", False)):
                    err_msg = "Cấu hình production không còn sẵn sàng; dừng trước khi tích LMS."
                    self._update_step("lms_tick", status="FAILED", detail=err_msg)
                    self._finish_workflow(status="FAILED", message=err_msg)
                    return
                audit_repo = getattr(container, "audit_repo", None)
                if audit_repo is not None and hasattr(audit_repo, "count_unresolved"):
                    if (
                        await count_unresolved_audits(
                            audit_repo,
                            action_types=BCNB_AUDIT_ACTION_TYPES,
                        )
                        > 0
                    ):
                        err_msg = "Phát hiện audit BCNB chưa đối soát; dừng an toàn trước khi tích LMS."
                        self._update_step("lms_tick", status="FAILED", detail=err_msg)
                        self._finish_workflow(status="FAILED", message=err_msg)
                        return

            try:
                confirmation = await container.lms_repo.consume_confirmation(
                    analysis_job_id,
                    str(lms_plan["confirmation_token"]),
                    dry_run=dry_run,
                    max_age_minutes=container.settings.lms_confirmation_ttl_minutes,
                    selected_classes_to_tick=to_tick,
                )
            except ConfirmationError as exc:
                self._update_step("lms_tick", status="FAILED", detail=str(exc))
                self._finish_workflow(
                    status="FAILED",
                    message=f"Không thể tự xác nhận kế hoạch LMS: {exc}",
                )
                return

            consumed_plan = confirmation["plan"]
            expected_digest = confirmation["plan_digest"]
            exec_job_id = int(confirmation["job_id"])
            if (
                not consumed_plan.get("can_confirm")
                or compute_plan_digest(consumed_plan) != expected_digest
            ):
                await container.job_repo.update_job(
                    exec_job_id,
                    status="FAILED",
                    message="Kế hoạch xác nhận không hợp lệ hoặc đã bị thay đổi.",
                    progress=100,
                )
                self._update_step(
                    "lms_tick",
                    status="FAILED",
                    job_id=exec_job_id,
                    detail="Kế hoạch LMS không còn toàn vẹn.",
                )
                self._finish_workflow(
                    status="FAILED",
                    message="Dừng an toàn: digest kế hoạch LMS không khớp.",
                )
                return

            action_label = "mô phỏng tích" if dry_run else "tự động tích"
            self._current["current_step"] = "lms_tick"
            self._current["active_job_id"] = exec_job_id
            self._current["message"] = (
                f"Bước 3/3: Đang {action_label} NX LMS cho {len(to_tick)} lớp ({lms_period_label})..."
            )
            self._update_step(
                "lms_tick",
                status="RUNNING",
                job_id=exec_job_id,
                detail=f"Đang {action_label} {len(to_tick)} lớp trên BCNB...",
            )
            await self._schedule_or_fail_job(
                container,
                exec_job_id,
                fail_message="Không thể đưa bước Tự tích NX LMS vào hàng đợi worker.",
            )

            exec_job = await self._wait_for_job_terminal(container, exec_job_id)
            exec_status = str(exec_job.get("status") or "FAILED")
            exec_results = _parse_json_object(exec_job.get("results"))
            verified_classes = [
                str(c).strip()
                for c in (exec_results.get("verified_classes") or [])
                if str(c or "").strip()
            ]
            failed_classes = [
                item
                for item in (exec_results.get("failed_classes") or [])
                if isinstance(item, dict)
            ]
            self._current["lms_summary"] = _sanitize_lms_summary(
                lms_plan,
                analysis_job_id=analysis_job_id,
                execution_job_id=exec_job_id,
                verified_classes=verified_classes,
                failed_classes=failed_classes,
            )

            if exec_status == "CANCELLED":
                self._update_step("lms_tick", status="CANCELLED", detail="Đã hủy bước tích NX LMS.")
                self._finish_workflow(
                    status="CANCELLED",
                    message=str(exec_job.get("message") or "Đã hủy bước Tự tích NX LMS."),
                )
                return

            if exec_status == "SUCCESS":
                mode_prefix = "[DRY-RUN] " if dry_run else ""
                verb = "mô phỏng tích" if dry_run else "đã tích"
                detail_msg = (
                    f"{mode_prefix}{verb} {len(verified_classes)} lớp"
                    + (f" · {missing_count} lớp quá hạn LMS không tích" if missing_count else "")
                    + "."
                )
                self._update_step("lms_tick", status="SUCCESS", detail=detail_msg)
                self._finish_workflow(
                    status="SUCCESS",
                    message=(
                        f"✅ Hoàn tất Kế hoạch & Tick LMS {lms_period_label}: "
                        f"{detail_msg} Sẵn sàng bấm Quét hoàn thành."
                    ),
                )
                return

            if exec_status == "PARTIAL_SUCCESS":
                partial_msg = str(
                    exec_job.get("message")
                    or f"Tích xong {len(verified_classes)} lớp, lỗi {len(failed_classes)} lớp."
                )
                self._update_step("lms_tick", status="PARTIAL_SUCCESS", detail=partial_msg)
                self._finish_workflow(
                    status="PARTIAL_SUCCESS",
                    message=f"Hoàn tất một phần ở bước 3 (Tick LMS): {partial_msg}",
                )
                return

            exec_err = str(exec_job.get("message") or "Bước Tự tích NX LMS thất bại.")
            self._update_step("lms_tick", status="FAILED", detail=exec_err)
            self._finish_workflow(
                status="FAILED",
                message=f"Bước 3 (Tự tích NX LMS) dừng an toàn: {exec_err}",
            )
        except asyncio.CancelledError:
            if self._current is not None and self._current.get("status") == "RUNNING":
                self._finish_workflow(
                    status="CANCELLED",
                    message="Chuỗi Kế hoạch & Tick LMS đã dừng khi tắt ứng dụng.",
                )
            raise
        except Exception as exc:
            log_message(
                "Chuỗi Kế hoạch & Tick LMS dừng an toàn do lỗi nội bộ.",
                level="ERROR",
                event="weekly_workflow.internal_error",
                error_type=type(exc).__name__,
            )
            if self._current is not None and self._current.get("status") == "RUNNING":
                active_step = str(self._current.get("current_step") or "")
                if active_step:
                    self._update_step(
                        active_step,
                        status="FAILED",
                        detail="Dừng an toàn do lỗi nội bộ.",
                    )
                for step in self._current.get("steps") or []:
                    if step.get("status") == "PENDING":
                        step["status"] = "SKIPPED"
                        step["detail"] = "Bỏ qua do bước trước dừng an toàn."
                self._finish_workflow(
                    status="FAILED",
                    message="Chuỗi Kế hoạch & Tick LMS dừng an toàn do lỗi nội bộ.",
                )

    async def cancel_active(self, container: Any) -> dict[str, Any]:
        if not self.is_running() or self._current is None:
            return {
                "cancelled": False,
                "message": "Không có chuỗi workflow nào đang chạy.",
                "workflow": self.snapshot(),
            }
        self._current["cancel_requested"] = True
        self._current["message"] = "Đang gửi yêu cầu hủy chuỗi ở điểm dừng an toàn..."
        active_job_id = self._current.get("active_job_id")
        if isinstance(active_job_id, int) and active_job_id > 0:
            with contextlib.suppress(JobNotFoundError, JobStateError):
                await container.job_repo.request_cancel(active_job_id)
        return {
            "cancelled": True,
            "message": "Đã yêu cầu hủy chuỗi Kế hoạch & Tick LMS.",
            "workflow": self.snapshot(),
        }

    async def shutdown(self) -> None:
        task = self._active_task
        if task is not None and not task.done():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
        self._active_task = None
