const fs = require('fs');
const path = require('path');
const vm = require('vm');

const indexPath = 'templates/index.html';
const indexHtml = fs.readFileSync(indexPath, 'utf8');
const versionedScriptSources = [...indexHtml.matchAll(/<script\s+src="([^"]+)"\s*><\/script>/g)]
  .map(match => match[1])
  .filter(src => src.startsWith('/static/js/'));
const scriptSources = versionedScriptSources.map(src => src.split('?')[0]);

const expectedOrder = [
  '/static/js/tailwind-config.js',
  '/static/js/state.js',
  '/static/js/groups.js',
  '/static/js/jobs.js',
  '/static/js/googleform.js',
  '/static/js/lms.js',
  '/static/js/modals.js',
  '/static/js/today.js',
  '/static/js/teachers.js',
];
if (JSON.stringify(scriptSources) !== JSON.stringify(expectedOrder)) {
  throw new Error(`Unexpected local script order: ${JSON.stringify(scriptSources)}`);
}
if (/<script>([\s\S]*?)<\/script>/.test(indexHtml)) {
  throw new Error('Inline JavaScript is not allowed after Phase 3.3 modularization');
}

let combinedSource = '';
const scriptSourceByPath = new Map();
for (const src of versionedScriptSources) {
  if (!src.includes('?v={{ asset_version }}')) {
    throw new Error(`Local script is missing cache-busting version: ${src}`);
  }
  const filePath = src.split('?')[0].replace(/^\//, '').replaceAll('/', path.sep);
  if (!fs.existsSync(filePath)) throw new Error(`Missing script: ${filePath}`);
  const source = fs.readFileSync(filePath, 'utf8');
  new Function(source);
  scriptSourceByPath.set(src.split('?')[0], source);
  combinedSource += `\n${source}`;
}

const templateFiles = [indexPath, ...fs.readdirSync('templates/partials')
  .filter(name => name.endsWith('.html'))
  .map(name => path.join('templates/partials', name))];
const templates = templateFiles.map(file => fs.readFileSync(file, 'utf8')).join('\n');
const requiredIds = [
  'header-title', 'status-text', 'results-table', 'searchInput',
  'zalo-preflight', 'zalo-preflight-status', 'zalo-preflight-checks',
  'zalo-dashboard-plan-brief', 'tab-specs', 'btn-specs', 'specs-evidence-table-body',
  'zalo-review-queue', 'zalo-review-queue-items',
  'paste-area', 'ocr-results-table', 'mapping-table', 'form-history-table',
  'groups-table-body', 'ignored-groups-table-body', 'full-log-terminal',
  'bcnb-zalo-gaps-summary', 'bcnb-zalo-gaps-stale', 'bcnb-zalo-gaps-table-body',
  'job-timeline', 'lmsModal', 'lmsFileInput', 'image-modal', 'modal-image',
  'btn-copy-reminders', 'btnCopyLmsMissing', 'btn-rescan-failed',
  'lmsSelectedTickCount', 'btnToggleAllLmsTick',
  'lms-student-class-codes', 'btnFetchLmsStudents',
  'btn-export-weekly-csv', 'history-week-select', 'history-job-select',
  'btn-load-weekly-history', 'weekly-history-status-badge',
  'count-late', 'btn-discover', 'btn-scan', 'btn-lms-run',
  'btn-discover-label', 'btn-scan-label', 'btn-discover-only', 'btn-force-full-scan',
  'workflow-progress-banner', 'workflow-step-pills', 'workflow-progress-text',
  'btn-workflow-copy-lms-overdue', 'btn-workflow-cancel',
  'dashboard-compact-strip', 'dashboard-preflight-pill',
  'dashboard-plan-strip-text', 'dashboard-progress-strip-text',
  'dashboard-preflight-drawer', 'dashboard-preflight-drawer-checks',
  'dashboard-advanced-panel', 'btn-toggle-dashboard-advanced', 'dashboard-mode-lms-badge',
  'btn-today', 'tab-today',
  'today-kpi-total', 'today-kpi-total-label', 'today-kpi-zalo', 'today-kpi-lms', 'today-kpi-spck', 'today-kpi-bcnb',
  'today-scope-week-btn', 'today-scope-date-btn', 'today-date-controls',
  'today-date-input', 'today-reset-date-btn', 'today-refresh-overview-btn',
  'today-mode-badge', 'today-snapshot-badge', 'today-sync-banner', 'today-skip-completed-checkbox',
  'today-skip-completed-label', 'today-sync-bcnb-label',
  'today-check-live-btn', 'today-sync-bcnb-btn', 'today-sync-selected-btn', 'today-copy-reminders-btn',
  'today-search-input', 'today-spck-panel', 'today-spck-cards',
  'today-table-title', 'today-results-table', 'today-results-tbody', 'today-select-all',
  'btn-teachers', 'tab-teachers',
  'teachers-kpi-gv', 'teachers-kpi-classes', 'teachers-kpi-ops', 'teachers-kpi-btvn', 'teachers-kpi-spck',
  'teachers-kpi-card-gv', 'teachers-kpi-card-classes', 'teachers-kpi-card-ops', 'teachers-kpi-card-btvn', 'teachers-kpi-card-spck',
  'teachers-kpi-gv-delta', 'teachers-kpi-ops-delta', 'teachers-kpi-btvn-delta', 'teachers-kpi-spck-delta',
  'teachers-view-gv-btn', 'teachers-view-class-btn',
  'teachers-filter-teacher', 'teachers-filter-block', 'teachers-filter-issue',
  'teachers-only-issues-checkbox', 'teachers-search-input',
  'teachers-toggle-expand-all-btn', 'teachers-legend-btn', 'teachers-legend-panel',
  'teachers-schedule-btn', 'teachers-schedule-panel', 'teachers-schedule-enabled',
  'teachers-schedule-times-input', 'teachers-schedule-save-btn', 'teachers-schedule-status',
  'teachers-warnings-banner', 'teachers-warnings-summary', 'teachers-warnings-toggle-btn', 'teachers-warnings-list',
  'teachers-updated-at', 'teachers-copy-group-zalo-btn', 'teachers-batch-email-btn',
  'teachers-manager-email-btn', 'teachers-sync-btn', 'teachers-sync-banner',
  'teachers-table', 'teachers-thead', 'teachers-tbody',
  'teacherEmailModal', 'teacher-email-recipient', 'teacher-email-subject',
  'teacher-email-preview-body', 'teacher-email-duplicate-wrap',
  'teacher-email-confirm-duplicate', 'teacher-email-status-note', 'teacher-email-send-btn',
  'teacherManagerEmailModal', 'teacher-mgr-email-mode', 'teacher-mgr-only-issues',
  'teacher-mgr-email-recipients', 'teacher-mgr-email-subject', 'teacher-mgr-email-attachment',
  'teacher-mgr-email-summary', 'teacher-mgr-email-preview-body',
  'teacher-mgr-email-duplicate-wrap', 'teacher-mgr-email-confirm-duplicate',
  'teacher-mgr-email-status-note', 'teacher-mgr-email-send-btn',
  'teacherBatchEmailModal', 'teacher-batch-email-summary', 'teacher-batch-select-all-btn',
  'teacher-batch-email-list', 'teacher-batch-email-duplicate-wrap', 'teacher-batch-email-confirm-duplicate',
  'teacher-batch-email-status-note', 'teacher-batch-email-results', 'teacher-batch-email-send-btn',
];
for (const id of requiredIds) {
  if (!new RegExp(`id=["']${id}["']`).test(templates)) {
    throw new Error(`Missing DOM contract id: ${id}`);
  }
}

const dashboardHtml = fs.readFileSync('templates/partials/dashboard.html', 'utf8');
const specsHtml = fs.readFileSync('templates/partials/specs.html', 'utf8');
const appCssSource = fs.readFileSync('static/css/app.css', 'utf8');
if (/id=["']zalo-preflight["']/.test(dashboardHtml) || !/id=["']zalo-preflight["']/.test(specsHtml)) {
  throw new Error('zalo-preflight banner must reside in templates/partials/specs.html, not dashboard.html');
}
if (!/class="data-panel glass-panel shrink-0/.test(dashboardHtml) || !appCssSource.includes('#tab-dashboard .table-scroll')) {
  throw new Error('Dashboard data-panel must not shrink into a constrained inner scrollbox');
}
if (!dashboardHtml.includes('dashboard-results-table') || !dashboardHtml.includes('<colgroup>')) {
  throw new Error('Dashboard results table must declare dashboard-results-table and <colgroup> proportions');
}

const handlerNames = new Set();
const ignoredCallKeywords = new Set(['if', 'for', 'while', 'switch', 'catch']);
for (const attribute of templates.matchAll(/on(?:click|keyup|change)="([^"]+)"/g)) {
  for (const call of attribute[1].matchAll(/(?<![.\w$])([A-Za-z_$][\w$]*)\s*\(/g)) {
    if (!ignoredCallKeywords.has(call[1])) handlerNames.add(call[1]);
  }
}
for (const name of handlerNames) {
  if (!new RegExp(`(?:async\\s+)?function\\s+${name}\\s*\\(`).test(combinedSource)) {
    throw new Error(`Missing global handler function: ${name}`);
  }
}

if (indexHtml.split(/\r?\n/).length > 120) {
  throw new Error('templates/index.html exceeded the Phase 3.3 facade budget');
}

const jobsSource = scriptSourceByPath.get('/static/js/jobs.js') || '';
const googleformSource = scriptSourceByPath.get('/static/js/googleform.js') || '';
const teachersSource = scriptSourceByPath.get('/static/js/teachers.js') || '';
if (/setInterval\s*\(\s*updateDashboardData/.test(jobsSource)) {
  throw new Error('Job polling must not use an always-on setInterval');
}
if (/setInterval\s*\(/.test(teachersSource)) {
  throw new Error('teachers.js must use manual refresh only (zero setInterval)');
}
for (const contract of [
  ['stopJobPolling', jobsSource],
  ['scheduleJobPolling', jobsSource],
  ['formatGoogleFormTerminalMessage', jobsSource],
  ['errorMessage.textContent', googleformSource],
  ['if (!res.ok', googleformSource],
  ['data.detail', googleformSource],
]) {
  if (!contract[1].includes(contract[0])) {
    throw new Error(`Missing Google Form frontend regression contract: ${contract[0]}`);
  }
}

function assertFrontend(condition, message) {
  if (!condition) throw new Error(message);
}

function createFakeElement(id = '') {
  const classes = new Set();
  return {
    id,
    children: [],
    className: '',
    disabled: false,
    hidden: false,
    innerHTML: '',
    innerText: '',
    textContent: '',
    value: '',
    scrollHeight: 0,
    clientHeight: 0,
    scrollTop: 0,
    classList: {
      add: (...names) => names.forEach(name => classes.add(name)),
      remove: (...names) => names.forEach(name => classes.delete(name)),
      contains: name => classes.has(name),
      toggle: (name, force) => {
        const enabled = force === undefined ? !classes.has(name) : Boolean(force);
        if (enabled) classes.add(name);
        else classes.delete(name);
        return enabled;
      },
    },
    addEventListener: () => {},
    get firstChild() {
      return this.children[0] || null;
    },
    appendChild(child) {
      if (child && child.id === 'fragment' && Array.isArray(child.children)) {
        this.children.push(...child.children);
        child.children = [];
        return child;
      }
      this.children.push(child);
      return child;
    },
    append(...children) {
      for (const child of children) {
        this.appendChild(child);
      }
    },
    replaceChildren(...children) {
      this.children = [];
      for (const child of children) {
        this.appendChild(child);
      }
    },
    removeChild(child) {
      const idx = this.children.indexOf(child);
      if (idx >= 0) this.children.splice(idx, 1);
      return child;
    },
    setAttribute: () => {},
  };
}

function createFrontendHarness(fetchImpl) {
  const elements = new Map();
  const timers = new Map();
  const alerts = [];
  const clipboardWrites = [];
  let nextTimerId = 1;
  let nextUuidId = 0;
  const sessionStore = new Map();
  const sessionStorage = {
    getItem: key => (sessionStore.has(String(key)) ? sessionStore.get(String(key)) : null),
    setItem: (key, value) => sessionStore.set(String(key), String(value)),
    removeItem: key => sessionStore.delete(String(key)),
    clear: () => sessionStore.clear(),
  };
  function collectByClassName(root, className, out = []) {
    if (!root) return out;
    const rawClass = String(root.className || '');
    const classTokens = rawClass.split(/\s+/).filter(Boolean);
    if (classTokens.includes(className) || (root.classList && root.classList.contains(className))) {
      out.push(root);
    }
    if (Array.isArray(root.children)) {
      for (const child of root.children) {
        collectByClassName(child, className, out);
      }
    }
    return out;
  }
  const document = {
    getElementById(id) {
      if (!elements.has(id)) elements.set(id, createFakeElement(id));
      return elements.get(id);
    },
    querySelector(selector) {
      return selector === '.action-button--scan'
        ? this.getElementById('scan-button')
        : null;
    },
    querySelectorAll(selector) {
      if (typeof selector === 'string' && selector.startsWith('.')) {
        const className = selector.slice(1).trim();
        const found = [];
        for (const el of elements.values()) {
          collectByClassName(el, className, found);
        }
        return found;
      }
      return [];
    },
    createElement: tag => createFakeElement(tag),
    createDocumentFragment: () => createFakeElement('fragment'),
  };
  const context = vm.createContext({
    document,
    sessionStorage,
    fetch: fetchImpl,
    alert: message => alerts.push(String(message)),
    confirm: () => true,
    navigator: {
      clipboard: {
        writeText: text => {
          clipboardWrites.push(String(text));
          return Promise.resolve();
        },
      },
    },
    crypto: {
      randomUUID: () => {
        nextUuidId += 1;
        return nextUuidId === 1 ? 'frontend-test-uuid' : `frontend-test-uuid-${nextUuidId}`;
      },
    },
    FileReader: function FileReader() {},
    console,
    setTimeout(callback, delay) {
      const id = nextTimerId++;
      timers.set(id, { callback, delay });
      return id;
    },
    clearTimeout(id) {
      timers.delete(id);
    },
  });
  context.window = context;
  context.fetchGoogleFormHistory = () => Promise.resolve();
  return { context, elements, timers, alerts, clipboardWrites };
}

async function flushAsyncWork() {
  for (let index = 0; index < 4; index += 1) {
    await new Promise(resolve => setImmediate(resolve));
  }
}

async function checkJobPollingAndTerminalDetails() {
  const jobResponses = [
    {
      id: 901,
      job_type: 'GOOGLEFORM_SUBMIT',
      status: 'RUNNING',
      message: 'Đang xử lý',
      retryable: true,
      cancel_allowed: true,
      attempt: 1,
    },
    {
      id: 901,
      job_type: 'GOOGLEFORM_SUBMIT',
      status: 'PARTIAL_SUCCESS',
      message: 'Hoàn tất: 1 thành công, 2 thất bại.',
      retryable: true,
      cancel_allowed: false,
      attempt: 1,
      results: {
        kind: 'googleform_submit',
        outcomes: [
          { name: 'Học viên A', class_code: 'PTI10', success: true },
          { name: 'Học viên B', class_code: 'PTI10', success: false, error: 'Radio chưa được chọn.' },
          { name: 'Học viên C', class_code: 'PTI10', success: false, error: 'Không tìm thấy lớp.' },
        ],
      },
    },
  ];
  const requests = [];
  const harness = createFrontendHarness(async url => {
    requests.push(url);
    if (url === '/api/logs') return { ok: true, json: async () => ({ logs: [] }) };
    if (url.startsWith('/api/jobs/')) {
      return { ok: true, status: 200, json: async () => jobResponses.shift() };
    }
    if (url === '/api/jobs/latest') {
      return { ok: true, status: 200, json: async () => jobResponses.shift() };
    }
    throw new Error(`Unexpected request in polling harness: ${url}`);
  });
  vm.runInContext(scriptSourceByPath.get('/static/js/state.js'), harness.context);
  vm.runInContext(jobsSource, harness.context);
  await flushAsyncWork();

  assertFrontend(requests[0] === '/api/jobs/latest', 'Reload must inspect the latest job once');
  assertFrontend(
    vm.runInContext('currentJobActive', harness.context) === true,
    'Reload must restore an active job',
  );
  assertFrontend(harness.timers.size === 1, 'Active job must schedule exactly one poll');
  const scheduledPoll = [...harness.timers.entries()][0];
  assertFrontend(scheduledPoll[1].delay === 3000, 'Active job poll interval must be 3 seconds');
  harness.timers.delete(scheduledPoll[0]);
  await scheduledPoll[1].callback();
  await flushAsyncWork();

  assertFrontend(
    vm.runInContext('currentJobActive', harness.context) === false,
    'Terminal job must clear active state',
  );
  assertFrontend(harness.timers.size === 0, 'Terminal job must stop polling immediately');
  const terminalAlert = harness.alerts.at(-1) || '';
  assertFrontend(terminalAlert.includes('Học viên B (PTI10): Radio chưa được chọn.'), 'Terminal alert must show the first student error');
  assertFrontend(terminalAlert.includes('Học viên C (PTI10): Không tìm thấy lớp.'), 'Terminal alert must show every student error');
  assertFrontend(
    harness.elements.get('status-text').textContent.includes('Học viên B'),
    'Terminal status must persist student error details',
  );
  assertFrontend(
    !harness.elements.get('job-retry-button').classList.contains('hidden'),
    'Partial Google Form job must offer retry',
  );

  vm.runInContext("renderJobControls({id: 902, job_type: 'GOOGLEFORM_SUBMIT', status: 'SUCCESS', retryable: true, cancel_allowed: false})", harness.context);
  assertFrontend(
    harness.elements.get('job-retry-button').classList.contains('hidden'),
    'Successful Google Form job must not offer retry',
  );
  vm.runInContext("renderJobControls({id: 903, job_type: 'GOOGLEFORM_SUBMIT', status: 'CANCELLED', retryable: true, cancel_allowed: false})", harness.context);
  assertFrontend(
    harness.elements.get('job-retry-button').classList.contains('hidden'),
    'Cancelled Google Form job must not offer retry',
  );
  vm.runInContext("renderJobControls({id: 904, job_type: 'LMS_AUTOMATION', status: 'SUCCESS', retryable: true, cancel_allowed: false})", harness.context);
  assertFrontend(
    !harness.elements.get('job-retry-button').classList.contains('hidden'),
    'Retry restriction must remain scoped to Google Form jobs',
  );
  vm.runInContext("renderJobControls({id: 905, job_type: 'ZALO_DISCOVERY', status: 'FAILED', execution_mode: 'dry-run', retryable: true, cancel_allowed: false})", harness.context);
  assertFrontend(
    harness.elements.get('runtime-mode-badge').textContent === 'Dò tìm · chỉ đọc',
    'Discovery job must show its read-only mode',
  );
  vm.runInContext("renderJobControls({id: 906, job_type: 'ZALO_SCAN', status: 'SUCCESS', mutates_external: true, retryable: false, cancel_allowed: false})", harness.context);
  assertFrontend(
    harness.elements.get('runtime-mode-badge').textContent === 'Production',
    'A mutating job without an exposed mode must still show production',
  );
}

async function checkGoogleFormHistoryAndHttpError() {
  const requests = [];
  let mappingsOk = true;
  const harness = createFrontendHarness(async (url) => {
    requests.push(url);
    if (url === '/api/googleform/mappings') {
      if (!mappingsOk) {
        return {
          ok: false,
          status: 503,
          json: async () => ({ detail: 'Service unavailable' }),
        };
      }
      return {
        ok: true,
        status: 200,
        json: async () => ({
          mappings: [
            { id: 1, question_keyword: 'CS', answer_value: 'TK_NguyenThiThuyLinh' },
            { id: 2, question_keyword: 'Khu vực', answer_value: 'Vũng Tàu' },
          ],
        }),
      };
    }
    if (url === '/api/googleform/history') {
      return {
        ok: true,
        status: 200,
        json: async () => ({
          history: [{
            submitted_at: '2026-07-17 10:00:00',
            student_name: 'Học viên lỗi',
            class_code: 'PTI10',
            status: 'Thất bại',
            error_message: 'Radio chưa chuyển sang trạng thái đã chọn.',
          }],
        }),
      };
    }
    if (url === '/api/googleform/submit') {
      return {
        ok: false,
        status: 422,
        json: async () => ({ detail: 'Danh sách học viên không hợp lệ.' }),
      };
    }
    throw new Error(`Unexpected request in Google Form harness: ${url}`);
  });
  vm.runInContext(scriptSourceByPath.get('/static/js/state.js'), harness.context);
  vm.runInContext(googleformSource, harness.context);
  await vm.runInContext('fetchMappings()', harness.context);
  assertFrontend(
    harness.elements.get('mapping-count-badge').textContent.includes('2 quy tắc'),
    'fetchMappings must update mapping-count-badge with rule count',
  );
  mappingsOk = false;
  await vm.runInContext('fetchMappings()', harness.context);
  assertFrontend(
    harness.elements.get('mapping-count-badge').textContent === 'Không tải được cấu hình',
    'fetchMappings must report load failure in mapping-count-badge instead of stale or empty rule count',
  );
  await vm.runInContext('fetchGoogleFormHistory()', harness.context);

  const historyTable = harness.elements.get('form-history-table');
  const statusCell = historyTable.children[0].children[2];
  assertFrontend(statusCell.children.length === 2, 'History error must render as visible content');
  assertFrontend(
    statusCell.children[1].textContent === 'Radio chưa chuyển sang trạng thái đã chọn.',
    'History must display the complete error_message',
  );

  vm.runInContext("ocrStudents = [{name: 'Học viên lỗi', class_code: 'PTI10'}]", harness.context);
  await vm.runInContext('submitGoogleForm()', harness.context);
  assertFrontend(requests.includes('/api/googleform/submit'), 'Submit harness must call the Google Form endpoint');
  assertFrontend(
    harness.alerts.at(-1).includes('Danh sách học viên không hợp lệ.'),
    'Submit HTTP error must display API detail',
  );
  assertFrontend(
    vm.runInContext('currentJobId', harness.context) === null,
    'Rejected submit response must not start job polling',
  );
}

async function checkLazyIncrementalLogs() {
  const requests = [];
  const harness = createFrontendHarness(async (url) => {
    requests.push(url);
    if (url === '/api/jobs/latest') {
      return { ok: true, status: 200, json: async () => null };
    }
    if (url.startsWith('/api/zalo-scan-preflight')) {
      return { ok: true, status: 200, json: async () => ({ status: 'GREEN', checks: [] }) };
    }
    if (url === '/api/logs?after=0&limit=100') {
      return {
        ok: true,
        status: 200,
        json: async () => ({
          records: [
            { timestamp: '2026-08-14T10:00:00Z', message: 'first' },
            {
              timestamp: '2026-08-14T10:00:00Z',
              event: 'http.completed',
              status_code: 200,
              method: 'GET',
              path: '/api/groups',
              message: 'HTTP request hoàn tất.',
            },
            {
              timestamp: '2026-08-14T10:00:01Z',
              event: 'http.completed',
              status_code: 503,
              method: 'POST',
              path: '/run-scan',
              message: 'HTTP request hoàn tất.',
            },
          ],
          cursor: 1,
        }),
      };
    }
    if (url === '/api/logs?after=1&limit=100') {
      return {
        ok: true,
        status: 200,
        json: async () => ({
          records: [
            {
              timestamp: '2026-08-14T10:00:02Z',
              event: 'http.completed',
              status_code: 200,
              method: 'GET',
              path: '/api/zalo-scan-plan',
              message: 'HTTP request hoàn tất.',
            },
          ],
          cursor: 2,
        }),
      };
    }
    if (url === '/api/logs?after=2&limit=100') {
      return {
        ok: true,
        status: 200,
        json: async () => ({
          records: [{ timestamp: '2026-08-14T10:00:03Z', message: 'second' }],
          cursor: 3,
        }),
      };
    }
    throw new Error(`Unexpected request in incremental log harness: ${url}`);
  });
  const tabDashboard = harness.context.document.getElementById('tab-dashboard');
  const tabSpecs = harness.context.document.getElementById('tab-specs');
  const tabLogs = harness.context.document.getElementById('tab-logs');
  const btnDashboard = harness.context.document.getElementById('btn-dashboard');
  const btnSpecs = harness.context.document.getElementById('btn-specs');
  let logsScrolled = false;
  tabLogs.scrollIntoView = () => {
    logsScrolled = true;
  };
  harness.context.document.querySelectorAll = (selector) => {
    if (selector === '.tab-content') return [tabDashboard, tabSpecs, tabLogs];
    if (selector === '.tab-btn') return [btnDashboard, btnSpecs];
    return [];
  };
  tabLogs.classList.add('active');
  vm.runInContext(scriptSourceByPath.get('/static/js/state.js'), harness.context);
  vm.runInContext(jobsSource, harness.context);
  await flushAsyncWork();
  await vm.runInContext('refreshLogs()', harness.context);
  await flushAsyncWork();
  await vm.runInContext('refreshLogs()', harness.context);
  await flushAsyncWork();

  assertFrontend(
    requests.includes('/api/logs?after=0&limit=100')
      && requests.includes('/api/logs?after=1&limit=100')
      && requests.includes('/api/logs?after=2&limit=100'),
    'Visible log tab must advance cursor even when an entire batch of HTTP 200 logs is filtered out',
  );
  const terminal = harness.elements.get('full-log-terminal');
  const renderedLines = terminal.children.map(el => el.textContent || '');
  assertFrontend(
    terminal.children.length === 3
      && renderedLines[0].includes('first')
      && renderedLines[1].includes('HTTP 503 POST /run-scan')
      && terminal.children[1].className.includes('log-error')
      && renderedLines[2].includes('second')
      && !renderedLines.some(line => line.includes('/api/groups') || line.includes('/api/zalo-scan-plan')),
    'Incremental logs must filter out 2xx HTTP noise while keeping HTTP >= 400 errors with status and path',
  );

  tabLogs.classList.remove('active');
  const requestCount = requests.length;
  await vm.runInContext('refreshLogs()', harness.context);
  assertFrontend(requests.length === requestCount, 'Hidden log tab must not poll the log endpoint');

  vm.runInContext("switchTab('specs')", harness.context);
  await flushAsyncWork();
  assertFrontend(
    tabSpecs.classList.contains('active')
      && tabLogs.classList.contains('active')
      && btnSpecs.classList.contains('active')
      && harness.elements.get('header-title').innerText === 'Chẩn đoán & Nhật ký',
    'Unified diagnostics tab must activate both #tab-specs and #tab-logs',
  );
  vm.runInContext("switchTab('logs')", harness.context);
  await flushAsyncWork();
  assertFrontend(
    logsScrolled && tabSpecs.classList.contains('active') && tabLogs.classList.contains('active'),
    "switchTab('logs') must activate unified diagnostics view and scroll #tab-logs into view",
  );
}

async function checkRequiredWeekDashboardView() {
  const harness = createFrontendHarness(async (url) => {
    if (url === '/api/jobs/latest') {
      return { ok: true, status: 200, json: async () => null };
    }
    throw new Error(`Unexpected request in required-week harness: ${url}`);
  });
  vm.runInContext(scriptSourceByPath.get('/static/js/state.js'), harness.context);
  vm.runInContext(jobsSource, harness.context);
  await flushAsyncWork();

  const results = [
    {
      group: 'GA37 W32',
      person: 'Teacher',
      status: '✅ Đã nộp – Có minh chứng',
      scan_target: { week: 32, year: 2026, lesson: '3', class_date: '07/08/2026' },
    },
    {
      group: 'GA37 W33',
      person: 'Teacher',
      status: '❌ Chưa tìm thấy trong khoảng đã kiểm chứng – Có minh chứng',
      scan_target: { week: 33, year: 2026, lesson: '4', class_date: '14/08/2026' },
    },
    {
      group: 'PTA12 W32',
      person: 'Teacher',
      status: '⚠️ Không đủ bằng chứng – Cần kiểm tra thủ công',
      scan_target: { week: 32, year: 2026, lesson: '3', class_date: '07/08/2026' },
    },
  ];
  vm.runInContext('zaloScanPlan = {required_week: {week: 32, year: 2026}}', harness.context);
  vm.runInContext(`renderZaloResults(${JSON.stringify(results)})`, harness.context);
  const table = harness.elements.get('results-table');
  const specsTable = harness.elements.get('specs-evidence-table-body');
  assertFrontend(table.children.length === 2, 'Dashboard must render only required-week rows');
  assertFrontend(specsTable.children.length === 2, 'Technical specs table must render required-week evidence rows');
  assertFrontend(table.children.every(row => row.children[0].textContent.includes('W32')), 'Dashboard must hide latest-week rows');
  assertFrontend(harness.elements.get('count-total').innerText === 2, 'Dashboard metrics must count required-week rows only');

  vm.runInContext('zaloScanPlan = {required_week: {week: 33, year: 2026}}; renderZaloResults(latestZaloResults, true)', harness.context);
  assertFrontend(harness.elements.get('results-table').children.length === 1, 'Dashboard must follow the refreshed required week');
  assertFrontend(harness.elements.get('results-table').children[0].children[0].textContent.includes('W33'), 'Dashboard must render the refreshed required-week target');

  vm.runInContext('renderZaloResults([])', harness.context);
  assertFrontend(harness.elements.get('count-total').innerText === '0', 'Empty Zalo job must clear old metrics');
  assertFrontend(harness.elements.get('results-table').children.length === 1, 'Empty Zalo job must render one empty-state row');
  assertFrontend(vm.runInContext('latestZaloResults.length', harness.context) === 0, 'Empty Zalo job must clear old target rows');

  // Toggle advanced panel & formatDashboardScanTimestamp VN time check
  const advPanel = harness.context.document.getElementById('dashboard-advanced-panel');
  const advBtn = harness.context.document.getElementById('btn-toggle-dashboard-advanced');
  advPanel.classList.add('hidden');
  vm.runInContext('toggleDashboardAdvancedPanel()', harness.context);
  assertFrontend(!advPanel.classList.contains('hidden'), 'toggleDashboardAdvancedPanel must reveal hidden panel');
  assertFrontend(advBtn.classList.contains('bg-blue-600'), 'toggleDashboardAdvancedPanel must highlight toggle button');
  vm.runInContext('toggleDashboardAdvancedPanel()', harness.context);
  assertFrontend(advPanel.classList.contains('hidden'), 'toggleDashboardAdvancedPanel must hide panel on second click');

  const formattedIso = vm.runInContext("formatDashboardScanTimestamp('2026-11-25T09:02:18+00:00')", harness.context);
  assertFrontend(
    formattedIso.time === '16:02' && formattedIso.date === '25/11/2026',
    `Expected VN time 16:02 / 25/11/2026, got ${JSON.stringify(formattedIso)}`,
  );
  const formattedFallback = vm.runInContext("formatDashboardScanTimestamp('')", harness.context);
  assertFrontend(
    formattedFallback.time === 'Hôm nay' && formattedFallback.date === '',
    'Empty timestamp must fall back to Hôm nay',
  );
}

async function checkZaloPreflightUiSafety() {
  const harness = createFrontendHarness(async () => {
    throw new Error('Preflight UI check must not call the network');
  });
  vm.runInContext(scriptSourceByPath.get('/static/js/state.js'), harness.context);

  vm.runInContext('renderZaloPreflight(null)', harness.context);
  assertFrontend(
    harness.elements.get('scan-button').disabled,
    'Scan must stay disabled until a fresh preflight report exists',
  );
  assertFrontend(
    harness.elements.get('runtime-mode-badge').textContent === 'Chưa xác định',
    'Missing preflight must not claim a runtime mode',
  );

  vm.runInContext(
    "zaloScanPlan = {snapshot_id: 7, target_count: 12, required_week: {week: 38, year: 2026}}; renderZaloPreflight({status: 'GREEN', mode: 'production', target_count: 12, worker_count: 1, checked_at: '2026-09-26T10:00:00+00:00', checks: []})",
    harness.context,
  );
  assertFrontend(
    !harness.elements.get('scan-button').disabled,
    'GREEN preflight with a plan must enable scanning',
  );
  assertFrontend(
    harness.elements.get('runtime-mode-badge').textContent === 'Production',
    'Runtime mode badge must use the server preflight mode',
  );
  assertFrontend(
    harness.elements.get('zalo-step-scan-detail').textContent === 'Sẵn sàng bắt đầu quét',
    'Workflow must explain that a GREEN scan is ready',
  );
  vm.runInContext("currentJobExecutionMode = 'dry-run'; currentJobType = 'ZALO_DISCOVERY'; renderRuntimeMode(currentJobExecutionMode, currentJobType)", harness.context);
  assertFrontend(
    harness.elements.get('runtime-mode-badge').textContent === 'Dò tìm · chỉ đọc',
    'Discovery job must show its read-only mode',
  );
  vm.runInContext(
    "renderZaloPreflight({status: 'RED', mode: 'production', target_count: 12, worker_count: 1, checks: []})",
    harness.context,
  );
  assertFrontend(
    harness.elements.get('runtime-mode-badge').textContent === 'Dò tìm · chỉ đọc',
    'Preflight refresh must not overwrite the current job mode',
  );

  vm.runInContext(
    "renderZaloPreflight({status: 'RED', mode: 'production', target_count: 12, worker_count: 1, checks: [{status: 'RED', message: 'blocked'}]})",
    harness.context,
  );
  assertFrontend(
    harness.elements.get('scan-button').disabled,
    'RED preflight must disable scanning again',
  );
  vm.runInContext(
    "renderZaloPreflight({status: 'UNKNOWN', mode: 'production', target_count: 12, checks: []})",
    harness.context,
  );
  assertFrontend(
    harness.elements.get('scan-button').disabled,
    'Unknown preflight status must fail closed like RED',
  );
}

async function checkBcnbZaloGapView() {
  let shouldFail = false;
  const requests = [];
  const harness = createFrontendHarness(async (url) => {
    requests.push(url);
    if (url !== '/api/discovery/bcnb-zalo-gaps') {
      throw new Error(`Unexpected request in BCNB/Zalo gap harness: ${url}`);
    }
    if (shouldFail) throw new Error('temporary read failure');
    return {
      ok: true,
      status: 200,
      json: async () => ({
        available: true,
        stale: false,
        summary: {
          source_count: 4,
          matched_count: 2,
          missing_count: 1,
          ambiguous_count: 1,
          transition_review_count: 0,
        },
        items: [
          {
            class_code: 'VT-C4K-GA01',
            status: 'MISSING_ZALO_GROUP',
            teachers: ['Teacher A'],
            periods: [{ week: 32, year: 2026, lesson: '7', class_date: '07/08/2026' }],
          },
          {
            class_code: '<img src=x onerror=alert(1)>',
            status: 'AMBIGUOUS_ZALO_GROUP',
            teachers: ['Teacher B'],
            periods: [{ week: 33, year: 2026, lesson: '8', class_date: '14/08/2026' }],
          },
        ],
      }),
    };
  });
  vm.runInContext(scriptSourceByPath.get('/static/js/groups.js'), harness.context);
  await vm.runInContext('fetchBcnbZaloGaps()', harness.context);

  const table = harness.elements.get('bcnb-zalo-gaps-table-body');
  assertFrontend(requests[0] === '/api/discovery/bcnb-zalo-gaps', 'Gap view must use the read-only snapshot endpoint');
  assertFrontend(table.children.length === 2, 'Gap view must render every review item');
  assertFrontend(table.children[1].children[1].textContent === '<img src=x onerror=alert(1)>', 'Gap values must render through textContent');
  assertFrontend(harness.elements.get('bcnb-zalo-gaps-summary').textContent.includes('1 chưa có nhóm'), 'Gap summary must expose missing class count');

  shouldFail = true;
  await vm.runInContext('fetchBcnbZaloGaps()', harness.context);
  assertFrontend(table.children.length === 2, 'A refresh failure must preserve the last good gap list');
}

async function checkTeacherReminderCopyHelpers() {
  const harness = createFrontendHarness(async (url) => {
    if (url === '/api/jobs/latest') {
      return { ok: true, status: 200, json: async () => null };
    }
    throw new Error(`Unexpected request in reminder copy harness: ${url}`);
  });
  vm.runInContext(scriptSourceByPath.get('/static/js/state.js'), harness.context);
  vm.runInContext(jobsSource, harness.context);
  vm.runInContext(scriptSourceByPath.get('/static/js/lms.js'), harness.context);
  await flushAsyncWork();

  // 1. Missing required week must fail closed even if latestZaloResults has multi-week rows
  vm.runInContext(
    "zaloScanPlan = null; latestZaloResults = [{group: 'W42', person: 'GV A', status: '❌ Chưa báo cáo', scan_target: {week: 42, year: 2026}}, {group: 'W43', person: 'GV A', status: '❌ Chưa báo cáo', scan_target: {week: 43, year: 2026}}]",
    harness.context,
  );
  await vm.runInContext('copyZaloTeacherReminders()', harness.context);
  assertFrontend(
    harness.alerts.at(-1).includes('Chưa có tuần cần báo cáo hợp lệ'),
    'Missing required week must block copying multi-week rows',
  );
  assertFrontend(harness.clipboardWrites.length === 0, 'Missing required week must not write to clipboard');

  // 1b. Empty Zalo results when required week exists
  vm.runInContext('zaloScanPlan = {required_week: {week: 42, year: 2026}}; latestZaloResults = []', harness.context);
  await vm.runInContext('copyZaloTeacherReminders()', harness.context);
  assertFrontend(
    harness.alerts.at(-1).includes('Chưa có dữ liệu kết quả quét Zalo'),
    'Empty Zalo results must alert clearly without copying',
  );
  assertFrontend(harness.clipboardWrites.length === 0, 'Empty Zalo results must not write to clipboard');

  // 2. Mixed Zalo results grouped by teacher for required week
  const results = [
    {
      group: 'VT-C4K-GI35',
      person: 'Nguyễn Văn A',
      status: '❌ Chưa tìm thấy trong khoảng đã kiểm chứng',
      scan_target: { week: 42, year: 2026, lesson: '2', class_date: '17/10/2026' },
    },
    {
      group: 'VT-C4K-GA41',
      person: 'Nguyễn Văn A',
      status: '⚠️ Không đủ bằng chứng – Cần kiểm tra thủ công',
      scan_target: { week: 42, year: 2026, lesson: '3', class_date: '18/10/2026' },
    },
    {
      group: 'VT-JSB16',
      person: 'Trần Thị B',
      status: '✅ Đã nộp – Có minh chứng',
      scan_target: { week: 42, year: 2026, lesson: '5', class_date: '18/10/2026' },
    },
    {
      group: 'VT-PTB09',
      person: 'Lê Văn C',
      status: '❌ Chưa báo cáo',
      scan_target: { week: 42, year: 2026, lesson: '1', class_date: '19/10/2026' },
    },
  ];
  vm.runInContext('zaloScanPlan = {required_week: {week: 42, year: 2026}}', harness.context);
  vm.runInContext(`renderZaloResults(${JSON.stringify(results)})`, harness.context);
  await vm.runInContext('copyZaloTeacherReminders()', harness.context);

  assertFrontend(harness.clipboardWrites.length === 1, 'Zalo reminder copy must write once to clipboard');
  const zaloCopied = harness.clipboardWrites[0];
  assertFrontend(zaloCopied.includes('Tuần 42/2026 - 3 lớp'), 'Zalo reminder must include week and unreported count');
  assertFrontend(
    zaloCopied.includes('- GV Nguyễn Văn A: VT-C4K-GI35 (Buổi 2 - 17/10/2026), VT-C4K-GA41 (Buổi 3 - 18/10/2026)'),
    'Zalo reminder must group multiple classes under the same teacher',
  );
  assertFrontend(
    zaloCopied.includes('- GV Lê Văn C: VT-PTB09 (Buổi 1 - 19/10/2026)'),
    'Zalo reminder must include second teacher',
  );
  assertFrontend(!zaloCopied.includes('VT-JSB16'), 'Completed classes must be excluded from teacher reminders');

  // 3. LMS overdue copy helper
  await vm.runInContext('copyLmsMissingClasses()', harness.context);
  assertFrontend(
    harness.alerts.at(-1).includes('Không có lớp nào quá hạn nhận xét LMS'),
    'Empty LMS plan must alert clearly',
  );

  vm.runInContext(
    "lmsPreviewPlan = {week: 42, year: 2026, missing_classes: ['VT-C4K-GI35', 'VT-C4K-GA41']}",
    harness.context,
  );
  await vm.runInContext('copyLmsMissingClasses()', harness.context);
  assertFrontend(harness.clipboardWrites.length === 2, 'LMS overdue copy must write to clipboard');
  const lmsCopied = harness.clipboardWrites[1];
  assertFrontend(lmsCopied.includes('Tuần 42/2026 - 2 lớp'), 'LMS overdue copy must include week and class count');
  assertFrontend(lmsCopied.includes('- VT-C4K-GI35\n- VT-C4K-GA41'), 'LMS overdue copy must list all overdue classes');
}

async function checkSelectiveRescanWorkflow() {
  const postBodies = [];
  let job950Response = {
    id: 950,
    job_type: 'ZALO_SCAN',
    status: 'SUCCESS',
    message: 'Hoàn tất quét chọn lọc',
    results: {
      snapshot_id: 88,
      selective_rescan: true,
      selected_target_keys: ['2026-W42|VT-C4K-GI35|2|2026-10-17'],
      items: [
        {
          group: 'VT-C4K-GI35',
          person: 'Nguyễn Văn A',
          status: '✅ Đã nộp – Có minh chứng',
          originSnapshot: 88,
          scan_target: {
            week: 42,
            year: 2026,
            class_code: 'VT-C4K-GI35',
            lesson: '2',
            class_date: '17/10/2026',
            class_date_iso: '2026-10-17',
          },
        },
      ],
    },
  };
  const harness = createFrontendHarness(async (url, options = {}) => {
    if (url === '/api/jobs/latest') {
      return { ok: true, status: 200, json: async () => null };
    }
    if (url.startsWith('/api/zalo-scan-preflight')) {
      return {
        ok: true,
        status: 200,
        json: async () => ({
          status: 'GREEN',
          mode: 'dry-run',
          target_count: 3,
          worker_count: 1,
          checks: [],
        }),
      };
    }
    if (url === '/run-scan') {
      postBodies.push(JSON.parse(options.body || '{}'));
      return {
        ok: true,
        status: 200,
        json: async () => ({
          job_id: 950,
          selective_rescan: true,
        }),
      };
    }
    if (url === '/api/jobs/950') {
      return {
        ok: true,
        status: 200,
        json: async () => job950Response,
      };
    }
    if (url === '/api/jobs/950/targets') {
      return { ok: true, status: 200, json: async () => ({}) };
    }
    throw new Error(`Unexpected request in selective rescan harness: ${url}`);
  });
  vm.runInContext(scriptSourceByPath.get('/static/js/state.js'), harness.context);
  vm.runInContext(jobsSource, harness.context);
  await flushAsyncWork();

  // 1. Missing required period blocks selective rescan
  vm.runInContext('zaloScanPlan = null; latestZaloResults = []', harness.context);
  await vm.runInContext('startSelectiveRescanFailed()', harness.context);
  assertFrontend(
    harness.alerts.at(-1).includes('Chưa có tuần cần báo cáo hợp lệ để quét lại'),
    'Selective rescan must block when required period is missing',
  );

  // 2. Setup 2 rows (1 passed, 1 failed) in W42 (snapshot 88)
  const initialRows = [
    {
      group: 'VT-JSB16',
      person: 'Trần Thị B',
      status: '✅ Đã nộp – Có minh chứng',
      originSnapshot: 88,
      scan_target: {
        week: 42,
        year: 2026,
        class_code: 'VT-JSB16',
        lesson: '5',
        class_date: '18/10/2026',
        class_date_iso: '2026-10-18',
      },
    },
    {
      group: 'VT-C4K-GI35',
      person: 'Nguyễn Văn A',
      status: '❌ Chưa tìm thấy trong khoảng đã kiểm chứng',
      originSnapshot: 88,
      scan_target: {
        week: 42,
        year: 2026,
        class_code: 'VT-C4K-GI35',
        lesson: '2',
        class_date: '17/10/2026',
        class_date_iso: '2026-10-17',
      },
    },
  ];
  vm.runInContext(
    'renderZaloScanPlan({snapshot_id: 88, available: true, target_count: 2, required_week: {week: 42, year: 2026}, latest_week: {week: 43, year: 2026}, selected_weeks: [{week: 42, year: 2026}, {week: 43, year: 2026}]})',
    harness.context,
  );
  vm.runInContext(`renderZaloResults(${JSON.stringify(initialRows)})`, harness.context);
  assertFrontend(harness.elements.get('count-total').innerText === 2, 'Initial total must be 2');
  assertFrontend(harness.elements.get('count-success').innerText === 1, 'Initial success must be 1');
  assertFrontend(harness.elements.get('count-failed').innerText === 1, 'Initial failed must be 1');

  // 3. Selective rescan RUNNING (results=null) and CANCELLED must preserve baseline rows
  vm.runInContext('rememberSelectiveScanBaseline(); currentJobId = 950', harness.context);
  job950Response = { id: 950, job_type: 'ZALO_SCAN', status: 'RUNNING', results: null };
  await vm.runInContext('updateDashboardData()', harness.context);
  harness.timers.clear();
  assertFrontend(
    vm.runInContext('latestZaloResults.length', harness.context) === 2,
    'Selective rescan RUNNING state with null results must preserve baseline table',
  );
  job950Response = {
    id: 950,
    job_type: 'ZALO_SCAN',
    status: 'CANCELLED',
    results: { kind: 'zalo_scan_cancelled', verified_actions: 0, cancelled: true },
  };
  await vm.runInContext('updateDashboardData()', harness.context);
  harness.timers.clear();
  assertFrontend(
    vm.runInContext('latestZaloResults.length', harness.context) === 2,
    'Selective rescan CANCELLED state must preserve baseline table',
  );

  // 4. Trigger selective rescan of failed targets on same snapshot 88 and verify merge with baseline
  job950Response = {
    id: 950,
    job_type: 'ZALO_SCAN',
    status: 'SUCCESS',
    message: 'Hoàn tất quét chọn lọc',
    results: {
      snapshot_id: 88,
      selective_rescan: true,
      selected_target_keys: ['2026-W42|VT-C4K-GI35|2|2026-10-17'],
      items: [
        {
          group: 'VT-C4K-GI35',
          person: 'Nguyễn Văn A',
          status: '✅ Đã nộp – Có minh chứng',
          originSnapshot: 88,
          scan_target: {
            week: 42,
            year: 2026,
            class_code: 'VT-C4K-GI35',
            lesson: '2',
            class_date: '17/10/2026',
            class_date_iso: '2026-10-17',
          },
        },
      ],
    },
  };
  await vm.runInContext('startSelectiveRescanFailed()', harness.context);
  await flushAsyncWork();
  assertFrontend(postBodies.length === 1, 'Selective rescan must POST to /run-scan once');
  assertFrontend(
    JSON.stringify(postBodies[0].selected_target_keys) === JSON.stringify(['2026-W42|VT-C4K-GI35|2|2026-10-17']),
    'Selective rescan must send only failed canonical target keys',
  );
  assertFrontend(harness.timers.size === 1, 'trackJob must schedule immediate poll for selective rescan');
  const scheduledPoll = [...harness.timers.entries()][0];
  harness.timers.delete(scheduledPoll[0]);
  await scheduledPoll[1].callback();
  await flushAsyncWork();
  assertFrontend(harness.elements.get('count-total').innerText === 2, 'Merged total after selective rescan must stay 2');
  assertFrontend(harness.elements.get('count-success').innerText === 2, 'Merged success after selective rescan must become 2');
  assertFrontend(harness.elements.get('count-failed').innerText === 0, 'Merged failed after selective rescan must become 0');

  // 5. Cross-snapshot guard (88 -> 89): must not merge snapshot 88 baseline into snapshot 89 selective rescan
  vm.runInContext(
    'renderZaloScanPlan({snapshot_id: 88, available: true, target_count: 2, required_week: {week: 42, year: 2026}, latest_week: {week: 43, year: 2026}, selected_weeks: [{week: 42, year: 2026}, {week: 43, year: 2026}]})',
    harness.context,
  );
  vm.runInContext(`renderZaloResults(${JSON.stringify(initialRows)})`, harness.context);
  vm.runInContext(
    'renderZaloScanPlan({snapshot_id: 89, available: true, target_count: 2, required_week: {week: 42, year: 2026}, latest_week: {week: 43, year: 2026}, selected_weeks: [{week: 42, year: 2026}, {week: 43, year: 2026}]})',
    harness.context,
  );
  job950Response = {
    id: 950,
    job_type: 'ZALO_SCAN',
    status: 'SUCCESS',
    results: {
      snapshot_id: 89,
      selective_rescan: true,
      items: [
        {
          group: 'VT-C4K-GI35',
          person: 'Nguyễn Văn A',
          status: '✅ Đã nộp – Có minh chứng',
          originSnapshot: 89,
          scan_target: {
            week: 42,
            year: 2026,
            class_code: 'VT-C4K-GI35',
            lesson: '2',
            class_date: '17/10/2026',
            class_date_iso: '2026-10-17',
          },
        },
      ],
    },
  };
  await vm.runInContext('startSelectiveRescanFailed()', harness.context);
  await vm.runInContext('updateDashboardData()', harness.context);
  harness.timers.clear();
  const snapshot89Origins = vm.runInContext('latestZaloResults.map(r => r.originSnapshot)', harness.context);
  assertFrontend(
    JSON.stringify(snapshot89Origins) === JSON.stringify([89]),
    'Cross-snapshot selective rescan must not retain rows from an older discovery snapshot',
  );

  // 6. Legacy persisted job payload without snapshot_id must remain unknown-origin and never merge into snapshot 89
  vm.runInContext(
    'renderZaloScanPlan({snapshot_id: 89, available: true, target_count: 2, required_week: {week: 42, year: 2026}, latest_week: {week: 43, year: 2026}, selected_weeks: [{week: 42, year: 2026}, {week: 43, year: 2026}]})',
    harness.context,
  );
  job950Response = {
    id: 950,
    job_type: 'ZALO_SCAN',
    status: 'SUCCESS',
    results: {
      items: initialRows,
    },
  };
  await vm.runInContext('updateDashboardData()', harness.context);
  harness.timers.clear();
  assertFrontend(
    vm.runInContext('latestZaloResultsSnapshotId', harness.context) === null,
    'Legacy payload without snapshot_id must keep null snapshot origin',
  );
  await vm.runInContext('startSelectiveRescanFailed()', harness.context);
  job950Response = {
    id: 950,
    job_type: 'ZALO_SCAN',
    status: 'SUCCESS',
    results: {
      snapshot_id: 89,
      selective_rescan: true,
      items: [
        {
          group: 'VT-C4K-GI35',
          person: 'Nguyễn Văn A',
          status: '✅ Đã nộp – Có minh chứng',
          originSnapshot: 89,
          scan_target: {
            week: 42,
            year: 2026,
            class_code: 'VT-C4K-GI35',
            lesson: '2',
            class_date: '17/10/2026',
            class_date_iso: '2026-10-17',
          },
        },
      ],
    },
  };
  await vm.runInContext('updateDashboardData()', harness.context);
  harness.timers.clear();
  assertFrontend(
    JSON.stringify(vm.runInContext('latestZaloResults.map(r => r.originSnapshot)', harness.context)) === JSON.stringify([89]),
    'Legacy payload without snapshot_id must not be merged into snapshot 89 selective rescan',
  );

  // 7. Initial load order: job results arriving before renderZaloScanPlan must still preserve baseline on RUNNING/CANCELLED
  vm.runInContext('zaloScanPlan = null; clearSelectiveScanBaseline()', harness.context);
  job950Response = {
    id: 950,
    job_type: 'ZALO_SCAN',
    status: 'SUCCESS',
    results: {
      snapshot_id: 88,
      items: initialRows,
    },
  };
  await vm.runInContext('updateDashboardData()', harness.context);
  harness.timers.clear();
  vm.runInContext(
    'renderZaloScanPlan({snapshot_id: 88, available: true, target_count: 2, required_week: {week: 42, year: 2026}, latest_week: {week: 43, year: 2026}, selected_weeks: [{week: 42, year: 2026}, {week: 43, year: 2026}]})',
    harness.context,
  );
  await vm.runInContext('startSelectiveRescanFailed()', harness.context);
  job950Response = { id: 950, job_type: 'ZALO_SCAN', status: 'RUNNING', results: null };
  await vm.runInContext('updateDashboardData()', harness.context);
  harness.timers.clear();
  assertFrontend(
    vm.runInContext('latestZaloResults.length', harness.context) === 2,
    'Initial-load order selective RUNNING must keep 2 rows',
  );
  job950Response = {
    id: 950,
    job_type: 'ZALO_SCAN',
    status: 'CANCELLED',
    results: { kind: 'zalo_scan_cancelled', snapshot_id: 88, selective_rescan: true, cancelled: true },
  };
  await vm.runInContext('updateDashboardData()', harness.context);
  harness.timers.clear();
  assertFrontend(
    vm.runInContext('latestZaloResults.length', harness.context) === 2,
    'Initial-load order selective CANCELLED must keep 2 rows',
  );
}

async function checkManualApproveWorkflow() {
  const postBodies = [];
  let job960Response = {
    id: 960,
    job_type: 'ZALO_MANUAL_APPROVE',
    status: 'SUCCESS',
    message: '[DRY-RUN] Đã duyệt tay & mô phỏng tích BCNB cho VT-C4K-GI35',
    results: {
      kind: 'zalo_manual_approve',
      source_job_id: 900,
      target_key: '2026-W42|VT-C4K-GI35|2|2026-10-17',
      status: '❌ Chưa tìm thấy trong khoảng đã kiểm chứng',
      status_detail: '[DRY-RUN] Đã mô phỏng duyệt tay bởi operator (chưa tích thật)',
      outcome: 'DRY_RUN',
      dry_run: true,
      evidence_path: '/api/evidence/900/gi35.png',
    },
  };
  const harness = createFrontendHarness(async (url, options = {}) => {
    if (url === '/api/jobs/latest') {
      return { ok: true, status: 200, json: async () => null };
    }
    if (url === '/api/zalo-manual-approve') {
      postBodies.push(JSON.parse(options.body || '{}'));
      return {
        ok: true,
        status: 200,
        json: async () => ({
          job_id: 960,
          source_job_id: 900,
          target_key: '2026-W42|VT-C4K-GI35|2|2026-10-17',
        }),
      };
    }
    if (url === '/api/jobs/960') {
      return { ok: true, status: 200, json: async () => job960Response };
    }
    throw new Error(`Unexpected request in manual approve harness: ${url}`);
  });
  vm.runInContext(scriptSourceByPath.get('/static/js/state.js'), harness.context);
  vm.runInContext(jobsSource, harness.context);
  await flushAsyncWork();

  const rows = [
    {
      group: 'VT-JSB16',
      person: 'Trần Thị B',
      status: '✅ Đã nộp – Có minh chứng',
      evidence_path: '/api/evidence/900/jsb16.png',
      originSnapshot: 88,
      source_job_id: 900,
      scan_target: {
        week: 42,
        year: 2026,
        class_code: 'VT-JSB16',
        lesson: '5',
        class_date: '18/10/2026',
        class_date_iso: '2026-10-18',
      },
    },
    {
      group: 'VT-C4K-GI35',
      person: 'Nguyễn Văn A',
      status: '❌ Chưa tìm thấy trong khoảng đã kiểm chứng',
      evidence: {
        images: {
          latest: {
            path: '/api/evidence/900/gi35.png',
            evidence_status: 'AVAILABLE',
          },
        },
      },
      originSnapshot: 88,
      source_job_id: 900,
      scan_target: {
        week: 42,
        year: 2026,
        class_code: 'VT-C4K-GI35',
        lesson: '2',
        class_date: '17/10/2026',
        class_date_iso: '2026-10-17',
      },
    },
    {
      group: 'VT-C4K-GA41',
      person: 'Lê Văn C',
      status: '⚠️ Không đủ bằng chứng – Cần kiểm tra thủ công',
      evidence: {
        images: {
          latest: {
            path: '/api/evidence/900/ga41.png',
            evidence_status: 'MISSING',
          },
        },
      },
      originSnapshot: 88,
      source_job_id: 900,
      scan_target: {
        week: 42,
        year: 2026,
        class_code: 'VT-C4K-GA41',
        lesson: '3',
        class_date: '18/10/2026',
        class_date_iso: '2026-10-18',
      },
    },
  ];
  vm.runInContext(
    'renderZaloScanPlan({snapshot_id: 88, available: true, target_count: 3, required_week: {week: 42, year: 2026}, latest_week: {week: 43, year: 2026}, selected_weeks: [{week: 42, year: 2026}, {week: 43, year: 2026}]})',
    harness.context,
  );
  vm.runInContext(
    `latestZaloResultsJobId = 900; renderZaloResults(${JSON.stringify(rows)}); rememberSelectiveScanBaseline()`,
    harness.context,
  );

  const table = harness.elements.get('results-table');
  assertFrontend(table.children.length === 3, 'Manual approve harness must render 3 rows');
  const row0Texts = (table.children[0].children[4].children[0]?.children || []).map(el => el.textContent || '');
  const row1Texts = (table.children[1].children[4].children[0]?.children || []).map(el => el.textContent || '');
  const row2Texts = (table.children[2].children[4].children[0]?.children || []).map(el => el.textContent || '');
  assertFrontend(
    !row0Texts.some(text => text.includes('Duyệt & Tích')),
    'Already submitted row must not render manual approve button',
  );
  assertFrontend(
    row1Texts.some(text => text.includes('Duyệt & Tích')),
    'Failed row with AVAILABLE evidence must render manual approve button',
  );
  assertFrontend(
    !row2Texts.some(text => text.includes('Duyệt & Tích')),
    'Warning row with MISSING evidence must not render manual approve button',
  );

  // 1. DRY_RUN manual approve must NOT mark row as ✅ submitted
  await vm.runInContext(
    `manualApproveZaloTarget(${JSON.stringify(rows[1])}, '/api/evidence/900/gi35.png', 900)`,
    harness.context,
  );
  await flushAsyncWork();
  assertFrontend(postBodies.length === 1, 'Manual approve must POST to /api/zalo-manual-approve once');
  assertFrontend(postBodies[0].job_id === 900, 'Manual approve must pass originating source job_id');
  assertFrontend(postBodies[0].class_code === 'VT-C4K-GI35', 'Manual approve must pass class_code');
  assertFrontend(
    postBodies[0].evidence_path === '/api/evidence/900/gi35.png',
    'Manual approve must pass available evidence_path',
  );

  const dryRunPoll = [...harness.timers.entries()][0];
  harness.timers.delete(dryRunPoll[0]);
  await dryRunPoll[1].callback();
  await flushAsyncWork();

  assertFrontend(
    harness.elements.get('count-success').innerText === 1,
    'DRY_RUN manual approve must keep dashboard success count at 1',
  );
  assertFrontend(
    harness.elements.get('count-failed').innerText === 2,
    'DRY_RUN manual approve must keep dashboard failed count at 2',
  );
  assertFrontend(
    vm.runInContext("latestZaloResults[1].submitted_for_bcnb === false && latestZaloResults[1].status.includes('❌')", harness.context),
    'DRY_RUN manual approve must not mark row as submitted',
  );

  // 2. Production VERIFIED manual approve transitions row to ✅ Đã duyệt tay & Tích BCNB
  job960Response = {
    id: 960,
    job_type: 'ZALO_MANUAL_APPROVE',
    status: 'SUCCESS',
    message: 'Đã duyệt tay & tích BCNB thành công cho VT-C4K-GI35',
    results: {
      kind: 'zalo_manual_approve',
      source_job_id: 900,
      target_key: '2026-W42|VT-C4K-GI35|2|2026-10-17',
      status: '✅ Đã duyệt tay & Tích BCNB',
      outcome: 'VERIFIED',
      dry_run: false,
      evidence_path: '/api/evidence/900/gi35.png',
      updated_item: {
        ...rows[1],
        status: '✅ Đã duyệt tay & Tích BCNB',
        submitted_for_bcnb: true,
        manual_approved: true,
        bcnb_update_state: 'VERIFIED',
      },
    },
  };
  await vm.runInContext(
    `manualApproveZaloTarget(latestZaloResults[1], '/api/evidence/900/gi35.png', 900)`,
    harness.context,
  );
  await flushAsyncWork();
  const prodPoll = [...harness.timers.entries()][0];
  harness.timers.delete(prodPoll[0]);
  await prodPoll[1].callback();
  await flushAsyncWork();

  assertFrontend(
    harness.elements.get('count-success').innerText === 2,
    'VERIFIED manual approve completion must increment dashboard success count to 2',
  );
  assertFrontend(
    harness.elements.get('count-failed').innerText === 1,
    'VERIFIED manual approve completion must decrement dashboard failed count to 1',
  );
  assertFrontend(
    vm.runInContext("latestZaloResults[1].status === '✅ Đã duyệt tay & Tích BCNB'", harness.context),
    'VERIFIED manual approve completion must update latestZaloResults row in-place',
  );
  assertFrontend(
    vm.runInContext("selectiveBaselineResults[1].status === '✅ Đã duyệt tay & Tích BCNB'", harness.context),
    'VERIFIED manual approve completion must also update selectiveBaselineResults in-place',
  );
}

async function checkLmsPreviewDetailAndClassSelection() {
  const postBodies = [];
  let resolveConfirmFetch = null;
  const harness = createFrontendHarness(async (url, options = {}) => {
    if (url === '/api/jobs/latest') {
      return { ok: true, status: 200, json: async () => null };
    }
    if (url === '/api/lms/confirm') {
      postBodies.push(JSON.parse(options.body || '{}'));
      if (resolveConfirmFetch === 'DEFER') {
        await new Promise(resolve => {
          resolveConfirmFetch = resolve;
        });
      }
      return {
        ok: true,
        status: 200,
        json: async () => ({
          status: 'success',
          job_id: 970,
          dry_run: true,
        }),
      };
    }
    if (url === '/api/jobs/970') {
      return {
        ok: true,
        status: 200,
        json: async () => ({
          id: 970,
          job_type: 'LMS_AUTOMATION',
          status: 'SUCCESS',
          message: 'Dry-run hoàn tất: 1 lớp dự kiến tick.',
        }),
      };
    }
    throw new Error(`Unexpected request in LMS selection harness: ${url}`);
  });
  harness.context.document.getElementById('lmsModal').firstElementChild = createFakeElement('lmsModalCard');
  vm.runInContext(scriptSourceByPath.get('/static/js/state.js'), harness.context);
  vm.runInContext(jobsSource, harness.context);
  vm.runInContext(scriptSourceByPath.get('/static/js/lms.js'), harness.context);
  await flushAsyncWork();

  const plan = {
    kind: 'lms_preview',
    week: 42,
    year: 2026,
    dry_run: true,
    can_confirm: true,
    confirmation_token: 'tok-lms-42',
    missing_classes: ['VT-C4K-SB24', 'VT-OTHER-99'],
    overdue_details: {
      'VT-C4K-SB24': 'Buổi 3, Buổi 4',
    },
    unmatched_classes: ['VT-OTHER-99'],
    missing_but_checked_classes: [],
    classes_to_tick: ['VT-JSB15', 'VT-PTB09'],
    blocking_issues: [],
  };

  vm.runInContext(
    `showLmsReview({id: 969}, ${JSON.stringify(plan)})`,
    harness.context,
  );

  const missingContainer = harness.elements.get('lmsMissingClasses');
  assertFrontend(missingContainer.children.length === 2, 'LMS preview must render 2 overdue rows');
  assertFrontend(
    missingContainer.children[0].textContent.includes('VT-C4K-SB24 (Buổi 3, Buổi 4)') &&
      missingContainer.children[0].textContent.includes('BCNB: Chưa tích'),
    'First overdue row must display overdue session numbers and BCNB unchecked badge',
  );
  assertFrontend(
    missingContainer.children[1].textContent.includes('VT-OTHER-99') &&
      missingContainer.children[1].textContent.includes('Ngoài BCNB tuần này'),
    'Unmatched overdue row must display out-of-BCNB status badge',
  );

  // Copy helper includes overdue session detail when present
  await vm.runInContext('copyLmsMissingClasses()', harness.context);
  assertFrontend(
    harness.clipboardWrites.at(-1).includes('- VT-C4K-SB24 (Buổi 3, Buổi 4)\n- VT-OTHER-99'),
    'LMS copy reminder must include overdue session details when present',
  );

  // Default: all classes_to_tick selected (2/2)
  assertFrontend(
    harness.elements.get('lmsSelectedTickCount').textContent === '2/2',
    'Default LMS preview must select all eligible classes (2/2)',
  );
  assertFrontend(
    harness.elements.get('btnConfirmLms').disabled === false,
    'Confirm button must be enabled when at least 1 class is selected',
  );

  // Toggle all -> deselects all (0/2) and disables confirm button
  vm.runInContext('toggleAllLmsTickSelection()', harness.context);
  assertFrontend(
    harness.elements.get('lmsSelectedTickCount').textContent === '0/2',
    'Toggle all must clear selection to 0/2',
  );
  assertFrontend(
    harness.elements.get('btnConfirmLms').disabled === true,
    'Confirm button must be disabled when 0 classes are selected',
  );

  // Select only VT-PTB09
  vm.runInContext("toggleLmsTickClass('VT-PTB09', true)", harness.context);
  assertFrontend(
    harness.elements.get('lmsSelectedTickCount').textContent === '1/2',
    'Selecting one class must update counter to 1/2',
  );
  assertFrontend(
    harness.elements.get('btnConfirmLms').disabled === false,
    'Confirm button must re-enable when 1 class is selected',
  );

  // While confirmLmsTick is in-flight, checkboxes and toggle buttons must be locked
  resolveConfirmFetch = 'DEFER';
  const confirmPromise = vm.runInContext('confirmLmsTick()', harness.context);
  await flushAsyncWork();
  assertFrontend(
    vm.runInContext('lmsConfirmInFlight', harness.context) === true,
    'Confirm in-flight state must be active while awaiting /api/lms/confirm',
  );
  vm.runInContext("toggleLmsTickClass('VT-PTB09', false); toggleAllLmsTickSelection()", harness.context);
  assertFrontend(
    harness.elements.get('lmsSelectedTickCount').textContent === '1/2',
    'In-flight confirmation must ignore attempts to mutate selected classes',
  );
  assertFrontend(
    harness.elements.get('btnConfirmLms').disabled === true &&
      harness.elements.get('btnToggleAllLmsTick').disabled === true,
    'Confirm and toggle-all buttons must stay disabled while confirmation is in-flight',
  );
  // Closing/reopening/resetting modal or starting a new analysis while confirmation is in-flight must be blocked
  await vm.runInContext('closeLmsModal(); openLmsModal(); resetLmsModal(); startLmsAnalysis()', harness.context);
  assertFrontend(
    vm.runInContext('lmsConfirmInFlight', harness.context) === true &&
      vm.runInContext('lmsAnalysisJobId', harness.context) === 969,
    'Close/open/reset/startLmsAnalysis must not clear in-flight LMS confirmation lock or state',
  );
  assertFrontend(
    harness.alerts.at(-1).includes('Đang gửi xác nhận kế hoạch LMS'),
    'Starting another job while LMS confirmation is in-flight must alert and block',
  );
  resolveConfirmFetch();
  await confirmPromise;
  await flushAsyncWork();
  harness.timers.clear();

  assertFrontend(postBodies.length === 1, 'Confirm LMS must POST once to /api/lms/confirm');
  assertFrontend(
    JSON.stringify(postBodies[0].selected_classes_to_tick) === JSON.stringify(['VT-PTB09']),
    'Confirm LMS must pass only the user-selected subset of classes_to_tick',
  );

  // When all eligible classes are already ticked, showLmsReview displays a friendly emerald info banner
  const alreadyDonePlan = {
    kind: 'lms_preview',
    week: 46,
    year: 2026,
    dry_run: false,
    can_confirm: false,
    confirmation_token: null,
    missing_classes: ['VT-KIND-ROB4B04'],
    overdue_details: { 'VT-KIND-ROB4B04': 'Buổi 12' },
    unmatched_classes: [],
    missing_but_checked_classes: [],
    classes_to_tick: [],
    blocking_issues: [],
    all_eligible_already_checked: true,
    info_message: '✅ Đã tích xong 47 lớp hợp lệ của tuần 46/2026 (còn 1 lớp quá hạn LMS chưa đủ điều kiện tích).',
  };
  vm.runInContext(
    `showLmsReview({id: 970}, ${JSON.stringify(alreadyDonePlan)})`,
    harness.context,
  );
  const infoBanner = harness.elements.get('lmsReviewWarning');
  assertFrontend(
    !infoBanner.classList.contains('hidden') &&
      infoBanner.className.includes('border-emerald-400') &&
      infoBanner.textContent.includes('Đã tích xong 47 lớp hợp lệ'),
    'All-already-checked LMS preview must render emerald info banner',
  );
  assertFrontend(
    harness.elements.get('btnConfirmLms').disabled === true,
    'Confirm button must stay disabled when classes_to_tick is empty',
  );
}

async function checkGoogleFormFetchLmsStudentsAndIdempotency() {
  const postBodies = [];
  const harness = createFrontendHarness(async (url, options = {}) => {
    if (url === '/api/googleform/fetch-lms-students') {
      postBodies.push(JSON.parse(options.body));
      return {
        ok: true,
        status: 200,
        json: async () => ({
          status: 'success',
          job_id: 985,
          class_codes: ['VT-C4K-GA41', 'VT-C4K-GI35'],
        }),
      };
    }
    if (url === '/api/jobs/latest') {
      return { ok: true, status: 200, json: async () => null };
    }
    if (
      url.startsWith('/api/zalo-scan-plan') ||
      url.startsWith('/api/zalo-scan-preflight') ||
      url.startsWith('/api/bcnb-zalo-gaps') ||
      url.startsWith('/api/logs')
    ) {
      return { ok: true, status: 200, json: async () => ({}) };
    }
    throw new Error(`Unexpected URL in LMS students harness: ${url}`);
  });
  vm.runInContext(scriptSourceByPath.get('/static/js/state.js'), harness.context);
  vm.runInContext(jobsSource, harness.context);
  vm.runInContext(googleformSource, harness.context);
  await flushAsyncWork();
  harness.timers.clear();

  const codeInput = harness.context.document.getElementById('lms-student-class-codes');
  // Empty input must alert and not call API
  codeInput.value = '   ';
  await vm.runInContext('fetchLmsStudentsForGoogleForm()', harness.context);
  assertFrontend(
    postBodies.length === 0 && harness.alerts.at(-1).includes('ít nhất 1 mã lớp'),
    'Empty LMS class codes input must alert and not dispatch fetch',
  );

  // Invalid format must alert and not call API
  codeInput.value = 'bad_code';
  await vm.runInContext('fetchLmsStudentsForGoogleForm()', harness.context);
  assertFrontend(
    postBodies.length === 0 && harness.alerts.at(-1).includes('không hợp lệ'),
    'Invalid LMS class code input must alert and not dispatch fetch',
  );

  // Valid comma/space input deduplicates and dispatches POST /api/googleform/fetch-lms-students
  codeInput.value = 'vt-c4k-ga41, VT-C4K-GI35 vt-c4k-ga41';
  await vm.runInContext('fetchLmsStudentsForGoogleForm()', harness.context);
  harness.timers.clear();
  assertFrontend(
    postBodies.length === 1 &&
      JSON.stringify(postBodies[0].class_codes) === JSON.stringify(['VT-C4K-GA41', 'VT-C4K-GI35']),
    'Valid LMS class codes input must deduplicate and POST to /api/googleform/fetch-lms-students',
  );
  assertFrontend(
    vm.runInContext('currentJobId', harness.context) === 985 &&
      vm.runInContext('lmsStudentsFetchBusy', harness.context) === true,
    'Fetch LMS students must track job #985 and set busy lock',
  );

  // Simulate terminal GOOGLEFORM_LMS_STUDENTS job completion
  const lmsPayload = {
    kind: 'googleform_lms_students',
    students: [
      { name: 'Nguyễn Văn A', class_code: 'VT-C4K-GA41' },
      { name: 'Trần Thị B', class_code: 'VT-C4K-GI35' },
    ],
    class_codes: ['VT-C4K-GA41', 'VT-C4K-GI35'],
  };
  vm.runInContext(
    `handleTerminalJob({id: 985, job_type: 'GOOGLEFORM_LMS_STUDENTS', status: 'SUCCESS', message: 'Hoàn tất'}, ${JSON.stringify(lmsPayload)})`,
    harness.context,
  );
  assertFrontend(
    vm.runInContext('lmsStudentsFetchBusy', harness.context) === false,
    'Terminal GOOGLEFORM_LMS_STUDENTS job must release busy lock',
  );
  assertFrontend(
    vm.runInContext('ocrStudents.length', harness.context) === 2 &&
      Boolean(vm.runInContext('googleformBatchId', harness.context)),
    'Terminal GOOGLEFORM_LMS_STUDENTS job must populate ocrStudents and generate googleformBatchId',
  );
  const initialBatchId = vm.runInContext('googleformBatchId', harness.context);
  // Re-fetching the exact same student roster must preserve the same googleformBatchId
  vm.runInContext('currentJobActive = false;', harness.context);
  await vm.runInContext('fetchLmsStudentsForGoogleForm()', harness.context);
  harness.timers.clear();
  vm.runInContext(
    `handleTerminalJob({id: 986, job_type: 'GOOGLEFORM_LMS_STUDENTS', status: 'SUCCESS', message: 'Hoàn tất'}, ${JSON.stringify(lmsPayload)})`,
    harness.context,
  );
  const refetchedBatchId = vm.runInContext('googleformBatchId', harness.context);
  assertFrontend(
    Boolean(initialBatchId) && refetchedBatchId === initialBatchId,
    'Re-fetching identical students must keep the same googleformBatchId even without localStorage',
  );
  const changedBatchId = vm.runInContext(
    "ensureGoogleFormIdempotencyKey([{name: 'Khác', class_code: 'VT-C4K-GA41'}])",
    harness.context,
  );
  assertFrontend(
    Boolean(changedBatchId) && changedBatchId !== initialBatchId,
    'ensureGoogleFormIdempotencyKey must rotate batch_id when student roster changes',
  );
  assertFrontend(
    harness.context.document.getElementById('ocr-results-table').children.length === 2 &&
      harness.context.document.getElementById('btnSubmitGoogleForm').disabled === false,
    'Terminal GOOGLEFORM_LMS_STUDENTS job must render student rows and enable submit button',
  );
}

async function checkWeeklyHistoryAndCsvExport() {
  const requestedUrls = [];
  const sampleSummary = {
    week: 41,
    year: 2026,
    period_key: '2026-W41',
    selected_job_id: 702,
    lms_check_enabled: true,
    available_weeks: [
      { week: 42, year: 2026, period_key: '2026-W42', label: 'W42/2026' },
      { week: 41, year: 2026, period_key: '2026-W41', label: 'W41/2026' },
    ],
    jobs: [
      {
        job_id: 702,
        status: 'SUCCESS',
        execution_mode: 'production',
        selective_rescan: true,
        target_count: 2,
      },
      {
        job_id: 701,
        status: 'PARTIAL_SUCCESS',
        execution_mode: 'dry-run',
        selective_rescan: false,
        target_count: 2,
      },
    ],
    summary: {
      total: 2,
      zalo_completed: 1,
      zalo_exempt: 0,
      zalo_pending: 1,
      zalo_unscanned: 0,
      lms_completed: 1,
      lms_overdue: 1,
      lms_unscanned: 0,
    },
    lms_summary: {
      has_lms_data: true,
      ticked_count: 1,
      dry_run_count: 1,
      missing_count: 1,
    },
    rows: [
      {
        class_code: 'VT-JSB16',
        teacher: '=Trần Thị B',
        lesson: '4',
        class_date: '11/10/2026',
        zalo_status: '✅ Đã nộp – Có minh chứng',
        lms_status: '✅ Đã nhận xét & Tích BCNB',
        verified_at: '2026-10-11T14:00:00Z',
        raw_chat: 'TIN_NHAN_RIENG_TU_KHONG_XUAT',
      },
      {
        class_code: 'VT-C4K-GI35',
        teacher: 'Nguyễn Văn A',
        lesson: '1',
        class_date: '10/10/2026',
        zalo_status: '❌ Chưa tìm thấy báo cáo',
        lms_status: '❌ Chưa nhận xét (Trễ 3 ngày)',
        verified_at: '2026-10-11T14:02:00Z',
      },
    ],
    items: [
      {
        group: 'VT-JSB16',
        person: 'Trần Thị B',
        timestamp: '2026-10-11T14:00:00Z',
        status: '✅ Đã nộp – Có minh chứng',
        lms_status: '✅ Đã nhận xét & Tích BCNB',
        source_job_id: 702,
        scan_target: {
          week: 41,
          year: 2026,
          class_code: 'VT-JSB16',
          lesson: '4',
          class_date: '11/10/2026',
          class_date_iso: '2026-10-11',
        },
        evidence: {
          scanned_at: '2026-10-11T14:00:00Z',
          messages_checked: 10,
        },
      },
      {
        group: 'VT-C4K-GI35',
        person: 'Nguyễn Văn A',
        timestamp: '2026-10-11T14:02:00Z',
        status: '❌ Chưa tìm thấy báo cáo',
        lms_status: '❌ Chưa nhận xét (Trễ 3 ngày)',
        source_job_id: 701,
        scan_target: {
          week: 41,
          year: 2026,
          class_code: 'VT-C4K-GI35',
          lesson: '1',
          class_date: '10/10/2026',
          class_date_iso: '2026-10-10',
        },
        evidence: {
          scanned_at: '2026-10-11T14:02:00Z',
          messages_checked: 8,
        },
      },
    ],
  };

  let pendingW40Resolver = null;
  let pendingW41ExportRejecter = null;
  let pendingW42LiveResolver = null;
  let rejectNextEmailRequest = false;
  let forceSmtpNotConfigured = false;
  let forceDuplicateEmailOnce = false;
  const emailPayloads = [];
  const harness = createFrontendHarness(async (url, options = {}) => {
    requestedUrls.push(url);
    if (url === '/api/reports/send-failed-csv-email') {
      const parsedBody = options && options.body ? JSON.parse(options.body) : {};
      emailPayloads.push(parsedBody);
      if (rejectNextEmailRequest) {
        rejectNextEmailRequest = false;
        throw new Error('network dropped after POST /api/reports/send-failed-csv-email');
      }
      if (forceDuplicateEmailOnce && !parsedBody.confirm_duplicate) {
        forceDuplicateEmailOnce = false;
        return {
          ok: false,
          status: 409,
          json: async () => ({
            detail: {
              code: 'DUPLICATE_EMAIL_SEND',
              message: 'Email báo cáo tuần W41/2026 vừa được gửi cách đây 12s.',
            },
          }),
        };
      }
      if (Number(parsedBody.week) === 42) {
        return {
          ok: false,
          status: 409,
          json: async () => ({
            detail: {
              code: 'NO_FAILED_CLASSES',
              message: 'Không có lớp lỗi nào trong tuần đã chọn cần xuất CSV hoặc gửi mail.',
            },
          }),
        };
      }
      return {
        ok: true,
        status: 200,
        json: async () => ({
          ok: true,
          delivery_status: forceSmtpNotConfigured ? 'SMTP_NOT_CONFIGURED' : 'SENT',
          recipients: parsedBody.recipients || ['quangda@mindx.net.vn'],
          accepted_recipients: parsedBody.recipients || ['quangda@mindx.net.vn'],
          refused_recipients: [],
          available_managers: ['quangda@mindx.net.vn', 'tuanpa@mindx.com.vn'],
          failed_count: 1,
          total_count: 2,
          filename: `Bao_Cao_Lop_Loi_Tuan_W${String(parsedBody.week || 41).padStart(2, '0')}_${parsedBody.year || 2026}.csv`,
          csv_text:
            '\uFEFFMã lớp,Giáo viên,Buổi học,Ngày học,Trạng thái Zalo,Trạng thái LMS,Mô tả vấn đề (TE/TF/QC),Thời gian kiểm chứng\r\n' +
            'VT-C4K-GI35,Nguyễn Văn A,1,10/10/2026,❌ Chưa tìm thấy báo cáo,❌ Chưa nhận xét (Trễ 3 ngày),[Zalo] Chưa gửi báo cáo nhận xét trên nhóm Zalo,2026-10-11T14:02:00Z\r\n',
          html_table: '<table><tr><td>VT-C4K-GI35</td></tr></table>',
          text_table: '┌──────────┐\n│ VT-C4K   │\n└──────────┘',
          text_body: 'BẢNG ĐẦY ĐỦ 10 LỚP: VT-C4K-GI35',
          gmail_compose_url: 'https://mail.google.com/mail/?view=cm&fs=1',
          gmail_body_truncated: true,
          message: 'Đã xuất CSV 1 lớp lỗi và gửi email tự động thành công tới quangda@mindx.net.vn.',
        }),
      };
    }
    if (url === '/api/jobs/latest') {
      return { ok: true, status: 200, json: async () => null };
    }
    if (url.startsWith('/api/reports/weekly-summary') && url.includes('format=csv')) {
      if (url.includes('week=41') && pendingW41ExportRejecter === 'DEFER_REJECT') {
        return new Promise((_, reject) => {
          pendingW41ExportRejecter = reject;
        });
      }
      if (url.includes('week=40')) {
        return {
          ok: true,
          status: 200,
          text: async () =>
            '\uFEFFMã lớp,Giáo viên,Buổi học,Ngày học,Trạng thái Zalo,Trạng thái LMS,Mô tả vấn đề (TE/TF/QC),Thời gian kiểm chứng\r\n',
        };
      }
      return {
        ok: true,
        status: 200,
        text: async () =>
          '\uFEFFMã lớp,Giáo viên,Buổi học,Ngày học,Trạng thái Zalo,Trạng thái LMS,Mô tả vấn đề (TE/TF/QC),Thời gian kiểm chứng\r\n' +
          "VT-JSB16,'=Trần Thị B,4,11/10/2026,✅ Đã nộp – Có minh chứng,✅ Đã nhận xét & Tích BCNB,,2026-10-11T14:00:00Z\r\n" +
          'VT-C4K-GI35,Nguyễn Văn A,1,10/10/2026,❌ Chưa tìm thấy báo cáo,❌ Chưa nhận xét (Trễ 3 ngày),[Zalo] Chưa gửi báo cáo nhận xét trên nhóm Zalo,2026-10-11T14:02:00Z\r\n',
      };
    }
    if (url.startsWith('/api/reports/weekly-summary?week=41') && pendingW41ExportRejecter === 'DEFER_REJECT') {
      return new Promise((_, reject) => {
        pendingW41ExportRejecter = reject;
      });
    }
    if (url.startsWith('/api/reports/weekly-summary?week=42')) {
      if (pendingW42LiveResolver === 'DEFER') {
        return new Promise(resolve => {
          pendingW42LiveResolver = resolve;
        });
      }
      return {
        ok: true,
        status: 200,
        json: async () => ({
          week: 42,
          year: 2026,
          period_key: '2026-W42',
          selected_job_id: 800,
          available_weeks: sampleSummary.available_weeks,
          jobs: [],
          summary: { total: 1 },
          lms_summary: { has_lms_data: false },
          rows: [
            {
              class_code: 'VT-ONLY-W42',
              teacher: 'GV Tuần 42',
              lesson: '8',
              class_date: '18/10/2026',
              zalo_status: '✅ Đã nộp – Có minh chứng',
              lms_status: 'Chưa quét LMS',
              verified_at: '2026-10-18T14:00:00Z',
            },
          ],
          items: [],
        }),
      };
    }
    if (url === '/api/reports/weekly-summary?week=40&year=2026') {
      if (pendingW40Resolver === 'DEFER') {
        return new Promise(resolve => {
          pendingW40Resolver = resolve;
        });
      }
      return {
        ok: true,
        status: 200,
        json: async () => ({
          week: 40,
          year: 2026,
          period_key: '2026-W40',
          selected_job_id: null,
          available_weeks: sampleSummary.available_weeks,
          jobs: [],
          summary: { total: 0 },
          lms_summary: { has_lms_data: false },
          rows: [],
          items: [],
        }),
      };
    }
    if (url.startsWith('/api/reports/weekly-summary')) {
      return { ok: true, status: 200, json: async () => sampleSummary };
    }
    if (
      url.startsWith('/api/zalo-scan-plan') ||
      url.startsWith('/api/zalo-scan-preflight') ||
      url.startsWith('/api/logs')
    ) {
      return { ok: true, status: 200, json: async () => ({}) };
    }
    throw new Error(`Unexpected URL in weekly history harness: ${url}`);
  });

  vm.runInContext(scriptSourceByPath.get('/static/js/state.js'), harness.context);
  vm.runInContext('zaloLmsCheckEnabled = true;', harness.context);
  vm.runInContext(jobsSource, harness.context);
  await flushAsyncWork();
  harness.timers.clear();

  // 1. Load historical summary for W41/2026
  await vm.runInContext('loadWeeklyHistorySummary({ week: 41, year: 2026 })', harness.context);
  assertFrontend(
    requestedUrls.includes('/api/reports/weekly-summary?week=41&year=2026'),
    'loadWeeklyHistorySummary must request /api/reports/weekly-summary with week and year',
  );
  assertFrontend(
    vm.runInContext('isHistoricalWeekViewActive()', harness.context) === true,
    'Historical week view must become active after loading weekly history',
  );
  assertFrontend(
    harness.elements.get('count-total').innerText === 2 &&
      harness.elements.get('count-success').innerText === 1 &&
      harness.elements.get('count-failed').innerText === 1,
    'Historical week view must update Dashboard metrics for the selected week',
  );
  assertFrontend(
    harness.elements.get('history-week-select').children.length === 3 &&
      harness.elements.get('history-job-select').children.length === 3,
    'Weekly history controls must populate week and scan job selectors',
  );
  assertFrontend(
    harness.elements.get('weekly-history-status-badge').textContent.includes('W41/2026') &&
      harness.elements.get('weekly-history-status-badge').textContent.includes('LMS: 1 đã tích, 1 chạy thử (dry-run), 1 trễ'),
    'Weekly history status badge must display selected week and separate dry-run from production LMS ticks',
  );

  // 2. Selective rescan is blocked while viewing historical week
  await vm.runInContext('startSelectiveRescanFailed()', harness.context);
  assertFrontend(
    harness.alerts.at(-1).includes('Đang ở chế độ xem lịch sử theo tuần'),
    'Selective rescan must block when historical week view is active',
  );

  // 3. Export CSV produces UTF-8 with BOM, 8 management columns, formula sanitization, and no raw chat leak
  const csvOutput = await vm.runInContext('exportWeeklySummaryCsv()', harness.context);
  assertFrontend(
    csvOutput.startsWith(
      '\uFEFFMã lớp,Giáo viên,Buổi học,Ngày học,Trạng thái Zalo,Trạng thái LMS,Mô tả vấn đề (TE/TF/QC),Thời gian kiểm chứng\r\n',
    ),
    'Exported CSV must start with UTF-8 BOM and exact 8 management headers',
  );
  assertFrontend(
    csvOutput.includes("VT-JSB16,'=Trần Thị B,4,11/10/2026") &&
      !csvOutput.includes('TIN_NHAN_RIENG_TU_KHONG_XUAT'),
    'Exported CSV must sanitize formula prefixes and exclude raw chat fields',
  );
  assertFrontend(
    vm.runInContext(
      `resolveRowIsFailed({
        class_code: 'VT-C4K-PTB16',
        zalo_status: '✅ Đã nộp – Có minh chứng',
        lms_status: '✅ Đã nộp LMS',
        evaluation_status: '⚠️ Đã nộp nhận xét nhưng còn lỗi chất lượng nội dung',
        issue_description: '[LMS] Chưa ghi nội dung bài học'
      })`,
      harness.context,
    ) === false &&
      vm.runInContext(
        `resolveRowIsFailed({
          class_code: 'VT-C4K-STALE01',
          zalo_status: '✅ Đã nộp – Có minh chứng',
          lms_status: '✅ Đã nộp LMS',
          evaluation_status: '⚠️ Đã hoàn tất nhận xét LMS, Zalo cần kiểm tra'
        })`,
        harness.context,
      ) === false &&
      vm.runInContext(
        `resolveRowIsFailed({
          class_code: 'VT-C4K-UNSCAN01',
          zalo_status: 'Chưa quét Zalo',
          lms_status: '✅ Đã nộp LMS',
          evaluation_status: '⏳ Đã hoàn tất nhận xét LMS, chưa nhận xét Zalo'
        })`,
        harness.context,
      ) === false &&
      vm.runInContext(
        `resolveRowIssueSeverity({
          class_code: 'VT-C4K-PTB16',
          zalo_status: '✅ Đã nộp – Có minh chứng',
          lms_status: '✅ Đã nộp LMS',
          issue_description: '[LMS] Chưa ghi nội dung bài học'
        })`,
        harness.context,
      ) === 'NOTE' &&
      vm.runInContext(
        `resolveRowIsFailed({
          class_code: 'VT-C4K-GI35',
          zalo_status: '✅ Đã nộp – Có minh chứng',
          lms_status: '❌ Chưa nhận xét (Buổi 3)',
          evaluation_status: '⏳ Đã hoàn tất nhận xét Zalo, chưa nhận xét LMS',
          issue_description: '[LMS] Chưa nhận xét học viên (6/6 HS)'
        })`,
        harness.context,
      ) === true,
    'resolveRowIsFailed must only count rows as failed when Zalo or LMS is not completed; quality violations on completed rows are NOTE reminders',
  );
  assertFrontend(
    vm.runInContext(
      `resolveDashboardRowIssueDescription({
        qc_issue_note: 'QC: bỏ qua copy-paste trùng lặp; GV chưa nộp minh chứng | [Auto QC: [LMS] Nhận xét HS copy-paste trùng lặp (4/4 HS); [LMS] Chưa ghi nội dung bài học]'
      })`,
      harness.context,
    ) === 'QC: bỏ qua copy-paste trùng lặp; GV chưa nộp minh chứng; [LMS] Chưa ghi nội dung bài học' &&
      vm.runInContext(
        `resolveDashboardRowIssueDescription({
          issue_description: 'QC: bỏ qua copy-paste trùng lặp; GV chưa nộp minh chứng',
          qc_issue_note: 'QC: bỏ qua copy-paste trùng lặp; GV chưa nộp minh chứng'
        })`,
        harness.context,
      ) === 'QC: bỏ qua copy-paste trùng lặp; GV chưa nộp minh chứng' &&
      vm.runInContext(
        `resolveDashboardRowIssueDescription({
          lms_quality_issues: [
            '[LMS] Nhận xét HS sơ sài, thiếu đủ 3 ý (4/4 HS)',
            '[LMS] Nhận xét Checkpoint chưa đủ cấu trúc năng lực (4/5 HS)'
          ],
          zalo_content_issues: [
            "[Zalo] Đã báo cáo nhưng ghi sai ngày/buổi trong mẫu — 'Bài số 6' khớp với BCNB W43/2026, ngày 25/10, buổi 6.",
            '[Zalo] Đã báo cáo nhưng ghi sai ngày 22/10 — đã ghép theo BCNB W43/2026, ngày 21/10, buổi 13.'
          ]
        })`,
        harness.context,
      ) ===
        '[LMS] Nhận xét HS sơ sài, thiếu đủ 3 ý (4/4 HS); [LMS] Nhận xét Checkpoint chưa đủ cấu trúc năng lực (4/5 HS); [Zalo] Đã báo cáo nhưng ghi sai ngày/buổi ( Bài số 6 ); [Zalo] Đã báo cáo nhưng ghi sai ngày ( ghi ngày 22/10 nhưng lịch là ngày 21/10, buổi 13)' &&
      vm.runInContext(
        `normalizeZaloStatusDisplay('❌ Chưa tìm thấy trong khoảng đã kiểm chứng – Có minh chứng')`,
        harness.context,
      ) === '❌ Chưa nhận xét',
    'resolveDashboardRowIssueDescription and normalizeZaloStatusDisplay must normalize legacy issue strings and not-found Zalo status',
  );
  const clipboardCopied = await vm.runInContext(
    `copyFailedEmailReportToClipboard({
      html_table: '<table><tr><td>VT-C4K-PTB16</td></tr></table>',
      text_table: '┌──────────────┐\\n│ VT-C4K-PTB16 │\\n└──────────────┘'
    })`,
    harness.context,
  );
  assertFrontend(
    clipboardCopied === true && harness.clipboardWrites.at(-1).includes('VT-C4K-PTB16'),
    'copyFailedEmailReportToClipboard must copy email report table to clipboard',
  );

  // 3b. exportAndEmailFailedClassesCsv sends email for ONLY failed classes (VT-C4K-GI35) to quangda@mindx.net.vn without triggering browser CSV download
  let downloadTriggeredCount = 0;
  const origTriggerDownload = vm.runInContext('triggerCsvFileDownload', harness.context);
  harness.context.triggerCsvFileDownload = (...args) => {
    downloadTriggeredCount += 1;
    return origTriggerDownload(...args);
  };
  const failedCsvOutput = await vm.runInContext('exportAndEmailFailedClassesCsv()', harness.context);
  const noDownloadWeeklyCsv = await vm.runInContext('exportWeeklySummaryCsv({ downloadCsv: false })', harness.context);
  harness.context.triggerCsvFileDownload = origTriggerDownload;
  assertFrontend(
    downloadTriggeredCount === 0 &&
      noDownloadWeeklyCsv.includes('VT-JSB16') &&
      failedCsvOutput.includes('VT-C4K-GI35,Nguyễn Văn A,1,10/10/2026') &&
      !failedCsvOutput.includes('VT-JSB16'),
    'exportAndEmailFailedClassesCsv and exportWeeklySummaryCsv({ downloadCsv: false }) must skip automatic CSV file download',
  );
  assertFrontend(
    emailPayloads.length === 1 &&
      emailPayloads[0].week === 41 &&
      emailPayloads[0].year === 2026 &&
      harness.alerts.at(-1).includes('quangda@mindx.net.vn'),
    'exportAndEmailFailedClassesCsv must dispatch /api/reports/send-failed-csv-email and notify owner recipient',
  );

  // 3c. exportAndEmailFailedClassesCsv on a week with 0 failed classes (W42) must alert and skip download
  harness.elements.get('history-week-select').value = '2026-W42';
  const noFailedCsv = await vm.runInContext('exportAndEmailFailedClassesCsv()', harness.context);
  assertFrontend(
    noFailedCsv === '' &&
      emailPayloads.length === 2 &&
      emailPayloads[1].week === 42 &&
      harness.alerts.at(-1).includes('Không có lớp lỗi nào trong tuần đã chọn'),
    'exportAndEmailFailedClassesCsv must alert and skip download when server reports NO_FAILED_CLASSES',
  );
  harness.elements.get('history-week-select').value = '2026-W41';

  // 3d. Dropped response during sendEmail must NOT synthesize local CSV from stale client snapshot or retry
  rejectNextEmailRequest = true;
  const droppedEmailCsv = await vm.runInContext('exportAndEmailFailedClassesCsv()', harness.context);
  assertFrontend(
    droppedEmailCsv === '' &&
      emailPayloads.length === 3 &&
      harness.alerts.at(-1).includes('Chưa xác định trạng thái gửi email'),
    'Dropped response during exportAndEmailFailedClassesCsv must alert unknown delivery state and never download stale local CSV',
  );

  // 3e. When SMTP_NOT_CONFIGURED and clipboard copy fails, warn operator and offer window.prompt fallback with full report text
  forceSmtpNotConfigured = true;
  const origWriteText = harness.context.navigator.clipboard.writeText;
  let promptedDefaultText = '';
  harness.context.navigator.clipboard.writeText = async () => {
    throw new Error('Clipboard permission denied');
  };
  harness.context.prompt = (_msg, defaultText) => {
    promptedDefaultText = String(defaultText || '');
    return defaultText;
  };
  await vm.runInContext('exportAndEmailFailedClassesCsv()', harness.context);
  harness.context.navigator.clipboard.writeText = origWriteText;
  forceSmtpNotConfigured = false;
  assertFrontend(
    harness.alerts.at(-1).includes('Không thể tự động sao chép bảng báo cáo vào Clipboard') &&
      promptedDefaultText.includes('BẢNG ĐẦY ĐỦ 10 LỚP: VT-C4K-GI35'),
    'Failed clipboard copy on SMTP_NOT_CONFIGURED must warn operator and surface full report text via window.prompt',
  );

  // 3f. DUPLICATE_EMAIL_SEND prompts operator to confirm resend with confirm_duplicate=true
  forceDuplicateEmailOnce = true;
  let duplicateConfirmPrompt = '';
  const origConfirm = harness.context.confirm;
  harness.context.confirm = (msg) => {
    duplicateConfirmPrompt = String(msg || '');
    return true;
  };
  const resentCsv = await vm.runInContext('exportAndEmailFailedClassesCsv()', harness.context);
  harness.context.confirm = origConfirm;
  assertFrontend(
    duplicateConfirmPrompt.includes('Bạn có muốn gửi lại email báo cáo này ngay bây giờ không?') &&
      emailPayloads.at(-1).confirm_duplicate === true &&
      resentCsv.includes('VT-C4K-GI35'),
    'DUPLICATE_EMAIL_SEND must prompt operator and retry once with confirm_duplicate=true when confirmed',
  );

  // 4. Exporting an empty week (W40) while viewing W41 must NOT leak W41 rows into W40 CSV
  harness.elements.get('history-week-select').value = '2026-W40';
  const emptyWeekCsv = await vm.runInContext('exportWeeklySummaryCsv()', harness.context);
  assertFrontend(
    emptyWeekCsv === '' && harness.alerts.at(-1).includes('Chưa có dữ liệu báo cáo trong tuần đã chọn để xuất CSV'),
    'Exporting an empty week must alert and never fall back to another week rows',
  );
  harness.elements.get('history-week-select').value = '2026-W41';

  // 5. Out-of-order response guard: slow W40 response resolving after W41 must be ignored
  pendingW40Resolver = 'DEFER';
  const slowW40Promise = vm.runInContext('loadWeeklyHistorySummary({ week: 40, year: 2026 })', harness.context);
  await flushAsyncWork();
  const resolveSlowW40 = pendingW40Resolver;
  pendingW40Resolver = null;
  await vm.runInContext('loadWeeklyHistorySummary({ week: 41, year: 2026 })', harness.context);
  resolveSlowW40({
    ok: true,
    status: 200,
    json: async () => ({
      week: 40,
      year: 2026,
      period_key: '2026-W40',
      selected_job_id: null,
      available_weeks: sampleSummary.available_weeks,
      jobs: [],
      summary: { total: 0 },
      lms_summary: { has_lms_data: false },
      rows: [],
      items: [],
    }),
  });
  await slowW40Promise;
  await flushAsyncWork();
  assertFrontend(
    vm.runInContext('weeklyHistoryView && weeklyHistoryView.week', harness.context) === 41 &&
      harness.elements.get('weekly-history-status-badge').textContent.includes('W41/2026'),
    'Stale out-of-order weekly history response must not overwrite newer week selection',
  );

  // 6. Export in-flight week switch + server CSV error must fail closed without client-side fallback or W42 row leak
  harness.elements.get('history-week-select').value = '2026-W41';
  pendingW41ExportRejecter = 'DEFER_REJECT';
  const inflightExportPromise = vm.runInContext('exportWeeklySummaryCsv()', harness.context);
  await flushAsyncWork();
  const rejectW41Export = pendingW41ExportRejecter;
  pendingW41ExportRejecter = null;
  harness.elements.get('history-week-select').value = '2026-W42';
  await vm.runInContext('onHistoryWeekChange()', harness.context);
  rejectW41Export(new Error('network offline during W41 export'));
  const fallbackW41Csv = await inflightExportPromise;
  assertFrontend(
    fallbackW41Csv === '' &&
      harness.alerts.at(-1).includes('Không thể kết nối máy chủ để xuất CSV báo cáo tuần') &&
      !fallbackW41Csv.includes('VT-ONLY-W42'),
    'Failed in-flight server CSV export must alert error and never synthesize client-side CSV or leak W42 rows',
  );

  // 7. Viewing history then returning to live week must NOT stamp current plan snapshot_id
  // onto weekly-summary rows that lack a matching snapshot_id, preventing cross-plan selective merge.
  vm.runInContext(
    'renderZaloScanPlan({snapshot_id: 99, available: true, target_count: 2, required_week: {week: 42, year: 2026}, latest_week: {week: 43, year: 2026}, selected_weeks: [{week: 42, year: 2026}, {week: 43, year: 2026}]})',
    harness.context,
  );
  await vm.runInContext('loadWeeklyHistorySummary({ week: 41, year: 2026 })', harness.context);
  assertFrontend(
    vm.runInContext('latestZaloResultsSnapshotId', harness.context) === null,
    'Historical week without matching snapshot_id must keep null snapshot origin',
  );
  harness.elements.get('history-week-select').value = '';
  await vm.runInContext('onHistoryWeekChange()', harness.context);
  assertFrontend(
    vm.runInContext('latestZaloResultsSnapshotId', harness.context) === null,
    'Returning to live mode when weekly-summary lacks current snapshot_id must keep null snapshot origin',
  );
  assertFrontend(
    vm.runInContext('rememberSelectiveScanBaseline()', harness.context) === false,
    'Weekly-summary rows without matching snapshot_id must be blocked from selective rescan baseline',
  );

  // 8. Row-level null/mismatched snapshot_id must block rememberSelectiveScanBaseline even if top-level snapshot matches,
  // and renderZaloResults must render LMS, Đánh giá, Vấn đề, and Giải trình GV inside status cell (children[3]).
  vm.runInContext(
    `renderZaloResults([
      {
        group: 'VT-LIVE-99',
        person: 'GV 99',
        status: '❌ Chưa tìm thấy báo cáo',
        lms_status: '✅ Đã nộp LMS',
        evaluation_status: '⏳ Đã hoàn tất nhận xét LMS, chưa nhận xét Zalo',
        issue_description: '[LMS] Chưa ghi nội dung bài học; [Zalo] Chưa gửi báo cáo nhận xét trên nhóm Zalo',
        instructor_note: 'Chưa nội dung bài học',
        snapshot_id: null,
        scan_target: { week: 42, year: 2026, class_code: 'VT-LIVE-99', lesson: '1', class_date: '15/10/2026', class_date_iso: '2026-10-15' }
      }
    ], true, { snapshotId: 99, periodKey: '2026-W42' })`,
    harness.context,
  );
  const liveRowStatusCell = harness.elements.get('results-table').children[0].children[3];
  const liveRowStatusTexts = liveRowStatusCell.children.map(ch => ch.textContent || ch.innerText || '').join(' | ');
  assertFrontend(
    liveRowStatusTexts.includes('LMS: ✅ Đã nộp LMS') &&
      liveRowStatusTexts.includes('Đánh giá: ❌ Đã hoàn tất nhận xét LMS, chưa nhận xét Zalo') &&
      liveRowStatusTexts.includes('Vấn đề: [LMS] Chưa ghi nội dung bài học') &&
      liveRowStatusTexts.includes('Giải trình GV: Chưa nội dung bài học'),
    'Dashboard status cell must display LMS status, evaluation_status, issue_description, and instructor_note',
  );
  assertFrontend(
    vm.runInContext('rememberSelectiveScanBaseline()', harness.context) === false,
    'Row with explicit null snapshot_id must be blocked from selective rescan baseline',
  );

  // 8b. Dashboard DOM must highlight failed LMS status (starting with ❌) with text-rose-700
  vm.runInContext(
    `renderZaloResults([
      {
        group: 'VT-C4K-PTA15',
        person: 'GV PTA15',
        status: '✅ Đã nộp – Có minh chứng',
        evidence_state: 'SUBMITTED_VERIFIED',
        lms_attendance: { status: 'VERIFIED', attended_count: 6, absent_count: 0 },
        lms_comments: { status: 'MISSING', submitted_count: 0 },
        lms_quality_issues: [{ code: 'LMS_QUALITY_FAIL', severity: 'FAIL', text: '[LMS] Chưa NX (6/6)' }],
        scan_target: { week: 42, year: 2026, class_code: 'VT-C4K-PTA15', lesson: '1', class_date: '15/10/2026', class_date_iso: '2026-10-15' }
      }
    ], true, { snapshotId: 99, periodKey: '2026-W42' })`,
    harness.context,
  );
  const pta15StatusChildren = harness.elements.get('results-table').children[0].children[3].children;
  const pta15LmsDiv = pta15StatusChildren.find(ch => String(ch.textContent || '').startsWith('LMS: '));
  assertFrontend(
    Boolean(pta15LmsDiv) &&
      pta15LmsDiv.textContent === 'LMS: ❌ Chưa nhận xét' &&
      String(pta15LmsDiv.className || '').includes('text-rose-700'),
    'Dashboard DOM LMS detail line must show ❌ Chưa nhận xét in text-rose-700',
  );

  // 9. Superseded live-mode request in onHistoryWeekChange must NOT wipe a newly loaded historical week
  pendingW42LiveResolver = 'DEFER';
  harness.elements.get('history-week-select').value = '';
  const supersededLivePromise = vm.runInContext('onHistoryWeekChange()', harness.context);
  await flushAsyncWork();
  const resolveSupersededLive = pendingW42LiveResolver;
  pendingW42LiveResolver = null;
  harness.elements.get('history-week-select').value = '2026-W41';
  await vm.runInContext('onHistoryWeekChange()', harness.context);
  assertFrontend(
    vm.runInContext('latestZaloResults.length', harness.context) === 2,
    'Switching to W41 while W42 live reload is in-flight must render W41 rows',
  );
  resolveSupersededLive({
    ok: true,
    status: 200,
    json: async () => ({
      week: 42,
      year: 2026,
      period_key: '2026-W42',
      selected_job_id: 800,
      available_weeks: sampleSummary.available_weeks,
      jobs: [],
      summary: { total: 0 },
      lms_summary: { has_lms_data: false },
      rows: [],
      items: [],
    }),
  });
  await supersededLivePromise;
  await flushAsyncWork();
  assertFrontend(
    vm.runInContext('latestZaloResults.length', harness.context) === 2 &&
      vm.runInContext('weeklyHistoryView && weeklyHistoryView.week', harness.context) === 41,
    'Superseded live-mode reload in onHistoryWeekChange must not clear newly loaded W41 rows',
  );

  // 10. Lesson 14 legacy row must normalize to exemption status, never show Quét lại or count as failed
  const l14Check = vm.runInContext(
    `(() => {
      const legacyRow = {
        group: 'MindX - Lập trình Game VT-C4K-GA37-T6 (18H-20H)',
        person: 'Đỗ Thị Thùy Trang',
        status: '⚠️ Không đủ bằng chứng – Cần kiểm tra thủ công',
        status_detail: 'Buổi 14 được miễn báo cáo Zalo.; Không xác minh được tên nhóm Zalo thực tế.',
        evidence_state: 'LESSON_14_EXEMPTION',
        lms_status: '✅ Đã nộp LMS',
        evaluation_status: '⚠️ Đã hoàn tất nhận xét LMS, Zalo cần kiểm tra',
        scan_target: {
          week: 41,
          year: 2026,
          class_code: 'VT-C4K-GA37',
          lesson: '14',
          class_date: '23/10/2026',
          class_date_iso: '2026-10-23'
        }
      };
      return {
        normStatus: normalizeZaloStatusDisplay(legacyRow.status, legacyRow),
        normDetail: normalizeZaloStatusDetailDisplay(legacyRow.status_detail, legacyRow),
        category: resolveRowCategory(legacyRow),
        evalStatus: resolveDashboardRowEvaluationStatus(legacyRow),
        isFailedSummary: resolveRowIsFailed(legacyRow),
        isFailedChuaNxRed: resolveRowIsFailed({
          ...legacyRow,
          evaluation_status: '❌ Chưa nhận xét Zalo'
        }),
        isFailedChuaNxWarn: resolveRowIsFailed({
          ...legacyRow,
          evaluation_status: '⚠️ Chưa nhận xét Zalo'
        })
      };
    })()`,
    harness.context,
  );
  assertFrontend(
    l14Check.normStatus === '✅ Miễn báo cáo (Buổi 14)' &&
      l14Check.normDetail === 'Buổi 14 – miễn báo cáo theo quy tắc nghiệp vụ.' &&
      l14Check.category === 'EXEMPT' &&
      l14Check.evalStatus === '✅ Đã hoàn thành nhận xét' &&
      l14Check.isFailedSummary === false &&
      l14Check.isFailedChuaNxRed === false &&
      l14Check.isFailedChuaNxWarn === false,
    'Lesson 14 legacy row must normalize to ✅ Miễn báo cáo (Buổi 14), category EXEMPT, and ✅ Đã hoàn thành nhận xét without warning/error flags',
  );

  // 11. Structured issue objects {code, severity, text} in quality_issues/lms_quality_issues/zalo_content_issues must render plain text
  const structuredIssueDesc = vm.runInContext(
    `resolveDashboardRowIssueDescription({
      lms_quality_issues: [
        { code: 'LMS_MANUAL_CHECK', severity: 'NOTE', text: '[LMS] Không tải được đầy đủ dữ liệu buổi học từ LMS, cần kiểm tra thủ công' }
      ],
      zalo_content_issues: [
        { code: 'ZALO_REPORT_NO_DATE', severity: 'NOTE', text: '[Zalo] Báo cáo không ghi ngày/buổi' }
      ]
    })`,
    harness.context,
  );
  assertFrontend(
    structuredIssueDesc ===
      '[LMS] Không tải được đầy đủ dữ liệu buổi học từ LMS, cần kiểm tra thủ công; [Zalo] Báo cáo không ghi ngày/buổi' &&
      !structuredIssueDesc.includes('[object Object]'),
    'Structured issue objects must render plain text in resolveDashboardRowIssueDescription',
  );

  // 12. Phase 5.6: Pending deadline verification displays ⏳ and renderZaloScanPlan admits exempt_target_count and shows dropped_rows
  const pendingStatusDisplay = vm.runInContext(
    `normalizeZaloStatusDisplay('✅ Đã nộp – Có minh chứng', {
      status: '✅ Đã nộp – Có minh chứng',
      evidence_state: 'SUBMITTED_VERIFIED',
      evidence: { date_context: { deadline_verification: 'PENDING' } }
    })`,
    harness.context,
  );
  assertFrontend(
    pendingStatusDisplay === '⏳ Đã nộp – Có minh chứng (chờ kiểm tra deadline BCNB)',
    'Pending BCNB deadline verification must display ⏳ instead of ✅',
  );
  const pendingLateStatusDisplay = vm.runInContext(
    `normalizeZaloStatusDisplay('🟡 Đã báo cáo (Nộp trễ)', {
      status: '🟡 Đã báo cáo (Nộp trễ)',
      evidence_state: 'SUBMITTED_LATE_VERIFIED',
      evidence: { date_context: { deadline_verification: 'PENDING' } }
    })`,
    harness.context,
  );
  assertFrontend(
    pendingLateStatusDisplay === '⏳ Đã báo cáo – Minh chứng hợp lệ (chờ kiểm tra deadline BCNB)',
    'Pending BCNB deadline verification must display ⏳ instead of 🟡 for provisional late reports',
  );

  vm.runInContext(
    `renderZaloScanPlan({
      available: true,
      snapshot_id: 105,
      target_count: 0,
      exempt_target_count: 1,
      required_week: { week: 42, year: 2026 },
      latest_week: { week: 43, year: 2026 },
      selected_weeks: [{ week: 42, year: 2026 }, { week: 43, year: 2026 }],
      dropped_rows: { counts: { total: 2, missing_zalo: 2 } }
    })`,
    harness.context,
  );
  const planBannerText = harness.elements.get('zalo-scan-plan').textContent;
  assertFrontend(
    planBannerText.includes('1 lớp Buổi 14 miễn báo cáo') &&
      planBannerText.includes('2 dòng bị loại cần rà soát'),
    'renderZaloScanPlan must display exempt_target_count and dropped_rows summary',
  );
}

async function checkPhase57FrontendHardening() {
  const requestedUrls = [];
  let latestJobPayload = {
    id: 501,
    job_type: 'LMS_AUTOMATION',
    status: 'SUCCESS',
    finished_at: '2020-01-01T00:00:00Z',
    results: {
      kind: 'lms_preview',
      confirmation_token: 'tok-old',
      plan: { can_confirm: true, classes_to_tick: ['VT-JSB16'] },
    },
  };
  let latestScanJobPayload = {
    id: 500,
    job_type: 'ZALO_SCAN',
    status: 'SUCCESS',
    finished_at: '2020-01-01T00:00:00Z',
    snapshot_id: 88,
    request_payload: { selective_rescan: true },
    results: [
      {
        group: 'VT-JSB16',
        person: 'GV 1',
        status: '✅ Đã nộp – Có minh chứng',
        category: 'ON_TIME',
        is_failed: false,
        snapshot_id: 88,
        scan_target: {
          week: 42,
          year: 2026,
          class_code: 'VT-JSB16',
          lesson: '4',
          class_date: '18/10/2026',
          class_date_iso: '2026-10-18',
        },
      },
    ],
  };
  const fullServerWeek42Summary = {
    week: 42,
    year: 2026,
    period_key: '2026-W42',
    selected_job_id: 500,
    lms_check_enabled: true,
    available_weeks: [{ week: 42, year: 2026, period_key: '2026-W42', label: 'W42/2026' }],
    jobs: [{ job_id: 500, status: 'SUCCESS', execution_mode: 'dry-run', selective_rescan: true, target_count: 1 }],
    summary: { total: 3 },
    lms_summary: { has_lms_data: true, ticked_count: 1, dry_run_count: 0, missing_count: 1 },
    rows: [],
    items: [
      {
        group: 'VT-JSB16',
        person: 'GV 1',
        status: '✅ Đã nộp – Có minh chứng',
        category: 'ON_TIME',
        is_failed: false,
        snapshot_id: 88,
        scan_target: {
          week: 42,
          year: 2026,
          class_code: 'VT-JSB16',
          lesson: '4',
          class_date: '18/10/2026',
          class_date_iso: '2026-10-18',
        },
      },
      {
        group: 'VT-LATE-02',
        person: 'GV 2',
        status: '🟡 Đã báo cáo (Nộp trễ)',
        category: 'LATE',
        is_failed: false,
        snapshot_id: 88,
        zalo_content_issues: [
          { code: 'ZALO_REPORT_NO_DATE', severity: 'NOTE', text: '[Zalo] Báo cáo không ghi ngày/buổi' },
        ],
        scan_target: {
          week: 42,
          year: 2026,
          class_code: 'VT-LATE-02',
          lesson: '5',
          class_date: '17/10/2026',
          class_date_iso: '2026-10-17',
        },
        evidence: {
          scanned_at: '2026-10-18T10:00:00Z',
          messages_checked: 6,
          match_strategy: 'SAME_DAY_FALLBACK',
          images: {
            report: {
              path: 'runtime/screenshots/zalo/late_report.png',
              evidence_status: 'AVAILABLE',
              sha256: 'abc123',
              size_bytes: 512,
              capture_type: 'VIEWPORT',
            },
          },
        },
      },
      {
        group: 'VT-MISS-03',
        person: 'GV 3',
        status: '❌ Chưa tìm thấy báo cáo',
        category: 'MISSING',
        is_failed: true,
        snapshot_id: 88,
        source_job_id: 500,
        scan_target: {
          week: 42,
          year: 2026,
          class_code: 'VT-MISS-03',
          lesson: '2',
          class_date: '16/10/2026',
          class_date_iso: '2026-10-16',
        },
        evidence: {
          scanned_at: '2026-10-18T10:05:00Z',
          messages_checked: 4,
          images: {
            latest: {
              path: 'runtime/screenshots/zalo/miss_latest.png',
              evidence_status: 'AVAILABLE',
              sha256: 'def456',
              size_bytes: 256,
              capture_type: 'VIEWPORT',
            },
          },
        },
      },
    ],
  };

  let preflightMockPayload = {
    status: 'GREEN',
    run_allowed: true,
    requires_confirmation: false,
    execution_mode: 'dry-run',
    checks: [],
  };
  let job510Payload = {
    id: 510,
    job_type: 'ZALO_SCAN',
    status: 'RUNNING',
    message: 'Đang quét...',
  };
  let confirmPrompts = [];
  let lmsModalShownCount = 0;
  const harness = createFrontendHarness(async (url, options = {}) => {
    requestedUrls.push(url);
    if (url === '/api/jobs/latest') {
      return { ok: true, status: 200, json: async () => latestJobPayload };
    }
    if (url === '/api/jobs/latest?job_type=ZALO_SCAN') {
      return { ok: true, status: 200, json: async () => latestScanJobPayload };
    }
    if (url.startsWith('/api/reports/weekly-summary')) {
      return { ok: true, status: 200, json: async () => fullServerWeek42Summary };
    }
    if (url === '/api/zalo-scan-plan') {
      return {
        ok: true,
        status: 200,
        json: async () => ({
          available: true,
          snapshot_id: 88,
          target_count: 3,
          lms_check_enabled: true,
          required_week: { week: 42, year: 2026 },
          latest_week: { week: 43, year: 2026 },
          selected_weeks: [
            { week: 42, year: 2026 },
            { week: 43, year: 2026 },
          ],
        }),
      };
    }
    if (url.startsWith('/api/zalo-scan-preflight')) {
      return {
        ok: true,
        status: 200,
        json: async () => preflightMockPayload,
      };
    }
    if (url === '/run-scan') {
      return { ok: true, status: 200, json: async () => ({ job_id: 510, status: 'PENDING', message: 'Đã bắt đầu quét.' }) };
    }
    if (url === '/api/zalo-manual-approve') {
      return {
        ok: true,
        status: 200,
        json: async () => ({
          job_id: 511,
          dry_run: true,
          message: 'Đã tạo job mô phỏng duyệt & tích.',
        }),
      };
    }
    if (url === '/api/jobs/510') {
      return {
        ok: true,
        status: 200,
        json: async () => job510Payload,
      };
    }
    if (url.startsWith('/api/jobs/') && url.endsWith('/targets')) {
      return {
        ok: true,
        status: 200,
        json: async () => ({
          worker_count: 2,
          summary: {
            total: 3,
            scan: { COMPLETED: 2, RUNNING: 1 },
            write: { VERIFIED: 1, DRY_RUN: 1 },
          },
          report: {
            checked: 2,
            submitted_verified: 1,
          },
          targets: [],
        }),
      };
    }
    if (url.startsWith('/api/logs')) {
      return { ok: true, status: 200, json: async () => ({ lines: [] }) };
    }
    throw new Error(`Unexpected URL in Phase 5.7 harness: ${url}`);
  });

  harness.context.confirm = msg => {
    confirmPrompts.push(String(msg));
    return true;
  };
  harness.context.showLmsReview = () => {
    lmsModalShownCount += 1;
  };

  vm.runInContext(scriptSourceByPath.get('/static/js/state.js'), harness.context);
  vm.runInContext('zaloLmsCheckEnabled = true;', harness.context);
  vm.runInContext(jobsSource, harness.context);
  await flushAsyncWork();
  harness.timers.clear();

  // 5.7.2 + 5.7.4: On page load (F5), old terminal LMS job must NOT pop modal,
  // /api/jobs/latest?job_type=ZALO_SCAN is queried, and full 3-row table is rebuilt from /api/reports/weekly-summary
  assertFrontend(
    lmsModalShownCount === 0 && harness.alerts.length === 0,
    '5.7.4: Terminal job finished before pageLoadAtMs must not re-trigger modal or alert on F5 reload',
  );
  assertFrontend(
    requestedUrls.includes('/api/jobs/latest?job_type=ZALO_SCAN') &&
      requestedUrls.some(u => u.startsWith('/api/reports/weekly-summary?week=42&year=2026')),
    '5.7.2: Page load with non-ZALO_SCAN latest job must query /api/jobs/latest?job_type=ZALO_SCAN and weekly-summary',
  );
  assertFrontend(
    vm.runInContext('latestZaloResults.length', harness.context) === 3 &&
      vm.runInContext('isHistoricalWeekViewActive()', harness.context) === false,
    '5.7.2: F5 after selective rescan must rebuild all 3 server rows in live mode without in-memory baseline',
  );

  // 5.7.7: KPI separates count-late (neutral) from count-failed, NOTE issues render neutral Ghi chú QC, dead CSV builders removed
  assertFrontend(
    harness.elements.get('count-total').innerText === 3 &&
      harness.elements.get('count-success').innerText === 1 &&
      harness.elements.get('count-late').innerText === 1 &&
      harness.elements.get('count-failed').innerText === 1,
    '5.7.7: KPI must separate count-late (1) from count-failed (1) and count-success (1)',
  );
  const lateRowCell = harness.elements.get('results-table').children[1].children[3];
  const lateRowTexts = lateRowCell.children.map(ch => ch.textContent || ch.innerText || '').join(' | ');
  assertFrontend(
    lateRowTexts.includes('Ghi chú QC: [Zalo] Báo cáo không ghi ngày/buổi') &&
      !lateRowTexts.includes('Vấn đề:'),
    '5.7.7: Row with only NOTE severity issues must render neutral Ghi chú QC instead of Vấn đề',
  );
  const lateEvidenceTooltip = harness.elements.get('results-table').children[1].children[4].children[0].children[0].title || '';
  assertFrontend(
    lateEvidenceTooltip.includes('\n') && !lateEvidenceTooltip.includes('\\n'),
    '5.7.7: Evidence tooltip must join lines with real newline instead of literal \\n',
  );
  assertFrontend(
    vm.runInContext(
      'typeof buildWeeklySummaryCsv === "undefined" && typeof WEEKLY_CSV_HEADERS === "undefined" && typeof isFailedWeeklySummaryRow === "undefined"',
      harness.context,
    ) === true,
    '5.7.7: Dead client-side CSV builders and duplicate status helpers must be removed',
  );

  // 5.7.1: Stale plan preserves required_week, renders "Kế hoạch đã cũ — Dò lại" + observed_at, and disables scan button
  vm.runInContext(
    `renderZaloScanPlan({
      available: false,
      stale: true,
      reason_code: 'SCAN_PLAN_STALE',
      observed_at: '2026-10-18T08:30:00Z',
      required_week: { week: 42, year: 2026 },
      latest_week: { week: 43, year: 2026 },
      selected_weeks: [{ week: 42, year: 2026 }, { week: 43, year: 2026 }]
    })`,
    harness.context,
  );
  assertFrontend(
    vm.runInContext('zaloScanPlan && zaloScanPlan.required_week && zaloScanPlan.required_week.week', harness.context) === 42 &&
      harness.elements.get('zalo-scan-plan').textContent.includes('Kế hoạch đã cũ — Dò lại') &&
      harness.elements.get('zalo-scan-plan').textContent.includes('2026-10-18T08:30:00Z') &&
      harness.elements.get('scan-button').disabled === true,
    '5.7.1: Stale plan must preserve required_week, show "Kế hoạch đã cũ — Dò lại" + observed_at, and disable scan button',
  );

  // 5.7.5: Row rescan button is disabled when plan is stale, and enabled when plan + preflight are runnable;
  // currentJobActive = true locks all primary and row-level action buttons.
  vm.runInContext('renderZaloResults(latestZaloResults, true)', harness.context);
  const missRowRescanBtnWhenStale = harness.context.document.querySelectorAll('.btn-row-rescan')[0];
  assertFrontend(
    Boolean(missRowRescanBtnWhenStale) && missRowRescanBtnWhenStale.disabled === true,
    '5.7.5: Row rescan button must be disabled when scan plan is stale',
  );
  vm.runInContext(
    `renderZaloPreflight({
      status: 'GREEN',
      run_allowed: true,
      requires_confirmation: false,
      execution_mode: 'dry-run',
      checks: []
    });
    renderZaloScanPlan({
      available: true,
      snapshot_id: 88,
      target_count: 3,
      required_week: { week: 42, year: 2026 },
      latest_week: { week: 43, year: 2026 },
      selected_weeks: [{ week: 42, year: 2026 }, { week: 43, year: 2026 }]
    })`,
    harness.context,
  );
  const missRowRescanBtnWhenRunnable = harness.context.document.querySelectorAll('.btn-row-rescan')[0];
  assertFrontend(
    Boolean(missRowRescanBtnWhenRunnable) && missRowRescanBtnWhenRunnable.disabled === false,
    '5.7.5: Row rescan button must enable when scan plan and preflight become runnable',
  );
  vm.runInContext('currentJobActive = true; applyZaloRunState();', harness.context);
  assertFrontend(
    harness.elements.get('btn-discover').disabled === true &&
      harness.elements.get('btn-scan').disabled === true &&
      harness.elements.get('btn-lms-run').disabled === true &&
      harness.elements.get('btn-rescan-failed').disabled === true &&
      missRowRescanBtnWhenRunnable.disabled === true,
    '5.7.5: currentJobActive = true must lock primary buttons and row-level action buttons',
  );
  vm.runInContext('currentJobActive = false; applyZaloRunState();', harness.context);

  // 5.7.5: Dry-run manual approve hides "✅ Duyệt & Tích" button after simulation, even after weekly-summary reload
  assertFrontend(
    harness.context.document.querySelectorAll('.btn-row-manual-approve').length === 1,
    '5.7.5: Unsimulated MISSING row with evidence must initially show "✅ Duyệt & Tích" button',
  );
  vm.runInContext(
    `applyManualApprovePayload({
      kind: 'zalo_manual_approve',
      target_key: '2026-W42|VT-MISS-03|2|2026-10-16',
      dry_run: true,
      outcome: 'SKIPPED_DRY_RUN',
      source_job_id: 500
    })`,
    harness.context,
  );
  await vm.runInContext('refreshZaloRequiredWeekSummary(zaloScanPlan, { keepLiveMode: true, silent: true })', harness.context);
  const manualApproveBtnsAfterDryRun = harness.context.document.querySelectorAll('.btn-row-manual-approve');
  assertFrontend(
    manualApproveBtnsAfterDryRun.length === 0,
    '5.7.5: Dry-run manual approve must hide "✅ Duyệt & Tích" button for the simulated target even after server summary reload',
  );

  // 5.7.6: YELLOW preflight confirmation lists warning messages/actions, and compact strip updates on main tab
  preflightMockPayload = {
    status: 'YELLOW',
    run_allowed: true,
    requires_confirmation: true,
    mode: 'production',
    execution_mode: 'production',
    checks: [
      { code: 'SCAN_PLAN_DROPPED_ROWS', status: 'YELLOW', message: 'Có 2 dòng bị loại khỏi kế hoạch', action: 'Kiểm tra danh sách dòng rơi' },
      { code: 'ZALO_SESSION_WARN', status: 'YELLOW', message: 'Phiên Zalo sắp hết hạn', action: 'Mở lại trình duyệt nếu cần' },
    ],
  };
  await vm.runInContext('refreshCurrentZaloPreflight()', harness.context);
  harness.elements.get('dashboard-progress-strip-text').classList.add('hidden');
  await vm.runInContext('refreshZaloTargetProgress({ id: 510, job_type: "ZALO_SCAN", status: "RUNNING" })', harness.context);
  assertFrontend(
    harness.elements.get('dashboard-preflight-pill').textContent.includes('Có cảnh báo — cần xác nhận') &&
      harness.elements.get('dashboard-preflight-drawer').classList.contains('hidden') === false &&
      harness.elements.get('dashboard-preflight-drawer-checks').children.length === 2 &&
      harness.elements.get('dashboard-progress-strip-text').classList.contains('hidden') === false &&
      harness.elements.get('dashboard-progress-strip-text').textContent.includes('Tiến độ: 2/3 đã kiểm tra'),
    '5.7.6: Main dashboard compact strip must display preflight pill, drawer checks, and unhide batch progress',
  );
  confirmPrompts = [];
  await vm.runInContext('startScan()', harness.context);
  assertFrontend(
    confirmPrompts.length === 1 &&
      confirmPrompts[0].includes('• Có 2 dòng bị loại khỏi kế hoạch — Kiểm tra danh sách dòng rơi') &&
      confirmPrompts[0].includes('• Phiên Zalo sắp hết hạn — Mở lại trình duyệt nếu cần'),
    '5.7.6: YELLOW confirmation prompt must list all warning messages and actions',
  );

  // 5.7.2 (P1 regression): Active selective ZALO_SCAN job 510 transitioning RUNNING -> SUCCESS with 1 row
  // must await refreshZaloRequiredWeekSummary AFTER renderZaloResults and end with all 3 server rows
  await vm.runInContext('updateDashboardData()', harness.context);
  job510Payload = {
    id: 510,
    job_type: 'ZALO_SCAN',
    status: 'SUCCESS',
    message: 'Đã quét xong 1 lớp.',
    results: {
      selective_rescan: true,
      snapshot_id: 88,
      items: [fullServerWeek42Summary.items[0]],
    },
  };
  await vm.runInContext('updateDashboardData()', harness.context);
  await flushAsyncWork();
  assertFrontend(
    vm.runInContext('latestZaloResults.length', harness.context) === 3,
    '5.7.2: Terminal selective ZALO_SCAN must await server weekly-summary after renderZaloResults and keep all 3 rows',
  );

  // 5.7.7 (P2 regression): Row with category DONE or EXEMPT but is_failed=true (LMS/QC FAIL issue) must count in count-failed
  vm.runInContext(
    `renderZaloResults([
      {
        group: 'VT-DONE-FAIL',
        person: 'GV 4',
        status: '✅ Đã nộp – Có minh chứng',
        category: 'DONE',
        is_failed: true,
        lms_quality_issues: [{ code: 'LMS_MISSING_CONTENT', severity: 'FAIL', text: '[LMS] Chưa ghi nội dung bài học' }],
        scan_target: { week: 42, year: 2026, class_code: 'VT-DONE-FAIL', lesson: '3', class_date: '18/10/2026', class_date_iso: '2026-10-18' }
      },
      {
        group: 'VT-EXEMPT-FAIL',
        person: 'GV 5',
        status: '✅ Miễn báo cáo (Buổi 14)',
        category: 'EXEMPT',
        is_failed: true,
        lms_status: '❌ Chưa nhận xét LMS',
        scan_target: { week: 42, year: 2026, class_code: 'VT-EXEMPT-FAIL', lesson: '14', class_date: '18/10/2026', class_date_iso: '2026-10-18' }
      }
    ], true)`,
    harness.context,
  );
  assertFrontend(
    harness.elements.get('count-failed').innerText === 2 &&
      harness.elements.get('count-success').innerText === 0 &&
      harness.elements.get('count-exempt').innerText === 0,
    '5.7.7: Rows with category DONE or EXEMPT and is_failed=true must increment count-failed, matching filter',
  );
  vm.runInContext(
    `renderZaloResults([
      {
        group: 'VT-NOT-SCANNED',
        person: 'GV 6',
        status: '⏳ Chưa quét Zalo',
        category: 'NOT_SCANNED',
        is_failed: false,
        scan_target: { week: 42, year: 2026, class_code: 'VT-NOT-SCANNED', lesson: '1', class_date: '18/10/2026', class_date_iso: '2026-10-18' }
      }
    ], true)`,
    harness.context,
  );
  assertFrontend(
    harness.elements.get('count-failed').innerText === 0 &&
      harness.elements.get('count-total').innerText === 1,
    '5.7.7: Row with category NOT_SCANNED and is_failed=false must not increment count-failed',
  );

  // 5.7.3: Clicking ⟳ (loadWeeklyHistorySummary()) preserves live mode when in live mode,
  // and preserves historical mode when in historical mode; polling does not clear historical mode.
  harness.elements.get('history-week-select').value = '';
  await vm.runInContext('loadWeeklyHistorySummary()', harness.context);
  assertFrontend(
    vm.runInContext('isHistoricalWeekViewActive()', harness.context) === false,
    '5.7.3: Clicking ⟳ in live mode must keep live mode active',
  );
  harness.elements.get('history-week-select').value = '2026-W42';
  await vm.runInContext('loadWeeklyHistorySummary()', harness.context);
  assertFrontend(
    vm.runInContext('isHistoricalWeekViewActive()', harness.context) === true,
    '5.7.3: Clicking ⟳ with selected historical week must keep historical mode active',
  );
  await vm.runInContext('updateDashboardData()', harness.context);
  assertFrontend(
    vm.runInContext('isHistoricalWeekViewActive()', harness.context) === true,
    '5.7.3: Polling updateDashboardData() must not clear historical week view',
  );

  // 5.8.5: System-wide LMS outage flag (lms_fetch_unavailable=true) shows general UI warning on status badge
  vm.runInContext(
    `renderZaloResults([
      {
        group: 'VT-OUTAGE-01',
        person: 'GV Outage',
        status: '✅ Đã báo cáo – Minh chứng hợp lệ',
        category: 'DONE',
        is_failed: false,
        lms_fetch_unavailable: true,
        lms_quality_issues: [{ code: 'LMS_MANUAL_CHECK', severity: 'NOTE', text: '[LMS] Không tải được đầy đủ dữ liệu buổi học từ LMS, cần kiểm tra thủ công' }],
        scan_target: { week: 42, year: 2026, class_code: 'VT-OUTAGE-01', lesson: '1', class_date: '18/10/2026', class_date_iso: '2026-10-18', lms_fetch_unavailable: true }
      }
    ], true, { lmsFetchUnavailable: true })`,
    harness.context,
  );
  assertFrontend(
    harness.elements.get('weekly-history-status-badge').textContent.includes('Không tải được dữ liệu LMS toàn hệ thống'),
    '5.8.5: Status badge must display general LMS outage warning when lms_fetch_unavailable is true',
  );
  assertFrontend(
    harness.elements.get('count-failed').innerText === 0 &&
      harness.elements.get('count-success').innerText === 1,
    '5.8.5: Row with LMS_MANUAL_CHECK NOTE must stay is_failed=false and count as success',
  );

  // Evidence viewer zoom controls: openImageModal resets to 100%, toggleImageModalZoom cycles 100% -> 185% -> 260% -> 100%
  vm.runInContext(scriptSourceByPath.get('/static/js/modals.js'), harness.context);
  vm.runInContext(
    `openImageModal('/screenshots/test.png')`,
    harness.context,
  );
  assertFrontend(
    harness.elements.get('modal-image-zoom-label').textContent === '100%' &&
      harness.elements.get('modal-image').style.width === '' &&
      harness.elements.get('modal-image').style.flexShrink === '0' &&
      harness.elements.get('modal-image').classList.contains('max-w-full') &&
      harness.elements.get('modal-image').classList.contains('max-h-[82dvh]'),
    'openImageModal must initialize evidence image at 100% fit-to-frame zoom',
  );
  vm.runInContext(`toggleImageModalZoom()`, harness.context);
  assertFrontend(
    harness.elements.get('modal-image-zoom-label').textContent === '185%' &&
      harness.elements.get('modal-image').style.width === '185%' &&
      harness.elements.get('modal-image').style.maxWidth === 'none' &&
      harness.elements.get('modal-image').style.flexShrink === '0' &&
      !harness.elements.get('modal-image').classList.contains('max-w-full') &&
      !harness.elements.get('modal-image').classList.contains('max-h-[82dvh]'),
    'toggleImageModalZoom must zoom in to 185% on first click and remove max-w-full/max-h constraints',
  );
  vm.runInContext(`stepImageModalZoom(1)`, harness.context);
  assertFrontend(
    harness.elements.get('modal-image-zoom-label').textContent === '225%' &&
      harness.elements.get('modal-image').style.width === '225%',
    'stepImageModalZoom(1) must step zoom up to 225%',
  );
  vm.runInContext(`stepImageModalZoom(1)`, harness.context);
  assertFrontend(
    harness.elements.get('modal-image-zoom-label').textContent === '260%' &&
      harness.elements.get('modal-image').style.width === '260%',
    'stepImageModalZoom(1) must step zoom up to 260%',
  );
  vm.runInContext(`resetImageModalZoom()`, harness.context);
  assertFrontend(
    harness.elements.get('modal-image-zoom-label').textContent === '100%' &&
      harness.elements.get('modal-image').style.width === '' &&
      harness.elements.get('modal-image').classList.contains('max-w-full') &&
      harness.elements.get('modal-image').classList.contains('max-h-[82dvh]'),
    'resetImageModalZoom must restore 100% fit-to-frame zoom and max-w-full/max-h classes',
  );

  // DEC-042: LMS_SPCK_MISSING (0/N) marks row failed and evaluation status '❌ Chưa nộp SPCK trên LMS';
  // LMS_SPCK_NOTE keeps row non-failed with severity NOTE
  const spckFrontendCheck = vm.runInContext(
    `(() => {
      const failRow = {
        group: 'VT-JSB15',
        person: 'GV SPCK',
        status: '✅ Miễn báo cáo (Buổi 14)',
        evidence_state: 'LESSON_14_EXEMPTION',
        lms_status: '✅ Đã nộp LMS',
        lms_quality_issues: [{ code: 'LMS_SPCK_MISSING', severity: 'FAIL', text: '[LMS] Chưa nộp SPCK (6/6 HS)' }],
        scan_target: { week: 11, year: 2026, class_code: 'VT-JSB15', lesson: '14', class_date: '15/03/2026', class_date_iso: '2026-03-15' }
      };
      const noteRow = {
        group: 'VT-JSB15',
        person: 'GV SPCK',
        status: '✅ Miễn báo cáo (Buổi 14)',
        evidence_state: 'LESSON_14_EXEMPTION',
        lms_status: '✅ Đã nộp LMS',
        lms_quality_issues: [{ code: 'LMS_SPCK_NOTE', severity: 'NOTE', text: '[LMS] SPCK Buổi 14 thiếu link YouTube (6/6 HS)' }],
        scan_target: { week: 11, year: 2026, class_code: 'VT-JSB15', lesson: '14', class_date: '15/03/2026', class_date_iso: '2026-03-15' }
      };
      const commentMissingRow = {
        group: 'VT-C4K-GA38',
        person: 'GV SPCK',
        status: '✅ Đã báo cáo',
        evidence_state: 'SUBMITTED_VERIFIED',
        lms_status: '✅ Đã nộp LMS',
        lms_quality_issues: [{ code: 'LMS_SPCK_COMMENT_MISSING', severity: 'FAIL', text: '[LMS] SPCK chưa có nhận xét (1/2 HS)' }],
        scan_target: { week: 45, year: 2026, class_code: 'VT-C4K-GA38', lesson: '13', class_date: '08/11/2026', class_date_iso: '2026-11-08' }
      };
      const phase65NotesRow = {
        group: 'VT-C4K-CSA04-HB',
        person: 'GV Note',
        status: '✅ Đã báo cáo',
        evidence_state: 'SUBMITTED_VERIFIED',
        lms_status: '✅ Đã nộp LMS',
        lms_quality_issues: [
          { code: 'LMS_SUMMARY_NOTE', severity: 'NOTE', text: '[LMS] Chưa ghi nội dung bài học' },
          { code: 'LMS_COMMENT_NOTE', severity: 'NOTE', text: '[LMS] Nhận xét sơ sài (1/4 HS)' },
          { code: 'LMS_ATTENDANCE_CONFLICT_NOTE', severity: 'NOTE', text: '[LMS] Lỗi điểm danh: tích Đi học/Đến muộn nhưng nhận xét ghi học viên nghỉ (1 HS)' },
        ],
        scan_target: { week: 45, year: 2026, class_code: 'VT-C4K-CSA04-HB', lesson: '4', class_date: '07/11/2026', class_date_iso: '2026-11-07' }
      };
      return {
        failIsFailed: resolveRowIsFailed(failRow),
        failSev: resolveRowIssueSeverity(failRow),
        failEval: resolveDashboardRowEvaluationStatus(failRow),
        noteIsFailed: resolveRowIsFailed(noteRow),
        noteSev: resolveRowIssueSeverity(noteRow),
        noteEval: resolveDashboardRowEvaluationStatus(noteRow),
        commentMissingIsFailed: resolveRowIsFailed(commentMissingRow),
        commentMissingSev: resolveRowIssueSeverity(commentMissingRow),
        commentMissingEval: resolveDashboardRowEvaluationStatus(commentMissingRow),
        phase65NotesIsFailed: resolveRowIsFailed(phase65NotesRow),
        phase65NotesSev: resolveRowIssueSeverity(phase65NotesRow),
      };
    })()`,
    harness.context,
  );
  assertFrontend(
    spckFrontendCheck.failIsFailed === true &&
      spckFrontendCheck.failSev === 'FAIL' &&
      spckFrontendCheck.failEval === '⚠️ Chưa nộp SPCK trên LMS' &&
      spckFrontendCheck.noteIsFailed === false &&
      spckFrontendCheck.noteSev === 'NOTE' &&
      spckFrontendCheck.noteEval === '✅ Đã hoàn thành nhận xét' &&
      spckFrontendCheck.commentMissingIsFailed === true &&
      spckFrontendCheck.commentMissingSev === 'FAIL' &&
      spckFrontendCheck.commentMissingEval === '⚠️ SPCK chưa có nhận xét trên LMS' &&
      spckFrontendCheck.phase65NotesIsFailed === false &&
      spckFrontendCheck.phase65NotesSev === 'NOTE',
    'DEC-042 & Phase 6.5: LMS_SPCK_MISSING / LMS_SPCK_COMMENT_MISSING must resolve to FAIL with ⚠️ warning eval status, while LMS_SPCK_NOTE / LMS_SUMMARY_NOTE / LMS_COMMENT_NOTE / LMS_ATTENDANCE_CONFLICT_NOTE must resolve to NOTE',
  );
  const attendanceReportingCheck = vm.runInContext(
    `(() => {
      const row = {
        status: '✅ Đã báo cáo', evidence_state: 'SUBMITTED_VERIFIED',
        lms_status: '❌ Chưa nộp LMS', nx_lms_checked: false,
        evaluation_status: '❌ Chưa nộp SPCK trên LMS',
        lms_attendance: {status: 'VERIFIED', attended_count: 7, absent_count: 1, unverified_count: 0},
        lms_comments: {status: 'COMPLETE', submitted_count: 7, exempt_count: 1},
        lms_spck: {status: 'COMPLETE', submitted_count: 7, attended_count: 7, exempt_count: 1},
        qc_issue_note: '[LMS] Chưa nộp SPCK (8/8 HS)',
        lms_quality_issues: [{code: 'LMS_QUALITY_FAIL', severity: 'NOTE', text: '[LMS] Nhận xét thiếu ý (2/7 HS)'}]
      };
      const complete = resolveDashboardRowLmsStatus(row) === '✅ Đã nhận xét 7/7 HS đi học'
        && !resolveDashboardRowLmsStatus(row).includes('HS nghỉ miễn')
        && !resolveRowIsFailed(row) && resolveRowIssueSeverity(row) === 'NOTE'
        && resolveDashboardRowEvaluationStatus(row).includes('SPCK 7/7 HS đi học')
        && !resolveDashboardRowEvaluationStatus(row).includes('HS nghỉ miễn')
        && resolveDashboardRowIssueDescription(row).includes('Nhận xét thiếu ý (2/7 HS)');
      row.lms_comments.status = 'EXEMPT'; row.lms_spck.status = 'EXEMPT'; row.lms_attendance.status = 'EXEMPT';
      const exempt = !resolveRowIsFailed(row) && resolveDashboardRowEvaluationStatus(row).includes('Không áp dụng');
      row.lms_comments.status = 'UNVERIFIED'; row.lms_spck.status = 'UNVERIFIED';
      const unknown = !resolveRowIsFailed(row) && resolveDashboardRowEvaluationStatus(row).includes('Chờ xác minh');
      row.evidence_state = 'NOT_FOUND_VERIFIED';
      const missingZalo = resolveRowIsFailed(row)
        && resolveDashboardRowEvaluationStatus({
          status: '❌ Chưa tìm thấy trong khoảng đã kiểm chứng',
          evidence_state: 'NOT_FOUND_VERIFIED',
          lms_status: 'Chưa quét LMS',
        }) === '❌ Chưa hoàn thành nhận xét'
        && resolveRowCategory({
          status: '❌ Chưa tìm thấy trong khoảng đã kiểm chứng – Có minh chứng',
          evidence_state: 'NOT_FOUND_VERIFIED',
          scan_status: 'VERIFIED',
          write_status: 'FAILED_BEFORE_WRITE',
          bcnb_update_state: 'FAILED_BEFORE_WRITE',
          error_code: 'EVIDENCE_NOT_READY',
          category: 'REVIEW',
          lesson: '13',
        }) === 'MISSING'
        && resolveRowCategory({
          status: '❌ Chưa tìm thấy trong khoảng đã kiểm chứng – Có minh chứng',
          evidence_state: 'NOT_FOUND_VERIFIED',
          scan_status: 'VERIFIED',
          write_status: 'FAILED_BEFORE_WRITE',
          bcnb_update_state: 'FAILED_BEFORE_WRITE',
          error_code: 'EVIDENCE_NOT_READY',
          category: 'REVIEW',
          manual_approved: true,
          lesson: '13',
        }) === 'DONE'
        && resolveRowCategory({
          status: '❌ Chưa tìm thấy trong khoảng đã kiểm chứng – Có minh chứng',
          evidence_state: 'NOT_FOUND_VERIFIED',
          scan_status: 'VERIFIED',
          write_status: 'FAILED_BEFORE_WRITE',
          bcnb_update_state: 'FAILED_BEFORE_WRITE',
          error_code: 'EVIDENCE_NOT_READY',
          category: 'REVIEW',
          lesson: '14',
        }) === 'EXEMPT'
        && resolveRowCategory({
          status: '❌ Chưa tìm thấy trong khoảng đã kiểm chứng – Có minh chứng',
          evidence_state: 'NOT_FOUND_VERIFIED',
          scan_status: 'VERIFIED',
          bcnb_update_state: 'FAILED_BEFORE_WRITE',
          write_status: 'OUTCOME_UNKNOWN',
          error_code: 'EVIDENCE_NOT_READY',
          category: 'REVIEW',
          lesson: '13',
        }) === 'REVIEW'
        && resolveRowCategory({
          status: '❌ Chưa tìm thấy trong khoảng đã kiểm chứng – Có minh chứng',
          evidence_state: 'NOT_FOUND_VERIFIED',
          scan_status: 'VERIFIED',
          write_status: 'FAILED_BEFORE_WRITE',
          error_code: 'BCNB_WRITE_FAILED',
          lesson: '13',
        }) === 'REVIEW';
      row.evidence_state = 'SUBMITTED_VERIFIED'; row.lms_comments.status = 'MISSING';
      row.evaluation_status = '❌ Chưa nộp SPCK trên LMS';
      const missingLms = resolveRowIsFailed(row)
        && resolveDashboardRowEvaluationStatus(row) === '⏳ Đã hoàn tất nhận xét Zalo, chưa nhận xét LMS'
        && resolveDashboardRowEvaluationStatus({
          status: '✅ Đã báo cáo',
          evidence_state: 'SUBMITTED_VERIFIED',
          lms_comments: { status: 'MISSING', submitted_count: 2 },
          lms_spck: { status: 'MISSING', submitted_count: 0, attended_count: 4, exempt_count: 0 },
          lms_quality_issues: [{ code: 'LMS_SPCK_MISSING', severity: 'FAIL', text: '[LMS] Chưa nộp SPCK (4/4 HS)' }],
        }) === '⏳ Chờ xác minh điểm danh/nhận xét LMS'
        && resolveDashboardRowEvaluationStatus({
          status: '✅ Đã báo cáo',
          evidence_state: 'SUBMITTED_VERIFIED',
          lms_status: '⚠️ Cần kiểm tra LMS',
          evaluation_status: '❌ Chưa nộp SPCK trên LMS',
        }) === '⚠️ Đã nhận xét Zalo, LMS cần kiểm tra';
      const searchEl = document.getElementById('searchInput');
      if (searchEl) searchEl.value = '';
      renderZaloResults([
        {
          group: 'VT-SPCK-WARN-01',
          person: 'GV SPCK',
          status: '✅ Đã báo cáo',
          evidence_state: 'SUBMITTED_VERIFIED',
          lms_status: '✅ Đã nộp LMS',
          lms_quality_issues: [
            { code: 'LMS_SPCK_MISSING', severity: 'FAIL', text: '[LMS] Chưa nộp SPCK (4/4 HS)' },
          ],
          scan_target: { week: 42, year: 2026, class_code: 'VT-SPCK-WARN-01', lesson: '12', class_date: '18/10/2026', class_date_iso: '2026-10-18' },
        },
      ], true, { snapshotId: 88, periodKey: '2026-W42' });
      const spckRow = document.getElementById('results-table').children[0];
      const spckIssueChild = spckRow && spckRow.children[3]
        ? spckRow.children[3].children.find(ch => String(ch.textContent || '').startsWith('Vấn đề:'))
        : null;
      const spckAmberUi = Boolean(spckIssueChild && String(spckIssueChild.className || '').includes('text-amber-700'));
      const manual = !hasRowSpckMissingFail({qc_issue_note: '[LMS] Chưa nộp SPCK (8/8 HS)'});
      return complete && exempt && unknown && missingZalo && missingLms && spckAmberUi && manual;
    })()`,
    harness.context,
  );
  assertFrontend(attendanceReportingCheck, 'attendance counts, exemptions, uncertain evidence, quality NOTE, and real missing submissions must remain distinct');
}

async function checkTodayLivePageWorkflow() {
  const syncPayloads = [];
  const confirmPrompts = [];
  const overviewUrls = [];
  let overviewCallCount = 0;
  let nextTodayJobId = 777;

  const sampleOverview = {
    target_date_iso: '2026-11-14',
    today_iso: '2026-11-14',
    is_today: true,
    lms_check_enabled: true,
    scope: 'current_week',
    scope_week: { week: 46, year: 2026 },
    scope_label: 'Tuần thực tế W46/2026',
    execution_mode: 'production',
    snapshot: {
      snapshot_id: 55,
      observed_at: '2026-11-14T12:00:00Z',
      is_stale: false,
      required_week: { week: 45, year: 2026 },
      latest_week: { week: 46, year: 2026 },
    },
    latest_sync_job: {
      job_id: 801,
      status: 'SUCCESS',
      check_only: true,
      execution_mode: 'dry-run',
      bcnb_summary: { updated_count: 1, lms_updated_count: 1 },
    },
    kpis: {
      total: { count: 3, upcoming: 0, ongoing: 1, ended: 2, time_unknown: 0, missing_zalo_group: 0 },
      zalo: { submitted_or_exempt: 2, done: 1, late: 0, exempt: 1, failed: 1, missing: 1, review: 0, deferred: 0, not_scanned: 0, nx_zalo_checked: 1 },
      lms: { evaluated: 2, ready_for_tick: 1, nx_lms_checked: 0, comment_issue_count: 1, attendance_unverified: 1 },
      spck_b12_14: { total: 2, coding_total: 1, coding_complete: 0, coding_incomplete: 1, robotics_total: 0, robotics_complete: 0, robotics_incomplete: 0, exempt_course_total: 1 },
      bcnb_pending: { need_nx_zalo: 1, need_nx_lms: 1, total_pending_rows: 2, completed_both_count: 1 },
    },
    items: [
      {
        target_key: '2026:46:VT-JSB15:13:2026-11-14',
        week: 46,
        year: 2026,
        week_label: 'W46/2026',
        is_current_week: true,
        class_code: 'VT-JSB15',
        lesson: '13',
        lesson_num: 13,
        class_date: '14/11/2026',
        class_date_iso: '2026-11-14',
        group_name: '[VT]-JSB15-17h30 <script>x</script>',
        person: 'GV Coding',
        missing_zalo_group: false,
        phase: 'ENDED',
        phase_label: 'Đã tan ca',
        eligible_for_sync: true,
        start_hm: '17:30',
        end_hm: '19:30',
        time_range_display: '17:30 – 19:30',
        time_source: 'LMS_SLOT',
        is_coding: true,
        is_robotics: false,
        spck_exempt_course: false,
        is_spck_session: true,
        requires_spck: true,
        zalo_category: 'DONE',
        zalo_status_label: '✅ Đã báo cáo',
        nx_zalo_checked: false,
        screenshot_url: '/api/evidence/801/proof.png',
        lms_checked: true,
        lms_fetch_unavailable: false,
        lms_status_text: '❌ Thiếu SPCK B13',
        lms_attendance: { status: 'UNVERIFIED', attended_count: 4, absent_count: 0 },
        lms_comments: { status: 'MISSING', submitted_count: 2, exempt_count: 0 },
        lms_spck: {
          status: 'MISSING',
          submitted_count: 0,
          attended_count: 4,
          exempt_count: 0,
          missing_comment_count: 4,
          is_spck_session: true,
          requires_spck: true,
          spck_exempt_course: false,
          summary_text: '❌ Chưa nộp SPCK (4/4 HS)',
          detail_notes: ['[LMS] Chưa nộp SPCK Buổi 13'],
        },
        nx_lms_checked: false,
        lms_ready_for_tick: false,
        lms_ready_reason: 'Chưa đủ nhận xét LMS',
        issues: [{ code: 'LMS_SPCK_MISSING', severity: 'FAIL', text: '[LMS] Chưa nộp SPCK (4/4 HS)' }],
        fail_count: 1,
        note_count: 0,
        bcnb_completed_both: false,
      },
      {
        target_key: '2026:45:VT-PTB02:14:2026-11-14',
        week: 45,
        year: 2026,
        week_label: 'W45/2026',
        is_current_week: false,
        class_code: 'VT-PTB02',
        lesson: '14',
        lesson_num: 14,
        class_date: '14/11/2026',
        class_date_iso: '2026-11-14',
        group_name: '[VT]-PTB02-19h00',
        person: 'GV PTB',
        missing_zalo_group: false,
        phase: 'ENDED',
        phase_label: 'Đã tan ca',
        eligible_for_sync: true,
        start_hm: '19:00',
        end_hm: '21:00',
        time_range_display: '19:00 – 21:00',
        time_source: 'ZALO_GROUP',
        is_coding: true,
        is_robotics: false,
        spck_exempt_course: true,
        is_spck_session: true,
        requires_spck: false,
        zalo_category: 'EXEMPT',
        zalo_status_label: '⚪ Miễn B14',
        nx_zalo_checked: true,
        lms_checked: true,
        lms_fetch_unavailable: false,
        lms_status_text: '✅ Đủ ĐD & NX LMS',
        lms_attendance: { status: 'VERIFIED', attended_count: 5, absent_count: 0 },
        lms_comments: { status: 'COMPLETE', submitted_count: 5, exempt_count: 0 },
        lms_spck: {
          status: 'NOT_REQUIRED',
          is_spck_session: true,
          requires_spck: false,
          spck_exempt_course: true,
          summary_text: '',
          detail_notes: [],
        },
        nx_lms_checked: false,
        lms_ready_for_tick: true,
        lms_ready_reason: '',
        issues: [],
        fail_count: 0,
        note_count: 0,
        bcnb_completed_both: false,
      },
      {
        target_key: '2026:46:VT-C4K09:05:2026-11-14',
        week: 46,
        year: 2026,
        week_label: 'W46/2026',
        is_current_week: true,
        class_code: 'VT-C4K09',
        lesson: '5',
        lesson_num: 5,
        class_date: '14/11/2026',
        class_date_iso: '2026-11-14',
        group_name: '[VT]-C4K09-18h30',
        person: 'GV Đang Học',
        missing_zalo_group: false,
        phase: 'ONGOING',
        phase_label: 'Đang diễn ra',
        eligible_for_sync: false,
        start_hm: '18:30',
        end_hm: '20:30',
        time_range_display: '18:30 – 20:30',
        time_source: 'LMS_SLOT',
        is_coding: true,
        is_robotics: false,
        spck_exempt_course: false,
        is_spck_session: false,
        requires_spck: false,
        zalo_category: 'deferred',
        zalo_status_label: '⏳ Chưa tới giờ kiểm tra',
        nx_zalo_checked: null,
        lms_checked: false,
        lms_fetch_unavailable: false,
        lms_status_text: '⏳ Đang chờ điểm danh / nhận xét LMS',
        lms_spck: { status: 'NOT_APPLICABLE', is_spck_session: false, requires_spck: false, spck_exempt_course: false, summary_text: '—' },
        nx_lms_checked: null,
        lms_ready_for_tick: false,
        issues: [],
        fail_count: 0,
        note_count: 0,
        bcnb_completed_both: false,
      },
    ],
  };

  const dateScopeOverview = {
    target_date_iso: '2026-11-15',
    today_iso: '2026-11-14',
    is_today: false,
    lms_check_enabled: true,
    scope: 'date',
    scope_week: { week: 46, year: 2026 },
    scope_label: 'Ngày 2026-11-15',
    execution_mode: 'production',
    snapshot: sampleOverview.snapshot,
    latest_sync_job: sampleOverview.latest_sync_job,
    kpis: {
      total: { count: 2, upcoming: 0, ongoing: 0, ended: 2, time_unknown: 0, missing_zalo_group: 0 },
      zalo: { submitted_or_exempt: 1, done: 1, late: 0, exempt: 0, failed: 1, missing: 1, review: 0, deferred: 0, not_scanned: 0, nx_zalo_checked: 1 },
      lms: { evaluated: 2, ready_for_tick: 1, nx_lms_checked: 1, comment_issue_count: 0, attendance_unverified: 0 },
      spck_b12_14: { total: 0, coding_total: 0, coding_complete: 0, coding_incomplete: 0, robotics_total: 0, robotics_complete: 0, robotics_incomplete: 0, exempt_course_total: 0 },
      bcnb_pending: { need_nx_zalo: 1, need_nx_lms: 0, total_pending_rows: 1, completed_both_count: 1 },
    },
    items: [
      {
        target_key: '2026:46:VT-DONE01:06:2026-11-15',
        week: 46,
        year: 2026,
        week_label: 'W46/2026',
        is_current_week: true,
        class_code: 'VT-DONE01',
        lesson: '6',
        lesson_num: 6,
        class_date: '15/11/2026',
        class_date_iso: '2026-11-15',
        group_name: '[VT]-DONE01-09h00',
        person: 'GV Đủ Tick',
        missing_zalo_group: false,
        phase: 'ENDED',
        phase_label: 'Đã tan ca',
        eligible_for_sync: true,
        start_hm: '09:00',
        end_hm: '11:00',
        time_range_display: '09:00 – 11:00',
        time_source: 'LMS_SLOT',
        is_coding: true,
        is_robotics: false,
        spck_exempt_course: false,
        is_spck_session: false,
        requires_spck: false,
        zalo_category: 'DONE',
        zalo_status_label: '✅ Đã báo cáo',
        nx_zalo_checked: true,
        lms_checked: true,
        lms_fetch_unavailable: false,
        lms_status_text: '✅ Đủ ĐD & NX LMS',
        lms_attendance: { status: 'VERIFIED', attended_count: 6, absent_count: 0 },
        lms_comments: { status: 'COMPLETE', submitted_count: 6, exempt_count: 0 },
        lms_spck: { status: 'NOT_APPLICABLE', is_spck_session: false, requires_spck: false, spck_exempt_course: false, summary_text: '—' },
        nx_lms_checked: true,
        lms_ready_for_tick: true,
        bcnb_completed_both: true,
        issues: [],
        fail_count: 0,
        note_count: 0,
      },
      {
        target_key: '2026:46:VT-MISS02:07:2026-11-15',
        week: 46,
        year: 2026,
        week_label: 'W46/2026',
        is_current_week: true,
        class_code: 'VT-MISS02',
        lesson: '7',
        lesson_num: 7,
        class_date: '15/11/2026',
        class_date_iso: '2026-11-15',
        group_name: '[VT]-MISS02-14h00',
        person: 'GV Chủ Nhật',
        missing_zalo_group: false,
        phase: 'ENDED',
        phase_label: 'Đã tan ca',
        eligible_for_sync: true,
        start_hm: '14:00',
        end_hm: '16:00',
        time_range_display: '14:00 – 16:00',
        time_source: 'LMS_SLOT',
        is_coding: true,
        is_robotics: false,
        spck_exempt_course: false,
        is_spck_session: false,
        requires_spck: false,
        zalo_category: 'MISSING',
        zalo_status_label: '❌ Chưa nộp',
        nx_zalo_checked: false,
        lms_checked: true,
        lms_fetch_unavailable: false,
        lms_status_text: '✅ Đủ ĐD & NX LMS',
        lms_attendance: { status: 'VERIFIED', attended_count: 5, absent_count: 0 },
        lms_comments: { status: 'COMPLETE', submitted_count: 5, exempt_count: 0 },
        lms_spck: { status: 'NOT_APPLICABLE', is_spck_session: false, requires_spck: false, spck_exempt_course: false, summary_text: '—' },
        nx_lms_checked: true,
        lms_ready_for_tick: true,
        bcnb_completed_both: false,
        issues: [],
        fail_count: 1,
        note_count: 0,
      },
    ],
  };

  const multiDayWeekOverview = {
    target_date_iso: '2026-11-22',
    today_iso: '2026-11-22',
    is_today: true,
    lms_check_enabled: true,
    scope: 'current_week',
    scope_week: { week: 47, year: 2026 },
    scope_label: 'Tuần thực tế W47/2026',
    execution_mode: 'production',
    snapshot: {
      ...sampleOverview.snapshot,
      required_week: { week: 46, year: 2026 },
      latest_week: { week: 47, year: 2026 },
    },
    latest_sync_job: sampleOverview.latest_sync_job,
    kpis: dateScopeOverview.kpis,
    items: [
      {
        ...dateScopeOverview.items[0],
        target_key: '2026:47:VT-SAT01:08:2026-11-21',
        week: 47,
        week_label: 'W47/2026',
        class_code: 'VT-SAT01',
        lesson: '8',
        lesson_num: 8,
        class_date: '21/11/2026',
        class_date_iso: '2026-11-21',
        bcnb_completed_both: true,
      },
      {
        ...dateScopeOverview.items[1],
        target_key: '2026:47:VT-SUN02:09:2026-11-22',
        week: 47,
        week_label: 'W47/2026',
        class_code: 'VT-SUN02',
        lesson: '9',
        lesson_num: 9,
        class_date: '22/11/2026',
        class_date_iso: '2026-11-22',
        bcnb_completed_both: false,
      },
    ],
  };

  let resolveFirstSlowOverview;
  const harness = createFrontendHarness(async (url, options = {}) => {
    const cleanUrl = String(url || '');
    if (cleanUrl.startsWith('/api/today/overview')) {
      overviewUrls.push(cleanUrl);
      overviewCallCount += 1;
      if (overviewCallCount === 1) {
        return await new Promise(resolve => {
          resolveFirstSlowOverview = () =>
            resolve({
              ok: true,
              status: 200,
              json: async () => ({
                ...sampleOverview,
                target_date_iso: '2026-11-01',
                scope: 'date',
                scope_label: 'Ngày 2026-11-01',
                kpis: {
                  ...sampleOverview.kpis,
                  total: { count: 99, upcoming: 0, ongoing: 0, ended: 99, time_unknown: 0, missing_zalo_group: 0 },
                },
                items: [],
              }),
            });
        });
      }
      if (overviewCallCount === 2) {
        return { ok: true, status: 200, json: async () => sampleOverview };
      }
      if (cleanUrl.includes('scope=date')) {
        const dateMatch = cleanUrl.match(/[?&]date=([^&]+)/);
        const requestedIso = dateMatch ? decodeURIComponent(dateMatch[1]) : '2026-11-15';
        return {
          ok: true,
          status: 200,
          json: async () => ({
            ...dateScopeOverview,
            target_date_iso: requestedIso,
            scope_label: `Ngày ${requestedIso}`,
          }),
        };
      }
      return { ok: true, status: 200, json: async () => multiDayWeekOverview };
    }
    if (cleanUrl === '/api/today/sync') {
      const parsedBody = JSON.parse(String(options.body || '{}'));
      syncPayloads.push(parsedBody);
      if (!parsedBody.confirm_yellow) {
        return {
          ok: false,
          status: 409,
          json: async () => ({
            detail: {
              code: 'SCAN_PREFLIGHT_CONFIRMATION_REQUIRED',
              message: 'Cảnh báo vàng preflight BCNB.',
            },
          }),
        };
      }
      const jobId = nextTodayJobId++;
      return {
        ok: true,
        status: 200,
        json: async () => ({
          job_id: jobId,
          message: `Đã khởi tạo job #${jobId} cho Lớp Hôm Nay.`,
        }),
      };
    }
    if (cleanUrl === '/api/jobs/latest') {
      return { ok: true, status: 200, json: async () => null };
    }
    if (/^\/api\/jobs\/\d+/.test(cleanUrl)) {
      const jobIdMatch = cleanUrl.match(/^\/api\/jobs\/(\d+)/);
      const jobIdNum = jobIdMatch ? Number(jobIdMatch[1]) : 777;
      return {
        ok: true,
        status: 200,
        json: async () => ({
          id: jobIdNum,
          job_type: 'TODAY_REALTIME_SYNC',
          status: 'SUCCESS',
          message: 'Hoàn tất Lớp Hôm Nay',
          retryable: false,
          cancel_allowed: false,
          results: { kind: 'today_realtime_sync' },
        }),
      };
    }
    return { ok: true, status: 200, json: async () => ({}) };
  });

  harness.context.confirm = message => {
    confirmPrompts.push(String(message || ''));
    return true;
  };
  harness.context.window.confirm = harness.context.confirm;

  for (const scriptPath of [
    '/static/js/state.js',
    '/static/js/groups.js',
    '/static/js/jobs.js',
    '/static/js/modals.js',
    '/static/js/today.js',
  ]) {
    vm.runInContext(scriptSourceByPath.get(scriptPath), harness.context);
  }
  vm.runInContext('zaloLmsCheckEnabled = true; todayLmsCheckEnabled = true;', harness.context);

  // Out-of-order protection: slow request #1 starts, fast request #2 finishes first, then #1 resolves late and must be ignored.
  const pSlow = vm.runInContext(`loadTodayOverview({ dateIso: '2026-11-01' })`, harness.context);
  vm.runInContext(`switchTab('today')`, harness.context);
  await flushAsyncWork();
  resolveFirstSlowOverview();
  await pSlow;
  await flushAsyncWork();

  assertFrontend(
    harness.elements.get('header-title').innerText === 'Lớp Hôm Nay (Live)',
    'switchTab("today") must set header-title to Lớp Hôm Nay (Live)',
  );
  assertFrontend(
    overviewUrls.length >= 2 &&
      overviewUrls[0].includes('scope=date') &&
      overviewUrls[0].includes('date=2026-11-01') &&
      overviewUrls[1] === '/api/today/overview?scope=current_week' &&
      vm.runInContext('todayActiveScope', harness.context) === 'current_week' &&
      vm.runInContext('todaySkipCompletedBcnb', harness.context) === true &&
      harness.elements.get('today-skip-completed-checkbox').checked === true &&
      harness.elements.get('today-scope-week-btn').textContent === 'Tuần thực tế (W46)' &&
      harness.elements.get('today-kpi-total-label').textContent === 'Tổng lớp tuần thực tế' &&
      harness.elements.get('today-table-title').textContent.includes('tuần thực tế') &&
      harness.elements.get('today-sync-banner').textContent.includes('Tuần thực tế W46/2026'),
    'Wave 8 default current_week scope, backward-compatible dateIso query, and scope UI labels failed',
  );
  assertFrontend(
    harness.elements.get('today-kpi-total').textContent === '3' &&
      harness.elements.get('today-kpi-zalo').textContent === '2' &&
      harness.elements.get('today-kpi-lms').textContent === '1' &&
      harness.elements.get('today-kpi-spck').textContent === '0/1' &&
      harness.elements.get('today-kpi-bcnb').textContent === '2',
    'Out-of-order guard and Today KPI rendering failed',
  );

  // SPCK spotlight and chip counts (including realistic PTB/CSB exempt classification with is_coding=true)
  const spckPanel = harness.elements.get('today-spck-panel');
  const spckCards = harness.elements.get('today-spck-cards');
  const ptbCardText = JSON.stringify(spckCards.children[1]);
  assertFrontend(
    !spckPanel.classList.contains('hidden') &&
      spckCards.children.length === 2 &&
      JSON.stringify(spckCards.children[0]).includes('T7 · 14/11') &&
      ptbCardText.includes('MIỄN SPCK (PTB/CSB)') &&
      ptbCardText.includes('⚪ Miễn SPCK (PTB/CSB)') &&
      !ptbCardText.includes('CODING (bắt buộc SPCK)') &&
      !ptbCardText.includes('⏳ Chưa kiểm tra SPCK') &&
      harness.elements.get('today-chip-spck').textContent === 'SPCK B12–B14 (2)' &&
      harness.elements.get('today-chip-ongoing').textContent === 'Đang diễn ra (1)',
    'SPCK B12-14 spotlight panel and filter chips must reflect Today items and PTB/CSB exemption',
  );

  // XSS safety check + chronological 7-column row selection + PTB/CSB table badge + weekday/date in Col 2
  const tbody = harness.elements.get('today-results-tbody');
  assertFrontend(
    tbody.children.length === 3 &&
      tbody.children[0].children.length === 7 &&
      !String(tbody.children[0].innerHTML || '').includes('<script>') &&
      JSON.stringify(tbody.children[0].children[1]).includes('T7 · 14/11') &&
      JSON.stringify(tbody.children[1].children[2]).includes('Miễn SPCK'),
    'Today table must render 3 rows x 7 cols using safe textContent and show weekday/date + Miễn SPCK',
  );

  // Verify only eligible_for_sync rows get selected by toggleSelectAllTodayRows(true)
  vm.runInContext(`toggleSelectAllTodayRows(true)`, harness.context);
  assertFrontend(
    harness.elements.get('today-sync-selected-btn').textContent === 'Quét các lớp đã chọn (2)' &&
      !harness.elements.get('today-sync-selected-btn').disabled,
    'toggleSelectAllTodayRows(true) must select only the 2 ended eligible rows and enable selected sync button',
  );

  // Filter by spck then search by VT-JSB15
  vm.runInContext(`setTodayFilter('spck')`, harness.context);
  assertFrontend(tbody.children.length === 2, 'SPCK filter must narrow table to 2 B12-B14 rows');
  harness.elements.get('today-search-input').value = 'VT-JSB15';
  vm.runInContext(`filterTodayRows()`, harness.context);
  assertFrontend(tbody.children.length === 1, 'Search filter must narrow SPCK view to VT-JSB15');

  // Trigger selected sync in production mode with YELLOW preflight confirmation retry
  await vm.runInContext(`triggerTodaySelectedSync()`, harness.context);
  await flushAsyncWork();
  assertFrontend(
    syncPayloads.length === 2 &&
      syncPayloads[0].confirm_yellow === false &&
      syncPayloads[1].confirm_yellow === true &&
      syncPayloads[1].scope === 'current_week' &&
      syncPayloads[1].skip_completed_bcnb === false &&
      Array.isArray(syncPayloads[1].selected_target_keys) &&
      syncPayloads[1].selected_target_keys.length === 2 &&
      confirmPrompts.length === 2 &&
      confirmPrompts[0].includes('Tuần thực tế') &&
      confirmPrompts[0].includes('NX Zalo / NX LMS'),
    'Production selected sync must ask production confirm with scope + tick-only note, force skip_completed_bcnb=false, and retry with confirm_yellow=true after 409',
  );

  // Copy reminders grouped by teacher (including current_week header and session date)
  await vm.runInContext(`copyTodayReminders()`, harness.context);
  assertFrontend(
    harness.clipboardWrites.length === 1 &&
      harness.clipboardWrites[0].includes('Nhắc bổ sung Tuần thực tế (W46/2026):') &&
      harness.clipboardWrites[0].includes('14/11') &&
      harness.clipboardWrites[0].includes('GV Coding:') &&
      harness.clipboardWrites[0].includes('VT-JSB15 B13') &&
      !harness.clipboardWrites[0].includes('VT-PTB02'),
    'copyTodayReminders must copy only incomplete teachers/classes with current_week header and session date',
  );

  async function finishActiveTodayJob() {
    const activePoll = [...harness.timers.entries()][0];
    if (activePoll) {
      harness.timers.delete(activePoll[0]);
      await activePoll[1].callback();
      await flushAsyncWork();
    }
  }
  await finishActiveTodayJob();

  // Wave 8: Switch scope to 'date', verify UI labels + completed_both badge + date-scoped reminders
  harness.elements.get('today-search-input').value = '';
  vm.runInContext(`setTodayFilter('all')`, harness.context);
  await vm.runInContext(`setTodayScope('date')`, harness.context);
  await flushAsyncWork();
  assertFrontend(
    overviewUrls.at(-1) === '/api/today/overview?scope=date' &&
      vm.runInContext('todayActiveScope', harness.context) === 'date' &&
      harness.elements.get('today-scope-date-btn').className.includes('bg-blue-600') &&
      !harness.elements.get('today-scope-week-btn').className.includes('bg-blue-600') &&
      harness.elements.get('today-kpi-total-label').textContent === 'Tổng lớp theo ngày' &&
      harness.elements.get('today-table-title').textContent.includes('trong ngày') &&
      tbody.children.length === 2 &&
      JSON.stringify(tbody.children[0].children[6]).includes('✅ Đã tick đủ BCNB') &&
      !JSON.stringify(tbody.children[1].children[6]).includes('✅ Đã tick đủ BCNB'),
    'setTodayScope("date") must query scope=date, update scope UI labels, and show ✅ Đã tick đủ BCNB only on bcnb_completed_both rows',
  );
  await vm.runInContext(`copyTodayReminders()`, harness.context);
  assertFrontend(
    harness.clipboardWrites.length === 2 &&
      harness.clipboardWrites[1].includes('Nhắc bổ sung Lớp Hôm Nay (2026-11-15):') &&
      harness.clipboardWrites[1].includes('15/11') &&
      harness.clipboardWrites[1].includes('VT-MISS02 B7'),
    'copyTodayReminders in date scope must include date header and session date',
  );

  // Wave 8: Switch back to 'current_week' with multi-day rows + toggle skip_completed_bcnb + onTodayDateChange / resetTodayDate
  await vm.runInContext(`setTodayScope('current_week')`, harness.context);
  await flushAsyncWork();
  assertFrontend(
    overviewUrls.at(-1) === '/api/today/overview?scope=current_week' &&
      vm.runInContext('todayActiveScope', harness.context) === 'current_week' &&
      harness.elements.get('today-scope-week-btn').textContent === 'Tuần thực tế (W47)' &&
      tbody.children.length === 2 &&
      JSON.stringify(tbody.children[0].children[1]).includes('T7 · 21/11') &&
      JSON.stringify(tbody.children[1].children[1]).includes('CN · 22/11') &&
      JSON.stringify(tbody.children[0].children[6]).includes('✅ Đã tick đủ BCNB') &&
      harness.elements.get('today-sync-banner').textContent.includes('Đã tick đủ 1 lớp'),
    'setTodayScope("current_week") must query scope=current_week and render distinct Vietnamese weekday + dd/mm per day',
  );

  // Bulk sync with default skip_completed_bcnb=true, then toggle to false and re-sync
  await vm.runInContext(`triggerTodayLiveSync(false)`, harness.context);
  await flushAsyncWork();
  await finishActiveTodayJob();
  assertFrontend(
    syncPayloads.at(-1).scope === 'current_week' &&
      syncPayloads.at(-1).skip_completed_bcnb === true,
    'Bulk sync must send scope=current_week and skip_completed_bcnb=true by default',
  );

  vm.runInContext(`toggleTodaySkipCompleted(false)`, harness.context);
  assertFrontend(
    vm.runInContext('todaySkipCompletedBcnb', harness.context) === false &&
      harness.elements.get('today-skip-completed-checkbox').checked === false,
    'toggleTodaySkipCompleted(false) must update state and checkbox',
  );
  await vm.runInContext(`triggerTodayLiveSync(false)`, harness.context);
  await flushAsyncWork();
  await finishActiveTodayJob();
  assertFrontend(
    syncPayloads.at(-1).scope === 'current_week' &&
      syncPayloads.at(-1).skip_completed_bcnb === false,
    'Bulk sync after toggleTodaySkipCompleted(false) must send skip_completed_bcnb=false',
  );

  harness.elements.get('today-date-input').value = '2026-11-20';
  await vm.runInContext(`onTodayDateChange()`, harness.context);
  await flushAsyncWork();
  assertFrontend(
    vm.runInContext('todayActiveScope', harness.context) === 'date' &&
      overviewUrls.at(-1) === '/api/today/overview?scope=date&date=2026-11-20',
    'onTodayDateChange() must switch to date scope and request chosen date',
  );

  await vm.runInContext(`resetTodayDate()`, harness.context);
  await flushAsyncWork();
  assertFrontend(
    vm.runInContext('todayActiveScope', harness.context) === 'date' &&
      vm.runInContext('todaySelectedDateIso', harness.context) === '' &&
      overviewUrls.at(-1) === '/api/today/overview?scope=date',
    'resetTodayDate() must switch to date scope for today',
  );

  // Verify edge cases: ONGOING B12-14, all-absent EXEMPT SPCK, COMPLETE with missing_comment_count>0, and single alert when busy
  const edgeCasesPass = vm.runInContext(
    `(() => {
      const ongoingB13 = {
        phase: 'ONGOING', is_coding: true, is_spck_session: true, requires_spck: true,
        zalo_category: 'deferred', lms_checked: false, lms_spck: { status: 'UNVERIFIED' },
      };
      const allAbsentExempt = {
        phase: 'ENDED', is_coding: true, is_spck_session: true, requires_spck: true,
        zalo_category: 'EXEMPT', lms_checked: true, lms_ready_for_tick: true,
        lms_attendance: { status: 'EXEMPT', attended_count: 0, absent_count: 5 },
        lms_comments: { status: 'EXEMPT', submitted_count: 0, exempt_count: 5 },
        lms_spck: { status: 'EXEMPT', summary_text: 'SPCK không áp dụng (toàn bộ học viên nghỉ)' },
      };
      const missingSpckComments = {
        phase: 'ENDED', lesson: '12', is_coding: true, is_spck_session: true, requires_spck: true,
        zalo_category: 'DONE', lms_checked: true, lms_ready_for_tick: false,
        lms_attendance: { status: 'VERIFIED', attended_count: 4, absent_count: 0 },
        lms_comments: { status: 'COMPLETE', submitted_count: 4, exempt_count: 0 },
        lms_spck: { status: 'COMPLETE', missing_comment_count: 2, summary_text: 'SPCK 4/4', detail_notes: ['[SPCK] Chưa NX (2/4)'] },
      };
      const mucASpckOnlyRow = {
        lesson: '12',
        status: '✅ Đã nộp – Có minh chứng',
        evidence_state: 'SUBMITTED_VERIFIED',
        lms_status: '✅ Đã nhận xét 4/4 HS',
        lms_quality_issues: ['[SPCK] Chưa nộp (0/4)', '[SPCK] Bổ sung tên SP, ảnh', '[LMS] Điền tóm tắt bài, viết kỹ NX', '[Zalo] Thiếu ngày/buổi'],
      };
      const mucASpckCommentRow = {
        lesson: '13',
        status: '✅ Đã nộp – Có minh chứng',
        evidence_state: 'SUBMITTED_VERIFIED',
        lms_status: '✅ Đã nhận xét 4/4 HS',
        lms_quality_issues: ['[SPCK] Chưa NX (1/4)', '[SPCK] Kiểm tra tay trên LMS'],
      };
      const mucAMixedFailRow = {
        lesson: '13',
        status: '✅ Đã nộp – Có minh chứng',
        evidence_state: 'SUBMITTED_VERIFIED',
        lms_status: '❌ Chưa nhận xét đủ HS',
        lms_quality_issues: ['[LMS] Chưa NX (1/4)', '[SPCK] Chưa NX (1/4)'],
      };
      const splitMucA = splitCheckerIssueNoteInJs('QC ghi chú tay | [LMS] Điền tóm tắt bài; [SPCK] Bổ sung tên SP; [Zalo] Thiếu ngày/buổi');
      const missingAttendanceRow = {
        lesson: '12',
        status: '✅ Đã nộp – Có minh chứng',
        evidence_state: 'SUBMITTED_VERIFIED',
        lms_attendance: { status: 'MISSING_ATTENDANCE', attended_count: 0, absent_count: 0, active_student_count: 6 },
        lms_comments: { status: 'MISSING_ATTENDANCE', submitted_count: 0 },
        lms_spck: { status: 'MISSING_ATTENDANCE', submitted_count: 0 },
        lms_quality_issues: [{ code: 'LMS_QUALITY_FAIL', severity: 'FAIL', text: '[LMS] Chưa điểm danh' }],
      };
      const todayMissingAtt = {
        phase: 'ENDED',
        lesson: '12',
        is_robotics: true,
        is_spck_session: true,
        requires_spck: true,
        zalo_category: 'DONE',
        lms_checked: true,
        lms_ready_for_tick: false,
        lms_attendance: { status: 'MISSING_ATTENDANCE', attended_count: 0, absent_count: 0, active_student_count: 6 },
        lms_comments: { status: 'MISSING_ATTENDANCE', submitted_count: 0 },
        lms_spck: { status: 'MISSING_ATTENDANCE', summary_text: 'SPCK khóa (chưa điểm danh)', detail_notes: [] },
        issues: [{ code: 'LMS_QUALITY_FAIL', severity: 'FAIL', text: '[LMS] Chưa điểm danh' }],
      };
      const legacyPlusMucARow = {
        qc_issue_note: 'QC nhắc riêng | [LMS] Chưa ghi nội dung bài học; [LMS] Không tải được đầy đủ dữ liệu buổi học từ LMS, cần kiểm tra thủ công; [Zalo] Báo cáo không ghi ngày/buổi',
        lms_quality_issues: ['[LMS] Điền tóm tắt bài', '[LMS] Kiểm tra tay trên LMS'],
        zalo_content_issues: ['[Zalo] Thiếu ngày/buổi'],
      };
      const compoundSummaryDedupRow = {
        qc_issue_note: '[LMS] Chưa ghi nội dung bài học',
        lms_quality_issues: ['[LMS] Điền tóm tắt bài, viết kỹ NX', '[LMS] Chưa ghi nội dung bài học'],
      };
      const semia06DupRow = {
        lesson: '12',
        status: '❌ Chưa nhận xét',
        evidence_state: 'NOT_FOUND_VERIFIED',
        lms_attendance: { status: 'VERIFIED', attended_count: 6, absent_count: 0 },
        lms_comments: { status: 'COMPLETE', submitted_count: 6 },
        lms_spck: { status: 'UNVERIFIED', submitted_count: 0 },
        qc_issue_note: '[SPCK] Chưa nộp (0/6); [LMS] Điền tóm tắt bài; [SPCK] Kiểm tra tay trên LMS',
        lms_quality_issues: ['[LMS] Điền tóm tắt bài', '[SPCK] Kiểm tra tay trên LMS', '[SPCK] Chưa nộp (0/6)'],
      };
      const legacySpckManualRow = {
        qc_issue_note: '[LMS] Tiêu đề SPCK chưa ghi kèm tên học viên (2/4 HS); [LMS] Không tải được SPCK, cần kiểm tra thủ công',
      };
      const attGuardCheck = ['UNVERIFIED', 'EXEMPT', 'MISSING_ATTENDANCE'].every(attSt => {
        const gRow = {
          lms_attendance: { status: attSt, attended_count: 0 },
          lms_comments: { status: attSt === 'EXEMPT' ? 'EXEMPT' : attSt, submitted_count: 0 },
          lms_spck: { status: 'UNVERIFIED', submitted_count: 0 },
          lms_quality_issues: ['[SPCK] Chưa nộp (0/6)', '[SPCK] Chưa NX (1/4)'],
        };
        return !hasRowSpckMissingFail(gRow) && !hasRowSpckCommentMissingFail(gRow);
      });
      const pta15MissingRow = {
        lms_attendance: { status: 'VERIFIED', attended_count: 6, absent_count: 0 },
        lms_comments: { status: 'MISSING', submitted_count: 0 },
      };
      const partialMissingRow = {
        lms_attendance: { status: 'VERIFIED', attended_count: 6, absent_count: 1 },
        lms_comments: { status: 'MISSING', submitted_count: 5 },
      };
      const spckL14RankingRow = {
        lesson: '14',
        status: '✅ Miễn báo cáo (Buổi 14)',
        evidence_state: 'LESSON_14_EXEMPTION',
        lms_attendance: { status: 'VERIFIED', attended_count: 4, absent_count: 0 },
        lms_comments: { status: 'EXEMPT', submitted_count: 0 },
        lms_spck: { status: 'MISSING', submitted_count: 0, attended_count: 4, exempt_count: 0 },
        qc_issue_note: '[LMS] Thiếu xếp hạng',
        lms_quality_issues: [
          { code: 'LMS_SUMMARY_NOTE', severity: 'NOTE', text: '[LMS] Thiếu xếp hạng, chưa đủ họ tên' },
          { code: 'LMS_SPCK_MISSING', severity: 'FAIL', text: '[SPCK] Chưa nộp (0/4)' },
        ],
      };
      const l14RankingOnlyRow = {
        lesson: '14',
        status: '✅ Miễn báo cáo (Buổi 14)',
        evidence_state: 'LESSON_14_EXEMPTION',
        lms_attendance: { status: 'VERIFIED', attended_count: 4, absent_count: 0 },
        lms_comments: { status: 'EXEMPT', submitted_count: 0 },
        lms_spck: { status: 'NOT_REQUIRED' },
        lms_quality_issues: [
          { code: 'LMS_SUMMARY_NOTE', severity: 'NOTE', text: '[LMS] Thiếu xếp hạng' },
        ],
      };
      return collectTodayMissingReasons(ongoingB13).length === 0
        && !isTodayItemMissingLms(ongoingB13)
        && isTodaySpckComplete(allAbsentExempt)
        && collectTodayMissingReasons(allAbsentExempt).length === 0
        && !isTodaySpckComplete(missingSpckComments)
        && isTodayItemMissingLms(missingSpckComments)
        && collectTodayMissingReasons(missingSpckComments).includes('[SPCK] Chưa NX (2/4)')
        && resolveDashboardRowLmsStatus(pta15MissingRow) === '❌ Chưa nhận xét'
        && resolveDashboardRowLmsStatus(partialMissingRow) === '❌ Chưa nhận xét (thiếu 1/6 HS)'
        && !resolveDashboardRowLmsStatus(partialMissingRow).includes('HS nghỉ miễn')
        && resolveDashboardRowLmsStatus(missingAttendanceRow) === '❌ Chưa điểm danh LMS'
        && resolveDashboardRowSpckStatus(missingAttendanceRow) === 'SPCK khóa (chưa điểm danh)'
        && resolveRowIsFailed(missingAttendanceRow) === true
        && resolveRowIssueSeverity(missingAttendanceRow) === 'FAIL'
        && resolveDashboardRowIssueDescription(missingAttendanceRow) === '[LMS] Chưa điểm danh'
        && !isRowSpckOnlyWarningFail(
          missingAttendanceRow,
          resolveRowCategory(missingAttendanceRow),
          resolveDashboardRowLmsStatus(missingAttendanceRow),
          resolveDashboardRowIssueDescription(missingAttendanceRow),
        )
        && isTodayItemMissingLms(todayMissingAtt)
        && JSON.stringify(collectTodayMissingReasons(todayMissingAtt)) === JSON.stringify(['Chưa điểm danh LMS'])
        && resolveDashboardRowIssueDescription(legacyPlusMucARow) === 'QC nhắc riêng; [LMS] Chưa có nội dung bài; [LMS] Kiểm tra tay trên LMS; [Zalo] Thiếu ngày/buổi'
        && resolveDashboardRowIssueDescription(compoundSummaryDedupRow) === '[LMS] Chưa có nội dung bài, viết kỹ NX'
        && resolveDashboardRowIssueDescription(semia06DupRow) === '[SPCK] Chưa nộp (0/6); [LMS] Chưa có nội dung bài'
        && resolveDashboardRowIssueDescription(legacySpckManualRow) === '[LMS] Tiêu đề SPCK chưa ghi kèm tên học viên (2/4 HS)'
        && resolveDashboardRowIssueDescription({ qc_issue_note: '[LMS] SPCK cần kiểm tra thủ công' }) === '[LMS] SPCK cần kiểm tra thủ công'
        && resolveDashboardRowIssueDescription({ qc_issue_note: '[SPCK] Kiểm tra tay trên LMS' }) === '[SPCK] Kiểm tra tay trên LMS'
        && attGuardCheck
        && hasRowSpckMissingFail(semia06DupRow)
        && hasRowSpckMissingFail(mucASpckOnlyRow)
        && isRowSpckOnlyWarningFail(
          mucASpckOnlyRow,
          resolveRowCategory(mucASpckOnlyRow),
          resolveDashboardRowLmsStatus(mucASpckOnlyRow),
          resolveDashboardRowIssueDescription(mucASpckOnlyRow),
        )
        && hasRowSpckCommentMissingFail(mucASpckCommentRow)
        && isRowSpckOnlyWarningFail(
          mucASpckCommentRow,
          resolveRowCategory(mucASpckCommentRow),
          resolveDashboardRowLmsStatus(mucASpckCommentRow),
          resolveDashboardRowIssueDescription(mucASpckCommentRow),
        )
        && resolveRowIssueSeverity({ is_failed: true, lms_quality_issues: ['[SPCK] Kiểm tra tay trên LMS'] }) === 'NOTE'
        && resolveRowIssueSeverity({ is_failed: true, lms_quality_issues: ['[LMS] Kiểm tra tay trên LMS'] }) === 'NOTE'
        && resolveDashboardRowIssueDescription(mucAMixedFailRow) === '[LMS] Chưa NX (1/4); [SPCK] Chưa NX (1/4)'
        && !isRowSpckOnlyWarningFail(
          mucAMixedFailRow,
          resolveRowCategory(mucAMixedFailRow),
          resolveDashboardRowLmsStatus(mucAMixedFailRow),
          resolveDashboardRowIssueDescription(mucAMixedFailRow),
        )
        && splitMucA.manual === 'QC ghi chú tay'
        && splitMucA.autoIssues.length === 3
        && resolveRowIssueSeverity(l14RankingOnlyRow) === 'NOTE'
        && resolveRowIsFailed(l14RankingOnlyRow) === false
        && resolveDashboardRowIssueDescription(spckL14RankingRow) === '[LMS] Thiếu xếp hạng, chưa đủ họ tên; [SPCK] Chưa nộp (0/4)'
        && isRowSpckOnlyWarningFail(
          spckL14RankingRow,
          resolveRowCategory(spckL14RankingRow),
          resolveDashboardRowLmsStatus(spckL14RankingRow),
          resolveDashboardRowIssueDescription(spckL14RankingRow),
        );
    })()`,
    harness.context,
  );
  assertFrontend(edgeCasesPass, 'SPCK edge cases (ongoing B13, all-absent EXEMPT, missing_comment_count>0) failed');

  const alertsBeforeBusy = harness.alerts.length;
  vm.runInContext(`currentJobActive = true; triggerTodayLiveSync(true); currentJobActive = false;`, harness.context);
  assertFrontend(
    harness.alerts.length === alertsBeforeBusy + 1,
    'triggerTodayLiveSync when busy must show exactly one alert via canStartAnotherJob()',
  );
}

async function checkTwoButtonWeeklyWorkflow() {
  const requests = [];
  let confirmCalls = 0;
  let workflowStatusPayload = {
    workflow: null,
    lms_check_enabled: true,
    smart_scan: {
      available: true,
      mode: 'FULL_FIRST_SCAN',
      snapshot_id: 50,
      required_week: { week: 48, year: 2026 },
      execution_mode: 'production',
      dry_run: false,
      baseline_job_id: null,
      target_keys: null,
      counts: { total_in_plan: 12, rescan_count: 12, failed_count: 0, unscanned_new_count: 12, passed_carried_count: 0 },
      message: 'Lần đầu tuần W48/2026: sẽ quét toàn bộ 12 lớp.',
    },
  };
  let preflightPayload = {
    status: 'YELLOW',
    run_allowed: true,
    requires_confirmation: true,
    mode: 'production',
    snapshot_id: 50,
    target_count: 12,
    checks: [{ code: 'SCAN_PLAN_DROPPED_ROWS', status: 'YELLOW', message: 'Có 1 dòng bị loại.' }],
  };
  const harness = createFrontendHarness(async (url, init = {}) => {
    requests.push({ url, method: init.method || 'GET', body: init.body || null });
    if (url.startsWith('/api/workflow/status')) {
      return { ok: true, status: 200, json: async () => workflowStatusPayload };
    }
    if (url === '/api/workflow/plan-and-lms') {
      const startedWf = {
        workflow_id: 'wf-test-1',
        kind: 'PLAN_AND_LMS',
        status: 'RUNNING',
        active_job_id: 701,
        message: 'Bước 1/3: Đang dò kế hoạch...',
        steps: [
          { key: 'discovery', label: 'Dò kế hoạch 2 tuần', status: 'RUNNING', job_id: 701 },
          { key: 'lms_analysis', label: 'Quét LMS & đối chiếu', status: 'PENDING', job_id: 702 },
          { key: 'lms_tick', label: 'Tự động tích NX LMS', status: 'PENDING', job_id: 703 },
        ],
        lms_summary: {
          week: 48,
          year: 2026,
          missing_classes: ['VT-C4K-GB01'],
          overdue_details: { 'VT-C4K-GB01': 'Buổi 3' },
        },
      };
      workflowStatusPayload = { ...workflowStatusPayload, workflow: startedWf };
      return {
        ok: true,
        status: 200,
        json: async () => ({
          status: 'started',
          workflow_id: 'wf-test-1',
          initial_job_id: 701,
          workflow: startedWf,
        }),
      };
    }
    if (url === '/api/workflow/smart-scan') {
      const parsed = JSON.parse(init.body || '{}');
      if (workflowStatusPayload.smart_scan.mode === 'ALL_CLEAR' && !parsed.force_full) {
        return {
          ok: true,
          status: 200,
          json: async () => ({ status: 'all_clear', mode: 'ALL_CLEAR', job_id: null, message: 'Tuần W48 đã hoàn thành 100%.' }),
        };
      }
      return {
        ok: true,
        status: 200,
        json: async () => ({
          status: 'started',
          mode: parsed.force_full ? 'FULL_FIRST_SCAN' : workflowStatusPayload.smart_scan.mode,
          job_id: 710,
        }),
      };
    }
    if (url.startsWith('/api/zalo-scan-preflight')) {
      return { ok: true, status: 200, json: async () => preflightPayload };
    }
    if (url === '/api/zalo-scan-plan') {
      return {
        ok: true,
        status: 200,
        json: async () => ({
          available: true,
          snapshot_id: 50,
          lms_check_enabled: true,
          required_week: { week: 48, year: 2026 },
          latest_week: { week: 49, year: 2026 },
          selected_weeks: [{ week: 48, year: 2026 }, { week: 49, year: 2026 }],
          target_count: 12,
          exempt_target_count: 0,
        }),
      };
    }
    if (url.startsWith('/api/reports/weekly-summary')) {
      return { ok: true, status: 200, json: async () => ({ week: 48, year: 2026, items: [], rows: [], jobs: [], available_weeks: [] }) };
    }
    if (url === '/api/jobs/latest') {
      return { ok: true, status: 200, json: async () => null };
    }
    if (url.startsWith('/api/jobs/')) {
      return { ok: true, status: 200, json: async () => ({ id: 701, job_type: 'ZALO_DISCOVERY', status: 'RUNNING', message: 'Đang chạy' }) };
    }
    if (url.startsWith('/api/logs')) {
      return { ok: true, status: 200, json: async () => ({ records: [], cursor: 0 }) };
    }
    return { ok: true, status: 200, json: async () => ({}) };
  });
  harness.context.confirm = () => {
    confirmCalls += 1;
    return true;
  };
  harness.context.window.confirm = harness.context.confirm;

  vm.runInContext(scriptSourceByPath.get('/static/js/state.js'), harness.context);
  vm.runInContext(scriptSourceByPath.get('/static/js/lms.js'), harness.context);
  vm.runInContext(jobsSource, harness.context);
  await flushAsyncWork();

  // 1. Dynamic Nút 2 label: FULL_FIRST_SCAN
  await vm.runInContext('refreshZaloScanPlan()', harness.context);
  assertFrontend(
    harness.elements.get('btn-scan-label').textContent.includes('Quét lần đầu (12 lớp)'),
    'Nút 2 label must show Quét lần đầu (12 lớp) for FULL_FIRST_SCAN',
  );

  // 2. Nút 1: startPlanAndLmsWorkflow() calls /api/workflow/plan-and-lms and suppresses LMS modal for workflow child job
  await vm.runInContext('startPlanAndLmsWorkflow()', harness.context);
  assertFrontend(
    requests.some(r => r.url === '/api/workflow/plan-and-lms' && r.method === 'POST'),
    'startPlanAndLmsWorkflow must POST /api/workflow/plan-and-lms',
  );
  assertFrontend(confirmCalls === 1, 'Production Plan & Tick LMS must confirm once');
  const modalEl = harness.context.document.getElementById('lmsModal');
  modalEl.classList.add('hidden');
  // Also simulate mid-workflow reload race where activeWorkflowState is still null when terminal LMS_ANALYSIS fires
  vm.runInContext('activeWorkflowState = null;', harness.context);
  await vm.runInContext(
    `handleTerminalJob(
      { id: 702, job_type: 'LMS_ANALYSIS', status: 'SUCCESS', message: 'OK' },
      { kind: 'lms_preview', week: 48, year: 2026, classes_to_tick: ['VT-A'], missing_classes: [] }
    )`,
    harness.context,
  );
  assertFrontend(
    modalEl.classList.contains('hidden'),
    'Workflow-owned LMS_ANALYSIS completion must hydrate workflow state and not pop up manual LMS review modal',
  );

  // 3. Copy overdue LMS classes from workflow banner
  await vm.runInContext('copyWorkflowLmsOverdue()', harness.context);
  assertFrontend(
    harness.clipboardWrites.some(txt => txt.includes('VT-C4K-GB01')),
    'copyWorkflowLmsOverdue must copy overdue LMS class codes from workflow lms_summary',
  );

  // 4. Switch to RESCAN_FAILED (Lần 2+) and verify smart-scan POST & label
  vm.runInContext('activeWorkflowState = null; currentJobActive = false; stopWorkflowPolling(); stopJobPolling();', harness.context);
  workflowStatusPayload = {
    workflow: null,
    lms_check_enabled: true,
    smart_scan: {
      available: true,
      mode: 'RESCAN_FAILED',
      snapshot_id: 50,
      required_week: { week: 48, year: 2026 },
      execution_mode: 'production',
      dry_run: false,
      baseline_job_id: 650,
      target_keys: ['2026-W48|VT-FAIL-1|2|2026-11-28'],
      counts: { total_in_plan: 12, rescan_count: 3, failed_count: 2, unscanned_new_count: 1, passed_carried_count: 9 },
      message: 'Lần 2+ tuần W48/2026: sẽ quét lại 3 lớp.',
    },
  };
  await vm.runInContext('refreshWorkflowStatus({ silent: true })', harness.context);
  assertFrontend(
    harness.elements.get('btn-scan-label').textContent.includes('Quét lại lớp lỗi (3 lớp)'),
    'Nút 2 label must show Quét lại lớp lỗi (3 lớp) for RESCAN_FAILED',
  );
  const beforeConfirm = confirmCalls;
  await vm.runInContext('startSmartScan()', harness.context);
  assertFrontend(confirmCalls === beforeConfirm + 1, 'YELLOW production smart-scan must prompt once');
  const smartScanReq = requests.find(r => r.url === '/api/workflow/smart-scan' && r.method === 'POST');
  assertFrontend(Boolean(smartScanReq), 'startSmartScan must POST /api/workflow/smart-scan');
  assertFrontend(
    JSON.parse(smartScanReq.body).confirm_yellow === true && JSON.parse(smartScanReq.body).force_full === false,
    'startSmartScan must pass confirm_yellow=true and force_full=false',
  );

  // 5. ALL_CLEAR shows friendly alert without posting smart-scan
  vm.runInContext('currentJobActive = false; stopJobPolling();', harness.context);
  workflowStatusPayload = {
    workflow: null,
    lms_check_enabled: true,
    smart_scan: {
      available: true,
      mode: 'ALL_CLEAR',
      snapshot_id: 50,
      required_week: { week: 48, year: 2026 },
      execution_mode: 'production',
      dry_run: false,
      baseline_job_id: 650,
      target_keys: [],
      counts: { total_in_plan: 12, rescan_count: 0, failed_count: 0, unscanned_new_count: 0, passed_carried_count: 12 },
      message: '✅ Tuần W48/2026 đã hoàn thành.',
    },
  };
  await vm.runInContext('refreshWorkflowStatus({ silent: true })', harness.context);
  assertFrontend(
    harness.elements.get('btn-scan-label').textContent === 'Đã hoàn thành tuần',
    'Nút 2 label must show Đã hoàn thành tuần for ALL_CLEAR',
  );
  const reqCountBeforeAllClear = requests.filter(r => r.url === '/api/workflow/smart-scan').length;
  await vm.runInContext('startSmartScan()', harness.context);
  assertFrontend(
    requests.filter(r => r.url === '/api/workflow/smart-scan').length === reqCountBeforeAllClear,
    'ALL_CLEAR must not POST /api/workflow/smart-scan',
  );
  assertFrontend(
    (harness.alerts.at(-1) || '').includes('đã hoàn thành'),
    'ALL_CLEAR must alert completion message',
  );

  // 6. collectFailedRequiredWeekTargetKeys includes LMS & SPCK failures (not just Zalo MISSING/REVIEW)
  const failedKeySummary = vm.runInContext(
    `collectFailedRequiredWeekTargetKeys([
      {
        group: 'VT-PASS',
        status: '✅ Đã nộp',
        category: 'DONE',
        is_failed: false,
        scan_target: { week: 48, year: 2026, class_code: 'VT-PASS', lesson: '2', class_date_iso: '2026-11-28' },
      },
      {
        group: 'VT-LMS-FAIL',
        status: '✅ Đã nộp',
        category: 'DONE',
        lms_status: '❌ Chưa điểm danh LMS',
        is_failed: true,
        scan_target: { week: 48, year: 2026, class_code: 'VT-LMS-FAIL', lesson: '2', class_date_iso: '2026-11-28' },
      },
      {
        group: 'VT-SPCK-B14',
        status: '✅ Miễn báo cáo (Buổi 14)',
        category: 'EXEMPT',
        is_failed: true,
        scan_target: { week: 48, year: 2026, class_code: 'VT-SPCK-B14', lesson: '14', class_date_iso: '2026-11-28' },
      },
    ])`,
    harness.context,
  );
  assertFrontend(
    failedKeySummary.keys.length === 2
      && failedKeySummary.keys.includes('2026-W48|VT-LMS-FAIL|2|2026-11-28')
      && failedKeySummary.keys.includes('2026-W48|VT-SPCK-B14|14|2026-11-28'),
    'collectFailedRequiredWeekTargetKeys must include LMS and Buổi 14 SPCK failed rows',
  );
}

async function checkTeachersReportPageWorkflow() {
  const requests = [];
  let sendAttempt = 0;
  let mgrSendAttempt = 0;
  const overviewPayload = {
    has_snapshot: true,
    snapshot_job_id: 301,
    generated_at: '2026-11-28T10:00:00Z',
    smtp_ready: true,
    active_job: null,
    kpis: {
      total_teachers: 2,
      teachers_with_issues: 1,
      total_classes: 2,
      coding_classes: 1,
      robotics_classes: 1,
      att_summary_issues: 1,
      lms_comment_issues: 1,
      zalo_issues: 0,
      btvn_ungraded_total: 3,
      checkpoint_ungraded_total: 1,
      spck_issues_total: 0,
      s14_letter_issues_total: 0,
      teaching_spck_tasks_issues: 0,
      teaching_scores_sync_issues: 0,
    },
    teachers: [
      {
        teacher_key: 'alpha_gv',
        teacher_name: 'Nguyen Van Alpha',
        username: 'alpha.gv',
        email: 'alpha.gv@mindx.net.vn',
        email_verified_from_lms: true,
        total_classes: 1,
        blocks: ['CODING'],
        att_summary_issues_classes: 1,
        missing_lms_comments_classes: 1,
        missing_lms_comments_students: 2,
        missing_zalo_classes: 0,
        btvn_ungraded_total: 3,
        checkpoint_ungraded_total: 1,
        spck_issues_total: 0,
        s14_missing_letters_total: 0,
        teaching_issues_classes: 0,
        has_issues: true,
        class_codes: ['VT-C-JSA01'],
        zalo_reminder_text: 'Nhắc việc VT-C-JSA01: 3 BTVN chờ chấm',
      },
      {
        teacher_key: 'beta_gv',
        teacher_name: 'Tran Thi Beta',
        username: 'beta.gv',
        email: 'beta.gv@gmail.com',
        email_verified_from_lms: true,
        total_classes: 1,
        blocks: ['ROBOTICS'],
        att_summary_issues_classes: 0,
        missing_lms_comments_classes: 0,
        missing_lms_comments_students: 0,
        missing_zalo_classes: 0,
        btvn_ungraded_total: 0,
        checkpoint_ungraded_total: 0,
        spck_issues_total: 0,
        s14_missing_letters_total: 0,
        teaching_issues_classes: 0,
        has_issues: false,
        class_codes: ['VT-ROB-ARMB02'],
        zalo_reminder_text: 'Đã hoàn thành đủ',
      },
    ],
    classes: [
      {
        class_code: 'VT-C-JSA01',
        block: 'CODING',
        current_session: 6,
        main_teacher_key: 'alpha_gv',
        main_teacher_name: 'Nguyen Van Alpha',
        main_teacher_username: 'alpha.gv',
        assistant_teacher: 'Le Tro Giang',
        att_or_summary_issue: true,
        missing_lms_comments_count: 2,
        outer_only_comments_count: 0,
        zalo_status: 'OK',
        btvn_ungraded_count: 3,
        checkpoint_ungraded_count: 1,
        spck_missing_upload_count: 0,
        spck_missing_comment_count: 0,
        s14_missing_letter_count: 0,
        teaching_spck_status: 'NOT_ELIGIBLE',
        teaching_scores_status: 'EARLY_DRIFT',
        issue_tags: ['Thiếu nội dung bài', '3 BTVN chờ chấm'],
        info_tags: ['Theo dõi Điểm Teaching (0/10 ô LMS · <B7)'],
        has_issues: true,
        lms_url: 'https://lms.mindx.edu.vn/admin/classes/c1/comments',
        teaching_url: 'https://teachingmindx.top/diem-tong-ket.php?class_code=VT-C-JSA01',
      },
      {
        class_code: 'VT-ROB-ARMB02',
        block: 'ROBOTICS',
        current_session: 4,
        main_teacher_key: 'beta_gv',
        main_teacher_name: 'Tran Thi Beta',
        main_teacher_username: 'beta.gv',
        att_or_summary_issue: false,
        missing_lms_comments_count: 0,
        outer_only_comments_count: 0,
        zalo_status: 'OK',
        btvn_ungraded_count: 0,
        checkpoint_ungraded_count: 0,
        spck_missing_upload_count: 0,
        spck_missing_comment_count: 0,
        s14_missing_letter_count: 0,
        teaching_spck_status: 'NOT_ELIGIBLE',
        teaching_scores_status: 'NOT_APPLICABLE',
        issue_tags: [],
        info_tags: [],
        has_issues: false,
        lms_url: 'https://lms.mindx.edu.vn/admin/classes/c2/comments',
        teaching_url: 'https://teachingmindx.top/diem-tong-ket.php?class_code=VT-ROB-ARMB02',
      },
    ],
    delta: {
      previous_job_id: 299,
      previous_generated_at: '2026-11-27T10:00:00+07:00',
      kpis: {
        teachers_with_issues: 0,
        ops_total: 1,
        btvn_cp_total: -2,
        spck_teaching_total: 0,
      },
      by_teacher: {
        alpha_gv: { btvn_ungraded_total: -2, checkpoint_ungraded_total: 0, spck_total: 0, teaching_issues_classes: 0 },
      },
    },
    schedule: {
      enabled: false,
      times: ['08:00', '20:30'],
      next_run_at: null,
      last_triggered_at: null,
      last_skip_reason: '',
      isolated_blocked: false,
    },
    group_zalo_reminder_text: '📢 TỔNG HỢP CÔNG VIỆC LMS / TEACHING — 1/2 GV:\n👤 Nguyen Van Alpha (@alpha.gv)',
    warnings: ['Không đọc đủ dữ liệu Teaching cho lớp VT-TEST-01.'],
  };

  const harness = createFrontendHarness(async (url, opts = {}) => {
    const method = (opts && opts.method) || 'GET';
    requests.push({ url, method, body: opts && opts.body });
    if (url === '/api/teachers/overview') {
      return { ok: true, status: 200, json: async () => overviewPayload };
    }
    if (url === '/api/teachers/sync' && method === 'POST') {
      return { ok: true, status: 200, json: async () => ({ status: 'started', job_id: 801, message: 'Đang cập nhật...' }) };
    }
    if (url === '/api/teachers/remind-email/preview' && method === 'POST') {
      return {
        ok: true,
        status: 200,
        json: async () => ({
          ok: true,
          smtp_ready: true,
          duplicate_recent: false,
          teacher_key: 'alpha_gv',
          teacher_name: 'Nguyen Van Alpha',
          recipient_email: 'alpha.gv@mindx.net.vn',
          snapshot_job_id: 301,
          issue_class_count: 1,
          preview_items: [{ class_code: 'VT-C-JSA01', current_session: 6, issue_tags: ['3 BTVN chờ chấm'] }],
          subject: '[MindX] Nhắc việc (1 lớp)',
          preview_digest: 'abc123digest',
          gmail_compose_url: 'https://mail.google.com/mail/?view=cm',
        }),
      };
    }
    if (url === '/api/teachers/remind-email/send' && method === 'POST') {
      sendAttempt += 1;
      if (sendAttempt === 1) {
        return {
          ok: false,
          status: 409,
          json: async () => ({ detail: { code: 'DUPLICATE_EMAIL_SEND', message: 'Vừa gửi gần đây.' } }),
        };
      }
      return { ok: true, status: 200, json: async () => ({ ok: true, delivery_status: 'SENT_SMTP', message: 'Đã gửi.' }) };
    }
    if (url === '/api/teachers/manager-email/preview' && method === 'POST') {
      const parsed = JSON.parse(opts.body || '{}');
      const mode = parsed.recipient_mode === 'official' ? 'official' : 'trial';
      return {
        ok: true,
        status: 200,
        json: async () => ({
          ok: true,
          smtp_ready: true,
          duplicate_recent: false,
          recipient_mode: mode,
          recipients: mode === 'official'
            ? ['quangda@mindx.net.vn', 'tuanpa@mindx.com.vn']
            : ['quangda@mindx.net.vn'],
          only_issues: Boolean(parsed.only_issues),
          snapshot_job_id: 301,
          filename: mode === 'official' ? 'Bao_Cao_Cong_Viec_GV_20261128.csv' : 'Bao_Cao_Cong_Viec_GV_20261128_THU_NGHIEM.csv',
          subject: '[MindX Ops] Báo cáo công việc Giáo viên',
          kpis: overviewPayload.kpis,
          teacher_row_count: 1,
          issue_class_count: 1,
          clean_teacher_count: 1,
          preview_rows: [
            {
              teacher_key: 'alpha_gv',
              teacher_name: 'Nguyen Van Alpha',
              total_classes: 1,
              att_summary_issues_classes: 1,
              missing_lms_comments_classes: 1,
              missing_zalo_classes: 0,
              btvn_ungraded_total: 3,
              checkpoint_ungraded_total: 1,
              spck_teaching_total: 0,
              urgent: true,
              issue_class_codes: ['VT-C-JSA01'],
            },
          ],
          preview_digest: `mgr_digest_${mode}`,
          gmail_compose_url: 'https://mail.google.com/mail/?view=cm',
        }),
      };
    }
    if (url === '/api/teachers/manager-email/send' && method === 'POST') {
      mgrSendAttempt += 1;
      if (mgrSendAttempt === 1) {
        return {
          ok: false,
          status: 409,
          json: async () => ({ detail: { code: 'DUPLICATE_EMAIL_SEND', message: 'Báo cáo Quản lý vừa gửi.' } }),
        };
      }
      return { ok: true, status: 200, json: async () => ({ ok: true, delivery_status: 'SENT_SMTP', message: 'Đã gửi Quản lý.' }) };
    }
    if (url === '/api/teachers/remind-email/batch-preview' && method === 'POST') {
      return {
        ok: true,
        status: 200,
        json: async () => ({
          ok: true,
          smtp_ready: true,
          snapshot_job_id: 301,
          eligible_count: 1,
          skipped_count: 0,
          any_duplicate_recent: false,
          eligible_items: [
            {
              teacher_key: 'alpha_gv',
              teacher_name: 'Nguyen Van Alpha',
              recipient_email: 'alpha.gv@mindx.net.vn',
              issue_class_count: 1,
              reminded_within_24h: false,
              duplicate_recent: false,
              last_sent_at: null,
            },
          ],
          skipped_items: [],
          batch_preview_digest: 'batch_digest_123',
        }),
      };
    }
    if (url === '/api/teachers/remind-email/batch-send' && method === 'POST') {
      return {
        ok: true,
        status: 200,
        json: async () => ({
          ok: true,
          delivery_status: 'SENT_SMTP',
          total: 1,
          sent_count: 1,
          dry_run_count: 0,
          skipped_count: 0,
          failed_count: 0,
          results: [{ teacher_key: 'alpha_gv', teacher_name: 'Nguyen Van Alpha', status: 'SENT_SMTP', message: 'Đã gửi.' }],
          message: 'Đã xử lý 1 GV: gửi 1.',
        }),
      };
    }
    if (url === '/api/teachers/schedule' && method === 'POST') {
      const parsed = JSON.parse(opts.body || '{}');
      return {
        ok: true,
        status: 200,
        json: async () => ({
          ok: true,
          schedule: {
            enabled: Boolean(parsed.enabled),
            times: ['08:00', '20:30'],
            next_run_at: '2026-12-09T08:00:00+07:00',
            last_triggered_at: null,
            last_skip_reason: '',
            isolated_blocked: false,
          },
        }),
      };
    }
    if (url.startsWith('/api/jobs/')) {
      return { ok: true, status: 200, json: async () => ({ id: 801, job_type: 'TEACHER_OPS_SYNC', status: 'RUNNING', progress: 40 }) };
    }
    return { ok: true, status: 200, json: async () => ({}) };
  });

  vm.runInContext(scriptSourceByPath.get('/static/js/state.js'), harness.context);
  vm.runInContext(jobsSource, harness.context);
  vm.runInContext(teachersSource, harness.context);

  // 1. Load overview -> KPIs + 2 GV rows
  await vm.runInContext('loadTeachersOverview()', harness.context);
  assertFrontend(harness.elements.get('teachers-kpi-gv').textContent === '2', 'teachers KPI GV must render 2');
  assertFrontend(harness.elements.get('teachers-kpi-btvn').textContent === '4', 'teachers KPI BTVN+CP must render 4');
  assertFrontend(harness.elements.get('teachers-tbody').children.length === 2, 'teacher view must render 2 rows');

  // 2. Filter only issues -> 1 GV row
  harness.context.document.getElementById('teachers-only-issues-checkbox').checked = true;
  vm.runInContext('onTeachersFilterChange()', harness.context);
  assertFrontend(harness.elements.get('teachers-tbody').children.length === 1, 'only-issues filter must reduce to 1 GV');

  // 3. Expand row -> 2 TRs (teacher + detail row)
  vm.runInContext("toggleTeacherExpand('alpha_gv')", harness.context);
  assertFrontend(harness.elements.get('teachers-tbody').children.length === 2, 'expanding teacher must insert detail row');

  // 4. Switch to Class view -> 1 issue class
  vm.runInContext("setTeachersViewMode('class')", harness.context);
  assertFrontend(harness.elements.get('teachers-table-count').textContent === '1 lớp', 'class view must show 1 lớp');

  // 5. Copy Zalo reminder text
  await vm.runInContext("copyTeacherZaloNote('alpha_gv')", harness.context);
  assertFrontend(
    harness.clipboardWrites.some(txt => txt.includes('VT-C-JSA01')),
    'copyTeacherZaloNote must copy teacher reminder text',
  );

  // 6. Preview -> Duplicate 409 shows checkbox -> Confirm duplicate send succeeds
  await vm.runInContext("openTeacherEmailModal('alpha_gv')", harness.context);
  assertFrontend(
    harness.elements.get('teacher-email-recipient').textContent === 'alpha.gv@mindx.net.vn',
    'email preview modal must display LMS recipient email',
  );
  await vm.runInContext('confirmSendTeacherEmail()', harness.context);
  assertFrontend(
    !harness.elements.get('teacher-email-duplicate-wrap').classList.contains('hidden'),
    'DUPLICATE_EMAIL_SEND 409 must unhide duplicate confirmation checkbox',
  );
  harness.context.document.getElementById('teacher-email-confirm-duplicate').checked = true;
  await vm.runInContext('confirmSendTeacherEmail()', harness.context);
  const sendReqs = requests.filter(r => r.url === '/api/teachers/remind-email/send');
  assertFrontend(
    sendReqs.length === 2 && JSON.parse(sendReqs[1].body).confirm_duplicate === true,
    'second confirmSendTeacherEmail must send confirm_duplicate=true',
  );
  vm.runInContext('closeTeacherEmailModal()', harness.context);
  assertFrontend(
    harness.elements.get('teacherEmailModal').classList.contains('hidden'),
    'closeTeacherEmailModal must hide modal',
  );

  // 7. Manager summary email modal: open (trial) -> switch official -> duplicate 409 -> confirm duplicate -> close
  await vm.runInContext('openTeacherManagerEmailModal()', harness.context);
  assertFrontend(
    !harness.elements.get('teacherManagerEmailModal').classList.contains('hidden'),
    'openTeacherManagerEmailModal must show manager modal',
  );
  assertFrontend(
    harness.elements.get('teacher-mgr-email-recipients').textContent === 'quangda@mindx.net.vn',
    'default manager email mode must be trial (Owner)',
  );
  harness.context.document.getElementById('teacher-mgr-email-mode').value = 'official';
  await vm.runInContext('refreshTeacherManagerEmailPreview()', harness.context);
  assertFrontend(
    harness.elements.get('teacher-mgr-email-recipients').textContent.includes('tuanpa@mindx.com.vn'),
    'switching to official mode must preview official manager allowlist',
  );
  await vm.runInContext('confirmSendTeacherManagerEmail()', harness.context);
  assertFrontend(
    !harness.elements.get('teacher-mgr-email-duplicate-wrap').classList.contains('hidden'),
    'manager email DUPLICATE_EMAIL_SEND 409 must unhide duplicate confirmation checkbox',
  );
  harness.context.document.getElementById('teacher-mgr-email-confirm-duplicate').checked = true;
  await vm.runInContext('confirmSendTeacherManagerEmail()', harness.context);
  const mgrSendReqs = requests.filter(r => r.url === '/api/teachers/manager-email/send');
  assertFrontend(
    mgrSendReqs.length === 2
      && JSON.parse(mgrSendReqs[1].body).recipient_mode === 'official'
      && JSON.parse(mgrSendReqs[1].body).confirm_duplicate === true,
    'second confirmSendTeacherManagerEmail must send official + confirm_duplicate=true',
  );
  vm.runInContext('closeTeacherManagerEmailModal()', harness.context);
  assertFrontend(
    harness.elements.get('teacherManagerEmailModal').classList.contains('hidden'),
    'closeTeacherManagerEmailModal must hide manager modal',
  );

  // 8. Manual sync button posts /api/teachers/sync and tracks job
  vm.runInContext('currentJobActive = false; stopJobPolling();', harness.context);
  await vm.runInContext('triggerTeachersSync()', harness.context);
  assertFrontend(
    requests.some(r => r.url === '/api/teachers/sync' && r.method === 'POST'),
    'triggerTeachersSync must POST /api/teachers/sync',
  );
  await vm.runInContext("handleTeacherOpsJobTerminal({ id: 801, job_type: 'TEACHER_OPS_SYNC', status: 'SUCCESS' }, null)", harness.context);
  assertFrontend(
    harness.elements.get('teachers-sync-banner').classList.contains('hidden'),
    'handleTeacherOpsJobTerminal must hide sync banner',
  );

  // 9. Delta badge, warnings banner toggle, legend toggle, KPI click filter, expand all, sort, group Zalo copy
  assertFrontend(
    harness.elements.get('teachers-kpi-btvn-delta').textContent === '▼2',
    'KPI BTVN delta badge must show ▼2',
  );
  assertFrontend(
    !harness.elements.get('teachers-warnings-banner').classList.contains('hidden'),
    'warnings banner must unhide when warnings exist',
  );
  vm.runInContext('toggleTeachersWarnings()', harness.context);
  assertFrontend(
    !harness.elements.get('teachers-warnings-list').classList.contains('hidden'),
    'toggleTeachersWarnings must expand warnings list',
  );
  harness.context.document.getElementById('teachers-legend-panel').classList.add('hidden');
  vm.runInContext('toggleTeachersLegend()', harness.context);
  assertFrontend(
    !harness.elements.get('teachers-legend-panel').classList.contains('hidden'),
    'toggleTeachersLegend must toggle legend panel',
  );
  vm.runInContext("setTeachersViewMode('teacher')", harness.context);
  harness.context.document.getElementById('teachers-only-issues-checkbox').checked = false;
  vm.runInContext("applyTeachersKpiFilter('GRADING')", harness.context);
  assertFrontend(
    harness.context.document.getElementById('teachers-filter-issue').value === 'GRADING',
    'applyTeachersKpiFilter(GRADING) must set issue filter to GRADING',
  );
  vm.runInContext("applyTeachersKpiFilter('GRADING')", harness.context);
  assertFrontend(
    harness.context.document.getElementById('teachers-filter-issue').value === 'ALL',
    'clicking active KPI filter again must reset to ALL',
  );
  vm.runInContext("sortTeachersBy('name')", harness.context);
  vm.runInContext('toggleExpandAllTeachers()', harness.context);
  assertFrontend(
    harness.elements.get('teachers-toggle-expand-all-btn').textContent === 'Thu gọn tất cả',
    'toggleExpandAllTeachers must expand all and flip label',
  );
  await vm.runInContext('copyAllTeachersZaloSummary()', harness.context);
  assertFrontend(
    harness.clipboardWrites.some(txt => txt.includes('TỔNG HỢP CÔNG VIỆC')),
    'copyAllTeachersZaloSummary must copy group Zalo summary text',
  );

  // 10. Batch email modal: open -> send -> close
  await vm.runInContext('openTeacherBatchEmailModal()', harness.context);
  assertFrontend(
    !harness.elements.get('teacherBatchEmailModal').classList.contains('hidden'),
    'openTeacherBatchEmailModal must show batch modal',
  );
  await vm.runInContext('confirmSendTeacherBatchEmail()', harness.context);
  assertFrontend(
    requests.some(r => r.url === '/api/teachers/remind-email/batch-send' && r.method === 'POST'),
    'confirmSendTeacherBatchEmail must POST /api/teachers/remind-email/batch-send',
  );
  vm.runInContext('closeTeacherBatchEmailModal()', harness.context);
  assertFrontend(
    harness.elements.get('teacherBatchEmailModal').classList.contains('hidden'),
    'closeTeacherBatchEmailModal must hide batch modal',
  );

  // 11. Schedule panel save posts /api/teachers/schedule
  harness.context.document.getElementById('teachers-schedule-enabled').checked = true;
  harness.context.document.getElementById('teachers-schedule-times-input').value = '08:00, 20:30';
  await vm.runInContext('saveTeachersSchedule()', harness.context);
  assertFrontend(
    requests.some(r => r.url === '/api/teachers/schedule' && r.method === 'POST'),
    'saveTeachersSchedule must POST /api/teachers/schedule',
  );
  assertFrontend(
    harness.elements.get('teachers-schedule-btn').textContent.includes('08:00, 20:30'),
    'saveTeachersSchedule must update schedule button label',
  );
}

async function checkZaloOnlyOptionAMode() {
  const requests = [];
  const todaySyncBodies = [];
  const confirmPrompts = [];
  let serverLmsCheckEnabled = false;
  let planRunnable = true;

  const todayItemSpckAndLmsMissing = {
    target_key: '2026:49:VT-C4K-GA01:12:2026-12-05',
    week: 49,
    year: 2026,
    week_label: 'W49/2026',
    is_current_week: true,
    class_code: 'VT-C4K-GA01',
    lesson: '12',
    lesson_num: 12,
    class_date: '05/12/2026',
    class_date_iso: '2026-12-05',
    group_name: '[VT]-C4K-GA01',
    person: 'GV Option A',
    missing_zalo_group: false,
    phase: 'ENDED',
    phase_label: 'Đã tan ca',
    eligible_for_sync: true,
    time_range_display: '18:00 – 20:00',
    is_coding: true,
    is_robotics: false,
    spck_exempt_course: false,
    is_spck_session: true,
    requires_spck: true,
    zalo_category: 'DONE',
    zalo_status_label: '✅ Đã báo cáo',
    nx_zalo_checked: true,
    lms_checked: false,
    lms_status_text: '❌ Chưa điểm danh LMS',
    lms_attendance: { status: 'MISSING_ATTENDANCE', attended_count: 0, absent_count: 0 },
    lms_comments: { status: 'MISSING', submitted_count: 0, exempt_count: 0 },
    lms_spck: {
      status: 'MISSING',
      submitted_count: 0,
      attended_count: 5,
      exempt_count: 0,
      missing_comment_count: 5,
      summary_text: '❌ Chưa nộp SPCK (5/5 HS)',
      detail_notes: ['[SPCK] Chưa nộp (0/5)'],
    },
    nx_lms_checked: false,
    lms_ready_for_tick: false,
    bcnb_completed_both: true,
    issues: [{ code: 'LMS_SPCK_MISSING', severity: 'FAIL', text: '[SPCK] Chưa nộp (0/5)' }],
    fail_count: 1,
    note_count: 0,
  };
  const todayItemMissingZalo = {
    target_key: '2026:49:VT-JSB02:04:2026-12-05',
    week: 49,
    year: 2026,
    week_label: 'W49/2026',
    is_current_week: true,
    class_code: 'VT-JSB02',
    lesson: '4',
    lesson_num: 4,
    class_date: '05/12/2026',
    class_date_iso: '2026-12-05',
    group_name: '[VT]-JSB02',
    person: 'GV Zalo Miss',
    missing_zalo_group: false,
    phase: 'ENDED',
    phase_label: 'Đã tan ca',
    eligible_for_sync: true,
    time_range_display: '19:00 – 21:00',
    is_coding: true,
    is_robotics: false,
    spck_exempt_course: false,
    is_spck_session: false,
    requires_spck: false,
    zalo_category: 'MISSING',
    zalo_status_label: '❌ Chưa nhận xét',
    nx_zalo_checked: false,
    lms_checked: false,
    lms_attendance: { status: 'MISSING_ATTENDANCE', attended_count: 0, absent_count: 0 },
    lms_comments: { status: 'MISSING', submitted_count: 0, exempt_count: 0 },
    nx_lms_checked: false,
    lms_ready_for_tick: false,
    bcnb_completed_both: false,
    issues: [],
    fail_count: 1,
    note_count: 0,
  };

  const harness = createFrontendHarness(async (url, opts = {}) => {
    const method = (opts && opts.method) || 'GET';
    requests.push({ url, method, body: opts && opts.body });
    if (url.startsWith('/api/workflow/status')) {
      return {
        ok: true,
        status: 200,
        json: async () => ({
          workflow: null,
          smart_scan: null,
          lms_check_enabled: serverLmsCheckEnabled,
        }),
      };
    }
    if (url === '/api/workflow/plan-and-lms' && method === 'POST') {
      return {
        ok: true,
        status: 200,
        json: async () => ({
          status: 'started',
          workflow_id: 'wf-zalo-only-1',
          initial_job_id: 910,
          workflow: {
            workflow_id: 'wf-zalo-only-1',
            status: 'RUNNING',
            active_job_id: 910,
            message: 'Bước 1/1: Đang dò kế hoạch 2 tuần BCNB & nhóm Zalo...',
            steps: [
              { key: 'discovery', label: 'Dò kế hoạch 2 tuần', status: 'RUNNING', job_id: 910 },
              { key: 'lms_analysis', label: 'Quét LMS & đối chiếu', status: 'SKIPPED' },
              { key: 'lms_tick', label: 'Tự động tích NX LMS', status: 'SKIPPED' },
            ],
          },
        }),
      };
    }
    if (url === '/api/zalo-scan-plan') {
      return {
        ok: true,
        status: 200,
        json: async () => (
          planRunnable
            ? {
                available: true,
                snapshot_id: 91,
                target_count: 5,
                exempt_target_count: 0,
                required_week: { week: 49, year: 2026 },
                latest_week: { week: 50, year: 2026 },
                selected_weeks: [{ week: 49, year: 2026 }, { week: 50, year: 2026 }],
                lms_check_enabled: serverLmsCheckEnabled,
              }
            : {
                available: false,
                snapshot_id: null,
                lms_check_enabled: serverLmsCheckEnabled,
              }
        ),
      };
    }
    if (url.startsWith('/api/zalo-scan-preflight')) {
      return {
        ok: true,
        status: 200,
        json: async () => ({
          status: 'GREEN',
          mode: 'production',
          target_count: 5,
          worker_count: 1,
          checks: [],
        }),
      };
    }
    if (url.startsWith('/api/reports/weekly-summary')) {
      return {
        ok: true,
        status: 200,
        json: async () => ({
          week: 49,
          year: 2026,
          period_key: '2026-W49',
          lms_check_enabled: serverLmsCheckEnabled,
          available_weeks: [{ week: 49, year: 2026, period_key: '2026-W49', label: 'W49/2026' }],
          jobs: [],
          rows: [],
          items: [],
          lms_summary: { has_lms_data: false },
        }),
      };
    }
    if (url.startsWith('/api/today/overview')) {
      return {
        ok: true,
        status: 200,
        json: async () => ({
          target_date_iso: '2026-12-05',
          today_iso: '2026-12-05',
          is_today: true,
          scope: 'current_week',
          scope_week: { week: 49, year: 2026 },
          scope_label: 'Tuần thực tế W49/2026',
          execution_mode: 'production',
          lms_check_enabled: serverLmsCheckEnabled,
          snapshot: {
            snapshot_id: 91,
            is_stale: false,
            required_week: { week: 48, year: 2026 },
            latest_week: { week: 49, year: 2026 },
          },
          kpis: {
            total: { count: 2, ongoing: 0, upcoming: 0, ended: 2, missing_zalo_group: 0 },
            zalo: { submitted_or_exempt: 1, done: 1, late: 0, exempt: 0, missing: 1 },
            lms: { ready_for_tick: 0, missing_attendance_count: 0, attendance_unverified: 0, comment_issue_count: 0 },
            spck_b12_14: { total: 1, coding_total: 1, coding_complete: 0, robotics_total: 0, robotics_complete: 0, exempt_course_total: 0 },
            bcnb_pending: { need_nx_zalo: 1, need_nx_lms: 0, total_pending_rows: 1, completed_both_count: 1 },
          },
          items: [todayItemSpckAndLmsMissing, todayItemMissingZalo],
        }),
      };
    }
    if (url === '/api/today/sync' && method === 'POST') {
      todaySyncBodies.push(JSON.parse(opts.body || '{}'));
      return {
        ok: true,
        status: 200,
        json: async () => ({ job_id: 920, message: 'Đang quét Live Zalo...' }),
      };
    }
    if (url === '/api/jobs/latest') {
      return { ok: true, status: 200, json: async () => null };
    }
    if (/^\/api\/jobs\/\d+/.test(url)) {
      return { ok: true, status: 200, json: async () => ({ id: 910, job_type: 'ZALO_DISCOVERY', status: 'SUCCESS', message: 'OK' }) };
    }
    return { ok: true, status: 200, json: async () => ({}) };
  });

  harness.context.confirm = msg => {
    confirmPrompts.push(String(msg || ''));
    return true;
  };
  harness.context.window.confirm = harness.context.confirm;

  vm.runInContext(scriptSourceByPath.get('/static/js/state.js'), harness.context);
  vm.runInContext(jobsSource, harness.context);
  vm.runInContext(scriptSourceByPath.get('/static/js/today.js'), harness.context);
  await flushAsyncWork();
  harness.timers.clear();

  // 1. Default Zalo-only mode UI state (renderLmsCheckModeUi + initial today.js syncTodayLmsModeUi before loadTodayOverview)
  const todayHtmlSource = fs.readFileSync('templates/partials/today.html', 'utf8');
  assertFrontend(
    !todayHtmlSource.includes('NX LMS 0') &&
      /id="today-chip-missing-lms"[^>]*class="[^"]*\bhidden\b/.test(todayHtmlSource) &&
      /id="today-chip-spck"[^>]*class="[^"]*\bhidden\b/.test(todayHtmlSource),
    'today.html static markup must start in clean Zalo-only state without NX LMS 0 and with LMS/SPCK chips hidden',
  );
  assertFrontend(
    vm.runInContext('isLmsCheckEnabled()', harness.context) === false &&
      harness.elements.get('btn-discover-label').textContent === 'Dò kế hoạch tuần' &&
      harness.elements.get('btn-discover').title.includes('tạm tắt Quét & Tick LMS theo Phương án A') &&
      harness.elements.get('btn-lms-run').disabled === true &&
      harness.elements.get('btn-lms-run').title === 'Đang tạm tắt (ZALO_LMS_CHECK_ENABLED=false)' &&
      !harness.elements.get('dashboard-mode-lms-badge').classList.contains('hidden') &&
      harness.elements.get('dashboard-mode-lms-badge').textContent === 'Chỉ kiểm tra Zalo · Tạm tắt LMS' &&
      harness.elements.get('today-skip-completed-label').textContent === 'Bỏ qua lớp đã tick NX Zalo' &&
      harness.elements.get('today-sync-bcnb-label').textContent === 'Quét & Tick NX Zalo BCNB' &&
      !harness.elements.get('today-sync-selected-btn').title.includes('NX LMS') &&
      !harness.elements.get('today-copy-reminders-btn').title.includes('LMS') &&
      harness.elements.get('today-chip-missing-lms').classList.contains('hidden') &&
      harness.elements.get('today-chip-spck').classList.contains('hidden'),
    'Option A default Zalo-only mode must initialize Dashboard and Today UI controls cleanly on script load',
  );

  // 2. Step 1 production start skips LMS tick warning when !isLmsCheckEnabled()
  confirmPrompts.length = 0;
  await vm.runInContext('startPlanAndLmsWorkflow()', harness.context);
  await flushAsyncWork();
  harness.timers.clear();
  assertFrontend(
    confirmPrompts.length === 0 &&
      requests.some(r => r.url === '/api/workflow/plan-and-lms' && r.method === 'POST'),
    'Option A startPlanAndLmsWorkflow must proceed directly without LMS tick production confirm warning',
  );

  // 3. Step 2 alert wording when plan is not runnable and !isLmsCheckEnabled()
  vm.runInContext('activeWorkflowState = null; currentJobActive = false; zaloScanPlan = null;', harness.context);
  planRunnable = false;
  await vm.runInContext('startSmartScan()', harness.context);
  assertFrontend(
    harness.alerts.at(-1) === 'Hãy bấm Dò kế hoạch tuần để tạo kế hoạch hai tuần trước khi quét.',
    'Option A startSmartScan with missing plan must direct user to Dò kế hoạch tuần',
  );
  planRunnable = true;

  // 4. stripTeachingAiQcNotesInJs PII stripping (multi-line, pipe-delimited, inline, adversarial bypasses, ReDoS check)
  const teachingAiNoteWithPii = [
    '[Nhận xét Đánh giá chung]',
    '• Chưa có nhận xét Đánh giá chung (1 HS): Nguyen Van A.',
    '• Thiếu Điểm cần cải thiện (2 HS): Nguyen Van A, Tran Thi B.',
    '- Chính tả Summary: tìm hiểu -> tìm hiểu.',
    '- Lỗi chính tả: Tran Thi B (Diễn học muộn -> Đi học muộn).',
  ].join('\n');
  const piiCheck = vm.runInContext(
    `(() => {
      const rawOnly = ${JSON.stringify(teachingAiNoteWithPii)};
      const withZalo = rawOnly + ' | [Zalo] Sai ngày (05/12)';
      const withManualAndZalo = 'GV đổi lịch T5 | ' + rawOnly + ' | [Zalo] Thiếu ngày/buổi';
      const inlineWithManual = 'GV xin dời lịch T6; - Lỗi chính tả: Tran Thi B (sai -> đúng)';
      const botTagPlusEval = '[Zalo] Sai ngày (05/12) [Nhận xét Đánh giá chung] • Chưa có nhận xét (1 HS): Nguyen Van A.';
      const botTagPlusSpell = '[Zalo] Sai ngày (05/12) - Lỗi chính tả: Tran Thi B (a -> b)';
      const botTagPlusBullet = '[Zalo] Sai ngày (05/12) • Chưa có nhận xét Đánh giá chung (1 HS): Nguyen Van A.';
      const chainedTrailingSpell = '[Nhận xét Đánh giá chung] • HS: Nguyen Van A. [Zalo] Sai ngày - Lỗi chính tả: Tran Thi B (a -> b)';
      const semiInsideNames = 'GV đổi lịch T5 [Nhận xét Đánh giá chung] • Thiếu Điểm mạnh: Nguyen Van A; Tran Thi B';
      const inlineHeaderNextGenericBullet = 'GV đổi lịch T5 [Nhận xét Đánh giá chung]\\n• Nhận xét quá ngắn (1 HS): Tran Thi B.\\n● Thêm nhận xét: Le Van C.';
      const manualDotNoDashSpell = 'GV đổi lịch T5. Lỗi chính tả: Tran Thi B (a -> b)';
      const multilineSpellHeader = '- Lỗi chính tả:\\n• Nguyen Van A (học bài -> học bài)\\n▪ Tran Thi B (sai -> đúng)';
      const noSpaceDashBullets = '[Nhận xét Đánh giá chung]\\n-Chưa có nhận xét Đánh giá chung (1 HS): Nguyen Van A.\\n-Học sinh nghỉ: Tran Thi B.';
      const pipeInsideAiBullet = '• Thiếu Lời khuyên | Giải pháp (1 HS): Nguyen Van A.';
      const orphanShortBullets = 'GV ghi chú • Chưa có nhận xét (1 HS): Nguyen Van A.\\n• Thiếu Điểm tốt (2 HS): Tran Thi B.\\n◦ Đánh giá chung: Le Van C.';
      const nfdDecomposed = ('GV đổi lịch T5 [Nhận xét Đánh giá chung] • Thiếu Điểm cần cải thiện (1 HS): Nguyen Van A.').normalize('NFD');
      const t0 = Date.now();
      const redosOut = stripTeachingAiQcNotesInJs('• Chưa có nhận xét ' + ' '.repeat(20000) + 'end');
      const redosMs = Date.now() - t0;
      return {
        strippedOnly: stripTeachingAiQcNotesInJs(rawOnly),
        strippedWithZalo: stripTeachingAiQcNotesInJs(withZalo),
        strippedManualZalo: stripTeachingAiQcNotesInJs(withManualAndZalo),
        strippedInline: stripTeachingAiQcNotesInJs(inlineWithManual),
        botTagPlusEval: stripTeachingAiQcNotesInJs(botTagPlusEval),
        botTagPlusSpell: stripTeachingAiQcNotesInJs(botTagPlusSpell),
        botTagPlusBullet: stripTeachingAiQcNotesInJs(botTagPlusBullet),
        chainedTrailingSpell: stripTeachingAiQcNotesInJs(chainedTrailingSpell),
        semiInsideNames: stripTeachingAiQcNotesInJs(semiInsideNames),
        inlineHeaderNextGenericBullet: stripTeachingAiQcNotesInJs(inlineHeaderNextGenericBullet),
        manualDotNoDashSpell: stripTeachingAiQcNotesInJs(manualDotNoDashSpell),
        multilineSpellHeader: stripTeachingAiQcNotesInJs(multilineSpellHeader),
        noSpaceDashBullets: stripTeachingAiQcNotesInJs(noSpaceDashBullets),
        pipeInsideAiBullet: stripTeachingAiQcNotesInJs(pipeInsideAiBullet),
        orphanShortBullets: stripTeachingAiQcNotesInJs(orphanShortBullets),
        nfdDecomposed: stripTeachingAiQcNotesInJs(nfdDecomposed),
        redosOut,
        redosMs,
      };
    })()`,
    harness.context,
  );
  assertFrontend(
    piiCheck.strippedOnly === '' &&
      piiCheck.strippedWithZalo === '[Zalo] Sai ngày (05/12)' &&
      piiCheck.strippedManualZalo === 'GV đổi lịch T5 | [Zalo] Thiếu ngày/buổi' &&
      piiCheck.strippedInline === 'GV xin dời lịch T6' &&
      piiCheck.botTagPlusEval === '[Zalo] Sai ngày (05/12)' &&
      piiCheck.botTagPlusSpell === '[Zalo] Sai ngày (05/12)' &&
      piiCheck.botTagPlusBullet === '[Zalo] Sai ngày (05/12)' &&
      piiCheck.chainedTrailingSpell === '[Zalo] Sai ngày' &&
      piiCheck.semiInsideNames === 'GV đổi lịch T5' &&
      piiCheck.inlineHeaderNextGenericBullet === 'GV đổi lịch T5' &&
      piiCheck.manualDotNoDashSpell === 'GV đổi lịch T5.' &&
      piiCheck.multilineSpellHeader === '' &&
      piiCheck.noSpaceDashBullets === '' &&
      piiCheck.pipeInsideAiBullet === '' &&
      piiCheck.orphanShortBullets === 'GV ghi chú' &&
      piiCheck.nfdDecomposed === 'GV đổi lịch T5' &&
      piiCheck.redosOut === '' &&
      piiCheck.redosMs < 200 &&
      !JSON.stringify(piiCheck).includes('Nguyen Van A') &&
      !JSON.stringify(piiCheck).includes('Tran Thi B') &&
      !JSON.stringify(piiCheck).includes('Le Van C'),
    `stripTeachingAiQcNotesInJs adversarial checks failed: ${JSON.stringify(piiCheck)}`,
  );

  // 5. resolveDashboardRowIssueDescription, resolveDashboardRowLmsStatus, resolveRowIsFailed, resolveRowIssueSeverity in Zalo-only mode
  const zaloOnlyRowChecks = vm.runInContext(
    `(() => {
      const rowDoneWithLmsFailAndPii = {
        group: 'VT-C4K-OPT-A',
        person: 'GV Test',
        status: '✅ Đã nộp – Có minh chứng',
        evidence_state: 'SUBMITTED_VERIFIED',
        is_failed: true,
        nx_lms_checked: false,
        lms_status: '❌ Chưa nộp LMS',
        lms_attendance: { status: 'MISSING_ATTENDANCE', attended_count: 0, absent_count: 0 },
        lms_comments: { status: 'MISSING', submitted_count: 0 },
        lms_spck: { status: 'MISSING', submitted_count: 0, attended_count: 4, exempt_count: 0 },
        qc_issue_note: 'GV đổi lịch T5 | ' + ${JSON.stringify(teachingAiNoteWithPii)} + ' | [NOTE:LMS_SUMMARY_NOTE] [LMS] Chưa có nội dung bài; [FAIL:LMS_SPCK_MISSING] [SPCK] Chưa nộp (0/4); [Zalo] Sai ngày (05/12)',
        quality_issues: [
          { code: 'LMS_QUALITY_FAIL', severity: 'FAIL', text: 'Chưa nhận xét học viên (6/6 HS)' },
          { code: 'ZALO_REPORT_WRONG_DATE', severity: 'NOTE', text: '[Zalo] Sai ngày (05/12)' },
        ],
        lms_quality_issues: [{ code: 'LMS_SPCK_MISSING', severity: 'FAIL', text: '[SPCK] Chưa nộp (0/4)' }],
        zalo_content_issues: [{ code: 'ZALO_REPORT_WRONG_DATE', severity: 'NOTE', text: '[Zalo] Sai ngày (05/12)' }],
        scan_target: { week: 49, year: 2026, class_code: 'VT-C4K-OPT-A', lesson: '12', class_date: '05/12/2026', class_date_iso: '2026-12-05' },
      };
      const rowMissingZaloWithStructuredLmsFail = {
        group: 'VT-C4K-MISS-Z',
        person: 'GV Miss',
        status: '❌ Chưa nhận xét',
        evidence_state: 'NOT_FOUND_VERIFIED',
        quality_issues: [
          { code: 'LMS_QUALITY_FAIL', severity: 'FAIL', text: 'Chưa điểm danh buổi học' },
          { code: 'ZALO_REPORT_NO_DATE', severity: 'NOTE', text: '[Zalo] Thiếu ngày/buổi' },
        ],
        scan_target: { week: 49, year: 2026, class_code: 'VT-C4K-MISS-Z', lesson: '3', class_date: '05/12/2026', class_date_iso: '2026-12-05' },
      };
      const rowExplicitStaleLmsFail = {
        group: 'VT-EXPLICIT-STALE',
        person: 'GV Stale',
        status: '✅ Đã nộp – Có minh chứng',
        evidence_state: 'SUBMITTED_VERIFIED',
        is_failed: true,
        scan_target: { week: 49, year: 2026, class_code: 'VT-EXPLICIT-STALE', lesson: '5', class_date: '05/12/2026', class_date_iso: '2026-12-05' },
      };
      zaloScanPlan = { snapshot_id: 91, required_week: { week: 49, year: 2026 } };
      renderZaloResults([rowDoneWithLmsFailAndPii, rowMissingZaloWithStructuredLmsFail, rowExplicitStaleLmsFail], true, { snapshotId: 91, periodKey: '2026-W49' });
      const firstRowStatusChildren = document.getElementById('results-table').children[0].children[3].children;
      const firstRowTexts = firstRowStatusChildren.map(c => c.textContent || '').join(' || ');
      const lmsDiv = firstRowStatusChildren.find(c => String(c.textContent || '').startsWith('LMS: '));
      const failedKeys = collectFailedRequiredWeekTargetKeys([rowDoneWithLmsFailAndPii, rowMissingZaloWithStructuredLmsFail, rowExplicitStaleLmsFail]);
      return {
        lmsStatus: resolveDashboardRowLmsStatus(rowDoneWithLmsFailAndPii),
        issueDesc: resolveDashboardRowIssueDescription(rowDoneWithLmsFailAndPii),
        missingIssueDesc: resolveDashboardRowIssueDescription(rowMissingZaloWithStructuredLmsFail),
        missingIssueSev: resolveRowIssueSeverity(rowMissingZaloWithStructuredLmsFail),
        doneIsFailed: resolveRowIsFailed(rowDoneWithLmsFailAndPii),
        missingIsFailed: resolveRowIsFailed(rowMissingZaloWithStructuredLmsFail),
        staleDoneIsFailed: resolveRowIsFailed(rowExplicitStaleLmsFail),
        countFailed: document.getElementById('count-failed').innerText,
        countSuccess: document.getElementById('count-success').innerText,
        failedKeyList: failedKeys.keys,
        lmsDivText: lmsDiv ? lmsDiv.textContent : '',
        lmsDivClass: lmsDiv ? String(lmsDiv.className || '') : '',
        firstRowTexts,
      };
    })()`,
    harness.context,
  );
  assertFrontend(
    zaloOnlyRowChecks.lmsStatus === '⏸ Tạm tắt (Teaching theo dõi)' &&
      zaloOnlyRowChecks.lmsDivText === 'LMS: ⏸ Tạm tắt (Teaching theo dõi)' &&
      !zaloOnlyRowChecks.lmsDivClass.includes('text-rose-700') &&
      zaloOnlyRowChecks.lmsDivClass.includes('text-slate-500') &&
      zaloOnlyRowChecks.issueDesc === 'GV đổi lịch T5; [Zalo] Sai ngày (05/12)' &&
      zaloOnlyRowChecks.missingIssueDesc === '[Zalo] Thiếu ngày/buổi' &&
      zaloOnlyRowChecks.missingIssueSev === 'NOTE' &&
      !zaloOnlyRowChecks.firstRowTexts.includes('Nguyen Van A') &&
      !zaloOnlyRowChecks.firstRowTexts.includes('Tran Thi B') &&
      !zaloOnlyRowChecks.firstRowTexts.includes('[LMS]') &&
      !zaloOnlyRowChecks.firstRowTexts.includes('[SPCK]') &&
      !zaloOnlyRowChecks.firstRowTexts.includes('Chưa nhận xét học viên') &&
      zaloOnlyRowChecks.doneIsFailed === false &&
      zaloOnlyRowChecks.staleDoneIsFailed === false &&
      zaloOnlyRowChecks.missingIsFailed === true &&
      zaloOnlyRowChecks.countFailed === 1 &&
      zaloOnlyRowChecks.countSuccess === 2 &&
      JSON.stringify(zaloOnlyRowChecks.failedKeyList) === JSON.stringify(['2026-W49|VT-C4K-MISS-Z|3|2026-12-05']),
    `Zalo-only row resolution/rendering failed: ${JSON.stringify(zaloOnlyRowChecks)}`,
  );

  // 6. Today page in Zalo-only mode (lms_check_enabled: false)
  await vm.runInContext('loadTodayOverview()', harness.context);
  await flushAsyncWork();
  assertFrontend(
    vm.runInContext('todayLmsCheckEnabled', harness.context) === false &&
      harness.elements.get('today-skip-completed-label').textContent === 'Bỏ qua lớp đã tick NX Zalo' &&
      !harness.elements.get('today-check-live-btn').title.includes('và LMS') &&
      harness.elements.get('today-sync-bcnb-label').textContent === 'Quét & Tick NX Zalo BCNB' &&
      harness.elements.get('today-spck-panel').classList.contains('hidden') &&
      harness.elements.get('today-chip-missing-lms').classList.contains('hidden') &&
      harness.elements.get('today-chip-missing-lms').className.includes('hidden') &&
      harness.elements.get('today-chip-spck').classList.contains('hidden') &&
      harness.elements.get('today-chip-spck').className.includes('hidden') &&
      harness.elements.get('today-kpi-lms-sub').textContent === 'Tạm tắt (Teaching theo dõi)' &&
      harness.elements.get('today-kpi-spck-sub').textContent === 'Tạm tắt (Teaching theo dõi)',
    'Today page in Option A Zalo-only mode must hide SPCK panel & LMS/SPCK chips and show Zalo-only labels/subtitles',
  );
  const todayReasonsCheck = vm.runInContext(
    `({
      doneZaloOnly: collectTodayMissingReasons(todayAllItems[0]),
      missingZaloOnly: collectTodayMissingReasons(todayAllItems[1]),
    })`,
    harness.context,
  );
  assertFrontend(
    todayReasonsCheck.doneZaloOnly.length === 0 &&
      todayReasonsCheck.missingZaloOnly.length === 1 &&
      todayReasonsCheck.missingZaloOnly[0].includes('Chưa nhận xét'),
    `collectTodayMissingReasons in Zalo-only mode must return ONLY Zalo missing reasons: ${JSON.stringify(todayReasonsCheck)}`,
  );
  confirmPrompts.length = 0;
  vm.runInContext('currentJobActive = false; activeWorkflowState = null;', harness.context);
  await vm.runInContext('triggerTodayLiveSync(false)', harness.context);
  await flushAsyncWork();
  harness.timers.clear();
  assertFrontend(
    todaySyncBodies.length === 1 &&
      todaySyncBodies[0].tick_lms === false &&
      confirmPrompts.length === 1 &&
      !confirmPrompts[0].includes('NX LMS'),
    'Today sync in Option A Zalo-only mode must send tick_lms=false and omit NX LMS from confirm prompt',
  );

  // 7. Re-enabling via server lms_check_enabled: true restores LMS UI cleanly (while STILL stripping Teaching PII!)
  serverLmsCheckEnabled = true;
  vm.runInContext('currentJobActive = false; activeWorkflowState = null;', harness.context);
  await vm.runInContext('refreshWorkflowStatus({ silent: true })', harness.context);
  await vm.runInContext('loadTodayOverview()', harness.context);
  await flushAsyncWork();
  assertFrontend(
    vm.runInContext('isLmsCheckEnabled()', harness.context) === true &&
      harness.elements.get('btn-discover-label').textContent === 'Kế hoạch & Tick LMS' &&
      harness.elements.get('btn-lms-run').disabled === false &&
      harness.elements.get('dashboard-mode-lms-badge').classList.contains('hidden') &&
      vm.runInContext('todayLmsCheckEnabled', harness.context) === true &&
      harness.elements.get('today-skip-completed-label').textContent === 'Bỏ qua lớp đã tick đủ (Zalo + LMS)' &&
      harness.elements.get('today-sync-bcnb-label').textContent === 'Quét & Tick xanh BCNB' &&
      !harness.elements.get('today-spck-panel').classList.contains('hidden') &&
      !harness.elements.get('today-chip-missing-lms').classList.contains('hidden') &&
      !harness.elements.get('today-chip-spck').classList.contains('hidden') &&
      vm.runInContext("resolveRowIsFailed({ status: '✅ Đã nộp', evidence_state: 'SUBMITTED_VERIFIED', is_failed: true })", harness.context) === true,
    'Hydrating lms_check_enabled=true must restore Dashboard and Today LMS UI controls and explicit is_failed',
  );
  const piiStillStrippedWhenEnabled = vm.runInContext(
    `resolveDashboardRowIssueDescription({
      qc_issue_note: 'GV đổi lịch T5 | ' + ${JSON.stringify(teachingAiNoteWithPii)} + ' | [LMS] Chưa có nội dung bài; [Zalo] Sai ngày (05/12)'
    })`,
    harness.context,
  );
  assertFrontend(
    !piiStillStrippedWhenEnabled.includes('Nguyen Van A') &&
      !piiStillStrippedWhenEnabled.includes('Tran Thi B') &&
      piiStillStrippedWhenEnabled.includes('GV đổi lịch T5') &&
      piiStillStrippedWhenEnabled.includes('[LMS] Chưa có nội dung bài') &&
      piiStillStrippedWhenEnabled.includes('[Zalo] Sai ngày (05/12)'),
    `Teaching AI PII must remain stripped even when lms_check_enabled=true, got: ${piiStillStrippedWhenEnabled}`,
  );
  // And hydrating false from /api/reports/weekly-summary switches back to Zalo-only UI
  serverLmsCheckEnabled = false;
  await vm.runInContext('loadWeeklyHistorySummary({ week: 49, year: 2026, keepLiveMode: true, silent: true })', harness.context);
  assertFrontend(
    vm.runInContext('isLmsCheckEnabled()', harness.context) === false &&
      harness.elements.get('btn-discover-label').textContent === 'Dò kế hoạch tuần' &&
      harness.elements.get('btn-lms-run').disabled === true,
    'Hydrating lms_check_enabled=false from /api/reports/weekly-summary must restore Zalo-only UI',
  );
}

async function runFrontendBehaviorChecks() {
  await checkJobPollingAndTerminalDetails();
  await checkGoogleFormHistoryAndHttpError();
  await checkLazyIncrementalLogs();
  await checkRequiredWeekDashboardView();
  await checkZaloPreflightUiSafety();
  await checkBcnbZaloGapView();
  await checkTeacherReminderCopyHelpers();
  await checkSelectiveRescanWorkflow();
  await checkManualApproveWorkflow();
  await checkLmsPreviewDetailAndClassSelection();
  await checkGoogleFormFetchLmsStudentsAndIdempotency();
  await checkWeeklyHistoryAndCsvExport();
  await checkPhase57FrontendHardening();
  await checkTodayLivePageWorkflow();
  await checkTwoButtonWeeklyWorkflow();
  await checkTeachersReportPageWorkflow();
  await checkZaloOnlyOptionAMode();
  console.log(`template-js-contract-ok scripts=${scriptSources.length} handlers=${handlerNames.size} behavior=17`);
}

runFrontendBehaviorChecks().catch(error => {
  console.error(error);
  process.exitCode = 1;
});
