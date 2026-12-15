from copy import deepcopy
import json
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query

from api.dependencies import get_container, require_operator, require_viewer
from api.errors import internal_error, public_error
from core.container import AppContainer
from repositories.job_repository import JobNotFoundError, JobStateError
from services.report_status import (
    LMS_CHECK_DISABLED_STATUS,
    SUBMITTED_EVIDENCE_STATES,
    categorize_row,
    is_failed,
    resolve_lms_status,
    strip_teaching_ai_qc_notes,
)
from services.zalo_preflight import effective_scan_worker_count


router = APIRouter()

_LMS_DISABLED_JOB_TYPES = frozenset({"LMS_ANALYSIS", "LMS_AUTOMATION"})
_REMOVED_JOB_TYPES = frozenset({"TODAY_REALTIME_SYNC"})
_SANITIZED_NOTE_KEYS = ("qc_issue_note", "planned_qc_issue_note", "issue_description")


def _is_lms_check_enabled(container: AppContainer) -> bool:
    return bool(
        getattr(getattr(container, "settings", None), "zalo_lms_check_enabled", False)
    )


def _sanitize_item_qc_notes(item: dict[str, Any]) -> None:
    """Strip Teaching AI QC notes (with student PII) on API JSON output without touching SQLite."""
    for note_key in _SANITIZED_NOTE_KEYS:
        raw_val = item.get(note_key)
        if isinstance(raw_val, str) and raw_val:
            item[note_key] = strip_teaching_ai_qc_notes(raw_val)
    st = item.get("scan_target")
    if isinstance(st, dict):
        for note_key in _SANITIZED_NOTE_KEYS:
            raw_st_val = st.get(note_key)
            if isinstance(raw_st_val, str) and raw_st_val:
                st[note_key] = strip_teaching_ai_qc_notes(raw_st_val)


def _annotate_item_status(
    item: dict[str, Any],
    *,
    include_lms: bool = True,
) -> dict[str, Any]:
    _sanitize_item_qc_notes(item)
    if include_lms:
        status = resolve_lms_status(item, str(item.get("lms_status") or ""))
        if status:
            item["lms_status"] = status
    else:
        item["lms_status"] = LMS_CHECK_DISABLED_STATUS
        item["lms_check_disabled"] = True
    item["category"] = categorize_row(item)
    item["is_failed"] = is_failed(item, include_lms=include_lms)
    return item


def _enrich_job_payload(
    job: dict[str, Any] | None,
    *,
    include_lms: bool = True,
) -> dict[str, Any] | None:
    if not isinstance(job, dict):
        return job
    enriched = deepcopy(job)
    results = enriched.get("results")
    parsed_from_str = False
    if isinstance(results, str) and results.strip():
        try:
            results = json.loads(results)
            parsed_from_str = True
        except (TypeError, ValueError):
            parsed_from_str = False
    if isinstance(results, list):
        for item in results:
            if isinstance(item, dict):
                _annotate_item_status(item, include_lms=include_lms)
    elif isinstance(results, dict):
        for list_key in ("items", "today_items"):
            items = results.get(list_key)
            if isinstance(items, list):
                for item in items:
                    if isinstance(item, dict):
                        _annotate_item_status(item, include_lms=include_lms)
        updated_item = results.get("updated_item")
        if isinstance(updated_item, dict):
            _annotate_item_status(updated_item, include_lms=include_lms)
    if parsed_from_str:
        enriched["results"] = json.dumps(results, ensure_ascii=False)
    return enriched


def _zalo_target_report(targets: list[dict]) -> tuple[dict[str, int], list[dict]]:
    """Build a small, read-only Owner report without exposing raw result text."""
    counts = {
        "total": len(targets),
        "checked": 0,
        "submitted_verified": 0,
        "not_found_verified": 0,
        "insufficient_evidence": 0,
        "scan_failed": 0,
        "blocked_batch_halt": 0,
    }
    review_queue: list[dict] = []
    technical_errors = {
        "SCAN_FAILED",
        "TARGET_SEARCH_CLEAR_TIMEOUT",
        "TARGET_SEARCH_CLEAR_ERROR",
        "TARGET_SEARCH_FILL_TIMEOUT",
        "TARGET_SEARCH_FILL_ERROR",
        "TARGET_SEARCH_RESULT_TIMEOUT",
        "TARGET_SEARCH_RESULT_ERROR",
    }
    for target in targets:
        scan_status = str(target.get("scan_status") or "")
        write_status = str(target.get("write_status") or "")
        result_value = target.get("result")
        result = result_value if isinstance(result_value, dict) else {}
        evidence_state = str(result.get("evidence_state") or "")
        error_code = str(target.get("error_code") or result.get("error_code") or "")
        if scan_status not in {"PENDING", "RUNNING"}:
            counts["checked"] += 1
        if evidence_state in SUBMITTED_EVIDENCE_STATES:
            counts["submitted_verified"] += 1
        elif evidence_state == "NOT_FOUND_VERIFIED":
            counts["not_found_verified"] += 1
        elif (
            error_code in technical_errors
            or error_code.startswith("TARGET_SEARCH_")
            or error_code.startswith("SETUP_")
        ):
            counts["scan_failed"] += 1
        elif evidence_state == "INSUFFICIENT_EVIDENCE":
            counts["insufficient_evidence"] += 1
        if write_status == "BLOCKED_BATCH_HALT":
            counts["blocked_batch_halt"] += 1

        needs_review = (
            scan_status == "FAILED"
            or write_status in {"FAILED_BEFORE_WRITE", "OUTCOME_UNKNOWN", "BLOCKED_BATCH_HALT"}
            or evidence_state in {"INSUFFICIENT_EVIDENCE", "UNKNOWN"}
            or error_code in technical_errors
            or error_code.startswith("TARGET_SEARCH_")
            or error_code.startswith("SETUP_")
        )
        if not needs_review:
            continue
        evidence_paths = []
        evidence_value = result.get("evidence")
        evidence = evidence_value if isinstance(evidence_value, dict) else {}
        images_value = evidence.get("images")
        images = images_value if isinstance(images_value, dict) else {}
        for image in images.values():
            if isinstance(image, dict) and isinstance(image.get("path"), str) and image["path"]:
                evidence_paths.append(image["path"])
        if isinstance(target.get("evidence_path"), str) and target["evidence_path"]:
            evidence_paths.append(target["evidence_path"])
        review_queue.append(
            {
                "target_id": target.get("id"),
                "class_code": target.get("class_code"),
                "lesson": target.get("lesson"),
                "class_date": target.get("class_date"),
                "reason_code": error_code or evidence_state or write_status or "REVIEW_REQUIRED",
                "reason": (
                    "Lỗi kỹ thuật cần kiểm tra lại."
                    if (
                        error_code in technical_errors
                        or error_code.startswith("TARGET_SEARCH_")
                        or error_code.startswith("SETUP_")
                    )
                    else "Đã có báo cáo đúng buổi nhưng bước cập nhật BCNB cần kiểm tra."
                    if evidence_state in {"SUBMITTED_VERIFIED", "SUBMITTED_LATE_VERIFIED"}
                    else "Chưa tìm thấy báo cáo đúng buổi."
                    if evidence_state == "NOT_FOUND_VERIFIED"
                    else "Chưa đủ bằng chứng để kết luận."
                ),
                "action": "Mở evidence và Nhật ký; không tự ghi lại BCNB từ màn hình này.",
                "evidence_paths": list(dict.fromkeys(evidence_paths)),
            }
        )
    return counts, review_queue


@router.get("/api/jobs/active/latest", dependencies=[Depends(require_viewer)])
async def get_latest_active_job(container: AppContainer = Depends(get_container)):
    return _enrich_job_payload(
        await container.job_repo.get_latest_job(active_only=True),
        include_lms=_is_lms_check_enabled(container),
    )


@router.get("/api/jobs/latest", dependencies=[Depends(require_viewer)])
async def get_latest_job(
    container: AppContainer = Depends(get_container),
    job_type: str | None = Query(default=None),
):
    clean_type = (
        None
        if hasattr(job_type, "default") or job_type is None
        else str(job_type).strip().upper() or None
    )
    job = (
        await container.job_repo.get_latest_job(job_type=clean_type)
        if clean_type
        else await container.job_repo.get_latest_job()
    )
    return _enrich_job_payload(job, include_lms=_is_lms_check_enabled(container))


@router.get("/api/jobs/{job_id}", dependencies=[Depends(require_viewer)])
async def get_job_status(
    job_id: int,
    container: AppContainer = Depends(get_container),
):
    job = await container.job_repo.get_job(job_id)
    if not job:
        raise public_error(404, "JOB_NOT_FOUND", "Không tìm thấy job.")
    return _enrich_job_payload(job, include_lms=_is_lms_check_enabled(container))


@router.post("/api/jobs/{job_id}/cancel", dependencies=[Depends(require_operator)])
async def cancel_job(job_id: int, container: AppContainer = Depends(get_container)):
    try:
        result = await container.job_repo.request_cancel(job_id)
    except JobNotFoundError as exc:
        raise public_error(404, "JOB_NOT_FOUND", "Không tìm thấy job.") from exc
    except JobStateError as exc:
        raise public_error(
            409,
            "JOB_STATE_CONFLICT",
            "Trạng thái job không cho phép thao tác này.",
        ) from exc
    return {"job_id": job_id, **result}


@router.post("/api/jobs/{job_id}/retry", dependencies=[Depends(require_operator)])
async def retry_terminal_job(
    job_id: int,
    container: AppContainer = Depends(get_container),
):
    try:
        job_repo = getattr(container, "job_repo", None)
        existing_job = (
            await job_repo.get_job(job_id) if job_repo is not None else None
        )
        existing_job_type = (
            str(existing_job.get("job_type") or "").strip().upper()
            if isinstance(existing_job, dict)
            else ""
        )
        if existing_job_type in _REMOVED_JOB_TYPES:
            raise public_error(
                409,
                "FEATURE_REMOVED",
                "Tính năng Lớp Hôm Nay (Live) đã được gỡ bỏ; không thể chạy lại job TODAY_REALTIME_SYNC.",
            )
        if (
            not _is_lms_check_enabled(container)
            and existing_job_type in _LMS_DISABLED_JOB_TYPES
        ):
            raise public_error(
                409,
                "LMS_CHECK_DISABLED",
                "Tính năng kiểm tra & tích LMS đang tạm tắt (chế độ chỉ kiểm tra Zalo — Phương án A). "
                "Đặt ZALO_LMS_CHECK_ENABLED=true để bật lại.",
            )
        new_job_id = await container.dispatcher.retry_job(job_id)
    except HTTPException:
        raise
    except JobNotFoundError as exc:
        raise public_error(404, "JOB_NOT_FOUND", "Không tìm thấy job.") from exc
    except JobStateError as exc:
        raise public_error(
            409,
            "JOB_STATE_CONFLICT",
            "Job hiện tại không thể chạy lại.",
        ) from exc
    except Exception as exc:
        raise internal_error(exc, event="api.jobs.retry_failed") from exc
    return {"job_id": new_job_id, "retry_of_job_id": job_id}


@router.get("/api/jobs/{job_id}/events", dependencies=[Depends(require_viewer)])
async def get_job_events(
    job_id: int,
    limit: int = Query(default=100, ge=1, le=200),
    container: AppContainer = Depends(get_container),
):
    if not await container.job_repo.get_job(job_id):
        raise public_error(404, "JOB_NOT_FOUND", "Không tìm thấy job.")
    return {"events": await container.job_repo.list_events(job_id, limit)}


@router.get("/api/jobs/{job_id}/audit", dependencies=[Depends(require_viewer)])
async def get_job_audit(
    job_id: int,
    limit: int = Query(default=100, ge=1, le=200),
    container: AppContainer = Depends(get_container),
):
    if not await container.job_repo.get_job(job_id):
        raise public_error(404, "JOB_NOT_FOUND", "Không tìm thấy job.")
    return {"actions": await container.audit_repo.list_for_job(job_id, limit)}


@router.get("/api/jobs/{job_id}/targets", dependencies=[Depends(require_viewer)])
async def get_job_targets(
    job_id: int,
    container: AppContainer = Depends(get_container),
):
    job = await container.job_repo.get_job(job_id)
    if not job:
        raise public_error(404, "JOB_NOT_FOUND", "Không tìm thấy job.")
    repository = container.zalo_batch_repo
    settings = getattr(container, "settings", None)
    lms_enabled = _is_lms_check_enabled(container)
    raw_targets = await repository.list_for_job(job_id)
    targets = deepcopy(raw_targets) if isinstance(raw_targets, list) else raw_targets
    for target in targets:
        if not isinstance(target, dict):
            continue
        _sanitize_item_qc_notes(target)
        res_val = target.get("result")
        if isinstance(res_val, dict):
            _sanitize_item_qc_notes(res_val)
            eff_write_status = str(
                target.get("write_status") or res_val.get("write_status") or ""
            ).strip()
            eff_bcnb_state = str(res_val.get("bcnb_update_state") or "").strip()
            if eff_write_status and (
                not eff_bcnb_state
                or eff_write_status.upper()
                in {
                    "FAILED",
                    "FAILED_BEFORE_WRITE",
                    "OUTCOME_UNKNOWN",
                    "CONFLICT_AFTER_WRITE",
                    "BLOCKED_BATCH_HALT",
                }
            ):
                eff_bcnb_state = eff_write_status
            combined_row = {
                **res_val,
                "bcnb_update_state": eff_bcnb_state or None,
                "write_status": eff_write_status or None,
                "scan_status": target.get("scan_status") or res_val.get("scan_status"),
                "error_code": target.get("error_code") or res_val.get("error_code"),
            }
            category = categorize_row(combined_row)
            failed = is_failed(combined_row, include_lms=lms_enabled)
            if eff_bcnb_state:
                res_val["bcnb_update_state"] = eff_bcnb_state
            res_val["category"] = category
            res_val["is_failed"] = failed
            if lms_enabled:
                lms_status = resolve_lms_status(res_val, str(res_val.get("lms_status") or ""))
                if lms_status:
                    res_val["lms_status"] = lms_status
            else:
                res_val["lms_status"] = LMS_CHECK_DISABLED_STATUS
                res_val["lms_check_disabled"] = True
                target["lms_check_disabled"] = True
            target["category"] = category
            target["is_failed"] = failed
        else:
            target["category"] = categorize_row(target)
            target["is_failed"] = is_failed(target, include_lms=lms_enabled)
            if not lms_enabled:
                target["lms_check_disabled"] = True
    report, review_queue = _zalo_target_report(targets)
    execution_mode = "production" if job.get("mutates_external") else "dry-run"
    get_record = getattr(container.job_repo, "get_job_record", None)
    if get_record is not None:
        record = await get_record(job_id)
        payload = record.get("request_payload") if isinstance(record, dict) else None
        if isinstance(payload, dict) and payload.get("execution_mode") in {"dry-run", "production"}:
            execution_mode = payload["execution_mode"]
    return {
        "job_id": job_id,
        "worker_count": effective_scan_worker_count(settings, execution_mode),
        "execution_mode": execution_mode,
        "summary": await repository.summary(job_id),
        "report": report,
        "review_queue": review_queue,
        "targets": targets,
    }
