"""HTTP endpoints for the dedicated 'Báo cáo GV' (Teacher Workload & Reminder) page."""

from __future__ import annotations

import inspect
import json
from typing import Any

from fastapi import APIRouter, Body, Depends

from api.dependencies import enqueue_job, get_container, require_operator, require_viewer
from api.errors import public_error
from core.container import AppContainer
from core.time_utils import now_utc, parse_timestamp
from repositories.job_repository import JobQueueFullError, JobStateError
from services.teacher_ops_service import (
    TEACHER_OPS_JOB_TYPE,
    TEACHER_OPS_RESULT_KIND,
    build_group_zalo_reminder_text,
    compute_teacher_ops_delta,
)
from services.teacher_reminder_email_service import (
    TEACHER_BATCH_RECENT_WINDOW_SECONDS,
    TEACHER_EMAIL_ACTION_TYPE,
    TEACHER_EMAIL_DUPLICATE_WINDOW_SECONDS,
    TEACHER_MANAGER_EMAIL_ACTION_TYPE,
    TeacherReminderEmailError,
    build_teacher_batch_reminder_preview,
    build_teacher_manager_report_email_package,
    build_teacher_reminder_email_package,
    is_teacher_smtp_configured,
    send_teacher_batch_reminder_emails,
    send_teacher_manager_report_email,
    send_teacher_reminder_email,
)


router = APIRouter(tags=["teachers"])


def _parse_report_payload(job: dict[str, Any] | None) -> dict[str, Any] | None:
    if not isinstance(job, dict):
        return None
    raw = job.get("results")
    parsed: Any = None
    if isinstance(raw, dict):
        parsed = raw
    elif isinstance(raw, str) and raw.strip():
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError:
            parsed = None
    if not isinstance(parsed, dict) or parsed.get("kind") != TEACHER_OPS_RESULT_KIND:
        return None
    return parsed


def _smtp_settings_kwargs(container: AppContainer) -> dict[str, Any]:
    settings = container.settings
    return {
        "smtp_host": settings.smtp_host,
        "smtp_port": settings.smtp_port,
        "smtp_username": settings.smtp_username,
        "smtp_password": settings.smtp_password,
        "smtp_from": settings.smtp_from,
        "smtp_use_tls": settings.smtp_use_tls,
    }


def _default_schedule_status() -> dict[str, Any]:
    return {
        "enabled": False,
        "times": ["08:00", "20:30"],
        "timezone": "Asia/Ho_Chi_Minh",
        "next_run_at": None,
        "last_triggered_at": None,
        "last_fired_slot": "",
        "last_skip_reason": "",
        "isolated_blocked": False,
    }


def _read_scheduler_status(container: AppContainer) -> dict[str, Any]:
    scheduler = getattr(container, "teacher_ops_scheduler", None)
    get_status = getattr(scheduler, "get_status", None)
    if callable(get_status):
        status = get_status()
        if isinstance(status, dict):
            return status
    return _default_schedule_status()


async def _load_previous_completed_job(
    container: AppContainer,
    before_job_id: int,
) -> dict[str, Any] | None:
    getter = getattr(container.job_repo, "get_previous_completed_job_by_type", None)
    if not callable(getter):
        return None
    maybe_coro = getter(TEACHER_OPS_JOB_TYPE, before_job_id=before_job_id)
    if not inspect.isawaitable(maybe_coro):
        return None
    result = await maybe_coro
    return result if isinstance(result, dict) else None


async def _load_snapshot_for_email(
    container: AppContainer,
    snapshot_job_id: int | None,
) -> tuple[int, dict[str, Any]]:
    job: dict[str, Any] | None = None
    if isinstance(snapshot_job_id, int) and not isinstance(snapshot_job_id, bool) and snapshot_job_id > 0:
        candidate = await container.job_repo.get_job(snapshot_job_id)
        if candidate and str(candidate.get("job_type") or "") == TEACHER_OPS_JOB_TYPE:
            job = candidate
    else:
        job = await container.job_repo.get_latest_completed_job_by_type(TEACHER_OPS_JOB_TYPE)

    payload = _parse_report_payload(job)
    if job is None or payload is None:
        raise public_error(
            409,
            "TEACHER_REPORT_NOT_READY",
            "Chưa có dữ liệu Báo cáo GV; hãy bấm Cập nhật trước khi gửi nhắc việc.",
        )
    return int(job["id"]), payload


@router.get("/api/teachers/overview", dependencies=[Depends(require_viewer)])
async def get_teachers_overview(
    container: AppContainer = Depends(get_container),
):
    latest_job = await container.job_repo.get_latest_completed_job_by_type(TEACHER_OPS_JOB_TYPE)
    active_job = await container.job_repo.get_active_job_by_type(TEACHER_OPS_JOB_TYPE)
    payload = _parse_report_payload(latest_job)
    schedule_status = _read_scheduler_status(container)

    smtp_cfg = _smtp_settings_kwargs(container)
    smtp_ready = is_teacher_smtp_configured(
        smtp_host=smtp_cfg["smtp_host"],
        smtp_username=smtp_cfg["smtp_username"],
        smtp_password=smtp_cfg["smtp_password"],
        smtp_from=smtp_cfg["smtp_from"],
    )
    recent_reminders = await container.audit_repo.list_recent_verified_teacher_reminders(limit=250)

    if payload is None or latest_job is None:
        return {
            "has_snapshot": False,
            "snapshot_job_id": None,
            "generated_at": None,
            "smtp_ready": smtp_ready,
            "active_job": (
                {
                    "id": active_job["id"],
                    "status": active_job["status"],
                    "progress": active_job.get("progress", 0),
                    "message": active_job.get("message", ""),
                }
                if active_job
                else None
            ),
            "kpis": {
                "total_teachers": 0,
                "teachers_with_issues": 0,
                "total_classes": 0,
                "coding_classes": 0,
                "robotics_classes": 0,
                "att_summary_issues": 0,
                "lms_comment_issues": 0,
                "zalo_issues": 0,
                "btvn_ungraded_total": 0,
                "checkpoint_ungraded_total": 0,
                "spck_issues_total": 0,
                "s14_letter_issues_total": 0,
                "teaching_spck_tasks_issues": 0,
                "teaching_scores_sync_issues": 0,
            },
            "delta": None,
            "schedule": schedule_status,
            "group_zalo_reminder_text": "",
            "teachers": [],
            "classes": [],
            "warnings": [],
        }

    previous_job = await _load_previous_completed_job(container, int(latest_job["id"]))
    previous_payload = _parse_report_payload(previous_job)
    delta = (
        compute_teacher_ops_delta(
            payload,
            previous_payload,
            previous_job_id=int(previous_job["id"]),
        )
        if previous_job is not None and previous_payload is not None
        else None
    )

    teachers_enriched: list[dict[str, Any]] = []
    for item in payload.get("teachers") or []:
        if not isinstance(item, dict):
            continue
        row = dict(item)
        tkey = str(row.get("teacher_key") or "").strip().lower()
        reminder_meta = recent_reminders.get(f"teacher:{tkey}")
        row["last_reminded_at"] = reminder_meta.get("sent_at") if reminder_meta else None
        row["delta"] = delta["by_teacher"].get(tkey) if delta is not None else None
        teachers_enriched.append(row)

    classes_list = payload.get("classes") or []
    generated_at = payload.get("generated_at") or latest_job.get("finished_at")
    group_zalo_text = str(payload.get("group_zalo_reminder_text") or "").strip() or (
        build_group_zalo_reminder_text(
            teachers_enriched,
            classes_list,
            generated_at=str(generated_at or ""),
        )
    )

    return {
        "has_snapshot": True,
        "snapshot_job_id": int(latest_job["id"]),
        "snapshot_status": latest_job.get("status"),
        "generated_at": generated_at,
        "smtp_ready": smtp_ready,
        "active_job": (
            {
                "id": active_job["id"],
                "status": active_job["status"],
                "progress": active_job.get("progress", 0),
                "message": active_job.get("message", ""),
            }
            if active_job
            else None
        ),
        "kpis": payload.get("kpis") or {},
        "delta": delta,
        "schedule": schedule_status,
        "group_zalo_reminder_text": group_zalo_text,
        "teachers": teachers_enriched,
        "classes": classes_list,
        "warnings": payload.get("warnings") or [],
    }


@router.post("/api/teachers/sync", dependencies=[Depends(require_operator)])
async def sync_teachers_report(
    container: AppContainer = Depends(get_container),
):
    if container.workflow_coordinator.is_running():
        raise public_error(
            409,
            "WORKFLOW_ALREADY_ACTIVE",
            "Đang có chuỗi Kế hoạch & Tick LMS chạy; hãy chờ hoàn tất rồi bấm Cập nhật.",
        )

    try:
        job_id = await container.job_repo.create_job(
            TEACHER_OPS_JOB_TYPE,
            request_payload={"scope": "campus_all", "exclude_makeup": True},
            retryable=True,
            recoverable=True,
            mutates_external=False,
            message="Đang xếp hàng cập nhật Báo cáo công việc Giáo viên...",
            reject_if_active=True,
        )
    except JobStateError as exc:
        raise public_error(
            409,
            "ACTIVE_JOB_EXISTS",
            "Đang có một tác vụ khác hoạt động; hãy chờ hoàn tất rồi bấm Cập nhật.",
        ) from exc

    try:
        await enqueue_job(container, job_id)
    except JobQueueFullError as exc:
        await container.job_repo.update_job(
            job_id,
            status="FAILED",
            message="Hàng đợi tác vụ đã đầy; vui lòng thử lại sau.",
        )
        raise public_error(
            429,
            "JOB_QUEUE_FULL",
            "Hệ thống đang xử lý đủ số tác vụ; vui lòng thử lại sau.",
        ) from exc

    return {
        "status": "started",
        "job_id": job_id,
        "job_type": TEACHER_OPS_JOB_TYPE,
        "message": "Đã bắt đầu cập nhật Báo cáo công việc Giáo viên (LMS + Teaching).",
    }


@router.post("/api/teachers/remind-email/preview", dependencies=[Depends(require_operator)])
async def preview_teacher_reminder_email(
    teacher_key: str = Body(..., embed=True),
    snapshot_job_id: int | None = Body(default=None, embed=True),
    container: AppContainer = Depends(get_container),
):
    if hasattr(snapshot_job_id, "default"):
        snapshot_job_id = None
    resolved_job_id, payload = await _load_snapshot_for_email(container, snapshot_job_id)
    try:
        package = build_teacher_reminder_email_package(
            payload,
            teacher_key=teacher_key,
            snapshot_job_id=resolved_job_id,
        )
    except TeacherReminderEmailError as exc:
        raise public_error(exc.status_code, exc.code, exc.args[0]) from exc

    smtp_cfg = _smtp_settings_kwargs(container)
    smtp_ready = is_teacher_smtp_configured(
        smtp_host=smtp_cfg["smtp_host"],
        smtp_username=smtp_cfg["smtp_username"],
        smtp_password=smtp_cfg["smtp_password"],
        smtp_from=smtp_cfg["smtp_from"],
    )

    recent_audits = await container.audit_repo.list_recent_smtp_send_audits(
        f"teacher:{package['teacher_key']}",
        recipients_sha256=package["recipients_sha256"],
        action_type=TEACHER_EMAIL_ACTION_TYPE,
        limit=10,
    )
    last_sent_at = None
    duplicate_recent = False
    for audit in recent_audits:
        if str(audit.get("outcome") or "").upper() == "VERIFIED":
            last_sent_at = audit.get("completed_at") or audit.get("created_at")
            break
    if recent_audits:
        for audit in recent_audits:
            if str(audit.get("outcome") or "").upper() in {"VERIFIED", "INTENT_RECORDED", "UNKNOWN"}:
                ts = parse_timestamp(audit.get("completed_at") or audit.get("created_at"))
                if ts is not None and (now_utc() - ts).total_seconds() <= TEACHER_EMAIL_DUPLICATE_WINDOW_SECONDS:
                    duplicate_recent = True
                    break

    return {
        "ok": True,
        "smtp_ready": smtp_ready,
        "duplicate_recent": duplicate_recent,
        "last_sent_at": last_sent_at,
        "teacher_key": package["teacher_key"],
        "teacher_name": package["teacher_name"],
        "recipient_email": package["recipient_email"],
        "snapshot_job_id": package["snapshot_job_id"],
        "issue_class_count": package["issue_class_count"],
        "preview_items": package["preview_items"],
        "subject": package["subject"],
        "text_body": package["text_body"],
        "preview_digest": package["preview_digest"],
        "gmail_compose_url": package["gmail_compose_url"],
        "mailto_url": package["mailto_url"],
    }


@router.post("/api/teachers/remind-email/send", dependencies=[Depends(require_operator)])
async def send_teacher_reminder_email_route(
    teacher_key: str = Body(..., embed=True),
    preview_digest: str = Body(..., embed=True),
    confirm_send: bool = Body(default=False, embed=True),
    confirm_duplicate: bool = Body(default=False, embed=True),
    snapshot_job_id: int | None = Body(default=None, embed=True),
    container: AppContainer = Depends(get_container),
):
    if hasattr(snapshot_job_id, "default"):
        snapshot_job_id = None
    confirm_send_flag = False if hasattr(confirm_send, "default") else bool(confirm_send)
    confirm_dup_flag = False if hasattr(confirm_duplicate, "default") else bool(confirm_duplicate)
    resolved_job_id, payload = await _load_snapshot_for_email(container, snapshot_job_id)

    smtp_cfg = _smtp_settings_kwargs(container)
    try:
        return await send_teacher_reminder_email(
            payload,
            teacher_key=teacher_key,
            snapshot_job_id=resolved_job_id,
            expected_preview_digest=str(preview_digest or ""),
            confirm_send=confirm_send_flag,
            confirm_duplicate=confirm_dup_flag,
            audit_repo=container.audit_repo,
            **smtp_cfg,
        )
    except TeacherReminderEmailError as exc:
        raise public_error(exc.status_code, exc.code, exc.args[0]) from exc


@router.post("/api/teachers/remind-email/batch-preview", dependencies=[Depends(require_operator)])
async def preview_teacher_batch_reminder_email(
    teacher_keys: list[str] | None = Body(default=None, embed=True),
    snapshot_job_id: int | None = Body(default=None, embed=True),
    container: AppContainer = Depends(get_container),
):
    if hasattr(teacher_keys, "default"):
        teacher_keys = None
    if hasattr(snapshot_job_id, "default"):
        snapshot_job_id = None
    resolved_job_id, payload = await _load_snapshot_for_email(container, snapshot_job_id)
    try:
        preview = build_teacher_batch_reminder_preview(
            payload,
            teacher_keys=teacher_keys,
            snapshot_job_id=resolved_job_id,
        )
    except TeacherReminderEmailError as exc:
        raise public_error(exc.status_code, exc.code, exc.args[0]) from exc

    smtp_cfg = _smtp_settings_kwargs(container)
    smtp_ready = is_teacher_smtp_configured(
        smtp_host=smtp_cfg["smtp_host"],
        smtp_username=smtp_cfg["smtp_username"],
        smtp_password=smtp_cfg["smtp_password"],
        smtp_from=smtp_cfg["smtp_from"],
    )
    recent_reminders = await container.audit_repo.list_recent_verified_teacher_reminders(limit=250)
    current_utc = now_utc()
    any_duplicate_recent = False
    enriched_items: list[dict[str, Any]] = []
    for item in preview["eligible_items"]:
        row = dict(item)
        tkey = str(row.get("teacher_key") or "").strip().lower()
        target_id = f"teacher:{tkey}"
        rem_meta = recent_reminders.get(target_id)
        last_sent_at = rem_meta.get("sent_at") if rem_meta else None
        reminded_within_24h = False
        duplicate_recent = False
        if last_sent_at:
            ts = parse_timestamp(last_sent_at)
            if ts is not None:
                age_s = (current_utc - ts).total_seconds()
                if age_s <= TEACHER_BATCH_RECENT_WINDOW_SECONDS:
                    reminded_within_24h = True
                if age_s <= TEACHER_EMAIL_DUPLICATE_WINDOW_SECONDS:
                    duplicate_recent = True
        if not duplicate_recent:
            recent_audits = await container.audit_repo.list_recent_smtp_send_audits(
                target_id,
                recipients_sha256=str(row.get("recipients_sha256") or ""),
                action_type=TEACHER_EMAIL_ACTION_TYPE,
                limit=5,
            )
            for audit in recent_audits:
                if str(audit.get("outcome") or "").upper() in {"VERIFIED", "INTENT_RECORDED", "UNKNOWN"}:
                    ts = parse_timestamp(audit.get("completed_at") or audit.get("created_at"))
                    if ts is not None and (current_utc - ts).total_seconds() <= TEACHER_EMAIL_DUPLICATE_WINDOW_SECONDS:
                        duplicate_recent = True
                        break
        if duplicate_recent:
            any_duplicate_recent = True
        row["last_sent_at"] = last_sent_at
        row["reminded_within_24h"] = reminded_within_24h
        row["duplicate_recent"] = duplicate_recent
        enriched_items.append(row)

    return {
        "ok": True,
        "smtp_ready": smtp_ready,
        "snapshot_job_id": preview["snapshot_job_id"],
        "eligible_count": len(enriched_items),
        "skipped_count": preview["skipped_count"],
        "any_duplicate_recent": any_duplicate_recent,
        "eligible_items": enriched_items,
        "skipped_items": preview["skipped_items"],
        "batch_preview_digest": preview["batch_preview_digest"],
    }


@router.post("/api/teachers/remind-email/batch-send", dependencies=[Depends(require_operator)])
async def send_teacher_batch_reminder_email_route(
    teacher_keys: list[str] = Body(..., embed=True),
    batch_preview_digest: str = Body(..., embed=True),
    confirm_send: bool = Body(default=False, embed=True),
    confirm_duplicate: bool = Body(default=False, embed=True),
    snapshot_job_id: int | None = Body(default=None, embed=True),
    container: AppContainer = Depends(get_container),
):
    if hasattr(snapshot_job_id, "default"):
        snapshot_job_id = None
    confirm_send_flag = False if hasattr(confirm_send, "default") else bool(confirm_send)
    confirm_dup_flag = False if hasattr(confirm_duplicate, "default") else bool(confirm_duplicate)
    resolved_job_id, payload = await _load_snapshot_for_email(container, snapshot_job_id)
    smtp_cfg = _smtp_settings_kwargs(container)
    try:
        return await send_teacher_batch_reminder_emails(
            payload,
            teacher_keys=teacher_keys,
            snapshot_job_id=resolved_job_id,
            expected_batch_preview_digest=str(batch_preview_digest or ""),
            confirm_send=confirm_send_flag,
            confirm_duplicate=confirm_dup_flag,
            audit_repo=container.audit_repo,
            **smtp_cfg,
        )
    except TeacherReminderEmailError as exc:
        raise public_error(exc.status_code, exc.code, exc.args[0]) from exc


@router.post("/api/teachers/manager-email/preview", dependencies=[Depends(require_operator)])
async def preview_teacher_manager_email(
    recipient_mode: str = Body(default="trial", embed=True),
    only_issues: bool = Body(default=True, embed=True),
    snapshot_job_id: int | None = Body(default=None, embed=True),
    recipients: list[str] | None = Body(default=None, embed=True),
    container: AppContainer = Depends(get_container),
):
    if hasattr(recipient_mode, "default"):
        recipient_mode = "trial"
    if hasattr(only_issues, "default"):
        only_issues = True
    if hasattr(snapshot_job_id, "default"):
        snapshot_job_id = None
    if hasattr(recipients, "default"):
        recipients = None

    resolved_job_id, payload = await _load_snapshot_for_email(container, snapshot_job_id)
    try:
        package = build_teacher_manager_report_email_package(
            payload,
            recipient_mode=str(recipient_mode or "trial"),
            requested_recipients=recipients,
            only_issues=bool(only_issues),
            snapshot_job_id=resolved_job_id,
        )
    except TeacherReminderEmailError as exc:
        raise public_error(exc.status_code, exc.code, exc.args[0]) from exc

    smtp_cfg = _smtp_settings_kwargs(container)
    smtp_ready = is_teacher_smtp_configured(
        smtp_host=smtp_cfg["smtp_host"],
        smtp_username=smtp_cfg["smtp_username"],
        smtp_password=smtp_cfg["smtp_password"],
        smtp_from=smtp_cfg["smtp_from"],
    )

    target_id = f"teacher_mgr:{package['recipient_mode']}"
    recent_audits = await container.audit_repo.list_recent_smtp_send_audits(
        target_id,
        recipients_sha256=package["recipients_sha256"],
        action_type=TEACHER_MANAGER_EMAIL_ACTION_TYPE,
        limit=10,
    )
    last_sent_at = None
    duplicate_recent = False
    for audit in recent_audits:
        if str(audit.get("outcome") or "").upper() == "VERIFIED":
            last_sent_at = audit.get("completed_at") or audit.get("created_at")
            break
    if recent_audits:
        for audit in recent_audits:
            outcome = str(audit.get("outcome") or "").upper()
            if outcome in {"VERIFIED", "INTENT_RECORDED", "UNKNOWN"} or (
                outcome == "FAILED_AFTER_WRITE"
                and isinstance(audit.get("after_state"), dict)
                and bool(audit["after_state"].get("accepted_recipients"))
            ):
                ts = parse_timestamp(audit.get("completed_at") or audit.get("created_at"))
                if ts is not None and (now_utc() - ts).total_seconds() <= TEACHER_EMAIL_DUPLICATE_WINDOW_SECONDS:
                    duplicate_recent = True
                    break

    return {
        "ok": True,
        "smtp_ready": smtp_ready,
        "duplicate_recent": duplicate_recent,
        "last_sent_at": last_sent_at,
        "recipient_mode": package["recipient_mode"],
        "recipients": package["recipients"],
        "only_issues": package["only_issues"],
        "snapshot_job_id": package["snapshot_job_id"],
        "generated_at": package["generated_at"],
        "filename": package["filename"],
        "subject": package["subject"],
        "kpis": package["kpis"],
        "teacher_row_count": package["teacher_row_count"],
        "issue_class_count": package["issue_class_count"],
        "clean_teacher_count": package["clean_teacher_count"],
        "preview_rows": package["preview_rows"],
        "preview_digest": package["preview_digest"],
        "gmail_compose_url": package["gmail_compose_url"],
        "mailto_url": package["mailto_url"],
    }


@router.post("/api/teachers/manager-email/send", dependencies=[Depends(require_operator)])
async def send_teacher_manager_email_route(
    recipient_mode: str = Body(default="trial", embed=True),
    only_issues: bool = Body(default=True, embed=True),
    preview_digest: str = Body(..., embed=True),
    confirm_send: bool = Body(default=False, embed=True),
    confirm_duplicate: bool = Body(default=False, embed=True),
    snapshot_job_id: int | None = Body(default=None, embed=True),
    recipients: list[str] | None = Body(default=None, embed=True),
    container: AppContainer = Depends(get_container),
):
    if hasattr(recipient_mode, "default"):
        recipient_mode = "trial"
    if hasattr(only_issues, "default"):
        only_issues = True
    if hasattr(snapshot_job_id, "default"):
        snapshot_job_id = None
    if hasattr(recipients, "default"):
        recipients = None
    confirm_send_flag = False if hasattr(confirm_send, "default") else bool(confirm_send)
    confirm_dup_flag = False if hasattr(confirm_duplicate, "default") else bool(confirm_duplicate)
    resolved_job_id, payload = await _load_snapshot_for_email(container, snapshot_job_id)

    smtp_cfg = _smtp_settings_kwargs(container)
    try:
        return await send_teacher_manager_report_email(
            payload,
            recipient_mode=str(recipient_mode or "trial"),
            requested_recipients=recipients,
            only_issues=bool(only_issues),
            snapshot_job_id=resolved_job_id,
            expected_preview_digest=str(preview_digest or ""),
            confirm_send=confirm_send_flag,
            confirm_duplicate=confirm_dup_flag,
            audit_repo=container.audit_repo,
            **smtp_cfg,
        )
    except TeacherReminderEmailError as exc:
        raise public_error(exc.status_code, exc.code, exc.args[0]) from exc


@router.post("/api/teachers/schedule", dependencies=[Depends(require_operator)])
async def update_teachers_schedule_route(
    enabled: bool = Body(..., embed=True),
    times: list[str] | str = Body(default_factory=list, embed=True),
    container: AppContainer = Depends(get_container),
):
    if hasattr(times, "default"):
        times = []
    try:
        updated = container.teacher_ops_scheduler.update_config(
            enabled=bool(enabled),
            times=times,
        )
    except ValueError as exc:
        raise public_error(422, "INVALID_SCHEDULE_CONFIG", str(exc)) from exc
    return {
        "ok": True,
        "schedule": updated,
    }
