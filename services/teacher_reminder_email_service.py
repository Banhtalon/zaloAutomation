"""Audited, fail-closed SMTP reminder email service for individual teachers.

Strictly isolated from `report_email_service.MANAGER_EMAIL_ALLOWLIST`:
- Weekly manager reports keep their hardcoded manager allowlist untouched.
- Teacher reminder emails resolve the recipient strictly from the verified LMS
  teacher directory stored in the `TEACHER_OPS_SYNC` snapshot (never from raw
  client-supplied email strings).
- Requires explicit 2-step Preview -> Confirm Send with `preview_digest` (SHA-256)
  and `confirm_send=True`.
- Enforces 300s duplicate-send guard via `external_action_audit`, always closes
  every audit intent, contains 0 student PII, and never logs raw email addresses.
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping, Sequence
import csv
from email.message import EmailMessage
import hashlib
import html
import io
import os
import re
from typing import Any
from urllib.parse import quote
import uuid

from core.time_utils import now_business
from logger_utils import log_message
from repositories.audit_repository import AuditRepository
from repositories.report_repository import sanitize_csv_cell
from services.report_email_service import (
    MANAGER_EMAIL_ALLOWLIST,
    MAX_GMAIL_COMPOSE_URL_LEN,
    OWNER_TRIAL_EMAIL,
    ReportEmailError,
    _URL_SAFE_CHARS,
    _clean_single_line,
    _compose_gmail_url,
    _deliver_smtp_message,
    normalize_smtp_credentials,
    resolve_report_email_recipients,
)
from services.teacher_ops_service import (
    DEFAULT_TEACHING_ORIGIN,
    LMS_CLASS_COMMENTS_BASE_URL,
    is_valid_email,
)


TEACHER_EMAIL_ACTION_TYPE = "TEACHER_REMINDER_EMAIL_SMTP_SEND"
TEACHER_EMAIL_TARGET_TYPE = "teacher_reminder_email"
TEACHER_EMAIL_ANCHOR_JOB_TYPE = "TEACHER_REMINDER_EMAIL"
TEACHER_EMAIL_DUPLICATE_WINDOW_SECONDS = 300
MAX_BATCH_TEACHER_REMINDERS = 30
TEACHER_BATCH_RECENT_WINDOW_SECONDS = 24 * 60 * 60

TEACHER_MANAGER_EMAIL_ACTION_TYPE = "TEACHER_MANAGER_REPORT_EMAIL_SMTP_SEND"
TEACHER_MANAGER_EMAIL_TARGET_TYPE = "teacher_manager_report_email"
TEACHER_MANAGER_EMAIL_ANCHOR_JOB_TYPE = "TEACHER_MANAGER_EMAIL"
TEACHER_MANAGER_RECIPIENT_MODES: tuple[str, ...] = ("trial", "official")

_NON_LINKABLE_TEACHER_NAMES: frozenset[str] = frozenset(
    {"", "chưa phân công", "giáo viên", "—", "-"}
)
_MANAGER_TEACHER_TABLE_COL_SPECS: tuple[tuple[str, str, str], ...] = (
    ("STT", "4%", "center"),
    ("Giáo viên", "18%", "left"),
    ("Lớp", "6%", "center"),
    ("ĐD/TK", "7%", "center"),
    ("NX LMS", "8%", "center"),
    ("Zalo", "7%", "center"),
    ("BTVN", "7%", "center"),
    ("CP", "6%", "center"),
    ("SPCK / Teach", "11%", "center"),
    ("Chi tiết tồn đọng", "26%", "left"),
)
_MANAGER_CLASS_TABLE_COL_SPECS: tuple[tuple[str, str, str], ...] = (
    ("STT", "5%", "center"),
    ("Mã lớp", "16%", "left"),
    ("Buổi", "7%", "center"),
    ("GV chính", "18%", "left"),
    ("Hạng mục tồn đọng", "38%", "left"),
    ("Mở nhanh", "16%", "center"),
)


class TeacherReminderEmailError(ValueError):
    """Structured error raised during teacher reminder email preview or SMTP send."""

    def __init__(
        self,
        message: str,
        *,
        code: str,
        status_code: int = 400,
        extra: dict[str, Any] | None = None,
    ):
        super().__init__(message)
        self.code = code
        self.status_code = status_code
        self.extra = dict(extra) if isinstance(extra, dict) else {}


def _safe_log_teacher_key(raw_key: str) -> str:
    """Redact any email-shaped teacher_key before writing structured log fields."""
    clean = str(raw_key or "").strip().lower()
    if "@" in clean:
        return f"teacher_sha:{hashlib.sha256(clean.encode('utf-8')).hexdigest()[:12]}"
    return clean


def _safe_http_url(raw_url: Any, fallback: str) -> str:
    """Allow only http:// or https:// URLs in rendered HTML hrefs."""
    candidate = str(raw_url or "").strip()
    if candidate.lower().startswith(("https://", "http://")):
        return candidate
    return fallback


def is_teacher_smtp_configured(
    *,
    smtp_host: str,
    smtp_username: str,
    smtp_password: str,
    smtp_from: str,
) -> bool:
    """Return True when real SMTP credentials are configured and not in isolated quality mode."""
    if os.getenv("ZALO_QUALITY_ISOLATED") == "1":
        return False
    clean_host, clean_user, clean_pwd, _ = normalize_smtp_credentials(
        smtp_host=smtp_host,
        smtp_username=smtp_username,
        smtp_password=smtp_password,
        smtp_from=smtp_from,
    )
    return bool(clean_host and clean_user and clean_pwd)


def _find_teacher_and_classes(
    report_payload: Mapping[str, Any],
    teacher_key: str,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    clean_key = str(teacher_key or "").strip().lower()
    if not clean_key:
        raise TeacherReminderEmailError(
            "Thiếu mã giáo viên cần nhắc việc.",
            code="TEACHER_NOT_FOUND",
            status_code=404,
        )
    teachers = report_payload.get("teachers") or []
    matched_teacher: dict[str, Any] | None = None
    for item in teachers:
        if isinstance(item, Mapping) and str(item.get("teacher_key") or "").strip().lower() == clean_key:
            matched_teacher = dict(item)
            break
    if matched_teacher is None:
        raise TeacherReminderEmailError(
            "Không tìm thấy giáo viên trong bản chụp báo cáo hiện tại.",
            code="TEACHER_NOT_FOUND",
            status_code=404,
        )
    classes = [
        dict(cls)
        for cls in (report_payload.get("classes") or [])
        if isinstance(cls, Mapping)
        and str(cls.get("main_teacher_key") or "").strip().lower() == clean_key
    ]
    return matched_teacher, classes


def _build_teacher_email_html(
    *,
    teacher_name: str,
    issue_classes: list[dict[str, Any]],
    generated_at: str,
) -> str:
    safe_name = html.escape(teacher_name)
    safe_time = html.escape(generated_at or "")
    urgent_count = sum(
        1
        for cls in issue_classes
        if cls.get("att_or_summary_issue")
        or int(cls.get("missing_lms_comments_count") or 0) > 0
        or int(cls.get("outer_only_comments_count") or 0) > 0
        or str(cls.get("zalo_status") or "") == "LATE_OR_MISSING"
    )
    btvn_total = sum(int(cls.get("btvn_ungraded_count") or 0) for cls in issue_classes)
    cp_total = sum(int(cls.get("checkpoint_ungraded_count") or 0) for cls in issue_classes)

    summary_pills: list[str] = [
        '<span style="display:inline-block;margin:4px 6px 0 0;padding:3px 9px;border-radius:4px;'
        'background:#fee2e2;color:#991b1b;font-size:12px;font-weight:700;border:1px solid #fca5a5;">'
        f"Lớp có tồn: {len(issue_classes)}</span>"
    ]
    if urgent_count > 0:
        summary_pills.append(
            '<span style="display:inline-block;margin:4px 6px 0 0;padding:3px 9px;border-radius:4px;'
            'background:#fecaca;color:#991b1b;font-size:12px;font-weight:700;border:1px solid #f87171;">'
            f"Ưu tiên ĐD/NX: {urgent_count} lớp</span>"
        )
    if btvn_total > 0:
        summary_pills.append(
            '<span style="display:inline-block;margin:4px 6px 0 0;padding:3px 9px;border-radius:4px;'
            'background:#fef3c7;color:#92400e;font-size:12px;font-weight:700;border:1px solid #fde68a;">'
            f"BTVN chờ chấm: {btvn_total}</span>"
        )
    if cp_total > 0:
        summary_pills.append(
            '<span style="display:inline-block;margin:4px 6px 0 0;padding:3px 9px;border-radius:4px;'
            'background:#ffedd5;color:#9a3412;font-size:12px;font-weight:700;border:1px solid #fdba74;">'
            f"Checkpoint chờ chấm: {cp_total}</span>"
        )

    row_html: list[str] = []
    for idx, cls in enumerate(issue_classes, start=1):
        code = html.escape(str(cls.get("class_code") or ""))
        sess = int(cls.get("current_session") or 0)
        sess_label = f"B{sess}" if sess > 0 else "—"
        block = html.escape(str(cls.get("block") or ""))
        tags = [str(t).strip() for t in (cls.get("issue_tags") or []) if str(t).strip()]
        tags_html = (
            '<ul style="margin:0;padding-left:16px;">'
            + "".join(
                f'<li style="color:#dc2626;font-weight:600;margin:0 0 2px;">{html.escape(tag)}</li>'
                for tag in tags
            )
            + "</ul>"
        )
        lms_url = html.escape(_safe_http_url(cls.get("lms_url"), LMS_CLASS_COMMENTS_BASE_URL), quote=True)
        teaching_url = html.escape(_safe_http_url(cls.get("teaching_url"), f"{DEFAULT_TEACHING_ORIGIN}/"), quote=True)
        is_urgent = bool(
            cls.get("att_or_summary_issue")
            or int(cls.get("missing_lms_comments_count") or 0) > 0
            or int(cls.get("outer_only_comments_count") or 0) > 0
            or str(cls.get("zalo_status") or "") == "LATE_OR_MISSING"
        )
        bg = "#fff5f5" if is_urgent else ("#ffffff" if idx % 2 == 1 else "#f8fafc")
        left_accent = "border-left:3px solid #dc2626;" if is_urgent else ""
        row_html.append(
            f"<tr>"
            f'<td style="padding:8px 10px;border:1px solid #cbd5e1;text-align:center;font-weight:700;background:{bg};{left_accent}">{idx}</td>'
            f'<td style="padding:8px 10px;border:1px solid #cbd5e1;font-weight:700;color:#0f172a;background:{bg};">{code}'
            f'<div style="font-size:11px;font-weight:500;color:#64748b;margin-top:2px;">{block}</div></td>'
            f'<td style="padding:8px 10px;border:1px solid #cbd5e1;text-align:center;font-weight:700;background:{bg};">{sess_label}</td>'
            f'<td style="padding:8px 10px;border:1px solid #cbd5e1;font-size:13px;line-height:1.45;background:{bg};">{tags_html}</td>'
            f'<td style="padding:8px 10px;border:1px solid #cbd5e1;text-align:center;white-space:nowrap;background:{bg};">'
            f'<a href="{lms_url}" target="_blank" rel="noopener noreferrer" style="display:inline-block;padding:3px 8px;border-radius:4px;background:#eff6ff;border:1px solid #bfdbfe;color:#1d4ed8;font-size:12px;font-weight:700;text-decoration:none;margin-right:4px;">LMS ↗</a>'
            f'<a href="{teaching_url}" target="_blank" rel="noopener noreferrer" style="display:inline-block;padding:3px 8px;border-radius:4px;background:#f0fdfa;border:1px solid #99f6e4;color:#0f766e;font-size:12px;font-weight:700;text-decoration:none;">Teaching ↗</a>'
            f"</td></tr>"
        )
    table_body = "\n".join(row_html)
    return (
        "<!DOCTYPE html><html><body style=\"font-family:Inter,Segoe UI,Arial,sans-serif;color:#0f172a;line-height:1.5;margin:0;padding:16px;background:#f8fafc;\">"
        '<div style="max-width:920px;margin:0 auto;background:#ffffff;border:1px solid #cbd5e1;border-radius:8px;padding:20px;">'
        f'<p style="margin:0 0 8px;font-size:14px;">Chào thầy/cô <strong>{safe_name}</strong>,</p>'
        f'<p style="margin:0 0 12px;font-size:14px;">Hệ thống <strong>MindX Ops</strong> gửi danh sách <strong>{len(issue_classes)} lớp</strong> còn tồn đầu việc cần thầy/cô cập nhật trên MindX LMS &amp; Teaching:</p>'
        '<div style="background:#f8fafc;border:1px solid #cbd5e1;border-left:4px solid #0f172a;border-radius:6px;padding:10px 14px;margin:0 0 14px;">'
        f'<div>{"".join(summary_pills)}</div>'
        '<div style="margin-top:10px;padding-top:8px;border-top:1px solid #e2e8f0;">'
        f'<a href="{LMS_CLASS_COMMENTS_BASE_URL}" target="_blank" rel="noopener noreferrer" style="display:inline-block;padding:6px 12px;border-radius:6px;background:#0f172a;color:#ffffff;font-size:12px;font-weight:700;text-decoration:none;margin-right:8px;">📋 Mở MindX LMS ↗</a>'
        f'<a href="{DEFAULT_TEACHING_ORIGIN}/check_nhanxet.php" target="_blank" rel="noopener noreferrer" style="display:inline-block;padding:6px 12px;border-radius:6px;background:#0f766e;color:#ffffff;font-size:12px;font-weight:700;text-decoration:none;">📊 Mở Teaching ↗</a>'
        "</div></div>"
        '<table style="width:100%;border-collapse:collapse;font-size:13px;margin-bottom:14px;">'
        '<colgroup><col style="width:6%;"><col style="width:20%;"><col style="width:9%;"><col style="width:45%;"><col style="width:20%;"></colgroup>'
        '<thead><tr style="background:#0f172a;color:#ffffff;">'
        '<th width="6%" style="padding:9px 10px;border:1px solid #0f172a;font-size:12px;font-weight:700;text-align:center;">STT</th>'
        '<th width="20%" style="padding:9px 10px;border:1px solid #0f172a;font-size:12px;font-weight:700;text-align:left;">Mã lớp</th>'
        '<th width="9%" style="padding:9px 10px;border:1px solid #0f172a;font-size:12px;font-weight:700;text-align:center;">Buổi</th>'
        '<th width="45%" style="padding:9px 10px;border:1px solid #0f172a;font-size:12px;font-weight:700;text-align:left;">Hạng mục cần bổ sung</th>'
        '<th width="20%" style="padding:9px 10px;border:1px solid #0f172a;font-size:12px;font-weight:700;text-align:center;">Mở nhanh</th>'
        f"</tr></thead><tbody>{table_body}</tbody></table>"
        f'<p style="margin:12px 0 0 0;font-size:12px;color:#64748b;">Cảm ơn thầy/cô. (Dữ liệu cập nhật lúc {safe_time})</p>'
        "</div></body></html>"
    )


def build_teacher_reminder_email_package(
    report_payload: Mapping[str, Any],
    *,
    teacher_key: str,
    snapshot_job_id: int | None = None,
) -> dict[str, Any]:
    """Build sanitized HTML/text reminder package and SHA-256 preview_digest for 1 teacher."""
    teacher, teacher_classes = _find_teacher_and_classes(report_payload, teacher_key)
    teacher_name = _clean_single_line(teacher.get("teacher_name"), "Thầy/Cô")
    recipient_email = str(teacher.get("email") or "").strip().lower()
    email_verified = bool(teacher.get("email_verified_from_lms"))
    if not email_verified or not is_valid_email(recipient_email):
        raise TeacherReminderEmailError(
            f"Giáo viên {teacher_name} chưa có địa chỉ email xác minh trên hồ sơ MindX LMS.",
            code="TEACHER_EMAIL_UNAVAILABLE",
            status_code=422,
        )

    issue_classes = [cls for cls in teacher_classes if cls.get("has_issues")]
    if not issue_classes:
        raise TeacherReminderEmailError(
            f"Giáo viên {teacher_name} hiện không còn tồn đọng công việc cần nhắc.",
            code="TEACHER_NO_ISSUES_TO_REMIND",
            status_code=422,
        )

    generated_at = str(report_payload.get("generated_at") or "").strip()
    subject = _clean_single_line(
        f"[MindX] Nhắc hoàn thành công việc LMS/Teaching ({len(issue_classes)} lớp) — {teacher_name}",
        "[MindX] Nhắc hoàn thành công việc LMS/Teaching",
    )

    text_lines = [
        f"Chào thầy/cô {teacher_name},",
        "",
        f"Cơ sở nhờ thầy/cô rà soát và bổ sung các hạng mục còn tồn ({len(issue_classes)} lớp):",
    ]
    preview_items: list[dict[str, Any]] = []
    for idx, cls in enumerate(issue_classes, start=1):
        code = str(cls.get("class_code") or "")
        sess = int(cls.get("current_session") or 0)
        sess_label = f"B{sess}" if sess > 0 else "—"
        tags = [str(t).strip() for t in (cls.get("issue_tags") or []) if str(t).strip()]
        text_lines.append(f"{idx}. {code} ({sess_label}): {'; '.join(tags)}")
        preview_items.append(
            {
                "class_code": code,
                "block": str(cls.get("block") or ""),
                "current_session": sess,
                "issue_tags": tags,
                "lms_url": str(cls.get("lms_url") or LMS_CLASS_COMMENTS_BASE_URL),
                "teaching_url": str(cls.get("teaching_url") or f"{DEFAULT_TEACHING_ORIGIN}/"),
            }
        )
    text_lines.extend(
        [
            "",
            f"- MindX LMS: {LMS_CLASS_COMMENTS_BASE_URL}",
            f"- Teaching: {DEFAULT_TEACHING_ORIGIN}/",
            "",
            "Cảm ơn thầy/cô!",
        ]
    )
    text_body = "\n".join(text_lines)
    html_body = _build_teacher_email_html(
        teacher_name=teacher_name,
        issue_classes=issue_classes,
        generated_at=generated_at,
    )

    digest_input = (
        f"{int(snapshot_job_id) if isinstance(snapshot_job_id, int) else 0}|"
        f"{teacher['teacher_key']}|{recipient_email}|{subject}|{text_body}"
    )
    preview_digest = hashlib.sha256(digest_input.encode("utf-8")).hexdigest()
    recipients_sha256 = hashlib.sha256(recipient_email.encode("utf-8")).hexdigest()
    content_sha256 = hashlib.sha256(f"{subject}\n{text_body}".encode("utf-8")).hexdigest()
    gmail_url = _compose_gmail_url(recipient_email, subject, text_body[:1500])
    mailto_url = (
        f"mailto:{quote(recipient_email)}?subject={quote(subject)}&body={quote(text_body[:1500])}"
    )

    return {
        "teacher_key": str(teacher["teacher_key"]),
        "teacher_name": teacher_name,
        "recipient_email": recipient_email,
        "email_domain": recipient_email.split("@")[-1],
        "snapshot_job_id": int(snapshot_job_id) if isinstance(snapshot_job_id, int) else None,
        "issue_class_count": len(issue_classes),
        "preview_items": preview_items,
        "subject": subject,
        "text_body": text_body,
        "html_body": html_body,
        "preview_digest": preview_digest,
        "recipients_sha256": recipients_sha256,
        "content_sha256": content_sha256,
        "gmail_compose_url": gmail_url,
        "mailto_url": mailto_url,
        "generated_at": generated_at,
    }


async def send_teacher_reminder_email(
    report_payload: Mapping[str, Any],
    *,
    teacher_key: str,
    snapshot_job_id: int | None = None,
    expected_preview_digest: str = "",
    confirm_send: bool = False,
    confirm_duplicate: bool = False,
    smtp_host: str = "",
    smtp_port: int = 587,
    smtp_username: str = "",
    smtp_password: str = "",
    smtp_from: str = "",
    smtp_use_tls: bool = True,
    audit_repo: AuditRepository | None = None,
) -> dict[str, Any]:
    """Validate preview digest + confirmation and dispatch audited SMTP reminder to 1 teacher."""
    if not confirm_send:
        raise TeacherReminderEmailError(
            "Cần xác nhận xem trước (confirm_send=true) trước khi gửi email nhắc giáo viên.",
            code="EMAIL_CONFIRMATION_REQUIRED",
            status_code=400,
        )

    package = build_teacher_reminder_email_package(
        report_payload,
        teacher_key=teacher_key,
        snapshot_job_id=snapshot_job_id,
    )
    clean_expected = str(expected_preview_digest or "").strip().lower()
    if not clean_expected or clean_expected != package["preview_digest"].lower():
        raise TeacherReminderEmailError(
            "Dữ liệu xem trước đã thay đổi; vui lòng mở lại hộp thoại xem trước trước khi gửi.",
            code="PREVIEW_DIGEST_MISMATCH",
            status_code=409,
            extra={"current_preview_digest": package["preview_digest"]},
        )

    isolated_quality = os.getenv("ZALO_QUALITY_ISOLATED") == "1"
    clean_host, clean_user, clean_pwd, clean_from = normalize_smtp_credentials(
        smtp_host=smtp_host,
        smtp_username=smtp_username,
        smtp_password=smtp_password,
        smtp_from=smtp_from,
    )
    smtp_ready = bool(clean_host and clean_user and clean_pwd and not isolated_quality)
    if not smtp_ready:
        return {
            "ok": True,
            "delivery_status": "DRY_RUN_PREVIEW" if isolated_quality else "SMTP_NOT_CONFIGURED",
            "teacher_key": package["teacher_key"],
            "teacher_name": package["teacher_name"],
            "recipient_email": package["recipient_email"],
            "preview_digest": package["preview_digest"],
            "recipients_sha256": package["recipients_sha256"],
            "content_sha256": package["content_sha256"],
            "gmail_compose_url": package["gmail_compose_url"],
            "mailto_url": package["mailto_url"],
            "message": (
                "Chế độ cô lập kiểm thử: chưa gửi email thật."
                if isolated_quality
                else "Chưa cấu hình SMTP; hãy mở khung soạn Gmail sẵn có để gửi."
            ),
        }

    resolved_audit_repo = audit_repo or AuditRepository()
    target_id = f"teacher:{package['teacher_key']}"
    attempt_nonce = uuid.uuid4().hex[:12]
    action_key = (
        f"teacher-reminder-smtp:{package['teacher_key']}:"
        f"{int(snapshot_job_id) if isinstance(snapshot_job_id, int) else 0}:"
        f"{package['recipients_sha256'][:12]}:{attempt_nonce}"
    )
    audit_reason = {
        "teacher_key": package["teacher_key"],
        "snapshot_job_id": package["snapshot_job_id"],
        "recipients_sha256": package["recipients_sha256"],
        "content_sha256": package["content_sha256"],
        "preview_digest": package["preview_digest"],
        "issue_class_count": package["issue_class_count"],
        "confirm_duplicate": bool(confirm_duplicate),
    }
    intended_state = {
        "teacher_key": package["teacher_key"],
        "recipients_sha256": package["recipients_sha256"],
        "content_sha256": package["content_sha256"],
    }

    audit_row, duplicate_audit = await resolved_audit_repo.begin_smtp_send_intent(
        action_key=action_key,
        job_id=snapshot_job_id,
        target_id=target_id,
        recipients_sha256=package["recipients_sha256"],
        content_sha256=package["content_sha256"],
        intended_state=intended_state,
        reason=audit_reason,
        duplicate_window_seconds=TEACHER_EMAIL_DUPLICATE_WINDOW_SECONDS,
        confirm_duplicate=bool(confirm_duplicate),
        action_type=TEACHER_EMAIL_ACTION_TYPE,
        target_type=TEACHER_EMAIL_TARGET_TYPE,
        anchor_job_type=TEACHER_EMAIL_ANCHOR_JOB_TYPE,
    )
    if duplicate_audit is not None or audit_row is None:
        dup_info = duplicate_audit or {}
        age_s = int(dup_info.get("_age_seconds") or 0)
        raise TeacherReminderEmailError(
            f"Email nhắc việc cho {package['teacher_name']} vừa được gửi cách đây {age_s}s. "
            "Tích xác nhận gửi lại nếu bạn vẫn muốn gửi tiếp.",
            code="DUPLICATE_EMAIL_SEND",
            status_code=409,
            extra={
                "duplicate_audit_id": dup_info.get("id"),
                "duplicate_outcome": dup_info.get("outcome"),
                "age_seconds": age_s,
            },
        )

    audit_id = int(audit_row["id"])
    msg = EmailMessage()
    msg["Subject"] = package["subject"]
    msg["From"] = clean_from or clean_user
    msg["To"] = package["recipient_email"]
    msg.set_content(package["text_body"])
    msg.add_alternative(package["html_body"], subtype="html")

    try:
        refused_map = await asyncio.to_thread(
            _deliver_smtp_message,
            host=clean_host,
            port=int(smtp_port),
            username=clean_user,
            password=clean_pwd,
            use_tls=bool(smtp_use_tls),
            message=msg,
        )
    except Exception as exc:
        failure_outcome = (
            "FAILED_BEFORE_WRITE"
            if bool(getattr(exc, "_smtp_before_write", False))
            else "UNKNOWN"
        )
        await resolved_audit_repo.complete_action(
            audit_id,
            outcome=failure_outcome,
            after_state={
                "teacher_key": package["teacher_key"],
                "recipients_sha256": package["recipients_sha256"],
                "error_type": type(exc).__name__,
            },
            error_message=f"SMTP send failed ({type(exc).__name__})",
        )
        log_message(
            "Gửi email nhắc việc giáo viên qua SMTP thất bại.",
            level="ERROR",
            event="teacher_reminder_email.smtp_failed",
            teacher_key=_safe_log_teacher_key(package["teacher_key"]),
            snapshot_job_id=package["snapshot_job_id"],
            recipients_sha256=package["recipients_sha256"],
            outcome=failure_outcome,
            error_type=type(exc).__name__,
        )
        raise TeacherReminderEmailError(
            "Gửi email nhắc việc qua SMTP thất bại; vui lòng kiểm tra cấu hình SMTP hoặc thử lại.",
            code="SMTP_SEND_FAILED",
            status_code=502,
            extra={"audit_id": audit_id, "outcome": failure_outcome},
        ) from exc

    refused_clean = [str(r).strip().lower() for r in (refused_map or {}) if str(r).strip()]
    if refused_clean:
        await resolved_audit_repo.complete_action(
            audit_id,
            outcome="FAILED_AFTER_WRITE",
            after_state={
                "teacher_key": package["teacher_key"],
                "recipients_sha256": package["recipients_sha256"],
                "refused_count": len(refused_clean),
            },
            error_message="SMTP server refused recipient.",
        )
        log_message(
            "Máy chủ SMTP từ chối địa chỉ người nhận nhắc việc giáo viên.",
            level="WARNING",
            event="teacher_reminder_email.smtp_refused",
            teacher_key=_safe_log_teacher_key(package["teacher_key"]),
            snapshot_job_id=package["snapshot_job_id"],
            recipients_sha256=package["recipients_sha256"],
            outcome="FAILED_AFTER_WRITE",
        )
        raise TeacherReminderEmailError(
            f"Máy chủ SMTP từ chối địa chỉ email của {package['teacher_name']}.",
            code="SMTP_RECIPIENT_REFUSED",
            status_code=502,
            extra={"audit_id": audit_id, "outcome": "FAILED_AFTER_WRITE"},
        )

    await resolved_audit_repo.complete_action(
        audit_id,
        outcome="VERIFIED",
        after_state={
            "teacher_key": package["teacher_key"],
            "recipients_sha256": package["recipients_sha256"],
            "content_sha256": package["content_sha256"],
            "accepted_count": 1,
        },
    )
    log_message(
        "Đã gửi email nhắc việc giáo viên qua SMTP thành công.",
        event="teacher_reminder_email.smtp_sent",
        teacher_key=_safe_log_teacher_key(package["teacher_key"]),
        snapshot_job_id=package["snapshot_job_id"],
        recipients_sha256=package["recipients_sha256"],
        outcome="VERIFIED",
        audit_id=audit_id,
    )
    return {
        "ok": True,
        "delivery_status": "SENT_SMTP",
        "audit_id": audit_id,
        "teacher_key": package["teacher_key"],
        "teacher_name": package["teacher_name"],
        "recipient_email": package["recipient_email"],
        "preview_digest": package["preview_digest"],
        "recipients_sha256": package["recipients_sha256"],
        "content_sha256": package["content_sha256"],
        "message": f"Đã gửi email nhắc việc cho {package['teacher_name']} ({package['recipient_email']}).",
    }


def resolve_teacher_manager_recipients(
    recipient_mode: str = "trial",
    requested_recipients: Any = None,
) -> tuple[str, list[str]]:
    """Resolve manager recipients strictly from MANAGER_EMAIL_ALLOWLIST."""
    mode = str(recipient_mode or "trial").strip().lower()
    if mode not in TEACHER_MANAGER_RECIPIENT_MODES:
        raise TeacherReminderEmailError(
            "Chế độ người nhận Quản lý không hợp lệ (chỉ hỗ trợ 'trial' hoặc 'official').",
            code="INVALID_RECIPIENT_MODE",
            status_code=422,
        )
    if requested_recipients is not None:
        if isinstance(requested_recipients, str):
            has_tokens = bool(requested_recipients.strip())
        elif isinstance(requested_recipients, (list, tuple, set)):
            has_tokens = any(str(item or "").strip() for item in requested_recipients)
        else:
            has_tokens = True
        if not has_tokens:
            raise TeacherReminderEmailError(
                "Danh sách email người nhận không được để trống.",
                code="INVALID_EMAIL_RECIPIENTS",
                status_code=422,
            )
        try:
            resolved = resolve_report_email_recipients(requested_recipients)
        except ReportEmailError as exc:
            raise TeacherReminderEmailError(
                exc.args[0],
                code=exc.code,
                status_code=exc.status_code,
            ) from exc
        if mode == "trial":
            non_owner = [r for r in resolved if r != OWNER_TRIAL_EMAIL]
            if non_owner:
                raise TeacherReminderEmailError(
                    f"Chế độ thử nghiệm chỉ cho phép gửi tới email Owner ({OWNER_TRIAL_EMAIL}).",
                    code="UNAUTHORIZED_EMAIL_RECIPIENT",
                    status_code=422,
                )
        return mode, resolved
    if mode == "official":
        return mode, list(MANAGER_EMAIL_ALLOWLIST)
    return mode, [OWNER_TRIAL_EMAIL]


def _teacher_has_urgent_ops_issue(teacher: Mapping[str, Any]) -> bool:
    return (
        int(teacher.get("att_summary_issues_classes") or 0) > 0
        or int(teacher.get("missing_lms_comments_classes") or 0) > 0
        or int(teacher.get("missing_zalo_classes") or 0) > 0
    )


def _teacher_spck_teaching_total(teacher: Mapping[str, Any]) -> int:
    return (
        int(teacher.get("spck_issues_total") or 0)
        + int(teacher.get("s14_missing_letters_total") or 0)
        + int(teacher.get("teaching_issues_classes") or 0)
    )


def _teacher_manager_group(teacher: Mapping[str, Any]) -> str:
    if _teacher_has_urgent_ops_issue(teacher):
        return "ops_urgent"
    if bool(teacher.get("has_issues")):
        return "grading_spck"
    return "clean"


def _format_manager_metric_pill(count: int, tone: str) -> str:
    if count <= 0:
        return '<span style="color:#15803d;font-weight:700;">✓</span>'
    palette = {
        "rose": ("#fee2e2", "#b91c1c", "#fca5a5"),
        "amber": ("#fef3c7", "#b45309", "#fcd34d"),
        "indigo": ("#e0e7ff", "#3730a3", "#a5b4fc"),
    }
    bg, fg, border = palette.get(tone, palette["rose"])
    return (
        f'<span style="display:inline-block;min-width:24px;padding:2px 7px;border-radius:999px;'
        f'background:{bg};color:{fg};border:1px solid {border};font-size:12px;font-weight:700;">'
        f"{count}</span>"
    )


def _render_manager_teacher_cell_html(
    teacher: Mapping[str, Any],
    *,
    teaching_bcnb_url: str,
) -> str:
    name = _clean_single_line(teacher.get("teacher_name"), "Chưa phân công")
    blocks = [str(b).strip() for b in (teacher.get("blocks") or []) if str(b).strip()]
    username = _clean_single_line(teacher.get("username"), "")
    safe_name = html.escape(name)
    if teaching_bcnb_url and name.lower() not in _NON_LINKABLE_TEACHER_NAMES:
        sep = "&" if "?" in teaching_bcnb_url else "?"
        href = html.escape(
            f"{teaching_bcnb_url}{sep}instructor={quote(name, safe='')}",
            quote=True,
        )
        name_html = (
            f'<a href="{href}" target="_blank" rel="noopener noreferrer" '
            'style="color:#0f172a;font-weight:700;text-decoration:underline;'
            'text-decoration-color:#94a3b8;text-underline-offset:2px;">'
            f"{safe_name}</a>"
        )
    else:
        name_html = f'<strong style="color:#0f172a;">{safe_name}</strong>'

    meta_parts: list[str] = []
    if username and username != "—":
        meta_parts.append(f"@{html.escape(username)}")
    if blocks:
        meta_parts.append(html.escape("/".join(blocks)))
    meta_html = (
        f'<div style="margin-top:3px;font-size:11px;color:#64748b;font-weight:600;">{" · ".join(meta_parts)}</div>'
        if meta_parts
        else ""
    )
    return f"{name_html}{meta_html}"


def build_teacher_manager_csv(
    teachers: list[dict[str, Any]],
    classes: list[dict[str, Any]],
    *,
    only_issues: bool = True,
) -> str:
    """Build formula-injection-safe UTF-8-BOM CSV summary of teacher workload (0 student PII)."""
    selected_teachers = [
        t for t in teachers if (not only_issues or bool(t.get("has_issues")))
    ]
    classes_by_key: dict[str, list[dict[str, Any]]] = {}
    for cls in classes:
        key = str(cls.get("main_teacher_key") or "").strip().lower()
        if key:
            classes_by_key.setdefault(key, []).append(cls)

    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(
        [
            "STT",
            "Giáo viên",
            "Username",
            "Khối",
            "Tổng lớp",
            "ĐD / Nội dung (lớp)",
            "NX LMS (lớp)",
            "NX Zalo (lớp)",
            "BTVN chờ chấm",
            "Checkpoint chờ chấm",
            "SPCK & Thư B14",
            "Teaching (>B9 / Điểm)",
            "Chi tiết lớp tồn",
        ]
    )
    for idx, t in enumerate(selected_teachers, start=1):
        tkey = str(t.get("teacher_key") or "").strip().lower()
        t_issue_classes = [c for c in classes_by_key.get(tkey, []) if c.get("has_issues")]
        detail_parts = []
        for cls in t_issue_classes:
            code = str(cls.get("class_code") or "")
            sess = int(cls.get("current_session") or 0)
            tags = [str(tag).strip() for tag in (cls.get("issue_tags") or []) if str(tag).strip()]
            sess_lbl = f"B{sess}" if sess > 0 else "—"
            detail_parts.append(f"{code} ({sess_lbl}): {', '.join(tags)}")
        spck_s14 = int(t.get("spck_issues_total") or 0) + int(t.get("s14_missing_letters_total") or 0)
        row_values = [
            str(idx),
            _clean_single_line(t.get("teacher_name"), "Chưa phân công"),
            _clean_single_line(t.get("username"), ""),
            "/".join(str(b) for b in (t.get("blocks") or []) if str(b).strip()),
            str(int(t.get("total_classes") or 0)),
            str(int(t.get("att_summary_issues_classes") or 0)),
            str(int(t.get("missing_lms_comments_classes") or 0)),
            str(int(t.get("missing_zalo_classes") or 0)),
            str(int(t.get("btvn_ungraded_total") or 0)),
            str(int(t.get("checkpoint_ungraded_total") or 0)),
            str(spck_s14),
            str(int(t.get("teaching_issues_classes") or 0)),
            " | ".join(detail_parts) if detail_parts else "Hoàn thành đủ",
        ]
        writer.writerow([sanitize_csv_cell(v) for v in row_values])
    return "\ufeff" + buf.getvalue()


def _build_teacher_manager_email_html(
    *,
    teachers_display: list[dict[str, Any]],
    clean_teachers: list[dict[str, Any]],
    issue_classes: list[dict[str, Any]],
    classes_by_teacher: Mapping[str, list[dict[str, Any]]],
    kpis: Mapping[str, Any],
    generated_at: str,
    recipient_mode: str,
    only_issues: bool,
    snapshot_job_id: int | None,
) -> str:
    safe_time = html.escape(generated_at or "—")
    teaching_bcnb_url = f"{DEFAULT_TEACHING_ORIGIN}/check_nhanxet.php"
    total_teachers = int(kpis.get("total_teachers") or 0)
    teachers_with_issues = int(kpis.get("teachers_with_issues") or 0)
    total_classes = int(kpis.get("total_classes") or 0)
    coding_classes = int(kpis.get("coding_classes") or 0)
    robotics_classes = int(kpis.get("robotics_classes") or 0)
    att_sum = int(kpis.get("att_summary_issues") or 0)
    lms_cmt = int(kpis.get("lms_comment_issues") or 0)
    zalo_iss = int(kpis.get("zalo_issues") or 0)
    ops_total = att_sum + lms_cmt + zalo_iss
    btvn_total = int(kpis.get("btvn_ungraded_total") or 0)
    cp_total = int(kpis.get("checkpoint_ungraded_total") or 0)
    raw_s14_letters = kpis.get("s14_letter_issues_total")
    if raw_s14_letters is None:
        raw_s14_letters = kpis.get("s14_missing_letters_total")
    s14_letters_total = int(raw_s14_letters or 0)
    spck_total = int(kpis.get("spck_issues_total") or 0) + s14_letters_total
    teach_total = int(kpis.get("teaching_spck_tasks_issues") or 0) + int(kpis.get("teaching_scores_sync_issues") or 0)
    clean_count = max(0, total_teachers - teachers_with_issues)
    job_badge = f" · Job #{int(snapshot_job_id)}" if snapshot_job_id else ""
    mode_badge = (
        '<span style="display:inline-block;margin-left:6px;padding:2px 7px;border-radius:4px;'
        'background:#fef3c7;color:#92400e;border:1px solid #fcd34d;font-size:11px;font-weight:700;">'
        "THỬ NGHIỆM</span>"
        if recipient_mode == "trial"
        else ""
    )

    badges: list[str] = []
    if ops_total > 0:
        badges.append(
            '<a href="#group-ops-urgent" style="display:inline-block;margin:4px 6px 0 0;padding:3px 9px;border-radius:4px;'
            'background:#fecaca;color:#991b1b;font-size:12px;font-weight:700;text-decoration:none;border:1px solid #fca5a5;">'
            f"ĐD / TK / NX: {ops_total}</a>"
        )
    if btvn_total + cp_total > 0:
        badges.append(
            '<a href="#group-grading-spck" style="display:inline-block;margin:4px 6px 0 0;padding:3px 9px;border-radius:4px;'
            'background:#ffedd5;color:#9a3412;font-size:12px;font-weight:700;text-decoration:none;border:1px solid #fdba74;">'
            f"BTVN &amp; CP chờ chấm: {btvn_total + cp_total}</a>"
        )
    if spck_total + teach_total > 0:
        badges.append(
            '<a href="#group-classes-detail" style="display:inline-block;margin:4px 6px 0 0;padding:3px 9px;border-radius:4px;'
            'background:#e0e7ff;color:#3730a3;font-size:12px;font-weight:700;text-decoration:none;border:1px solid #a5b4fc;">'
            f"SPCK &amp; Teaching: {spck_total + teach_total}</a>"
        )
    badges.append(
        '<a href="#group-clean-teachers" style="display:inline-block;margin:4px 6px 0 0;padding:3px 9px;border-radius:4px;'
        'background:#dcfce7;color:#166534;font-size:12px;font-weight:700;text-decoration:none;border:1px solid #86efac;">'
        f"GV hoàn thành đủ: {clean_count}/{total_teachers}</a>"
    )
    badges_html = f'<div style="margin-top:6px;">{"".join(badges)}</div>'

    cta_html = (
        '<div style="margin-top:10px;padding-top:8px;border-top:1px solid #e2e8f0;">'
        f'<a href="{LMS_CLASS_COMMENTS_BASE_URL}" target="_blank" rel="noopener noreferrer" '
        'style="display:inline-block;padding:7px 14px;border-radius:6px;background:#0f172a;color:#ffffff;'
        'font-size:12px;font-weight:700;text-decoration:none;margin-right:8px;">📋 Mở MindX LMS ↗</a>'
        f'<a href="{teaching_bcnb_url}" target="_blank" rel="noopener noreferrer" '
        'style="display:inline-block;padding:7px 14px;border-radius:6px;background:#0f766e;color:#ffffff;'
        'font-size:12px;font-weight:700;text-decoration:none;">📊 Mở Teaching BCNB ↗</a>'
        '<div style="margin-top:5px;font-size:12px;color:#64748b;">'
        "Mẹo: Nhấn trực tiếp vào tên <strong>Giảng viên</strong> trong bảng để mở Teaching đã lọc sẵn đúng giảng viên đó."
        "</div></div>"
    )

    urgent_group = [t for t in teachers_display if _teacher_manager_group(t) == "ops_urgent"]
    grading_group = [t for t in teachers_display if _teacher_manager_group(t) == "grading_spck"]
    clean_group = [t for t in teachers_display if _teacher_manager_group(t) == "clean"]
    ordered_groups: list[tuple[str, str, str, str, str, list[dict[str, Any]]]] = [
        (
            "group-ops-urgent",
            "🔴 Nhóm 1 — Tồn Điểm danh / Nội dung / Nhận xét (Ưu tiên xử lý ngay)",
            "#fee2e2",
            "#991b1b",
            "#dc2626",
            urgent_group,
        ),
        (
            "group-grading-spck",
            "🟠 Nhóm 2 — Tồn Chấm bài BTVN / Checkpoint / SPCK / Teaching",
            "#ffedd5",
            "#9a3412",
            "#ea580c",
            grading_group,
        ),
    ]
    if not only_issues and clean_group:
        ordered_groups.append(
            (
                "group-clean-teachers",
                "✅ Nhóm 3 — Đã hoàn thành đầy đủ công việc",
                "#dcfce7",
                "#166534",
                "#16a34a",
                clean_group,
            )
        )

    teacher_table_html = ""
    if not teachers_display:
        teacher_table_html = (
            '<div style="margin:12px 0;padding:14px 16px;border-radius:6px;background:#ecfdf5;'
            'border:1px solid #6ee7b7;border-left:4px solid #059669;color:#065f46;font-weight:700;font-size:14px;">'
            "✅ 100% giáo viên đã hoàn thành đầy đủ công việc LMS &amp; Teaching tại thời điểm cập nhật."
            "</div>"
        )
    else:
        col_count = len(_MANAGER_TEACHER_TABLE_COL_SPECS)
        tbody_rows: list[str] = []
        row_idx = 0
        for anchor_id, g_title, g_bg, g_fg, g_border, members in ordered_groups:
            if not members:
                continue
            tbody_rows.append(
                f'<tr id="{anchor_id}"><td colspan="{col_count}" style="border:1px solid #cbd5e1;'
                f'border-left:4px solid {g_border};background:{g_bg};color:{g_fg};'
                f'padding:7px 12px;font-size:12px;font-weight:700;">'
                f"{html.escape(g_title)} ({len(members)} GV)</td></tr>"
            )
            for t in members:
                row_idx += 1
                is_urgent = _teacher_has_urgent_ops_issue(t)
                row_bg = "#fff5f5" if is_urgent else ("#ffffff" if row_idx % 2 == 1 else "#f8fafc")
                left_accent = "border-left:3px solid #dc2626;" if is_urgent else ""
                tkey = str(t.get("teacher_key") or "").strip().lower()
                t_issue_cls = [c for c in classes_by_teacher.get(tkey, []) if c.get("has_issues")]
                if t_issue_cls:
                    cls_items = []
                    for c in t_issue_cls[:6]:
                        code = html.escape(str(c.get("class_code") or ""))
                        sess = int(c.get("current_session") or 0)
                        sess_lbl = f" (B{sess})" if sess > 0 else ""
                        tags = ", ".join(str(tag).strip() for tag in (c.get("issue_tags") or []) if str(tag).strip())
                        cls_items.append(
                            f'<li style="margin:0 0 3px;"><strong>{code}{sess_lbl}</strong>: '
                            f'<span style="color:#dc2626;">{html.escape(tags)}</span></li>'
                        )
                    if len(t_issue_cls) > 6:
                        cls_items.append(
                            f'<li style="color:#64748b;font-style:italic;">+ {len(t_issue_cls) - 6} lớp khác (xem bảng lớp bên dưới)</li>'
                        )
                    detail_html = '<ul style="margin:0;padding-left:16px;">' + "".join(cls_items) + "</ul>"
                else:
                    detail_html = '<span style="color:#15803d;font-weight:700;">✓ Đã hoàn thành đủ</span>'

                spck_teach_cnt = _teacher_spck_teaching_total(t)
                tbody_rows.append(
                    "<tr>"
                    f'<td style="border:1px solid #cbd5e1;padding:8px 8px;font-size:12px;text-align:center;font-weight:700;background:{row_bg};{left_accent}">{row_idx}</td>'
                    f'<td style="border:1px solid #cbd5e1;padding:8px 10px;font-size:13px;background:{row_bg};">{_render_manager_teacher_cell_html(t, teaching_bcnb_url=teaching_bcnb_url)}</td>'
                    f'<td style="border:1px solid #cbd5e1;padding:8px 6px;font-size:13px;text-align:center;font-weight:700;background:{row_bg};">{int(t.get("total_classes") or 0)}</td>'
                    f'<td style="border:1px solid #cbd5e1;padding:8px 6px;text-align:center;background:{row_bg};">{_format_manager_metric_pill(int(t.get("att_summary_issues_classes") or 0), "rose")}</td>'
                    f'<td style="border:1px solid #cbd5e1;padding:8px 6px;text-align:center;background:{row_bg};">{_format_manager_metric_pill(int(t.get("missing_lms_comments_classes") or 0), "rose")}</td>'
                    f'<td style="border:1px solid #cbd5e1;padding:8px 6px;text-align:center;background:{row_bg};">{_format_manager_metric_pill(int(t.get("missing_zalo_classes") or 0), "rose")}</td>'
                    f'<td style="border:1px solid #cbd5e1;padding:8px 6px;text-align:center;background:{row_bg};">{_format_manager_metric_pill(int(t.get("btvn_ungraded_total") or 0), "amber")}</td>'
                    f'<td style="border:1px solid #cbd5e1;padding:8px 6px;text-align:center;background:{row_bg};">{_format_manager_metric_pill(int(t.get("checkpoint_ungraded_total") or 0), "rose")}</td>'
                    f'<td style="border:1px solid #cbd5e1;padding:8px 6px;text-align:center;background:{row_bg};">{_format_manager_metric_pill(spck_teach_cnt, "indigo")}</td>'
                    f'<td style="border:1px solid #cbd5e1;padding:8px 10px;font-size:12px;line-height:1.45;background:{row_bg};">{detail_html}</td>'
                    "</tr>"
                )

        colgroup = (
            "<colgroup>"
            + "".join(f'<col style="width:{w};">' for _h, w, _a in _MANAGER_TEACHER_TABLE_COL_SPECS)
            + "</colgroup>"
        )
        thead = "".join(
            f'<th width="{w}" style="width:{w};border:1px solid #0f172a;background:#0f172a;color:#ffffff;'
            f'padding:9px 8px;font-size:12px;font-weight:700;text-align:{align};white-space:nowrap;">'
            f"{html.escape(label)}</th>"
            for label, w, align in _MANAGER_TEACHER_TABLE_COL_SPECS
        )
        teacher_table_html = (
            '<table style="border-collapse:collapse;table-layout:auto;width:100%;max-width:1120px;margin-top:12px;'
            'font-family:Inter,Segoe UI,Arial,sans-serif;">'
            f"{colgroup}<thead><tr>{thead}</tr></thead>"
            f"<tbody>{''.join(tbody_rows)}</tbody></table>"
        )

    clean_callout_html = ""
    if only_issues and clean_teachers:
        clean_names = ", ".join(
            html.escape(_clean_single_line(t.get("teacher_name"), "—"))
            for t in clean_teachers
        )
        clean_callout_html = (
            '<div id="group-clean-teachers" style="margin-top:14px;padding:10px 14px;max-width:1120px;box-sizing:border-box;'
            'border-radius:6px;background:#ecfdf5;border:1px solid #86efac;border-left:4px solid #16a34a;font-size:12.5px;color:#14532d;">'
            f"<strong>✅ {len(clean_teachers)} giáo viên đã hoàn thành đầy đủ:</strong> {clean_names}"
            "</div>"
        )

    class_table_html = ""
    if issue_classes:
        cls_rows: list[str] = []
        for idx, cls in enumerate(issue_classes, start=1):
            code = html.escape(str(cls.get("class_code") or ""))
            block = html.escape(str(cls.get("block") or ""))
            sess = int(cls.get("current_session") or 0)
            sess_lbl = f"B{sess}" if sess > 0 else "—"
            gv_name = html.escape(_clean_single_line(cls.get("main_teacher_name"), "Chưa phân công"))
            sub_note = ""
            if cls.get("substitute_latest_session") and cls.get("latest_session_teacher"):
                sub_note = (
                    f'<div style="font-size:11px;color:#0369a1;margin-top:2px;">Dạy thay: '
                    f"{html.escape(str(cls.get('latest_session_teacher')))}</div>"
                )
            cls_tags = [str(tag).strip() for tag in (cls.get("issue_tags") or []) if str(tag).strip()]
            tags_html = (
                '<ul style="margin:0;padding-left:16px;">'
                + "".join(
                    f'<li style="color:#dc2626;font-weight:600;margin:0 0 2px;">{html.escape(tag)}</li>'
                    for tag in cls_tags
                )
                + "</ul>"
            )
            lms_url = html.escape(_safe_http_url(cls.get("lms_url"), LMS_CLASS_COMMENTS_BASE_URL), quote=True)
            teaching_url = html.escape(_safe_http_url(cls.get("teaching_url"), f"{DEFAULT_TEACHING_ORIGIN}/"), quote=True)
            bg = "#ffffff" if idx % 2 == 1 else "#f8fafc"
            cls_rows.append(
                "<tr>"
                f'<td style="border:1px solid #cbd5e1;padding:7px 8px;text-align:center;font-weight:700;background:{bg};">{idx}</td>'
                f'<td style="border:1px solid #cbd5e1;padding:7px 10px;font-weight:700;color:#0f172a;background:{bg};">{code}'
                f'<div style="font-size:11px;font-weight:500;color:#64748b;">{block}</div></td>'
                f'<td style="border:1px solid #cbd5e1;padding:7px 8px;text-align:center;font-weight:700;background:{bg};">{sess_lbl}</td>'
                f'<td style="border:1px solid #cbd5e1;padding:7px 10px;font-weight:600;background:{bg};">{gv_name}{sub_note}</td>'
                f'<td style="border:1px solid #cbd5e1;padding:7px 10px;font-size:12.5px;line-height:1.4;background:{bg};">{tags_html}</td>'
                f'<td style="border:1px solid #cbd5e1;padding:7px 8px;text-align:center;white-space:nowrap;background:{bg};">'
                f'<a href="{lms_url}" target="_blank" rel="noopener noreferrer" style="color:#2563eb;font-weight:700;text-decoration:none;">LMS</a> · '
                f'<a href="{teaching_url}" target="_blank" rel="noopener noreferrer" style="color:#0f766e;font-weight:700;text-decoration:none;">Teaching</a>'
                f"</td></tr>"
            )
        cls_colgroup = (
            "<colgroup>"
            + "".join(f'<col style="width:{w};">' for _h, w, _a in _MANAGER_CLASS_TABLE_COL_SPECS)
            + "</colgroup>"
        )
        cls_thead = "".join(
            f'<th width="{w}" style="width:{w};border:1px solid #1e293b;background:#1e293b;color:#ffffff;'
            f'padding:8px 8px;font-size:12px;font-weight:700;text-align:{align};white-space:nowrap;">'
            f"{html.escape(label)}</th>"
            for label, w, align in _MANAGER_CLASS_TABLE_COL_SPECS
        )
        class_table_html = (
            f'<p id="group-classes-detail" style="margin:20px 0 6px;font-size:13.5px;font-weight:700;color:#0f172a;">'
            f"📌 Chi tiết {len(issue_classes)} lớp đang còn tồn việc (Mở nhanh LMS / Teaching):</p>"
            '<table style="border-collapse:collapse;table-layout:auto;width:100%;max-width:1120px;'
            'font-family:Inter,Segoe UI,Arial,sans-serif;font-size:13px;">'
            f"{cls_colgroup}<thead><tr>{cls_thead}</tr></thead>"
            f"<tbody>{''.join(cls_rows)}</tbody></table>"
        )

    legend_html = (
        '<p style="margin:8px 0 0;font-size:12px;color:#64748b;">'
        '<span style="display:inline-block;width:10px;height:10px;background:#fff5f5;'
        'border:1px solid #fca5a5;border-left:3px solid #dc2626;vertical-align:middle;margin-right:6px;"></span>'
        "Dòng nền đỏ nhạt: giáo viên còn tồn Điểm danh / Nội dung bài / Nhận xét Zalo-LMS (đã xếp lên đầu để ưu tiên nhắc trước).</p>"
        if urgent_group
        else ""
    )

    return (
        "<!DOCTYPE html><html><body style=\"margin:0;padding:16px;background:#ffffff;\">"
        '<div style="font-family:Inter,Segoe UI,Arial,sans-serif;color:#0f172a;line-height:1.5;font-size:14px;">'
        '<p style="margin:0 0 8px;">Kính gửi Quản lý,</p>'
        f'<p style="margin:0 0 10px;">Hệ thống <strong>MindX Ops — Báo cáo Giáo viên</strong> gửi tổng hợp tình hình công việc LMS &amp; Teaching '
        f'(cập nhật lúc <strong>{safe_time}</strong>{html.escape(job_badge)}){mode_badge}:</p>'
        '<div style="background:#f8fafc;border:1px solid #cbd5e1;border-left:4px solid #0f172a;border-radius:6px;'
        'padding:12px 16px;margin:0 0 12px;max-width:1120px;box-sizing:border-box;">'
        '<ul style="margin:0;padding-left:18px;">'
        f'<li style="margin:0 0 4px;">Quy mô đang theo dõi: <strong>{total_teachers} giáo viên</strong> · '
        f"<strong>{total_classes} lớp đang chạy</strong> (Coding {coding_classes} · Robotics {robotics_classes})</li>"
        f'<li style="margin:0;">Giáo viên còn tồn đọng công việc: <strong style="color:#dc2626;">{teachers_with_issues}/{total_teachers} GV</strong> '
        f"({len(issue_classes)} lớp có tồn)"
        f"{badges_html}</li>"
        "</ul>"
        f"{cta_html}"
        "</div>"
        f"{legend_html}"
        f"{teacher_table_html}"
        f"{clean_callout_html}"
        f"{class_table_html}"
        '<p style="margin-top:16px;font-size:12px;color:#475569;">File CSV đính kèm đi cùng email để tiện lọc/lưu trữ.<br>'
        "Trân trọng,<br>MindX Zalo &amp; LMS Automation</p>"
        "</div></body></html>"
    )


def build_teacher_manager_report_email_package(
    report_payload: Mapping[str, Any],
    *,
    recipient_mode: str = "trial",
    requested_recipients: Any = None,
    only_issues: bool = True,
    snapshot_job_id: int | None = None,
) -> dict[str, Any]:
    """Build Zalo-grade Manager Summary Email (HTML + text + CSV + SHA-256 preview_digest)."""
    mode, recipients = resolve_teacher_manager_recipients(
        recipient_mode=recipient_mode,
        requested_recipients=requested_recipients,
    )
    all_teachers = [
        dict(t) for t in (report_payload.get("teachers") or []) if isinstance(t, Mapping)
    ]
    all_classes = [
        dict(c) for c in (report_payload.get("classes") or []) if isinstance(c, Mapping)
    ]
    kpis = dict(report_payload.get("kpis") or {})
    generated_at = str(report_payload.get("generated_at") or "").strip()

    classes_by_teacher: dict[str, list[dict[str, Any]]] = {}
    for cls in all_classes:
        key = str(cls.get("main_teacher_key") or "").strip().lower()
        if key:
            classes_by_teacher.setdefault(key, []).append(cls)

    teachers_display = [
        t for t in all_teachers if (not only_issues or bool(t.get("has_issues")))
    ]
    teachers_display.sort(
        key=lambda t: (
            0 if _teacher_has_urgent_ops_issue(t) else (1 if t.get("has_issues") else 2),
            -int(t.get("total_issue_score") or 0),
            -int(t.get("total_classes") or 0),
            str(t.get("teacher_name") or "").lower(),
        )
    )
    clean_teachers = [t for t in all_teachers if not t.get("has_issues")]
    issue_classes = [c for c in all_classes if c.get("has_issues")]

    date_stamp = now_business().strftime("%Y%m%d")
    date_match = re.match(r"^(\d{4})-(\d{2})-(\d{2})", generated_at)
    if date_match:
        date_stamp = f"{date_match.group(1)}{date_match.group(2)}{date_match.group(3)}"
    filename = (
        f"Bao_Cao_Cong_Viec_GV_{date_stamp}_THU_NGHIEM.csv"
        if mode == "trial"
        else f"Bao_Cao_Cong_Viec_GV_{date_stamp}.csv"
    )
    csv_text = build_teacher_manager_csv(teachers_display, all_classes, only_issues=only_issues)

    total_teachers = int(kpis.get("total_teachers") or len(all_teachers))
    teachers_with_issues = int(kpis.get("teachers_with_issues") or sum(1 for t in all_teachers if t.get("has_issues")))
    btvn_total = int(kpis.get("btvn_ungraded_total") or 0)
    cp_total = int(kpis.get("checkpoint_ungraded_total") or 0)
    prefix = "[THỬ NGHIỆM] " if mode == "trial" else ""
    subject = _clean_single_line(
        f"{prefix}[MindX Ops] Báo cáo công việc Giáo viên ({teachers_with_issues}/{total_teachers} GV có tồn · "
        f"{len(issue_classes)} lớp · {btvn_total + cp_total} BTVN/CP chờ chấm)",
        f"{prefix}[MindX Ops] Báo cáo công việc Giáo viên",
    )

    text_lines = [
        "Kính gửi Quản lý,",
        "",
        f"Hệ thống MindX Ops gửi tổng hợp công việc Giáo viên LMS & Teaching (cập nhật lúc {generated_at or '—'}):",
        f"- Tổng quy mô: {total_teachers} GV · {int(kpis.get('total_classes') or len(all_classes))} lớp đang chạy",
        f"- Giáo viên còn tồn việc: {teachers_with_issues}/{total_teachers} GV ({len(issue_classes)} lớp có tồn)",
        f"- BTVN & Checkpoint chờ chấm: {btvn_total} BTVN · {cp_total} CP",
        "",
    ]
    preview_rows: list[dict[str, Any]] = []
    for idx, t in enumerate(teachers_display, start=1):
        tkey = str(t.get("teacher_key") or "").strip().lower()
        t_issue_cls = [c for c in classes_by_teacher.get(tkey, []) if c.get("has_issues")]
        att_n = int(t.get("att_summary_issues_classes") or 0)
        lms_n = int(t.get("missing_lms_comments_classes") or 0)
        zalo_n = int(t.get("missing_zalo_classes") or 0)
        btvn_n = int(t.get("btvn_ungraded_total") or 0)
        cp_n = int(t.get("checkpoint_ungraded_total") or 0)
        spck_teach_n = _teacher_spck_teaching_total(t)
        summary_cls = [
            f"{c.get('class_code')} (B{int(c.get('current_session') or 0)}): {', '.join(c.get('issue_tags') or [])}"
            for c in t_issue_cls
        ]
        text_lines.append(
            f"{idx}. {t.get('teacher_name')} ({int(t.get('total_classes') or 0)} lớp) | "
            f"ĐD/TK:{att_n} · LMS:{lms_n} · Zalo:{zalo_n} · BTVN:{btvn_n} · CP:{cp_n} · SPCK/Teach:{spck_teach_n}"
        )
        for cls_line in summary_cls[:4]:
            text_lines.append(f"   • {cls_line}")
        preview_rows.append(
            {
                "teacher_key": tkey,
                "teacher_name": _clean_single_line(t.get("teacher_name"), "Chưa phân công"),
                "blocks": list(t.get("blocks") or []),
                "total_classes": int(t.get("total_classes") or 0),
                "att_summary_issues_classes": att_n,
                "missing_lms_comments_classes": lms_n,
                "missing_zalo_classes": zalo_n,
                "btvn_ungraded_total": btvn_n,
                "checkpoint_ungraded_total": cp_n,
                "spck_teaching_total": spck_teach_n,
                "urgent": _teacher_has_urgent_ops_issue(t),
                "has_issues": bool(t.get("has_issues")),
                "issue_class_codes": [str(c.get("class_code") or "") for c in t_issue_cls],
            }
        )
    if not teachers_display:
        text_lines.append("✅ 100% giáo viên đã hoàn thành đầy đủ công việc LMS & Teaching.")
    text_lines.extend(
        [
            "",
            f"- MindX LMS: {LMS_CLASS_COMMENTS_BASE_URL}",
            f"- Teaching BCNB: {DEFAULT_TEACHING_ORIGIN}/check_nhanxet.php",
            "",
            "Trân trọng,",
            "MindX Zalo & LMS Automation",
        ]
    )
    text_body = "\n".join(text_lines)
    html_body = _build_teacher_manager_email_html(
        teachers_display=teachers_display,
        clean_teachers=clean_teachers,
        issue_classes=issue_classes,
        classes_by_teacher=classes_by_teacher,
        kpis=kpis,
        generated_at=generated_at,
        recipient_mode=mode,
        only_issues=only_issues,
        snapshot_job_id=snapshot_job_id,
    )

    to_joined = ",".join(recipients)
    canonical_recipients = ",".join(sorted({r.strip().lower() for r in recipients if r.strip()}))
    url_body = text_body
    if len(_compose_gmail_url(to_joined, subject, url_body)) > MAX_GMAIL_COMPOSE_URL_LEN:
        kept: list[str] = []
        suffix = "\n... (Xem bảng HTML đầy đủ khi gửi trực tiếp qua SMTP)"
        for line in text_lines:
            trial = "\n".join([*kept, line]) + suffix
            if len(_compose_gmail_url(to_joined, subject, trial)) > MAX_GMAIL_COMPOSE_URL_LEN:
                break
            kept.append(line)
        url_body = ("\n".join(kept) + suffix) if kept else suffix.lstrip()

    gmail_compose_url = _compose_gmail_url(to_joined, subject, url_body)
    mailto_url = (
        f"mailto:{quote(to_joined, safe=_URL_SAFE_CHARS)}"
        f"?subject={quote(subject, safe=_URL_SAFE_CHARS)}"
        f"&body={quote(url_body[:1500], safe=_URL_SAFE_CHARS)}"
    )

    digest_input = (
        f"{int(snapshot_job_id) if isinstance(snapshot_job_id, int) else 0}|"
        f"{mode}|{canonical_recipients}|{int(bool(only_issues))}|{subject}|{text_body}"
    )
    preview_digest = hashlib.sha256(digest_input.encode("utf-8")).hexdigest()
    recipients_sha256 = hashlib.sha256(canonical_recipients.encode("utf-8")).hexdigest()
    content_sha256 = hashlib.sha256(f"{subject}\n{text_body}\n{csv_text}".encode("utf-8")).hexdigest()

    return {
        "recipient_mode": mode,
        "recipients": recipients,
        "only_issues": bool(only_issues),
        "snapshot_job_id": int(snapshot_job_id) if isinstance(snapshot_job_id, int) else None,
        "generated_at": generated_at,
        "filename": filename,
        "csv_text": csv_text,
        "subject": subject,
        "text_body": text_body,
        "html_body": html_body,
        "kpis": kpis,
        "teacher_row_count": len(teachers_display),
        "issue_class_count": len(issue_classes),
        "clean_teacher_count": len(clean_teachers),
        "preview_rows": preview_rows,
        "preview_digest": preview_digest,
        "recipients_sha256": recipients_sha256,
        "content_sha256": content_sha256,
        "gmail_compose_url": gmail_compose_url,
        "mailto_url": mailto_url,
    }


async def send_teacher_manager_report_email(
    report_payload: Mapping[str, Any],
    *,
    recipient_mode: str = "trial",
    requested_recipients: Any = None,
    only_issues: bool = True,
    snapshot_job_id: int | None = None,
    expected_preview_digest: str = "",
    confirm_send: bool = False,
    confirm_duplicate: bool = False,
    smtp_host: str = "",
    smtp_port: int = 587,
    smtp_username: str = "",
    smtp_password: str = "",
    smtp_from: str = "",
    smtp_use_tls: bool = True,
    audit_repo: AuditRepository | None = None,
) -> dict[str, Any]:
    """Validate preview digest + confirmation and dispatch audited Manager Report SMTP email with CSV."""
    if not confirm_send:
        raise TeacherReminderEmailError(
            "Cần xác nhận xem trước (confirm_send=true) trước khi gửi báo cáo GV cho Quản lý.",
            code="EMAIL_CONFIRMATION_REQUIRED",
            status_code=400,
        )

    package = build_teacher_manager_report_email_package(
        report_payload,
        recipient_mode=recipient_mode,
        requested_recipients=requested_recipients,
        only_issues=only_issues,
        snapshot_job_id=snapshot_job_id,
    )
    clean_expected = str(expected_preview_digest or "").strip().lower()
    if not clean_expected or clean_expected != package["preview_digest"].lower():
        raise TeacherReminderEmailError(
            "Dữ liệu xem trước báo cáo Quản lý đã thay đổi; vui lòng tải lại bản xem trước trước khi gửi.",
            code="PREVIEW_DIGEST_MISMATCH",
            status_code=409,
            extra={"current_preview_digest": package["preview_digest"]},
        )

    isolated_quality = os.getenv("ZALO_QUALITY_ISOLATED") == "1"
    clean_host, clean_user, clean_pwd, clean_from = normalize_smtp_credentials(
        smtp_host=smtp_host,
        smtp_username=smtp_username,
        smtp_password=smtp_password,
        smtp_from=smtp_from,
    )
    smtp_ready = bool(clean_host and clean_user and clean_pwd and not isolated_quality)
    if not smtp_ready:
        return {
            "ok": True,
            "delivery_status": "DRY_RUN_PREVIEW" if isolated_quality else "SMTP_NOT_CONFIGURED",
            "recipient_mode": package["recipient_mode"],
            "recipients": package["recipients"],
            "filename": package["filename"],
            "preview_digest": package["preview_digest"],
            "recipients_sha256": package["recipients_sha256"],
            "content_sha256": package["content_sha256"],
            "gmail_compose_url": package["gmail_compose_url"],
            "mailto_url": package["mailto_url"],
            "message": (
                "Chế độ cô lập kiểm thử: chưa gửi email Quản lý thật."
                if isolated_quality
                else "Chưa cấu hình SMTP; hãy mở khung soạn Gmail sẵn có để gửi."
            ),
        }

    # Validate SMTP port and construct EmailMessage BEFORE recording audit intent (zero dangling INTENT_RECORDED)
    try:
        resolved_smtp_port = int(smtp_port)
        if resolved_smtp_port <= 0 or resolved_smtp_port > 65535:
            raise ValueError("invalid port")
    except (TypeError, ValueError) as exc:
        raise TeacherReminderEmailError(
            "Cổng kết nối SMTP không hợp lệ.",
            code="INVALID_SMTP_CONFIG",
            status_code=500,
        ) from exc

    msg = EmailMessage()
    msg["Subject"] = package["subject"]
    msg["From"] = clean_from or clean_user
    msg["To"] = ", ".join(package["recipients"])
    msg.set_content(package["text_body"])
    msg.add_alternative(package["html_body"], subtype="html")
    msg.add_attachment(
        package["csv_text"].encode("utf-8"),
        maintype="text",
        subtype="csv",
        filename=package["filename"],
        params={"charset": "utf-8"},
    )

    resolved_audit_repo = audit_repo or AuditRepository()
    mode = package["recipient_mode"]
    target_id = f"teacher_mgr:{mode}"
    attempt_nonce = uuid.uuid4().hex[:12]
    action_key = (
        f"teacher-manager-smtp:{mode}:"
        f"{int(snapshot_job_id) if isinstance(snapshot_job_id, int) else 0}:"
        f"{package['recipients_sha256'][:12]}:{attempt_nonce}"
    )
    audit_reason = {
        "recipient_mode": mode,
        "recipient_count": len(package["recipients"]),
        "only_issues": bool(only_issues),
        "snapshot_job_id": package["snapshot_job_id"],
        "recipients_sha256": package["recipients_sha256"],
        "content_sha256": package["content_sha256"],
        "preview_digest": package["preview_digest"],
        "teacher_row_count": package["teacher_row_count"],
        "issue_class_count": package["issue_class_count"],
        "confirm_duplicate": bool(confirm_duplicate),
    }
    intended_state = {
        "recipient_mode": mode,
        "recipient_count": len(package["recipients"]),
        "recipients_sha256": package["recipients_sha256"],
        "content_sha256": package["content_sha256"],
    }

    audit_row, duplicate_audit = await resolved_audit_repo.begin_smtp_send_intent(
        action_key=action_key,
        job_id=snapshot_job_id,
        target_id=target_id,
        recipients_sha256=package["recipients_sha256"],
        content_sha256=package["content_sha256"],
        intended_state=intended_state,
        reason=audit_reason,
        duplicate_window_seconds=TEACHER_EMAIL_DUPLICATE_WINDOW_SECONDS,
        confirm_duplicate=bool(confirm_duplicate),
        action_type=TEACHER_MANAGER_EMAIL_ACTION_TYPE,
        target_type=TEACHER_MANAGER_EMAIL_TARGET_TYPE,
        anchor_job_type=TEACHER_MANAGER_EMAIL_ANCHOR_JOB_TYPE,
    )
    if duplicate_audit is not None or audit_row is None:
        dup_info = duplicate_audit or {}
        age_s = int(dup_info.get("_age_seconds") or 0)
        raise TeacherReminderEmailError(
            f"Báo cáo GV cho Quản lý vừa được gửi cách đây {age_s}s. "
            "Tích xác nhận gửi lại nếu bạn vẫn muốn gửi tiếp.",
            code="DUPLICATE_EMAIL_SEND",
            status_code=409,
            extra={
                "duplicate_audit_id": dup_info.get("id"),
                "duplicate_outcome": dup_info.get("outcome"),
                "age_seconds": age_s,
            },
        )

    audit_id = int(audit_row["id"])

    try:
        refused_map = await asyncio.to_thread(
            _deliver_smtp_message,
            host=clean_host,
            port=resolved_smtp_port,
            username=clean_user,
            password=clean_pwd,
            use_tls=bool(smtp_use_tls),
            message=msg,
        )
    except Exception as exc:
        failure_outcome = (
            "FAILED_BEFORE_WRITE"
            if bool(getattr(exc, "_smtp_before_write", False))
            else "UNKNOWN"
        )
        await resolved_audit_repo.complete_action(
            audit_id,
            outcome=failure_outcome,
            after_state={
                "recipient_mode": mode,
                "recipients_sha256": package["recipients_sha256"],
                "error_type": type(exc).__name__,
            },
            error_message=f"Manager SMTP send failed ({type(exc).__name__})",
        )
        log_message(
            "Gửi email báo cáo tổng hợp GV cho Quản lý qua SMTP thất bại.",
            level="ERROR",
            event="teacher_manager_email.smtp_failed",
            recipient_mode=mode,
            recipient_count=len(package["recipients"]),
            snapshot_job_id=package["snapshot_job_id"],
            recipients_sha256=package["recipients_sha256"],
            outcome=failure_outcome,
            error_type=type(exc).__name__,
        )
        raise TeacherReminderEmailError(
            "Gửi email báo cáo Quản lý qua SMTP thất bại; vui lòng kiểm tra cấu hình SMTP hoặc thử lại.",
            code="SMTP_SEND_FAILED",
            status_code=502,
            extra={"audit_id": audit_id, "outcome": failure_outcome},
        ) from exc

    refused_set = {str(r).strip().lower() for r in (refused_map or {}) if str(r).strip()}
    if refused_set:
        accepted_list = [r for r in package["recipients"] if r not in refused_set]
        accepted_hashes = [
            hashlib.sha256(r.encode("utf-8")).hexdigest()[:12] for r in accepted_list
        ]
        refused_outcome = "FAILED_AFTER_WRITE" if accepted_list else "FAILED_BEFORE_WRITE"
        await resolved_audit_repo.complete_action(
            audit_id,
            outcome=refused_outcome,
            after_state={
                "recipient_mode": mode,
                "recipients_sha256": package["recipients_sha256"],
                "accepted_count": len(accepted_list),
                "refused_count": len(refused_set),
                "accepted_recipients": accepted_hashes,
            },
            error_message="SMTP server refused one or more manager recipients.",
        )
        log_message(
            "Máy chủ SMTP từ chối một hoặc nhiều địa chỉ nhận báo cáo GV Quản lý.",
            level="WARNING",
            event="teacher_manager_email.smtp_refused",
            recipient_mode=mode,
            accepted_count=len(accepted_list),
            refused_count=len(refused_set),
            snapshot_job_id=package["snapshot_job_id"],
            recipients_sha256=package["recipients_sha256"],
            outcome=refused_outcome,
        )
        raise TeacherReminderEmailError(
            f"Máy chủ SMTP từ chối {len(refused_set)}/{len(package['recipients'])} địa chỉ nhận báo cáo Quản lý.",
            code="SMTP_RECIPIENT_REFUSED",
            status_code=502,
            extra={
                "audit_id": audit_id,
                "outcome": refused_outcome,
                "accepted_count": len(accepted_list),
                "refused_count": len(refused_set),
            },
        )

    await resolved_audit_repo.complete_action(
        audit_id,
        outcome="VERIFIED",
        after_state={
            "recipient_mode": mode,
            "recipients_sha256": package["recipients_sha256"],
            "content_sha256": package["content_sha256"],
            "accepted_count": len(package["recipients"]),
        },
    )
    log_message(
        "Đã gửi email báo cáo tổng hợp GV cho Quản lý qua SMTP thành công.",
        event="teacher_manager_email.smtp_sent",
        recipient_mode=mode,
        recipient_count=len(package["recipients"]),
        snapshot_job_id=package["snapshot_job_id"],
        recipients_sha256=package["recipients_sha256"],
        outcome="VERIFIED",
        audit_id=audit_id,
    )
    mode_label = "Thử nghiệm (Owner)" if mode == "trial" else "Chính thức (Quản lý)"
    return {
        "ok": True,
        "delivery_status": "SENT_SMTP",
        "audit_id": audit_id,
        "recipient_mode": mode,
        "recipients": package["recipients"],
        "filename": package["filename"],
        "preview_digest": package["preview_digest"],
        "recipients_sha256": package["recipients_sha256"],
        "content_sha256": package["content_sha256"],
        "message": (
            f"Đã gửi Báo cáo tổng hợp GV ({mode_label}) tới {', '.join(package['recipients'])} "
            f"(đính kèm {package['filename']})."
        ),
    }


def _normalize_batch_teacher_keys(
    report_payload: Mapping[str, Any],
    teacher_keys: Sequence[str] | None,
) -> list[str]:
    if teacher_keys is None:
        keys: list[str] = []
        seen: set[str] = set()
        for row in report_payload.get("teachers") or ():
            if not isinstance(row, Mapping) or not row.get("has_issues"):
                continue
            tkey = str(row.get("teacher_key") or "").strip().lower()
            if tkey and tkey not in seen:
                seen.add(tkey)
                keys.append(tkey)
        return keys

    if isinstance(teacher_keys, (str, bytes)):
        raise TeacherReminderEmailError(
            "Danh sách teacher_keys phải là mảng chuỗi hợp lệ.",
            code="INVALID_TEACHER_SELECTION",
            status_code=422,
        )
    deduped: list[str] = []
    seen = set()
    for raw in teacher_keys:
        clean = str(raw or "").strip().lower()
        if not clean or clean in seen:
            continue
        seen.add(clean)
        deduped.append(clean)
    if not deduped:
        raise TeacherReminderEmailError(
            "Vui lòng chọn ít nhất 1 giáo viên để xem trước/gửi nhắc việc hàng loạt.",
            code="EMPTY_TEACHER_SELECTION",
            status_code=422,
        )
    if len(deduped) > MAX_BATCH_TEACHER_REMINDERS:
        raise TeacherReminderEmailError(
            f"Mỗi đợt chỉ hỗ trợ gửi tối đa {MAX_BATCH_TEACHER_REMINDERS} giáo viên.",
            code="BATCH_LIMIT_EXCEEDED",
            status_code=422,
        )
    return deduped


def build_teacher_batch_reminder_preview(
    report_payload: Mapping[str, Any],
    *,
    teacher_keys: Sequence[str] | None = None,
    snapshot_job_id: int | None = None,
) -> dict[str, Any]:
    """Build deterministic batch preview & combined SHA-256 digest using verified LMS emails only."""
    candidate_keys = _normalize_batch_teacher_keys(report_payload, teacher_keys)
    teacher_name_by_key: dict[str, str] = {}
    for row in report_payload.get("teachers") or ():
        if isinstance(row, Mapping):
            tk = str(row.get("teacher_key") or "").strip().lower()
            if tk:
                teacher_name_by_key[tk] = _clean_single_line(row.get("teacher_name"), tk)

    eligible_packages: list[dict[str, Any]] = []
    skipped_items: list[dict[str, Any]] = []
    for tkey in candidate_keys:
        try:
            pkg = build_teacher_reminder_email_package(
                report_payload,
                teacher_key=tkey,
                snapshot_job_id=snapshot_job_id,
            )
            eligible_packages.append(pkg)
        except TeacherReminderEmailError as exc:
            skipped_items.append(
                {
                    "teacher_key": tkey,
                    "teacher_name": teacher_name_by_key.get(tkey, tkey),
                    "code": exc.code,
                    "reason": exc.args[0],
                }
            )

    sorted_for_digest = sorted(eligible_packages, key=lambda item: str(item["teacher_key"]).lower())
    snap_num = int(snapshot_job_id) if isinstance(snapshot_job_id, int) else 0
    digest_input = (
        f"{snap_num}|"
        + "|".join(f"{p['teacher_key']}:{p['preview_digest']}" for p in sorted_for_digest)
    )
    batch_preview_digest = hashlib.sha256(digest_input.encode("utf-8")).hexdigest()

    eligible_items = [
        {
            "teacher_key": p["teacher_key"],
            "teacher_name": p["teacher_name"],
            "recipient_email": p["recipient_email"],
            "issue_class_count": p["issue_class_count"],
            "subject": p["subject"],
            "preview_digest": p["preview_digest"],
            "recipients_sha256": p["recipients_sha256"],
            "preview_items": p["preview_items"],
        }
        for p in eligible_packages
    ]
    return {
        "snapshot_job_id": int(snapshot_job_id) if isinstance(snapshot_job_id, int) else None,
        "eligible_count": len(eligible_items),
        "skipped_count": len(skipped_items),
        "eligible_items": eligible_items,
        "skipped_items": skipped_items,
        "batch_preview_digest": batch_preview_digest,
        "generated_at": str(report_payload.get("generated_at") or "").strip(),
    }


async def send_teacher_batch_reminder_emails(
    report_payload: Mapping[str, Any],
    *,
    teacher_keys: Sequence[str],
    snapshot_job_id: int | None = None,
    expected_batch_preview_digest: str = "",
    confirm_send: bool = False,
    confirm_duplicate: bool = False,
    smtp_host: str = "",
    smtp_port: int = 587,
    smtp_username: str = "",
    smtp_password: str = "",
    smtp_from: str = "",
    smtp_use_tls: bool = True,
    audit_repo: AuditRepository | None = None,
) -> dict[str, Any]:
    """Validate batch digest + confirmation and sequentially send audited SMTP reminders."""
    if not confirm_send:
        raise TeacherReminderEmailError(
            "Cần xác nhận xem trước (confirm_send=true) trước khi gửi email nhắc hàng loạt.",
            code="EMAIL_CONFIRMATION_REQUIRED",
            status_code=400,
        )

    preview = build_teacher_batch_reminder_preview(
        report_payload,
        teacher_keys=teacher_keys,
        snapshot_job_id=snapshot_job_id,
    )
    if preview["eligible_count"] <= 0:
        raise TeacherReminderEmailError(
            "Không có giáo viên hợp lệ nào (có tồn đọng và email LMS xác minh) trong danh sách đã chọn.",
            code="NO_ELIGIBLE_TEACHERS",
            status_code=422,
        )

    clean_expected = str(expected_batch_preview_digest or "").strip().lower()
    if not clean_expected or clean_expected != str(preview["batch_preview_digest"]).lower():
        raise TeacherReminderEmailError(
            "Danh sách xem trước gửi hàng loạt đã thay đổi; vui lòng tải lại xem trước trước khi gửi.",
            code="PREVIEW_DIGEST_MISMATCH",
            status_code=409,
            extra={"current_preview_digest": preview["batch_preview_digest"]},
        )

    results: list[dict[str, Any]] = []
    sent_count = 0
    dry_run_count = 0
    skipped_count = 0
    failed_count = 0

    for item in preview["eligible_items"]:
        tkey = str(item["teacher_key"])
        tname = str(item["teacher_name"])
        try:
            res = await send_teacher_reminder_email(
                report_payload,
                teacher_key=tkey,
                snapshot_job_id=snapshot_job_id,
                expected_preview_digest=str(item["preview_digest"]),
                confirm_send=True,
                confirm_duplicate=bool(confirm_duplicate),
                smtp_host=smtp_host,
                smtp_port=smtp_port,
                smtp_username=smtp_username,
                smtp_password=smtp_password,
                smtp_from=smtp_from,
                smtp_use_tls=smtp_use_tls,
                audit_repo=audit_repo,
            )
            status = str(res.get("delivery_status") or "SENT_SMTP")
            if status == "SENT_SMTP":
                sent_count += 1
            else:
                dry_run_count += 1
            results.append(
                {
                    "teacher_key": tkey,
                    "teacher_name": tname,
                    "status": status,
                    "audit_id": res.get("audit_id"),
                    "message": str(res.get("message") or ""),
                }
            )
        except TeacherReminderEmailError as exc:
            if exc.code == "DUPLICATE_EMAIL_SEND":
                skipped_count += 1
                results.append(
                    {
                        "teacher_key": tkey,
                        "teacher_name": tname,
                        "status": "SKIPPED_DUPLICATE",
                        "code": exc.code,
                        "message": exc.args[0],
                    }
                )
            else:
                failed_count += 1
                results.append(
                    {
                        "teacher_key": tkey,
                        "teacher_name": tname,
                        "status": "FAILED",
                        "code": exc.code,
                        "message": exc.args[0],
                    }
                )

    total = len(preview["eligible_items"])
    if dry_run_count == total and sent_count == 0 and failed_count == 0 and skipped_count == 0:
        first_status = results[0]["status"] if results else "DRY_RUN_PREVIEW"
        delivery_status = first_status
    elif failed_count == 0 and skipped_count == 0:
        delivery_status = "SENT_SMTP"
    elif sent_count > 0 or dry_run_count > 0:
        delivery_status = "PARTIAL"
    elif skipped_count == total:
        delivery_status = "ALL_SKIPPED_DUPLICATE"
    else:
        delivery_status = "FAILED"

    log_message(
        "Hoàn tất đợt gửi email nhắc việc giáo viên hàng loạt.",
        event="teacher_reminder_email.batch_completed",
        snapshot_job_id=preview["snapshot_job_id"],
        batch_preview_digest=preview["batch_preview_digest"],
        total=total,
        sent_count=sent_count,
        dry_run_count=dry_run_count,
        skipped_count=skipped_count,
        failed_count=failed_count,
        delivery_status=delivery_status,
    )

    return {
        "ok": failed_count == 0,
        "delivery_status": delivery_status,
        "total": total,
        "sent_count": sent_count,
        "dry_run_count": dry_run_count,
        "skipped_count": skipped_count,
        "failed_count": failed_count,
        "batch_preview_digest": preview["batch_preview_digest"],
        "results": results,
        "message": (
            f"Đã xử lý {total} GV: gửi {sent_count}"
            + (f", mô phỏng/chưa SMTP {dry_run_count}" if dry_run_count else "")
            + (f", bỏ qua trùng {skipped_count}" if skipped_count else "")
            + (f", lỗi {failed_count}" if failed_count else "")
            + "."
        ),
    }
