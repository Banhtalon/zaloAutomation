let teachersOverviewData = null;
let teachersViewMode = 'teacher';
let teachersExpandedKeys = new Set();
let teachersEmailPreviewState = null;
let teachersEmailSending = false;
let teachersOverviewRequestSeq = 0;
let teachersManagerEmailPreviewState = null;
let teachersManagerEmailSending = false;
let teachersManagerEmailSeq = 0;
let teachersSortState = { key: 'default', dir: 'desc' };
let teachersWarningsExpanded = false;
let teachersZaloCopiedMap = {};
let teachersBatchAllEligible = [];
let teachersBatchSkippedItems = [];
let teachersBatchSelectedKeys = new Set();
let teachersBatchPreviewState = null;
let teachersBatchEmailSeq = 0;
let teachersBatchEmailSending = false;
let teachersKpiKeyBound = false;

const TEACHERS_ZALO_COPIED_STORAGE_KEY = 'mindx_teacher_zalo_copied_v1';
const TEACHERS_ZALO_COPIED_TTL_MS = 24 * 60 * 60 * 1000;

function getTeacherEl(id) {
    if (typeof document === 'undefined' || typeof document.getElementById !== 'function') return null;
    return document.getElementById(id);
}

function makeTeacherEl(tag, className = '', text = null) {
    const el = document.createElement(tag);
    if (className) el.className = className;
    if (text !== null && text !== undefined) el.textContent = String(text);
    return el;
}

function setTeacherText(id, value) {
    const el = getTeacherEl(id);
    if (el) el.textContent = String(value ?? '');
}

function teachersTabIsActive() {
    const tab = getTeacherEl('tab-teachers');
    return Boolean(tab && tab.classList && tab.classList.contains('active'));
}

function formatTeachersTimestamp(iso) {
    if (!iso) return 'Chưa cập nhật';
    const d = new Date(String(iso));
    if (Number.isNaN(d.getTime())) return String(iso);
    const hh = String(d.getHours()).padStart(2, '0');
    const mm = String(d.getMinutes()).padStart(2, '0');
    const dd = String(d.getDate()).padStart(2, '0');
    const mo = String(d.getMonth() + 1).padStart(2, '0');
    return `${hh}:${mm} ${dd}/${mo}`;
}

function loadTeachersZaloCopiedMap() {
    const now = Date.now();
    try {
        if (typeof localStorage !== 'undefined' && localStorage && typeof localStorage.getItem === 'function') {
            const raw = localStorage.getItem(TEACHERS_ZALO_COPIED_STORAGE_KEY);
            if (raw) {
                const parsed = JSON.parse(raw);
                if (parsed && typeof parsed === 'object') {
                    Object.keys(parsed).forEach(k => {
                        const iso = parsed[k];
                        const ms = Date.parse(String(iso || ''));
                        if (Number.isFinite(ms) && (now - ms) <= TEACHERS_ZALO_COPIED_TTL_MS) {
                            teachersZaloCopiedMap[String(k)] = String(iso);
                        }
                    });
                }
            }
        }
    } catch (_) {
        // Fallback silently to in-memory map when storage is unavailable
    }
    const pruned = {};
    Object.keys(teachersZaloCopiedMap).forEach(k => {
        const ms = Date.parse(String(teachersZaloCopiedMap[k] || ''));
        if (Number.isFinite(ms) && (now - ms) <= TEACHERS_ZALO_COPIED_TTL_MS) {
            pruned[k] = teachersZaloCopiedMap[k];
        }
    });
    teachersZaloCopiedMap = pruned;
    return teachersZaloCopiedMap;
}

function markTeacherZaloCopied(teacherKey) {
    const key = String(teacherKey || '').trim().toLowerCase();
    if (!key) return;
    const nowIso = new Date().toISOString();
    teachersZaloCopiedMap[key] = nowIso;
    try {
        if (typeof localStorage !== 'undefined' && localStorage && typeof localStorage.setItem === 'function') {
            localStorage.setItem(TEACHERS_ZALO_COPIED_STORAGE_KEY, JSON.stringify(teachersZaloCopiedMap));
        }
    } catch (_) {
        // Ignore storage quota / sandbox restrictions
    }
}

function getTeacherZaloCopiedAt(teacherKey) {
    const key = String(teacherKey || '').trim().toLowerCase();
    if (!key) return null;
    const iso = teachersZaloCopiedMap[key];
    if (!iso) return null;
    const ms = Date.parse(String(iso));
    if (!Number.isFinite(ms) || (Date.now() - ms) > TEACHERS_ZALO_COPIED_TTL_MS) {
        delete teachersZaloCopiedMap[key];
        return null;
    }
    return iso;
}

function syncTeacherActionButtons() {
    const busy = Boolean(
        (typeof currentJobActive !== 'undefined' && currentJobActive)
        || (typeof isWorkflowActive === 'function' && isWorkflowActive())
    );
    const hasSnapshot = Boolean(teachersOverviewData && teachersOverviewData.has_snapshot);
    const btn = getTeacherEl('teachers-sync-btn');
    if (btn) {
        btn.disabled = busy;
        btn.title = busy
            ? 'Đang có tác vụ khác hoạt động.'
            : 'Quét mới toàn bộ công việc Giáo viên từ MindX LMS và Teaching';
    }
    const mgrBtn = getTeacherEl('teachers-manager-email-btn');
    if (mgrBtn) {
        mgrBtn.disabled = !hasSnapshot;
        mgrBtn.title = hasSnapshot
            ? 'Xem trước và gửi Mail báo cáo tổng hợp công việc GV về Quản lý'
            : 'Hãy bấm Cập nhật để có dữ liệu trước khi gửi Mail Quản lý.';
    }
    const groupZaloBtn = getTeacherEl('teachers-copy-group-zalo-btn');
    if (groupZaloBtn) {
        groupZaloBtn.disabled = !hasSnapshot;
    }
    const batchBtn = getTeacherEl('teachers-batch-email-btn');
    if (batchBtn) {
        batchBtn.disabled = !hasSnapshot;
    }
    const expandAllBtn = getTeacherEl('teachers-toggle-expand-all-btn');
    if (expandAllBtn) {
        const showExpand = hasSnapshot && teachersViewMode === 'teacher';
        expandAllBtn.disabled = !showExpand;
        expandAllBtn.classList.toggle('hidden', teachersViewMode !== 'teacher');
    }
}

function setTeachersViewMode(mode) {
    teachersViewMode = mode === 'class' ? 'class' : 'teacher';
    teachersSortState = { key: 'default', dir: 'desc' };
    const gvBtn = getTeacherEl('teachers-view-gv-btn');
    const clsBtn = getTeacherEl('teachers-view-class-btn');
    const activeCls = 'px-2.5 py-1 rounded-md border font-bold text-xs bg-blue-600 text-white border-blue-700 transition-colors duration-150';
    const idleCls = 'px-2.5 py-1 rounded-md border font-bold text-xs bg-white text-slate-700 border-slate-300 transition-colors duration-150';
    if (gvBtn) {
        gvBtn.className = teachersViewMode === 'teacher' ? activeCls : idleCls;
        gvBtn.setAttribute('aria-pressed', String(teachersViewMode === 'teacher'));
    }
    if (clsBtn) {
        clsBtn.className = teachersViewMode === 'class' ? activeCls : idleCls;
        clsBtn.setAttribute('aria-pressed', String(teachersViewMode === 'class'));
    }
    renderTeachersReport();
    syncTeacherActionButtons();
    syncTeachersKpiActiveState();
}

function populateTeacherFilterOptions(teachers) {
    const select = getTeacherEl('teachers-filter-teacher');
    if (!select) return;
    const prev = select.value || '';
    select.replaceChildren();
    const allOpt = makeTeacherEl('option', '', 'Tất cả GV');
    allOpt.value = '';
    select.appendChild(allOpt);
    (Array.isArray(teachers) ? teachers : []).forEach(t => {
        if (!t || !t.teacher_key) return;
        const opt = makeTeacherEl('option', '', `${t.teacher_name || t.teacher_key} (${t.total_classes || 0})`);
        opt.value = String(t.teacher_key);
        select.appendChild(opt);
    });
    if (prev && Array.from(select.options || []).some(o => o.value === prev)) {
        select.value = prev;
    }
}

function getTeachersFilterValues() {
    const teacherKey = String(getTeacherEl('teachers-filter-teacher')?.value || '').trim();
    const block = String(getTeacherEl('teachers-filter-block')?.value || 'ALL').trim().toUpperCase();
    const issue = String(getTeacherEl('teachers-filter-issue')?.value || 'ALL').trim().toUpperCase();
    const onlyIssues = Boolean(getTeacherEl('teachers-only-issues-checkbox')?.checked);
    const search = String(getTeacherEl('teachers-search-input')?.value || '').trim().toLowerCase();
    return { teacherKey, block, issue, onlyIssues, search };
}

function teacherMatchesIssueFilter(row, issue) {
    if (issue === 'ALL') return true;
    if (issue === 'OPS') {
        return Number(row.att_summary_issues_classes || 0) > 0
            || Number(row.missing_lms_comments_classes || 0) > 0
            || Number(row.missing_zalo_classes || 0) > 0;
    }
    if (issue === 'ATT_SUM') return Number(row.att_summary_issues_classes || 0) > 0;
    if (issue === 'NX_LMS') return Number(row.missing_lms_comments_classes || 0) > 0;
    if (issue === 'ZALO') return Number(row.missing_zalo_classes || 0) > 0;
    if (issue === 'GRADING') {
        return Number(row.btvn_ungraded_total || 0) > 0
            || Number(row.checkpoint_ungraded_total || 0) > 0;
    }
    if (issue === 'BTVN') return Number(row.btvn_ungraded_total || 0) > 0;
    if (issue === 'CP') return Number(row.checkpoint_ungraded_total || 0) > 0;
    if (issue === 'SPCK_TEACHING') {
        return (Number(row.spck_issues_total || 0) + Number(row.s14_missing_letters_total || 0)) > 0
            || Number(row.teaching_issues_classes || 0) > 0;
    }
    if (issue === 'SPCK') return (Number(row.spck_issues_total || 0) + Number(row.s14_missing_letters_total || 0)) > 0;
    if (issue === 'TEACHING') return Number(row.teaching_issues_classes || 0) > 0;
    return true;
}

function classMatchesIssueFilter(cls, issue) {
    if (issue === 'ALL') return true;
    if (issue === 'OPS') {
        return Boolean(cls.att_or_summary_issue)
            || (Number(cls.missing_lms_comments_count || 0) + Number(cls.outer_only_comments_count || 0)) > 0
            || cls.zalo_status === 'LATE_OR_MISSING';
    }
    if (issue === 'ATT_SUM') return Boolean(cls.att_or_summary_issue);
    if (issue === 'NX_LMS') return (Number(cls.missing_lms_comments_count || 0) + Number(cls.outer_only_comments_count || 0)) > 0;
    if (issue === 'ZALO') return cls.zalo_status === 'LATE_OR_MISSING';
    if (issue === 'GRADING') {
        return Number(cls.btvn_ungraded_count || 0) > 0
            || Number(cls.checkpoint_ungraded_count || 0) > 0;
    }
    if (issue === 'BTVN') return Number(cls.btvn_ungraded_count || 0) > 0;
    if (issue === 'CP') return Number(cls.checkpoint_ungraded_count || 0) > 0;
    if (issue === 'SPCK_TEACHING') {
        const spckBad = (Number(cls.spck_missing_upload_count || 0) + Number(cls.spck_missing_comment_count || 0) + Number(cls.s14_missing_letter_count || 0)) > 0;
        const teachBad = ['MISSING_PROJECT', 'INCOMPLETE_TASKS', 'NEEDS_STUDENT_ASSIGN'].includes(String(cls.teaching_spck_status || ''))
            || String(cls.teaching_scores_status || '') === 'OUT_OF_SYNC';
        return spckBad || teachBad;
    }
    if (issue === 'SPCK') return (Number(cls.spck_missing_upload_count || 0) + Number(cls.spck_missing_comment_count || 0) + Number(cls.s14_missing_letter_count || 0)) > 0;
    if (issue === 'TEACHING') {
        return ['MISSING_PROJECT', 'INCOMPLETE_TASKS', 'NEEDS_STUDENT_ASSIGN'].includes(String(cls.teaching_spck_status || ''))
            || String(cls.teaching_scores_status || '') === 'OUT_OF_SYNC';
    }
    return true;
}

function syncTeachersKpiActiveState() {
    const filters = getTeachersFilterValues();
    const cardMap = {
        'teachers-kpi-card-gv': filters.onlyIssues && filters.issue === 'ALL' && teachersViewMode === 'teacher',
        'teachers-kpi-card-classes': teachersViewMode === 'class',
        'teachers-kpi-card-ops': filters.issue === 'OPS' || filters.issue === 'ATT_SUM' || filters.issue === 'NX_LMS' || filters.issue === 'ZALO',
        'teachers-kpi-card-btvn': filters.issue === 'GRADING' || filters.issue === 'BTVN' || filters.issue === 'CP',
        'teachers-kpi-card-spck': filters.issue === 'SPCK_TEACHING' || filters.issue === 'SPCK' || filters.issue === 'TEACHING',
    };
    Object.keys(cardMap).forEach(id => {
        const card = getTeacherEl(id);
        if (card && card.classList) {
            card.classList.toggle('is-active-filter', Boolean(cardMap[id]));
        }
    });
}

function applyTeachersKpiFilter(kind) {
    const upper = String(kind || '').trim().toUpperCase();
    const issueSel = getTeacherEl('teachers-filter-issue');
    const onlyChk = getTeacherEl('teachers-only-issues-checkbox');
    if (upper === 'GV') {
        if (issueSel) issueSel.value = 'ALL';
        if (onlyChk) onlyChk.checked = !onlyChk.checked;
        if (teachersViewMode !== 'teacher') {
            setTeachersViewMode('teacher');
            return;
        }
    } else if (upper === 'CLASSES') {
        setTeachersViewMode(teachersViewMode === 'class' ? 'teacher' : 'class');
        return;
    } else if (upper === 'OPS' || upper === 'GRADING' || upper === 'SPCK_TEACHING') {
        if (issueSel) {
            issueSel.value = issueSel.value === upper ? 'ALL' : upper;
        }
    }
    renderTeachersReport();
    syncTeachersKpiActiveState();
}

function makeMetricPill(count, tone, tooltip = '', deltaVal = null) {
    const n = Number(count || 0);
    const wrap = makeTeacherEl('span', 'inline-flex items-center justify-center gap-1');
    if (n <= 0) {
        const okPill = makeTeacherEl('span', 'teacher-pill teacher-pill--ok', '—');
        if (tooltip) okPill.title = tooltip;
        wrap.appendChild(okPill);
    } else {
        const cls = tone === 'amber'
            ? 'teacher-pill teacher-pill--amber'
            : (tone === 'indigo' ? 'teacher-pill teacher-pill--indigo' : 'teacher-pill teacher-pill--rose');
        const pill = makeTeacherEl('span', cls, String(n));
        if (tooltip) pill.title = tooltip;
        wrap.appendChild(pill);
    }
    const dNum = Number(deltaVal);
    if (deltaVal !== null && deltaVal !== undefined && Number.isFinite(dNum) && dNum !== 0) {
        const dCls = dNum < 0 ? 'teacher-delta teacher-delta--down' : 'teacher-delta teacher-delta--up';
        const dText = dNum < 0 ? `▼${Math.abs(dNum)}` : `▲${dNum}`;
        const dBadge = makeTeacherEl('span', dCls, dText);
        dBadge.title = dNum < 0 ? `Giảm ${Math.abs(dNum)} so với lần quét trước` : `Tăng ${dNum} so với lần quét trước`;
        wrap.appendChild(dBadge);
    }
    return wrap;
}

function renderDeltaBadge(elId, deltaNum, prevTimeText) {
    const el = getTeacherEl(elId);
    if (!el || !el.classList) return;
    const n = Number(deltaNum);
    if (deltaNum === null || deltaNum === undefined || !Number.isFinite(n) || n === 0) {
        el.textContent = '';
        el.className = 'hidden teacher-delta';
        return;
    }
    const isImproved = n < 0;
    el.textContent = isImproved ? `▼${Math.abs(n)}` : `▲${n}`;
    el.className = isImproved ? 'teacher-delta teacher-delta--down' : 'teacher-delta teacher-delta--up';
    const refLabel = prevTimeText ? ` (so với ${prevTimeText})` : ' (so với lần quét trước)';
    el.title = isImproved
        ? `Giảm ${Math.abs(n)} tồn đọng${refLabel}`
        : `Tăng ${n} tồn đọng${refLabel}`;
}

function renderTeachersKpis(data) {
    const kpis = (data && data.kpis) || {};
    const delta = (data && data.delta) || null;
    const deltaKpis = (delta && delta.kpis) || null;
    const prevTimeText = delta && delta.previous_generated_at
        ? formatTeachersTimestamp(delta.previous_generated_at)
        : '';

    setTeacherText('teachers-kpi-gv', Number(kpis.total_teachers || 0));
    setTeacherText('teachers-kpi-gv-sub', `${Number(kpis.teachers_with_issues || 0)} GV có tồn`);
    renderDeltaBadge('teachers-kpi-gv-delta', deltaKpis ? deltaKpis.teachers_with_issues : null, prevTimeText);

    setTeacherText('teachers-kpi-classes', Number(kpis.total_classes || 0));
    setTeacherText('teachers-kpi-classes-sub', `Coding ${Number(kpis.coding_classes || 0)} · Robotics ${Number(kpis.robotics_classes || 0)}`);

    const opsTotal = Number(kpis.att_summary_issues || 0) + Number(kpis.lms_comment_issues || 0) + Number(kpis.zalo_issues || 0);
    setTeacherText('teachers-kpi-ops', opsTotal);
    setTeacherText('teachers-kpi-ops-sub', `ĐD/TK ${Number(kpis.att_summary_issues || 0)} · LMS ${Number(kpis.lms_comment_issues || 0)} · Zalo ${Number(kpis.zalo_issues || 0)}`);
    renderDeltaBadge('teachers-kpi-ops-delta', deltaKpis ? deltaKpis.ops_total : null, prevTimeText);

    const btvnTotal = Number(kpis.btvn_ungraded_total || 0) + Number(kpis.checkpoint_ungraded_total || 0);
    setTeacherText('teachers-kpi-btvn', btvnTotal);
    setTeacherText('teachers-kpi-btvn-sub', `BTVN ${Number(kpis.btvn_ungraded_total || 0)} · CP ${Number(kpis.checkpoint_ungraded_total || 0)}`);
    renderDeltaBadge('teachers-kpi-btvn-delta', deltaKpis ? deltaKpis.btvn_cp_total : null, prevTimeText);

    const spckTeach = Number(kpis.spck_issues_total || 0) + Number(kpis.s14_letter_issues_total || 0)
        + Number(kpis.teaching_spck_tasks_issues || 0) + Number(kpis.teaching_scores_sync_issues || 0);
    setTeacherText('teachers-kpi-spck', spckTeach);
    setTeacherText(
        'teachers-kpi-spck-sub',
        `SPCK ${Number(kpis.spck_issues_total || 0)} · >B9 ${Number(kpis.teaching_spck_tasks_issues || 0)} · Điểm ${Number(kpis.teaching_scores_sync_issues || 0)}`
    );
    renderDeltaBadge('teachers-kpi-spck-delta', deltaKpis ? deltaKpis.spck_teaching_total : null, prevTimeText);

    setTeacherText(
        'teachers-updated-at',
        data && data.generated_at ? `Cập nhật: ${formatTeachersTimestamp(data.generated_at)}` : 'Chưa cập nhật'
    );
}

function renderTeachersSyncBanner(activeJob) {
    const banner = getTeacherEl('teachers-sync-banner');
    if (!banner) return;
    if (!activeJob) {
        banner.classList.add('hidden');
        return;
    }
    banner.classList.remove('hidden');
    setTeacherText('teachers-sync-banner-text', activeJob.message || 'Đang cập nhật Báo cáo GV...');
    setTeacherText('teachers-sync-banner-pct', `${Number(activeJob.progress || 0)}%`);
}

function renderTeachersWarnings(warnings) {
    const banner = getTeacherEl('teachers-warnings-banner');
    const summary = getTeacherEl('teachers-warnings-summary');
    const listEl = getTeacherEl('teachers-warnings-list');
    const toggleBtn = getTeacherEl('teachers-warnings-toggle-btn');
    if (!banner) return;
    const clean = (Array.isArray(warnings) ? warnings : []).map(w => String(w || '').trim()).filter(Boolean);
    if (clean.length === 0) {
        banner.classList.add('hidden');
        teachersWarningsExpanded = false;
        if (listEl) {
            listEl.replaceChildren();
            listEl.classList.add('hidden');
        }
        return;
    }
    banner.classList.remove('hidden');
    if (summary) {
        summary.textContent = `⚠ Có ${clean.length} cảnh báo khi quét dữ liệu (một số lớp có thể đọc chưa đủ).`;
    }
    if (listEl) {
        listEl.replaceChildren();
        clean.forEach(item => listEl.appendChild(makeTeacherEl('li', '', item)));
        listEl.classList.toggle('hidden', !teachersWarningsExpanded);
    }
    if (toggleBtn) {
        toggleBtn.textContent = teachersWarningsExpanded ? 'Ẩn chi tiết' : 'Xem chi tiết';
    }
}

function toggleTeachersWarnings() {
    teachersWarningsExpanded = !teachersWarningsExpanded;
    const warnings = (teachersOverviewData && teachersOverviewData.warnings) || [];
    renderTeachersWarnings(warnings);
}

function toggleTeachersLegend() {
    const panel = getTeacherEl('teachers-legend-panel');
    if (panel && panel.classList) {
        panel.classList.toggle('hidden');
    }
}

function toggleTeachersSchedulePanel() {
    const panel = getTeacherEl('teachers-schedule-panel');
    if (panel && panel.classList) {
        panel.classList.toggle('hidden');
    }
}

function renderTeachersSchedule(schedule) {
    const cfg = schedule && typeof schedule === 'object' ? schedule : {};
    const enabled = Boolean(cfg.enabled);
    const times = Array.isArray(cfg.times) ? cfg.times : ['08:00', '20:30'];
    const btn = getTeacherEl('teachers-schedule-btn');
    const chk = getTeacherEl('teachers-schedule-enabled');
    const input = getTeacherEl('teachers-schedule-times-input');
    const statusEl = getTeacherEl('teachers-schedule-status');

    if (chk) chk.checked = enabled;
    if (input) input.value = times.join(', ');
    if (btn) {
        btn.textContent = enabled && times.length > 0
            ? `⏰ Tự động: ${times.join(', ')}`
            : '⏰ Tự động: Tắt';
        btn.title = enabled && cfg.next_run_at
            ? `Tự động quét chỉ-đọc kế tiếp lúc ${formatTeachersTimestamp(cfg.next_run_at)}`
            : 'Cấu hình lịch tự động quét chỉ-đọc theo khung giờ (giờ VN)';
    }
    if (statusEl) {
        if (cfg.isolated_blocked) {
            statusEl.textContent = 'Chế độ cô lập kiểm thử: lịch tự động được khóa an toàn.';
        } else if (enabled) {
            const parts = [];
            if (cfg.next_run_at) parts.push(`Kế tiếp: ${formatTeachersTimestamp(cfg.next_run_at)}`);
            if (cfg.last_triggered_at) parts.push(`Gần nhất: ${formatTeachersTimestamp(cfg.last_triggered_at)}`);
            if (cfg.last_skip_reason) parts.push(`Bỏ qua gần nhất: ${cfg.last_skip_reason}`);
            statusEl.textContent = parts.length > 0
                ? parts.join(' · ')
                : 'Đã bật · Tự nhường khi có tác vụ khác chạy.';
        } else {
            statusEl.textContent = 'Đang tắt · Tự nhường khi có tác vụ khác chạy.';
        }
    }
}

async function saveTeachersSchedule() {
    const chk = getTeacherEl('teachers-schedule-enabled');
    const input = getTeacherEl('teachers-schedule-times-input');
    const saveBtn = getTeacherEl('teachers-schedule-save-btn');
    const statusEl = getTeacherEl('teachers-schedule-status');
    const enabled = Boolean(chk && chk.checked);
    const rawTimes = String((input && input.value) || '').trim();
    if (saveBtn) saveBtn.disabled = true;
    try {
        const res = await fetch('/api/teachers/schedule', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ enabled, times: rawTimes }),
        });
        const data = await res.json();
        if (!res.ok) {
            const detail = data && data.detail;
            const msg = detail && typeof detail === 'object'
                ? (detail.message || detail.code)
                : (detail || 'Không lưu được lịch tự động.');
            if (statusEl) statusEl.textContent = `Lỗi: ${msg}`;
            return;
        }
        if (teachersOverviewData) {
            teachersOverviewData.schedule = data.schedule;
        }
        renderTeachersSchedule(data.schedule);
        if (statusEl) {
            statusEl.textContent = enabled
                ? `Đã lưu lịch tự động (${(data.schedule && data.schedule.times || []).join(', ')}).`
                : 'Đã tắt lịch tự động quét Báo cáo GV.';
        }
    } catch (_) {
        if (statusEl) statusEl.textContent = 'Lỗi kết nối khi lưu lịch tự động.';
    } finally {
        if (saveBtn) saveBtn.disabled = false;
    }
}

function classifyTeacherIssueTagTone(tagText) {
    const low = String(tagText || '').toLowerCase();
    if (low.includes('btvn')) return 'amber';
    if (
        low.includes('spck')
        || low.includes('thư b14')
        || low.includes('thu b14')
        || low.includes('dự án')
        || low.includes('điểm tổng kết')
        || low.includes('lệch điểm')
    ) {
        return 'indigo';
    }
    return 'rose';
}

function sortTeachersBy(colKey) {
    const key = String(colKey || '').trim();
    if (!key) return;
    if (teachersSortState.key !== key) {
        teachersSortState = { key, dir: key === 'name' ? 'asc' : 'desc' };
    } else if (teachersSortState.dir === 'desc') {
        teachersSortState = { key, dir: 'asc' };
    } else {
        teachersSortState = { key: 'default', dir: 'desc' };
    }
    renderTeachersReport();
}

function getTeacherSortValue(row, key) {
    if (key === 'name') return String(row.teacher_name || row.teacher_key || '').toLowerCase();
    if (key === 'classes') return Number(row.total_classes || 0);
    if (key === 'att') return Number(row.att_summary_issues_classes || 0);
    if (key === 'lms') return Number(row.missing_lms_comments_classes || 0);
    if (key === 'zalo') return Number(row.missing_zalo_classes || 0);
    if (key === 'btvn') return Number(row.btvn_ungraded_total || 0);
    if (key === 'cp') return Number(row.checkpoint_ungraded_total || 0);
    if (key === 'spck') return Number(row.spck_issues_total || 0) + Number(row.s14_missing_letters_total || 0);
    if (key === 'teaching') return Number(row.teaching_issues_classes || 0);
    return Number(row.total_issue_score || 0);
}

function getClassSortValue(cls, key) {
    if (key === 'name') return String(cls.class_code || '').toLowerCase();
    if (key === 'session') return Number(cls.current_session || 0);
    if (key === 'att') return cls.att_or_summary_issue ? 1 : 0;
    if (key === 'lms') return Number(cls.missing_lms_comments_count || 0) + Number(cls.outer_only_comments_count || 0);
    if (key === 'zalo') return cls.zalo_status === 'LATE_OR_MISSING' ? 1 : 0;
    if (key === 'btvn') return Number(cls.btvn_ungraded_count || 0);
    if (key === 'cp') return Number(cls.checkpoint_ungraded_count || 0);
    if (key === 'spck') {
        return Number(cls.spck_missing_upload_count || 0)
            + Number(cls.spck_missing_comment_count || 0)
            + Number(cls.s14_missing_letter_count || 0);
    }
    if (key === 'teaching') {
        return (['MISSING_PROJECT', 'INCOMPLETE_TASKS', 'NEEDS_STUDENT_ASSIGN'].includes(String(cls.teaching_spck_status || '')) ? 1 : 0)
            + (String(cls.teaching_scores_status || '') === 'OUT_OF_SYNC' ? 1 : 0);
    }
    return cls.has_issues ? 1 : 0;
}

function buildTeacherHeaderRow(mode) {
    const tr = makeTeacherEl('tr');
    const cols = mode === 'class'
        ? [
            ['Lớp & GV chính', 'px-3 py-2.5', 'name', 'Mã lớp, GV chính, Trợ giảng (TA) và khối'],
            ['Buổi', 'px-2.5 py-2.5 text-center', 'session', 'Buổi học gần nhất đã diễn ra trên LMS'],
            ['ĐD / TK', 'px-2.5 py-2.5 text-center', 'att', 'Thiếu điểm danh hoặc thiếu nội dung bài (B1–13) / xếp hạng Top 1–3 (B14)'],
            ['NX LMS', 'px-2.5 py-2.5 text-center', 'lms', 'Số HV thiếu nhận xét LMS ở buổi gần nhất (không tính B14)'],
            ['Zalo', 'px-2.5 py-2.5 text-center', 'zalo', 'Trễ hạn hoặc chưa tích NX Zalo trên Teaching (2 tuần gần nhất)'],
            ['BTVN', 'px-2.5 py-2.5 text-center', 'btvn', 'Số bài BTVN khối Coding chờ chấm trên LMS'],
            ['CP', 'px-2.5 py-2.5 text-center', 'cp', 'Số bài Checkpoint (CP1/CP2) chờ chấm trên LMS'],
            ['SPCK', 'px-2.5 py-2.5 text-center', 'spck', 'Tổng lượt thiếu nộp/NX SPCK (>=B12, miễn PTB/CSB) + thiếu thư B14'],
            ['Teaching', 'px-2.5 py-2.5 text-center', 'teaching', 'Thiếu Dự án SPCK (>=B10) hoặc lệch Điểm tổng kết Coding (>=B7)'],
            ['Mở nhanh', 'px-3 py-2.5 text-center', null, 'Mở thẳng trang lớp trên LMS & Teaching'],
        ]
        : [
            ['Giáo viên', 'px-3 py-2.5', 'name', 'Giáo viên chính của lớp (ưu tiên ghép từ Teaching)'],
            ['Lớp', 'px-2.5 py-2.5 text-center', 'classes', 'Tổng số lớp RUNNING đang đứng lớp chính'],
            ['ĐD / TK', 'px-2.5 py-2.5 text-center', 'att', 'Số LỚP thiếu điểm danh hoặc thiếu nội dung bài / xếp hạng B14'],
            ['NX LMS', 'px-2.5 py-2.5 text-center', 'lms', 'Số LỚP còn học viên thiếu nhận xét trên LMS'],
            ['Zalo', 'px-2.5 py-2.5 text-center', 'zalo', 'Số LỚP trễ hạn hoặc chưa tích NX Zalo trên Teaching'],
            ['BTVN', 'px-2.5 py-2.5 text-center', 'btvn', 'Tổng số BÀI NỘP BTVN Coding chưa chấm trên LMS'],
            ['CP', 'px-2.5 py-2.5 text-center', 'cp', 'Tổng số BÀI NỘP Checkpoint chưa chấm trên LMS'],
            ['SPCK', 'px-2.5 py-2.5 text-center', 'spck', 'Tổng LƯỢT thiếu nộp/NX SPCK (>=B12) + thiếu thư B14'],
            ['Teaching', 'px-2.5 py-2.5 text-center', 'teaching', 'Số LỚP thiếu Dự án SPCK (>=B10) hoặc lệch Điểm tổng kết (>=B7)'],
            ['Nhắc việc', 'px-3 py-2.5 text-center', null, 'Gửi Mail SMTP, Copy tin nhắn Zalo, hoặc mở rộng chi tiết từng lớp'],
        ];
    cols.forEach(([label, cls, sortKey, tooltip]) => {
        const isActive = sortKey && teachersSortState.key === sortKey;
        const arrow = !sortKey ? '' : (isActive ? (teachersSortState.dir === 'asc' ? ' ↑' : ' ↓') : ' ↕');
        const th = makeTeacherEl('th', sortKey ? `${cls} teachers-th-sort` : cls, `${label}${arrow}`);
        if (tooltip) th.title = sortKey ? `${tooltip} (Bấm để sắp xếp)` : tooltip;
        if (sortKey) {
            th.onclick = () => sortTeachersBy(sortKey);
        }
        tr.appendChild(th);
    });
    return tr;
}

function buildExpandedTeacherClassesRow(teacherKey, classesList) {
    const tr = makeTeacherEl('tr', 'teachers-detail-row');
    const td = makeTeacherEl('td', 'px-4 py-2.5 bg-slate-50/95');
    td.colSpan = 10;
    const wrap = makeTeacherEl('div', 'space-y-1.5');
    classesList.forEach(cls => {
        const line = makeTeacherEl('div', 'flex flex-wrap items-center justify-between gap-2 rounded-lg border border-slate-200 bg-white px-3 py-1.5');
        const left = makeTeacherEl('div', 'flex flex-wrap items-center gap-1.5');
        left.appendChild(makeTeacherEl('span', 'font-extrabold text-slate-900', cls.class_code || ''));
        left.appendChild(makeTeacherEl('span', 'px-1.5 py-0.5 rounded bg-slate-100 border border-slate-300 font-mono text-[10px] font-bold text-slate-700', cls.current_session > 0 ? `B${cls.current_session}` : '—'));
        if (cls.assistant_teacher) {
            left.appendChild(makeTeacherEl('span', 'px-1.5 py-0.5 rounded bg-violet-50 border border-violet-200 text-[10px] font-bold text-violet-800', `TA: ${cls.assistant_teacher}`));
        }
        if (cls.substitute_latest_session && cls.latest_session_teacher) {
            left.appendChild(makeTeacherEl('span', 'px-1.5 py-0.5 rounded bg-sky-50 border border-sky-300 text-[10px] font-bold text-sky-800', `Dạy thay: ${cls.latest_session_teacher}`));
        }
        if (cls.teaching_fetch_error) {
            left.appendChild(makeTeacherEl('span', 'px-1.5 py-0.5 rounded bg-amber-50 border border-amber-300 text-[10px] font-bold text-amber-800', '⚠ Lỗi đọc Teaching'));
        }
        const tags = Array.isArray(cls.issue_tags) ? cls.issue_tags : [];
        const infoTags = Array.isArray(cls.info_tags) ? cls.info_tags : [];
        if (tags.length === 0) {
            left.appendChild(makeTeacherEl('span', 'text-emerald-700 font-bold text-[11px]', '✓ Đủ'));
        } else {
            tags.forEach(tag => {
                const tone = classifyTeacherIssueTagTone(tag);
                left.appendChild(makeTeacherEl('span', `px-1.5 py-0.5 rounded font-bold text-[11px] teacher-tag--${tone}`, tag));
            });
        }
        infoTags.forEach(info => {
            left.appendChild(makeTeacherEl('span', 'px-1.5 py-0.5 rounded font-semibold text-[10px] teacher-tag--slate', info));
        });
        const right = makeTeacherEl('div', 'flex items-center gap-1.5 shrink-0');
        const lmsA = makeTeacherEl('a', 'table-link', 'LMS');
        lmsA.href = cls.lms_url || 'https://lms.mindx.edu.vn/admin/classes';
        lmsA.target = '_blank';
        lmsA.rel = 'noreferrer';
        const teachA = makeTeacherEl('a', 'table-link', 'Teaching');
        teachA.href = cls.teaching_url || 'https://teachingmindx.top/';
        teachA.target = '_blank';
        teachA.rel = 'noreferrer';
        right.appendChild(lmsA);
        right.appendChild(teachA);
        line.appendChild(left);
        line.appendChild(right);
        wrap.appendChild(line);
    });
    td.appendChild(wrap);
    tr.appendChild(td);
    return tr;
}

function getFilteredTeachersList() {
    const data = teachersOverviewData;
    const allTeachers = Array.isArray(data && data.teachers) ? data.teachers : [];
    const filters = getTeachersFilterValues();
    const filtered = allTeachers.filter(t => {
        if (filters.teacherKey && String(t.teacher_key || '') !== filters.teacherKey) return false;
        if (filters.block !== 'ALL' && !(Array.isArray(t.blocks) && t.blocks.includes(filters.block))) return false;
        if (filters.onlyIssues && !t.has_issues) return false;
        if (!teacherMatchesIssueFilter(t, filters.issue)) return false;
        if (filters.search) {
            const hay = `${t.teacher_name || ''} ${t.username || ''} ${(t.class_codes || []).join(' ')}`.toLowerCase();
            if (!hay.includes(filters.search)) return false;
        }
        return true;
    });
    if (teachersSortState.key && teachersSortState.key !== 'default') {
        const key = teachersSortState.key;
        const mul = teachersSortState.dir === 'asc' ? 1 : -1;
        filtered.sort((a, b) => {
            const va = getTeacherSortValue(a, key);
            const vb = getTeacherSortValue(b, key);
            if (typeof va === 'string' || typeof vb === 'string') {
                return String(va).localeCompare(String(vb)) * mul;
            }
            return (Number(va) - Number(vb)) * mul;
        });
    }
    return filtered;
}

function updateExpandAllButtonLabel(visibleTeachers) {
    const btn = getTeacherEl('teachers-toggle-expand-all-btn');
    if (!btn) return;
    const keys = (Array.isArray(visibleTeachers) ? visibleTeachers : [])
        .map(t => String(t.teacher_key || ''))
        .filter(Boolean);
    const allExpanded = keys.length > 0 && keys.every(k => teachersExpandedKeys.has(k));
    btn.textContent = allExpanded ? 'Thu gọn tất cả' : 'Mở tất cả';
}

function toggleExpandAllTeachers() {
    if (teachersViewMode !== 'teacher') return;
    const visible = getFilteredTeachersList();
    const keys = visible.map(t => String(t.teacher_key || '')).filter(Boolean);
    if (keys.length === 0) return;
    const allExpanded = keys.every(k => teachersExpandedKeys.has(k));
    if (allExpanded) {
        keys.forEach(k => teachersExpandedKeys.delete(k));
    } else {
        keys.forEach(k => teachersExpandedKeys.add(k));
    }
    renderTeachersReport();
}

function renderTeachersReport() {
    const thead = getTeacherEl('teachers-thead');
    const tbody = getTeacherEl('teachers-tbody');
    if (!tbody) return;
    if (thead) {
        thead.replaceChildren();
        thead.appendChild(buildTeacherHeaderRow(teachersViewMode));
    }
    tbody.replaceChildren();

    const data = teachersOverviewData;
    const filters = getTeachersFilterValues();
    if (!data || !data.has_snapshot) {
        const tr = makeTeacherEl('tr');
        const td = makeTeacherEl('td', 'px-4 py-8 text-center text-slate-600 font-semibold', 'Chưa có dữ liệu. Bấm Cập nhật để tải báo cáo từ LMS & Teaching.');
        td.colSpan = 10;
        tr.appendChild(td);
        tbody.appendChild(tr);
        setTeacherText('teachers-table-count', '0 dòng');
        updateExpandAllButtonLabel([]);
        return;
    }

    const allClasses = Array.isArray(data.classes) ? data.classes : [];

    if (teachersViewMode === 'class') {
        setTeacherText('teachers-table-title', 'Chi tiết công việc theo Lớp');
        const filteredClasses = allClasses.filter(cls => {
            if (filters.teacherKey && String(cls.main_teacher_key || '') !== filters.teacherKey) return false;
            if (filters.block !== 'ALL' && String(cls.block || '').toUpperCase() !== filters.block) return false;
            if (filters.onlyIssues && !cls.has_issues) return false;
            if (!classMatchesIssueFilter(cls, filters.issue)) return false;
            if (filters.search) {
                const hay = `${cls.class_code || ''} ${cls.main_teacher_name || ''} ${cls.main_teacher_username || ''} ${cls.assistant_teacher || ''}`.toLowerCase();
                if (!hay.includes(filters.search)) return false;
            }
            return true;
        });
        if (teachersSortState.key && teachersSortState.key !== 'default') {
            const key = teachersSortState.key;
            const mul = teachersSortState.dir === 'asc' ? 1 : -1;
            filteredClasses.sort((a, b) => {
                const va = getClassSortValue(a, key);
                const vb = getClassSortValue(b, key);
                if (typeof va === 'string' || typeof vb === 'string') {
                    return String(va).localeCompare(String(vb)) * mul;
                }
                return (Number(va) - Number(vb)) * mul;
            });
        }
        setTeacherText('teachers-table-count', `${filteredClasses.length} lớp`);
        if (filteredClasses.length === 0) {
            const tr = makeTeacherEl('tr');
            const td = makeTeacherEl('td', 'px-4 py-6 text-center text-slate-500 font-semibold', 'Không có lớp phù hợp bộ lọc.');
            td.colSpan = 10;
            tr.appendChild(td);
            tbody.appendChild(tr);
            return;
        }
        filteredClasses.forEach(cls => {
            const tr = makeTeacherEl('tr');
            const tdInfo = makeTeacherEl('td', 'px-3 py-2');
            const titleLine = makeTeacherEl('div', 'flex items-center gap-1.5');
            titleLine.appendChild(makeTeacherEl('span', 'font-extrabold text-slate-900', cls.class_code || ''));
            if (cls.teaching_fetch_error) {
                titleLine.appendChild(makeTeacherEl('span', 'px-1 py-0.5 rounded bg-amber-50 border border-amber-300 text-[10px] font-bold text-amber-800', '⚠ Teaching'));
            }
            tdInfo.appendChild(titleLine);
            const subParts = [cls.main_teacher_name || '—', cls.block || ''];
            if (cls.assistant_teacher) subParts.push(`TA: ${cls.assistant_teacher}`);
            tdInfo.appendChild(makeTeacherEl('div', 'text-[11px] font-semibold text-slate-600', subParts.filter(Boolean).join(' · ')));
            if (Array.isArray(cls.info_tags) && cls.info_tags.length > 0) {
                tdInfo.appendChild(makeTeacherEl('div', 'text-[10px] font-semibold text-slate-500 mt-0.5', cls.info_tags.join(' · ')));
            }
            tr.appendChild(tdInfo);

            const tdSess = makeTeacherEl('td', 'px-2.5 py-2 text-center font-mono font-bold', cls.current_session > 0 ? `B${cls.current_session}` : '—');
            tr.appendChild(tdSess);

            const tdAtt = makeTeacherEl('td', 'px-2.5 py-2 text-center');
            tdAtt.appendChild(makeMetricPill(cls.att_or_summary_issue ? 1 : 0, 'rose', cls.summary_issue_label || cls.attendance_status || ''));
            tr.appendChild(tdAtt);

            const lmsCmtN = Number(cls.missing_lms_comments_count || 0) + Number(cls.outer_only_comments_count || 0);
            const tdLms = makeTeacherEl('td', 'px-2.5 py-2 text-center');
            tdLms.appendChild(makeMetricPill(lmsCmtN, 'rose', lmsCmtN > 0 ? `Thiếu ${lmsCmtN} HV` : ''));
            tr.appendChild(tdLms);

            const tdZalo = makeTeacherEl('td', 'px-2.5 py-2 text-center');
            tdZalo.appendChild(makeMetricPill(cls.zalo_status === 'LATE_OR_MISSING' ? 1 : 0, 'rose', cls.zalo_status || ''));
            tr.appendChild(tdZalo);

            const tdBtvn = makeTeacherEl('td', 'px-2.5 py-2 text-center');
            tdBtvn.appendChild(makeMetricPill(cls.btvn_ungraded_count, 'amber'));
            tr.appendChild(tdBtvn);

            const tdCp = makeTeacherEl('td', 'px-2.5 py-2 text-center');
            tdCp.appendChild(makeMetricPill(cls.checkpoint_ungraded_count, 'rose'));
            tr.appendChild(tdCp);

            const spckN = Number(cls.spck_missing_upload_count || 0) + Number(cls.spck_missing_comment_count || 0) + Number(cls.s14_missing_letter_count || 0);
            const tdSpck = makeTeacherEl('td', 'px-2.5 py-2 text-center');
            tdSpck.appendChild(makeMetricPill(spckN, 'indigo'));
            tr.appendChild(tdSpck);

            const teachBad = (['MISSING_PROJECT', 'INCOMPLETE_TASKS', 'NEEDS_STUDENT_ASSIGN'].includes(String(cls.teaching_spck_status || '')) ? 1 : 0)
                + (String(cls.teaching_scores_status || '') === 'OUT_OF_SYNC' ? 1 : 0);
            const tdTeach = makeTeacherEl('td', 'px-2.5 py-2 text-center');
            tdTeach.appendChild(makeMetricPill(teachBad, 'indigo'));
            tr.appendChild(tdTeach);

            const tdLinks = makeTeacherEl('td', 'px-3 py-2 text-center');
            const wrap = makeTeacherEl('div', 'flex items-center justify-center gap-1.5');
            const lmsA = makeTeacherEl('a', 'table-link', 'LMS');
            lmsA.href = cls.lms_url || 'https://lms.mindx.edu.vn/admin/classes';
            lmsA.target = '_blank';
            lmsA.rel = 'noreferrer';
            const teachA = makeTeacherEl('a', 'table-link', 'Teaching');
            teachA.href = cls.teaching_url || 'https://teachingmindx.top/';
            teachA.target = '_blank';
            teachA.rel = 'noreferrer';
            wrap.appendChild(lmsA);
            wrap.appendChild(teachA);
            tdLinks.appendChild(wrap);
            tr.appendChild(tdLinks);
            tbody.appendChild(tr);
        });
        return;
    }

    setTeacherText('teachers-table-title', 'Tổng hợp công việc theo Giáo viên');
    const filteredTeachers = getFilteredTeachersList();
    setTeacherText('teachers-table-count', `${filteredTeachers.length} GV`);
    updateExpandAllButtonLabel(filteredTeachers);
    if (filteredTeachers.length === 0) {
        const tr = makeTeacherEl('tr');
        const td = makeTeacherEl('td', 'px-4 py-6 text-center text-slate-500 font-semibold', 'Không có giáo viên phù hợp bộ lọc.');
        td.colSpan = 10;
        tr.appendChild(td);
        tbody.appendChild(tr);
        return;
    }

    filteredTeachers.forEach(t => {
        const tkey = String(t.teacher_key || '');
        const tDelta = t.delta && typeof t.delta === 'object' ? t.delta : null;
        const tr = makeTeacherEl('tr');

        const tdName = makeTeacherEl('td', 'px-3 py-2');
        const nameRow = makeTeacherEl('div', 'flex flex-wrap items-center gap-1.5');
        nameRow.appendChild(makeTeacherEl('span', 'font-extrabold text-slate-900', t.teacher_name || tkey));
        if (t.last_reminded_at) {
            nameRow.appendChild(makeTeacherEl('span', 'px-1.5 py-0.5 rounded bg-emerald-50 border border-emerald-300 text-emerald-800 text-[10px] font-bold', `✓ ${formatTeachersTimestamp(t.last_reminded_at)}`));
        }
        const zaloCopiedAt = getTeacherZaloCopiedAt(tkey);
        if (zaloCopiedAt) {
            nameRow.appendChild(makeTeacherEl('span', 'px-1.5 py-0.5 rounded bg-sky-50 border border-sky-300 text-sky-800 text-[10px] font-bold', `📋 Zalo ${formatTeachersTimestamp(zaloCopiedAt)}`));
        }
        tdName.appendChild(nameRow);
        const subMeta = [t.username ? `@${t.username}` : '', (t.blocks || []).join('/')].filter(Boolean).join(' · ');
        if (subMeta) tdName.appendChild(makeTeacherEl('div', 'text-[11px] font-semibold text-slate-500', subMeta));
        tr.appendChild(tdName);

        const tdCls = makeTeacherEl('td', 'px-2.5 py-2 text-center font-mono font-extrabold text-slate-900', String(t.total_classes || 0));
        tr.appendChild(tdCls);

        const tdAtt = makeTeacherEl('td', 'px-2.5 py-2 text-center');
        tdAtt.appendChild(makeMetricPill(t.att_summary_issues_classes, 'rose', 'Số lớp thiếu điểm danh hoặc nội dung bài'));
        tr.appendChild(tdAtt);

        const tdLms = makeTeacherEl('td', 'px-2.5 py-2 text-center');
        tdLms.appendChild(makeMetricPill(t.missing_lms_comments_classes, 'rose', `Thiếu NX LMS: ${Number(t.missing_lms_comments_students || 0)} HV`));
        tr.appendChild(tdLms);

        const tdZalo = makeTeacherEl('td', 'px-2.5 py-2 text-center');
        tdZalo.appendChild(makeMetricPill(t.missing_zalo_classes, 'rose', 'Số lớp trễ/thiếu NX Zalo'));
        tr.appendChild(tdZalo);

        const tdBtvn = makeTeacherEl('td', 'px-2.5 py-2 text-center');
        tdBtvn.appendChild(makeMetricPill(t.btvn_ungraded_total, 'amber', 'Bài BTVN Coding chờ chấm', tDelta ? tDelta.btvn_ungraded_total : null));
        tr.appendChild(tdBtvn);

        const tdCp = makeTeacherEl('td', 'px-2.5 py-2 text-center');
        tdCp.appendChild(makeMetricPill(t.checkpoint_ungraded_total, 'rose', 'Bài Checkpoint chờ chấm', tDelta ? tDelta.checkpoint_ungraded_total : null));
        tr.appendChild(tdCp);

        const spckTotal = Number(t.spck_issues_total || 0) + Number(t.s14_missing_letters_total || 0);
        const tdSpck = makeTeacherEl('td', 'px-2.5 py-2 text-center');
        tdSpck.appendChild(makeMetricPill(spckTotal, 'indigo', `SPCK: ${Number(t.spck_missing_uploads_total || 0)} thiếu nộp, ${Number(t.spck_missing_comments_total || 0)} thiếu NX, ${Number(t.s14_missing_letters_total || 0)} thư B14`, tDelta ? tDelta.spck_total : null));
        tr.appendChild(tdSpck);

        const tdTeach = makeTeacherEl('td', 'px-2.5 py-2 text-center');
        tdTeach.appendChild(makeMetricPill(t.teaching_issues_classes, 'indigo', `Teaching: ${Number(t.teaching_spck_tasks_missing_classes || 0)} lớp thiếu NV >B9, ${Number(t.teaching_scores_out_of_sync_classes || 0)} lớp lệch Điểm`, tDelta ? tDelta.teaching_issues_classes : null));
        tr.appendChild(tdTeach);

        const tdAct = makeTeacherEl('td', 'px-3 py-2 text-center');
        const actWrap = makeTeacherEl('div', 'flex items-center justify-center gap-1.5');
        const mailBtn = makeTeacherEl('button', 'table-link', 'Mail');
        mailBtn.type = 'button';
        mailBtn.disabled = !t.has_issues || !t.email_verified_from_lms;
        if (mailBtn.disabled) mailBtn.classList.add('is-disabled');
        mailBtn.title = !t.has_issues
            ? 'Giáo viên đã hoàn thành đủ'
            : (!t.email_verified_from_lms ? 'Chưa có email xác minh trên LMS' : 'Xem trước và gửi Mail nhắc việc qua SMTP');
        mailBtn.onclick = () => openTeacherEmailModal(tkey);

        const zaloBtn = makeTeacherEl('button', 'table-link', 'Zalo');
        zaloBtn.type = 'button';
        zaloBtn.title = 'Copy nội dung nhắc Zalo và lưu dấu mốc đã nhắc';
        zaloBtn.onclick = () => copyTeacherZaloNote(tkey);

        const expBtn = makeTeacherEl('button', 'table-link', teachersExpandedKeys.has(tkey) ? '▴' : '▾');
        expBtn.type = 'button';
        expBtn.setAttribute('aria-label', `Xem chi tiết lớp của ${t.teacher_name || tkey}`);
        expBtn.onclick = () => toggleTeacherExpand(tkey);

        actWrap.appendChild(mailBtn);
        actWrap.appendChild(zaloBtn);
        actWrap.appendChild(expBtn);
        tdAct.appendChild(actWrap);
        tr.appendChild(tdAct);
        tbody.appendChild(tr);

        if (teachersExpandedKeys.has(tkey)) {
            const tClasses = allClasses.filter(c => String(c.main_teacher_key || '') === tkey);
            tbody.appendChild(buildExpandedTeacherClassesRow(tkey, tClasses));
        }
    });
}

function onTeachersFilterChange() {
    renderTeachersReport();
    syncTeachersKpiActiveState();
}

function toggleTeacherExpand(teacherKey) {
    const key = String(teacherKey || '');
    if (!key) return;
    if (teachersExpandedKeys.has(key)) teachersExpandedKeys.delete(key);
    else teachersExpandedKeys.add(key);
    renderTeachersReport();
}

function bindTeachersKpiKeyboardOnce() {
    if (teachersKpiKeyBound) return;
    teachersKpiKeyBound = true;
    const pairs = [
        ['teachers-kpi-card-gv', 'GV'],
        ['teachers-kpi-card-classes', 'CLASSES'],
        ['teachers-kpi-card-ops', 'OPS'],
        ['teachers-kpi-card-btvn', 'GRADING'],
        ['teachers-kpi-card-spck', 'SPCK_TEACHING'],
    ];
    pairs.forEach(([id, kind]) => {
        const el = getTeacherEl(id);
        if (el && typeof el.addEventListener === 'function') {
            el.addEventListener('keydown', evt => {
                if (evt && (evt.key === 'Enter' || evt.key === ' ')) {
                    if (typeof evt.preventDefault === 'function') evt.preventDefault();
                    applyTeachersKpiFilter(kind);
                }
            });
        }
    });
}

async function loadTeachersOverview(options = {}) {
    const seq = ++teachersOverviewRequestSeq;
    loadTeachersZaloCopiedMap();
    bindTeachersKpiKeyboardOnce();
    try {
        const res = await fetch('/api/teachers/overview', { cache: 'no-store' });
        if (!res || !res.ok) return null;
        const data = await res.json();
        if (seq !== teachersOverviewRequestSeq) return null;
        teachersOverviewData = data;
        populateTeacherFilterOptions(data.teachers || []);
        renderTeachersKpis(data);
        renderTeachersSchedule(data.schedule || null);
        renderTeachersWarnings(data.warnings || []);
        renderTeachersSyncBanner(data.active_job || null);
        renderTeachersReport();
        syncTeacherActionButtons();
        syncTeachersKpiActiveState();
        if (data.active_job && data.active_job.id && typeof trackJob === 'function') {
            if (Number(typeof currentJobId !== 'undefined' ? currentJobId : 0) !== Number(data.active_job.id)) {
                trackJob(data.active_job.id);
            }
        }
        return data;
    } catch (_) {
        if (!options || !options.silent) {
            setTeacherText('teachers-updated-at', 'Lỗi tải dữ liệu');
        }
        return null;
    }
}

async function triggerTeachersSync() {
    if (typeof canStartAnotherJob === 'function' && !canStartAnotherJob()) return;
    const btn = getTeacherEl('teachers-sync-btn');
    if (btn) btn.disabled = true;
    try {
        const res = await fetch('/api/teachers/sync', { method: 'POST' });
        const data = await res.json();
        if (!res.ok) {
            const detail = data && data.detail;
            const msg = detail && typeof detail === 'object' ? (detail.message || detail.code) : (detail || 'Không thể bắt đầu cập nhật Báo cáo GV.');
            alert('Lỗi: ' + msg);
            syncTeacherActionButtons();
            return;
        }
        renderTeachersSyncBanner({ progress: 5, message: data.message || 'Đang cập nhật Báo cáo GV...' });
        if (data.job_id && typeof trackJob === 'function') {
            trackJob(data.job_id);
        }
    } catch (_) {
        alert('Lỗi kết nối đến server!');
        syncTeacherActionButtons();
    }
}

async function handleTeacherOpsJobTerminal(job, payload) {
    renderTeachersSyncBanner(null);
    await loadTeachersOverview({ silent: true });
    if (job && (job.status === 'FAILED' || job.status === 'CANCELLED')) {
        alert(job.message || 'Cập nhật Báo cáo GV chưa hoàn tất.');
    }
    return payload;
}

async function copyTeacherZaloNote(teacherKey) {
    const teachers = (teachersOverviewData && teachersOverviewData.teachers) || [];
    const t = teachers.find(item => String(item.teacher_key || '') === String(teacherKey || ''));
    const text = t && t.zalo_reminder_text ? String(t.zalo_reminder_text) : '';
    if (!text) return;
    try {
        if (typeof navigator !== 'undefined' && navigator.clipboard && typeof navigator.clipboard.writeText === 'function') {
            await navigator.clipboard.writeText(text);
            markTeacherZaloCopied(teacherKey);
            renderTeachersReport();
            alert(`Đã copy nội dung nhắc Zalo cho ${t.teacher_name || teacherKey}!`);
        }
    } catch (_) {
        alert('Không thể copy vào clipboard.');
    }
}

function buildFilteredGroupZaloText() {
    const data = teachersOverviewData;
    if (!data || !data.has_snapshot) return '';
    const filters = getTeachersFilterValues();
    const isUnfiltered = !filters.teacherKey && filters.block === 'ALL' && filters.issue === 'ALL' && !filters.onlyIssues && !filters.search;
    if (isUnfiltered && data.group_zalo_reminder_text) {
        return String(data.group_zalo_reminder_text);
    }
    const visibleTeachers = getFilteredTeachersList().filter(t => Boolean(t && t.has_issues));
    const allClasses = Array.isArray(data.classes) ? data.classes : [];
    const timeLabel = data.generated_at ? ` (${formatTeachersTimestamp(data.generated_at)})` : '';
    if (visibleTeachers.length === 0) {
        return `✅ TỔNG HỢP CÔNG VIỆC LMS / TEACHING${timeLabel}: Không có GV tồn đọng trong bộ lọc hiện tại.`;
    }
    const sections = [];
    visibleTeachers.forEach(t => {
        const tkey = String(t.teacher_key || '');
        const tClasses = allClasses.filter(c => String(c.main_teacher_key || '') === tkey && c.has_issues && Array.isArray(c.issue_tags) && c.issue_tags.length > 0);
        if (tClasses.length === 0) return;
        const handle = t.username ? ` (@${t.username})` : '';
        const lines = [`👤 ${t.teacher_name || tkey}${handle} — ${tClasses.length} lớp:`];
        tClasses.forEach(cls => {
            const sessLabel = cls.current_session > 0 ? ` (B${cls.current_session})` : '';
            lines.push(`  • ${cls.class_code || ''}${sessLabel}: ${(cls.issue_tags || []).join(', ')}`);
        });
        sections.push(lines.join('\n'));
    });
    if (sections.length === 0) {
        return `✅ TỔNG HỢP CÔNG VIỆC LMS / TEACHING${timeLabel}: Toàn bộ GV trong bộ lọc đã hoàn thành đủ!`;
    }
    return [
        `📢 TỔNG HỢP CÔNG VIỆC LMS / TEACHING${timeLabel} — ${sections.length} GV cần xử lý:`,
        '',
        ...sections,
        '',
        '👉 MindX LMS: https://lms.mindx.edu.vn/admin/classes',
        '👉 Teaching: https://teachingmindx.top/',
    ].join('\n');
}

async function copyAllTeachersZaloSummary() {
    const text = buildFilteredGroupZaloText();
    if (!text) {
        alert('Chưa có dữ liệu Báo cáo GV để copy.');
        return;
    }
    try {
        if (typeof navigator !== 'undefined' && navigator.clipboard && typeof navigator.clipboard.writeText === 'function') {
            await navigator.clipboard.writeText(text);
            alert('Đã copy bản tổng hợp Zalo cho cả nhóm Giáo viên!');
        }
    } catch (_) {
        alert('Không thể copy vào clipboard.');
    }
}

function renderTeacherEmailPreviewTable(items) {
    const wrap = getTeacherEl('teacher-email-preview-body');
    if (!wrap) return;
    wrap.replaceChildren();
    const table = makeTeacherEl('table', 'w-full text-xs text-left border-collapse');
    const thead = makeTeacherEl('thead', 'bg-slate-900 text-white');
    const hr = makeTeacherEl('tr');
    ['Lớp', 'Buổi', 'Hạng mục cần bổ sung'].forEach(lbl => hr.appendChild(makeTeacherEl('th', 'px-3 py-2 font-extrabold', lbl)));
    thead.appendChild(hr);
    table.appendChild(thead);

    const tbody = makeTeacherEl('tbody', 'divide-y divide-slate-200');
    (Array.isArray(items) ? items : []).forEach(item => {
        const tr = makeTeacherEl('tr');
        tr.appendChild(makeTeacherEl('td', 'px-3 py-2 font-extrabold text-slate-900 whitespace-nowrap', item.class_code || ''));
        tr.appendChild(makeTeacherEl('td', 'px-3 py-2 font-mono font-bold text-slate-700', item.current_session > 0 ? `B${item.current_session}` : '—'));
        const tdTags = makeTeacherEl('td', 'px-3 py-2 text-rose-700 font-semibold', (item.issue_tags || []).join(' · '));
        tr.appendChild(tdTags);
        tbody.appendChild(tr);
    });
    table.appendChild(tbody);
    wrap.appendChild(table);
}

async function openTeacherEmailModal(teacherKey) {
    const modal = getTeacherEl('teacherEmailModal');
    const note = getTeacherEl('teacher-email-status-note');
    const dupWrap = getTeacherEl('teacher-email-duplicate-wrap');
    const dupChk = getTeacherEl('teacher-email-confirm-duplicate');
    const sendBtn = getTeacherEl('teacher-email-send-btn');
    const gmailLink = getTeacherEl('teacher-email-gmail-link');
    if (note) note.classList.add('hidden');
    if (dupWrap) dupWrap.classList.add('hidden');
    if (dupChk) dupChk.checked = false;
    if (gmailLink) gmailLink.classList.add('hidden');

    const snapshotJobId = teachersOverviewData ? teachersOverviewData.snapshot_job_id : null;
    try {
        const res = await fetch('/api/teachers/remind-email/preview', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ teacher_key: teacherKey, snapshot_job_id: snapshotJobId }),
        });
        const data = await res.json();
        if (!res.ok) {
            const detail = data && data.detail;
            const msg = detail && typeof detail === 'object' ? (detail.message || detail.code) : (detail || 'Không tạo được bản xem trước Mail.');
            alert(msg);
            return;
        }
        teachersEmailPreviewState = data;
        setTeacherText('teacher-email-recipient', data.recipient_email || '—');
        setTeacherText('teacher-email-subject', data.subject || '—');
        renderTeacherEmailPreviewTable(data.preview_items || []);
        if (dupWrap) dupWrap.classList.toggle('hidden', !data.duplicate_recent);
        if (gmailLink && data.gmail_compose_url) {
            gmailLink.href = data.gmail_compose_url;
            gmailLink.classList.remove('hidden');
        }
        if (sendBtn) {
            sendBtn.disabled = false;
            sendBtn.textContent = data.smtp_ready ? 'Gửi Mail' : 'Mở Gmail / Xem trước';
        }
        if (modal) modal.classList.remove('hidden');
    } catch (_) {
        alert('Lỗi kết nối khi xem trước Mail.');
    }
}

function closeTeacherEmailModal() {
    const modal = getTeacherEl('teacherEmailModal');
    if (modal) modal.classList.add('hidden');
    teachersEmailPreviewState = null;
}

async function confirmSendTeacherEmail() {
    if (teachersEmailSending || !teachersEmailPreviewState) return;
    const sendBtn = getTeacherEl('teacher-email-send-btn');
    const note = getTeacherEl('teacher-email-status-note');
    const dupChk = getTeacherEl('teacher-email-confirm-duplicate');
    teachersEmailSending = true;
    if (sendBtn) sendBtn.disabled = true;
    try {
        const res = await fetch('/api/teachers/remind-email/send', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                teacher_key: teachersEmailPreviewState.teacher_key,
                snapshot_job_id: teachersEmailPreviewState.snapshot_job_id,
                preview_digest: teachersEmailPreviewState.preview_digest,
                confirm_send: true,
                confirm_duplicate: Boolean(dupChk && dupChk.checked),
            }),
        });
        const data = await res.json();
        if (!res.ok) {
            const detail = data && data.detail;
            const msg = detail && typeof detail === 'object' ? (detail.message || detail.code) : (detail || 'Gửi email thất bại.');
            if (note) {
                note.textContent = msg;
                note.className = 'rounded-lg border border-rose-300 bg-rose-50 text-rose-800 px-3 py-2 font-bold';
            }
            if (detail && detail.code === 'DUPLICATE_EMAIL_SEND') {
                const dupWrap = getTeacherEl('teacher-email-duplicate-wrap');
                if (dupWrap) dupWrap.classList.remove('hidden');
            }
            return;
        }
        if (note) {
            note.textContent = data.message || 'Đã gửi email nhắc việc thành công.';
            note.className = 'rounded-lg border border-emerald-300 bg-emerald-50 text-emerald-800 px-3 py-2 font-bold';
        }
        await loadTeachersOverview({ silent: true });
    } catch (_) {
        if (note) {
            note.textContent = 'Lỗi kết nối khi gửi email.';
            note.className = 'rounded-lg border border-rose-300 bg-rose-50 text-rose-800 px-3 py-2 font-bold';
        }
    } finally {
        teachersEmailSending = false;
        if (sendBtn) sendBtn.disabled = false;
    }
}

function renderTeacherBatchEmailChecklist() {
    const listWrap = getTeacherEl('teacher-batch-email-list');
    const selectBtn = getTeacherEl('teacher-batch-select-all-btn');
    const sendBtn = getTeacherEl('teacher-batch-email-send-btn');
    const dupWrap = getTeacherEl('teacher-batch-email-duplicate-wrap');
    if (!listWrap) return;
    listWrap.replaceChildren();

    const eligible = Array.isArray(teachersBatchAllEligible) ? teachersBatchAllEligible : [];
    const skipped = Array.isArray(teachersBatchSkippedItems) ? teachersBatchSkippedItems : [];
    if (eligible.length === 0 && skipped.length === 0) {
        listWrap.appendChild(
            makeTeacherEl('div', 'px-4 py-4 text-center text-emerald-700 font-bold bg-emerald-50', '✅ Không có giáo viên tồn đọng cần gửi Mail nhắc.')
        );
        if (sendBtn) sendBtn.disabled = true;
        return;
    }

    let anySelectedDuplicate = false;
    eligible.forEach(item => {
        const tkey = String(item.teacher_key || '');
        const checked = teachersBatchSelectedKeys.has(tkey);
        if (checked && item.duplicate_recent) anySelectedDuplicate = true;
        const row = makeTeacherEl('label', 'flex flex-wrap items-center justify-between gap-2 px-3 py-2 hover:bg-slate-50 cursor-pointer');
        const left = makeTeacherEl('div', 'flex items-center gap-2.5 min-w-0');
        const chk = makeTeacherEl('input', 'w-4 h-4 rounded border-slate-400 cursor-pointer');
        chk.type = 'checkbox';
        chk.checked = checked;
        chk.onchange = () => toggleBatchTeacherKey(tkey);
        left.appendChild(chk);

        const info = makeTeacherEl('div', 'min-w-0');
        const nameLine = makeTeacherEl('div', 'flex flex-wrap items-center gap-1.5');
        nameLine.appendChild(makeTeacherEl('span', 'font-extrabold text-slate-900', item.teacher_name || tkey));
        nameLine.appendChild(makeTeacherEl('span', 'px-1.5 py-0.5 rounded bg-rose-50 border border-rose-200 text-rose-700 text-[10px] font-bold', `${Number(item.issue_class_count || 0)} lớp tồn`));
        if (item.reminded_within_24h) {
            nameLine.appendChild(makeTeacherEl('span', 'px-1.5 py-0.5 rounded bg-amber-50 border border-amber-300 text-amber-800 text-[10px] font-bold', `Đã nhắc ${formatTeachersTimestamp(item.last_sent_at)}`));
        }
        info.appendChild(nameLine);
        info.appendChild(makeTeacherEl('div', 'text-[11px] text-slate-500 font-mono truncate', item.recipient_email || '—'));
        left.appendChild(info);
        row.appendChild(left);
        listWrap.appendChild(row);
    });

    skipped.forEach(item => {
        const row = makeTeacherEl('div', 'flex flex-wrap items-center justify-between gap-2 px-3 py-2 bg-slate-50 text-slate-500');
        row.appendChild(makeTeacherEl('span', 'font-bold', item.teacher_name || item.teacher_key || ''));
        row.appendChild(makeTeacherEl('span', 'text-[11px] font-semibold text-amber-700', item.reason || item.code || 'Không đủ điều kiện'));
        listWrap.appendChild(row);
    });

    const selectedCount = teachersBatchSelectedKeys.size;
    const allSelected = eligible.length > 0 && selectedCount === eligible.length;
    if (selectBtn) {
        selectBtn.textContent = allSelected ? 'Bỏ chọn tất cả' : 'Chọn tất cả hợp lệ';
    }
    if (dupWrap) {
        dupWrap.classList.toggle('hidden', !anySelectedDuplicate);
    }
    setTeacherText(
        'teacher-batch-email-summary',
        `Đã chọn ${selectedCount}/${eligible.length} GV hợp lệ`
        + (skipped.length > 0 ? ` · ${skipped.length} GV bỏ qua (thiếu email LMS/không tồn)` : '')
    );
    if (sendBtn) {
        const hasDigest = Boolean(teachersBatchPreviewState && teachersBatchPreviewState.batch_preview_digest && selectedCount > 0);
        sendBtn.disabled = !hasDigest || teachersBatchEmailSending;
        sendBtn.textContent = selectedCount > 0 ? `Gửi Mail (${selectedCount} GV)` : 'Gửi Mail hàng loạt';
    }
}

async function refreshTeacherBatchEmailPreview() {
    const seq = ++teachersBatchEmailSeq;
    teachersBatchPreviewState = null;
    const keys = Array.from(teachersBatchSelectedKeys);
    const sendBtn = getTeacherEl('teacher-batch-email-send-btn');
    const note = getTeacherEl('teacher-batch-email-status-note');
    if (keys.length === 0) {
        renderTeacherBatchEmailChecklist();
        return null;
    }
    if (sendBtn) sendBtn.disabled = true;
    const snapshotJobId = teachersOverviewData ? teachersOverviewData.snapshot_job_id : null;
    try {
        const res = await fetch('/api/teachers/remind-email/batch-preview', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ teacher_keys: keys, snapshot_job_id: snapshotJobId }),
        });
        const data = await res.json();
        if (seq !== teachersBatchEmailSeq) return null;
        if (!res.ok) {
            const detail = data && data.detail;
            const msg = detail && typeof detail === 'object' ? (detail.message || detail.code) : (detail || 'Không xem trước được danh sách gửi hàng loạt.');
            if (note) {
                note.textContent = msg;
                note.className = 'rounded-lg border border-rose-300 bg-rose-50 text-rose-800 px-3 py-2 font-bold';
            }
            renderTeacherBatchEmailChecklist();
            return null;
        }
        teachersBatchPreviewState = data;
        renderTeacherBatchEmailChecklist();
        return data;
    } catch (_) {
        if (seq !== teachersBatchEmailSeq) return null;
        if (note) {
            note.textContent = 'Lỗi kết nối khi xem trước gửi Mail hàng loạt.';
            note.className = 'rounded-lg border border-rose-300 bg-rose-50 text-rose-800 px-3 py-2 font-bold';
        }
        return null;
    }
}

async function openTeacherBatchEmailModal() {
    if (!teachersOverviewData || !teachersOverviewData.has_snapshot) {
        alert('Chưa có dữ liệu Báo cáo GV; hãy bấm Cập nhật trước.');
        return;
    }
    const modal = getTeacherEl('teacherBatchEmailModal');
    const note = getTeacherEl('teacher-batch-email-status-note');
    const resultsWrap = getTeacherEl('teacher-batch-email-results');
    const dupChk = getTeacherEl('teacher-batch-email-confirm-duplicate');
    if (note) note.classList.add('hidden');
    if (resultsWrap) {
        resultsWrap.replaceChildren();
        resultsWrap.classList.add('hidden');
    }
    if (dupChk) dupChk.checked = false;
    if (modal) modal.classList.remove('hidden');

    const seq = ++teachersBatchEmailSeq;
    teachersBatchAllEligible = [];
    teachersBatchSkippedItems = [];
    teachersBatchSelectedKeys = new Set();
    teachersBatchPreviewState = null;
    setTeacherText('teacher-batch-email-summary', 'Đang tải danh sách giáo viên...');

    const snapshotJobId = teachersOverviewData.snapshot_job_id;
    try {
        const res = await fetch('/api/teachers/remind-email/batch-preview', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ snapshot_job_id: snapshotJobId }),
        });
        const data = await res.json();
        if (seq !== teachersBatchEmailSeq) return null;
        if (!res.ok) {
            const detail = data && data.detail;
            const msg = detail && typeof detail === 'object' ? (detail.message || detail.code) : (detail || 'Không tải được danh sách gửi hàng loạt.');
            if (note) {
                note.textContent = msg;
                note.className = 'rounded-lg border border-rose-300 bg-rose-50 text-rose-800 px-3 py-2 font-bold';
            }
            return null;
        }
        teachersBatchAllEligible = Array.isArray(data.eligible_items) ? data.eligible_items : [];
        teachersBatchSkippedItems = Array.isArray(data.skipped_items) ? data.skipped_items : [];
        // Auto-select teachers with issues who were NOT reminded in the last 24h
        teachersBatchAllEligible.forEach(item => {
            if (!item.reminded_within_24h && item.teacher_key) {
                teachersBatchSelectedKeys.add(String(item.teacher_key));
            }
        });
        if (teachersBatchSelectedKeys.size === teachersBatchAllEligible.length && teachersBatchAllEligible.length > 0) {
            teachersBatchPreviewState = data;
            renderTeacherBatchEmailChecklist();
        } else {
            renderTeacherBatchEmailChecklist();
            if (teachersBatchSelectedKeys.size > 0) {
                await refreshTeacherBatchEmailPreview();
            }
        }
        return data;
    } catch (_) {
        if (seq !== teachersBatchEmailSeq) return null;
        if (note) {
            note.textContent = 'Lỗi kết nối khi tải danh sách gửi Mail hàng loạt.';
            note.className = 'rounded-lg border border-rose-300 bg-rose-50 text-rose-800 px-3 py-2 font-bold';
        }
        return null;
    }
}

function closeTeacherBatchEmailModal() {
    ++teachersBatchEmailSeq;
    const modal = getTeacherEl('teacherBatchEmailModal');
    if (modal) modal.classList.add('hidden');
    teachersBatchPreviewState = null;
}

async function toggleBatchTeacherKey(teacherKey) {
    const key = String(teacherKey || '');
    if (!key) return;
    if (teachersBatchSelectedKeys.has(key)) teachersBatchSelectedKeys.delete(key);
    else teachersBatchSelectedKeys.add(key);
    await refreshTeacherBatchEmailPreview();
}

async function toggleBatchTeacherSelectAll() {
    const eligible = Array.isArray(teachersBatchAllEligible) ? teachersBatchAllEligible : [];
    const allSelected = eligible.length > 0 && teachersBatchSelectedKeys.size === eligible.length;
    teachersBatchSelectedKeys = new Set();
    if (!allSelected) {
        eligible.forEach(item => {
            if (item && item.teacher_key) teachersBatchSelectedKeys.add(String(item.teacher_key));
        });
    }
    await refreshTeacherBatchEmailPreview();
}

async function confirmSendTeacherBatchEmail() {
    if (teachersBatchEmailSending || !teachersBatchPreviewState || teachersBatchSelectedKeys.size === 0) return;
    const sendBtn = getTeacherEl('teacher-batch-email-send-btn');
    const note = getTeacherEl('teacher-batch-email-status-note');
    const resultsWrap = getTeacherEl('teacher-batch-email-results');
    const dupChk = getTeacherEl('teacher-batch-email-confirm-duplicate');
    teachersBatchEmailSending = true;
    if (sendBtn) sendBtn.disabled = true;
    try {
        const res = await fetch('/api/teachers/remind-email/batch-send', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                teacher_keys: Array.from(teachersBatchSelectedKeys),
                snapshot_job_id: teachersBatchPreviewState.snapshot_job_id,
                batch_preview_digest: teachersBatchPreviewState.batch_preview_digest,
                confirm_send: true,
                confirm_duplicate: Boolean(dupChk && dupChk.checked),
            }),
        });
        const data = await res.json();
        if (!res.ok) {
            const detail = data && data.detail;
            const msg = detail && typeof detail === 'object' ? (detail.message || detail.code) : (detail || 'Gửi email hàng loạt thất bại.');
            if (note) {
                note.textContent = msg;
                note.className = 'rounded-lg border border-rose-300 bg-rose-50 text-rose-800 px-3 py-2 font-bold';
            }
            return;
        }
        if (note) {
            note.textContent = data.message || 'Đã hoàn tất đợt gửi email nhắc việc.';
            note.className = data.failed_count > 0
                ? 'rounded-lg border border-amber-300 bg-amber-50 text-amber-950 px-3 py-2 font-bold'
                : 'rounded-lg border border-emerald-300 bg-emerald-50 text-emerald-800 px-3 py-2 font-bold';
        }
        if (resultsWrap && Array.isArray(data.results)) {
            resultsWrap.replaceChildren();
            data.results.forEach(item => {
                const st = String(item.status || '');
                const badgeCls = st === 'SENT_SMTP' || st === 'DRY_RUN_PREVIEW'
                    ? 'text-emerald-700'
                    : (st === 'SKIPPED_DUPLICATE' ? 'text-amber-700' : 'text-rose-700');
                const icon = st === 'SENT_SMTP' ? '✓' : (st === 'SKIPPED_DUPLICATE' ? '⏭' : (st === 'FAILED' ? '✕' : 'ℹ'));
                resultsWrap.appendChild(
                    makeTeacherEl('div', `font-semibold ${badgeCls}`, `${icon} ${item.teacher_name || item.teacher_key}: ${item.message || st}`)
                );
            });
            resultsWrap.classList.remove('hidden');
        }
        await loadTeachersOverview({ silent: true });
    } catch (_) {
        if (note) {
            note.textContent = 'Lỗi kết nối khi gửi email hàng loạt.';
            note.className = 'rounded-lg border border-rose-300 bg-rose-50 text-rose-800 px-3 py-2 font-bold';
        }
    } finally {
        teachersBatchEmailSending = false;
        renderTeacherBatchEmailChecklist();
    }
}

function renderTeacherManagerEmailPreviewTable(rows) {
    const wrap = getTeacherEl('teacher-mgr-email-preview-body');
    if (!wrap) return;
    wrap.replaceChildren();
    const list = Array.isArray(rows) ? rows : [];
    if (list.length === 0) {
        wrap.appendChild(
            makeTeacherEl(
                'div',
                'px-4 py-4 text-center text-emerald-700 font-bold bg-emerald-50',
                '✅ 100% giáo viên đã hoàn thành đầy đủ công việc LMS & Teaching.'
            )
        );
        return;
    }
    const table = makeTeacherEl('table', 'w-full text-xs text-left border-collapse');
    const thead = makeTeacherEl('thead', 'bg-slate-900 text-white');
    const hr = makeTeacherEl('tr');
    ['Giáo viên', 'Lớp', 'ĐD/TK', 'NX LMS', 'Zalo', 'BTVN', 'CP', 'SPCK/Teach'].forEach(lbl => {
        hr.appendChild(makeTeacherEl('th', 'px-2.5 py-2 font-extrabold whitespace-nowrap', lbl));
    });
    thead.appendChild(hr);
    table.appendChild(thead);

    const tbody = makeTeacherEl('tbody', 'divide-y divide-slate-200');
    list.forEach(item => {
        const tr = makeTeacherEl('tr', item.urgent ? 'bg-rose-50/70' : '');
        const tdName = makeTeacherEl('td', 'px-2.5 py-2 font-extrabold text-slate-900');
        tdName.appendChild(makeTeacherEl('div', '', item.teacher_name || ''));
        if (Array.isArray(item.issue_class_codes) && item.issue_class_codes.length > 0) {
            tdName.appendChild(
                makeTeacherEl('div', 'text-[10px] font-semibold text-rose-700', item.issue_class_codes.join(', '))
            );
        }
        tr.appendChild(tdName);
        tr.appendChild(makeTeacherEl('td', 'px-2 py-2 text-center font-mono font-bold', String(item.total_classes || 0)));

        const tdAtt = makeTeacherEl('td', 'px-2 py-2 text-center');
        tdAtt.appendChild(makeMetricPill(item.att_summary_issues_classes, 'rose'));
        tr.appendChild(tdAtt);

        const tdLms = makeTeacherEl('td', 'px-2 py-2 text-center');
        tdLms.appendChild(makeMetricPill(item.missing_lms_comments_classes, 'rose'));
        tr.appendChild(tdLms);

        const tdZalo = makeTeacherEl('td', 'px-2 py-2 text-center');
        tdZalo.appendChild(makeMetricPill(item.missing_zalo_classes, 'rose'));
        tr.appendChild(tdZalo);

        const tdBtvn = makeTeacherEl('td', 'px-2 py-2 text-center');
        tdBtvn.appendChild(makeMetricPill(item.btvn_ungraded_total, 'amber'));
        tr.appendChild(tdBtvn);

        const tdCp = makeTeacherEl('td', 'px-2 py-2 text-center');
        tdCp.appendChild(makeMetricPill(item.checkpoint_ungraded_total, 'rose'));
        tr.appendChild(tdCp);

        const tdSpck = makeTeacherEl('td', 'px-2 py-2 text-center');
        tdSpck.appendChild(makeMetricPill(item.spck_teaching_total, 'indigo'));
        tr.appendChild(tdSpck);

        tbody.appendChild(tr);
    });
    table.appendChild(tbody);
    wrap.appendChild(table);
}

async function refreshTeacherManagerEmailPreview() {
    const seq = ++teachersManagerEmailSeq;
    teachersManagerEmailPreviewState = null;
    const modeEl = getTeacherEl('teacher-mgr-email-mode');
    const onlyIssuesEl = getTeacherEl('teacher-mgr-only-issues');
    const note = getTeacherEl('teacher-mgr-email-status-note');
    const dupWrap = getTeacherEl('teacher-mgr-email-duplicate-wrap');
    const dupChk = getTeacherEl('teacher-mgr-email-confirm-duplicate');
    const sendBtn = getTeacherEl('teacher-mgr-email-send-btn');
    const gmailLink = getTeacherEl('teacher-mgr-email-gmail-link');
    if (note) note.classList.add('hidden');
    if (dupWrap) dupWrap.classList.add('hidden');
    if (dupChk) dupChk.checked = false;
    if (gmailLink) gmailLink.classList.add('hidden');

    const recipientMode = modeEl && modeEl.value === 'official' ? 'official' : 'trial';
    const onlyIssues = onlyIssuesEl ? Boolean(onlyIssuesEl.checked) : true;
    const snapshotJobId = teachersOverviewData ? teachersOverviewData.snapshot_job_id : null;
    if (sendBtn) sendBtn.disabled = true;

    try {
        const res = await fetch('/api/teachers/manager-email/preview', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                recipient_mode: recipientMode,
                only_issues: onlyIssues,
                snapshot_job_id: snapshotJobId,
            }),
        });
        const data = await res.json();
        if (seq !== teachersManagerEmailSeq) return null;
        if (!res.ok) {
            const detail = data && data.detail;
            const msg = detail && typeof detail === 'object'
                ? (detail.message || detail.code)
                : (detail || 'Không tạo được bản xem trước Mail Quản lý.');
            if (note) {
                note.textContent = msg;
                note.className = 'rounded-lg border border-rose-300 bg-rose-50 text-rose-800 px-3 py-2 font-bold';
            }
            return null;
        }
        teachersManagerEmailPreviewState = data;
        setTeacherText('teacher-mgr-email-recipients', (data.recipients || []).join(', ') || '—');
        setTeacherText('teacher-mgr-email-subject', data.subject || '—');
        setTeacherText('teacher-mgr-email-attachment', data.filename ? `📎 ${data.filename}` : '—');
        const kpis = data.kpis || {};
        setTeacherText(
            'teacher-mgr-email-summary',
            `Hiển thị ${Number(data.teacher_row_count || 0)} GV · ${Number(data.issue_class_count || 0)} lớp có tồn · `
            + `${Number(kpis.btvn_ungraded_total || 0)} BTVN & ${Number(kpis.checkpoint_ungraded_total || 0)} CP chờ chấm`
            + (data.last_sent_at ? ` · Gửi gần nhất: ${formatTeachersTimestamp(data.last_sent_at)}` : '')
        );
        renderTeacherManagerEmailPreviewTable(data.preview_rows || []);
        if (dupWrap) dupWrap.classList.toggle('hidden', !data.duplicate_recent);
        if (gmailLink && data.gmail_compose_url) {
            gmailLink.href = data.gmail_compose_url;
            gmailLink.classList.remove('hidden');
        }
        if (sendBtn) {
            sendBtn.disabled = false;
            sendBtn.textContent = data.smtp_ready ? 'Gửi Mail Quản lý' : 'Gửi (Chưa cấu hình SMTP)';
        }
        return data;
    } catch (_) {
        if (seq !== teachersManagerEmailSeq) return null;
        if (note) {
            note.textContent = 'Lỗi kết nối khi xem trước Mail Quản lý.';
            note.className = 'rounded-lg border border-rose-300 bg-rose-50 text-rose-800 px-3 py-2 font-bold';
        }
        return null;
    }
}

async function openTeacherManagerEmailModal() {
    if (!teachersOverviewData || !teachersOverviewData.has_snapshot) {
        alert('Chưa có dữ liệu Báo cáo GV; hãy bấm Cập nhật trước.');
        return;
    }
    const modal = getTeacherEl('teacherManagerEmailModal');
    const modeEl = getTeacherEl('teacher-mgr-email-mode');
    if (modeEl) modeEl.value = 'trial';
    if (modal) modal.classList.remove('hidden');
    await refreshTeacherManagerEmailPreview();
}

function closeTeacherManagerEmailModal() {
    ++teachersManagerEmailSeq;
    const modal = getTeacherEl('teacherManagerEmailModal');
    if (modal) modal.classList.add('hidden');
    teachersManagerEmailPreviewState = null;
}

async function confirmSendTeacherManagerEmail() {
    if (teachersManagerEmailSending || !teachersManagerEmailPreviewState) return;
    const sendBtn = getTeacherEl('teacher-mgr-email-send-btn');
    const note = getTeacherEl('teacher-mgr-email-status-note');
    const dupChk = getTeacherEl('teacher-mgr-email-confirm-duplicate');
    teachersManagerEmailSending = true;
    if (sendBtn) sendBtn.disabled = true;
    try {
        const res = await fetch('/api/teachers/manager-email/send', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                recipient_mode: teachersManagerEmailPreviewState.recipient_mode,
                only_issues: teachersManagerEmailPreviewState.only_issues,
                snapshot_job_id: teachersManagerEmailPreviewState.snapshot_job_id,
                preview_digest: teachersManagerEmailPreviewState.preview_digest,
                confirm_send: true,
                confirm_duplicate: Boolean(dupChk && dupChk.checked),
            }),
        });
        const data = await res.json();
        if (!res.ok) {
            const detail = data && data.detail;
            const msg = detail && typeof detail === 'object'
                ? (detail.message || detail.code)
                : (detail || 'Gửi email Quản lý thất bại.');
            if (note) {
                note.textContent = msg;
                note.className = 'rounded-lg border border-rose-300 bg-rose-50 text-rose-800 px-3 py-2 font-bold';
            }
            if (detail && detail.code === 'DUPLICATE_EMAIL_SEND') {
                const dupWrap = getTeacherEl('teacher-mgr-email-duplicate-wrap');
                if (dupWrap) dupWrap.classList.remove('hidden');
            }
            return;
        }
        if (note) {
            note.textContent = data.message || 'Đã gửi báo cáo tổng hợp GV cho Quản lý thành công.';
            note.className = 'rounded-lg border border-emerald-300 bg-emerald-50 text-emerald-800 px-3 py-2 font-bold';
        }
    } catch (_) {
        if (note) {
            note.textContent = 'Lỗi kết nối khi gửi email Quản lý.';
            note.className = 'rounded-lg border border-rose-300 bg-rose-50 text-rose-800 px-3 py-2 font-bold';
        }
    } finally {
        teachersManagerEmailSending = false;
        if (sendBtn) sendBtn.disabled = false;
    }
}
