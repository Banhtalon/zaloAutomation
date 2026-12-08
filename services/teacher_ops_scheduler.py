"""Server-side scheduled read-only auto-sync for Teacher Operations ('Báo cáo GV').

Safety invariants:
- Strictly triggers read-only `TEACHER_OPS_SYNC` jobs (`mutates_external=False`).
- Off by default unless enabled via settings or Operator API.
- Fail-closed in isolated quality mode (`ZALO_QUALITY_ISOLATED=1`): never enqueues jobs.
- Yields cleanly when `WeeklyWorkflowCoordinator` or any other job is active.
- Persists lightweight JSON state atomically under `runtime_root` (zero DB migration,
  zero `.env` modification, zero PII).
"""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
from typing import Any
import uuid

from core.time_utils import now_business
from db.database import database_context
from logger_utils import LogManager, log_message, use_log_manager
from repositories.job_repository import JobQueueFullError, JobRepository, JobStateError
from services.teacher_ops_service import TEACHER_OPS_JOB_TYPE


DEFAULT_TEACHER_OPS_AUTO_SYNC_TIMES: tuple[str, ...] = ("08:00", "20:30")
MAX_TEACHER_OPS_SCHEDULE_TIMES = 6
SCHEDULER_POLL_SECONDS = 30.0
_VN_TZ = timezone(timedelta(hours=7))
_TIME_RE = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")


def parse_schedule_times(raw: Sequence[str] | str) -> list[str]:
    """Validate and deduplicate HH:MM (24h VN time) schedule slots."""
    tokens: list[str] = []
    if isinstance(raw, str):
        tokens = [tok.strip() for tok in re.split(r"[,;\r\n\s]+", raw) if tok.strip()]
    elif isinstance(raw, Sequence) and not isinstance(raw, bytes):
        for item in raw:
            part = str(item or "").strip()
            if part:
                tokens.append(part)
    else:
        raise ValueError("Danh sách khung giờ không hợp lệ.")

    valid: set[str] = set()
    for token in tokens:
        if not _TIME_RE.fullmatch(token):
            raise ValueError(
                f"Khung giờ '{token}' không hợp lệ; hãy dùng định dạng 24h HH:MM (ví dụ 08:00, 20:30)."
            )
        valid.add(token)

    if len(valid) > MAX_TEACHER_OPS_SCHEDULE_TIMES:
        raise ValueError(
            f"Chỉ hỗ trợ tối đa {MAX_TEACHER_OPS_SCHEDULE_TIMES} khung giờ tự động mỗi ngày."
        )
    return sorted(valid)


def _normalize_vn_now(now_vn: datetime | None = None) -> datetime:
    current = now_vn if now_vn is not None else now_business()
    if current.tzinfo is None:
        return current.replace(tzinfo=_VN_TZ)
    return current.astimezone(_VN_TZ)


def compute_next_run_iso(
    enabled: bool,
    times: Sequence[str],
    *,
    now_vn: datetime | None = None,
) -> str | None:
    """Return the next upcoming VN ISO timestamp strictly after `now_vn`, or None."""
    if not enabled or not times:
        return None
    try:
        clean_times = parse_schedule_times(times)
    except ValueError:
        return None
    if not clean_times:
        return None

    current = _normalize_vn_now(now_vn)
    candidates: list[datetime] = []
    for day_offset in (0, 1):
        target_day = (current + timedelta(days=day_offset)).date()
        for slot in clean_times:
            hh, mm = (int(part) for part in slot.split(":", 1))
            dt = datetime(
                target_day.year,
                target_day.month,
                target_day.day,
                hh,
                mm,
                0,
                tzinfo=_VN_TZ,
            )
            if dt > current:
                candidates.append(dt)
    if not candidates:
        return None
    return min(candidates).isoformat(timespec="seconds")


class TeacherOpsScheduler:
    """Lightweight server-side scheduler for periodic read-only TEACHER_OPS_SYNC jobs."""

    def __init__(
        self,
        *,
        runtime_root: str,
        default_enabled: bool = False,
        default_times: Sequence[str] = DEFAULT_TEACHER_OPS_AUTO_SYNC_TIMES,
    ):
        self._config_path = Path(runtime_root) / "teacher_ops_schedule.json"
        self._default_enabled = bool(default_enabled)
        try:
            parsed_defaults = parse_schedule_times(default_times)
        except ValueError:
            parsed_defaults = list(DEFAULT_TEACHER_OPS_AUTO_SYNC_TIMES)
        self._default_times = parsed_defaults or list(DEFAULT_TEACHER_OPS_AUTO_SYNC_TIMES)

    def _default_state(self) -> dict[str, Any]:
        return {
            "enabled": self._default_enabled,
            "times": list(self._default_times),
            "last_fired_slot": "",
            "last_triggered_at": None,
            "last_skip_reason": "",
        }

    def _load_state(self) -> dict[str, Any]:
        base = self._default_state()
        if not self._config_path.is_file():
            return base
        try:
            raw = json.loads(self._config_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError, TypeError):
            return base
        if not isinstance(raw, dict):
            return base
        try:
            times = parse_schedule_times(raw.get("times", base["times"]))
        except ValueError:
            times = list(base["times"])
        return {
            "enabled": bool(raw.get("enabled", base["enabled"])),
            "times": times,
            "last_fired_slot": str(raw.get("last_fired_slot") or "").strip(),
            "last_triggered_at": (
                str(raw.get("last_triggered_at")).strip()
                if raw.get("last_triggered_at")
                else None
            ),
            "last_skip_reason": str(raw.get("last_skip_reason") or "").strip(),
        }

    def _save_state(self, state: dict[str, Any]) -> None:
        self._config_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = self._config_path.with_name(
            f"{self._config_path.name}.{uuid.uuid4().hex[:8]}.tmp"
        )
        payload = json.dumps(state, ensure_ascii=False, indent=2, sort_keys=True)
        try:
            tmp_path.write_text(payload, encoding="utf-8")
            os.replace(tmp_path, self._config_path)
        finally:
            if tmp_path.exists():
                try:
                    tmp_path.unlink()
                except OSError:
                    pass

    def get_status(self, *, now_vn: datetime | None = None) -> dict[str, Any]:
        state = self._load_state()
        isolated_blocked = os.getenv("ZALO_QUALITY_ISOLATED") == "1"
        enabled = bool(state["enabled"])
        times = list(state["times"])
        return {
            "enabled": enabled,
            "times": times,
            "timezone": "Asia/Ho_Chi_Minh",
            "next_run_at": (
                None
                if isolated_blocked
                else compute_next_run_iso(enabled, times, now_vn=now_vn)
            ),
            "last_triggered_at": state.get("last_triggered_at"),
            "last_fired_slot": state.get("last_fired_slot") or "",
            "last_skip_reason": state.get("last_skip_reason") or "",
            "isolated_blocked": isolated_blocked,
        }

    def update_config(
        self,
        *,
        enabled: bool,
        times: Sequence[str] | str,
        now_vn: datetime | None = None,
    ) -> dict[str, Any]:
        clean_times = parse_schedule_times(times)
        clean_enabled = bool(enabled)
        if clean_enabled and not clean_times:
            raise ValueError(
                "Cần ít nhất 1 khung giờ HH:MM khi bật lịch tự động cập nhật Báo cáo GV."
            )
        state = self._load_state()
        state["enabled"] = clean_enabled
        state["times"] = clean_times
        state["last_skip_reason"] = ""
        self._save_state(state)
        log_message(
            "Đã cập nhật lịch tự động quét chỉ-đọc Báo cáo GV.",
            event="teacher_ops_scheduler.config_updated",
            enabled=clean_enabled,
            times=clean_times,
        )
        return self.get_status(now_vn=now_vn)

    async def maybe_trigger_once(
        self,
        *,
        job_repo: JobRepository,
        dispatcher: Any,
        workflow_coordinator: Any,
        now_vn: datetime | None = None,
    ) -> dict[str, Any]:
        """Evaluate one tick and enqueue a read-only TEACHER_OPS_SYNC job if due and idle."""
        if os.getenv("ZALO_QUALITY_ISOLATED") == "1":
            return {"triggered": False, "reason": "ISOLATED_MODE"}

        state = self._load_state()
        if not state["enabled"] or not state["times"]:
            return {"triggered": False, "reason": "DISABLED"}

        current = _normalize_vn_now(now_vn)
        slot_hhmm = current.strftime("%H:%M")
        slot_key = current.strftime("%Y-%m-%d %H:%M")
        if slot_hhmm not in state["times"]:
            return {"triggered": False, "reason": "NOT_DUE"}
        if state.get("last_fired_slot") == slot_key:
            return {"triggered": False, "reason": "ALREADY_FIRED"}

        if workflow_coordinator is not None and workflow_coordinator.is_running():
            state["last_fired_slot"] = slot_key
            state["last_skip_reason"] = "WORKFLOW_ACTIVE"
            self._save_state(state)
            log_message(
                "Bỏ qua lịch tự động Báo cáo GV vì đang có chuỗi Kế hoạch & Tick LMS chạy.",
                level="INFO",
                event="teacher_ops_scheduler.skipped_busy",
                slot_key=slot_key,
                reason="WORKFLOW_ACTIVE",
            )
            return {"triggered": False, "reason": "WORKFLOW_ACTIVE", "slot_key": slot_key}

        active_job = await job_repo.get_latest_job(active_only=True)
        if active_job is not None:
            state["last_fired_slot"] = slot_key
            state["last_skip_reason"] = "ACTIVE_JOB_BUSY"
            self._save_state(state)
            log_message(
                "Bỏ qua lịch tự động Báo cáo GV vì đang có tác vụ khác hoạt động.",
                level="INFO",
                event="teacher_ops_scheduler.skipped_busy",
                slot_key=slot_key,
                reason="ACTIVE_JOB_BUSY",
            )
            return {"triggered": False, "reason": "ACTIVE_JOB_BUSY", "slot_key": slot_key}

        try:
            job_id = await job_repo.create_job(
                TEACHER_OPS_JOB_TYPE,
                request_payload={
                    "scope": "campus_all",
                    "exclude_makeup": True,
                    "trigger": "scheduled",
                    "slot_key": slot_key,
                },
                retryable=True,
                recoverable=True,
                mutates_external=False,
                message=f"Tự động cập nhật Báo cáo GV theo lịch ({slot_hhmm})...",
                reject_if_active=True,
            )
        except JobStateError:
            state["last_fired_slot"] = slot_key
            state["last_skip_reason"] = "ACTIVE_JOB_BUSY"
            self._save_state(state)
            return {"triggered": False, "reason": "ACTIVE_JOB_BUSY", "slot_key": slot_key}

        try:
            dispatcher.schedule_job(job_id)
        except JobQueueFullError:
            await job_repo.update_job(
                job_id,
                status="FAILED",
                message="Hàng đợi tác vụ đã đầy khi chạy lịch tự động Báo cáo GV.",
            )
            state["last_fired_slot"] = slot_key
            state["last_skip_reason"] = "QUEUE_FULL"
            self._save_state(state)
            return {"triggered": False, "reason": "QUEUE_FULL", "slot_key": slot_key}

        state["last_fired_slot"] = slot_key
        state["last_triggered_at"] = current.isoformat(timespec="seconds")
        state["last_skip_reason"] = ""
        self._save_state(state)
        log_message(
            f"Đã tự động kích hoạt cập nhật Báo cáo GV theo lịch ({slot_hhmm}).",
            event="teacher_ops_scheduler.triggered",
            job_id=job_id,
            slot_key=slot_key,
        )
        return {"triggered": True, "job_id": job_id, "slot_key": slot_key}

    async def run_loop(
        self,
        *,
        database_path: str,
        log_manager: LogManager | None,
        job_repo: JobRepository,
        dispatcher: Any,
        workflow_coordinator: Any,
        poll_seconds: float = SCHEDULER_POLL_SECONDS,
    ) -> None:
        interval = max(1.0, float(poll_seconds))
        while True:
            await asyncio.sleep(interval)
            if log_manager is None:
                return
            try:
                with database_context(database_path), use_log_manager(log_manager):
                    await self.maybe_trigger_once(
                        job_repo=job_repo,
                        dispatcher=dispatcher,
                        workflow_coordinator=workflow_coordinator,
                    )
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                with use_log_manager(log_manager):
                    log_message(
                        "Lỗi nhẹ trong vòng lặp lịch tự động Báo cáo GV.",
                        level="WARNING",
                        event="teacher_ops_scheduler.loop_error",
                        error_type=type(exc).__name__,
                    )
