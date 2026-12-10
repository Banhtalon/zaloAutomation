"""Single source of truth for report status, row categories, issue severity, and shared validators."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timedelta
import re
from typing import Any, TypeGuard
import unicodedata

from core.time_utils import now_business, now_utc, parse_timestamp, utc_iso
from services.zalo_evidence import (
    AI_SUGGESTED_REPORT_STATUS,
    INSUFFICIENT_STATUS,
    LESSON_14_STATUS,
    NOT_FOUND_STATUS,
    SUBMITTED_LATE_STATUS,
    SUBMITTED_STATUS,
)

INSUFFICIENT_EVIDENCE_STATUS = INSUFFICIENT_STATUS
LESSON_14_EXEMPT_STATUS = LESSON_14_STATUS
MANUAL_APPROVED_STATUS = "✅ Đã duyệt tay & Tích BCNB"
LMS_CHECK_DISABLED_STATUS = "⏸ Tạm tắt (Teaching theo dõi)"

# Evidence state constants
SUBMITTED_VERIFIED = "SUBMITTED_VERIFIED"
SUBMITTED_LATE_VERIFIED = "SUBMITTED_LATE_VERIFIED"
SUBMITTED_ON_TIME_VERIFIED = "SUBMITTED_ON_TIME_VERIFIED"
NOT_FOUND_VERIFIED = "NOT_FOUND_VERIFIED"
INSUFFICIENT_EVIDENCE = "INSUFFICIENT_EVIDENCE"
LESSON_14_EXEMPTION = "LESSON_14_EXEMPTION"
MANUAL_APPROVED_VERIFIED = "MANUAL_APPROVED_VERIFIED"
BLOCKED_BATCH_HALT = "BLOCKED_BATCH_HALT"

# Evidence & lifecycle terminal sets
SUBMITTED_EVIDENCE_STATES = frozenset(
    {
        SUBMITTED_VERIFIED,
        SUBMITTED_LATE_VERIFIED,
        SUBMITTED_ON_TIME_VERIFIED,
    }
)
ALREADY_SUBMITTED_EVIDENCE_STATES = frozenset(
    {
        SUBMITTED_VERIFIED,
        SUBMITTED_LATE_VERIFIED,
        SUBMITTED_ON_TIME_VERIFIED,
        LESSON_14_EXEMPTION,
        MANUAL_APPROVED_VERIFIED,
    }
)
VERIFIED_EVIDENCE_STATES = frozenset(
    {
        SUBMITTED_VERIFIED,
        SUBMITTED_LATE_VERIFIED,
        SUBMITTED_ON_TIME_VERIFIED,
        NOT_FOUND_VERIFIED,
        LESSON_14_EXEMPTION,
        MANUAL_APPROVED_VERIFIED,
    }
)
TERMINAL_SCAN_STATUSES = frozenset({"SCANNED", "FAILED", "CANCELLED"})
TERMINAL_WRITE_STATUSES = frozenset(
    {
        "UPDATED",
        "SKIPPED",
        "DRY_RUN",
        "FAILED_BEFORE_WRITE",
        "OUTCOME_UNKNOWN",
        "BLOCKED_BATCH_HALT",
    }
)
TERMINAL_JOB_STATUSES = frozenset(
    {
        "COMPLETED",
        "COMPLETED_WITH_ERRORS",
        "FAILED",
        "CANCELLED",
    }
)
FINISHED_SCAN_JOB_STATUSES = frozenset(
    {
        "COMPLETED",
        "COMPLETED_WITH_ERRORS",
    }
)

# Date window constants
REPORT_DATE_LOOKBACK_DAYS = 10
EVIDENCE_WINDOW_DAYS = 10
BCNB_TICK_MAX_DELAY_DAYS = 6

# Row category taxonomy
CATEGORY_DONE = "DONE"
CATEGORY_LATE = "LATE"
CATEGORY_MISSING = "MISSING"
CATEGORY_REVIEW = "REVIEW"
CATEGORY_EXEMPT = "EXEMPT"
CATEGORY_NOT_SCANNED = "NOT_SCANNED"
ALL_ROW_CATEGORIES = frozenset(
    {
        CATEGORY_DONE,
        CATEGORY_LATE,
        CATEGORY_MISSING,
        CATEGORY_REVIEW,
        CATEGORY_EXEMPT,
        CATEGORY_NOT_SCANNED,
    }
)

# Structured issue severity and codes
SEVERITY_FAIL = "FAIL"
SEVERITY_NOTE = "NOTE"

ISSUE_CODE_LMS_MANUAL_CHECK = "LMS_MANUAL_CHECK"
ISSUE_CODE_LMS_SPCK_MISSING = "LMS_SPCK_MISSING"
ISSUE_CODE_LMS_SPCK_COMMENT_MISSING = "LMS_SPCK_COMMENT_MISSING"
ISSUE_CODE_LMS_SPCK_NOTE = "LMS_SPCK_NOTE"
ISSUE_CODE_LMS_SUMMARY_NOTE = "LMS_SUMMARY_NOTE"
ISSUE_CODE_LMS_COMMENT_NOTE = "LMS_COMMENT_NOTE"
ISSUE_CODE_LMS_ATTENDANCE_CONFLICT_NOTE = "LMS_ATTENDANCE_CONFLICT_NOTE"
ISSUE_CODE_ZALO_MISSING_OR_WRONG_DATE_SAME_DAY = (
    "ZALO_MISSING_OR_WRONG_DATE_SAME_DAY"
)
ISSUE_CODE_ZALO_REPORT_NO_DATE = "ZALO_REPORT_NO_DATE"
ISSUE_CODE_ZALO_REPORT_WRONG_DATE = "ZALO_REPORT_WRONG_DATE"
ISSUE_CODE_LMS_QUALITY_FAIL = "LMS_QUALITY_FAIL"
ISSUE_CODE_ZALO_CONTENT_FAIL = "ZALO_CONTENT_FAIL"
ISSUE_CODE_LEGACY_UNCLASSIFIED_FAIL = "LEGACY_UNCLASSIFIED_FAIL"

NOTE_ISSUE_CODES = frozenset(
    {
        ISSUE_CODE_LMS_MANUAL_CHECK,
        ISSUE_CODE_LMS_SPCK_NOTE,
        ISSUE_CODE_LMS_SUMMARY_NOTE,
        ISSUE_CODE_LMS_COMMENT_NOTE,
        ISSUE_CODE_LMS_ATTENDANCE_CONFLICT_NOTE,
        ISSUE_CODE_ZALO_MISSING_OR_WRONG_DATE_SAME_DAY,
        ISSUE_CODE_ZALO_REPORT_NO_DATE,
        ISSUE_CODE_ZALO_REPORT_WRONG_DATE,
    }
)

_IDENTITY_TOKEN_PATTERN = re.compile(r"[A-Z0-9]+")
_LESSON_NUMBER_RE = re.compile(
    r"^\s*(?:(?:bu[oổ]i|b[aà]i|session|slot|lesson|b)\s*(?:s[oố]\s*)?)?0*(\d{1,3})\s*$",
    flags=re.IGNORECASE,
)
_PREFIXED_ISSUE_RE = re.compile(
    r"^\s*\[(?P<sev>NOTE|FAIL)\s*:\s*(?P<code>[A-Z0-9_]+)\]\s*(?P<text>.*)$",
    flags=re.IGNORECASE,
)
_LEGACY_D4_MANUAL_CHECK_RE = re.compile(
    r"^\[(?:LMS|SPCK)\]\s*(?:Kiểm\s+tra\s+tay(?:\s+trên\s+LMS)?|.*cần\s+kiểm\s+tra\s+thủ\s+công)\.?$",
    flags=re.IGNORECASE,
)
_LMS_SPCK_MISSING_RE = re.compile(
    r"^(?:\[LMS\]\s*Chưa\s+nộp\s+SPCK|\[SPCK\]\s*Chưa\s+nộp)\b",
    flags=re.IGNORECASE,
)
_LMS_SPCK_COMMENT_MISSING_RE = re.compile(
    r"^(?:\[LMS\]\s*SPCK\s+chưa\s+có\s+nhận\s+xét|\[SPCK\]\s*Chưa\s+(?:có\s+)?(?:nhận\s+xét|NX))\b",
    flags=re.IGNORECASE,
)
_LMS_SPCK_NOTE_RE = re.compile(
    r"^(?:\[LMS\]\s*(?:Thiếu\s+nộp\s+SPCK\b|Tiêu\s+đề\s+SPCK\b|SPCK\b|(?:Nhận|Nhan)\s+x[eé]t\s+SPCK\b)|\[SPCK\]\s*Bổ\s+sung\b)",
    flags=re.IGNORECASE,
)
_LMS_SUMMARY_NOTE_RE = re.compile(
    r"^\[LMS\]\s*(?:Chưa\s+ghi\s+nội\s+dung\s+bài\s+học\b|Điền\s+tóm\s+tắt\s+bài(?:\s*\.?$)|Chưa\s+có\s+nội\s+dung\s+bài(?:\s*\.?$)|Thiếu\s+xếp\s+hạng(?:\s*,\s*chưa\s+đủ\s+họ\s+tên)?(?:\s*\.?$))",
    flags=re.IGNORECASE,
)
_LMS_MISSING_ATTENDANCE_RE = re.compile(
    r"^\[LMS\]\s*Chưa\s+điểm\s+danh\b",
    flags=re.IGNORECASE,
)
_LMS_ATTENDANCE_CONFLICT_NOTE_RE = re.compile(
    r"^\[LMS\]\s*(?:Lỗi\s+điểm\s+danh\b|(?:(?:Điền\s+tóm\s+tắt\s+bài|Chưa\s+có\s+nội\s+dung\s+bài)\s*,\s*)?Kiểm\s+tra\s+điểm\s+danh-NX\b)",
    flags=re.IGNORECASE,
)
_LMS_COMMENT_NOTE_RE = re.compile(
    r"^\[LMS\]\s*(?:"
    r"Nhận\s+xét\s+(?:sơ\s+sài|học\s+viên\s+trùng\s+lặp|Checkpoint\s+thiếu|Checkpoint\s+chưa\s+đủ|buổi\s+học\s+cần\s+xem\s+lại|cần\s+xem\s+lại)\b"
    r"|(?:(?:Điền\s+tóm\s+tắt\s+bài|Chưa\s+có\s+nội\s+dung\s+bài|Kiểm\s+tra\s+điểm\s+danh-NX)\s*,\s*)*(?:Viết\s+kỹ\s+NX|Đủ\s+khung\s+Checkpoint)\b"
    r")",
    flags=re.IGNORECASE,
)
_D2_NO_DATE_RE = re.compile(
    r"^\[Zalo\]\s*(?:Báo\s+cáo\s+không\s+ghi\s+ngày/buổi|Thiếu\s+ngày/buổi)\.?$",
    flags=re.IGNORECASE,
)
_D2_WRONG_DATE_SAME_DAY_RE = re.compile(
    r"^\[Zalo\]\s*(?:Báo\s+cáo\s+ghi\s+sai\s+ngày|Sai\s+ngày)\s*\(\s*\d{1,2}/\d{1,2}(?:/\d{2,4})?\s*\)\.?$",
    flags=re.IGNORECASE,
)
_LEGACY_IGNORED_DUP_RE = re.compile(
    r"^\[LMS\]\s*(?:Nhận|Nhan)\s+x[eé]t\s+HS\s+copy-paste\s+tr[uù]ng\s+l[aặ]p\b",
    flags=re.IGNORECASE,
)
_DRY_RUN_BADGE_PREFIX_RE = re.compile(
    r"^\s*\[(?:DRY-RUN|DRY_RUN)\]\s*",
    flags=re.IGNORECASE,
)
_KNOWN_BOT_TAG_RE = re.compile(
    r"\[(?:Zalo|LMS|SPCK|NOTE\s*:|FAIL\s*:|Auto\s+QC\s*:)",
    flags=re.IGNORECASE,
)
_TEACHING_AI_START_RE = re.compile(
    r"(?:"
    r"\[\s*Nh[ậa]n\s+x[eé]t\s+[ĐD][áa]nh\s+gi[áa]\s+chung\s*\]\s*:?"
    r"|(?:^|(?<=[\s.;|]))(?:[•●▪◦\-*–—]\s*)?"
    r"(?:Ch[íi]nh\s+t[ảa]\s+Summary|L[ỗo]i\s+ch[íi]nh\s+t[ảa])\s*:"
    r"|(?:^|(?<=[\s.;|]))[•●▪◦\-*–—]\s*"
    r"(?:Ch[ưu]a\s+c[oó]\s+nh[ậa]n\s+x[eé]t"
    r"|Thi[ếe]u\s+[ĐD]i[ểe]m"
    r"|Thi[ếe]u\s+L[ờo]i\s+khuy[êe]n"
    r"|[ĐD][áa]nh\s+gi[áa]\s+chung)\b"
    r")",
    flags=re.IGNORECASE,
)
_TEACHING_AI_BLOCK_CONTINUATION_RE = re.compile(
    r"^\s*(?:[•●▪◦\-*–—]"
    r"|Ch[ưu]a\s+c[oó]\s+nh[ậa]n\s+x[eé]t\b"
    r"|Thi[ếe]u\s+[ĐD]i[ểe]m\b"
    r"|Thi[ếe]u\s+L[ờo]i\s+khuy[êe]n\b"
    r"|[ĐD][áa]nh\s+gi[áa]\s+chung\b"
    r"|(?:Ch[íi]nh\s+t[ảa]\s+Summary|L[ỗo]i\s+ch[íi]nh\s+t[ảa])\s*:)",
    flags=re.IGNORECASE,
)


def _strip_teaching_ai_qc_line(
    line: str,
    *,
    in_ai_block: bool,
) -> tuple[str, bool, bool, bool]:
    """Strip Teaching AI QC segments from a single line in linear O(N) time."""
    pos = 0
    n = len(line)
    kept_parts: list[str] = []
    stripped_any = False
    next_in_block = False
    trailing_pipe_before_strip = False
    leading_pipe_before_tag = False

    if in_ai_block:
        if _KNOWN_BOT_TAG_RE.match(line):
            in_ai_block = False
        elif _TEACHING_AI_BLOCK_CONTINUATION_RE.match(line):
            m_tag = _KNOWN_BOT_TAG_RE.search(line)
            if not m_tag:
                return "", True, False, False
            prefix_before_tag = line[: m_tag.start()].rstrip()
            if prefix_before_tag.endswith("|"):
                leading_pipe_before_tag = True
            pos = m_tag.start()
            stripped_any = True
            in_ai_block = False
        else:
            in_ai_block = False

    while pos < n:
        m_ai = _TEACHING_AI_START_RE.search(line, pos)
        if not m_ai:
            tail = line[pos:].strip()
            if tail:
                kept_parts.append(tail)
            break

        stripped_any = True
        before_raw = line[pos : m_ai.start()]
        before_stripped = before_raw.rstrip()
        had_pipe_before = before_stripped.endswith("|")
        before_clean = before_stripped.rstrip(" ;|").strip()
        if before_clean:
            kept_parts.append(before_clean)

        m_tag = _KNOWN_BOT_TAG_RE.search(line, m_ai.end())
        if not m_tag:
            next_in_block = True
            if before_clean and had_pipe_before:
                trailing_pipe_before_strip = True
            break

        between_stripped = line[m_ai.end() : m_tag.start()].rstrip()
        had_pipe_after = between_stripped.endswith("|")
        if kept_parts and (had_pipe_before or had_pipe_after):
            kept_parts.append("|")
        elif not kept_parts and had_pipe_after:
            leading_pipe_before_tag = True
        pos = m_tag.start()

    if not kept_parts:
        return "", next_in_block, trailing_pipe_before_strip, leading_pipe_before_tag
    if not stripped_any:
        return line, False, False, False

    out = kept_parts[0]
    for part in kept_parts[1:]:
        if part == "|":
            if not out.endswith(" |"):
                out = f"{out} |"
        elif out.endswith(" |"):
            out = f"{out} {part}"
        else:
            out = f"{out} {part}"
    out = re.sub(r"\s{2,}", " ", out).strip(" ;|")
    return out, next_in_block, trailing_pipe_before_strip, leading_pipe_before_tag


def strip_teaching_ai_qc_notes(raw_note: Any) -> str:
    """Strip Teaching server-side AI QC blocks (containing student PII) for read-only display/classification.

    NEVER use this helper when writing back to Teaching BCNB; ``merge_checker_issue_note`` must
    preserve existing Teaching notes byte-for-byte.
    """
    if raw_note is None:
        return ""
    text = unicodedata.normalize("NFC", str(raw_note))
    if not text.strip():
        return ""

    kept_lines: list[tuple[str, bool]] = []
    in_ai_block = False
    pending_pipe = False
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            in_ai_block = False
            continue
        cleaned_line, in_ai_block, trailing_pipe, leading_pipe = (
            _strip_teaching_ai_qc_line(line, in_ai_block=in_ai_block)
        )
        if cleaned_line:
            use_pipe = bool(kept_lines) and (pending_pipe or leading_pipe)
            kept_lines.append((cleaned_line, use_pipe))
            pending_pipe = trailing_pipe
        elif trailing_pipe:
            pending_pipe = True

    if not kept_lines:
        return ""
    result = kept_lines[0][0]
    for line_text, use_pipe in kept_lines[1:]:
        result = f"{result} | {line_text}" if use_pipe else f"{result}\n{line_text}"
    return result


def identity_tokens(value: str | None) -> tuple[str, ...]:
    """Split an identifier into uppercase alphanumeric tokens."""
    if not value:
        return ()
    normalized = unicodedata.normalize("NFKC", str(value)).upper()
    return tuple(
        token for token in _IDENTITY_TOKEN_PATTERN.findall(normalized) if token
    )


def normalize_class_code(value: Any) -> str:
    """Return the canonical hyphen-joined uppercase class code."""
    if value is None:
        return ""
    tokens = identity_tokens(str(value))
    return "-".join(tokens)


def normalize_lesson_number(value: Any) -> int | None:
    """Parse a lesson number from int or text ('14', '014', 'Buổi 14') without matching dates."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value > 0 else None
    text = " ".join(str(value).split()).strip()
    if not text:
        return None
    match = _LESSON_NUMBER_RE.match(text)
    if not match:
        return None
    try:
        parsed = int(match.group(1))
    except (TypeError, ValueError):
        return None
    return parsed if parsed > 0 else None


def is_lesson_14(
    value: Any,
    st: Mapping[str, Any] | None = None,
) -> bool:
    """Return True when a scalar lesson value or row/result dict represents Lesson 14."""
    if isinstance(value, Mapping):
        raw_st = value.get("scan_target")
        st_map: Mapping[str, Any] = (
            st
            if isinstance(st, Mapping)
            else (raw_st if isinstance(raw_st, Mapping) else {})
        )
        raw_ev = value.get("evidence")
        ev_map: Mapping[str, Any] = raw_ev if isinstance(raw_ev, Mapping) else {}
        raw_ctx = ev_map.get("date_context")
        ctx_map: Mapping[str, Any] = raw_ctx if isinstance(raw_ctx, Mapping) else {}
        for candidate in (
            st_map.get("lesson"),
            ctx_map.get("target_lesson"),
            value.get("lesson"),
            value.get("buoi_so"),
        ):
            if candidate is not None and str(candidate).strip() not in {"", "—"}:
                return normalize_lesson_number(candidate) == 14
        ev_state = str(value.get("evidence_state") or "").strip().upper()
        if ev_state == LESSON_14_EXEMPTION:
            return True
        status_text = str(
            value.get("zalo_status") or value.get("status") or ""
        ).strip()
        if "Miễn" in status_text and "14" in status_text:
            return True
        return False
    return normalize_lesson_number(value) == 14


def _strip_issue_prefix(raw_text: str) -> tuple[str, str, str]:
    """Return ``(prefix_code, prefix_severity, clean_text)`` from a ``[NOTE:CODE]`` or ``[FAIL:CODE]`` string."""
    cleaned = " ".join(str(raw_text or "").split()).strip()
    match = _PREFIXED_ISSUE_RE.match(cleaned)
    if not match:
        return "", "", cleaned
    return (
        match.group("code").strip().upper(),
        match.group("sev").strip().upper(),
        " ".join(match.group("text").split()).strip(),
    )


class StructuredIssueStr(str):
    """A ``str`` subclass that behaves identically to plain text while retaining ``code`` and ``severity``."""

    code: str
    severity: str

    def __new__(
        cls,
        text: str,
        *,
        code: str = "",
        severity: str = "",
    ) -> StructuredIssueStr:
        _, _, clean_text = _strip_issue_prefix(text)
        obj = super().__new__(cls, clean_text)
        adapted = _adapt_legacy_issue(
            {"code": code, "severity": severity, "text": clean_text}
            if code
            else text
        )
        obj.code = adapted["code"]
        obj.severity = adapted["severity"]
        return obj

    def to_dict(self) -> dict[str, str]:
        return {
            "code": self.code,
            "severity": self.severity,
            "text": str(self),
        }


def make_structured_issue(
    code: str,
    text: str,
    *,
    severity: str | None = None,
) -> dict[str, str]:
    """Create a JSON-serializable structured issue dict `{code, severity, text}`."""
    pref_code, pref_sev, stripped_text = _strip_issue_prefix(str(text or ""))
    clean_code = (
        str(code or "").strip().upper()
        or pref_code
        or ISSUE_CODE_LEGACY_UNCLASSIFIED_FAIL
    )
    explicit_sev = str(severity or pref_sev or "").strip().upper()
    if explicit_sev in {SEVERITY_NOTE, SEVERITY_FAIL}:
        resolved_severity = explicit_sev
    else:
        resolved_severity = (
            SEVERITY_NOTE if clean_code in NOTE_ISSUE_CODES else SEVERITY_FAIL
        )
    return {
        "code": clean_code,
        "severity": resolved_severity,
        "text": stripped_text,
    }


def _adapt_legacy_issue(issue: Any) -> dict[str, str]:
    """Single legacy compatibility adapter for structured dicts, ``[NOTE:CODE]`` strings, and uncoded issues."""
    if isinstance(issue, StructuredIssueStr) and issue.code:
        attr_code = str(issue.code).strip().upper()
        attr_sev = str(getattr(issue, "severity", "") or "").strip().upper()
        _, _, attr_text = _strip_issue_prefix(str(issue))
        return {
            "code": attr_code,
            "severity": (
                attr_sev
                if attr_sev in {SEVERITY_NOTE, SEVERITY_FAIL}
                else (
                    SEVERITY_NOTE
                    if attr_code in NOTE_ISSUE_CODES
                    else SEVERITY_FAIL
                )
            ),
            "text": attr_text,
        }

    if isinstance(issue, Mapping):
        raw_text_in = " ".join(
            str(issue.get("text") or issue.get("message") or "").split()
        ).strip()
        pref_code, pref_sev, stripped_text = _strip_issue_prefix(raw_text_in)
        raw_code = str(issue.get("code") or "").strip().upper() or pref_code
        raw_sev = str(issue.get("severity") or "").strip().upper() or pref_sev
        if raw_code:
            resolved_sev = (
                raw_sev
                if raw_sev in {SEVERITY_NOTE, SEVERITY_FAIL}
                else (
                    SEVERITY_NOTE
                    if raw_code in NOTE_ISSUE_CODES
                    else SEVERITY_FAIL
                )
            )
            return {
                "code": raw_code,
                "severity": resolved_sev,
                "text": stripped_text,
            }
        text = stripped_text
    else:
        raw_str = " ".join(str(issue or "").split()).strip()
        pref_code, pref_sev, stripped_text = _strip_issue_prefix(raw_str)
        if pref_code:
            resolved_sev = (
                pref_sev
                if pref_sev in {SEVERITY_NOTE, SEVERITY_FAIL}
                else (
                    SEVERITY_NOTE
                    if pref_code in NOTE_ISSUE_CODES
                    else SEVERITY_FAIL
                )
            )
            return {
                "code": pref_code,
                "severity": resolved_sev,
                "text": stripped_text,
            }
        text = stripped_text

    if not text:
        return {
            "code": "",
            "severity": SEVERITY_NOTE,
            "text": "",
        }
    if _LEGACY_D4_MANUAL_CHECK_RE.match(text):
        return {
            "code": ISSUE_CODE_LMS_MANUAL_CHECK,
            "severity": SEVERITY_NOTE,
            "text": text,
        }
    if _LMS_SPCK_MISSING_RE.match(text):
        return {
            "code": ISSUE_CODE_LMS_SPCK_MISSING,
            "severity": SEVERITY_FAIL,
            "text": text,
        }
    if _LMS_SPCK_COMMENT_MISSING_RE.match(text):
        return {
            "code": ISSUE_CODE_LMS_SPCK_COMMENT_MISSING,
            "severity": SEVERITY_FAIL,
            "text": text,
        }
    if _LMS_SPCK_NOTE_RE.match(text):
        return {
            "code": ISSUE_CODE_LMS_SPCK_NOTE,
            "severity": SEVERITY_NOTE,
            "text": text,
        }
    if _LMS_COMMENT_NOTE_RE.match(text):
        return {
            "code": ISSUE_CODE_LMS_COMMENT_NOTE,
            "severity": SEVERITY_NOTE,
            "text": text,
        }
    if _LMS_ATTENDANCE_CONFLICT_NOTE_RE.match(text):
        return {
            "code": ISSUE_CODE_LMS_ATTENDANCE_CONFLICT_NOTE,
            "severity": SEVERITY_NOTE,
            "text": text,
        }
    if _LMS_SUMMARY_NOTE_RE.match(text):
        return {
            "code": ISSUE_CODE_LMS_SUMMARY_NOTE,
            "severity": SEVERITY_NOTE,
            "text": text,
        }
    if _LMS_MISSING_ATTENDANCE_RE.match(text):
        return {
            "code": ISSUE_CODE_LMS_QUALITY_FAIL,
            "severity": SEVERITY_FAIL,
            "text": text,
        }
    if _D2_NO_DATE_RE.match(text):
        return {
            "code": ISSUE_CODE_ZALO_REPORT_NO_DATE,
            "severity": SEVERITY_NOTE,
            "text": text,
        }
    if _D2_WRONG_DATE_SAME_DAY_RE.match(text):
        return {
            "code": ISSUE_CODE_ZALO_REPORT_WRONG_DATE,
            "severity": SEVERITY_NOTE,
            "text": text,
        }
    return {
        "code": ISSUE_CODE_LEGACY_UNCLASSIFIED_FAIL,
        "severity": SEVERITY_FAIL,
        "text": text,
    }


def coerce_structured_issue(issue: Any) -> dict[str, str]:
    """Normalize either a structured issue dict or a legacy string into `{code, severity, text}`."""
    return _adapt_legacy_issue(issue)


def issue_text(issue: Any) -> str:
    """Return plain display/Teaching text for a structured or legacy issue (never dict repr or prefix)."""
    if issue is None:
        return ""
    if isinstance(issue, Mapping):
        raw_val = str(issue.get("text") or issue.get("message") or "")
        return _strip_issue_prefix(raw_val)[2]
    return _strip_issue_prefix(str(issue))[2]


def issue_code(issue: Any) -> str:
    """Return the canonical issue code for a structured or legacy issue."""
    return _adapt_legacy_issue(issue)["code"]


def issue_severity(issue: Any) -> str:
    """Return `'FAIL'` or `'NOTE'` based on structured issue code (with single legacy adapter)."""
    adapted = _adapt_legacy_issue(issue)
    if not adapted["text"]:
        return SEVERITY_NOTE
    if adapted["severity"] in {SEVERITY_NOTE, SEVERITY_FAIL}:
        return adapted["severity"]
    if adapted["code"] in NOTE_ISSUE_CODES:
        return SEVERITY_NOTE
    return SEVERITY_FAIL


def _strip_dry_run_prefix(status_text: str) -> str:
    return _DRY_RUN_BADGE_PREFIX_RE.sub("", str(status_text or "").strip()).strip()


def categorize_row(row: Any) -> str:
    """Classify a scan result or weekly summary row into one canonical category.

    Returns one of: ``DONE | LATE | MISSING | REVIEW | EXEMPT | NOT_SCANNED``.
    """
    if not isinstance(row, Mapping):
        return CATEGORY_REVIEW

    raw_st = row.get("scan_target")
    st: Mapping[str, Any] = raw_st if isinstance(raw_st, Mapping) else {}

    bcnb_state = str(row.get("bcnb_update_state") or "").strip().upper()
    write_status_val = str(row.get("write_status") or "").strip().upper()
    failed_write_states = {
        "FAILED",
        "FAILED_BEFORE_WRITE",
        "OUTCOME_UNKNOWN",
        "CONFLICT_AFTER_WRITE",
        "BLOCKED_BATCH_HALT",
    }
    scan_status = str(row.get("scan_status") or "").strip().upper()
    error_code = str(row.get("error_code") or "").strip().upper()
    ev_state = str(row.get("evidence_state") or "").strip().upper()
    expected_not_found_no_write = (
        ev_state == NOT_FOUND_VERIFIED
        and bcnb_state in {"", "FAILED_BEFORE_WRITE"}
        and write_status_val in {"", "FAILED_BEFORE_WRITE"}
        and scan_status not in {"FAILED", "CANCELLED"}
        and error_code in {"", "EVIDENCE_NOT_READY", "LESSON_REPORT_ABSENT"}
    )
    if not expected_not_found_no_write and (
        bcnb_state in failed_write_states
        or write_status_val in failed_write_states
        or scan_status in {"FAILED", "CANCELLED"}
        or bool(error_code)
    ):
        return CATEGORY_REVIEW

    if is_lesson_14(row):
        return CATEGORY_EXEMPT

    status_raw = _strip_dry_run_prefix(
        str(row.get("zalo_status") or row.get("status") or "")
    )
    status_lower = status_raw.lower()

    # Check if deadline verification downgraded a submitted result to ⚠️ review
    raw_ev = row.get("evidence")
    ev_map: Mapping[str, Any] = raw_ev if isinstance(raw_ev, Mapping) else {}
    raw_ctx = ev_map.get("date_context")
    ctx_map: Mapping[str, Any] = raw_ctx if isinstance(raw_ctx, Mapping) else {}
    deadline_ver = str(ctx_map.get("deadline_verification") or "").strip().upper()
    if deadline_ver == "UNREADABLE" or status_raw.startswith("⚠️"):
        return CATEGORY_REVIEW

    if ev_state == LESSON_14_EXEMPTION:
        return CATEGORY_EXEMPT
    if ev_state == SUBMITTED_LATE_VERIFIED and deadline_ver != "PENDING":
        return CATEGORY_LATE
    if (
        ev_state
        in {
            SUBMITTED_VERIFIED,
            SUBMITTED_ON_TIME_VERIFIED,
            SUBMITTED_LATE_VERIFIED,
            MANUAL_APPROVED_VERIFIED,
        }
        or bool(row.get("manual_approved"))
    ):
        return CATEGORY_DONE
    if ev_state == NOT_FOUND_VERIFIED:
        return CATEGORY_MISSING
    if ev_state in {INSUFFICIENT_EVIDENCE, BLOCKED_BATCH_HALT, "UNKNOWN"}:
        return CATEGORY_REVIEW

    if status_raw == "Chưa quét Zalo":
        return CATEGORY_NOT_SCANNED
    if "miễn" in status_lower:
        return CATEGORY_EXEMPT
    if status_raw.startswith("🟡") or "nộp trễ" in status_lower:
        return CATEGORY_LATE
    if status_raw.startswith("⏳"):
        return CATEGORY_DONE
    nx_zalo_checked = row.get("nx_zalo_checked")
    if not isinstance(nx_zalo_checked, bool):
        nx_zalo_checked = st.get("nx_zalo_checked")
    if status_raw.startswith("✅") or (
        status_raw in {"", "Chưa xác định"} and nx_zalo_checked is True
    ):
        return CATEGORY_DONE
    if (
        status_raw.startswith("❌")
        or status_lower.startswith("chưa nhận xét")
        or "chưa tìm thấy" in status_lower
    ):
        return CATEGORY_MISSING
    return CATEGORY_REVIEW


def _norm_issue_key(text: str) -> str:
    raw_s = str(text or "").strip()
    is_spck = bool(re.match(r"^\[spck\]\s*", raw_s, flags=re.IGNORECASE))
    stripped = re.sub(r"^\[[^\]]+\]\s*", "", raw_s)
    stripped = stripped.replace(" — ", "; ").strip(" .;").lower()
    norm = " ".join(stripped.split())
    return f"[spck] {norm}" if (is_spck and norm) else norm


def _is_ignored_legacy_duplicate_issue(text: str) -> bool:
    cleaned = " ".join(str(text or "").split()).strip(" ;")
    if not cleaned:
        return True
    if _LEGACY_IGNORED_DUP_RE.match(cleaned):
        return True
    if re.match(r"^\[LMS\]", cleaned, flags=re.IGNORECASE) and (
        "copy-paste trùng lặp" in cleaned.lower()
    ):
        return True
    return False


def _row_issue_severities(row: Mapping[str, Any]) -> tuple[bool, bool]:
    """Return ``(has_fail_issue, has_any_issue)`` for a row or scan result."""
    from services.bcnb_safety import split_checker_issue_note
    from services.lms_quality_service import normalize_auto_issue_text

    raw_st = row.get("scan_target")
    st: Mapping[str, Any] = raw_st if isinstance(raw_st, Mapping) else {}

    note_keys: set[str] = set()
    fail_keys: set[str] = set()

    def _record_structured_or_item(entry: Any) -> None:
        txt = issue_text(entry)
        if not txt or _is_ignored_legacy_duplicate_issue(txt):
            return
        if re.match(r"^\[(?:LMS|Zalo|SPCK)\]\s*", txt, flags=re.IGNORECASE):
            txt = normalize_auto_issue_text(txt)
        key = _norm_issue_key(txt)
        if not key or key in fail_keys:
            return
        sev = issue_severity(entry)
        if sev == SEVERITY_NOTE:
            note_keys.add(key)
        else:
            note_keys.discard(key)
            fail_keys.add(key)

    for source in (row, st):
        for list_key in ("quality_issues", "lms_quality_issues", "zalo_content_issues"):
            items = source.get(list_key)
            if isinstance(items, (list, tuple)):
                for item in items:
                    _record_structured_or_item(item)

    if (
        not row.get("zalo_content_issues")
        and not st.get("zalo_content_issues")
        and isinstance(row.get("evidence"), Mapping)
    ):
        from services.lms_quality_service import evaluate_zalo_content_issues

        lms_summary = str(
            row.get("lms_lesson_summary") or st.get("lms_lesson_summary") or ""
        ).strip()
        for evaluated_issue in evaluate_zalo_content_issues(
            dict(row),
            lms_summary_text=lms_summary,
        ):
            _record_structured_or_item(evaluated_issue)

    def _inspect_text_field(raw_text: Any, *, split_semi: bool) -> None:
        text = " ".join(str(raw_text or "").split()).strip()
        if not text:
            return
        manual_note, auto_segments = split_checker_issue_note(text)
        segments: list[tuple[str, bool]] = []
        if auto_segments or re.search(r"\[Auto\s+QC:\s*", text, flags=re.IGNORECASE):
            if manual_note:
                segments.append((manual_note, False))
            for seg in auto_segments:
                segments.append((seg, True))
        else:
            for pipe_part in text.split("|"):
                p_clean = pipe_part.strip()
                if not p_clean:
                    continue
                if split_semi or re.search(
                    r"(?:^|;)\s*\[(?:LMS|Zalo|SPCK|NOTE:|FAIL:)",
                    p_clean,
                    flags=re.IGNORECASE,
                ):
                    for sub_part in p_clean.split(";"):
                        if sub_part.strip():
                            segments.append((sub_part.strip(), False))
                else:
                    segments.append((p_clean, False))

        for seg, is_auto in segments:
            cleaned = " ".join(str(seg or "").split()).strip(" ;")
            if not cleaned or _is_ignored_legacy_duplicate_issue(cleaned):
                continue
            pref_code, _, stripped_seg = _strip_issue_prefix(cleaned)
            if is_auto or re.match(
                r"^\[(?:LMS|Zalo|SPCK)\]\s*", stripped_seg, flags=re.IGNORECASE
            ):
                stripped_seg = normalize_auto_issue_text(stripped_seg)
            key = _norm_issue_key(stripped_seg)
            if not key or key in fail_keys:
                continue
            if isinstance(seg, StructuredIssueStr) and seg.code:
                resolved_sev = issue_severity(seg)
            elif pref_code:
                resolved_sev = issue_severity(cleaned)
            else:
                resolved_sev = issue_severity(stripped_seg)
            if resolved_sev == SEVERITY_NOTE:
                note_keys.add(key)
            else:
                note_keys.discard(key)
                fail_keys.add(key)

    qc_note = strip_teaching_ai_qc_notes(
        row.get("qc_issue_note") or st.get("qc_issue_note") or ""
    )
    if qc_note:
        _inspect_text_field(qc_note, split_semi=False)

    issue_desc = strip_teaching_ai_qc_notes(row.get("issue_description") or "")
    if issue_desc:
        _inspect_text_field(issue_desc, split_semi=True)

    has_fail = len(fail_keys) > 0
    has_any = has_fail or len(note_keys) > 0
    return has_fail, has_any


def has_spck_missing_fail(row: Any) -> bool:
    """Return True when a row has a 0/N missing SPCK submission fault (``LMS_SPCK_MISSING``)."""
    if not isinstance(row, Mapping):
        return False
    raw_st = row.get("scan_target")
    st: Mapping[str, Any] = raw_st if isinstance(raw_st, Mapping) else {}
    att = row.get("lms_attendance", st.get("lms_attendance"))
    att_st = str(att.get("status") or "").strip().upper() if isinstance(att, Mapping) else ""
    if att_st in {"UNVERIFIED", "EXEMPT", "MISSING_ATTENDANCE"}:
        return False
    spck = row.get("lms_spck", st.get("lms_spck"))
    if isinstance(spck, Mapping) and spck.get("status"):
        spck_st = str(spck.get("status") or "").strip().upper()
        if spck_st == "MISSING":
            return True
        if spck_st in {"NOT_REQUIRED", "EXEMPT", "COMPLETE", "PARTIAL", "MISSING_ATTENDANCE"}:
            return False
    for source in (row, st):
        for list_key in ("lms_quality_issues", "quality_issues"):
            items = source.get(list_key)
            if isinstance(items, (list, tuple)):
                for item in items:
                    if issue_severity(item) == SEVERITY_NOTE:
                        continue
                    if issue_code(item) == ISSUE_CODE_LMS_SPCK_MISSING:
                        return True
                    txt = issue_text(item)
                    if txt and _LMS_SPCK_MISSING_RE.match(txt):
                        return True
    # Teaching/manual display text alone is not submission evidence.
    return False


def has_spck_comment_missing_fail(row: Any) -> bool:
    """Return True when a submitted SPCK row has empty/dot-bypassed product comments (``LMS_SPCK_COMMENT_MISSING``)."""
    if not isinstance(row, Mapping):
        return False
    raw_st = row.get("scan_target")
    st: Mapping[str, Any] = raw_st if isinstance(raw_st, Mapping) else {}
    att = row.get("lms_attendance", st.get("lms_attendance"))
    att_st = str(att.get("status") or "").strip().upper() if isinstance(att, Mapping) else ""
    if att_st in {"UNVERIFIED", "EXEMPT", "MISSING_ATTENDANCE"}:
        return False
    spck = row.get("lms_spck", st.get("lms_spck"))
    if isinstance(spck, Mapping):
        spck_st = str(spck.get("status") or "").strip().upper()
        if spck_st in {
            "NOT_REQUIRED",
            "EXEMPT",
            "MISSING",
            "MISSING_ATTENDANCE",
        }:
            return False
        if spck_st != "UNVERIFIED" and "missing_comment_count" in spck:
            mc = spck.get("missing_comment_count")
            if isinstance(mc, int) and not isinstance(mc, bool):
                return mc > 0
    for source in (row, st):
        for list_key in ("lms_quality_issues", "quality_issues"):
            items = source.get(list_key)
            if isinstance(items, (list, tuple)):
                for item in items:
                    if issue_severity(item) == SEVERITY_NOTE:
                        continue
                    if issue_code(item) == ISSUE_CODE_LMS_SPCK_COMMENT_MISSING:
                        return True
                    txt = issue_text(item)
                    if txt and _LMS_SPCK_COMMENT_MISSING_RE.match(txt):
                        return True
    return False


def is_session_deferred(row: Any) -> bool:
    """Return True when a session row or its scan_target is deferred (future date / before class end time)."""
    if not isinstance(row, Mapping):
        return False
    raw_st = row.get("scan_target")
    st: Mapping[str, Any] = raw_st if isinstance(raw_st, Mapping) else {}
    for src in (row, st):
        if src.get("session_deferred") is True:
            return True
        for reason_key in ("deferred_reason", "eligibility_reason"):
            reason_val = str(src.get(reason_key) or "").strip().upper()
            if reason_val.startswith("DEFERRED_"):
                return True
    return False


def _is_non_negative_int(value: Any) -> TypeGuard[int]:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def resolve_lms_status(row: Mapping[str, Any], fallback: str = "") -> str:
    """Display only counts actually verified by the current LMS inspection."""
    if is_session_deferred(row):
        return "⏳ Chưa tới giờ kiểm tra"
    raw_st = row.get("scan_target")
    st = raw_st if isinstance(raw_st, Mapping) else {}
    comments = row.get("lms_comments", st.get("lms_comments"))
    attendance = row.get("lms_attendance", st.get("lms_attendance"))
    att_status = (
        str(attendance.get("status") or "").strip().upper()
        if isinstance(attendance, Mapping)
        else ""
    )
    comm_status = (
        str(comments.get("status") or "").strip().upper()
        if isinstance(comments, Mapping)
        else ""
    )
    if att_status == "MISSING_ATTENDANCE" or comm_status == "MISSING_ATTENDANCE":
        return "❌ Chưa điểm danh LMS"
    if not isinstance(comments, Mapping):
        return fallback
    status = comments.get("status")
    if status == "EXEMPT":
        if isinstance(attendance, Mapping) and attendance.get("status") == "EXEMPT":
            return "✅ Không áp dụng nhận xét LMS (toàn bộ học viên nghỉ)"
        return "✅ Miễn nhận xét LMS (Buổi 14)" if is_lesson_14(row) else "⏳ Chờ xác minh điểm danh/nhận xét LMS"
    if status == "UNVERIFIED":
        return "⏳ Chờ xác minh điểm danh/nhận xét LMS"
    if status not in {"COMPLETE", "MISSING", "REVIEW"}:
        return fallback
    if not isinstance(attendance, Mapping):
        return "⏳ Chờ xác minh điểm danh/nhận xét LMS"
    submitted = comments.get("submitted_count")
    attended = attendance.get("attended_count")
    absent = attendance.get("absent_count")
    if not (
        _is_non_negative_int(submitted)
        and _is_non_negative_int(attended)
        and _is_non_negative_int(absent)
    ):
        return "⏳ Chờ xác minh điểm danh/nhận xét LMS"
    if status == "MISSING":
        if submitted == 0:
            result = "❌ Chưa nhận xét"
        else:
            missing_n = max(1, attended - submitted)
            result = f"❌ Chưa nhận xét (thiếu {missing_n}/{attended} HS)"
    else:
        result = f"✅ Đã nhận xét {submitted}/{attended} HS đi học"
    if status == "REVIEW":
        result += " · cần xem lại chất lượng"
    if attendance.get("unverified_count"):
        result += " · còn điểm danh chờ xác minh"
    return result


def resolve_spck_status(row: Mapping[str, Any]) -> str:
    """Describe new SPCK inspection evidence without reconstructing old counts."""
    raw_st = row.get("scan_target")
    st = raw_st if isinstance(raw_st, Mapping) else {}
    spck = row.get("lms_spck", st.get("lms_spck"))
    if not isinstance(spck, Mapping) or spck.get("status") == "NOT_REQUIRED":
        return ""
    if spck.get("status") == "EXEMPT":
        return "SPCK không áp dụng (toàn bộ học viên nghỉ)"
    if spck.get("status") == "MISSING_ATTENDANCE":
        return "SPCK khóa (chưa điểm danh)"
    if spck.get("status") == "UNVERIFIED":
        return "SPCK chờ xác minh"
    if spck.get("status") not in {"COMPLETE", "MISSING", "PARTIAL"}:
        return ""
    submitted, attended, exempt = (spck.get(key) for key in ("submitted_count", "attended_count", "exempt_count"))
    if not all(isinstance(n, int) and not isinstance(n, bool) and n >= 0 for n in (submitted, attended, exempt)):
        return "SPCK chờ xác minh"
    return f"SPCK {submitted}/{attended} HS đi học"


_TEACHER_PHP_NOISE_RE = re.compile(
    r"(?:\b(?:Deprecated|Warning|Notice|Fatal\s+error|Parse\s+error)\s*:.*?"
    r"(?:on\s+line\s+\d+|\.php\b|htmlspecialchars\s*\())"
    r"|(?:<\s*b\s*>\s*(?:Deprecated|Warning|Notice|Fatal\s+error)\s*<\s*/\s*b\s*>)",
    flags=re.IGNORECASE,
)
_TEACHER_LATE_SUFFIX_STRIP_RE = re.compile(
    r"^(.*?)\s*\(\d+\s+lỗi\s+trễ[^)]*\)\s*$",
    flags=re.IGNORECASE,
)


def sanitize_teacher_display(raw_teacher: Any, fallback: str = "Chưa phân công") -> str:
    """Clean single-line teacher text and strip leaked PHP/HTML runtime warnings."""
    if raw_teacher is None:
        return fallback
    cleaned = re.sub(r"[\r\n\t]+", " ", str(raw_teacher)).strip()
    if not cleaned:
        return fallback
    match = _TEACHER_LATE_SUFFIX_STRIP_RE.match(cleaned)
    base_name = match.group(1).strip() if match else cleaned
    if not base_name or _TEACHER_PHP_NOISE_RE.search(cleaned) or _TEACHER_PHP_NOISE_RE.search(base_name):
        return fallback
    return cleaned


_ROBOTICS_TRACK_RE = re.compile(r"(?:^|[-_])ROB(?:[-_]|\d|$)", flags=re.IGNORECASE)
_SPCK_EXEMPT_COURSE_RE = re.compile(
    r"(?:^|-)(?:PTB|CSB)(?:[0-9]+)?(?:-|$)",
    flags=re.IGNORECASE,
)
_CODING_TRACK_TOKEN_RE = re.compile(
    r"(?:^|[-_])(?:C4K|PTB|PTI|PTA|JSB|JSI|JSA|CSB|CSI|CSA|GB|GI|GA|SB|SI|SA|WEB|APP|PY)(?:[0-9]+)?(?=[-_]|$)",
    flags=re.IGNORECASE,
)
_SPCK_APPLICABLE_LESSONS = frozenset({12, 13, 14})


def classify_course_track(
    class_code: Any,
    khoi: Any = "",
    lesson: Any = "",
) -> dict[str, Any]:
    """Classify a class session into CODING / ROBOTICS / OTHER and SPCK applicability."""

    code_norm = normalize_class_code(class_code)
    raw_upper = str(class_code or "").strip().upper()
    khoi_ascii = (
        unicodedata.normalize("NFKD", str(khoi or ""))
        .encode("ascii", "ignore")
        .decode("ascii")
        .lower()
    )
    lesson_num = normalize_lesson_number(lesson)
    is_robotics = bool(
        "rob" in khoi_ascii or _ROBOTICS_TRACK_RE.search(raw_upper)
    )
    is_coding = (not is_robotics) and bool(
        "coding" in khoi_ascii
        or "lap trinh" in khoi_ascii
        or _CODING_TRACK_TOKEN_RE.search(code_norm)
    )
    if is_robotics:
        course_track = "ROBOTICS"
    elif is_coding:
        course_track = "CODING"
    else:
        course_track = "OTHER"

    spck_exempt_course = bool(_SPCK_EXEMPT_COURSE_RE.search(code_norm))
    is_spck_session = lesson_num in _SPCK_APPLICABLE_LESSONS
    requires_spck = bool(is_spck_session and not spck_exempt_course)
    return {
        "course_track": course_track,
        "is_coding": is_coding,
        "is_robotics": is_robotics,
        "spck_exempt_course": spck_exempt_course,
        "lesson_num": lesson_num,
        "is_spck_session": is_spck_session,
        "requires_spck": requires_spck,
    }


def is_lms_ready_for_bcnb_tick(row: Mapping[str, Any]) -> tuple[bool, str]:
    """Return ``(ready, reason)`` for safely ticking BCNB's ``NX LMS`` checkbox."""

    if not isinstance(row, Mapping):
        return False, "INVALID_ROW"
    if is_session_deferred(row):
        return False, "SESSION_DEFERRED"

    raw_st = row.get("scan_target")
    st: Mapping[str, Any] = raw_st if isinstance(raw_st, Mapping) else {}
    if row.get("lms_fetch_unavailable") is True or st.get("lms_fetch_unavailable") is True:
        return False, "LMS_FETCH_UNAVAILABLE"

    class_code = normalize_class_code(row.get("class_code") or st.get("class_code") or "")
    khoi = str(row.get("khoi") or st.get("khoi") or "").strip()
    track_info = classify_course_track(
        class_code,
        khoi=khoi,
        lesson=row.get("lesson") or st.get("lesson") or "",
    )

    for container in (row, st):
        for issue_key in ("lms_quality_issues", "quality_issues"):
            issues = container.get(issue_key)
            if isinstance(issues, list) and any(
                issue_code(item) == ISSUE_CODE_LMS_MANUAL_CHECK for item in issues
            ):
                return False, "LMS_MANUAL_CHECK_REQUIRED"

    comments = row.get("lms_comments", st.get("lms_comments"))
    attendance = row.get("lms_attendance", st.get("lms_attendance"))
    spck = row.get("lms_spck", st.get("lms_spck"))
    if not isinstance(comments, Mapping) or not isinstance(attendance, Mapping):
        return False, "LMS_NOT_EVALUATED"

    att_status = str(attendance.get("status") or "").strip().upper()
    comm_status = str(comments.get("status") or "").strip().upper()
    unverified_att = attendance.get("unverified_count")
    attended_count = attendance.get("attended_count")
    submitted_comm = comments.get("submitted_count")

    if not _is_non_negative_int(unverified_att) or not _is_non_negative_int(attended_count):
        return False, "LMS_ATTENDANCE_UNVERIFIED"

    spck_status = (
        str(spck.get("status") or "").strip().upper()
        if isinstance(spck, Mapping)
        else ""
    )

    if att_status == "EXEMPT" and comm_status == "EXEMPT":
        if unverified_att == 0 and attended_count == 0:
            if has_spck_missing_fail(row) or has_spck_comment_missing_fail(row):
                return False, "LMS_SPCK_INCOMPLETE"
            if is_lesson_14(row) and not (class_code and track_info["spck_exempt_course"]):
                if not isinstance(spck, Mapping) or spck_status != "EXEMPT":
                    return False, "LESSON_14_SPCK_UNVERIFIED"
            elif isinstance(spck, Mapping):
                if spck_status == "UNVERIFIED":
                    return False, "LMS_SPCK_UNVERIFIED"
                if spck_status == "MISSING":
                    return False, "LMS_SPCK_INCOMPLETE"
            return True, "ALL_ABSENT_EXEMPT"
        return False, "LMS_ATTENDANCE_UNVERIFIED"

    if att_status != "VERIFIED" or unverified_att != 0 or attended_count <= 0:
        return False, "LMS_ATTENDANCE_UNVERIFIED"

    if is_lesson_14(row):
        if has_spck_missing_fail(row) or has_spck_comment_missing_fail(row):
            return False, "LESSON_14_SPCK_INCOMPLETE"
        if not isinstance(spck, Mapping):
            return False, "LESSON_14_SPCK_UNVERIFIED"
        spck_submitted = spck.get("submitted_count")
        spck_missing_comm = spck.get("missing_comment_count")
        if class_code and track_info["spck_exempt_course"]:
            if spck_status != "NOT_REQUIRED":
                return False, "LESSON_14_SPCK_UNVERIFIED"
        else:
            if not spck_status or spck_status == "UNVERIFIED":
                return False, "LESSON_14_SPCK_UNVERIFIED"
            if spck_status not in {"COMPLETE", "PARTIAL"}:
                return False, "LESSON_14_SPCK_INCOMPLETE"
            if not _is_non_negative_int(spck_submitted) or spck_submitted <= 0:
                return False, "LESSON_14_SPCK_INCOMPLETE"
            if not _is_non_negative_int(spck_missing_comm) or spck_missing_comm > 0:
                return False, "LESSON_14_SPCK_INCOMPLETE"
        if comm_status == "EXEMPT":
            return True, "LESSON_14_VERIFIED"
        if (
            comm_status in {"COMPLETE", "REVIEW"}
            and _is_non_negative_int(submitted_comm)
            and int(submitted_comm) >= int(attended_count)
        ):
            return True, "LESSON_14_VERIFIED"
        return False, "LMS_COMMENTS_INCOMPLETE"

    if (
        comm_status in {"COMPLETE", "REVIEW"}
        and _is_non_negative_int(submitted_comm)
        and int(submitted_comm) >= int(attended_count)
    ):
        return True, "LMS_COMMENTS_VERIFIED"
    return False, "LMS_COMMENTS_INCOMPLETE"


def is_failed(row: Any, *, include_lms: bool = True) -> bool:
    """Return True when a row has an unresolved Zalo error (or LMS/SPCK error when ``include_lms=True``).

    Per Owner rule updates (DEC-041, DEC-042 & DEC-065):
    - When ``include_lms=False`` (Zalo-only mode / Option A): only missing/unverified Zalo
      report (``MISSING``, ``REVIEW``) counts as a failure; LMS and SPCK states are ignored.
    - When ``include_lms=True`` (full mode): missing/unverified Zalo report (``MISSING``,
      ``REVIEW``), uncompleted LMS comment (``lms_status`` starting with ``❌``/``⚠️`` or
      ``nx_lms_checked is False``), or 0/N SPCK submission in sessions 12, 13, 14
      (``LMS_SPCK_MISSING`` / ``LMS_SPCK_COMMENT_MISSING``) counts as a teacher error.
    - ``LATE`` (🟡 nộp trễ), ``DONE``, ``EXEMPT``, and ``NOT_SCANNED`` are not Zalo errors.
    - Content quality violations and partial SPCK sub-component issues (``LMS_SPCK_NOTE``) are
      reminders (``NOTE``) written to Teaching's ``Mô tả vấn đề (TE/TF/QC)`` column and do NOT mark
      the row as failed.
    """
    if not isinstance(row, Mapping):
        return False
    if is_session_deferred(row):
        return False

    category = categorize_row(row)
    zalo_failed = category in {
        CATEGORY_MISSING,
        CATEGORY_REVIEW,
    }
    if not include_lms:
        return zalo_failed

    raw_st = row.get("scan_target")
    st: Mapping[str, Any] = raw_st if isinstance(raw_st, Mapping) else {}
    lms_status = str(row.get("lms_status") or st.get("lms_status") or "").strip()
    nx_lms = row.get("nx_lms_checked")
    if not isinstance(nx_lms, bool):
        nx_lms = st.get("nx_lms_checked")
    if lms_status in {"", "Chưa quét LMS"} and nx_lms is False:
        lms_status = "❌ Chưa nộp LMS"
    lms_status = resolve_lms_status(row, lms_status)

    lms_failed = lms_status.startswith(("❌", "⚠️"))
    spck_failed = has_spck_missing_fail(row) or has_spck_comment_missing_fail(row)
    return zalo_failed or lms_failed or spck_failed


def is_spck_only_warning_row(row: Any, *, include_lms: bool = True) -> bool:
    """Return True when Zalo and LMS comments are complete and the row only has SPCK missing/uncommented warning."""
    if not include_lms:
        return False
    if not isinstance(row, Mapping) or is_session_deferred(row):
        return False

    category = categorize_row(row)
    if category in {CATEGORY_MISSING, CATEGORY_REVIEW}:
        return False

    raw_st = row.get("scan_target")
    st: Mapping[str, Any] = raw_st if isinstance(raw_st, Mapping) else {}
    lms_status = str(row.get("lms_status") or st.get("lms_status") or "").strip()
    nx_lms = row.get("nx_lms_checked")
    if not isinstance(nx_lms, bool):
        nx_lms = st.get("nx_lms_checked")
    if lms_status in {"", "Chưa quét LMS"} and nx_lms is False:
        lms_status = "❌ Chưa nộp LMS"
    lms_status = resolve_lms_status(row, lms_status)
    if lms_status.startswith(("❌", "⚠️", "⏳")):
        return False

    comments = row.get("lms_comments", st.get("lms_comments"))
    attendance = row.get("lms_attendance", st.get("lms_attendance"))
    comm_status = (
        str(comments.get("status") or "").strip().upper()
        if isinstance(comments, Mapping)
        else ""
    )
    att_status = (
        str(attendance.get("status") or "").strip().upper()
        if isinstance(attendance, Mapping)
        else ""
    )
    if comm_status in {"MISSING", "MISSING_ATTENDANCE", "UNVERIFIED"} or att_status == "MISSING_ATTENDANCE":
        return False

    return bool(has_spck_missing_fail(row) or has_spck_comment_missing_fail(row))


def validate_two_week_plan(
    snapshot: Mapping[str, Any] | None,
    *,
    max_age_minutes: int = 30,
    now: datetime | None = None,
    business_now: datetime | None = None,
) -> dict[str, Any]:
    """Validate a two-week BCNB/Zalo discovery snapshot plan.

    Shared across ``zalo_preflight``, ``/run-scan``, and ``/api/zalo-scan-plan`` so
    all three agree on plan-level validity (missing weeks, invalid/duplicate targets,
    staleness, Lesson 14 exemptions, dropped rows, and deferred targets).
    """
    from repositories.zalo_batch_repository import canonical_target_key
    from services.zalo_discovery_plan import build_dropped_rows_summary
    from services.zalo_target_eligibility import (
        _parse_target_day,
        split_scan_targets_with_deduped,
    )

    empty_dropped = build_dropped_rows_summary()
    if not isinstance(snapshot, Mapping):
        return {
            "valid": False,
            "error_code": "SCAN_PLAN_REQUIRED",
            "message": "Hãy bấm Dò tìm để tạo kế hoạch hai tuần trước khi quét.",
            "remediation": "Bấm Dò tìm trước khi quét.",
            "snapshot_id": None,
            "status": None,
            "observed_at": None,
            "expires_at": None,
            "latest_week": None,
            "required_week": None,
            "selected_weeks": [],
            "scan_targets": [],
            "deferred_targets": [],
            "exempt_targets": [],
            "candidate_targets": [],
            "dropped_rows": empty_dropped,
            "target_keys": [],
            "target_count": 0,
            "deferred_target_count": 0,
            "exempt_target_count": 0,
            "candidate_target_count": 0,
        }

    raw_plan = snapshot.get("plan")
    plan: Mapping[str, Any] = raw_plan if isinstance(raw_plan, Mapping) else {}
    raw_week_plan = plan.get("bcnb_week_plan")
    week_plan: Mapping[str, Any] = (
        raw_week_plan if isinstance(raw_week_plan, Mapping) else {}
    )
    raw_selected_weeks = week_plan.get("selected_weeks")
    selected_weeks = (
        list(raw_selected_weeks) if isinstance(raw_selected_weeks, list) else []
    )
    raw_dropped_obj = plan.get("dropped_rows")
    raw_dropped: Mapping[str, Any] = (
        raw_dropped_obj if isinstance(raw_dropped_obj, Mapping) else {}
    )
    raw_dropped_inner = raw_dropped.get("groups")
    dropped_src: Mapping[str, Any] = (
        raw_dropped_inner
        if isinstance(raw_dropped_inner, Mapping)
        else raw_dropped
    )
    dropped_groups = {
        key: [
            dict(item)
            for item in (
                dropped_src.get(key)
                or (
                    dropped_src.get("deduped_targets")
                    if key == "deduped"
                    else None
                )
                or []
            )
            if isinstance(item, Mapping)
        ]
        for key in (
            "transition_review",
            "missing_zalo",
            "ambiguous_zalo",
            "deduped",
            "invalid_date",
            "skipped_empty",
        )
    }

    raw_candidates = [
        *(plan.get("scan_targets") or []),
        *(plan.get("deferred_targets") or []),
    ]
    raw_exempts = list(plan.get("exempt_targets") or [])

    def _has_invalid_lesson_date_only(item: Any) -> bool:
        if not isinstance(item, Mapping):
            return False
        class_code = normalize_class_code(item.get("class_code"))
        lesson = str(item.get("lesson") or "").strip()
        raw_w = item.get("week")
        raw_y = item.get("year")
        if raw_w is None or raw_y is None or isinstance(raw_w, bool) or isinstance(raw_y, bool):
            return False
        try:
            w = int(str(raw_w))
            y = int(str(raw_y))
        except (TypeError, ValueError):
            return False
        if not class_code or not lesson or not (1 <= w <= 53 and 2000 < y <= 2100):
            return False
        return (
            _parse_target_day(item.get("class_date_iso") or item.get("class_date"))
            is None
        )

    candidate_targets: list[Any] = []
    separated_invalid_date_count = 0
    for item in raw_candidates:
        if _has_invalid_lesson_date_only(item):
            sep = dict(item)
            sep.setdefault("reason", "INVALID_DATE")
            dropped_groups["invalid_date"].append(sep)
            separated_invalid_date_count += 1
        elif isinstance(item, Mapping) and is_lesson_14(item):
            raw_exempts.append(item)
        else:
            candidate_targets.append(item)

    all_exempt_candidates: list[dict[str, Any]] = []
    seen_exempt_keys: set[str] = set()
    invalid_exempt_target = False
    for item in raw_exempts:
        if _has_invalid_lesson_date_only(item):
            sep = dict(item)
            sep.setdefault("reason", "INVALID_DATE")
            dropped_groups["invalid_date"].append(sep)
            separated_invalid_date_count += 1
            continue
        if not isinstance(item, Mapping):
            invalid_exempt_target = True
            break
        entry = dict(item)
        entry.setdefault("group_name", str(entry.get("group_name") or "").strip())
        entry.setdefault("target_kind", "EXEMPTION")
        parsed_day = _parse_target_day(
            entry.get("class_date_iso") or entry.get("class_date")
        )
        if parsed_day is not None and not entry.get("class_date_iso"):
            entry["class_date_iso"] = parsed_day.isoformat()
        try:
            ex_key = canonical_target_key(entry)
        except (AttributeError, TypeError, ValueError):
            invalid_exempt_target = True
            break
        if ex_key in seen_exempt_keys:
            dup = dict(entry)
            dup.setdefault("reason", "DUPLICATE_TARGET")
            dropped_groups["deduped"].append(dup)
            continue
        seen_exempt_keys.add(ex_key)
        all_exempt_candidates.append(entry)

    periods: set[tuple[int, int]] = set()
    for item in selected_weeks:
        if isinstance(item, Mapping):
            try:
                periods.add((int(item["week"]), int(item["year"])))
            except (KeyError, TypeError, ValueError):
                continue

    latest_period: tuple[int, int] | None
    required_period: tuple[int, int] | None
    try:
        latest_period = (
            int(week_plan["latest_week"]["week"]),
            int(week_plan["latest_week"]["year"]),
        )
        required_period = (
            int(week_plan["required_week"]["week"]),
            int(week_plan["required_week"]["year"]),
        )
    except (KeyError, TypeError, ValueError):
        latest_period = required_period = None

    effective_business_now = business_now or now_business()
    has_duplicate_candidate = False
    try:
        candidate_keys = [canonical_target_key(item) for item in candidate_targets]
        has_duplicate_candidate = len(candidate_keys) != len(set(candidate_keys))
    except Exception:
        candidate_keys = None

    try:
        scan_targets, deferred_targets, _ = (
            split_scan_targets_with_deduped(
                candidate_targets,
                latest_week=week_plan.get("latest_week"),
                now=effective_business_now,
            )
        )
    except Exception:
        scan_targets, deferred_targets = [], []

    try:
        exempt_targets, deferred_exempt_targets, _ = (
            split_scan_targets_with_deduped(
                all_exempt_candidates,
                latest_week=week_plan.get("latest_week"),
                now=effective_business_now,
            )
        )
    except Exception:
        exempt_targets, deferred_exempt_targets = list(all_exempt_candidates), []
    deferred_targets = [*deferred_targets, *deferred_exempt_targets]

    dropped_rows = build_dropped_rows_summary(**dropped_groups)
    observed_at_dt = parse_timestamp(snapshot.get("observed_at"))
    ttl_minutes = max(1, int(max_age_minutes))
    expires_at_dt = (
        observed_at_dt + timedelta(minutes=ttl_minutes)
        if observed_at_dt is not None
        else None
    )

    base_info: dict[str, Any] = {
        "snapshot_id": snapshot.get("snapshot_id"),
        "status": snapshot.get("status"),
        "observed_at": snapshot.get("observed_at"),
        "expires_at": utc_iso(expires_at_dt) if expires_at_dt is not None else None,
        "latest_week": week_plan.get("latest_week"),
        "required_week": week_plan.get("required_week"),
        "selected_weeks": selected_weeks,
        "scan_targets": scan_targets,
        "deferred_targets": deferred_targets,
        "exempt_targets": exempt_targets,
        "candidate_targets": candidate_targets,
        "dropped_rows": dropped_rows,
        "target_keys": [],
        "target_count": len(scan_targets),
        "deferred_target_count": len(deferred_targets),
        "exempt_target_count": len(exempt_targets),
        "candidate_target_count": len(candidate_targets),
    }

    if snapshot.get("status") not in {"OBSERVED_ONLY", "PROMOTED"}:
        return {
            **base_info,
            "valid": False,
            "error_code": "SCAN_PLAN_NOT_TRUSTED",
            "message": "Kế hoạch tuần BCNB chưa đủ tin cậy để quét.",
            "remediation": "Bấm Dò tìm lại.",
        }

    if (
        len(selected_weeks) != 2
        or len(periods) != 2
        or latest_period is None
        or required_period is None
        or periods != {latest_period, required_period}
        or latest_period == required_period
    ):
        return {
            **base_info,
            "valid": False,
            "error_code": "SCAN_PLAN_INCOMPLETE",
            "message": "Kế hoạch BCNB chưa có đủ hai tuần và target quét.",
            "remediation": "Bấm Dò tìm lại.",
        }

    if not candidate_targets and not all_exempt_candidates:
        if separated_invalid_date_count > 0:
            return {
                **base_info,
                "valid": False,
                "error_code": "SCAN_PLAN_INVALID_TARGET",
                "message": "Mục tiêu quét thiếu ngày học cụ thể của buổi BCNB.",
                "remediation": "Kiểm tra ngày học trên BCNB rồi Dò tìm lại.",
            }
        return {
            **base_info,
            "valid": False,
            "error_code": "SCAN_PLAN_INCOMPLETE",
            "message": "Kế hoạch BCNB chưa có đủ hai tuần và target quét.",
            "remediation": "Bấm Dò tìm lại.",
        }

    if invalid_exempt_target or candidate_keys is None:
        return {
            **base_info,
            "valid": False,
            "error_code": "SCAN_PLAN_INVALID_TARGET",
            "message": "Kế hoạch có target thiếu mã định danh ổn định.",
            "remediation": "Kiểm tra lớp mơ hồ rồi Dò tìm lại.",
        }

    exempt_keys = [canonical_target_key(item) for item in all_exempt_candidates]
    target_keys = [*candidate_keys, *exempt_keys]
    base_info["target_keys"] = target_keys
    if has_duplicate_candidate or len(target_keys) != len(set(target_keys)):
        return {
            **base_info,
            "valid": False,
            "error_code": "SCAN_PLAN_DUPLICATE_TARGET",
            "message": "Kế hoạch có target trùng.",
            "remediation": "Bấm Dò tìm lại trước khi chạy.",
        }

    effective_now = now or now_utc()
    if (
        observed_at_dt is None
        or (effective_now - observed_at_dt).total_seconds() > ttl_minutes * 60
    ):
        return {
            **base_info,
            "valid": False,
            "error_code": "SCAN_PLAN_STALE",
            "message": "Kế hoạch đã quá hạn hoặc thiếu thời điểm quan sát.",
            "remediation": "Bấm Dò tìm lại ngay trước khi quét.",
        }

    if not scan_targets and not exempt_targets:
        return {
            **base_info,
            "valid": False,
            "error_code": "SCAN_TARGETS_DEFERRED",
            "message": "Chưa có lớp đủ giờ học để quét.",
            "remediation": "Chờ sau giờ kết thúc buổi học rồi Dò tìm lại.",
        }

    return {
        **base_info,
        "valid": True,
        "error_code": None,
        "message": "Kế hoạch hai tuần và target hợp lệ.",
        "remediation": "",
    }


__all__ = [
    "AI_SUGGESTED_REPORT_STATUS",
    "ALL_ROW_CATEGORIES",
    "ALREADY_SUBMITTED_EVIDENCE_STATES",
    "BCNB_TICK_MAX_DELAY_DAYS",
    "BLOCKED_BATCH_HALT",
    "CATEGORY_DONE",
    "CATEGORY_EXEMPT",
    "CATEGORY_LATE",
    "CATEGORY_MISSING",
    "CATEGORY_NOT_SCANNED",
    "CATEGORY_REVIEW",
    "EVIDENCE_WINDOW_DAYS",
    "FINISHED_SCAN_JOB_STATUSES",
    "INSUFFICIENT_EVIDENCE",
    "INSUFFICIENT_EVIDENCE_STATUS",
    "ISSUE_CODE_LEGACY_UNCLASSIFIED_FAIL",
    "ISSUE_CODE_LMS_ATTENDANCE_CONFLICT_NOTE",
    "ISSUE_CODE_LMS_COMMENT_NOTE",
    "ISSUE_CODE_LMS_MANUAL_CHECK",
    "ISSUE_CODE_LMS_QUALITY_FAIL",
    "ISSUE_CODE_LMS_SPCK_COMMENT_MISSING",
    "ISSUE_CODE_LMS_SPCK_MISSING",
    "ISSUE_CODE_LMS_SPCK_NOTE",
    "ISSUE_CODE_LMS_SUMMARY_NOTE",
    "ISSUE_CODE_ZALO_CONTENT_FAIL",
    "ISSUE_CODE_ZALO_REPORT_NO_DATE",
    "ISSUE_CODE_ZALO_REPORT_WRONG_DATE",
    "LESSON_14_EXEMPTION",
    "LESSON_14_EXEMPT_STATUS",
    "LMS_CHECK_DISABLED_STATUS",
    "MANUAL_APPROVED_STATUS",
    "MANUAL_APPROVED_VERIFIED",
    "NOTE_ISSUE_CODES",
    "NOT_FOUND_STATUS",
    "NOT_FOUND_VERIFIED",
    "REPORT_DATE_LOOKBACK_DAYS",
    "SEVERITY_FAIL",
    "SEVERITY_NOTE",
    "SUBMITTED_EVIDENCE_STATES",
    "SUBMITTED_LATE_STATUS",
    "SUBMITTED_LATE_VERIFIED",
    "SUBMITTED_ON_TIME_VERIFIED",
    "SUBMITTED_STATUS",
    "SUBMITTED_VERIFIED",
    "TERMINAL_JOB_STATUSES",
    "TERMINAL_SCAN_STATUSES",
    "TERMINAL_WRITE_STATUSES",
    "VERIFIED_EVIDENCE_STATES",
    "categorize_row",
    "classify_course_track",
    "coerce_structured_issue",
    "has_spck_comment_missing_fail",
    "has_spck_missing_fail",
    "identity_tokens",
    "is_failed",
    "is_lesson_14",
    "is_lms_ready_for_bcnb_tick",
    "is_session_deferred",
    "is_spck_only_warning_row",
    "issue_code",
    "issue_severity",
    "issue_text",
    "make_structured_issue",
    "normalize_class_code",
    "normalize_lesson_number",
    "resolve_lms_status",
    "resolve_spck_status",
    "sanitize_teacher_display",
    "strip_teaching_ai_qc_notes",
    "validate_two_week_plan",
]
