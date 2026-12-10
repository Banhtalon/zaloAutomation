"""HTTP routes for the 2-button weekly workflow (Plan & Tick LMS + Smart Scan)."""

from __future__ import annotations

from fastapi import APIRouter, Body, Depends, Query

from api.dependencies import (
    get_container,
    require_admin,
    require_operator,
    require_viewer,
)
from api.errors import public_error
from api.zalo_routes import admit_zalo_scan_job
from core.auth import AuthUser
from core.container import AppContainer
from repositories.job_repository import JobQueueFullError
from services.weekly_workflow_service import (
    SMART_SCAN_MODE_ALL_CLEAR,
    SMART_SCAN_MODE_FULL_FIRST,
    SMART_SCAN_MODE_RESCAN_FAILED,
    WorkflowConflictError,
    resolve_smart_scan_plan,
)


router = APIRouter(tags=["workflow"])


@router.get("/api/workflow/status", dependencies=[Depends(require_viewer)])
async def get_workflow_status(
    container: AppContainer = Depends(get_container),
    snapshot_id: int | None = Query(default=None),
):
    clean_snap_id = (
        snapshot_id
        if isinstance(snapshot_id, int) and not isinstance(snapshot_id, bool)
        else None
    )
    smart_scan = await resolve_smart_scan_plan(
        container,
        snapshot_id=clean_snap_id,
    )
    lms_enabled = bool(
        getattr(getattr(container, "settings", None), "zalo_lms_check_enabled", False)
    )
    return {
        "workflow": container.workflow_coordinator.snapshot(),
        "smart_scan": smart_scan,
        "lms_check_enabled": lms_enabled,
    }


@router.post("/api/workflow/plan-and-lms", dependencies=[Depends(require_admin)])
async def start_plan_and_lms_workflow(
    container: AppContainer = Depends(get_container),
    user: AuthUser = Depends(require_admin),
):
    actor = str(getattr(user, "username", None) or "admin").strip() or "admin"
    try:
        return await container.workflow_coordinator.start_plan_and_lms(
            container,
            actor=actor,
        )
    except WorkflowConflictError as exc:
        raise public_error(exc.status_code, exc.code, exc.message) from exc
    except JobQueueFullError as exc:
        raise public_error(
            429,
            "JOB_QUEUE_FULL",
            "Hệ thống đang xử lý đủ số tác vụ; vui lòng thử lại sau.",
        ) from exc


@router.post("/api/workflow/smart-scan", dependencies=[Depends(require_operator)])
async def start_smart_scan_workflow(
    container: AppContainer = Depends(get_container),
    snapshot_id: int | None = Body(default=None, embed=True),
    confirm_yellow: bool = Body(default=False, embed=True),
    force_full: bool = Body(default=False, embed=True),
):
    if not isinstance(snapshot_id, int) or isinstance(snapshot_id, bool):
        snapshot_id = None
    if not isinstance(confirm_yellow, bool):
        confirm_yellow = False
    if not isinstance(force_full, bool):
        force_full = False

    lms_enabled = bool(
        getattr(getattr(container, "settings", None), "zalo_lms_check_enabled", False)
    )
    if container.workflow_coordinator.is_running():
        raise public_error(
            409,
            "WORKFLOW_ALREADY_ACTIVE",
            (
                "Đang có chuỗi Kế hoạch & Tick LMS chạy; hãy chờ hoàn tất rồi bấm Quét hoàn thành."
                if lms_enabled
                else "Đang có chuỗi Dò kế hoạch tuần chạy; hãy chờ hoàn tất rồi bấm Quét hoàn thành."
            ),
        )

    smart = await resolve_smart_scan_plan(container, snapshot_id=snapshot_id)
    if not smart.get("available"):
        raise public_error(
            409,
            str(smart.get("reason_code") or "SCAN_PLAN_REQUIRED"),
            str(
                smart.get("message")
                or (
                    "Hãy bấm Kế hoạch & Tick LMS trước khi quét."
                    if lms_enabled
                    else "Hãy bấm Dò kế hoạch tuần trước khi quét."
                )
            ),
        )

    recommended_mode = str(smart.get("mode") or SMART_SCAN_MODE_FULL_FIRST)
    if not force_full and recommended_mode == SMART_SCAN_MODE_ALL_CLEAR:
        return {
            "status": "all_clear",
            "mode": SMART_SCAN_MODE_ALL_CLEAR,
            "job_id": None,
            "dry_run": bool(smart.get("dry_run", True)),
            "snapshot_id": smart.get("snapshot_id"),
            "required_week": smart.get("required_week"),
            "baseline_job_id": smart.get("baseline_job_id"),
            "counts": smart.get("counts"),
            "message": smart.get("message"),
        }

    eff_snapshot_id = smart.get("snapshot_id")
    pinned_snap = (
        int(eff_snapshot_id)
        if isinstance(eff_snapshot_id, int) and not isinstance(eff_snapshot_id, bool)
        else snapshot_id
    )

    if force_full or recommended_mode == SMART_SCAN_MODE_FULL_FIRST:
        admitted = await admit_zalo_scan_job(
            container,
            snapshot_id=pinned_snap,
            confirm_yellow=confirm_yellow,
            selected_target_keys=None,
        )
        return {
            "status": "started",
            "mode": SMART_SCAN_MODE_FULL_FIRST,
            "force_full": force_full,
            "snapshot_id": pinned_snap,
            "required_week": smart.get("required_week"),
            "counts": smart.get("counts"),
            **admitted,
        }

    target_keys = list(smart.get("target_keys") or [])
    raw_base_id = smart.get("baseline_job_id")
    base_id = (
        int(raw_base_id)
        if isinstance(raw_base_id, int) and not isinstance(raw_base_id, bool) and raw_base_id > 0
        else None
    )
    admitted = await admit_zalo_scan_job(
        container,
        snapshot_id=pinned_snap,
        confirm_yellow=confirm_yellow,
        selected_target_keys=target_keys,
        baseline_job_id=base_id,
        rescan_mode="smart_failed",
    )
    return {
        "status": "started",
        "mode": SMART_SCAN_MODE_RESCAN_FAILED,
        "force_full": False,
        "snapshot_id": pinned_snap,
        "required_week": smart.get("required_week"),
        "counts": smart.get("counts"),
        **admitted,
    }


@router.post("/api/workflow/cancel", dependencies=[Depends(require_operator)])
async def cancel_active_workflow(
    container: AppContainer = Depends(get_container),
):
    return await container.workflow_coordinator.cancel_active(container)
