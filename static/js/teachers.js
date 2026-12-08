let teachersOverviewData = null;
let teachersViewMode = 'teacher';
let teachersExpandedKeys = new Set();
let teachersEmailPreviewState = null;
let teachersEmailSending = false;
let teachersOverviewRequestSeq = 0;
let teachersManagerEmailPreviewState = null;
let teachersManagerEmailSending = false;
let teachersManagerEmailSeq = 0;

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

function syncTeacherActionButtons() {
    const busy = Boolean(
        (typeof currentJobActive !== 'undefined' && currentJobActive)
        || (typeof isWorkflowActive === 'function' && isWorkflowActive())
    );
    const btn = getTeacherEl('teachers-sync-btn');
    if (btn) {
        btn.disabled = busy;
        btn.title = busy
            ? 'Đang có tác vụ khác hoạt động.'
            : 'Quét mới toàn bộ công việc Giáo viên từ MindX LMS và Teaching';
    }
    const mgrBtn = getTeacherEl('teachers-manager-email-btn');
    if (mgrBtn) {
        const hasSnapshot = Boolean(teachersOverviewData && teachersOverviewData.has_snapshot);
        mgrBtn.disabled = !hasSnapshot;
        mgrBtn.title = hasSnapshot
            ? 'Xem trước và gửi Mail báo cáo tổng hợp công việc GV về Quản lý'
            : 'Hãy bấm Cập nhật để có dữ liệu trước khi gửi Mail Quản lý.';
    }
}

function setTeachersViewMode(mode) {
    teachersViewMode = mode === 'class' ? 'class' : 'teacher';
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
    if (issue === 'ATT_SUM') return Number(row.att_summary_issues_classes || 0) > 0;
    if (issue === 'NX_LMS') return Number(row.missing_lms_comments_classes || 0) > 0;
    if (issue === 'ZALO') return Number(row.missing_zalo_classes || 0) > 0;
    if (issue === 'BTVN') return Number(row.btvn_ungraded_total || 0) > 0;
    if (issue === 'CP') return Number(row.checkpoint_ungraded_total || 0) > 0;
    if (issue === 'SPCK') return (Number(row.spck_issues_total || 0) + Number(row.s14_missing_letters_total || 0)) > 0;
    if (issue === 'TEACHING') return Number(row.teaching_issues_classes || 0) > 0;
    return true;
}

function classMatchesIssueFilter(cls, issue) {
    if (issue === 'ALL') return true;
    if (issue === 'ATT_SUM') return Boolean(cls.att_or_summary_issue);
    if (issue === 'NX_LMS') return (Number(cls.missing_lms_comments_count || 0) + Number(cls.outer_only_comments_count || 0)) > 0;
    if (issue === 'ZALO') return cls.zalo_status === 'LATE_OR_MISSING';
    if (issue === 'BTVN') return Number(cls.btvn_ungraded_count || 0) > 0;
    if (issue === 'CP') return Number(cls.checkpoint_ungraded_count || 0) > 0;
    if (issue === 'SPCK') return (Number(cls.spck_missing_upload_count || 0) + Number(cls.spck_missing_comment_count || 0) + Number(cls.s14_missing_letter_count || 0)) > 0;
    if (issue === 'TEACHING') {
        return ['MISSING_PROJECT', 'INCOMPLETE_TASKS', 'NEEDS_STUDENT_ASSIGN'].includes(String(cls.teaching_spck_status || ''))
            || String(cls.teaching_scores_status || '') === 'OUT_OF_SYNC';
    }
    return true;
}

function makeMetricPill(count, tone, tooltip = '') {
    const n = Number(count || 0);
    if (n <= 0) {
        return makeTeacherEl('span', 'teacher-pill teacher-pill--ok', '—');
    }
    const cls = tone === 'amber'
        ? 'teacher-pill teacher-pill--amber'
        : (tone === 'indigo' ? 'teacher-pill teacher-pill--indigo' : 'teacher-pill teacher-pill--rose');
    const pill = makeTeacherEl('span', cls, String(n));
    if (tooltip) pill.title = tooltip;
    return pill;
}

function renderTeachersKpis(data) {
    const kpis = (data && data.kpis) || {};
    setTeacherText('teachers-kpi-gv', Number(kpis.total_teachers || 0));
    setTeacherText('teachers-kpi-gv-sub', `${Number(kpis.teachers_with_issues || 0)} GV có tồn`);
    setTeacherText('teachers-kpi-classes', Number(kpis.total_classes || 0));
    setTeacherText('teachers-kpi-classes-sub', `Coding ${Number(kpis.coding_classes || 0)} · Robotics ${Number(kpis.robotics_classes || 0)}`);
    const opsTotal = Number(kpis.att_summary_issues || 0) + Number(kpis.lms_comment_issues || 0) + Number(kpis.zalo_issues || 0);
    setTeacherText('teachers-kpi-ops', opsTotal);
    setTeacherText('teachers-kpi-ops-sub', `ĐD/TK ${Number(kpis.att_summary_issues || 0)} · LMS ${Number(kpis.lms_comment_issues || 0)} · Zalo ${Number(kpis.zalo_issues || 0)}`);
    const btvnTotal = Number(kpis.btvn_ungraded_total || 0) + Number(kpis.checkpoint_ungraded_total || 0);
    setTeacherText('teachers-kpi-btvn', btvnTotal);
    setTeacherText('teachers-kpi-btvn-sub', `BTVN ${Number(kpis.btvn_ungraded_total || 0)} · CP ${Number(kpis.checkpoint_ungraded_total || 0)}`);
    const spckTeach = Number(kpis.spck_issues_total || 0) + Number(kpis.s14_letter_issues_total || 0)
        + Number(kpis.teaching_spck_tasks_issues || 0) + Number(kpis.teaching_scores_sync_issues || 0);
    setTeacherText('teachers-kpi-spck', spckTeach);
    setTeacherText(
        'teachers-kpi-spck-sub',
        `SPCK ${Number(kpis.spck_issues_total || 0)} · >B9 ${Number(kpis.teaching_spck_tasks_issues || 0)} · Điểm ${Number(kpis.teaching_scores_sync_issues || 0)}`
    );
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

function buildTeacherHeaderRow(mode) {
    const tr = makeTeacherEl('tr');
    const cols = mode === 'class'
        ? [
            ['Lớp & GV chính', 'px-3 py-2.5'],
            ['Buổi', 'px-2.5 py-2.5 text-center'],
            ['ĐD / TK', 'px-2.5 py-2.5 text-center'],
            ['NX LMS', 'px-2.5 py-2.5 text-center'],
            ['Zalo', 'px-2.5 py-2.5 text-center'],
            ['BTVN', 'px-2.5 py-2.5 text-center'],
            ['CP', 'px-2.5 py-2.5 text-center'],
            ['SPCK', 'px-2.5 py-2.5 text-center'],
            ['Teaching', 'px-2.5 py-2.5 text-center'],
            ['Mở nhanh', 'px-3 py-2.5 text-center'],
        ]
        : [
            ['Giáo viên', 'px-3 py-2.5'],
            ['Lớp', 'px-2.5 py-2.5 text-center'],
            ['ĐD / TK', 'px-2.5 py-2.5 text-center'],
            ['NX LMS', 'px-2.5 py-2.5 text-center'],
            ['Zalo', 'px-2.5 py-2.5 text-center'],
            ['BTVN', 'px-2.5 py-2.5 text-center'],
            ['CP', 'px-2.5 py-2.5 text-center'],
            ['SPCK', 'px-2.5 py-2.5 text-center'],
            ['Teaching', 'px-2.5 py-2.5 text-center'],
            ['Nhắc việc', 'px-3 py-2.5 text-center'],
        ];
    cols.forEach(([label, cls]) => tr.appendChild(makeTeacherEl('th', cls, label)));
    return tr;
}

function buildExpandedTeacherClassesRow(teacherKey, classesList) {
    const tr = makeTeacherEl('tr', 'teachers-detail-row');
    const td = makeTeacherEl('td', 'px-4 py-2.5 bg-slate-50/95');
    td.colSpan = 10;
    const wrap = makeTeacherEl('div', 'space-y-1.5');
    classesList.forEach(cls => {
        const line = makeTeacherEl('div', 'flex flex-wrap items-center justify-between gap-2 rounded-lg border border-slate-200 bg-white px-3 py-1.5');
        const left = makeTeacherEl('div', 'flex flex-wrap items-center gap-2');
        left.appendChild(makeTeacherEl('span', 'font-extrabold text-slate-900', cls.class_code || ''));
        left.appendChild(makeTeacherEl('span', 'px-1.5 py-0.5 rounded bg-slate-100 border border-slate-300 font-mono text-[10px] font-bold text-slate-700', cls.current_session > 0 ? `B${cls.current_session}` : '—'));
        if (cls.substitute_latest_session && cls.latest_session_teacher) {
            left.appendChild(makeTeacherEl('span', 'px-1.5 py-0.5 rounded bg-sky-50 border border-sky-300 text-[10px] font-bold text-sky-800', `Dạy thay: ${cls.latest_session_teacher}`));
        }
        const tags = Array.isArray(cls.issue_tags) ? cls.issue_tags : [];
        if (tags.length === 0) {
            left.appendChild(makeTeacherEl('span', 'text-emerald-700 font-bold text-[11px]', '✓ Đủ'));
        } else {
            tags.forEach(tag => {
                left.appendChild(makeTeacherEl('span', 'px-1.5 py-0.5 rounded bg-rose-50 border border-rose-200 text-rose-700 font-bold text-[11px]', tag));
            });
        }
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
        return;
    }

    const allClasses = Array.isArray(data.classes) ? data.classes : [];
    const allTeachers = Array.isArray(data.teachers) ? data.teachers : [];

    if (teachersViewMode === 'class') {
        setTeacherText('teachers-table-title', 'Chi tiết công việc theo Lớp');
        const filteredClasses = allClasses.filter(cls => {
            if (filters.teacherKey && String(cls.main_teacher_key || '') !== filters.teacherKey) return false;
            if (filters.block !== 'ALL' && String(cls.block || '').toUpperCase() !== filters.block) return false;
            if (filters.onlyIssues && !cls.has_issues) return false;
            if (!classMatchesIssueFilter(cls, filters.issue)) return false;
            if (filters.search) {
                const hay = `${cls.class_code || ''} ${cls.main_teacher_name || ''} ${cls.main_teacher_username || ''}`.toLowerCase();
                if (!hay.includes(filters.search)) return false;
            }
            return true;
        });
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
            tdInfo.appendChild(makeTeacherEl('div', 'font-extrabold text-slate-900', cls.class_code || ''));
            const sub = makeTeacherEl('div', 'text-[11px] font-semibold text-slate-600', `${cls.main_teacher_name || '—'} · ${cls.block || ''}`);
            tdInfo.appendChild(sub);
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
    const filteredTeachers = allTeachers.filter(t => {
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
    setTeacherText('teachers-table-count', `${filteredTeachers.length} GV`);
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
        const tr = makeTeacherEl('tr');

        const tdName = makeTeacherEl('td', 'px-3 py-2');
        const nameRow = makeTeacherEl('div', 'flex items-center gap-1.5');
        nameRow.appendChild(makeTeacherEl('span', 'font-extrabold text-slate-900', t.teacher_name || tkey));
        if (t.last_reminded_at) {
            nameRow.appendChild(makeTeacherEl('span', 'px-1.5 py-0.5 rounded bg-emerald-50 border border-emerald-300 text-emerald-800 text-[10px] font-bold', `✓ ${formatTeachersTimestamp(t.last_reminded_at)}`));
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
        tdBtvn.appendChild(makeMetricPill(t.btvn_ungraded_total, 'amber', 'Bài BTVN Coding chờ chấm'));
        tr.appendChild(tdBtvn);

        const tdCp = makeTeacherEl('td', 'px-2.5 py-2 text-center');
        tdCp.appendChild(makeMetricPill(t.checkpoint_ungraded_total, 'rose', 'Bài Checkpoint chờ chấm'));
        tr.appendChild(tdCp);

        const spckTotal = Number(t.spck_issues_total || 0) + Number(t.s14_missing_letters_total || 0);
        const tdSpck = makeTeacherEl('td', 'px-2.5 py-2 text-center');
        tdSpck.appendChild(makeMetricPill(spckTotal, 'indigo', `SPCK: ${Number(t.spck_missing_uploads_total || 0)} thiếu nộp, ${Number(t.spck_missing_comments_total || 0)} thiếu NX, ${Number(t.s14_missing_letters_total || 0)} thư B14`));
        tr.appendChild(tdSpck);

        const tdTeach = makeTeacherEl('td', 'px-2.5 py-2 text-center');
        tdTeach.appendChild(makeMetricPill(t.teaching_issues_classes, 'indigo', `Teaching: ${Number(t.teaching_spck_tasks_missing_classes || 0)} lớp thiếu NV >B9, ${Number(t.teaching_scores_out_of_sync_classes || 0)} lớp lệch Điểm`));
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
        zaloBtn.title = 'Copy nội dung nhắc Zalo (tự động gửi Zalo sẽ làm ở bước sau)';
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
}

function toggleTeacherExpand(teacherKey) {
    const key = String(teacherKey || '');
    if (!key) return;
    if (teachersExpandedKeys.has(key)) teachersExpandedKeys.delete(key);
    else teachersExpandedKeys.add(key);
    renderTeachersReport();
}

async function loadTeachersOverview(options = {}) {
    const seq = ++teachersOverviewRequestSeq;
    try {
        const res = await fetch('/api/teachers/overview', { cache: 'no-store' });
        if (!res || !res.ok) return null;
        const data = await res.json();
        if (seq !== teachersOverviewRequestSeq) return null;
        teachersOverviewData = data;
        populateTeacherFilterOptions(data.teachers || []);
        renderTeachersKpis(data);
        renderTeachersSyncBanner(data.active_job || null);
        renderTeachersReport();
        syncTeacherActionButtons();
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
            alert(`Đã copy nội dung nhắc Zalo cho ${t.teacher_name || teacherKey}!`);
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
