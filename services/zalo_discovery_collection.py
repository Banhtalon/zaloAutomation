import asyncio
import contextlib
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from logger_utils import log_message
from services.bcnb_safety import (
    extract_bcnb_class_code,
    extract_bcnb_extended_row_fields,
    extract_bcnb_lesson_number,
    extract_bcnb_main_instructor,
    format_bcnb_date_display_from_iso,
    resolve_bcnb_date_iso_for_week,
)
from services.report_status import normalize_lesson_number


MAX_CLASS_STATUS_BODY_BYTES = 2_000_000
MAX_GROUPED_TOTAL_BYTES = 4_000_000
GROUPED_CLASS_STATUS_PER_PAGE = 50
MAX_GROUPED_PAGES = 100
MAX_CLASS_STATUS_ROWS = 10_000
MAX_CLASS_CODE_LENGTH = 100
MAX_CLASS_STATUS_LENGTH = 50
MAX_AGGREGATE_CLASS_STATES = 5_000


class BcnbClassStatusError(RuntimeError):
    pass


def is_grouped_class_status_url(status_url: str) -> bool:
    """Return True when status_url targets Teaching 2026-12's get_classes_grouped endpoint."""
    parts = urlsplit(str(status_url or ""))
    query = dict(parse_qsl(parts.query, keep_blank_values=True))
    return str(query.get("get_classes_grouped") or "").strip() == "1"


def build_grouped_class_status_url(
    status_url: str,
    *,
    page: int = 1,
    per_page: int = GROUPED_CLASS_STATUS_PER_PAGE,
) -> str:
    """Build one paginated Teaching 2026-12 get_classes_grouped URL from any hocsinh.php URL."""
    parts = urlsplit(status_url)
    query = [
        ("get_classes_grouped", "1"),
        ("teacher", ""),
        ("teacher_role", "all"),
        ("class_status", "all"),
        ("page", str(max(1, int(page)))),
        ("per_page", str(max(1, min(GROUPED_CLASS_STATUS_PER_PAGE, int(per_page))))),
    ]
    return urlunsplit(parts._replace(query=urlencode(query)))


def complete_class_status_url(status_url: str) -> str:
    """Request one complete DataTables page instead of the server default.

    BCNB 2026-10 paginates ``hocsinh.php?datatable=students`` (15 rows by
    default) and ignores ``length=-1``.  The completeness check below still
    requires ``len(data) == recordsTotal``, so a larger population fails closed.
    """
    parts = urlsplit(status_url)
    query = [
        (key, value)
        for key, value in parse_qsl(parts.query, keep_blank_values=True)
        if key not in {"start", "length"}
    ]
    query += [("start", "0"), ("length", str(MAX_CLASS_STATUS_ROWS))]
    return urlunsplit(parts._replace(query=urlencode(query)))


async def collect_bcnb_class_states(
    page,
    job_id: int,
    *,
    job_repo,
    status_url: str,
) -> list[dict[str, str]]:
    """Return complete aggregate class states without exposing student names."""
    await job_repo.ensure_not_cancelled(job_id)
    use_grouped_direct = is_grouped_class_status_url(status_url)
    grouped_template_url = build_grouped_class_status_url(
        status_url, page=1, per_page=GROUPED_CLASS_STATUS_PER_PAGE
    )
    try:
        raw = await page.evaluate(
            """
            async ({
                url,
                groupedBaseUrl,
                useGroupedDirect,
                maxBodyBytes,
                maxGroupedTotalBytes,
                maxGroupedPages,
                groupedPerPage,
                maxRows,
                maxCodeLength,
                maxStatusLength
            }) => {
                const streamBounded = async (targetUrl, byteLimit) => {
                    const response = await fetch(targetUrl, {credentials: 'same-origin'});
                    if (!response.ok) throw new Error(`HTTP_${response.status}`);
                    if (!response.body || typeof response.body.getReader !== 'function') {
                        throw new Error('CLASS_STATUS_STREAM_UNSUPPORTED');
                    }
                    const reader = response.body.getReader();
                    const contentLength = Number(response.headers.get('content-length'));
                    if (Number.isFinite(contentLength) && contentLength > byteLimit) {
                        try {
                            await reader.cancel('CLASS_STATUS_BODY_TOO_LARGE');
                        } catch (_) {
                            // The size guard remains fail-closed if cancellation itself fails.
                        }
                        throw new Error('CLASS_STATUS_BODY_TOO_LARGE');
                    }
                    const chunks = [];
                    let bodySizeBytes = 0;
                    let streamComplete = false;
                    let streamCancelled = false;
                    try {
                        while (true) {
                            const {done, value} = await reader.read();
                            if (done) {
                                streamComplete = true;
                                break;
                            }
                            if (!value || typeof value.byteLength !== 'number' ||
                                value.byteLength < 0) {
                                throw new Error('CLASS_STATUS_STREAM_INVALID_CHUNK');
                            }
                            bodySizeBytes += value.byteLength;
                            if (bodySizeBytes > maxBodyBytes) {
                                streamCancelled = true;
                                try {
                                    await reader.cancel('CLASS_STATUS_BODY_TOO_LARGE');
                                } catch (_) {
                                    // The size guard remains fail-closed if cancellation itself fails.
                                }
                                throw new Error('CLASS_STATUS_BODY_TOO_LARGE');
                            }
                            if (bodySizeBytes > byteLimit) {
                                streamCancelled = true;
                                try {
                                    await reader.cancel('CLASS_STATUS_BODY_TOO_LARGE');
                                } catch (_) {
                                    // The size guard remains fail-closed if cancellation itself fails.
                                }
                                throw new Error('CLASS_STATUS_BODY_TOO_LARGE');
                            }
                            chunks.push(value);
                        }
                    } catch (error) {
                        if (!streamCancelled) {
                            streamCancelled = true;
                            try {
                                await reader.cancel('CLASS_STATUS_STREAM_ABORTED');
                            } catch (_) {
                                // Preserve the original stream error and fail closed.
                            }
                        }
                        throw error;
                    } finally {
                        if (!streamComplete && !streamCancelled) {
                            try {
                                await reader.cancel('CLASS_STATUS_STREAM_ABORTED');
                            } catch (_) {
                                // No unbounded reader may remain after a failed collection.
                            }
                        }
                    }
                    const bodyBytes = new Uint8Array(bodySizeBytes);
                    let bodyOffset = 0;
                    for (const chunk of chunks) {
                        bodyBytes.set(chunk, bodyOffset);
                        bodyOffset += chunk.byteLength;
                    }
                    const body = new TextDecoder('utf-8', {fatal: true}).decode(bodyBytes);
                    if (bodySizeBytes <= 0 || bodySizeBytes > byteLimit) {
                        throw new Error('CLASS_STATUS_BODY_TOO_LARGE');
                    }
                    const contentType = String(
                        (response.headers && typeof response.headers.get === 'function'
                            ? response.headers.get('content-type')
                            : '') || ''
                    ).toLowerCase();
                    return { body, bodySizeBytes, contentType };
                };

                const buildPageUrl = (pageNum) => {
                    const parsed = new URL(groupedBaseUrl, window.location.href);
                    parsed.searchParams.set('get_classes_grouped', '1');
                    parsed.searchParams.set('teacher', '');
                    parsed.searchParams.set('teacher_role', 'all');
                    parsed.searchParams.set('class_status', 'all');
                    parsed.searchParams.set('page', String(pageNum));
                    parsed.searchParams.set('per_page', String(groupedPerPage));
                    return parsed.toString();
                };

                const parseStrictInt = (value) => {
                    if (typeof value === 'boolean' || value === null || value === undefined) {
                        return NaN;
                    }
                    if (typeof value === 'number') {
                        return Number.isInteger(value) ? value : NaN;
                    }
                    if (typeof value === 'string' && /^\\d+$/.test(value.trim())) {
                        return Number(value.trim());
                    }
                    return NaN;
                };

                const collectGrouped = async () => {
                    const states = new Map();
                    const seenIds = new Set();
                    const codeWithId = new Set();
                    const codeWithoutId = new Set();
                    let totalBodyBytes = 0;
                    let receivedCount = 0;
                    let validRowCount = 0;
                    let expectedTotalClasses = null;
                    let totalPages = 1;
                    for (let pageNum = 1; pageNum <= totalPages; pageNum++) {
                        if (pageNum > maxGroupedPages) {
                            throw new Error('CLASS_STATUS_PAYLOAD_TOO_LARGE');
                        }
                        const remainingBytes = maxGroupedTotalBytes - totalBodyBytes;
                        if (remainingBytes <= 0) {
                            throw new Error('CLASS_STATUS_BODY_TOO_LARGE');
                        }
                        const { body, bodySizeBytes } = await streamBounded(
                            buildPageUrl(pageNum),
                            Math.min(maxBodyBytes, remainingBytes),
                        );
                        totalBodyBytes += bodySizeBytes;
                        const payload = JSON.parse(body);
                        if (
                            !payload ||
                            typeof payload !== 'object' ||
                            Array.isArray(payload) ||
                            payload.success !== true ||
                            !Array.isArray(payload.classes) ||
                            !payload.pagination ||
                            typeof payload.pagination !== 'object' ||
                            Array.isArray(payload.pagination)
                        ) {
                            throw new Error('INVALID_CLASS_STATUS_PAYLOAD');
                        }
                        const pg = parseStrictInt(payload.pagination.page);
                        const tp = parseStrictInt(payload.pagination.total_pages);
                        const tc = parseStrictInt(payload.pagination.total_classes);
                        if (
                            !Number.isInteger(pg) || pg !== pageNum ||
                            !Number.isInteger(tp) || tp < 1 || tp > maxGroupedPages ||
                            !Number.isInteger(tc) || tc <= 0 || tc > maxRows
                        ) {
                            throw new Error('INCOMPLETE_CLASS_STATUS_PAYLOAD');
                        }
                        if (expectedTotalClasses === null) {
                            expectedTotalClasses = tc;
                            totalPages = tp;
                        } else if (expectedTotalClasses !== tc || totalPages !== tp) {
                            throw new Error('INCOMPLETE_CLASS_STATUS_PAYLOAD');
                        }
                        if (payload.classes.length === 0) {
                            throw new Error('INCOMPLETE_CLASS_STATUS_PAYLOAD');
                        }
                        for (const item of payload.classes) {
                            if (
                                !item || typeof item !== 'object' || Array.isArray(item) ||
                                typeof item.class_code !== 'string'
                            ) {
                                throw new Error('INVALID_CLASS_STATUS_ROW');
                            }
                            const hasStatus = Object.prototype.hasOwnProperty.call(item, 'status');
                            const hasClassStatus = Object.prototype.hasOwnProperty.call(item, 'class_status');
                            if (!hasStatus && !hasClassStatus) {
                                throw new Error('INVALID_CLASS_STATUS_ROW');
                            }
                            if (
                                (hasStatus && item.status !== null && typeof item.status !== 'string') ||
                                (hasClassStatus && item.class_status !== null && typeof item.class_status !== 'string')
                            ) {
                                throw new Error('INVALID_CLASS_STATUS_ROW');
                            }
                            const normStatus1 = (typeof item.status === 'string')
                                ? item.status.trim().toUpperCase()
                                : '';
                            const normStatus2 = (typeof item.class_status === 'string')
                                ? item.class_status.trim().toUpperCase()
                                : '';
                            if (normStatus1 && normStatus2 && normStatus1 !== normStatus2) {
                                throw new Error('INVALID_CLASS_STATUS_ROW');
                            }
                            const code = item.class_code.trim().toUpperCase();
                            const status = normStatus1 || normStatus2 || 'UNKNOWN';
                            if (!code || !status || code.length > maxCodeLength ||
                                status.length > maxStatusLength) {
                                throw new Error('INVALID_CLASS_STATUS_ROW');
                            }
                            if (item.id !== null && item.id !== undefined) {
                                let cleanId = '';
                                if (typeof item.id === 'number' && Number.isInteger(item.id)) {
                                    cleanId = String(item.id);
                                } else if (typeof item.id === 'string' && item.id.trim() !== '') {
                                    cleanId = item.id.trim();
                                } else {
                                    throw new Error('INVALID_CLASS_STATUS_ROW');
                                }
                                const idKey = `id:${cleanId}`;
                                if (seenIds.has(idKey) || codeWithoutId.has(code)) {
                                    throw new Error('INCOMPLETE_CLASS_STATUS_PAYLOAD');
                                }
                                seenIds.add(idKey);
                                codeWithId.add(code);
                            } else {
                                if (codeWithId.has(code) || codeWithoutId.has(code)) {
                                    throw new Error('INCOMPLETE_CLASS_STATUS_PAYLOAD');
                                }
                                codeWithoutId.add(code);
                            }
                            if (!states.has(code)) states.set(code, new Set());
                            states.get(code).add(status);
                            receivedCount += 1;
                            validRowCount += 1;
                            if (receivedCount > maxRows) {
                                throw new Error('CLASS_STATUS_PAYLOAD_TOO_LARGE');
                            }
                        }
                    }
                    if (
                        expectedTotalClasses === null ||
                        receivedCount !== expectedTotalClasses
                    ) {
                        throw new Error('INCOMPLETE_CLASS_STATUS_PAYLOAD');
                    }
                    return {
                        mode: 'grouped',
                        body_size_bytes: totalBodyBytes,
                        received_count: receivedCount,
                        valid_row_count: validRowCount,
                        total_count: expectedTotalClasses,
                        rows: [...states.entries()].flatMap(([class_code, values]) =>
                            [...values].sort().map(class_status => ({class_code, class_status}))
                        )
                    };
                };

                if (useGroupedDirect) {
                    return await collectGrouped();
                }

                const { body, bodySizeBytes, contentType } = await streamBounded(
                    url,
                    maxBodyBytes,
                );
                const trimmedBody = body.trim();
                const isHtmlResponse =
                    contentType.includes('text/html') ||
                    /^<(?:!doctype|html)\\b/i.test(trimmedBody);
                if (isHtmlResponse) {
                    return await collectGrouped();
                }
                const payload = JSON.parse(body);
                if (!payload || !Array.isArray(payload.data)) {
                    throw new Error('INVALID_CLASS_STATUS_PAYLOAD');
                }
                if (payload.data.length > maxRows) {
                    throw new Error('CLASS_STATUS_PAYLOAD_TOO_LARGE');
                }
                const states = new Map();
                let validRowCount = 0;
                for (const row of payload.data) {
                    // BCNB 2026-10 returns ``class_status: null`` for some
                    // students.  Keep the row but record it as UNKNOWN so the
                    // class can never be considered Finished-only.
                    if (!row || typeof row !== 'object' || Array.isArray(row) ||
                        typeof row.class_code !== 'string' ||
                        (row.class_status !== null &&
                         typeof row.class_status !== 'string')) {
                        throw new Error('INVALID_CLASS_STATUS_ROW');
                    }
                    const code = row.class_code.trim().toUpperCase();
                    const status = (row.class_status || '').trim().toUpperCase() ||
                        'UNKNOWN';
                    if (!code || !status || code.length > maxCodeLength ||
                        status.length > maxStatusLength) {
                        throw new Error('INVALID_CLASS_STATUS_ROW');
                    }
                    if (!states.has(code)) states.set(code, new Set());
                    states.get(code).add(status);
                    validRowCount += 1;
                }
                const total = Number(payload.recordsTotal);
                const filtered = Number(payload.recordsFiltered);
                if (!Number.isInteger(total) || !Number.isInteger(filtered) ||
                    total < 0 || filtered < 0 || total !== filtered ||
                    payload.data.length !== total) {
                    throw new Error('INCOMPLETE_CLASS_STATUS_PAYLOAD');
                }
                return {
                    mode: 'legacy',
                    body_size_bytes: bodySizeBytes,
                    received_count: payload.data.length,
                    valid_row_count: validRowCount,
                    total_count: total,
                    rows: [...states.entries()].flatMap(([class_code, values]) =>
                        [...values].sort().map(class_status => ({class_code, class_status}))
                    )
                };
            }
            """,
            {
                "url": complete_class_status_url(status_url),
                "groupedBaseUrl": grouped_template_url,
                "useGroupedDirect": use_grouped_direct,
                "maxBodyBytes": MAX_CLASS_STATUS_BODY_BYTES,
                "maxGroupedTotalBytes": MAX_GROUPED_TOTAL_BYTES,
                "maxGroupedPages": MAX_GROUPED_PAGES,
                "groupedPerPage": GROUPED_CLASS_STATUS_PER_PAGE,
                "maxRows": MAX_CLASS_STATUS_ROWS,
                "maxCodeLength": MAX_CLASS_CODE_LENGTH,
                "maxStatusLength": MAX_CLASS_STATUS_LENGTH,
            },
        )
    except Exception as exc:
        raise BcnbClassStatusError(
            "Không đọc được trạng thái kết thúc lớp từ BCNB."
        ) from exc
    if not isinstance(raw, dict):
        raise BcnbClassStatusError("Dữ liệu trạng thái lớp BCNB không hợp lệ.")
    rows = raw.get("rows")
    body_size_bytes = raw.get("body_size_bytes")
    received_count = raw.get("received_count")
    valid_row_count = raw.get("valid_row_count")
    total_count = raw.get("total_count")
    max_allowed_bytes = (
        MAX_GROUPED_TOTAL_BYTES
        if raw.get("mode") == "grouped"
        else MAX_CLASS_STATUS_BODY_BYTES
    )
    if (
        not isinstance(rows, list)
        or len(rows) > MAX_AGGREGATE_CLASS_STATES
        or isinstance(body_size_bytes, bool)
        or not isinstance(body_size_bytes, int)
        or not 0 < body_size_bytes <= max_allowed_bytes
        or isinstance(received_count, bool)
        or not isinstance(received_count, int)
        or isinstance(valid_row_count, bool)
        or not isinstance(valid_row_count, int)
        or isinstance(total_count, bool)
        or not isinstance(total_count, int)
        or valid_row_count != received_count
        or received_count != total_count
        or received_count > MAX_CLASS_STATUS_ROWS
        or total_count <= 0
    ):
        raise BcnbClassStatusError("Snapshot trạng thái lớp BCNB không đầy đủ.")
    result: list[dict[str, str]] = []
    for item in rows:
        if not isinstance(item, dict):
            raise BcnbClassStatusError("Dòng trạng thái lớp BCNB không hợp lệ.")
        class_code = str(item.get("class_code", "")).strip()
        class_status = str(item.get("class_status", "")).strip().upper()
        if (
            not class_code
            or len(class_code) > MAX_CLASS_CODE_LENGTH
            or not class_status
            or len(class_status) > MAX_CLASS_STATUS_LENGTH
        ):
            raise BcnbClassStatusError(
                "Identity trạng thái lớp BCNB không hợp lệ."
            )
        result.append({"class_code": class_code, "class_status": class_status})
    if not result:
        raise BcnbClassStatusError("BCNB không trả về trạng thái lớp nào.")
    log_message(
        f"Đã đọc trạng thái tổng hợp của {len(result)} lớp từ BCNB; "
        "không thu thập tên học sinh."
    )
    return result


async def collect_zalo_group_names(page, job_id: int, *, job_repo) -> list[str]:
    await job_repo.update_job(
        job_id,
        message="Đang quét danh sách nhóm trên Zalo...",
        progress=40,
    )
    log_message("Đang chuyển sang Zalo Web...")
    await page.goto("https://chat.zalo.me/")
    await page.wait_for_selector("#contact-search-input", timeout=120000)
    search = page.locator("#contact-search-input")
    await search.fill("MindX -")
    await asyncio.sleep(2)
    contacts_tab = page.get_by_text("Liên hệ", exact=True)
    if await contacts_tab.count() > 0:
        await contacts_tab.first.click()
        await asyncio.sleep(2)
    show_groups = page.get_by_text("Xem tất cả nhóm")
    if await show_groups.count() > 0:
        await show_groups.first.click()
        await asyncio.sleep(2)
    group_names: set[str] = set()
    await page.mouse.move(150, 400)
    previous_count = 0
    for index in range(35):
        await job_repo.ensure_not_cancelled(job_id)
        body_text: Any = await page.evaluate("document.body.innerText")
        for line in str(body_text).split("\n"):
            clean_line = line.strip().replace("\xa0", " ")
            if (
                clean_line.upper().startswith("MINDX")
                and "-" in clean_line
                and len(clean_line) > 10
            ):
                group_names.add(clean_line)
        await page.mouse.wheel(0, 800)
        await asyncio.sleep(0.5)
        if len(group_names) == previous_count and index > 5:
            break
        previous_count = len(group_names)
    result = sorted(group_names)
    log_message(f"Đã thu thập được {len(result)} tên nhóm từ Zalo.")
    return result


async def read_bcnb_week_row_entry(
    row: Any,
    cells: list[Any],
    *,
    class_index: int,
    lesson_index: int,
    date_index: int,
    deadline_index: int,
    instructor_index: int | None,
    ext_cols: dict[str, int | None],
    week: int,
    year: int,
) -> tuple[dict[str, str] | None, dict[str, str] | None]:
    """Parse one BCNB schedule table row into (valid_entry, skipped_entry)."""
    link_text = ""
    if hasattr(cells[class_index], "locator"):
        with contextlib.suppress(Exception):
            link_loc = cells[class_index].locator("a.cnx-class-link").first
            if hasattr(link_loc, "count") and await link_loc.count() > 0:
                link_text = str((await link_loc.inner_text()) or "").strip()
    row_code_attr = ""
    row_sess_attr = ""
    row_inst_attr = ""
    if hasattr(row, "get_attribute"):
        with contextlib.suppress(Exception):
            row_code_attr = str(
                (await row.get_attribute("data-class-code")) or ""
            ).strip()
        with contextlib.suppress(Exception):
            row_sess_attr = str(
                (await row.get_attribute("data-session-num")) or ""
            ).strip()
        with contextlib.suppress(Exception):
            row_inst_attr = str(
                (await row.get_attribute("data-main-instructor")) or ""
            ).strip()
    class_code = extract_bcnb_class_code(
        (await cells[class_index].inner_text()).strip(),
        attr_class_code=row_code_attr,
        link_text=link_text,
    )
    class_date = (await cells[date_index].inner_text()).strip()
    lesson_val = extract_bcnb_lesson_number(
        (await cells[lesson_index].inner_text()).strip(),
        attr_session_num=row_sess_attr,
    )
    normalized_lesson = normalize_lesson_number(lesson_val)
    if not class_code or not class_date or normalized_lesson is None:
        return None, {
            "ma_lop": class_code,
            "class_code": class_code,
            "buoi_so": str(normalized_lesson) if normalized_lesson is not None else "",
            "lesson": str(normalized_lesson) if normalized_lesson is not None else "",
            "ngay_hoc": class_date,
            "class_date": class_date,
            "week": str(week),
            "year": str(year),
            "reason": "SKIPPED_EMPTY",
        }
    raw_instructor_text = (
        (await cells[instructor_index].inner_text()).strip()
        if instructor_index is not None and len(cells) > instructor_index
        else ""
    )
    instructor_name = extract_bcnb_main_instructor(
        raw_instructor_text,
        attr_main_instructor=row_inst_attr,
    )
    date_iso = resolve_bcnb_date_iso_for_week(class_date, week=week, year=year) or ""
    display_class_date = (
        format_bcnb_date_display_from_iso(date_iso) or class_date
        if date_index == lesson_index and date_iso
        else class_date
    )
    ext = await extract_bcnb_extended_row_fields(
        row, cells, ext_cols, include_empty=False, class_index=class_index
    )
    return {
        "ma_lop": class_code,
        "buoi_so": str(normalized_lesson),
        "ngay_hoc": display_class_date,
        "ngay_hoc_iso": date_iso,
        "giao_vien": instructor_name,
        "zalo_deadline": (await cells[deadline_index].inner_text()).strip(),
        "week": str(week),
        "year": str(year),
        **ext,
    }, None
