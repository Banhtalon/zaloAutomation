"""Read-only Teacher Workload & Operations monitoring service (LMS + Teaching).

Scope (Option 2 without Makeup Debt / Học bù):
- MindX LMS (read-only GraphQL queries):
  1. Attendance (`studentAttendance`) on latest occurred session
  2. Lesson summary (`slot.summary`, B1-13 substantive check & B14 Top 1-3 ranking, 0 PII)
  3. LMS per-student comments (`comment` + `commentByAreas`, detecting outer-only blank inner area)
  4. Coding BTVN ungraded submissions (`SUBMITTED` / `RE_SUBMITTED` / `RESUBMITTED` vs `REDO`)
  5. Checkpoint (CP1/CP2) ungraded submissions & missing checkpoint rubric scores
  6. SPCK B12-14 uploads & teacher comments (exempt PTB/CSB; LEGO B13-14 cluster)
  7. Session 14 final letters (`findStudentLettersPagination`)
  8. Verified LMS teacher directory (`teachers`) for email/phone contact resolution
- Teaching portal (read-only GET only, strictly NO `/hocbu.php` and NO mutations):
  1. Weekly schedule (`/index.php`) -> canonical Main Teacher username & special events
  2. Check 48h (`/check_nhanxet.php`, 2 weeks) -> Main Teacher, TA, NX Zalo & NX LMS status
  3. SPCK Teaching project (`> B9`, `/hocsinh.php?get_duan_project=1`, `get_duan_tasks=1`, `get_duan_task_progress=1`)
  4. Report card score sync (Coding, `/hocsinh.php?get_class_exercises=1`, `get_scores=1`)

Privacy & safety:
- Zero student PII (no student names, emails, phones, or raw comments) stored in job results or logs.
- Zero raw teacher emails or phone numbers written to logs.
- Strict fail-closed isolation when `ZALO_QUALITY_ISOLATED=1`.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
import contextlib
from datetime import datetime, timedelta, timezone
import json
import os
import re
from typing import Any
import unicodedata
from urllib.parse import quote, urljoin, urlsplit

from core.time_utils import now_business, previous_iso_week, utc_iso
from googleform_autosubmit.config import Config
from logger_utils import log_message
from repositories.job_repository import JobCancelledError, JobRepository
from services.bcnb_safety import fold_text, read_current_week_checked, select_week_checked
from services.browser_job_guard import exclusive_browser_job
from services.external_gateways import ExternalGateways, QualityIsolationViolation
from services.lms_quality_service import (
    LMS_GRAPHQL_ENDPOINT,
    _cleanup_lms_eval_resources,
    _create_lms_graphql_request_sniffer,
    _extract_lms_centres_from_config,
    _extract_pre_resolved_lms_token,
    _open_and_authenticate_lms_page,
    evaluate_lms_lesson_14_ranking,
    evaluate_lms_slot_summary,
)
from services.report_status import (
    issue_text,
    normalize_class_code,
    normalize_lesson_number,
    sanitize_teacher_display,
)
from services.runtime import WorkerRuntime
from services.zalo_discovery_service import _login_bcnb_if_needed


TEACHER_OPS_JOB_TYPE = "TEACHER_OPS_SYNC"
TEACHER_OPS_RESULT_KIND = "teacher_ops_report"
MAX_TEACHER_OPS_CLASSES = 80
TEACHING_CLASS_TIMEOUT_MS = 15000
LMS_CLASS_COMMENTS_BASE_URL = "https://lms.mindx.edu.vn/admin/classes"
DEFAULT_TEACHING_ORIGIN = "https://teachingmindx.top"

_VN_TZ = timezone(timedelta(hours=7))
_EMAIL_RE = re.compile(r"^[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+$")
_SPCK_EXEMPT_RE = re.compile(r"(?:^|[-_\s])(PTB|CSB)(?:\d|$|[-_\s])", re.IGNORECASE)
_ROBOTICS_RE = re.compile(
    r"(?:-ROB-|ROB-|ROBOT|ARMA|ARMB|ARMI|PREA|PREB|PREI|SEMIA|SEMIB|SEMII|KIND-ROB)",
    re.IGNORECASE,
)
_LEGO_ROBOTICS_RE = re.compile(
    r"(?:KIND-ROB|PREA|PREB|PREI|LEGO)",
    re.IGNORECASE,
)
_HTML_TAG_RE = re.compile(r"<[^>]+>")
_CLASS_CODE_EXTRACT_RE = re.compile(
    r"\b(?:VT|205ALHP|KIND|TEENS)[A-Z0-9_-]{2,40}\b",
    re.IGNORECASE,
)
_TA_ROLE_RE = re.compile(r"\bta\b", re.IGNORECASE)


def _clean_text(value: Any) -> str:
    return " ".join(str(value or "").split()).strip()


def _strip_html(value: Any) -> str:
    return _clean_text(_HTML_TAG_RE.sub(" ", str(value or "")))


def normalize_teacher_key(raw: str | None) -> str:
    """Stable folded key for matching teacher names or usernames."""
    text = unicodedata.normalize("NFC", str(raw or "")).strip()
    if not text:
        return ""
    folded = fold_text(text).lower()
    normalized = re.sub(r"[^a-z0-9]+", "_", folded).strip("_")
    return normalized


def is_valid_email(value: str | None) -> bool:
    clean = str(value or "").strip()
    if not clean or "\r" in clean or "\n" in clean or len(clean) > 254:
        return False
    return bool(_EMAIL_RE.match(clean))


def is_ta_role_name(role_name: str | None) -> bool:
    clean = _clean_text(role_name).lower()
    if not clean:
        return False
    return (
        clean == "ta"
        or bool(_TA_ROLE_RE.search(clean))
        or any(token in clean for token in ("assistant", "trợ", "tro giang", "mentor", "tutor"))
    )


def is_robotics_class(class_code: str, course_name: str = "") -> bool:
    combined = f"{class_code} {course_name}".upper()
    return bool(_ROBOTICS_RE.search(combined))


def is_spck_exempt_class(class_code: str, course_name: str = "") -> bool:
    combined = f"{normalize_class_code(class_code)} {course_name}".upper()
    return bool(_SPCK_EXEMPT_RE.search(combined))


def is_lego_robotics_class(class_code: str, course_name: str = "") -> bool:
    combined = f"{class_code} {course_name}".upper()
    return bool(_LEGO_ROBOTICS_RE.search(combined))


def parse_teaching_index_cards(
    raw_cards: Sequence[Mapping[str, Any]],
) -> dict[str, dict[str, Any]]:
    """Map class_code -> Teaching `/index.php` weekly schedule metadata."""
    by_class: dict[str, dict[str, Any]] = {}
    for card in raw_cards:
        if not isinstance(card, Mapping):
            continue
        raw_code = _clean_text(card.get("classCode") or card.get("class_code"))
        if not raw_code:
            match = _CLASS_CODE_EXTRACT_RE.search(_clean_text(card.get("text")))
            raw_code = match.group(0) if match else ""
        code = normalize_class_code(raw_code)
        if not code:
            continue
        raw_session = _clean_text(card.get("sessionNumber") or card.get("session"))
        session_num = 0
        if raw_session:
            m_num = re.search(r"\d+", raw_session)
            if m_num:
                session_num = int(m_num.group(0))
        block_raw = _clean_text(card.get("block")).upper()
        block = (
            "ROBOTICS"
            if "ROBOT" in block_raw
            else ("CODING" if "COD" in block_raw else ("ROBOTICS" if is_robotics_class(code) else "CODING"))
        )
        by_class[code] = {
            "class_code": code,
            "block": block,
            "instructor_username": _clean_text(card.get("instructor") or card.get("instructor_username")).lower(),
            "assistant_username": _clean_text(card.get("ta") or card.get("assistant_username")).lower(),
            "session_number": session_num,
            "special_event": _clean_text(card.get("specialEvent") or card.get("special_event")),
        }
    return by_class


def _sanitize_bcnb_teacher(raw_name: Any) -> str:
    cleaned = sanitize_teacher_display(str(raw_name or ""), fallback="")
    if cleaned.lower() in {"chưa phân công", "chua phan cong", "giáo viên", "giao vien", "—", "-"}:
        return ""
    return cleaned


def parse_teaching_bcnb_rows(
    raw_rows: Sequence[Mapping[str, Any]],
) -> dict[str, dict[str, Any]]:
    """Map class_code -> newest sanitized `/check_nhanxet.php` entry (across 2 weeks)."""
    by_class: dict[str, dict[str, Any]] = {}
    for row in raw_rows:
        if not isinstance(row, Mapping):
            continue
        code = normalize_class_code(str(row.get("class_code") or row.get("ma_lop") or ""))
        if not code:
            continue
        raw_session = _clean_text(row.get("session_number") or row.get("buoi_so"))
        session_num = normalize_lesson_number(raw_session) or 0
        main_teacher = _sanitize_bcnb_teacher(row.get("main_teacher") or row.get("giao_vien"))
        assistant_teacher = _sanitize_bcnb_teacher(row.get("assistant_teacher") or row.get("tro_giang"))
        nx_zalo_checked = row.get("nx_zalo_checked")
        nx_lms_checked = row.get("nx_lms_checked")
        zalo_overdue = bool(row.get("zalo_overdue", False))
        lms_overdue = bool(row.get("lms_overdue", False))
        week_val = int(row.get("week") or 0)
        year_val = int(row.get("year") or 0)
        candidate = {
            "class_code": code,
            "session_number": session_num,
            "main_teacher": main_teacher,
            "assistant_teacher": assistant_teacher,
            "block": _clean_text(row.get("block") or row.get("khoi")),
            "nx_zalo_checked": nx_zalo_checked if isinstance(nx_zalo_checked, bool) else None,
            "nx_lms_checked": nx_lms_checked if isinstance(nx_lms_checked, bool) else None,
            "zalo_overdue": zalo_overdue,
            "lms_overdue": lms_overdue,
            "qc_issue_note": _clean_text(row.get("qc_issue_note")),
            "evaluation_status": _clean_text(row.get("evaluation_status")),
            "week": week_val,
            "year": year_val,
        }
        existing = by_class.get(code)
        if existing is None:
            by_class[code] = candidate
            continue
        # Prefer the newer week/session; preserve non-empty main_teacher if newer row has PHP warning
        new_key = (year_val, week_val, session_num)
        old_key = (int(existing.get("year") or 0), int(existing.get("week") or 0), int(existing.get("session_number") or 0))
        if new_key >= old_key:
            if not candidate["main_teacher"] and existing.get("main_teacher"):
                candidate["main_teacher"] = existing["main_teacher"]
            if not candidate["assistant_teacher"] and existing.get("assistant_teacher"):
                candidate["assistant_teacher"] = existing["assistant_teacher"]
            by_class[code] = candidate
        elif not existing.get("main_teacher") and candidate["main_teacher"]:
            existing["main_teacher"] = candidate["main_teacher"]
    return by_class


def _sanitize_session_count_map(raw_map: Any) -> dict[str, int]:
    """Sanitize a session_number -> missing_count mapping (strictly positive ints, 0 PII)."""
    if not isinstance(raw_map, Mapping):
        return {}
    cleaned: list[tuple[int, int]] = []
    for raw_k, raw_v in raw_map.items():
        try:
            sess = int(str(raw_k).strip())
            cnt = int(raw_v)
        except (TypeError, ValueError):
            continue
        if 1 <= sess <= 20 and cnt > 0:
            cleaned.append((sess, cnt))
    cleaned.sort(key=lambda item: item[0])
    return {str(sess): cnt for sess, cnt in cleaned}


def evaluate_teaching_spck_project(
    session_number: int,
    *,
    spck_exempt: bool,
    active_student_count: int,
    project: Mapping[str, Any] | None,
    tasks: Sequence[Mapping[str, Any]],
    progress_map: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Evaluate Teaching SPCK project readiness for classes past session 9 (> B9)."""
    clean_student_count = max(0, int(active_student_count or 0))
    if spck_exempt or session_number < 10:
        return {
            "eligible": False,
            "status": "NOT_ELIGIBLE",
            "has_project": False,
            "task_count": 0,
            "total_weight_percent": 0,
            "assigned_student_count": 0,
            "active_student_count": clean_student_count,
        }
    has_project = bool(project and isinstance(project, Mapping) and int(project.get("id") or 0) > 0)
    if not has_project:
        return {
            "eligible": True,
            "status": "MISSING_PROJECT",
            "has_project": False,
            "task_count": 0,
            "total_weight_percent": 0,
            "assigned_student_count": 0,
            "active_student_count": clean_student_count,
        }
    valid_tasks = [t for t in tasks if isinstance(t, Mapping) and int(t.get("id") or 0) > 0]
    total_weight = 0
    assigned_ids: set[str] = set()
    for task in valid_tasks:
        try:
            total_weight += int(round(float(task.get("weight_percent") or 0)))
        except (TypeError, ValueError):
            pass
        raw_assigned = task.get("assigned_students")
        if isinstance(raw_assigned, list):
            for sid in raw_assigned:
                clean_sid = _clean_text(sid)
                if clean_sid:
                    assigned_ids.add(clean_sid)
        elif isinstance(raw_assigned, str) and raw_assigned.strip():
            stripped = raw_assigned.strip()
            if stripped.startswith("["):
                with contextlib.suppress(json.JSONDecodeError):
                    parsed_ids = json.loads(stripped)
                    if isinstance(parsed_ids, list):
                        for sid in parsed_ids:
                            clean_sid = _clean_text(sid)
                            if clean_sid:
                                assigned_ids.add(clean_sid)
            else:
                for token in re.split(r"[,;\s]+", stripped):
                    if token.strip():
                        assigned_ids.add(token.strip())
    if progress_map and isinstance(progress_map, Mapping):
        for key in progress_map:
            parts = str(key).split("_")
            if len(parts) >= 2 and parts[-1].isdigit():
                assigned_ids.add(parts[-1])

    if len(valid_tasks) < 5 or total_weight < 100:
        status = "INCOMPLETE_TASKS"
    elif clean_student_count > 0 and len(assigned_ids) < clean_student_count:
        status = "NEEDS_STUDENT_ASSIGN"
    else:
        status = "READY"

    return {
        "eligible": True,
        "status": status,
        "has_project": True,
        "task_count": len(valid_tasks),
        "total_weight_percent": total_weight,
        "assigned_student_count": len(assigned_ids),
        "active_student_count": clean_student_count,
    }


def evaluate_teaching_score_sync(
    *,
    is_coding: bool,
    lms_graded_btvn_cells: int,
    teaching_scores: Sequence[Mapping[str, Any]],
    teaching_exercises: Sequence[Mapping[str, Any]],
    current_session: int | None = None,
    min_session: int = 7,
) -> dict[str, Any]:
    """Compare graded Coding LMS BTVN/CP cell counts against Teaching report-card scores."""
    clean_lms_cells = max(0, int(lms_graded_btvn_cells or 0))
    if not is_coding:
        return {
            "applicable": False,
            "status": "NOT_APPLICABLE",
            "sync_severity": "NONE",
            "teaching_scored_cells": 0,
            "lms_graded_btvn_cells": 0,
            "teaching_exercise_count": 0,
        }
    scored_cells = 0
    for row in teaching_scores:
        if not isinstance(row, Mapping):
            continue
        raw_score = row.get("raw_score")
        norm_score = row.get("normalized_score")
        if raw_score not in (None, "", "null") or norm_score not in (None, "", "null"):
            scored_cells += 1
    ex_count = len([e for e in teaching_exercises if isinstance(e, Mapping)])
    resolved_min_session = max(1, min(14, int(min_session or 7)))
    if clean_lms_cells <= 0:
        status = "SYNCED"
        sync_severity = "NONE"
    elif scored_cells >= max(1, int(clean_lms_cells * 0.7)):
        status = "SYNCED"
        sync_severity = "NONE"
    elif (
        current_session is not None
        and 0 < int(current_session) < resolved_min_session
    ):
        status = "EARLY_DRIFT"
        sync_severity = "EARLY"
    else:
        status = "OUT_OF_SYNC"
        sync_severity = "ZERO" if scored_cells == 0 else "PARTIAL"
    return {
        "applicable": True,
        "status": status,
        "sync_severity": sync_severity,
        "teaching_scored_cells": scored_cells,
        "lms_graded_btvn_cells": clean_lms_cells,
        "teaching_exercise_count": ex_count,
    }


def _build_lms_teacher_index(
    lms_teachers: Sequence[Mapping[str, Any]],
) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
    """Index LMS teachers by lowercase username and folded full name."""
    by_username: dict[str, dict[str, Any]] = {}
    by_name: dict[str, dict[str, Any]] = {}
    for item in lms_teachers:
        if not isinstance(item, Mapping):
            continue
        username = _clean_text(item.get("username")).lower()
        full_name = _clean_text(item.get("fullName") or item.get("full_name") or username)
        email = _clean_text(item.get("email")).lower()
        personal_email = _clean_text(item.get("personalEmail") or item.get("personal_email")).lower()
        phone = _clean_text(item.get("phoneNumber") or item.get("phone_number"))
        resolved_email = email if is_valid_email(email) else (personal_email if is_valid_email(personal_email) else "")
        entry = {
            "id": _clean_text(item.get("id")),
            "username": username,
            "full_name": full_name,
            "email": resolved_email,
            "email_verified_from_lms": bool(resolved_email),
            "email_domain": resolved_email.split("@")[-1] if "@" in resolved_email else "",
            "has_phone": bool(re.search(r"\d{8,}", phone)),
            "is_active": item.get("isActive") is not False,
        }
        if username:
            by_username[username] = entry
        name_key = normalize_teacher_key(full_name)
        if name_key and (name_key not in by_name or entry["is_active"]):
            by_name[name_key] = entry
    return by_username, by_name


def resolve_main_teacher_for_class(
    *,
    class_code: str,
    teaching_index: Mapping[str, Any] | None,
    teaching_bcnb: Mapping[str, Any] | None,
    lms_class_teachers: Sequence[Mapping[str, Any]],
    lms_future_slot_teachers: Sequence[Mapping[str, Any]],
    lms_latest_slot_attendance: Sequence[Mapping[str, Any]],
    lms_all_slot_attendance: Sequence[Mapping[str, Any]],
    lms_teachers_by_username: Mapping[str, Mapping[str, Any]],
    lms_teachers_by_name: Mapping[str, Mapping[str, Any]],
) -> dict[str, Any]:
    """Resolve canonical Main Teacher using Teaching-first cross-verification.

    Priority (verified against live LMS where `class.teachers` & `slot.teachers` are empty):
    1. Teaching `/index.php` `instructor_username` -> LMS teacher directory
    2. Teaching `/check_nhanxet.php` sanitized `main_teacher` -> LMS teacher directory
    3. LMS `future_slot_teachers` / `class_teachers` active non-TA teacher
    4. Fallback LMS `teacherAttendance` excluding Teaching `assistant_teacher`
    """
    assistant_name = _clean_text((teaching_bcnb or {}).get("assistant_teacher"))
    assistant_key = normalize_teacher_key(assistant_name)
    assistant_username = _clean_text((teaching_index or {}).get("assistant_username")).lower()

    matched_lms: Mapping[str, Any] | None = None
    resolved_name = ""
    resolved_username = ""

    # 1. Teaching /index.php username
    idx_username = _clean_text((teaching_index or {}).get("instructor_username")).lower()
    if idx_username:
        resolved_username = idx_username
        matched_lms = lms_teachers_by_username.get(idx_username)
        if matched_lms:
            resolved_name = _clean_text(matched_lms.get("full_name")) or idx_username

    # 2. Teaching /check_nhanxet.php main teacher name
    bcnb_name = _clean_text((teaching_bcnb or {}).get("main_teacher"))
    if not resolved_name and bcnb_name:
        resolved_name = bcnb_name
        matched_lms = lms_teachers_by_name.get(normalize_teacher_key(bcnb_name))
        if matched_lms:
            resolved_username = _clean_text(matched_lms.get("username")).lower() or resolved_username
            resolved_name = _clean_text(matched_lms.get("full_name")) or resolved_name
    elif resolved_username and not resolved_name and bcnb_name:
        resolved_name = bcnb_name
        if not matched_lms:
            matched_lms = lms_teachers_by_name.get(normalize_teacher_key(bcnb_name))

    # 3. LMS class.teachers / future slot teachers (non-TA)
    if not resolved_name and not resolved_username:
        for group in (lms_future_slot_teachers, lms_class_teachers):
            for entry in group:
                if not isinstance(entry, Mapping) or entry.get("isActive") is False:
                    continue
                role_obj = entry.get("role")
                role_name = role_obj.get("name") if isinstance(role_obj, Mapping) else str(role_obj or "")
                if is_ta_role_name(role_name):
                    continue
                t_obj = entry.get("teacher") if isinstance(entry.get("teacher"), Mapping) else entry
                if not isinstance(t_obj, Mapping):
                    continue
                uname = _clean_text(t_obj.get("username")).lower()
                fname = _clean_text(t_obj.get("fullName") or t_obj.get("full_name") or uname)
                if not fname:
                    continue
                resolved_name = fname
                resolved_username = uname
                matched_lms = (
                    lms_teachers_by_username.get(uname)
                    or lms_teachers_by_name.get(normalize_teacher_key(fname))
                )
                break
            if resolved_name:
                break

    # 4. Fallback LMS teacherAttendance (excluding known assistant_teacher)
    if not resolved_name and not resolved_username:
        for group in (lms_latest_slot_attendance, lms_all_slot_attendance):
            for att in group:
                if not isinstance(att, Mapping):
                    continue
                t_obj = att.get("teacher") if isinstance(att.get("teacher"), Mapping) else att
                if not isinstance(t_obj, Mapping):
                    continue
                uname = _clean_text(t_obj.get("username")).lower()
                fname = _clean_text(t_obj.get("fullName") or t_obj.get("full_name") or uname)
                if not fname:
                    continue
                if (assistant_key and normalize_teacher_key(fname) == assistant_key) or (
                    assistant_username and uname == assistant_username
                ):
                    continue
                resolved_name = fname
                resolved_username = uname
                matched_lms = (
                    lms_teachers_by_username.get(uname)
                    or lms_teachers_by_name.get(normalize_teacher_key(fname))
                )
                break
            if resolved_name:
                break

    if not resolved_name and resolved_username:
        resolved_name = resolved_username
    if not resolved_name:
        resolved_name = "Chưa phân công"

    # Match directory one more time if still unlinked
    if matched_lms is None:
        if resolved_username:
            matched_lms = lms_teachers_by_username.get(resolved_username)
        if matched_lms is None and resolved_name != "Chưa phân công":
            matched_lms = lms_teachers_by_name.get(normalize_teacher_key(resolved_name))

    if matched_lms is not None:
        resolved_username = _clean_text(matched_lms.get("username")).lower() or resolved_username
        resolved_name = _clean_text(matched_lms.get("full_name")) or resolved_name

    # Detect substitute teacher on latest occurred slot
    latest_non_ta: list[tuple[str, str]] = []
    for att in lms_latest_slot_attendance:
        if not isinstance(att, Mapping):
            continue
        t_obj = att.get("teacher") if isinstance(att.get("teacher"), Mapping) else att
        if not isinstance(t_obj, Mapping):
            continue
        uname = _clean_text(t_obj.get("username")).lower()
        fname = _clean_text(t_obj.get("fullName") or t_obj.get("full_name") or uname)
        if not fname:
            continue
        if (assistant_key and normalize_teacher_key(fname) == assistant_key) or (
            assistant_username and uname == assistant_username
        ):
            continue
        latest_non_ta.append((uname, fname))

    main_key_by_name = normalize_teacher_key(resolved_name)
    substitute_latest = False
    latest_session_teacher = ""
    if latest_non_ta and resolved_name != "Chưa phân công":
        main_present_in_slot = any(
            (resolved_username and u == resolved_username)
            or (main_key_by_name and normalize_teacher_key(fn) == main_key_by_name)
            for u, fn in latest_non_ta
        )
        if not main_present_in_slot:
            substitute_latest = True
            latest_session_teacher = latest_non_ta[0][1]

    teacher_key = (
        normalize_teacher_key(resolved_username)
        if resolved_username
        else normalize_teacher_key(resolved_name)
    ) or f"unassigned_{normalize_class_code(class_code).lower()}"

    email = _clean_text((matched_lms or {}).get("email")).lower()
    email_verified = bool((matched_lms or {}).get("email_verified_from_lms")) and is_valid_email(email)

    return {
        "teacher_key": teacher_key,
        "teacher_name": resolved_name,
        "username": resolved_username,
        "email": email if email_verified else "",
        "email_verified_from_lms": email_verified,
        "email_domain": email.split("@")[-1] if email_verified and "@" in email else "",
        "has_phone": bool((matched_lms or {}).get("has_phone")),
        "assistant_teacher": assistant_name,
        "substitute_latest_session": substitute_latest,
        "latest_session_teacher": latest_session_teacher,
    }


def build_teacher_zalo_reminder_text(
    teacher_row: Mapping[str, Any],
    teacher_classes: Sequence[Mapping[str, Any]],
) -> str:
    """Build concise, zero-student-PII Zalo reminder text for optional 1-click Copy."""
    name = _clean_text(teacher_row.get("teacher_name")) or "Thầy/Cô"
    lines: list[str] = []
    for cls in teacher_classes:
        if not cls.get("has_issues"):
            continue
        tags = list(cls.get("issue_tags") or [])
        if not tags:
            continue
        code = _clean_text(cls.get("class_code"))
        sess = int(cls.get("current_session") or 0)
        sess_label = f" (B{sess})" if sess > 0 else ""
        lines.append(f"• {code}{sess_label}: {', '.join(tags)}")
    if not lines:
        return f"✅ Thầy/Cô {name} đã hoàn thành đủ các đầu việc LMS & Teaching hiện tại."
    return "\n".join(
        [
            f"📢 Nhắc việc LMS/Teaching — {name}:",
            *lines,
            f"👉 LMS: {LMS_CLASS_COMMENTS_BASE_URL}",
            f"👉 Teaching: {DEFAULT_TEACHING_ORIGIN}/",
        ]
    )


def build_group_zalo_reminder_text(
    teachers_list: Sequence[Mapping[str, Any]],
    classes_list: Sequence[Mapping[str, Any]],
    *,
    generated_at: str = "",
    teaching_origin: str = DEFAULT_TEACHING_ORIGIN,
) -> str:
    """Build a concise, zero-student-PII campus group Zalo summary for 1-click Copy."""
    clean_origin = str(teaching_origin or DEFAULT_TEACHING_ORIGIN).rstrip("/")
    total_teachers = len(teachers_list)
    classes_by_key: dict[str, list[Mapping[str, Any]]] = {}
    for cls in classes_list:
        if not isinstance(cls, Mapping):
            continue
        tkey = str(cls.get("main_teacher_key") or "").strip().lower()
        if tkey:
            classes_by_key.setdefault(tkey, []).append(cls)

    issue_sections: list[str] = []
    issue_teacher_count = 0
    for teacher in teachers_list:
        if not isinstance(teacher, Mapping):
            continue
        tkey = str(teacher.get("teacher_key") or "").strip().lower()
        t_classes = [
            cls
            for cls in classes_by_key.get(tkey, [])
            if cls.get("has_issues") and list(cls.get("issue_tags") or [])
        ]
        if not t_classes:
            continue
        issue_teacher_count += 1
        name = _clean_text(teacher.get("teacher_name")) or "Thầy/Cô"
        username = _clean_text(teacher.get("username"))
        handle = f" (@{username})" if username else ""
        section_lines = [f"👤 {name}{handle} — {len(t_classes)} lớp:"]
        for cls in t_classes:
            code = _clean_text(cls.get("class_code"))
            sess = int(cls.get("current_session") or 0)
            sess_label = f" (B{sess})" if sess > 0 else ""
            tags = [str(tag).strip() for tag in (cls.get("issue_tags") or []) if str(tag).strip()]
            section_lines.append(f"  • {code}{sess_label}: {', '.join(tags)}")
        issue_sections.append("\n".join(section_lines))

    time_label = ""
    if generated_at:
        try:
            iso = str(generated_at).strip()
            if iso.endswith("Z"):
                iso = iso[:-1] + "+00:00"
            dt = datetime.fromisoformat(iso).astimezone(_VN_TZ)
            time_label = f" ({dt.strftime('%H:%M %d/%m')})"
        except ValueError:
            time_label = ""

    if not issue_sections:
        return (
            f"✅ TỔNG HỢP CÔNG VIỆC LMS / TEACHING{time_label}: "
            f"Toàn bộ {total_teachers} GV đã hoàn thành đủ các đầu việc hiện tại!"
        )
    return "\n".join(
        [
            f"📢 TỔNG HỢP CÔNG VIỆC LMS / TEACHING{time_label} — {issue_teacher_count}/{total_teachers} GV cần xử lý:",
            "",
            *issue_sections,
            "",
            f"👉 MindX LMS: {LMS_CLASS_COMMENTS_BASE_URL}",
            f"👉 Teaching: {clean_origin}/",
        ]
    )


def compute_teacher_ops_delta(
    current_payload: Mapping[str, Any],
    previous_payload: Mapping[str, Any] | None,
    *,
    previous_job_id: int | None = None,
) -> dict[str, Any] | None:
    """Compute signed KPI and per-teacher deltas between current and previous snapshots."""
    if not isinstance(previous_payload, Mapping):
        return None
    prev_kpis_raw = previous_payload.get("kpis")
    curr_kpis_raw = current_payload.get("kpis")
    if not isinstance(prev_kpis_raw, Mapping) or not isinstance(curr_kpis_raw, Mapping):
        return None

    def _num(mapping: Mapping[str, Any], key: str) -> int:
        try:
            return int(mapping.get(key) or 0)
        except (TypeError, ValueError):
            return 0

    curr_ops = (
        _num(curr_kpis_raw, "att_summary_issues")
        + _num(curr_kpis_raw, "lms_comment_issues")
        + _num(curr_kpis_raw, "zalo_issues")
    )
    prev_ops = (
        _num(prev_kpis_raw, "att_summary_issues")
        + _num(prev_kpis_raw, "lms_comment_issues")
        + _num(prev_kpis_raw, "zalo_issues")
    )
    curr_btvn = _num(curr_kpis_raw, "btvn_ungraded_total")
    prev_btvn = _num(prev_kpis_raw, "btvn_ungraded_total")
    curr_cp = _num(curr_kpis_raw, "checkpoint_ungraded_total")
    prev_cp = _num(prev_kpis_raw, "checkpoint_ungraded_total")
    curr_spck_teach = (
        _num(curr_kpis_raw, "spck_issues_total")
        + _num(curr_kpis_raw, "s14_letter_issues_total")
        + _num(curr_kpis_raw, "teaching_spck_tasks_issues")
        + _num(curr_kpis_raw, "teaching_scores_sync_issues")
    )
    prev_spck_teach = (
        _num(prev_kpis_raw, "spck_issues_total")
        + _num(prev_kpis_raw, "s14_letter_issues_total")
        + _num(prev_kpis_raw, "teaching_spck_tasks_issues")
        + _num(prev_kpis_raw, "teaching_scores_sync_issues")
    )

    prev_teachers_map: dict[str, Mapping[str, Any]] = {}
    for row in previous_payload.get("teachers") or ():
        if isinstance(row, Mapping):
            tkey = str(row.get("teacher_key") or "").strip().lower()
            if tkey:
                prev_teachers_map[tkey] = row

    by_teacher: dict[str, dict[str, Any]] = {}
    for row in current_payload.get("teachers") or ():
        if not isinstance(row, Mapping):
            continue
        tkey = str(row.get("teacher_key") or "").strip().lower()
        if not tkey:
            continue
        prev_row = prev_teachers_map.get(tkey)
        curr_t_ops = (
            _num(row, "att_summary_issues_classes")
            + _num(row, "missing_lms_comments_classes")
            + _num(row, "missing_zalo_classes")
        )
        curr_t_spck = _num(row, "spck_issues_total") + _num(row, "s14_missing_letters_total")
        if prev_row is None:
            by_teacher[tkey] = {
                "is_new_teacher": True,
                "total_issue_score": _num(row, "total_issue_score"),
                "ops_classes": curr_t_ops,
                "btvn_ungraded_total": _num(row, "btvn_ungraded_total"),
                "checkpoint_ungraded_total": _num(row, "checkpoint_ungraded_total"),
                "spck_total": curr_t_spck,
                "teaching_issues_classes": _num(row, "teaching_issues_classes"),
            }
        else:
            prev_t_ops = (
                _num(prev_row, "att_summary_issues_classes")
                + _num(prev_row, "missing_lms_comments_classes")
                + _num(prev_row, "missing_zalo_classes")
            )
            prev_t_spck = _num(prev_row, "spck_issues_total") + _num(prev_row, "s14_missing_letters_total")
            by_teacher[tkey] = {
                "is_new_teacher": False,
                "total_issue_score": _num(row, "total_issue_score") - _num(prev_row, "total_issue_score"),
                "ops_classes": curr_t_ops - prev_t_ops,
                "btvn_ungraded_total": _num(row, "btvn_ungraded_total") - _num(prev_row, "btvn_ungraded_total"),
                "checkpoint_ungraded_total": _num(row, "checkpoint_ungraded_total") - _num(prev_row, "checkpoint_ungraded_total"),
                "spck_total": curr_t_spck - prev_t_spck,
                "teaching_issues_classes": _num(row, "teaching_issues_classes") - _num(prev_row, "teaching_issues_classes"),
            }

    return {
        "previous_job_id": previous_job_id,
        "previous_generated_at": str(previous_payload.get("generated_at") or ""),
        "kpis": {
            "teachers_with_issues": _num(curr_kpis_raw, "teachers_with_issues") - _num(prev_kpis_raw, "teachers_with_issues"),
            "ops_total": curr_ops - prev_ops,
            "btvn_cp_total": (curr_btvn + curr_cp) - (prev_btvn + prev_cp),
            "btvn_ungraded_total": curr_btvn - prev_btvn,
            "checkpoint_ungraded_total": curr_cp - prev_cp,
            "spck_teaching_total": curr_spck_teach - prev_spck_teach,
        },
        "by_teacher": by_teacher,
    }


def build_teacher_ops_report(
    *,
    classes_raw: Sequence[Mapping[str, Any]],
    lms_teachers: Sequence[Mapping[str, Any]],
    teaching_index_by_class: Mapping[str, Mapping[str, Any]],
    teaching_bcnb_by_class: Mapping[str, Mapping[str, Any]],
    teaching_details_by_class: Mapping[str, Mapping[str, Any]],
    generated_at: str | None = None,
    warnings: Sequence[str] = (),
    teaching_origin: str = DEFAULT_TEACHING_ORIGIN,
    score_sync_min_session: int | None = None,
) -> dict[str, Any]:
    """Pure aggregator producing the 0-PII teacher & class report snapshot."""
    clean_origin = str(teaching_origin or DEFAULT_TEACHING_ORIGIN).rstrip("/")
    resolved_score_min_session = (
        Config.TEACHER_OPS_SCORE_SYNC_MIN_SESSION
        if score_sync_min_session is None
        else max(1, min(14, int(score_sync_min_session)))
    )
    lms_by_username, lms_by_name = _build_lms_teacher_index(lms_teachers)

    class_rows: list[dict[str, Any]] = []
    teachers_map: dict[str, dict[str, Any]] = {}
    classes_by_teacher: dict[str, list[dict[str, Any]]] = {}

    for raw in classes_raw:
        if not isinstance(raw, Mapping):
            continue
        class_code = normalize_class_code(str(raw.get("class_code") or raw.get("name") or ""))
        if not class_code:
            continue
        lms_class_id = _clean_text(raw.get("lms_class_id") or raw.get("id"))
        course_name = _clean_text(raw.get("course_name"))
        t_idx = teaching_index_by_class.get(class_code)
        t_bcnb = teaching_bcnb_by_class.get(class_code)
        t_det = teaching_details_by_class.get(class_code) or {}

        block = (
            _clean_text((t_idx or {}).get("block")).upper()
            or ("ROBOTICS" if is_robotics_class(class_code, course_name) else "CODING")
        )
        if block not in {"CODING", "ROBOTICS"}:
            block = "ROBOTICS" if is_robotics_class(class_code, course_name) else "CODING"
        is_coding = block == "CODING"
        spck_exempt = is_spck_exempt_class(class_code, course_name)

        teacher_meta = resolve_main_teacher_for_class(
            class_code=class_code,
            teaching_index=t_idx,
            teaching_bcnb=t_bcnb,
            lms_class_teachers=raw.get("lms_class_teachers") or (),
            lms_future_slot_teachers=raw.get("lms_future_slot_teachers") or (),
            lms_latest_slot_attendance=raw.get("lms_latest_slot_attendance") or (),
            lms_all_slot_attendance=raw.get("lms_all_slot_attendance") or (),
            lms_teachers_by_username=lms_by_username,
            lms_teachers_by_name=lms_by_name,
        )

        cur_session = int(raw.get("current_session") or 0)
        active_students = int(raw.get("active_student_count") or 0)
        attendance_status = _clean_text(raw.get("attendance_status") or "NOT_STARTED").upper()
        if attendance_status not in {"OK", "PARTIAL", "MISSING", "NOT_STARTED"}:
            attendance_status = "NOT_STARTED"
        attendance_unmarked = max(0, int(raw.get("attendance_unmarked_count") or 0))
        attended_count = max(0, int(raw.get("attended_count") or 0))

        # Summary evaluation: B1-13 substantive check vs B14 Top 1-3 ranking (0 PII)
        summary_ok = True
        summary_issue_label = ""
        if cur_session > 0 and attendance_status != "NOT_STARTED":
            if cur_session == 14:
                ranking_eval = evaluate_lms_lesson_14_ranking(
                    {"lesson14Ranking": raw.get("lesson14_ranking")},
                    attendance_status="VERIFIED" if attendance_status in {"OK", "PARTIAL"} and attended_count > 0 else "UNVERIFIED",
                    attended_count=attended_count,
                )
                if ranking_eval.get("issue"):
                    summary_ok = False
                    summary_issue_label = issue_text(ranking_eval.get("issue"))
            else:
                if "summary_ok" in raw and isinstance(raw.get("summary_ok"), bool):
                    summary_ok = bool(raw["summary_ok"])
                    summary_issue_label = "" if summary_ok else "[LMS] Chưa có nội dung bài"
                else:
                    sum_eval = evaluate_lms_slot_summary(str(raw.get("latest_summary_raw") or ""))
                    summary_ok = bool(sum_eval.get("has_valid_summary"))
                    summary_issue_label = issue_text(sum_eval.get("issue"))

        missing_lms_comments = (
            0
            if cur_session == 14 or cur_session <= 0
            else max(0, int(raw.get("missing_lms_comments_count") or 0))
        )
        outer_only_comments = (
            0
            if cur_session == 14 or cur_session <= 0
            else max(0, int(raw.get("outer_only_comments_count") or 0))
        )

        # Zalo 48h status from Teaching check_nhanxet.php
        if t_bcnb is None:
            zalo_status = "UNKNOWN"
            lms_bcnb_status = "UNKNOWN"
        else:
            z_checked = t_bcnb.get("nx_zalo_checked")
            l_checked = t_bcnb.get("nx_lms_checked")
            if z_checked is True:
                zalo_status = "OK"
            elif z_checked is False:
                zalo_status = "LATE_OR_MISSING" if t_bcnb.get("zalo_overdue") else "PENDING"
            else:
                zalo_status = "UNKNOWN"
            if l_checked is True:
                lms_bcnb_status = "OK"
            elif l_checked is False:
                lms_bcnb_status = "LATE_OR_MISSING" if t_bcnb.get("lms_overdue") else "PENDING"
            else:
                lms_bcnb_status = "UNKNOWN"

        btvn_ungraded = max(0, int(raw.get("btvn_ungraded_count") or 0)) if is_coding else 0
        btvn_redo = max(0, int(raw.get("btvn_redo_count") or 0)) if is_coding else 0
        lms_graded_btvn_cells = max(0, int(raw.get("lms_graded_btvn_cells") or 0)) if is_coding else 0
        checkpoint_ungraded = max(0, int(raw.get("checkpoint_ungraded_count") or 0))

        spck_eligible = cur_session >= 12 and not spck_exempt
        is_lego = bool(raw.get("is_lego_robotics")) or is_lego_robotics_class(class_code, course_name)
        spck_missing_upload = max(0, int(raw.get("spck_missing_upload_count") or 0)) if spck_eligible else 0
        spck_missing_comment = max(0, int(raw.get("spck_missing_comment_count") or 0)) if spck_eligible else 0
        spck_upload_by_session = (
            _sanitize_session_count_map(raw.get("spck_missing_upload_by_session"))
            if spck_eligible and not is_lego
            else {}
        )
        spck_comment_by_session = (
            _sanitize_session_count_map(raw.get("spck_missing_comment_by_session"))
            if spck_eligible and not is_lego
            else {}
        )
        s14_missing_letters = max(0, int(raw.get("s14_missing_letter_count") or 0)) if cur_session >= 14 else 0

        # Teaching per-class checks (NO /hocbu.php)
        teaching_fetch_error = bool(t_det.get("fetch_error", False))
        teaching_students_count = active_students
        teaching_spck_eval: dict[str, Any]
        teaching_scores_eval: dict[str, Any]
        if teaching_fetch_error:
            teaching_spck_eval = {
                "eligible": cur_session >= 10 and not spck_exempt,
                "status": "FETCH_ERROR",
                "has_project": False,
                "task_count": 0,
                "total_weight_percent": 0,
                "assigned_student_count": 0,
                "active_student_count": active_students,
            }
            teaching_scores_eval = {
                "applicable": is_coding,
                "status": "FETCH_ERROR" if is_coding else "NOT_APPLICABLE",
                "sync_severity": "NONE",
                "teaching_scored_cells": 0,
                "lms_graded_btvn_cells": lms_graded_btvn_cells if is_coding else 0,
                "teaching_exercise_count": 0,
            }
        else:
            raw_t_students = t_det.get("active_teaching_students_count")
            teaching_students_count = (
                max(0, int(raw_t_students))
                if isinstance(raw_t_students, (int, float, str)) and str(raw_t_students).strip()
                else active_students
            )
            teaching_spck_eval = evaluate_teaching_spck_project(
                cur_session,
                spck_exempt=spck_exempt,
                active_student_count=teaching_students_count,
                project=t_det.get("project"),
                tasks=t_det.get("tasks") or (),
                progress_map=t_det.get("task_progress") or {},
            )
            teaching_scores_eval = evaluate_teaching_score_sync(
                is_coding=is_coding,
                lms_graded_btvn_cells=lms_graded_btvn_cells,
                teaching_scores=t_det.get("scores") or (),
                teaching_exercises=t_det.get("exercises") or (),
                current_session=cur_session,
                min_session=resolved_score_min_session,
            )

        teaching_spck_status = str(teaching_spck_eval["status"])
        teaching_scores_status = str(teaching_scores_eval["status"])
        teaching_scored_cells = int(teaching_scores_eval.get("teaching_scored_cells") or 0)
        teaching_exercise_count = int(teaching_scores_eval.get("teaching_exercise_count") or 0)
        teaching_spck_assigned_count = int(teaching_spck_eval.get("assigned_student_count") or 0)
        teaching_spck_task_count = int(teaching_spck_eval.get("task_count") or 0)
        teaching_spck_weight_percent = int(teaching_spck_eval.get("total_weight_percent") or 0)

        issue_tags: list[str] = []
        info_tags: list[str] = []
        att_or_summary_issue = False
        if attendance_status == "MISSING":
            issue_tags.append("Chưa điểm danh")
            att_or_summary_issue = True
        elif attendance_status == "PARTIAL":
            issue_tags.append(f"Thiếu ĐD ({attendance_unmarked})")
            att_or_summary_issue = True
        if not summary_ok and cur_session > 0:
            issue_tags.append("Thiếu xếp hạng B14" if cur_session == 14 else "Thiếu nội dung bài")
            att_or_summary_issue = True
        if missing_lms_comments > 0:
            issue_tags.append(f"Thiếu NX LMS ({missing_lms_comments} HV)")
        elif outer_only_comments > 0:
            issue_tags.append(f"Trống ô Đánh giá chung ({outer_only_comments} HV)")
        if zalo_status == "LATE_OR_MISSING":
            issue_tags.append("Trễ/Thiếu NX Zalo")
        if btvn_ungraded > 0:
            issue_tags.append(f"{btvn_ungraded} BTVN chờ chấm")
        if checkpoint_ungraded > 0:
            issue_tags.append(f"{checkpoint_ungraded} CP chờ chấm")
        if spck_missing_upload > 0:
            if spck_upload_by_session:
                detail = ", ".join(f"B{k}: {v}" for k, v in spck_upload_by_session.items())
                issue_tags.append(f"Thiếu {spck_missing_upload} nộp SPCK ({detail})")
            elif is_lego:
                issue_tags.append(f"Thiếu {spck_missing_upload} nộp SPCK (B13–14)")
            else:
                issue_tags.append(f"Thiếu {spck_missing_upload} nộp SPCK")
        if spck_missing_comment > 0:
            if spck_comment_by_session:
                detail = ", ".join(f"B{k}: {v}" for k, v in spck_comment_by_session.items())
                issue_tags.append(f"Thiếu {spck_missing_comment} NX SPCK ({detail})")
            elif is_lego:
                issue_tags.append(f"Thiếu {spck_missing_comment} NX SPCK (B13–14)")
            else:
                issue_tags.append(f"Thiếu {spck_missing_comment} NX SPCK")
        if s14_missing_letters > 0:
            issue_tags.append(f"Thiếu {s14_missing_letters} thư B14")
        if teaching_spck_status in {"MISSING_PROJECT", "INCOMPLETE_TASKS", "NEEDS_STUDENT_ASSIGN"}:
            assign_detail = (
                f"Chưa gán đủ HV Dự án SPCK ({teaching_spck_assigned_count}/{teaching_students_count} HV)"
                if teaching_students_count > 0
                else "Chưa gán đủ HV Dự án SPCK"
            )
            spck_label_map = {
                "MISSING_PROJECT": "Chưa tạo Dự án SPCK Teaching",
                "INCOMPLETE_TASKS": (
                    f"Thiếu NV SPCK Teaching ({teaching_spck_task_count}/5 · {teaching_spck_weight_percent}%)"
                ),
                "NEEDS_STUDENT_ASSIGN": assign_detail,
            }
            issue_tags.append(spck_label_map[teaching_spck_status])
        if teaching_scores_status == "OUT_OF_SYNC":
            if lms_graded_btvn_cells > 0:
                if teaching_scored_cells == 0:
                    issue_tags.append(
                        f"Chưa đồng bộ Điểm tổng kết Teaching (0/{lms_graded_btvn_cells} ô LMS)"
                    )
                else:
                    issue_tags.append(
                        f"Lệch Điểm Teaching ({teaching_scored_cells}/{lms_graded_btvn_cells} ô LMS)"
                    )
            else:
                issue_tags.append("Chưa đồng bộ Điểm tổng kết Teaching")
        elif teaching_scores_status == "EARLY_DRIFT" and lms_graded_btvn_cells > 0:
            info_tags.append(
                f"Theo dõi Điểm Teaching ({teaching_scored_cells}/{lms_graded_btvn_cells} ô LMS · <B{resolved_score_min_session})"
            )

        has_issues = len(issue_tags) > 0
        lms_url = (
            f"{LMS_CLASS_COMMENTS_BASE_URL}/{quote(lms_class_id)}/comments"
            if lms_class_id
            else LMS_CLASS_COMMENTS_BASE_URL
        )
        teaching_url = f"{clean_origin}/diem-tong-ket.php?class_code={quote(class_code)}"

        cls_row = {
            "class_code": class_code,
            "lms_class_id": lms_class_id,
            "course_name": course_name,
            "block": block,
            "is_lego_robotics": is_lego,
            "current_session": cur_session,
            "latest_slot_date_iso": _clean_text(raw.get("latest_slot_date_iso")),
            "active_student_count": active_students,
            "main_teacher_key": teacher_meta["teacher_key"],
            "main_teacher_name": teacher_meta["teacher_name"],
            "main_teacher_username": teacher_meta["username"],
            "assistant_teacher": teacher_meta["assistant_teacher"],
            "substitute_latest_session": bool(teacher_meta["substitute_latest_session"]),
            "latest_session_teacher": teacher_meta["latest_session_teacher"],
            "special_event": _clean_text((t_idx or {}).get("special_event")),
            "attendance_status": attendance_status,
            "attendance_unmarked_count": attendance_unmarked,
            "summary_ok": summary_ok,
            "summary_issue_label": summary_issue_label,
            "att_or_summary_issue": att_or_summary_issue,
            "missing_lms_comments_count": missing_lms_comments,
            "outer_only_comments_count": outer_only_comments,
            "zalo_status": zalo_status,
            "lms_bcnb_status": lms_bcnb_status,
            "btvn_ungraded_count": btvn_ungraded,
            "btvn_redo_count": btvn_redo,
            "lms_graded_btvn_cells": lms_graded_btvn_cells,
            "checkpoint_ungraded_count": checkpoint_ungraded,
            "spck_eligible": spck_eligible,
            "spck_missing_upload_count": spck_missing_upload,
            "spck_missing_comment_count": spck_missing_comment,
            "spck_missing_upload_by_session": spck_upload_by_session,
            "spck_missing_comment_by_session": spck_comment_by_session,
            "s14_missing_letter_count": s14_missing_letters,
            "teaching_spck_status": teaching_spck_status,
            "teaching_spck_assigned_count": teaching_spck_assigned_count,
            "teaching_spck_student_total": teaching_students_count,
            "teaching_spck_task_count": teaching_spck_task_count,
            "teaching_spck_weight_percent": teaching_spck_weight_percent,
            "teaching_scores_status": teaching_scores_status,
            "teaching_scored_cells": teaching_scored_cells,
            "teaching_exercise_count": teaching_exercise_count,
            "teaching_fetch_error": teaching_fetch_error,
            "issue_tags": issue_tags,
            "info_tags": info_tags,
            "has_issues": has_issues,
            "lms_url": lms_url,
            "teaching_url": teaching_url,
        }
        class_rows.append(cls_row)

        tkey = teacher_meta["teacher_key"]
        bucket = teachers_map.get(tkey)
        if bucket is None:
            bucket = {
                "teacher_key": tkey,
                "teacher_name": teacher_meta["teacher_name"],
                "username": teacher_meta["username"],
                "email": teacher_meta["email"],
                "email_verified_from_lms": bool(teacher_meta["email_verified_from_lms"]),
                "email_domain": teacher_meta["email_domain"],
                "has_phone": bool(teacher_meta["has_phone"]),
                "total_classes": 0,
                "coding_classes": 0,
                "robotics_classes": 0,
                "blocks": [],
                "att_summary_issues_classes": 0,
                "missing_lms_comments_classes": 0,
                "missing_lms_comments_students": 0,
                "missing_zalo_classes": 0,
                "btvn_ungraded_total": 0,
                "btvn_redo_total": 0,
                "checkpoint_ungraded_total": 0,
                "spck_missing_uploads_total": 0,
                "spck_missing_comments_total": 0,
                "spck_issues_total": 0,
                "s14_missing_letters_total": 0,
                "teaching_spck_tasks_missing_classes": 0,
                "teaching_scores_out_of_sync_classes": 0,
                "teaching_issues_classes": 0,
                "total_issue_score": 0,
                "has_issues": False,
                "class_codes": [],
                "zalo_reminder_text": "",
            }
            teachers_map[tkey] = bucket
            classes_by_teacher[tkey] = []

        classes_by_teacher[tkey].append(cls_row)
        bucket["total_classes"] += 1
        if is_coding:
            bucket["coding_classes"] += 1
        else:
            bucket["robotics_classes"] += 1
        if block not in bucket["blocks"]:
            bucket["blocks"].append(block)
        bucket["class_codes"].append(class_code)

        if att_or_summary_issue:
            bucket["att_summary_issues_classes"] += 1
        if missing_lms_comments > 0 or outer_only_comments > 0:
            bucket["missing_lms_comments_classes"] += 1
            bucket["missing_lms_comments_students"] += missing_lms_comments + outer_only_comments
        if zalo_status == "LATE_OR_MISSING":
            bucket["missing_zalo_classes"] += 1
        bucket["btvn_ungraded_total"] += btvn_ungraded
        bucket["btvn_redo_total"] += btvn_redo
        bucket["checkpoint_ungraded_total"] += checkpoint_ungraded
        bucket["spck_missing_uploads_total"] += spck_missing_upload
        bucket["spck_missing_comments_total"] += spck_missing_comment
        bucket["spck_issues_total"] += spck_missing_upload + spck_missing_comment
        bucket["s14_missing_letters_total"] += s14_missing_letters
        t_spck_bad = teaching_spck_status in {"MISSING_PROJECT", "INCOMPLETE_TASKS", "NEEDS_STUDENT_ASSIGN"}
        t_score_bad = teaching_scores_status == "OUT_OF_SYNC"
        if t_spck_bad:
            bucket["teaching_spck_tasks_missing_classes"] += 1
        if t_score_bad:
            bucket["teaching_scores_out_of_sync_classes"] += 1
        if t_spck_bad or t_score_bad:
            bucket["teaching_issues_classes"] += 1

    teachers_list: list[dict[str, Any]] = []
    for tkey, bucket in teachers_map.items():
        t_classes = sorted(
            classes_by_teacher[tkey],
            key=lambda item: (0 if item["has_issues"] else 1, item["class_code"]),
        )
        issue_score = (
            bucket["att_summary_issues_classes"] * 10
            + bucket["missing_lms_comments_classes"] * 10
            + bucket["missing_zalo_classes"] * 10
            + bucket["checkpoint_ungraded_total"] * 5
            + bucket["spck_issues_total"] * 3
            + bucket["s14_missing_letters_total"] * 3
            + bucket["teaching_issues_classes"] * 4
            + bucket["btvn_ungraded_total"]
        )
        bucket["total_issue_score"] = issue_score
        bucket["has_issues"] = any(bool(c.get("has_issues")) for c in t_classes)
        bucket["blocks"] = sorted(bucket["blocks"])
        bucket["class_codes"] = sorted(bucket["class_codes"])
        bucket["zalo_reminder_text"] = build_teacher_zalo_reminder_text(bucket, t_classes)
        teachers_list.append(bucket)

    teachers_list.sort(
        key=lambda item: (
            0 if item["has_issues"] else 1,
            -int(item["total_issue_score"]),
            -int(item["total_classes"]),
            str(item["teacher_name"]).lower(),
        )
    )
    class_rows.sort(
        key=lambda item: (
            0 if item["has_issues"] else 1,
            str(item["main_teacher_name"]).lower(),
            str(item["class_code"]),
        )
    )

    kpis = {
        "total_teachers": len(teachers_list),
        "teachers_with_issues": sum(1 for t in teachers_list if t["has_issues"]),
        "total_classes": len(class_rows),
        "coding_classes": sum(1 for c in class_rows if c["block"] == "CODING"),
        "robotics_classes": sum(1 for c in class_rows if c["block"] == "ROBOTICS"),
        "att_summary_issues": sum(1 for c in class_rows if c["att_or_summary_issue"]),
        "lms_comment_issues": sum(
            1
            for c in class_rows
            if c["missing_lms_comments_count"] > 0 or c["outer_only_comments_count"] > 0
        ),
        "zalo_issues": sum(1 for c in class_rows if c["zalo_status"] == "LATE_OR_MISSING"),
        "btvn_ungraded_total": sum(int(c["btvn_ungraded_count"]) for c in class_rows),
        "checkpoint_ungraded_total": sum(int(c["checkpoint_ungraded_count"]) for c in class_rows),
        "spck_issues_total": sum(
            int(c["spck_missing_upload_count"]) + int(c["spck_missing_comment_count"])
            for c in class_rows
        ),
        "s14_letter_issues_total": sum(int(c["s14_missing_letter_count"]) for c in class_rows),
        "teaching_spck_tasks_issues": sum(
            1
            for c in class_rows
            if c["teaching_spck_status"] in {"MISSING_PROJECT", "INCOMPLETE_TASKS", "NEEDS_STUDENT_ASSIGN"}
        ),
        "teaching_scores_sync_issues": sum(
            1 for c in class_rows if c["teaching_scores_status"] == "OUT_OF_SYNC"
        ),
    }

    final_generated_at = generated_at or utc_iso()
    group_zalo_text = build_group_zalo_reminder_text(
        teachers_list,
        class_rows,
        generated_at=final_generated_at,
        teaching_origin=clean_origin,
    )
    return {
        "kind": TEACHER_OPS_RESULT_KIND,
        "generated_at": final_generated_at,
        "kpis": kpis,
        "teachers": teachers_list,
        "classes": class_rows,
        "group_zalo_reminder_text": group_zalo_text,
        "warnings": [str(w) for w in warnings if str(w).strip()][:30],
    }


_EXTRACT_BCNB_TABLE_JS = """() => {
    const clean = (s) => String(s || '').replace(/\\s+/g, ' ').trim();
    const fold = (s) => clean(s).normalize('NFD').replace(/[\\u0300-\\u036f]/g, '').replace(/[đĐ]/g, 'd').toLowerCase();
    const headers = Array.from(document.querySelectorAll('table thead th, table tr:first-child th')).map(th => fold(th.innerText || th.textContent));
    const hasHeaders = headers.length > 0;
    const findIdx = (needles, fallback, excludes = []) => {
        if (!hasHeaders) return fallback;
        for (let i = 0; i < headers.length; i++) {
            const h = headers[i];
            if (excludes.some(ex => h.includes(ex))) continue;
            if (needles.some(n => h.includes(n))) return i;
        }
        return -1;
    };
    const cellAt = (tds, idx) => (idx >= 0 && idx < tds.length ? tds[idx] : null);
    const iCode = findIdx(['ma lop', 'lop'], 1);
    const iSess = findIdx(['buoi'], 2);
    const iMain = findIdx(['giang vien chinh', 'giang vien & tro giang', 'giang vien'], 4, ['ghi chu']);
    const iTa = findIdx(['tro giang'], 5, ['ghi chu']);
    const iBlock = findIdx(['khoi'], 6);
    const iZaloDl = findIdx(['deadline zalo'], 7);
    const iZalo = findIdx(['nx zalo', 'nhan xet zalo'], 8, ['deadline']);
    const iLmsDl = findIdx(['deadline lms'], 9);
    const iLms = findIdx(['nx lms', 'nhan xet lms'], 10, ['deadline']);
    const iIssue = findIdx(['mo ta van de', 'te/tf/qc', 'ghi chu qc'], 11);
    let iEval = findIdx(['tinh trang danh gia', 'tinh trang kiem tra', 'trang thai danh gia'], -1);
    if (iEval < 0 && hasHeaders) {
        iEval = headers.findIndex(h => h === 'tinh trang');
    }
    const nowMs = Date.now();

    const normCode = (v) => clean(v).toUpperCase().replace(/[\\u2013\\u2014]/g, '-').replace(/\\s+/g, '');

    const extractClassCode = (tr, td) => {
        let linkTxt = '';
        if (td && typeof td.querySelector === 'function') {
            const link = td.querySelector('a.cnx-class-link');
            if (link) {
                linkTxt = clean(link.innerText || link.textContent);
            }
        }
        const attrCode = clean(tr.getAttribute ? tr.getAttribute('data-class-code') : '');
        if (linkTxt && attrCode) {
            return normCode(linkTxt) === normCode(attrCode) ? linkTxt : '';
        }
        if (linkTxt) return linkTxt;
        if (attrCode) return attrCode.toUpperCase();
        const raw = String((td && (td.innerText || td.textContent)) || '');
        const firstLine = raw.split(/\\r?\\n/).map(s => s.trim()).find(Boolean) || '';
        return clean(firstLine.replace(/\\s+(?:robotics|coding|art)\\b.*$/i, '').replace(/\\s+\\d+\\s*hs\\b.*$/i, ''));
    };

    const extractSessionNumber = (tr, td) => {
        const rawAttr = clean(tr.getAttribute ? tr.getAttribute('data-session-num') : '');
        const attrNum = /^\\d+$/.test(rawAttr) && Number(rawAttr) > 0 ? String(Number(rawAttr)) : '';
        const raw = String((td && (td.innerText || td.textContent)) || '');
        const firstLine = raw.split(/\\r?\\n/).map(s => s.trim()).find(Boolean) || '';
        let cellNum = '';
        let cellZero = false;
        if (firstLine) {
            const f = fold(firstLine);
            const bare = f.match(/^(\\d{1,2})$/);
            if (bare) {
                const n = Number(bare[1]);
                if (n > 0) cellNum = String(n);
                else cellZero = true;
            } else {
                const prefixed = f.match(/^b(?:uoi)?\\.?\\s*(\\d{1,2})(?=$|[\\s/.,:;-])/);
                if (prefixed) {
                    const n = Number(prefixed[1]);
                    if (n > 0) cellNum = String(n);
                    else cellZero = true;
                }
            }
        }
        if (attrNum) {
            if (cellZero || (cellNum && cellNum !== attrNum)) return '';
            return attrNum;
        }
        if (cellNum) return cellNum;
        return '';
    };

    const extractInstructors = (tr, mainTd, taTd) => {
        const attrMain = clean(tr.getAttribute ? tr.getAttribute('data-main-instructor') : '');
        const attrTa = clean(tr.getAttribute ? tr.getAttribute('data-ast-instructor') : '');
        if (attrMain || attrTa) {
            return { mainTeacher: attrMain, assistantTeacher: attrTa };
        }
        const hasRolePills = Boolean(
            mainTd && typeof mainTd.querySelector === 'function' &&
            mainTd.querySelector('.role-pill.role-lec, .role-pill.role-ta')
        );
        const rawMainText = String((mainTd && (mainTd.innerText || mainTd.textContent)) || '');
        const lines = rawMainText.split(/\\r?\\n/).map(s => s.trim()).filter(Boolean);
        const isLec = (s) => /^LEC(?:$|[:\\s-])/.test(s) || /^lec\\s*:/i.test(s);
        const isTa = (s) => /^TA(?:$|[:\\s-])/.test(s) || /^ta\\s*:/i.test(s);
        const hasMarker = lines.some(l => isLec(l) || isTa(l));
        if (iTa >= 0 && iTa !== iMain && !hasRolePills && !hasMarker) {
            return {
                mainTeacher: clean(rawMainText),
                assistantTeacher: clean(taTd ? (taTd.innerText || taTd.textContent) : ''),
            };
        }
        // Merged "Giảng viên & Trợ giảng" column without data-* attributes
        let mainTeacher = '';
        let assistantTeacher = '';
        const isRoleToken = (s) => /^(?:LEC|TA)$/i.test(clean(s));
        const readAfterRolePill = (pill) => {
            if (!pill) return '';
            const parts = [];
            let node = pill.nextSibling;
            while (node) {
                if (node.nodeType === 1) {
                    const tag = String(node.tagName || '').toUpperCase();
                    if (tag === 'BR') break;
                    if (
                        (node.classList && node.classList.contains('role-pill')) ||
                        (typeof node.querySelector === 'function' && node.querySelector('.role-pill'))
                    ) {
                        break;
                    }
                    const t = clean(node.innerText || node.textContent);
                    if (t && !isRoleToken(t)) parts.push(t);
                    if (parts.length > 0 && (tag === 'DIV' || tag === 'P' || tag === 'LI')) break;
                } else if (node.nodeType === 3) {
                    const t = clean(node.textContent);
                    if (t && !isRoleToken(t)) parts.push(t);
                }
                node = node.nextSibling;
            }
            return clean(parts.join(' '));
        };
        if (hasRolePills && mainTd && typeof mainTd.querySelector === 'function') {
            const lecPill = mainTd.querySelector('.role-pill.role-lec');
            if (lecPill) {
                mainTeacher = readAfterRolePill(lecPill);
            }
            const taPill = mainTd.querySelector('.role-pill.role-ta');
            if (taPill) {
                assistantTeacher = readAfterRolePill(taPill);
            }
            return { mainTeacher, assistantTeacher };
        }
        if (!hasMarker) {
            return {
                mainTeacher: clean(lines.join(' ')),
                assistantTeacher: (iTa >= 0 && iTa !== iMain)
                    ? clean(taTd ? (taTd.innerText || taTd.textContent) : '')
                    : '',
            };
        }
        for (let idx = 0; idx < lines.length; idx++) {
            const ln = lines[idx];
            if (isLec(ln) && !mainTeacher) {
                const rest = ln.replace(/^(?:LEC[:\\s-]*|lec\\s*:\\s*)/, '').replace(/\\s+(?:TA(?:\\b|:)|ta\\s*:).*$/, '').trim();
                if (rest && !isRoleToken(rest)) mainTeacher = rest;
                else if (idx + 1 < lines.length && !isTa(lines[idx + 1]) && !isRoleToken(lines[idx + 1])) mainTeacher = lines[idx + 1];
            } else if (isTa(ln) && !assistantTeacher) {
                const rest = ln.replace(/^(?:TA[:\\s-]*|ta\\s*:\\s*)/, '').trim();
                if (rest && !isRoleToken(rest)) assistantTeacher = rest;
                else if (idx + 1 < lines.length && !isLec(lines[idx + 1]) && !isRoleToken(lines[idx + 1])) assistantTeacher = lines[idx + 1];
            }
        }
        return { mainTeacher: clean(mainTeacher), assistantTeacher: clean(assistantTeacher) };
    };

    const extractBlock = (tr, blockTd) => {
        const attrBlock = clean(tr.getAttribute ? tr.getAttribute('data-block') : '');
        if (iBlock === iCode) {
            if (attrBlock) return attrBlock;
            if (blockTd && typeof blockTd.querySelector === 'function') {
                const badge = blockTd.querySelector('.cs-badge');
                if (badge) return clean(badge.innerText || badge.textContent);
            }
            return '';
        }
        return clean(blockTd ? (blockTd.innerText || blockTd.textContent) : '') || attrBlock;
    };

    const extractCheckerNote = (td) => {
        if (!td) return '';
        let hasNoteAttr = false;
        let raw = '';
        if (typeof td.hasAttribute === 'function' && td.hasAttribute('data-current-note')) {
            hasNoteAttr = true;
            raw = String(td.getAttribute('data-current-note') || '');
        } else if (typeof td.querySelector === 'function') {
            const inner = td.querySelector('.note-cell[data-note-type="checker"]');
            if (inner && typeof inner.hasAttribute === 'function' && inner.hasAttribute('data-current-note')) {
                hasNoteAttr = true;
                raw = String(inner.getAttribute('data-current-note') || '');
            }
        }
        if (hasNoteAttr) {
            const trimmed = raw.trim();
            if (trimmed.startsWith('"') && trimmed.endsWith('"')) {
                try {
                    const parsed = JSON.parse(trimmed);
                    if (typeof parsed === 'string') raw = parsed;
                } catch (_e) {}
            }
        } else {
            raw = String(td.innerText || td.textContent || '');
        }
        const cleaned = clean(raw);
        const f = fold(cleaned);
        if (f === '+ ghi chu qc' || f === 'ghi chu qc') return '';
        return cleaned;
    };

    const isDeadlineExpired = (td) => {
        if (!td) return false;
        const el = (typeof td.querySelector === 'function' ? td.querySelector('[data-deadline]') : null) || td;
        const raw = el.getAttribute ? (el.getAttribute('data-deadline') || '') : '';
        if (/^\\d{9,13}$/.test(raw.trim())) {
            const num = Number(raw.trim());
            const ms = num > 1e11 ? num : num * 1000;
            if (Number.isFinite(ms)) return ms < nowMs;
        }
        return /qua han|het han|tre|muon/i.test(fold(td.innerText || ''));
    };

    const rows = [];
    for (const tr of document.querySelectorAll('table tbody tr')) {
        const tds = Array.from(tr.querySelectorAll('td'));
        if (tds.length < 6) continue;
        const codeTd = cellAt(tds, iCode);
        const code = extractClassCode(tr, codeTd);
        if (!code) continue;
        const zaloTd = cellAt(tds, iZalo);
        const lmsTd = cellAt(tds, iLms);
        const zaloCb = zaloTd ? zaloTd.querySelector('input[type="checkbox"]') : null;
        const lmsCb = lmsTd ? lmsTd.querySelector('input[type="checkbox"]') : null;
        const evalTd = cellAt(tds, iEval);
        const evalText = clean(evalTd ? (evalTd.innerText || evalTd.textContent) : '');
        const zaloChecked = zaloCb ? Boolean(zaloCb.checked) : null;
        const lmsChecked = lmsCb ? Boolean(lmsCb.checked) : null;
        const { mainTeacher, assistantTeacher } = extractInstructors(tr, cellAt(tds, iMain), cellAt(tds, iTa));
        const attrZaloLate = (tr.getAttribute ? tr.getAttribute('data-zalo-late') : '') === '1';
        const attrLmsLate = (tr.getAttribute ? tr.getAttribute('data-lms-late') : '') === '1';
        rows.push({
            class_code: code,
            session_number: extractSessionNumber(tr, cellAt(tds, iSess)),
            main_teacher: mainTeacher,
            assistant_teacher: assistantTeacher,
            block: extractBlock(tr, cellAt(tds, iBlock)),
            nx_zalo_checked: zaloChecked,
            nx_lms_checked: lmsChecked,
            zalo_overdue: zaloChecked === false && (attrZaloLate || isDeadlineExpired(cellAt(tds, iZaloDl)) || /tre|qua han|chua nhan xet zalo/i.test(fold(evalText))),
            lms_overdue: lmsChecked === false && (attrLmsLate || isDeadlineExpired(cellAt(tds, iLmsDl)) || /tre|qua han|chua nhan xet lms/i.test(fold(evalText))),
            qc_issue_note: extractCheckerNote(cellAt(tds, iIssue)),
            evaluation_status: evalText,
        });
    }
    return rows;
}"""

_EXTRACT_INDEX_CARDS_JS = """() => {
    const clean = (s) => String(s || '').replace(/\\s+/g, ' ').trim();
    return Array.from(document.querySelectorAll('div.regular-class')).map(el => ({
        classCode: clean(el.getAttribute('data-class-code') || el.getAttribute('data-class') || ''),
        block: clean(el.getAttribute('data-block') || ''),
        instructor: clean(el.getAttribute('data-instructor') || el.getAttribute('data-teacher') || ''),
        ta: clean(el.getAttribute('data-ta') || el.getAttribute('data-assistant') || ''),
        sessionNumber: clean(el.getAttribute('data-session-number') || el.getAttribute('data-session') || ''),
        specialEvent: clean(el.getAttribute('data-special-event') || ''),
        text: clean(el.innerText || '').slice(0, 200),
    }));
}"""

_LMS_SCAN_CLASS_JS = """async ({ token, endpoint, classId, isCoding, spckExempt, isLego, nowMs }) => {
    const cleanTok = String(token || '').trim();
    const bearerHeader = cleanTok.startsWith('Bearer ') ? cleanTok : `Bearer ${cleanTok}`;
    const rawTokenHeader = cleanTok.replace(/^Bearer\\s+/i, '');
    const gql = async (query, variables) => {
        const ctrl = new AbortController();
        const timer = setTimeout(() => ctrl.abort(), 15000);
        try {
            const resp = await fetch(endpoint, {
                method: 'POST',
                headers: {
                    'Content-Type': 'application/json',
                    'authorization': bearerHeader,
                    'token': rawTokenHeader,
                },
                body: JSON.stringify({ query, variables: variables || {} }),
                signal: ctrl.signal,
            });
            if (!resp.ok) {
                return { data: null, errors: [`HTTP ${resp.status}`] };
            }
            const j = await resp.json();
            return { data: j.data || null, errors: (j.errors || []).map(e => String(e.message || '')).slice(0, 3) };
        } catch (err) {
            return { data: null, errors: [String((err && err.name) || 'FetchError')] };
        } finally {
            clearTimeout(timer);
        }
    };
    const stripHtml = (s) => String(s || '').replace(/<[^>]+>/g, ' ').replace(/&nbsp;/gi, ' ').replace(/\\s+/g, ' ').trim();
    const fold = (s) => String(s || '').normalize('NFD').replace(/[\\u0300-\\u036f]/g, '').replace(/[đĐ]/g, 'd').toLowerCase().replace(/[^a-z0-9\\s]/g, ' ').replace(/\\s+/g, ' ').trim();
    const toEpochMs = (v) => {
        if (!v) return null;
        if (typeof v === 'number' && v > 0) return v > 1e12 ? v : v * 1000;
        const st = String(v).trim();
        if (/^\\d{10,13}$/.test(st)) {
            const n = Number(st);
            return n > 1e12 ? n : n * 1000;
        }
        const parsed = Date.parse(st);
        return Number.isFinite(parsed) ? parsed : null;
    };
    const parseSlotCompletionMs = (slot) => {
        if (!slot) return null;
        const endMs = toEpochMs(slot.endTime);
        if (endMs !== null) return endMs;
        const startMs = toEpochMs(slot.startTime);
        if (startMs !== null) return startMs + 2 * 3600 * 1000;
        return toEpochMs(slot.date);
    };
    const isSlotCancelled = (slot) => {
        if (!slot) return false;
        if (slot.isCancelled === true || slot.cancelled === true) return true;
        return /cancel/i.test(String(slot.status || ''));
    };
    const toVnDateIso = (ms) => {
        if (!ms) return '';
        const d = new Date(ms + 7 * 3600 * 1000);
        return `${d.getUTCFullYear()}-${String(d.getUTCMonth() + 1).padStart(2, '0')}-${String(d.getUTCDate()).padStart(2, '0')}`;
    };
    const analyzeL14Ranking = (summaryHtml, rosterNames) => {
        const normNames = (rosterNames || []).map(n => fold(n)).filter(n => n.split(' ').length >= 2);
        const text = String(summaryHtml || '')
            .replace(/<li[^>]*>/gi, '\\n1. ')
            .replace(/<br\\s*\\/?>|<\\/p>|<\\/div>|<\\/li>/gi, '\\n')
            .replace(/<[^>]+>/g, ' ')
            .replace(/&nbsp;/gi, ' ');
        const presentRanks = new Set();
        const fullNameRanks = new Set();
        const incompleteNameRanks = new Set();
        let rankCounter = 0;
        const hasOl = /<ol\\b/i.test(String(summaryHtml || ''));
        for (const rawLine of text.split(/\\r?\\n/)) {
            const line = rawLine.trim();
            if (!line) continue;
            let rank = null;
            const mNum = line.match(/^(?:top\\s*|hang\\s*|giai\\s*|no\\.?\\s*|#)?([123])\\s*[\\).:\\-–]|^giai\\s*(nhat|nhi|ba)\\b/i);
            if (mNum) {
                if (mNum[1]) rank = Number(mNum[1]);
                else if (mNum[2]) rank = /nhat/i.test(mNum[2]) ? 1 : (/nhi/i.test(mNum[2]) ? 2 : 3);
            } else if (/🥇/.test(line)) rank = 1;
            else if (/🥈/.test(line)) rank = 2;
            else if (/🥉/.test(line)) rank = 3;
            else if (hasOl && rankCounter < 3) { rankCounter += 1; rank = rankCounter; }
            if (!rank || rank < 1 || rank > 3) continue;
            presentRanks.add(rank);
            const foldedLine = fold(line);
            const matchedFull = normNames.some(rn => foldedLine.includes(rn));
            if (matchedFull) fullNameRanks.add(rank);
            else incompleteNameRanks.add(rank);
        }
        return {
            presentRanks: Array.from(presentRanks).sort(),
            fullNameRanks: Array.from(fullNameRanks).sort(),
            incompleteNameRanks: Array.from(incompleteNameRanks).sort(),
            hasExplicitRanking: presentRanks.size > 0,
            rosterNameCount: normNames.length,
        };
    };

    const detQ = `query($id:ID!){classesById(id:$id){id name status course{name} teachers{isActive role{name} teacher{id fullName username}} students{activeInClass student{id fullName}} slots{_id index date startTime endTime summary teachers{isActive role{name} teacher{id fullName username}} teacherAttendance{status teacher{id fullName username}} studentAttendance{status comment commentByAreas{type grade content courseProcessCheckpointEvaluationId checkpoint{checkpointScore practiceScore}} student{id}}}}}`;
    const detRes = await gql(detQ, { id: classId });
    const cls = detRes.data && detRes.data.classesById;
    if (!cls) return { error: detRes.errors[0] || 'classesById returned null' };

    const activeStudents = (cls.students || []).filter(s => s && s.activeInClass !== false && s.student && s.student.id);
    const activeIds = new Set(activeStudents.map(s => String(s.student.id)));
    const rosterNames = activeStudents.map(s => String(s.student.fullName || ''));

    const slots = cls.slots || [];
    const past = [];
    const future = [];
    for (let i = 0; i < slots.length; i++) {
        const s = slots[i] || {};
        if (isSlotCancelled(s)) continue;
        const sn = typeof s.index === 'number' ? s.index + 1 : i + 1;
        const ms = parseSlotCompletionMs(s);
        const item = { sn, ms, s };
        if (ms !== null && ms <= nowMs) past.push(item);
        else future.push(item);
    }
    past.sort((a, b) => (a.ms - b.ms) || (a.sn - b.sn));
    future.sort((a, b) => ((a.ms || 0) - (b.ms || 0)) || (a.sn - b.sn));

    const futureSlotTeachers = [];
    for (let i = future.length - 1; i >= 0; i--) {
        for (const t of (future[i].s.teachers || [])) futureSlotTeachers.push(t);
    }
    const allSlotAtt = [];
    for (let i = slots.length - 1; i >= 0; i--) {
        for (const ta of (slots[i].teacherAttendance || [])) allSlotAtt.push(ta);
    }

    let curSession = 0;
    let latestSlotDateIso = '';
    let latestSlotAtt = [];
    let attendanceStatus = 'NOT_STARTED';
    let attendanceUnmarked = 0;
    let attendedCount = 0;
    let missingLmsComments = 0;
    let outerOnlyComments = 0;
    let latestSummaryRaw = '';
    let lesson14Ranking = null;

    if (past.length > 0) {
        const latest = past[past.length - 1];
        curSession = latest.sn;
        latestSlotDateIso = toVnDateIso(latest.ms);
        latestSlotAtt = latest.s.teacherAttendance || [];
        latestSummaryRaw = curSession === 14 ? '' : stripHtml(latest.s.summary || '');
        if (curSession === 14) {
            lesson14Ranking = analyzeL14Ranking(latest.s.summary || '', rosterNames);
        }

        let present = 0, absent = 0, unmarked = 0;
        for (const a of (latest.s.studentAttendance || [])) {
            const sid = String((a && a.student && a.student.id) || '');
            if (activeIds.size > 0 && sid && !activeIds.has(sid)) continue;
            const st = String((a && a.status) || '').trim().toUpperCase();
            if (/ATTEND|PRESENT|LATE|ON_TIME/.test(st)) {
                present += 1;
                if (curSession < 14) {
                    const oc = stripHtml(a.comment || '');
                    const areas = Array.isArray(a.commentByAreas) ? a.commentByAreas : [];
                    const hasInner = areas.some(ar => ar && stripHtml(ar.content || '').length > 0);
                    if (!oc && !hasInner) missingLmsComments += 1;
                    else if (oc && !hasInner) outerOnlyComments += 1;
                }
            } else if (/ABSENT|EXCUS|OFF/.test(st)) {
                absent += 1;
            } else {
                unmarked += 1;
            }
        }
        attendedCount = present;
        attendanceUnmarked = unmarked;
        if (present === 0 && absent === 0) attendanceStatus = 'MISSING';
        else if (unmarked > 0) attendanceStatus = 'PARTIAL';
        else attendanceStatus = 'OK';
    }

    // BTVN & Checkpoint (Coding)
    let btvnUngraded = 0, btvnRedo = 0, cpUngraded = 0, lmsGradedBtvnCells = 0;
    if (isCoding && curSession > 0) {
        const subQ = `query($p:FindStudentSubmissionByClassQuery){findStudentSubmissionByClass(payload:$p){lessons{id type} students{id studentUid} submissions{status score lessonId studentUid}}}`;
        const subRes = await gql(subQ, { p: { classId } });
        const sd = subRes.data && subRes.data.findStudentSubmissionByClass;
        if (sd) {
            const lmap = new Map();
            for (const l of (sd.lessons || [])) {
                if (l && l.id) lmap.set(String(l.id), String(l.type || '').toUpperCase());
            }
            const uidMap = new Map();
            for (const st of (sd.students || [])) {
                if (st && st.studentUid) uidMap.set(String(st.studentUid), String(st.id || ''));
            }
            for (const sub of (sd.submissions || [])) {
                const mappedId = uidMap.get(String(sub.studentUid || '')) || '';
                if (activeIds.size > 0 && mappedId && !activeIds.has(mappedId)) continue;
                const sst = String(sub.status || '').trim().toUpperCase();
                const lt = lmap.get(String(sub.lessonId || '')) || '';
                if (sst === 'SUBMITTED' || sst === 'RE_SUBMITTED' || sst === 'RESUBMITTED') {
                    if (lt === 'CHECKPOINT') cpUngraded += 1;
                    else btvnUngraded += 1;
                } else if (sst === 'REDO') {
                    btvnRedo += 1;
                } else if (sst === 'MARKED' || (sub.score !== null && sub.score !== undefined)) {
                    lmsGradedBtvnCells += 1;
                }
            }
        }
    }

    // SPCK works (session >= 12, non-exempt): query per sessionId (DEC-043 avoids 20-row class-wide cap)
    let spckMissingUpload = 0, spckMissingComment = 0;
    const spckMissingUploadBySession = {};
    const spckMissingCommentBySession = {};
    if (curSession >= 12 && !spckExempt) {
        const workQ = `query findAllStudentWorks($sessionId:String,$studentId:String){findAllStudentWorks(payload:{classSessionId_equals:$sessionId,studentId_equals:$studentId}){data{studentId classSessionId isDeleted latestData{comment} publishedData{comment}}}}`;
        const WORK_CAP = 20;
        const fetchWorksForSlot = async (sessionId, expectedStudentIds) => {
            if (!sessionId) return [];
            const firstRes = await gql(workQ, { sessionId });
            const rawWorks = ((firstRes.data && firstRes.data.findAllStudentWorks && firstRes.data.findAllStudentWorks.data) || []).filter(w => w && !w.isDeleted);
            const seenStudentIds = new Set(rawWorks.map(w => String(w.studentId || '')).filter(Boolean));
            const allWorks = [...rawWorks];
            const needsPerStudentCheck = rawWorks.length >= WORK_CAP
                ? Array.from(expectedStudentIds)
                : Array.from(expectedStudentIds).filter(sid => !seenStudentIds.has(sid));
            if (rawWorks.length >= WORK_CAP) {
                for (const sid of needsPerStudentCheck) {
                    if (seenStudentIds.has(sid)) continue;
                    const singleRes = await gql(workQ, { sessionId, studentId: sid });
                    const sWorks = ((singleRes.data && singleRes.data.findAllStudentWorks && singleRes.data.findAllStudentWorks.data) || []).filter(w => w && !w.isDeleted);
                    for (const sw of sWorks) {
                        allWorks.push(sw);
                        if (sw.studentId) seenStudentIds.add(String(sw.studentId));
                    }
                }
            }
            return allWorks;
        };
        const targetSessions = isLego ? [13, 14] : [12, 13, 14];
        const targetPastItems = past.filter(item => targetSessions.includes(item.sn));
        if (isLego) {
            const requiredIds = new Set();
            for (const item of targetPastItems) {
                for (const a of (item.s.studentAttendance || [])) {
                    const sid = String((a && a.student && a.student.id) || '');
                    if (!sid || (activeIds.size > 0 && !activeIds.has(sid))) continue;
                    if (/ATTEND|PRESENT|LATE|ON_TIME/.test(String(a.status || '').toUpperCase())) requiredIds.add(sid);
                }
            }
            const uploadedIds = new Set();
            const commentedIds = new Set();
            for (const item of targetPastItems) {
                const slotId = String((item.s && item.s._id) || '');
                const slotWorks = await fetchWorksForSlot(slotId, requiredIds);
                for (const w of slotWorks) {
                    const sid = String(w.studentId || '');
                    if (!sid || (activeIds.size > 0 && !activeIds.has(sid))) continue;
                    uploadedIds.add(sid);
                    const workCmt = stripHtml((w.latestData && w.latestData.comment) || (w.publishedData && w.publishedData.comment));
                    if (workCmt) commentedIds.add(sid);
                }
            }
            for (const sid of requiredIds) {
                if (!uploadedIds.has(sid)) spckMissingUpload += 1;
            }
            for (const sid of uploadedIds) {
                if (!commentedIds.has(sid)) spckMissingComment += 1;
            }
        } else {
            for (const item of targetPastItems) {
                const presentIds = new Set();
                for (const a of (item.s.studentAttendance || [])) {
                    const sid = String((a && a.student && a.student.id) || '');
                    if (!sid || (activeIds.size > 0 && !activeIds.has(sid))) continue;
                    if (/ATTEND|PRESENT|LATE|ON_TIME/.test(String(a.status || '').toUpperCase())) presentIds.add(sid);
                }
                const slotId = String((item.s && item.s._id) || '');
                const slotWorks = await fetchWorksForSlot(slotId, presentIds);
                const uploadedIds = new Set();
                const commentedIds = new Set();
                for (const w of slotWorks) {
                    const sid = String(w.studentId || '');
                    if (!sid || (activeIds.size > 0 && !activeIds.has(sid))) continue;
                    uploadedIds.add(sid);
                    const workCmt = stripHtml((w.latestData && w.latestData.comment) || (w.publishedData && w.publishedData.comment));
                    if (workCmt) commentedIds.add(sid);
                }
                let sessMissingUpload = 0;
                let sessMissingComment = 0;
                for (const sid of presentIds) {
                    if (!uploadedIds.has(sid)) {
                        spckMissingUpload += 1;
                        sessMissingUpload += 1;
                    }
                }
                for (const sid of uploadedIds) {
                    if (!commentedIds.has(sid)) {
                        spckMissingComment += 1;
                        sessMissingComment += 1;
                    }
                }
                if (sessMissingUpload > 0) spckMissingUploadBySession[String(item.sn)] = sessMissingUpload;
                if (sessMissingComment > 0) spckMissingCommentBySession[String(item.sn)] = sessMissingComment;
            }
        }
    }

    // Session 14 letters
    let s14MissingLetters = 0;
    if (curSession >= 14 && activeIds.size > 0) {
        const letQ = `query($cid:String!){findStudentLettersPagination(payload:{classId_equals:$cid,pageIndex:0,itemsPerPage:100}){data{studentId content approvedContent macros{key value}}}}`;
        const lRes = await gql(letQ, { cid: classId });
        const letters = (lRes.data && lRes.data.findStudentLettersPagination && lRes.data.findStudentLettersPagination.data) || [];
        const covered = new Set();
        for (const lt of letters) {
            if (!lt || !lt.studentId) continue;
            const hasContent = stripHtml(lt.approvedContent || lt.content || '').length >= 20
                || (Array.isArray(lt.macros) && lt.macros.some(m => m && stripHtml(m.value || '').length >= 5));
            if (hasContent) covered.add(String(lt.studentId));
        }
        for (const sid of activeIds) {
            if (!covered.has(sid)) s14MissingLetters += 1;
        }
    }

    return {
        class_code: String(cls.name || ''),
        lms_class_id: String(cls.id || classId),
        course_name: String((cls.course && cls.course.name) || ''),
        current_session: curSession,
        latest_slot_date_iso: latestSlotDateIso,
        active_student_count: activeIds.size,
        attended_count: attendedCount,
        attendance_status: attendanceStatus,
        attendance_unmarked_count: attendanceUnmarked,
        latest_summary_raw: latestSummaryRaw,
        lesson14_ranking: lesson14Ranking,
        missing_lms_comments_count: missingLmsComments,
        outer_only_comments_count: outerOnlyComments,
        btvn_ungraded_count: btvnUngraded,
        btvn_redo_count: btvnRedo,
        checkpoint_ungraded_count: cpUngraded,
        lms_graded_btvn_cells: lmsGradedBtvnCells,
        spck_missing_upload_count: spckMissingUpload,
        spck_missing_comment_count: spckMissingComment,
        spck_missing_upload_by_session: spckMissingUploadBySession,
        spck_missing_comment_by_session: spckMissingCommentBySession,
        is_lego_robotics: Boolean(isLego),
        s14_missing_letter_count: s14MissingLetters,
        lms_class_teachers: cls.teachers || [],
        lms_future_slot_teachers: futureSlotTeachers,
        lms_latest_slot_attendance: latestSlotAtt,
        lms_all_slot_attendance: allSlotAtt,
    };
}"""


async def _collect_teaching_overview(
    page: Any,
    job_id: int,
    job_repo: JobRepository,
    warnings: list[str],
) -> tuple[str, dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
    """Read Teaching `/check_nhanxet.php` (2 weeks) and `/index.php`. Strictly NO `/hocbu.php`."""
    bcnb_url = str(getattr(Config, "BCNB_URL", "") or "").strip()
    parsed = urlsplit(bcnb_url)
    origin = f"{parsed.scheme}://{parsed.netloc}" if parsed.scheme and parsed.netloc else DEFAULT_TEACHING_ORIGIN

    bcnb_rows_all: list[dict[str, Any]] = []
    index_by_class: dict[str, dict[str, Any]] = {}

    if not bcnb_url:
        warnings.append("Chưa cấu hình BCNB_URL; không đọc được dữ liệu Teaching.")
        return origin, index_by_class, {}

    await page.goto(bcnb_url, wait_until="domcontentloaded", timeout=30000)
    await _login_bcnb_if_needed(page)
    with contextlib.suppress(Exception):
        await page.wait_for_load_state("networkidle", timeout=10000)

    await job_repo.ensure_not_cancelled(job_id)
    try:
        cur_week, cur_year = await read_current_week_checked(page)
        cur_rows = await page.evaluate(_EXTRACT_BCNB_TABLE_JS)
        for row in cur_rows or []:
            if isinstance(row, dict):
                row["week"] = cur_week
                row["year"] = cur_year
                bcnb_rows_all.append(row)
        prev_week, prev_year = previous_iso_week(cur_week, cur_year)
        await select_week_checked(page, prev_week, prev_year)
        with contextlib.suppress(Exception):
            await page.wait_for_load_state("networkidle", timeout=8000)
        prev_rows = await page.evaluate(_EXTRACT_BCNB_TABLE_JS)
        for row in prev_rows or []:
            if isinstance(row, dict):
                row["week"] = prev_week
                row["year"] = prev_year
                bcnb_rows_all.append(row)
    except Exception:
        warnings.append("Không đọc đầy đủ 2 tuần check_nhanxet.php trên Teaching.")

    await job_repo.ensure_not_cancelled(job_id)
    try:
        await page.goto(urljoin(origin + "/", "index.php"), wait_until="domcontentloaded", timeout=25000)
        with contextlib.suppress(Exception):
            await page.wait_for_load_state("networkidle", timeout=8000)
        raw_cards = await page.evaluate(_EXTRACT_INDEX_CARDS_JS)
        index_by_class = parse_teaching_index_cards(raw_cards or [])
    except Exception:
        warnings.append("Không đọc được lịch dạy tuần /index.php trên Teaching.")

    return origin, index_by_class, parse_teaching_bcnb_rows(bcnb_rows_all)


async def _collect_teaching_class_details(
    page: Any,
    job_id: int,
    job_repo: JobRepository,
    classes_raw: Sequence[Mapping[str, Any]],
    warnings: list[str],
) -> dict[str, dict[str, Any]]:
    """Read per-class Teaching `/hocsinh.php` JSON checks (SPCK > B9 & Coding scores). Strictly GET, NO `/hocbu.php`."""
    details_by_class: dict[str, dict[str, Any]] = {}
    fetch_js = """async ({ classCode, needScores, needProject, timeoutMs }) => {
        const getJson = async (path) => {
            const ctrl = new AbortController();
            const timer = setTimeout(() => ctrl.abort(), timeoutMs);
            try {
                const resp = await fetch(path, { credentials: 'include', signal: ctrl.signal });
                if (!resp.ok) throw new Error('HTTP ' + resp.status);
                const text = await resp.text();
                return JSON.parse(text);
            } finally {
                clearTimeout(timer);
            }
        };
        const out = { active_teaching_students_count: null, exercises: [], scores: [], project: null, tasks: [], task_progress: {}, fetch_error: false };
        try {
            if (needProject) {
                const students = await getJson('/hocsinh.php?get_students_of_class=1&class_code=' + encodeURIComponent(classCode));
                if (Array.isArray(students)) {
                    const active = students.filter(s => !/nghi|bao\\s*luu|inactive|dropped|chuyen\\s*lop/i.test(String((s && s.status) || '').toLowerCase()));
                    out.active_teaching_students_count = active.length;
                }
                const proj = await getJson('/hocsinh.php?get_duan_project=1&class_code=' + encodeURIComponent(classCode));
                if (proj && typeof proj === 'object' && !Array.isArray(proj) && Number(proj.id || 0) > 0) {
                    out.project = proj;
                    const pid = Number(proj.id);
                    const [tasks, prog] = await Promise.all([
                        getJson('/hocsinh.php?get_duan_tasks=1&project_id=' + encodeURIComponent(String(pid))).catch(() => []),
                        getJson('/hocsinh.php?get_duan_task_progress=1&project_id=' + encodeURIComponent(String(pid))).catch(() => ({})),
                    ]);
                    out.tasks = Array.isArray(tasks) ? tasks : [];
                    out.task_progress = (prog && typeof prog === 'object' && !Array.isArray(prog)) ? prog : {};
                }
            }
            if (needScores) {
                const [ex, sc] = await Promise.all([
                    getJson('/hocsinh.php?get_class_exercises=1&class_code=' + encodeURIComponent(classCode)).catch(() => []),
                    getJson('/hocsinh.php?get_scores=1&class_code=' + encodeURIComponent(classCode)).catch(() => []),
                ]);
                out.exercises = Array.isArray(ex) ? ex : [];
                out.scores = Array.isArray(sc) ? sc : [];
            }
        } catch (_err) {
            out.fetch_error = true;
        }
        return out;
    }"""

    total = max(1, len(classes_raw))
    for idx, cls in enumerate(classes_raw):
        await job_repo.ensure_not_cancelled(job_id)
        code = normalize_class_code(str(cls.get("class_code") or ""))
        if not code:
            continue
        course_name = _clean_text(cls.get("course_name"))
        cur_session = int(cls.get("current_session") or 0)
        is_coding = not is_robotics_class(code, course_name)
        need_project = cur_session >= 10 and not is_spck_exempt_class(code, course_name)
        if not is_coding and not need_project:
            continue
        try:
            res = await page.evaluate(
                fetch_js,
                {
                    "classCode": code,
                    "needScores": is_coding,
                    "needProject": need_project,
                    "timeoutMs": TEACHING_CLASS_TIMEOUT_MS,
                },
            )
            if isinstance(res, dict):
                details_by_class[code] = res
                if res.get("fetch_error"):
                    warnings.append(f"Không đọc đủ dữ liệu Teaching cho lớp {code}.")
        except Exception:
            details_by_class[code] = {"fetch_error": True}
            warnings.append(f"Lỗi kết nối Teaching khi kiểm tra lớp {code}.")
        if (idx + 1) % 8 == 0:
            pct = min(95, 80 + int(((idx + 1) / total) * 15))
            await job_repo.update_job(
                job_id,
                progress=pct,
                message=f"Đang đối chiếu Teaching ({idx + 1}/{total} lớp)...",
            )
    return details_by_class


async def _collect_lms_campus_data(
    page: Any,
    job_id: int,
    job_repo: JobRepository,
    warnings: list[str],
    now_ms: int,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Read active teachers directory and all RUNNING classes from MindX LMS GraphQL."""
    captured_auth: dict[str, str] = {}
    resolved_centres: list[str] = _extract_lms_centres_from_config()
    listener = _create_lms_graphql_request_sniffer(captured_auth, resolved_centres)
    state: dict[str, Any] = {
        "eval_page": page,
        "temp_page": None,
        "listener_page": None,
        "pre_resolved_token": "",
    }
    try:
        auth_status = await _open_and_authenticate_lms_page(
            page,
            state=state,
            captured_auth=captured_auth,
            request_listener=listener,
        )
        eval_page = state["eval_page"]
        token = captured_auth.get("token") or await _extract_pre_resolved_lms_token(eval_page)
        if not token:
            warnings.append(f"Không lấy được phiên đăng nhập MindX LMS ({auth_status}).")
            return [], []

        roster_js = """async ({ token, endpoint, centres, maxClasses }) => {
            const cleanTok = String(token || '').trim();
            const bearerHeader = cleanTok.startsWith('Bearer ') ? cleanTok : `Bearer ${cleanTok}`;
            const rawTokenHeader = cleanTok.replace(/^Bearer\\s+/i, '');
            const gql = async (query, variables) => {
                const ctrl = new AbortController();
                const timer = setTimeout(() => ctrl.abort(), 15000);
                try {
                    const resp = await fetch(endpoint, {
                        method: 'POST',
                        headers: {
                            'Content-Type': 'application/json',
                            'authorization': bearerHeader,
                            'token': rawTokenHeader,
                        },
                        body: JSON.stringify({ query, variables: variables || {} }),
                        signal: ctrl.signal,
                    });
                    if (!resp.ok) {
                        return { data: null, errors: [`HTTP ${resp.status}`] };
                    }
                    const j = await resp.json();
                    return { data: j.data || null, errors: (j.errors || []).map(e => String(e.message || '')).slice(0, 3) };
                } catch (err) {
                    return { data: null, errors: [String((err && err.name) || 'FetchError')] };
                } finally {
                    clearTimeout(timer);
                }
            };
            const cArg = Array.isArray(centres) && centres.length > 0 ? centres : undefined;
            const errors = [];

            const tQ = `query($c:[String],$p:Int){teachers(payload:{centres_in:$c,pageIndex:$p,itemsPerPage:100}){data{id fullName username email personalEmail phoneNumber isActive}}}`;
            const teachers = [];
            for (let pg = 0; pg < 5; pg++) {
                const tRes = await gql(tQ, { c: cArg, p: pg });
                if (tRes.errors && tRes.errors.length) errors.push(...tRes.errors.map(e => `teachers: ${e}`));
                const items = (tRes.data && tRes.data.teachers && tRes.data.teachers.data) || [];
                for (const item of items) {
                    if (item) teachers.push(item);
                }
                if (items.length < 100) break;
            }

            const cQ = `query($c:[String],$p:Int){classes(payload:{centre_in:$c,status_in:["RUNNING"],pageIndex:$p,itemsPerPage:50}){data{id name status course{name}} pagination{total}}}`;
            const running = [];
            for (let pg = 0; pg < 3 && running.length < maxClasses; pg++) {
                const cRes = await gql(cQ, { c: cArg, p: pg });
                if (cRes.errors && cRes.errors.length) errors.push(...cRes.errors.map(e => `classes: ${e}`));
                const items = (cRes.data && cRes.data.classes && cRes.data.classes.data) || [];
                for (const item of items) {
                    if (item && item.id && running.length < maxClasses) running.push(item);
                }
                if (items.length < 50) break;
            }
            return { teachers, running, errors: errors.slice(0, 5) };
        }"""
        roster = await eval_page.evaluate(
            roster_js,
            {
                "token": token,
                "endpoint": LMS_GRAPHQL_ENDPOINT,
                "centres": resolved_centres,
                "maxClasses": MAX_TEACHER_OPS_CLASSES,
            },
        )
        lms_teachers = list((roster or {}).get("teachers") or [])
        running_classes = list((roster or {}).get("running") or [])
        for gql_err in (roster or {}).get("errors") or []:
            warnings.append(f"Cảnh báo LMS GraphQL: {gql_err}")
        if not running_classes:
            warnings.append("Không tìm thấy lớp RUNNING nào trên MindX LMS.")
            return lms_teachers, []

        classes_raw: list[dict[str, Any]] = []
        total = len(running_classes)
        for idx, item in enumerate(running_classes):
            await job_repo.ensure_not_cancelled(job_id)
            cid = _clean_text(item.get("id"))
            cname = _clean_text(item.get("name"))
            course_name = _clean_text((item.get("course") or {}).get("name"))
            if not cid:
                continue
            try:
                detail = await eval_page.evaluate(
                    _LMS_SCAN_CLASS_JS,
                    {
                        "token": token,
                        "endpoint": LMS_GRAPHQL_ENDPOINT,
                        "classId": cid,
                        "isCoding": not is_robotics_class(cname, course_name),
                        "spckExempt": is_spck_exempt_class(cname, course_name),
                        "isLego": is_lego_robotics_class(cname, course_name),
                        "nowMs": now_ms,
                    },
                )
                if isinstance(detail, dict) and not detail.get("error"):
                    classes_raw.append(detail)
                else:
                    warnings.append(f"Không đọc được chi tiết LMS cho lớp {cname or cid}.")
            except Exception:
                warnings.append(f"Lỗi đọc LMS cho lớp {cname or cid}.")

            if (idx + 1) % 5 == 0 or idx + 1 == total:
                pct = min(78, 28 + int(((idx + 1) / max(1, total)) * 50))
                await job_repo.update_job(
                    job_id,
                    progress=pct,
                    message=f"Đang quét công việc LMS ({idx + 1}/{total} lớp)...",
                )
        return lms_teachers, classes_raw
    finally:
        await _cleanup_lms_eval_resources(
            state.get("listener_page"),
            listener,
            state.get("temp_page"),
        )


async def run_teacher_ops_sync(
    job_id: int,
    payload: Mapping[str, Any] | None = None,
    *,
    runtime: WorkerRuntime | None = None,
    external: ExternalGateways | None = None,
    job_repo: JobRepository | None = None,
    collector: Any = None,
    now_override: datetime | None = None,
) -> dict[str, Any]:
    """Execute one strictly read-only Teacher Operations Sync job (LMS + Teaching, NO /hocbu.php)."""
    del payload  # reserved for future scoped refresh options
    j_repo = job_repo or JobRepository()
    current_now = now_override or now_business()
    if current_now.tzinfo is None:
        current_now = current_now.replace(tzinfo=_VN_TZ)
    now_ms = int(current_now.timestamp() * 1000)

    if (
        os.getenv("ZALO_QUALITY_ISOLATED") == "1"
        and collector is None
        and external is None
    ):
        await j_repo.update_job(
            job_id,
            status="FAILED",
            message="Chế độ cô lập kiểm thử: không cho phép quét live LMS/Teaching.",
        )
        raise QualityIsolationViolation(
            "Không được chạy quét live Báo cáo GV khi ZALO_QUALITY_ISOLATED=1."
        )

    effective_external = external or (
        runtime.external if runtime is not None else ExternalGateways.production()
    )
    effective_runtime = (
        runtime
        if runtime is not None
        else WorkerRuntime(external=effective_external)
    )

    warnings: list[str] = []
    await j_repo.update_job(
        job_id,
        status="RUNNING",
        progress=5,
        message="Đang chuẩn bị cập nhật Báo cáo công việc Giáo viên...",
    )

    try:
        if collector is not None:
            collected = await collector(job_id, j_repo, warnings)
            teaching_origin = str(collected.get("teaching_origin") or DEFAULT_TEACHING_ORIGIN)
            teaching_index = dict(collected.get("teaching_index_by_class") or {})
            teaching_bcnb = dict(collected.get("teaching_bcnb_by_class") or {})
            lms_teachers = list(collected.get("lms_teachers") or [])
            classes_raw = list(collected.get("classes_raw") or [])
            teaching_details = dict(collected.get("teaching_details_by_class") or {})
        else:
            async with exclusive_browser_job(
                job_id,
                j_repo,
                waiting_message="Đang chờ tác vụ trình duyệt khác hoàn tất...",
                lock=effective_runtime.browser_lock,
                process_lock=effective_runtime.profile_lock,
            ):
                async with effective_runtime.external.browser.persistent_session() as session:
                    teaching_page = None
                    lms_page = None
                    try:
                        await j_repo.update_job(
                            job_id,
                            progress=10,
                            message="Đang đọc lịch dạy & BCNB trên Teaching...",
                        )
                        teaching_page = await session.new_page()
                        teaching_origin, teaching_index, teaching_bcnb = await _collect_teaching_overview(
                            teaching_page,
                            job_id,
                            j_repo,
                            warnings,
                        )

                        await j_repo.update_job(
                            job_id,
                            progress=25,
                            message="Đang quét danh bạ GV & các lớp đang chạy trên MindX LMS...",
                        )
                        lms_page = await session.new_page()
                        lms_teachers, classes_raw = await _collect_lms_campus_data(
                            lms_page,
                            job_id,
                            j_repo,
                            warnings,
                            now_ms,
                        )

                        await j_repo.update_job(
                            job_id,
                            progress=80,
                            message="Đang đối chiếu Dự án SPCK (>B9) & Điểm tổng kết trên Teaching...",
                        )
                        teaching_details = await _collect_teaching_class_details(
                            teaching_page,
                            job_id,
                            j_repo,
                            classes_raw,
                            warnings,
                        )
                    finally:
                        if lms_page is not None:
                            with contextlib.suppress(Exception):
                                await lms_page.close()
                        if teaching_page is not None:
                            with contextlib.suppress(Exception):
                                await teaching_page.close()

        await j_repo.ensure_not_cancelled(job_id)
        report = build_teacher_ops_report(
            classes_raw=classes_raw,
            lms_teachers=lms_teachers,
            teaching_index_by_class=teaching_index,
            teaching_bcnb_by_class=teaching_bcnb,
            teaching_details_by_class=teaching_details,
            generated_at=utc_iso(),
            warnings=warnings,
            teaching_origin=teaching_origin,
        )
        kpis = report["kpis"]
        final_status = "PARTIAL_SUCCESS" if warnings and kpis["total_classes"] > 0 else "SUCCESS"
        if kpis["total_classes"] == 0 and warnings:
            final_status = "PARTIAL_SUCCESS"
        summary_msg = (
            f"Đã cập nhật Báo cáo GV: {kpis['total_teachers']} GV · "
            f"{kpis['total_classes']} lớp ({kpis['teachers_with_issues']} GV có tồn đọng, "
            f"{kpis['btvn_ungraded_total']} BTVN chờ chấm)."
        )
        await j_repo.update_job(
            job_id,
            status=final_status,
            progress=100,
            message=summary_msg,
            results=json.dumps(report, ensure_ascii=False),
        )
        log_message(
            "Hoàn tất cập nhật Báo cáo công việc Giáo viên.",
            event="teacher_ops.sync_completed",
            job_id=job_id,
            total_teachers=kpis["total_teachers"],
            total_classes=kpis["total_classes"],
            teachers_with_issues=kpis["teachers_with_issues"],
            warning_count=len(warnings),
        )
        return report
    except JobCancelledError:
        await j_repo.update_job(
            job_id,
            status="CANCELLED",
            message="Đã hủy cập nhật Báo cáo công việc Giáo viên.",
        )
        raise
    except QualityIsolationViolation:
        raise
    except Exception as exc:
        log_message(
            "Cập nhật Báo cáo công việc Giáo viên thất bại.",
            level="ERROR",
            event="teacher_ops.sync_failed",
            job_id=job_id,
            error_type=type(exc).__name__,
        )
        await j_repo.update_job(
            job_id,
            status="FAILED",
            message="Không thể hoàn tất cập nhật Báo cáo GV; vui lòng kiểm tra phiên LMS/Teaching và thử lại.",
        )
        raise
