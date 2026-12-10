"""Failed-classes CSV report email builder and SMTP delivery service."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from email.message import EmailMessage
import hashlib
import html
import json
import os
from pathlib import Path
import re
import smtplib
import ssl
import sys
from typing import Any
import unicodedata
from urllib.parse import quote, urlsplit
import uuid

from repositories.audit_repository import AuditRepository
from repositories.report_repository import (
    ReportRepository,
    _resolve_row_evaluation_status,
    _resolve_row_issue_description,
    _split_display_issues,
    build_weekly_summary_csv,
    normalize_zalo_status_text,
    sanitize_csv_cell,
)
from services.report_status import (
    CATEGORY_DONE,
    CATEGORY_EXEMPT,
    CATEGORY_MISSING,
    CATEGORY_REVIEW,
    ISSUE_CODE_LMS_SPCK_COMMENT_MISSING,
    ISSUE_CODE_LMS_SPCK_MISSING,
    LMS_CHECK_DISABLED_STATUS,
    NOT_FOUND_VERIFIED,
    categorize_row,
    has_spck_comment_missing_fail,
    has_spck_missing_fail,
    is_failed,
    is_spck_only_warning_row,
    issue_code,
    resolve_lms_status,
    sanitize_teacher_display,
)

_PROJECT_ROOT = Path(__file__).resolve().parents[1]

EMAIL_TABLE_HEADERS: tuple[str, ...] = (
    "STT",
    "Mã lớp",
    "Buổi",
    "Ngày học",
    "Giảng viên",
    "NX Zalo",
    "NX LMS",
    "Mô tả vấn đề (TE/TF/QC)",
)
EMAIL_TABLE_HEADERS_ZALO_ONLY: tuple[str, ...] = (
    "STT",
    "Mã lớp",
    "Buổi",
    "Ngày học",
    "Giảng viên",
    "NX Zalo",
    "Mô tả vấn đề (TE/TF/QC)",
)
_EMAIL_TABLE_COL_SPECS: tuple[tuple[str, str], ...] = (
    ("4%", "center"),   # STT
    ("13%", "left"),    # Mã lớp
    ("5%", "center"),   # Buổi
    ("9%", "center"),   # Ngày học
    ("17%", "left"),    # Giảng viên
    ("13%", "left"),    # NX Zalo
    ("19%", "left"),    # NX LMS
    ("20%", "left"),    # Mô tả vấn đề (TE/TF/QC)
)
_EMAIL_TABLE_COL_SPECS_ZALO_ONLY: tuple[tuple[str, str], ...] = (
    ("5%", "center"),   # STT
    ("15%", "left"),    # Mã lớp
    ("6%", "center"),   # Buổi
    ("10%", "center"),  # Ngày học
    ("19%", "left"),    # Giảng viên
    ("17%", "left"),    # NX Zalo
    ("28%", "left"),    # Mô tả vấn đề (TE/TF/QC)
)
_TEACHER_LATE_SUFFIX_RE = re.compile(
    r"^(.*?)\s*\((\d+)\s+(lỗi\s+trễ[^)]*)\)\s*$",
    flags=re.IGNORECASE,
)
_DEFAULT_BCNB_URL = "https://teachingmindx.top/check_nhanxet.php"
_NON_LINKABLE_TEACHER_NAMES: frozenset[str] = frozenset(
    {"", "chưa phân công", "giáo viên", "—", "-"}
)
_NX_GROUP_META: dict[str, tuple[str, str, str, str, str]] = {
    "both": (
        "group-both-failed",
        "🔴 Chưa làm cả Zalo & LMS",
        "#fee2e2",
        "#991b1b",
        "#dc2626",
    ),
    "zalo_only": (
        "group-zalo-only",
        "🟠 Chưa nhận xét Zalo (đã xong LMS)",
        "#ffedd5",
        "#9a3412",
        "#ea580c",
    ),
    "lms_only": (
        "group-lms-only",
        "🟡 Chưa nhận xét LMS (đã xong Zalo)",
        "#fef3c7",
        "#92400e",
        "#d97706",
    ),
    "review": (
        "group-review",
        "⚠️ Cần kiểm tra thủ công",
        "#f1f5f9",
        "#334155",
        "#64748b",
    ),
}
_NX_GROUP_META_ZALO_ONLY: dict[str, tuple[str, str, str, str, str]] = {
    "zalo_only": (
        "group-zalo-only",
        "🔴 Chưa nhận xét Zalo",
        "#fee2e2",
        "#991b1b",
        "#dc2626",
    ),
    "review": (
        "group-review",
        "⚠️ Cần kiểm tra thủ công",
        "#f1f5f9",
        "#334155",
        "#64748b",
    ),
}


def _resolve_bcnb_week_url(week: int, year: int, base_url: str | None = None) -> str:
    raw_base = str(base_url or "").strip()
    if not raw_base:
        try:
            from googleform_autosubmit.config import Config

            raw_base = str(getattr(Config, "BCNB_URL", "") or "").strip()
        except Exception:
            raw_base = ""
    if not raw_base:
        raw_base = _DEFAULT_BCNB_URL
    parsed = urlsplit(raw_base)
    if parsed.scheme.lower() not in {"https", "http"} or not parsed.netloc:
        parsed = urlsplit(_DEFAULT_BCNB_URL)
    path = parsed.path or "/check_nhanxet.php"
    return f"{parsed.scheme}://{parsed.netloc}{path}?week={int(week)}&year={int(year)}"


def _nx_failure_sort_priority(prepared_item: dict[str, str]) -> int:
    group = prepared_item.get("nx_group") or ""
    if group == "both":
        return 0
    if group == "zalo_only":
        return 1
    if group == "lms_only":
        return 2
    return 3

OWNER_TRIAL_EMAIL = "quangda@mindx.net.vn"
MANAGER_EMAIL_ALLOWLIST: tuple[str, ...] = (
    "quangda@mindx.net.vn",
    "tuanpa@mindx.com.vn",
)
DEFAULT_REPORT_EMAIL_RECIPIENTS: tuple[str, ...] = (OWNER_TRIAL_EMAIL,)
_EMAIL_RE = re.compile(r"^[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}$")
_URL_SAFE_CHARS = "/,:()-._~"
MAX_GMAIL_COMPOSE_URL_LEN = 5400
_PLACEHOLDER_SMTP_EMAILS: frozenset[str] = frozenset(
    {
        "email_gui_di_cua_ban@gmail.com",
        "your_email@gmail.com",
        "your_smtp_username",
        "your_smtp_from",
        "example@gmail.com",
    }
)
_PLACEHOLDER_SMTP_PASSWORDS: frozenset[str] = frozenset(
    {
        "xxxx_xxxx_xxxx_xxxx",
        "xxxx xxxx xxxx xxxx",
        "your_smtp_password",
        "your_app_password",
    }
)


class ReportEmailError(ValueError):
    """Structured error raised during failed-classes CSV email processing."""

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


def _normalize_email_tokens(raw_input: Any) -> list[str]:
    if raw_input is None:
        return []
    if isinstance(raw_input, str):
        parts = re.split(r"[,;\s]+", raw_input.strip())
    elif isinstance(raw_input, (list, tuple, set)):
        parts = []
        for item in raw_input:
            if item is not None:
                parts.extend(re.split(r"[,;\s]+", str(item).strip()))
    else:
        raise ReportEmailError(
            "Danh sách email người nhận không hợp lệ.",
            code="INVALID_EMAIL_RECIPIENTS",
            status_code=422,
        )
    normalized: list[str] = []
    seen: set[str] = set()
    for part in parts:
        candidate = part.strip().lower()
        if not candidate:
            continue
        if not _EMAIL_RE.match(candidate) or "\r" in candidate or "\n" in candidate:
            raise ReportEmailError(
                f"Địa chỉ email không hợp lệ: {part}",
                code="INVALID_EMAIL_RECIPIENTS",
                status_code=422,
            )
        if candidate not in seen:
            seen.add(candidate)
            normalized.append(candidate)
    return normalized


def resolve_report_email_recipients(
    requested_recipients: Any = None,
    configured_recipients: Any = None,
) -> list[str]:
    """Resolve and validate recipients against the authorized MindX manager allowlist."""
    configured_list = _normalize_email_tokens(configured_recipients)
    allowed_set = set(MANAGER_EMAIL_ALLOWLIST)
    for item in configured_list:
        if item in MANAGER_EMAIL_ALLOWLIST:
            allowed_set.add(item)

    requested_list = _normalize_email_tokens(requested_recipients)
    if requested_list:
        unauthorized = [email for email in requested_list if email not in allowed_set]
        if unauthorized:
            raise ReportEmailError(
                "Chỉ cho phép gửi báo cáo tới email Quản lý đã phê duyệt "
                f"({', '.join(MANAGER_EMAIL_ALLOWLIST)}).",
                code="UNAUTHORIZED_EMAIL_RECIPIENT",
                status_code=422,
            )
        return requested_list

    valid_configured = [email for email in configured_list if email in allowed_set]
    if valid_configured:
        return valid_configured
    return list(DEFAULT_REPORT_EMAIL_RECIPIENTS)


def _clean_single_line(value: Any, fallback: str = "—") -> str:
    if value is None:
        return fallback
    cleaned = re.sub(r"[\r\n\t]+", " ", str(value)).strip()
    return cleaned if cleaned else fallback


_EMOJI_ASCII_REPLACEMENTS: tuple[tuple[str, str], ...] = (
    ("⚠️", "[!]"),
    ("⚠", "[!]"),
    ("✅", "[OK]"),
    ("❌", "[X]"),
    ("⏳", "[..]"),
    ("🟡", "[TRE]"),
    ("🧪", "[THU]"),
)


def _normalize_unicode_table_cell(value: str) -> str:
    text = str(value or "").strip()
    for emoji_seq, ascii_tag in _EMOJI_ASCII_REPLACEMENTS:
        text = text.replace(emoji_seq, ascii_tag)
    text = re.sub(r"[\ufe0e\ufe0f\u200b\u200d]", "", text)
    return text


def _char_display_width(ch: str) -> int:
    if unicodedata.combining(ch) or unicodedata.category(ch) in ("Mn", "Me", "Cf"):
        return 0
    if unicodedata.east_asian_width(ch) in ("W", "F"):
        return 2
    return 1


def _display_width(value: str) -> int:
    return sum(_char_display_width(ch) for ch in str(value or ""))


def _truncate_cell(value: str, max_width: int) -> str:
    text = _normalize_unicode_table_cell(value)
    if _display_width(text) <= max_width:
        return text
    if max_width <= 3:
        out_short: list[str] = []
        used_short = 0
        for ch in text:
            w = _char_display_width(ch)
            if used_short + w > max_width:
                break
            out_short.append(ch)
            used_short += w
        return "".join(out_short)
    budget = max_width - 1
    out: list[str] = []
    used = 0
    for ch in text:
        w = _char_display_width(ch)
        if used + w > budget:
            break
        out.append(ch)
        used += w
    return "".join(out).rstrip() + "…"


def _pad_cell(value: str, target_width: int) -> str:
    pad_len = max(0, target_width - _display_width(value))
    return value + (" " * pad_len)


def _truncate_url_text(value: str, max_width: int) -> str:
    text = _normalize_unicode_table_cell(value)
    if _display_width(text) <= max_width:
        return text
    budget = max(1, max_width - 2)
    out: list[str] = []
    used = 0
    for ch in text:
        w = _char_display_width(ch)
        if used + w > budget:
            break
        out.append(ch)
        used += w
    return "".join(out).rstrip() + ".."


def _short_url_status(value: str) -> str:
    low = str(value or "").lower()
    if "chưa quét" in low:
        return "Chưa quét"
    if "⏳" in low or "chờ kiểm tra deadline" in low:
        return "Chờ KT"
    if (
        "❌" in low
        or "[x]" in low
        or "⚠️" in low
        or "⚠" in low
        or "[!]" in low
        or "🟡" in low
        or "[tre]" in low
        or "chưa" in low
        or "trễ" in low
    ):
        return "Trễ"
    if "✅" in low or "[ok]" in low or "đã nộp" in low or "đã báo cáo" in low or "đã tích" in low or "hoàn thành" in low:
        return "OK"
    return _truncate_url_text(value, 10)


def _short_url_issue(value: str) -> str:
    if not value or value == "—":
        return ""
    s = (
        str(value)
        .replace("[LMS] ", "")
        .replace("[Zalo] ", "")
        .replace("[SPCK] ", "SPCK ")
    )
    s = s.replace("Chưa điểm danh", "Chưa ĐD LMS")
    s = s.replace("Chưa ghi nội dung bài học", "Thiếu ND")
    s = s.replace("Chưa có nội dung bài", "Thiếu ND")
    s = s.replace("Điền tóm tắt bài", "Thiếu ND")
    s = s.replace("Thiếu xếp hạng, chưa đủ họ tên", "Thiếu XH/họ tên")
    s = s.replace("Thiếu xếp hạng", "Thiếu XH")
    s = s.replace("Nhận xét HS sơ sài, thiếu đủ 3 ý", "NX thiếu ý")
    s = s.replace("Nhận xét thiếu ý", "NX thiếu ý")
    s = s.replace("Nhận xét học viên quá ngắn/sơ sài", "NX sơ sài")
    s = s.replace("Chưa gửi báo cáo nhận xét trên nhóm Zalo", "Trễ Zalo")
    s = s.replace("Kiểm tra tay trên LMS", "Cần KT LMS")
    s = s.replace(
        "Không tải được đầy đủ dữ liệu buổi học từ LMS, cần kiểm tra thủ công",
        "Cần KT LMS",
    )
    return _truncate_url_text(s, 24)


def _compose_gmail_url(to_joined: str, subject: str, body: str) -> str:
    return (
        "https://mail.google.com/mail/?view=cm&fs=1"
        f"&to={quote(to_joined, safe=_URL_SAFE_CHARS)}"
        f"&su={quote(subject, safe=_URL_SAFE_CHARS)}"
        f"&body={quote(body, safe=_URL_SAFE_CHARS)}"
    )


def _prepare_email_row_fields(
    idx: int,
    row: dict[str, Any],
    *,
    include_lms: bool = True,
) -> dict[str, str]:
    raw_st = row.get("scan_target")
    st: dict[str, Any] = raw_st if isinstance(raw_st, dict) else {}
    class_code = _clean_single_line(row.get("class_code"), "KHONG_RO_LOP")
    teacher = sanitize_teacher_display(row.get("teacher"), "Chưa phân công")
    lesson = _clean_single_line(row.get("lesson"), "—")
    class_date = _clean_single_line(row.get("class_date"), "—")
    raw_zalo_val = (
        row.get("zalo_status") if row.get("zalo_status") is not None else row.get("status")
    )
    zalo_status = normalize_zalo_status_text(
        _clean_single_line(raw_zalo_val, "Chưa xác định"),
        item=row,
        st=st,
    )
    lms_status = (
        resolve_lms_status(row, _clean_single_line(row.get("lms_status"), "Chưa quét LMS"))
        if include_lms
        else LMS_CHECK_DISABLED_STATUS
    )
    computed_category = categorize_row({**row, "zalo_status": zalo_status})
    raw_cat = str(row.get("category") or "").strip()
    is_stale_not_found_review = (
        raw_cat == CATEGORY_REVIEW
        and str(row.get("evidence_state") or "").strip().upper() == NOT_FOUND_VERIFIED
        and computed_category in {CATEGORY_MISSING, CATEGORY_EXEMPT, CATEGORY_DONE}
    )
    row_category = computed_category if is_stale_not_found_review else (raw_cat or computed_category)
    raw_eval = str(row.get("evaluation_status") or "").strip()
    if (
        not include_lms
        or not raw_eval
        or is_stale_not_found_review
        or "lms_comments" in row
        or "lms_comments" in st
        or "lms_attendance" in row
        or "lms_attendance" in st
        or raw_eval
        in {
            "❌ Chưa nộp SPCK trên LMS",
            "❌ SPCK chưa có nhận xét trên LMS",
            "⚠️ Chưa nộp SPCK trên LMS",
            "⚠️ SPCK chưa có nhận xét trên LMS",
        }
        or row_category == CATEGORY_MISSING
        or has_spck_missing_fail(row)
        or has_spck_comment_missing_fail(row)
    ):
        raw_eval = _resolve_row_evaluation_status(
            zalo_status=zalo_status,
            lms_status=lms_status,
            nx_zalo_checked=row.get("nx_zalo_checked"),
            nx_lms_checked=row.get("nx_lms_checked"),
            row=row,
            category=row_category,
            raw_evaluation_status=raw_eval,
            include_lms=include_lms,
        )
    evaluation_status = _clean_single_line(raw_eval, "—")
    raw_issue = str(row.get("issue_description") or "").strip()
    if raw_issue:
        raw_issue = _resolve_row_issue_description(
            {"qc_issue_note": raw_issue},
            st={},
            include_lms=include_lms,
        )
    if not raw_issue:
        raw_issue = _resolve_row_issue_description(row, st=st, include_lms=include_lms)
    issue_description = _clean_single_line(raw_issue, "—")
    verified_at = _clean_single_line(row.get("verified_at"), "—")
    is_zalo_missing = row_category == CATEGORY_MISSING
    is_lms_failed = include_lms and lms_status.startswith("❌")
    if is_zalo_missing and is_lms_failed:
        nx_group = "both"
    elif is_zalo_missing:
        nx_group = "zalo_only"
    elif is_lms_failed:
        nx_group = "lms_only"
    else:
        nx_group = "review"
    return {
        "stt": str(idx),
        "class_code": class_code,
        "lesson": lesson,
        "class_date": class_date,
        "teacher": teacher,
        "zalo_status": zalo_status,
        "lms_status": lms_status,
        "evaluation_status": evaluation_status,
        "issue_description": issue_description,
        "verified_at": verified_at,
        "is_zalo_missing": "1" if is_zalo_missing else "",
        "is_lms_failed": "1" if is_lms_failed else "",
        "nx_group": nx_group,
    }


def _build_unicode_table(
    prepared_rows: list[dict[str, str]],
    *,
    include_lms: bool = True,
) -> str:
    col_specs: tuple[tuple[str, str, int], ...] = (
        (
            ("stt", "STT", 4),
            ("class_code", "Mã lớp", 16),
            ("lesson", "Buổi", 5),
            ("class_date", "Ngày học", 10),
            ("teacher", "Giảng viên", 22),
            ("zalo_status", "NX Zalo", 22),
            ("lms_status", "NX LMS", 24),
            ("issue_description", "Mô tả vấn đề", 36),
        )
        if include_lms
        else (
            ("stt", "STT", 4),
            ("class_code", "Mã lớp", 16),
            ("lesson", "Buổi", 5),
            ("class_date", "Ngày học", 10),
            ("teacher", "Giảng viên", 22),
            ("zalo_status", "NX Zalo", 22),
            ("issue_description", "Mô tả vấn đề", 42),
        )
    )
    matrix: list[list[str]] = []
    for item in prepared_rows:
        matrix.append(
            [
                _truncate_cell(item.get(key, "—"), max_w)
                for key, _hdr, max_w in col_specs
            ]
        )
    widths: list[int] = []
    for col_idx, (_key, hdr, max_w) in enumerate(col_specs):
        col_max = _display_width(hdr)
        for row_cells in matrix:
            col_max = max(col_max, _display_width(row_cells[col_idx]))
        widths.append(min(max_w, col_max))

    top_border = "┌" + "┬".join("─" * (w + 2) for w in widths) + "┐"
    mid_border = "├" + "┼".join("─" * (w + 2) for w in widths) + "┤"
    bot_border = "└" + "┴".join("─" * (w + 2) for w in widths) + "┘"

    header_line = (
        "│"
        + "│".join(
            f" {_pad_cell(_truncate_cell(hdr, widths[i]), widths[i])} "
            for i, (_key, hdr, _max_w) in enumerate(col_specs)
        )
        + "│"
    )
    lines = [top_border, header_line, mid_border]
    for row_cells in matrix:
        lines.append(
            "│"
            + "│".join(
                f" {_pad_cell(row_cells[i], widths[i])} "
                for i in range(len(col_specs))
            )
            + "│"
        )
    lines.append(bot_border)
    return "\n".join(lines)


def _count_unique_classes(rows: list[dict[str, Any]] | None) -> int:
    if not isinstance(rows, list):
        return 0
    seen: set[str] = set()
    for row in rows:
        if not isinstance(row, dict):
            continue
        code = str(row.get("class_code") or "").strip().upper()
        if code and code != "KHONG_RO_LOP":
            seen.add(code)
    return len(seen)


SMTP_DUPLICATE_WINDOW_SECONDS = 300


def _parse_iso_utc(raw_value: Any) -> datetime | None:
    text = str(raw_value or "").strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _render_teacher_name_html(name_part: str, teaching_week_url: str = "") -> str:
    escaped_name = html.escape(name_part)
    if teaching_week_url and name_part.strip().casefold() not in _NON_LINKABLE_TEACHER_NAMES:
        instructor_url = f"{teaching_week_url}&instructor={quote(name_part.strip(), safe='')}"
        return (
            f'<a href="{html.escape(instructor_url, quote=True)}" target="_blank" '
            'rel="noopener noreferrer" style="color:#0f172a;font-weight:600;'
            'text-decoration:underline;text-decoration-color:#94a3b8;" '
            'title="Xem các lớp của giảng viên này trên Teaching">'
            f"{escaped_name}</a>"
        )
    return f'<span style="font-weight:600;color:#0f172a;">{escaped_name}</span>'


def _render_teacher_cell_html(teacher_text: str, *, teaching_week_url: str = "") -> str:
    match = _TEACHER_LATE_SUFFIX_RE.match(teacher_text)
    if not match:
        return _render_teacher_name_html(teacher_text, teaching_week_url)
    name_part = match.group(1).strip() or teacher_text
    late_count = int(match.group(2))
    late_label = f"{late_count} {match.group(3).strip()}"
    if late_count >= 2:
        badge_style = (
            "display:inline-block;margin-top:3px;padding:1px 6px;border-radius:4px;"
            "background:#fee2e2;color:#b91c1c;border:1px solid #fecaca;"
            "font-size:11px;font-weight:600;line-height:1.4;white-space:nowrap;"
        )
    else:
        badge_style = (
            "display:inline-block;margin-top:3px;padding:1px 6px;border-radius:4px;"
            "background:#fef3c7;color:#b45309;border:1px solid #fde68a;"
            "font-size:11px;font-weight:600;line-height:1.4;white-space:nowrap;"
        )
    name_html = _render_teacher_name_html(name_part, teaching_week_url)
    return (
        f'<div style="font-weight:600;color:#0f172a;line-height:1.35;">{name_html}</div>'
        f'<div><span style="{badge_style}">⏱ {html.escape(late_label)}</span></div>'
    )


def _compute_nx_failure_breakdown(
    prepared_nx_rows: list[dict[str, str]],
    *,
    include_lms: bool = True,
) -> dict[str, int]:
    zalo_missing = 0
    review_count = 0
    lms_failed = 0
    both_failed = 0
    missing_content = 0
    for item in prepared_nx_rows:
        z_miss = item.get("is_zalo_missing") == "1"
        l_fail = include_lms and item.get("is_lms_failed") == "1"
        if z_miss:
            zalo_missing += 1
        elif not l_fail:
            review_count += 1
        if l_fail:
            lms_failed += 1
        if z_miss and l_fail:
            both_failed += 1
        if include_lms:
            issue_low = str(item.get("issue_description") or "").lower()
            if "chưa có nội dung bài" in issue_low or "chưa ghi nội dung bài học" in issue_low:
                missing_content += 1
    return {
        "zalo_missing": zalo_missing,
        "review_count": review_count,
        "lms_failed": lms_failed,
        "both_failed": both_failed,
        "missing_content": missing_content,
    }


def _build_html_rows_table(
    prepared_rows: list[dict[str, str]],
    *,
    header_bg: str = "#0f172a",
    teaching_week_url: str = "",
    show_nx_group_headers: bool = False,
    include_lms: bool = True,
) -> str:
    headers = EMAIL_TABLE_HEADERS if include_lms else EMAIL_TABLE_HEADERS_ZALO_ONLY
    col_specs = _EMAIL_TABLE_COL_SPECS if include_lms else _EMAIL_TABLE_COL_SPECS_ZALO_ONLY
    group_meta = _NX_GROUP_META if include_lms else _NX_GROUP_META_ZALO_ONLY
    issue_col_idx = len(headers) - 1
    group_counts: dict[str, int] = {}
    if show_nx_group_headers:
        for item in prepared_rows:
            g_key = item.get("nx_group") or "review"
            group_counts[g_key] = group_counts.get(g_key, 0) + 1
    seen_groups: set[str] = set()
    html_rows: list[str] = []
    for row_idx, item in enumerate(prepared_rows):
        if show_nx_group_headers:
            g_key = item.get("nx_group") or "review"
            if g_key not in seen_groups:
                seen_groups.add(g_key)
                anchor_id, label, g_bg, g_color, g_border = group_meta.get(
                    g_key, group_meta["review"]
                )
                g_count = group_counts.get(g_key, 0)
                html_rows.append(
                    f'<tr id="{anchor_id}">'
                    f'<td colspan="{len(headers)}" style="border:1px solid #cbd5e1;'
                    f'border-left:4px solid {g_border};background:{g_bg};color:{g_color};'
                    'padding:7px 10px;font-size:12px;font-weight:700;">'
                    f"{html.escape(label)} ({g_count} buổi)</td></tr>"
                )
        is_zalo_missing = item.get("is_zalo_missing") == "1"
        is_lms_failed = include_lms and item.get("is_lms_failed") == "1"
        is_both_failed = is_zalo_missing and is_lms_failed
        row_bg = "#fff5f5" if is_both_failed else ("#ffffff" if row_idx % 2 == 0 else "#f8fafc")
        if include_lms:
            cells = [
                item["stt"],
                sanitize_csv_cell(item["class_code"]) or "—",
                sanitize_csv_cell(item["lesson"]) or "—",
                sanitize_csv_cell(item["class_date"]) or "—",
                sanitize_csv_cell(item["teacher"]) or "—",
                sanitize_csv_cell(item["zalo_status"]) or "—",
                sanitize_csv_cell(item["lms_status"]) or "—",
                sanitize_csv_cell(item["issue_description"]) or "—",
            ]
        else:
            cells = [
                item["stt"],
                sanitize_csv_cell(item["class_code"]) or "—",
                sanitize_csv_cell(item["lesson"]) or "—",
                sanitize_csv_cell(item["class_date"]) or "—",
                sanitize_csv_cell(item["teacher"]) or "—",
                sanitize_csv_cell(item["zalo_status"]) or "—",
                sanitize_csv_cell(item["issue_description"]) or "—",
            ]
        td_parts: list[str] = []
        for col_i, cell in enumerate(cells):
            extra_style = ""
            cell_html = html.escape(cell)
            if col_i == 0:
                if is_both_failed:
                    extra_style = (
                        "text-align:center;font-weight:700;color:#dc2626;"
                        "border-left:3px solid #dc2626;white-space:nowrap;"
                    )
                else:
                    extra_style = "text-align:center;font-weight:600;color:#475569;white-space:nowrap;"
            elif col_i == 1:
                extra_style = "font-weight:700;color:#0f172a;white-space:nowrap;"
            elif col_i in (2, 3):
                extra_style = "text-align:center;color:#334155;white-space:nowrap;"
            elif col_i == 4:
                extra_style = "color:#0f172a;line-height:1.4;"
                cell_html = _render_teacher_cell_html(cell, teaching_week_url=teaching_week_url)
            elif col_i == 5 and is_zalo_missing:
                extra_style = "color:#dc2626;font-weight:700;"
                cell_html = f'<span style="color:#dc2626;font-weight:700;">{cell_html}</span>'
            elif include_lms and col_i == 6 and is_lms_failed:
                extra_style = "color:#dc2626;font-weight:700;"
                cell_html = f'<span style="color:#dc2626;font-weight:700;">{cell_html}</span>'
            elif col_i == 5 or (include_lms and col_i == 6):
                if cell.startswith("✅"):
                    extra_style = "color:#15803d;font-weight:600;"
                    cell_html = f'<span style="color:#15803d;font-weight:600;">{cell_html}</span>'
                elif cell.startswith(("⚠️", "⚠", "🟡")):
                    extra_style = "color:#b45309;font-weight:600;"
                    cell_html = f'<span style="color:#b45309;font-weight:600;">{cell_html}</span>'
                elif cell.startswith("⏳"):
                    extra_style = "color:#475569;font-weight:600;"
                    cell_html = f'<span style="color:#475569;font-weight:600;">{cell_html}</span>'
            elif col_i == issue_col_idx:
                if cell != "—":
                    extra_style = "color:#334155;font-weight:400;line-height:1.5;"
                    issues_list = _split_display_issues(cell)
                    issue_items: list[str] = []
                    for issue_idx, issue in enumerate(issues_list):
                        margin_css = "margin:0;" if issue_idx == len(issues_list) - 1 else "margin:0 0 4px;"
                        issue_style = margin_css
                        code = issue_code(issue)
                        if re.match(
                            r"^\[Zalo\]\s*Chưa\s+(?:gửi|nhận\s+xét|báo\s+cáo)",
                            issue,
                            flags=re.IGNORECASE,
                        ) or (
                            include_lms
                            and re.match(
                                r"^\[LMS\]\s*(?:Chưa\s+(?:(?:có\s+)?(?:NX|nhận\s+xét)|điểm\s+danh)|Thiếu\s+nhận\s+xét)",
                                issue,
                                flags=re.IGNORECASE,
                            )
                        ):
                            issue_style += "color:#dc2626;font-weight:600;"
                        elif include_lms and code in {
                            ISSUE_CODE_LMS_SPCK_MISSING,
                            ISSUE_CODE_LMS_SPCK_COMMENT_MISSING,
                        }:
                            issue_style += "color:#b45309;font-weight:600;"
                        issue_items.append(f'<li style="{issue_style}">{html.escape(issue)}</li>')
                    cell_html = '<ul style="margin:0;padding-left:16px;">' + "".join(issue_items) + "</ul>"
                elif is_zalo_missing or is_lms_failed:
                    extra_style = "color:#334155;font-weight:400;line-height:1.5;"
                    fallback_issues: list[str] = []
                    if is_zalo_missing:
                        fallback_issues.append("[Zalo] Chưa gửi nhận xét")
                    if is_lms_failed:
                        fallback_issues.append("[LMS] Chưa hoàn tất nhận xét")
                    fb_items = [
                        (
                            f'<li style="margin:{"0" if fb_i == len(fallback_issues) - 1 else "0 0 4px"};'
                            f'color:#dc2626;font-weight:600;">{html.escape(fb_text)}</li>'
                        )
                        for fb_i, fb_text in enumerate(fallback_issues)
                    ]
                    cell_html = '<ul style="margin:0;padding-left:16px;">' + "".join(fb_items) + "</ul>"
                else:
                    extra_style = "text-align:center;color:#94a3b8;"
                    cell_html = '<span style="color:#94a3b8;">—</span>'
            td_parts.append(
                f'<td style="border:1px solid #cbd5e1;padding:8px 10px;font-size:13px;line-height:1.45;vertical-align:top;background:{row_bg};{extra_style}">'
                f"{cell_html}</td>"
            )
        html_rows.append(f"<tr>{''.join(td_parts)}</tr>")

    colgroup_html = (
        "<colgroup>"
        + "".join(f'<col style="width:{col_w};">' for col_w, _align in col_specs)
        + "</colgroup>"
    )
    th_html = "".join(
        f'<th width="{col_w}" style="width:{col_w};border:1px solid {header_bg};background:{header_bg};color:#ffffff;'
        f'padding:9px 10px;font-size:12px;font-weight:700;text-align:{col_align};white-space:nowrap;">'
        f"{html.escape(header)}</th>"
        for header, (col_w, col_align) in zip(headers, col_specs)
    )
    return (
        '<table style="border-collapse:collapse;table-layout:auto;width:100%;max-width:1120px;margin-top:12px;'
        'font-family:Inter,Segoe UI,Arial,sans-serif;">'
        f"{colgroup_html}"
        f"<thead><tr>{th_html}</tr></thead>"
        f"<tbody>{''.join(html_rows)}</tbody>"
        "</table>"
    )


def build_failed_classes_email_package(
    *,
    week: int,
    year: int,
    failed_rows: list[dict[str, Any]],
    total_rows_count: int,
    selected_job_id: int | None,
    recipients: list[str],
    all_rows: list[dict[str, Any]] | None = None,
    execution_mode: str = "production",
    is_dry_run: bool = False,
    execution_mode_badge: str | None = None,
    bcnb_base_url: str | None = None,
    include_lms: bool = True,
) -> dict[str, Any]:
    """Build CSV attachment, subject, text/HTML bodies, and mailto/Gmail compose links."""
    safe_week = int(week)
    safe_year = int(year)
    valid_failed_rows = [row for row in failed_rows if isinstance(row, dict)]
    if not include_lms:
        valid_failed_rows = [
            row for row in valid_failed_rows if is_failed(row, include_lms=False)
        ]
    raw_nx_failed_rows = [
        row
        for row in valid_failed_rows
        if not is_spck_only_warning_row(row, include_lms=include_lms)
    ]
    ranked_nx_pairs = sorted(
        (
            (
                _nx_failure_sort_priority(
                    _prepare_email_row_fields(0, row, include_lms=include_lms)
                ),
                orig_idx,
                row,
            )
            for orig_idx, row in enumerate(raw_nx_failed_rows)
        ),
        key=lambda item: (item[0], item[1]),
    )
    nx_failed_rows = [row for _prio, _orig_idx, row in ranked_nx_pairs]
    spck_only_rows = (
        [
            row
            for row in valid_failed_rows
            if is_spck_only_warning_row(row, include_lms=True)
        ]
        if include_lms
        else []
    )
    ordered_failed_rows = [*nx_failed_rows, *spck_only_rows]
    teaching_week_url = _resolve_bcnb_week_url(safe_week, safe_year, bcnb_base_url)

    failed_count = len(valid_failed_rows)
    total_count = max(failed_count, int(total_rows_count))
    failed_classes_count = _count_unique_classes(valid_failed_rows)
    nx_failed_count = len(nx_failed_rows)
    nx_failed_classes_count = _count_unique_classes(nx_failed_rows)
    spck_only_count = len(spck_only_rows)
    spck_only_classes_count = _count_unique_classes(spck_only_rows)
    total_classes_count = max(
        failed_classes_count,
        _count_unique_classes(all_rows) if isinstance(all_rows, list) else failed_classes_count,
    )
    resolved_exec_mode = str(execution_mode or "production").strip().lower()
    resolved_is_dry_run = bool(
        is_dry_run
        or resolved_exec_mode in {"dry-run", "dry_run"}
        or str(execution_mode_badge or "").strip().upper() == "DRY-RUN"
    )
    resolved_badge = "DRY-RUN" if resolved_is_dry_run else None
    badge_prefix = f"[{resolved_badge}] " if resolved_badge else ""
    badge_suffix = f" [{resolved_badge}]" if resolved_badge else ""
    filename = (
        f"Bao_Cao_Lop_Loi_Tuan_W{safe_week:02d}_{safe_year}_DRY_RUN.csv"
        if resolved_is_dry_run
        else f"Bao_Cao_Lop_Loi_Tuan_W{safe_week:02d}_{safe_year}.csv"
    )
    csv_text = build_weekly_summary_csv(
        ordered_failed_rows,
        is_dry_run=resolved_is_dry_run,
        execution_mode_badge=resolved_badge,
        include_lms=include_lms,
    )

    job_suffix = f" (Job #{int(selected_job_id)})" if selected_job_id else ""
    if include_lms and nx_failed_count > 0 and spck_only_count > 0:
        subject = (
            f"{badge_prefix}[MindX BCNB] Báo cáo danh sách lớp lỗi Tuần W{safe_week:02d}/{safe_year}"
            f"{job_suffix} - {nx_failed_count}/{total_count} buổi lỗi NX ({nx_failed_classes_count} lớp) · "
            f"{spck_only_count} buổi lưu ý SPCK"
        )
    elif include_lms and nx_failed_count == 0 and spck_only_count > 0:
        subject = (
            f"{badge_prefix}[MindX BCNB] Báo cáo lưu ý SPCK Tuần W{safe_week:02d}/{safe_year}"
            f"{job_suffix} - 0/{total_count} buổi lỗi NX · {spck_only_count} buổi lưu ý SPCK ({spck_only_classes_count} lớp)"
        )
    else:
        subject = (
            f"{badge_prefix}[MindX BCNB] Báo cáo danh sách lớp lỗi Tuần W{safe_week:02d}/{safe_year}"
            f"{job_suffix} - {nx_failed_count}/{total_count} buổi học cần xử lý ({nx_failed_classes_count} lớp)"
        )

    prepared_nx_rows = [
        _prepare_email_row_fields(idx, row, include_lms=include_lms)
        for idx, row in enumerate(nx_failed_rows, start=1)
    ]
    prepared_spck_rows = (
        [
            _prepare_email_row_fields(idx, row, include_lms=True)
            for idx, row in enumerate(spck_only_rows, start=1)
        ]
        if include_lms
        else []
    )
    text_table_parts: list[str] = []
    if prepared_nx_rows:
        text_table_parts.append(
            _build_unicode_table(prepared_nx_rows, include_lms=include_lms)
        )
    else:
        text_table_parts.append(
            "✅ Không có buổi học lỗi nhận xét Zalo / LMS."
            if include_lms
            else "✅ Không có buổi học lỗi nhận xét Zalo."
        )
    if prepared_spck_rows:
        text_table_parts.append(
            "⚠️ Lưu ý lớp chưa hoàn tất SPCK trên LMS (đã hoàn tất NX Zalo & LMS, không tính lỗi nhận xét):\n"
            + _build_unicode_table(prepared_spck_rows, include_lms=True)
        )
    text_table = "\n\n".join(text_table_parts)

    def _format_text_lists(rows: list[dict[str, str]]) -> tuple[list[str], list[str], list[str]]:
        det: list[str] = []
        ultra: list[str] = []
        url_c: list[str] = []
        for item in rows:
            issue_suffix = (
                f" | Vấn đề: {item['issue_description']}"
                if item["issue_description"] and item["issue_description"] != "—"
                else ""
            )
            short_issue = (
                f" | {_truncate_cell(item['issue_description'], 48)}"
                if item["issue_description"] and item["issue_description"] != "—"
                else ""
            )
            clean_teacher = (
                re.sub(r"\s*\([^)]*\)", "", item["teacher"] or "").strip()
                or item["teacher"]
            )
            short_date = (
                item["class_date"][:5]
                if len(item["class_date"]) >= 5
                else item["class_date"]
            )
            short_url_issue = _short_url_issue(item["issue_description"])
            url_issue_suffix = f" - {short_url_issue}" if short_url_issue else ""
            if include_lms:
                det.append(
                    f"{item['stt']}. [{item['class_code']}] GV: {item['teacher']} | Buổi {item['lesson']} ({item['class_date']}) "
                    f"| Zalo: {item['zalo_status']} | LMS: {item['lms_status']}{issue_suffix}"
                )
                ultra.append(
                    f"{item['stt']}. [{item['class_code']}] B{item['lesson']} ({item['class_date']}) "
                    f"| {_truncate_cell(item['teacher'], 22)} "
                    f"| Zalo:{_truncate_cell(item['zalo_status'], 18)} "
                    f"| LMS:{_truncate_cell(item['lms_status'], 16)}"
                    f"{short_issue}"
                )
                url_c.append(
                    f"{item['stt']}. {item['class_code']} B{item['lesson']} ({short_date}) "
                    f"- {_truncate_url_text(clean_teacher, 18)} "
                    f"- Zalo:{_short_url_status(item['zalo_status'])}/LMS:{_short_url_status(item['lms_status'])}"
                    f"{url_issue_suffix}"
                )
            else:
                det.append(
                    f"{item['stt']}. [{item['class_code']}] GV: {item['teacher']} | Buổi {item['lesson']} ({item['class_date']}) "
                    f"| Zalo: {item['zalo_status']}{issue_suffix}"
                )
                ultra.append(
                    f"{item['stt']}. [{item['class_code']}] B{item['lesson']} ({item['class_date']}) "
                    f"| {_truncate_cell(item['teacher'], 22)} "
                    f"| Zalo:{_truncate_cell(item['zalo_status'], 18)}"
                    f"{short_issue}"
                )
                url_c.append(
                    f"{item['stt']}. {item['class_code']} B{item['lesson']} ({short_date}) "
                    f"- {_truncate_url_text(clean_teacher, 18)} "
                    f"- Zalo:{_short_url_status(item['zalo_status'])}"
                    f"{url_issue_suffix}"
                )
        return det, ultra, url_c

    nx_det, nx_ultra, nx_url = _format_text_lists(prepared_nx_rows)
    spck_det, spck_ultra, spck_url = _format_text_lists(prepared_spck_rows)

    detail_lines: list[str] = list(nx_det)
    ultra_compact_lines: list[str] = list(nx_ultra)
    url_compact_lines: list[str] = list(nx_url)
    if spck_det:
        if detail_lines:
            detail_lines.append("")
        detail_lines.append("⚠️ Lưu ý lớp chưa hoàn tất SPCK trên LMS (đã hoàn tất NX Zalo & LMS):")
        detail_lines.extend(spck_det)
    if spck_ultra:
        if ultra_compact_lines:
            ultra_compact_lines.append("")
        ultra_compact_lines.append("⚠️ Lưu ý SPCK (đã xong NX Zalo & LMS):")
        ultra_compact_lines.extend(spck_ultra)
    if spck_url:
        if url_compact_lines:
            url_compact_lines.append("")
        url_compact_lines.append("Lưu ý SPCK:")
        url_compact_lines.extend(spck_url)

    nx_breakdown = _compute_nx_failure_breakdown(
        prepared_nx_rows, include_lms=include_lms
    )
    breakdown_parts: list[str] = []
    if nx_failed_count > 0:
        if include_lms:
            if nx_breakdown["zalo_missing"] > 0:
                breakdown_parts.append(f"Thiếu Zalo: {nx_breakdown['zalo_missing']}")
            if nx_breakdown["lms_failed"] > 0:
                breakdown_parts.append(f"Thiếu LMS: {nx_breakdown['lms_failed']}")
            if nx_breakdown["both_failed"] > 0:
                breakdown_parts.append(f"Thiếu cả hai: {nx_breakdown['both_failed']}")
            if nx_breakdown["missing_content"] > 0:
                breakdown_parts.append(f"Thiếu nội dung bài: {nx_breakdown['missing_content']}")
        else:
            if nx_breakdown["zalo_missing"] > 0:
                breakdown_parts.append(
                    f"Chưa nhận xét Zalo: {nx_breakdown['zalo_missing']}"
                )
            if nx_breakdown["review_count"] > 0:
                breakdown_parts.append(
                    f"Cần kiểm tra thủ công: {nx_breakdown['review_count']}"
                )
    breakdown_text_suffix = (
        f" — {' · '.join(breakdown_parts)}" if breakdown_parts else ""
    )

    nx_summary_label = (
        "Số buổi học lỗi nhận xét (Zalo / LMS)"
        if include_lms
        else "Số buổi học lỗi nhận xét Zalo"
    )
    col_count_label = "8 cột" if include_lms else "7 cột"

    header_lines = [
        "Kính gửi Quản lý,",
        "",
        f"Hệ thống Zalo & BCNB Automation gửi báo cáo danh sách các lớp lỗi/chưa hoàn tất trong Tuần W{safe_week:02d}/{safe_year}{job_suffix}{badge_suffix}:",
        f"- Tổng số buổi học trong kỳ: {total_count} ({total_classes_count} lớp)",
        f"- {nx_summary_label}: {nx_failed_count} ({nx_failed_classes_count} lớp){breakdown_text_suffix}",
    ]
    if spck_only_count > 0:
        header_lines.append(
            f"- Lưu ý chưa hoàn tất SPCK trên LMS (không tính lỗi NX): {spck_only_count} ({spck_only_classes_count} lớp)"
        )
    if teaching_week_url:
        header_lines.append(f"- Trang quản lý nhận xét: {teaching_week_url}")
    header_lines.append("")
    footer_lines = [
        "",
        "Trân trọng,",
        "MindX Zalo & BCNB Automation",
    ]
    text_lines = [
        *header_lines,
        "Bảng tổng hợp các lớp cần xử lý (Mẹo: Bảng HTML kẻ khung đã được copy sẵn vào Clipboard, bạn có thể bấm Ctrl+V để dán bảng màu vào Gmail):",
        text_table,
        "",
        "Chi tiết từng lớp:",
        *detail_lines,
        *footer_lines,
    ]
    text_body = "\n".join(text_lines)
    compose_compact_body = "\n".join(
        [
            *header_lines,
            "Danh sách chi tiết các lớp cần xử lý (Mẹo: Bảng HTML kẻ khung đã được copy sẵn vào Clipboard, bạn có thể bấm Ctrl+V để dán bảng màu vào Gmail):",
            *detail_lines,
            *footer_lines,
        ]
    )
    compose_ultra_compact_body = "\n".join(
        [
            *header_lines,
            "Danh sách rút gọn các lớp cần xử lý (Mẹo: Bấm Ctrl+V để dán bảng đầy đủ từ Clipboard):",
            *ultra_compact_lines,
            *footer_lines,
        ]
    )
    spck_url_summary = (
        f"; {spck_only_count} buổi lưu ý SPCK" if spck_only_count > 0 else ""
    )
    compose_url_compact_body = "\n".join(
        [
            "Kính gửi Quản lý,",
            f"Báo cáo lớp lỗi Tuần W{safe_week:02d}/{safe_year}{job_suffix}{badge_suffix}: {nx_failed_count}/{total_count} buổi lỗi NX ({nx_failed_classes_count} lớp){spck_url_summary}.",
            f"(Mẹo: Bảng {col_count_label} kẻ khung đã tự động copy vào Clipboard - bấm Ctrl+V trong Gmail để dán bảng màu đầy đủ)",
            "",
            *url_compact_lines,
            *footer_lines,
        ]
    )

    html_table_parts: list[str] = []
    if prepared_nx_rows:
        html_table_parts.append(
            _build_html_rows_table(
                prepared_nx_rows,
                header_bg="#0f172a",
                teaching_week_url=teaching_week_url,
                show_nx_group_headers=True,
                include_lms=include_lms,
            )
        )
    else:
        empty_table_msg = (
            "✅ Không có buổi học lỗi nhận xét Zalo / LMS."
            if include_lms
            else "✅ Không có buổi học lỗi nhận xét Zalo."
        )
        html_table_parts.append(
            f'<p style="margin:10px 0;color:#15803d;font-weight:600;">{empty_table_msg}</p>'
        )
    if prepared_spck_rows:
        html_table_parts.append(
            '<p id="group-spck-only" style="margin:18px 0 6px;font-size:13px;font-weight:700;color:#b45309;">'
            "⚠️ Lưu ý lớp chưa hoàn tất SPCK trên LMS — Đã hoàn tất NX Zalo &amp; LMS (không tính lỗi nhận xét):</p>"
            + _build_html_rows_table(
                prepared_spck_rows,
                header_bg="#78350f",
                teaching_week_url=teaching_week_url,
                include_lms=True,
            )
        )
    html_table = "".join(html_table_parts)
    present_nx_groups = {item.get("nx_group") or "review" for item in prepared_nx_rows}
    zalo_anchor = "#group-zalo-only" if "zalo_only" in present_nx_groups else "#group-both-failed"
    lms_anchor = "#group-lms-only" if "lms_only" in present_nx_groups else "#group-both-failed"
    html_breakdown_badges: list[str] = []
    if nx_failed_count > 0:
        if include_lms:
            if nx_breakdown["both_failed"] > 0:
                html_breakdown_badges.append(
                    '<a href="#group-both-failed" style="display:inline-block;margin:4px 6px 0 0;padding:3px 9px;border-radius:4px;'
                    'background:#fecaca;color:#991b1b;font-size:12px;font-weight:700;text-decoration:none;border:1px solid #fca5a5;">'
                    f'Thiếu cả hai: {nx_breakdown["both_failed"]}</a>'
                )
            if nx_breakdown["zalo_missing"] > 0:
                html_breakdown_badges.append(
                    f'<a href="{zalo_anchor}" style="display:inline-block;margin:4px 6px 0 0;padding:3px 9px;border-radius:4px;'
                    'background:#fee2e2;color:#b91c1c;font-size:12px;font-weight:600;text-decoration:none;border:1px solid #fecaca;">'
                    f'Thiếu Zalo: {nx_breakdown["zalo_missing"]}</a>'
                )
            if nx_breakdown["lms_failed"] > 0:
                html_breakdown_badges.append(
                    f'<a href="{lms_anchor}" style="display:inline-block;margin:4px 6px 0 0;padding:3px 9px;border-radius:4px;'
                    'background:#fee2e2;color:#b91c1c;font-size:12px;font-weight:600;text-decoration:none;border:1px solid #fecaca;">'
                    f'Thiếu LMS: {nx_breakdown["lms_failed"]}</a>'
                )
            if nx_breakdown["missing_content"] > 0:
                html_breakdown_badges.append(
                    '<span style="display:inline-block;margin:4px 6px 0 0;padding:3px 9px;border-radius:4px;'
                    'background:#e2e8f0;color:#334155;font-size:12px;font-weight:600;">'
                    f'Thiếu nội dung bài: {nx_breakdown["missing_content"]}</span>'
                )
        else:
            if nx_breakdown["zalo_missing"] > 0:
                html_breakdown_badges.append(
                    '<a href="#group-zalo-only" style="display:inline-block;margin:4px 6px 0 0;padding:3px 9px;border-radius:4px;'
                    'background:#fee2e2;color:#b91c1c;font-size:12px;font-weight:600;text-decoration:none;border:1px solid #fecaca;">'
                    f'Chưa nhận xét Zalo: {nx_breakdown["zalo_missing"]}</a>'
                )
            if nx_breakdown["review_count"] > 0:
                html_breakdown_badges.append(
                    '<a href="#group-review" style="display:inline-block;margin:4px 6px 0 0;padding:3px 9px;border-radius:4px;'
                    'background:#f1f5f9;color:#334155;font-size:12px;font-weight:600;text-decoration:none;border:1px solid #cbd5e1;">'
                    f'Cần kiểm tra thủ công: {nx_breakdown["review_count"]}</a>'
                )
    if spck_only_count > 0:
        html_breakdown_badges.append(
            '<a href="#group-spck-only" style="display:inline-block;margin:4px 6px 0 0;padding:3px 9px;border-radius:4px;'
            'background:#fef3c7;color:#b45309;font-size:12px;font-weight:600;text-decoration:none;border:1px solid #fde68a;">'
            f'Lưu ý SPCK: {spck_only_count}</a>'
        )
    html_breakdown_div = (
        '<div style="margin-top:4px;">' + "".join(html_breakdown_badges) + "</div>"
        if html_breakdown_badges
        else ""
    )
    spck_summary_li = (
        f'<li style="margin:4px 0 0;">Lưu ý chưa hoàn tất SPCK trên LMS (không tính lỗi NX): '
        f'<strong style="color:#b45309;">{spck_only_count}</strong> ({spck_only_classes_count} lớp)</li>'
        if spck_only_count > 0
        else ""
    )
    teaching_cta_html = (
        '<div style="margin-top:10px;padding-top:8px;border-top:1px solid #e2e8f0;">'
        f'<a href="{html.escape(teaching_week_url, quote=True)}" target="_blank" rel="noopener noreferrer" '
        'style="display:inline-block;padding:7px 14px;border-radius:6px;background:#0f172a;color:#ffffff;'
        'font-size:12px;font-weight:700;text-decoration:none;">'
        f"📋 Mở trang quản lý nhận xét Tuần W{safe_week:02d}/{safe_year} ↗</a>"
        '<div style="margin-top:5px;font-size:12px;color:#64748b;">'
        "Mẹo: Nhấn trực tiếp vào tên <strong>Giảng viên</strong> trong bảng để mở Teaching đã lọc sẵn đúng giảng viên đó."
        "</div></div>"
        if teaching_week_url
        else ""
    )
    dual_fail_legend_html = (
        '<p style="margin:8px 0 0;font-size:12px;color:#64748b;">'
        '<span style="display:inline-block;width:10px;height:10px;background:#fff5f5;'
        'border:1px solid #fca5a5;border-left:3px solid #dc2626;vertical-align:middle;margin-right:6px;"></span>'
        "Dòng nền đỏ nhạt: lớp thiếu đồng thời cả NX Zalo và NX LMS (đã xếp lên trên cùng để ưu tiên xử lý trước).</p>"
        if include_lms and nx_breakdown["both_failed"] > 0
        else ""
    )
    html_body = (
        '<div style="font-family:Inter,Segoe UI,Arial,sans-serif;color:#0f172a;line-height:1.5;font-size:14px;">'
        "<p style=\"margin:0 0 8px;\">Kính gửi Quản lý,</p>"
        f'<p style="margin:0 0 10px;">Hệ thống <strong>MindX Zalo &amp; BCNB Automation</strong> gửi báo cáo danh sách các lớp lỗi/chưa hoàn tất trong '
        f"<strong>Tuần W{safe_week:02d}/{safe_year}{html.escape(job_suffix)}{html.escape(badge_suffix)}</strong>:</p>"
        '<div style="background:#f8fafc;border:1px solid #cbd5e1;border-left:4px solid #0f172a;border-radius:6px;'
        'padding:10px 14px;margin:0 0 12px;max-width:1120px;box-sizing:border-box;">'
        '<ul style="margin:0;padding-left:18px;">'
        f'<li style="margin:0 0 4px;">Tổng số buổi học trong kỳ: <strong>{total_count}</strong> ({total_classes_count} lớp)</li>'
        f'<li style="margin:0;">{html.escape(nx_summary_label)}: <strong style="color:#dc2626;">{nx_failed_count}</strong> ({nx_failed_classes_count} lớp)'
        f"{html_breakdown_div}</li>"
        f"{spck_summary_li}"
        "</ul>"
        f"{teaching_cta_html}"
        "</div>"
        f"{dual_fail_legend_html}"
        f"{html_table}"
        '<p style="margin-top:16px;font-size:12px;color:#475569;">Trân trọng,<br>MindX Zalo &amp; BCNB Automation</p>'
        "</div>"
    )

    to_joined = ",".join(recipients)
    candidate_bodies = (
        text_body,
        compose_compact_body,
        compose_ultra_compact_body,
        compose_url_compact_body,
    )
    url_body_preview = compose_url_compact_body
    gmail_body_truncated = True
    for candidate in candidate_bodies:
        if len(_compose_gmail_url(to_joined, subject, candidate)) <= MAX_GMAIL_COMPOSE_URL_LEN:
            url_body_preview = candidate
            gmail_body_truncated = False
            break

    if gmail_body_truncated:
        truncation_notice = (
            "\n... [Nội dung URL Gmail bị giới hạn độ dài - "
            "Hãy bấm Ctrl+V để dán bảng đầy đủ từ Clipboard]"
        )
        kept_lines: list[str] = []
        for line in compose_url_compact_body.splitlines():
            trial_body = "\n".join([*kept_lines, line]).rstrip() + truncation_notice
            if (
                len(_compose_gmail_url(to_joined, subject, trial_body))
                > MAX_GMAIL_COMPOSE_URL_LEN
            ):
                break
            kept_lines.append(line)
        if kept_lines:
            url_body_preview = "\n".join(kept_lines).rstrip() + truncation_notice
        else:
            url_body_preview = truncation_notice.lstrip()

    gmail_compose_url = _compose_gmail_url(to_joined, subject, url_body_preview)
    mailto_url = (
        f"mailto:{quote(to_joined, safe=_URL_SAFE_CHARS)}"
        f"?subject={quote(subject, safe=_URL_SAFE_CHARS)}"
        f"&body={quote(url_body_preview, safe=_URL_SAFE_CHARS)}"
    )

    return {
        "filename": filename,
        "csv_text": csv_text,
        "subject": subject,
        "text_table": text_table,
        "text_body": text_body,
        "html_table": html_table,
        "html_body": html_body,
        "gmail_compose_url": gmail_compose_url,
        "gmail_body_truncated": gmail_body_truncated,
        "mailto_url": mailto_url,
        "total_classes_count": total_classes_count,
        "failed_classes_count": failed_classes_count,
        "nx_failed_count": nx_failed_count,
        "nx_failed_classes_count": nx_failed_classes_count,
        "spck_only_count": spck_only_count,
        "spck_only_classes_count": spck_only_classes_count,
        "lms_check_enabled": bool(include_lms),
        "execution_mode": "dry-run" if resolved_is_dry_run else "production",
        "is_dry_run": resolved_is_dry_run,
        "execution_mode_badge": resolved_badge,
    }


def _deliver_smtp_message(
    *,
    host: str,
    port: int,
    username: str,
    password: str,
    use_tls: bool,
    message: EmailMessage,
) -> dict[str, Any]:
    tls_context = ssl.create_default_context()
    send_started = False
    send_completed = False
    refused_result: dict[str, Any] = {}
    try:
        if int(port) == 465:
            with smtplib.SMTP_SSL(
                host=host,
                port=int(port),
                timeout=15.0,
                context=tls_context,
            ) as smtp:
                smtp.login(username, password)
                send_started = True
                refused = smtp.send_message(message)
                refused_result = dict(refused) if isinstance(refused, dict) else {}
                send_completed = True
        else:
            with smtplib.SMTP(host=host, port=int(port), timeout=15.0) as smtp:
                smtp.ehlo()
                if use_tls:
                    smtp.starttls(context=tls_context)
                    smtp.ehlo()
                smtp.login(username, password)
                send_started = True
                refused = smtp.send_message(message)
                refused_result = dict(refused) if isinstance(refused, dict) else {}
                send_completed = True
        return refused_result
    except (smtplib.SMTPRecipientsRefused, smtplib.SMTPSenderRefused) as exc:
        setattr(exc, "_smtp_before_write", True)
        raise
    except Exception as exc:
        if send_completed:
            return refused_result
        if not send_started:
            setattr(exc, "_smtp_before_write", True)
        else:
            setattr(exc, "_smtp_ambiguous_after_send", True)
        raise


def normalize_smtp_credentials(
    *,
    smtp_host: str,
    smtp_username: str,
    smtp_password: str,
    smtp_from: str,
) -> tuple[str, str, str, str]:
    clean_host = _clean_single_line(smtp_host, "")
    clean_user = _clean_single_line(smtp_username, "")
    clean_from = _clean_single_line(smtp_from, "")
    if clean_user.lower() in _PLACEHOLDER_SMTP_EMAILS:
        clean_user = ""
    if clean_from.lower() in _PLACEHOLDER_SMTP_EMAILS:
        clean_from = ""
    if not clean_user and clean_from and _EMAIL_RE.match(clean_from):
        clean_user = clean_from
    if not clean_from and clean_user:
        clean_from = clean_user

    raw_pwd = str(smtp_password or "").strip()
    if raw_pwd.lower() in _PLACEHOLDER_SMTP_PASSWORDS:
        raw_pwd = ""
    elif raw_pwd and (
        "gmail.com" in clean_host.lower()
        or "googlemail.com" in clean_host.lower()
    ):
        raw_pwd = re.sub(r"\s+", "", raw_pwd)
    return clean_host, clean_user, raw_pwd, clean_from


def _resolve_effective_smtp_config(
    settings: Any,
    *,
    env_file: Path | None = None,
    isolated_quality: bool = False,
) -> dict[str, Any]:
    configured_recipients: Any = getattr(
        settings, "report_email_recipients", DEFAULT_REPORT_EMAIL_RECIPIENTS
    )
    smtp_host = _clean_single_line(
        getattr(settings, "smtp_host", "smtp.gmail.com"), ""
    )
    raw_port = getattr(settings, "smtp_port", 587)
    try:
        smtp_port = max(1, min(65535, int(raw_port or 587)))
    except (TypeError, ValueError):
        smtp_port = 587
    smtp_username = _clean_single_line(getattr(settings, "smtp_username", ""), "")
    smtp_password = str(getattr(settings, "smtp_password", "") or "").strip()
    smtp_from = _clean_single_line(getattr(settings, "smtp_from", ""), "")
    smtp_use_tls = bool(getattr(settings, "smtp_use_tls", True))

    should_read_dotenv = False
    target_env_file = env_file
    if target_env_file is not None:
        should_read_dotenv = True
    elif (
        not isolated_quality
        and "unittest" not in sys.modules
        and settings is not None
        and type(settings).__name__ == "AppSettings"
    ):
        target_env_file = _PROJECT_ROOT / ".env"
        should_read_dotenv = True

    if should_read_dotenv and target_env_file is not None and target_env_file.is_file():
        try:
            from dotenv import dotenv_values

            env_vals = dotenv_values(target_env_file)
        except Exception:
            env_vals = {}
        raw_rec = (env_vals.get("REPORT_EMAIL_RECIPIENTS") or "").strip()
        if raw_rec:
            configured_recipients = tuple(
                item.strip() for item in raw_rec.split(",") if item.strip()
            )
        raw_host = _clean_single_line(env_vals.get("SMTP_HOST"), "")
        if raw_host:
            smtp_host = raw_host
        raw_env_port = (env_vals.get("SMTP_PORT") or "").strip()
        if raw_env_port:
            try:
                smtp_port = max(1, min(65535, int(raw_env_port)))
            except ValueError:
                pass
        if "SMTP_USERNAME" in env_vals and env_vals.get("SMTP_USERNAME") is not None:
            smtp_username = _clean_single_line(env_vals.get("SMTP_USERNAME"), "")
        if "SMTP_PASSWORD" in env_vals and env_vals.get("SMTP_PASSWORD") is not None:
            smtp_password = str(env_vals.get("SMTP_PASSWORD") or "").strip()
        if "SMTP_FROM" in env_vals and env_vals.get("SMTP_FROM") is not None:
            smtp_from = _clean_single_line(env_vals.get("SMTP_FROM"), "")
        raw_tls = (env_vals.get("SMTP_USE_TLS") or "").strip().lower()
        if raw_tls:
            smtp_use_tls = raw_tls != "false"

    norm_host, norm_user, norm_pwd, norm_from = normalize_smtp_credentials(
        smtp_host=smtp_host,
        smtp_username=smtp_username,
        smtp_password=smtp_password,
        smtp_from=smtp_from,
    )
    return {
        "configured_recipients": configured_recipients,
        "smtp_host": norm_host,
        "smtp_port": smtp_port,
        "smtp_username": norm_user,
        "smtp_password": norm_pwd,
        "smtp_from": norm_from,
        "smtp_use_tls": smtp_use_tls,
    }


async def send_failed_classes_report_email(
    *,
    settings: Any,
    week: int,
    year: int,
    all_rows: list[dict[str, Any]],
    failed_rows: list[dict[str, Any]],
    selected_job_id: int | None = None,
    requested_recipients: Any = None,
    confirm_duplicate: bool = False,
    execution_mode: str = "production",
    is_dry_run: bool = False,
    execution_mode_badge: str | None = None,
    audit_repo: Any = None,
    report_repo: Any = None,
    env_file: Path | None = None,
    include_lms: bool = True,
) -> dict[str, Any]:
    """Validate failed-classes rows, build CSV package, and dispatch via SMTP if configured."""
    resolved_report_repo = report_repo or ReportRepository()
    active_jobs = await resolved_report_repo.get_active_mutation_jobs_for_week(
        int(week), int(year)
    )
    if active_jobs:
        active_desc = ", ".join(
            f"#{j.get('id')} ({j.get('job_type')}:{j.get('status')})"
            for j in active_jobs
        )
        raise ReportEmailError(
            f"Tuần W{int(week):02d}/{int(year)} đang có tác vụ chạy hoặc chờ chạy ({active_desc}). "
            "Vui lòng đợi tác vụ hoàn tất trước khi gửi email báo cáo.",
            code="SCAN_ACTIVE_FOR_WEEK",
            status_code=409,
            extra={"active_jobs": active_jobs},
        )

    if not all_rows:
        raise ReportEmailError(
            "Chưa có dữ liệu báo cáo trong tuần đã chọn để xuất CSV và gửi mail.",
            code="EMPTY_WEEKLY_SUMMARY",
            status_code=409,
        )
    effective_failed_rows = (
        failed_rows
        if include_lms
        else [
            row
            for row in (failed_rows or [])
            if isinstance(row, dict) and is_failed(row, include_lms=False)
        ]
    )
    if not effective_failed_rows:
        raise ReportEmailError(
            "Không có lớp lỗi nào trong tuần đã chọn cần xuất CSV hoặc gửi mail.",
            code="NO_FAILED_CLASSES",
            status_code=409,
        )

    isolated_quality = os.getenv("ZALO_QUALITY_ISOLATED") == "1"
    smtp_cfg = _resolve_effective_smtp_config(
        settings,
        env_file=env_file,
        isolated_quality=isolated_quality,
    )
    configured_recipients = smtp_cfg["configured_recipients"]
    recipients = resolve_report_email_recipients(
        requested_recipients=requested_recipients,
        configured_recipients=configured_recipients,
    )
    package = build_failed_classes_email_package(
        week=week,
        year=year,
        failed_rows=effective_failed_rows,
        total_rows_count=len(all_rows),
        selected_job_id=selected_job_id,
        recipients=recipients,
        all_rows=all_rows,
        execution_mode=execution_mode,
        is_dry_run=is_dry_run,
        execution_mode_badge=execution_mode_badge,
        include_lms=include_lms,
    )
    resolved_exec_mode = str(package.get("execution_mode") or "production")
    resolved_is_dry_run = bool(package.get("is_dry_run", False))
    resolved_badge = package.get("execution_mode_badge")

    recipients_norm = sorted(
        {str(r).strip().lower() for r in recipients if str(r).strip()}
    )
    recipients_sha256 = hashlib.sha256(
        ",".join(recipients_norm).encode("utf-8")
    ).hexdigest()
    content_payload = f"{package['subject']}\n{package['text_body']}\n{package['csv_text']}"
    content_sha256 = hashlib.sha256(content_payload.encode("utf-8")).hexdigest()

    smtp_host = smtp_cfg["smtp_host"]
    smtp_port = smtp_cfg["smtp_port"]
    smtp_username = smtp_cfg["smtp_username"]
    smtp_password = smtp_cfg["smtp_password"]
    smtp_from = smtp_cfg["smtp_from"] or smtp_username
    smtp_use_tls = smtp_cfg["smtp_use_tls"]

    smtp_ready = bool(
        smtp_host and smtp_username and smtp_password and not isolated_quality
    )
    col_count_label = "8 cột" if include_lms else "7 cột"
    if not smtp_ready or resolved_is_dry_run:
        return {
            "ok": True,
            "delivery_status": (
                "DRY_RUN_PREVIEW" if resolved_is_dry_run and smtp_ready else "SMTP_NOT_CONFIGURED"
            ),
            "execution_mode": resolved_exec_mode,
            "is_dry_run": resolved_is_dry_run,
            "execution_mode_badge": resolved_badge,
            "lms_check_enabled": bool(include_lms),
            "message": (
                f"Đã chuẩn bị báo cáo {len(effective_failed_rows)} buổi học lỗi (bảng {col_count_label} đã tự động copy vào Clipboard — bấm Ctrl+V trong Gmail để dán bảng màu). "
                f"Hệ thống đang mở sẵn khung gửi mail tới {', '.join(recipients)}."
            ),
            "week": int(week),
            "year": int(year),
            "selected_job_id": selected_job_id,
            "total_count": len(all_rows),
            "failed_count": len(effective_failed_rows),
            "total_classes_count": package["total_classes_count"],
            "failed_classes_count": package["failed_classes_count"],
            "nx_failed_count": package["nx_failed_count"],
            "nx_failed_classes_count": package["nx_failed_classes_count"],
            "spck_only_count": package["spck_only_count"],
            "spck_only_classes_count": package["spck_only_classes_count"],
            "recipients": recipients,
            "recipients_sha256": recipients_sha256,
            "content_sha256": content_sha256,
            "accepted_recipients": [],
            "refused_recipients": [],
            "available_managers": list(MANAGER_EMAIL_ALLOWLIST),
            "filename": package["filename"],
            "csv_text": package["csv_text"],
            "subject": package["subject"],
            "text_table": package["text_table"],
            "text_body": package["text_body"],
            "html_table": package["html_table"],
            "html_body": package["html_body"],
            "gmail_compose_url": package["gmail_compose_url"],
            "gmail_body_truncated": bool(package.get("gmail_body_truncated", False)),
            "mailto_url": package["mailto_url"],
        }

    resolved_audit_repo = audit_repo or AuditRepository()
    target_id = f"{int(year):04d}-W{int(week):02d}"
    attempt_nonce = uuid.uuid4().hex[:12]
    action_key = (
        f"report-email-smtp:{int(year):04d}:W{int(week):02d}:"
        f"{int(selected_job_id) if selected_job_id is not None else 0}:"
        f"{recipients_sha256[:12]}:{attempt_nonce}"
    )
    audit_reason = {
        "week": int(week),
        "year": int(year),
        "selected_job_id": int(selected_job_id) if selected_job_id is not None else None,
        "recipients": recipients,
        "recipients_sha256": recipients_sha256,
        "content_sha256": content_sha256,
        "confirm_duplicate": bool(confirm_duplicate),
        "failed_count": len(effective_failed_rows),
        "total_count": len(all_rows),
        "failed_classes_count": package["failed_classes_count"],
        "total_classes_count": package["total_classes_count"],
        "lms_check_enabled": bool(include_lms),
    }
    intended_state = {
        "recipients": recipients,
        "recipients_sha256": recipients_sha256,
        "content_sha256": content_sha256,
    }
    begin_smtp_fn = getattr(resolved_audit_repo, "begin_smtp_send_intent", None)
    if begin_smtp_fn is not None:
        audit_row, duplicate_audit = await begin_smtp_fn(
            action_key=action_key,
            job_id=int(selected_job_id) if selected_job_id is not None else None,
            target_id=target_id,
            recipients_sha256=recipients_sha256,
            content_sha256=content_sha256,
            intended_state=intended_state,
            reason=audit_reason,
            duplicate_window_seconds=SMTP_DUPLICATE_WINDOW_SECONDS,
            confirm_duplicate=bool(confirm_duplicate),
        )
        if duplicate_audit is not None or audit_row is None:
            dup_info = duplicate_audit or {}
            age_s = int(dup_info.get("_age_seconds") or 0)
            raise ReportEmailError(
                f"Email báo cáo tuần W{int(week):02d}/{int(year)} vừa được gửi hoặc đang gửi tới cùng người nhận cách đây {age_s}s. "
                "Truyền confirm_duplicate=true nếu muốn gửi lại.",
                code="DUPLICATE_EMAIL_SEND",
                status_code=409,
                extra={
                    "duplicate_audit_id": dup_info.get("id"),
                    "duplicate_outcome": dup_info.get("outcome"),
                    "recipients_sha256": recipients_sha256,
                    "content_sha256": content_sha256,
                },
            )
    else:
        if not confirm_duplicate:
            recent_audits = await resolved_audit_repo.list_recent_smtp_send_audits(
                target_id, recipients_sha256=recipients_sha256, limit=200
            )
            now_utc = datetime.now(timezone.utc)
            for audit in recent_audits:
                outcome_up = str(audit.get("outcome") or "").strip().upper()
                if outcome_up not in {
                    "VERIFIED",
                    "INTENT_RECORDED",
                    "FAILED_AFTER_WRITE",
                    "UNKNOWN",
                }:
                    continue
                audit_dt = _parse_iso_utc(
                    audit.get("completed_at") or audit.get("created_at")
                )
                if audit_dt is None:
                    continue
                age_seconds = (now_utc - audit_dt).total_seconds()
                if age_seconds > SMTP_DUPLICATE_WINDOW_SECONDS:
                    continue
                raw_reason = audit.get("reason") or audit.get("reason_json")
                try:
                    reason_obj = (
                        json.loads(raw_reason)
                        if isinstance(raw_reason, str)
                        else (raw_reason if isinstance(raw_reason, dict) else {})
                    )
                except Exception:
                    reason_obj = {}
                if not isinstance(reason_obj, dict):
                    reason_obj = {}
                after_obj = audit.get("after_state")
                if not isinstance(after_obj, dict):
                    after_obj = {}
                if outcome_up == "FAILED_AFTER_WRITE" and not (
                    after_obj.get("accepted_recipients")
                    or reason_obj.get("accepted_recipients")
                ):
                    continue
                if str(reason_obj.get("recipients_sha256") or "") == recipients_sha256:
                    raise ReportEmailError(
                        f"Email báo cáo tuần W{int(week):02d}/{int(year)} vừa được gửi hoặc đang gửi tới cùng người nhận cách đây {max(0, int(age_seconds))}s. "
                        "Truyền confirm_duplicate=true nếu muốn gửi lại.",
                        code="DUPLICATE_EMAIL_SEND",
                        status_code=409,
                        extra={
                            "duplicate_audit_id": audit.get("id"),
                            "duplicate_outcome": outcome_up,
                            "recipients_sha256": recipients_sha256,
                            "content_sha256": content_sha256,
                        },
                    )
            if any(bool(a.get("_overflow")) for a in recent_audits) or len(recent_audits) > 200:
                top_audit = recent_audits[0] if recent_audits else {}
                raise ReportEmailError(
                    f"Email báo cáo tuần W{int(week):02d}/{int(year)} vượt ngưỡng kiểm tra lịch sử gửi tới cùng người nhận. "
                    "Truyền confirm_duplicate=true nếu muốn gửi lại.",
                    code="DUPLICATE_EMAIL_SEND",
                    status_code=409,
                    extra={
                        "duplicate_audit_id": top_audit.get("id"),
                        "duplicate_outcome": "OVERFLOW",
                        "recipients_sha256": recipients_sha256,
                        "content_sha256": content_sha256,
                    },
                )
        audit_row, _ = await resolved_audit_repo.record_intent(
            action_key=action_key,
            job_id=int(selected_job_id) if selected_job_id is not None else 0,
            action_type="REPORT_EMAIL_SMTP_SEND",
            target_type="weekly_report_email",
            target_id=target_id,
            mode="production",
            intended_state=intended_state,
            reason=audit_reason,
            evidence_sha256=content_sha256,
        )
    audit_id = int(audit_row["id"])

    msg = EmailMessage()
    msg["Subject"] = _clean_single_line(package["subject"], "[MindX BCNB] Báo cáo lớp lỗi")
    msg["From"] = smtp_from or smtp_username
    msg["To"] = ", ".join(recipients)
    msg.set_content(package["text_body"])
    msg.add_alternative(package["html_body"], subtype="html")
    msg.add_attachment(
        package["csv_text"].encode("utf-8"),
        maintype="text",
        subtype="csv",
        filename=package["filename"],
        params={"charset": "utf-8"},
    )

    try:
        refused_map = await asyncio.to_thread(
            _deliver_smtp_message,
            host=smtp_host,
            port=smtp_port,
            username=smtp_username,
            password=smtp_password,
            use_tls=smtp_use_tls,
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
                **audit_reason,
                "error_code": "SMTP_SEND_FAILED",
                "error_type": type(exc).__name__,
                "delivery_outcome": failure_outcome,
            },
            error_message=f"SMTP_SEND_FAILED: {type(exc).__name__}",
            evidence_sha256=content_sha256,
        )
        raise ReportEmailError(
            "Không thể gửi email tự động qua SMTP. Hãy kiểm tra cấu hình SMTP_HOST/SMTP_PORT/SMTP_USERNAME/SMTP_PASSWORD trong .env.",
            code="SMTP_SEND_FAILED",
            status_code=502,
            extra={
                "filename": package["filename"],
                "csv_text": package["csv_text"],
                "failed_count": len(effective_failed_rows),
                "accepted_recipients": [],
                "refused_recipients": list(recipients),
                "audit_id": audit_id,
                "audit_outcome": failure_outcome,
            },
        ) from exc

    refused_lower = {
        str(addr).strip().lower()
        for addr in (refused_map.keys() if isinstance(refused_map, dict) else ())
        if str(addr).strip()
    }
    accepted_recipients = [
        email for email in recipients if email.lower() not in refused_lower
    ]
    refused_recipients = [
        email for email in recipients if email.lower() in refused_lower
    ]
    for raw_refused in sorted(refused_lower):
        if raw_refused not in refused_recipients:
            refused_recipients.append(raw_refused)
    if refused_recipients:
        await resolved_audit_repo.complete_action(
            audit_id,
            outcome="FAILED_AFTER_WRITE" if accepted_recipients else "FAILED_BEFORE_WRITE",
            after_state={
                **audit_reason,
                "error_code": "SMTP_RECIPIENT_REFUSED",
                "accepted_recipients": accepted_recipients,
                "refused_recipients": refused_recipients,
            },
            error_message="SMTP_RECIPIENT_REFUSED",
            evidence_sha256=content_sha256,
        )
        accepted_text = ", ".join(accepted_recipients) if accepted_recipients else "không có"
        raise ReportEmailError(
            "Một số địa chỉ quản lý bị máy chủ SMTP từ chối: "
            f"{', '.join(refused_recipients)} (đã chấp nhận: {accepted_text}).",
            code="SMTP_RECIPIENT_REFUSED",
            status_code=502,
            extra={
                "filename": package["filename"],
                "csv_text": package["csv_text"],
                "failed_count": len(effective_failed_rows),
                "accepted_recipients": accepted_recipients,
                "refused_recipients": refused_recipients,
                "audit_id": audit_id,
            },
        )

    await resolved_audit_repo.complete_action(
        audit_id,
        outcome="VERIFIED",
        after_state={
            **audit_reason,
            "accepted_recipients": accepted_recipients,
        },
        evidence_sha256=content_sha256,
    )

    return {
        "ok": True,
        "delivery_status": "SENT",
        "execution_mode": resolved_exec_mode,
        "is_dry_run": resolved_is_dry_run,
        "execution_mode_badge": resolved_badge,
        "lms_check_enabled": bool(include_lms),
        "message": (
            f"Đã gửi email báo cáo {len(effective_failed_rows)} buổi học lỗi tự động thành công tới {', '.join(accepted_recipients)}."
        ),
        "week": int(week),
        "year": int(year),
        "selected_job_id": selected_job_id,
        "total_count": len(all_rows),
        "failed_count": len(effective_failed_rows),
        "total_classes_count": package["total_classes_count"],
        "failed_classes_count": package["failed_classes_count"],
        "nx_failed_count": package["nx_failed_count"],
        "nx_failed_classes_count": package["nx_failed_classes_count"],
        "spck_only_count": package["spck_only_count"],
        "spck_only_classes_count": package["spck_only_classes_count"],
        "recipients": recipients,
        "recipients_sha256": recipients_sha256,
        "content_sha256": content_sha256,
        "audit_id": audit_id,
        "accepted_recipients": accepted_recipients,
        "refused_recipients": [],
        "available_managers": list(MANAGER_EMAIL_ALLOWLIST),
        "filename": package["filename"],
        "csv_text": package["csv_text"],
        "subject": package["subject"],
        "text_table": package["text_table"],
        "text_body": package["text_body"],
        "html_table": package["html_table"],
        "html_body": package["html_body"],
        "gmail_compose_url": package["gmail_compose_url"],
        "mailto_url": package["mailto_url"],
    }
