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
from collections.abc import Mapping
from email.message import EmailMessage
import hashlib
import html
import os
from typing import Any
from urllib.parse import quote
import uuid

from logger_utils import log_message
from repositories.audit_repository import AuditRepository
from services.report_email_service import (
    _clean_single_line,
    _compose_gmail_url,
    _deliver_smtp_message,
    normalize_smtp_credentials,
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
    row_html: list[str] = []
    for idx, cls in enumerate(issue_classes, start=1):
        code = html.escape(str(cls.get("class_code") or ""))
        sess = int(cls.get("current_session") or 0)
        sess_label = f"B{sess}" if sess > 0 else "—"
        block = html.escape(str(cls.get("block") or ""))
        tags = [str(t).strip() for t in (cls.get("issue_tags") or []) if str(t).strip()]
        tags_html = "<br>".join(
            f"<span style=\"color:#dc2626;font-weight:600;\">• {html.escape(tag)}</span>"
            for tag in tags
        )
        lms_url = html.escape(str(cls.get("lms_url") or LMS_CLASS_COMMENTS_BASE_URL))
        teaching_url = html.escape(str(cls.get("teaching_url") or f"{DEFAULT_TEACHING_ORIGIN}/"))
        bg = "#ffffff" if idx % 2 == 1 else "#f8fafc"
        row_html.append(
            f"<tr style=\"background:{bg};\">"
            f"<td style=\"padding:8px 10px;border:1px solid #cbd5e1;text-align:center;font-weight:700;\">{idx}</td>"
            f"<td style=\"padding:8px 10px;border:1px solid #cbd5e1;font-weight:700;color:#0f172a;\">{code}"
            f"<div style=\"font-size:11px;font-weight:500;color:#64748b;\">{block}</div></td>"
            f"<td style=\"padding:8px 10px;border:1px solid #cbd5e1;text-align:center;font-weight:700;\">{sess_label}</td>"
            f"<td style=\"padding:8px 10px;border:1px solid #cbd5e1;font-size:13px;line-height:1.45;\">{tags_html}</td>"
            f"<td style=\"padding:8px 10px;border:1px solid #cbd5e1;text-align:center;white-space:nowrap;\">"
            f"<a href=\"{lms_url}\" style=\"color:#2563eb;font-weight:700;text-decoration:none;\">LMS</a> · "
            f"<a href=\"{teaching_url}\" style=\"color:#0f766e;font-weight:700;text-decoration:none;\">Teaching</a>"
            f"</td></tr>"
        )
    table_body = "\n".join(row_html)
    return (
        "<!DOCTYPE html><html><body style=\"font-family:Segoe UI,Arial,sans-serif;color:#0f172a;line-height:1.5;margin:0;padding:16px;background:#f8fafc;\">"
        "<div style=\"max-width:760px;margin:0 auto;background:#ffffff;border:1px solid #cbd5e1;border-radius:10px;padding:20px;\">"
        f"<h2 style=\"margin:0 0 8px 0;font-size:18px;color:#0f172a;\">Nhắc hoàn thành công việc LMS &amp; Teaching</h2>"
        f"<p style=\"margin:0 0 12px 0;font-size:14px;\">Chào thầy/cô <strong>{safe_name}</strong>,</p>"
        f"<p style=\"margin:0 0 14px 0;font-size:14px;\">Cơ sở gửi danh sách <strong>{len(issue_classes)} lớp</strong> còn tồn đầu việc cần cập nhật trên MindX LMS / Teaching:</p>"
        "<table style=\"width:100%;border-collapse:collapse;font-size:13px;margin-bottom:16px;\">"
        "<thead><tr style=\"background:#0f172a;color:#ffffff;\">"
        "<th style=\"padding:8px 10px;border:1px solid #0f172a;width:6%;\">#</th>"
        "<th style=\"padding:8px 10px;border:1px solid #0f172a;width:22%;text-align:left;\">Lớp</th>"
        "<th style=\"padding:8px 10px;border:1px solid #0f172a;width:10%;\">Buổi</th>"
        "<th style=\"padding:8px 10px;border:1px solid #0f172a;width:44%;text-align:left;\">Hạng mục cần bổ sung</th>"
        "<th style=\"padding:8px 10px;border:1px solid #0f172a;width:18%;\">Mở nhanh</th>"
        f"</tr></thead><tbody>{table_body}</tbody></table>"
        "<p style=\"margin:0 0 8px 0;font-size:13px;color:#334155;\">"
        f"Truy cập nhanh: <a href=\"{LMS_CLASS_COMMENTS_BASE_URL}\" style=\"color:#2563eb;font-weight:700;\">MindX LMS</a> | "
        f"<a href=\"{DEFAULT_TEACHING_ORIGIN}/\" style=\"color:#0f766e;font-weight:700;\">Teaching</a></p>"
        f"<p style=\"margin:12px 0 0 0;font-size:12px;color:#64748b;\">Cảm ơn thầy/cô. (Dữ liệu cập nhật lúc {safe_time})</p>"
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
