        const pasteArea = document.getElementById('paste-area');
        const imgPreview = document.getElementById('image-preview');
        const placeholder = document.getElementById('upload-placeholder');
        const overlay = document.getElementById('preview-overlay');

        const GOOGLEFORM_IDEMPOTENCY_STORAGE_KEY = 'googleform.idempotency.v1';

        function googleFormStorage() {
            try {
                return typeof localStorage === 'undefined' ? null : localStorage;
            } catch (err) {
                return null;
            }
        }

        function googleFormStudentMarker(students) {
            const canonical = JSON.stringify((students || []).map(student => ({
                name: String(student.name || '').normalize('NFKC').trim().split(/\s+/).filter(Boolean).join(' '),
                class_code: String(student.class_code || '').normalize('NFKC').trim().split(/\s+/).filter(Boolean).join('').toUpperCase()
            })));
            let hash = 2166136261;
            for (let index = 0; index < canonical.length; index += 1) {
                hash ^= canonical.charCodeAt(index);
                hash = Math.imul(hash, 16777619);
            }
            return (hash >>> 0).toString(16);
        }

        function newGoogleFormIdempotencyKey() {
            if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') {
                return crypto.randomUUID();
            }
            return `${Date.now()}-${Math.random().toString(16).slice(2)}`;
        }

        function restoreGoogleFormIdempotencyState() {
            const storage = googleFormStorage();
            if (!storage) return;
            try {
                const saved = JSON.parse(storage.getItem(GOOGLEFORM_IDEMPOTENCY_STORAGE_KEY) || 'null');
                if (saved && saved.key && saved.marker) {
                    googleformBatchId = String(saved.key);
                    googleformBatchMarker = String(saved.marker);
                }
            } catch (err) {
                try {
                    storage.removeItem(GOOGLEFORM_IDEMPOTENCY_STORAGE_KEY);
                } catch (ignoreErr) {}
            }
        }

        function clearGoogleFormIdempotencyState() {
            googleformBatchId = null;
            googleformBatchMarker = null;
            const storage = googleFormStorage();
            if (storage) {
                try {
                    storage.removeItem(GOOGLEFORM_IDEMPOTENCY_STORAGE_KEY);
                } catch (ignoreErr) {}
            }
        }

        function ensureGoogleFormIdempotencyKey(students) {
            const marker = googleFormStudentMarker(students);
            const storage = googleFormStorage();
            let saved = null;
            if (storage) {
                try {
                    saved = JSON.parse(storage.getItem(GOOGLEFORM_IDEMPOTENCY_STORAGE_KEY) || 'null');
                } catch (err) {
                    saved = null;
                }
            }
            const knownMarker = saved && saved.key === googleformBatchId
                ? String(saved.marker || '')
                : (typeof googleformBatchMarker === 'string' ? googleformBatchMarker : null);
            if (!googleformBatchId || knownMarker !== marker) {
                googleformBatchId = newGoogleFormIdempotencyKey();
            }
            googleformBatchMarker = marker;
            if (storage) {
                try {
                    storage.setItem(GOOGLEFORM_IDEMPOTENCY_STORAGE_KEY, JSON.stringify({
                        key: googleformBatchId,
                        marker,
                        updated_at: new Date().toISOString()
                    }));
                } catch (ignoreErr) {}
            }
            return googleformBatchId;
        }

        restoreGoogleFormIdempotencyState();

        function setPreviewImage(base64) {
            imgPreview.src = base64;
            imgPreview.classList.remove('hidden');
            overlay.classList.remove('hidden');
            overlay.classList.add('flex');
            placeholder.classList.add('hidden');
            setTimeout(() => { imgPreview.classList.remove('opacity-0'); }, 10);
        }

        pasteArea.addEventListener('paste', async (e) => {
            e.preventDefault();
            for (let item of e.clipboardData.items) {
                if (item.type.indexOf('image') !== -1) {
                    const file = item.getAsFile();
                    if (!validateClientImage(file)) return;
                    const reader = new FileReader();
                    reader.onload = async (event) => {
                        setPreviewImage(event.target.result);
                        await uploadImage(event.target.result);
                    };
                    reader.readAsDataURL(file);
                }
            }
        });

        async function handleFileUpload(e) {
            if (e.target.files[0] && validateClientImage(e.target.files[0])) {
                const reader = new FileReader();
                reader.onload = async (event) => {
                    setPreviewImage(event.target.result);
                    await uploadImage(event.target.result);
                };
                reader.readAsDataURL(e.target.files[0]);
            }
        }

        function validateClientImage(file) {
            const allowed = new Set(['image/png', 'image/jpeg', 'image/webp']);
            if (!file || !allowed.has(file.type)) {
                alert('Chỉ hỗ trợ PNG, JPEG hoặc WEBP.');
                return false;
            }
            if (file.size > 8 * 1024 * 1024) {
                alert('Ảnh vượt quá giới hạn 8 MB.');
                return false;
            }
            return true;
        }

        async function createRuntimeUpload(base64Data, purpose) {
            const response = await fetch('/api/uploads', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ image_data: base64Data, purpose })
            });
            const data = await response.json();
            if (!response.ok || !data.upload_id) {
                throw new Error(data.detail || data.error || 'Không thể tải ảnh.');
            }
            return data;
        }

        async function uploadImage(base64Data) {
            googleformUploadInFlight += 1;
            setOcrBusy(ocrBusy);
            try {
                const data = await createRuntimeUpload(base64Data, 'googleform_ocr');
                googleformUploadIds.push(data.upload_id);
            } catch (err) {
                alert("Lỗi tải ảnh: " + err.message);
            } finally {
                googleformUploadInFlight -= 1;
                setOcrBusy(ocrBusy);
            }
        }

        let ocrStudents = [];
        let googleformLastFailedStudents = [];
        let googleformUnresolvedAudits = [];
        let googleformUnresolvedFetchSeq = 0;
        const googleformResolvingAuditIds = new Set();

        function normalizeGoogleFormStudent(student) {
            return {
                name: String((student && student.name) || '')
                    .normalize('NFKC')
                    .trim()
                    .split(/\s+/)
                    .filter(Boolean)
                    .join(' '),
                class_code: String((student && student.class_code) || '')
                    .normalize('NFKC')
                    .trim()
                    .split(/\s+/)
                    .filter(Boolean)
                    .join('')
                    .toUpperCase()
            };
        }

        function extractSafeRetryableGoogleFormStudents(payload) {
            const empty = { failedStudents: [], unknownCount: 0, verifiedCount: 0 };
            if (!payload || payload.kind !== 'googleform_submit' || !Array.isArray(payload.outcomes)) {
                return empty;
            }
            const unsafeKeys = new Set();
            let unknownCount = 0;
            let verifiedCount = 0;

            for (const item of payload.outcomes) {
                if (!item || typeof item !== 'object') continue;
                const normalized = normalizeGoogleFormStudent(item);
                const key = `${normalized.name.toLowerCase()}\0${normalized.class_code}`;
                const isProvenSafeFailed = item.success === false && item.outcome === 'FAILED';
                if (!isProvenSafeFailed && (normalized.name || normalized.class_code)) {
                    unsafeKeys.add(key);
                }
                if (item.outcome === 'UNKNOWN') {
                    unknownCount += 1;
                } else if (item.success === true || item.outcome === 'VERIFIED' || item.outcome === 'DRY_RUN') {
                    verifiedCount += 1;
                }
            }

            const failedStudents = [];
            const seenFailed = new Set();
            for (const item of payload.outcomes) {
                if (!item || typeof item !== 'object') continue;
                if (item.success !== false || item.outcome !== 'FAILED') continue;
                const normalized = normalizeGoogleFormStudent(item);
                if (!normalized.name || !normalized.class_code) continue;
                const key = `${normalized.name.toLowerCase()}\0${normalized.class_code}`;
                if (unsafeKeys.has(key) || seenFailed.has(key)) continue;
                seenFailed.add(key);
                failedStudents.push(normalized);
            }

            return { failedStudents, unknownCount, verifiedCount };
        }

        function clearGoogleFormFailedRetryBanner() {
            googleformLastFailedStudents = [];
            if (typeof document === 'undefined' || typeof document.getElementById !== 'function') return;
            const banner = document.getElementById('googleform-failed-retry-banner');
            const summary = document.getElementById('googleform-failed-retry-summary');
            const warning = document.getElementById('googleform-unknown-warning');
            const button = document.getElementById('btnLoadFailedGoogleFormStudents');
            if (banner && banner.classList) banner.classList.add('hidden');
            if (summary) summary.textContent = '';
            if (warning) {
                warning.textContent = '';
                if (warning.classList) warning.classList.add('hidden');
            }
            if (button) {
                button.disabled = true;
                if (button.classList) button.classList.add('hidden');
            }
        }

        function updateGoogleFormFailedRetryBanner(job, payload) {
            const { failedStudents, unknownCount, verifiedCount } = extractSafeRetryableGoogleFormStudents(payload);
            if (!job || (failedStudents.length === 0 && unknownCount === 0)) {
                clearGoogleFormFailedRetryBanner();
                return;
            }
            googleformLastFailedStudents = failedStudents.map(student => ({
                name: student.name,
                class_code: student.class_code
            }));
            if (typeof document === 'undefined' || typeof document.getElementById !== 'function') return;
            const banner = document.getElementById('googleform-failed-retry-banner');
            const summary = document.getElementById('googleform-failed-retry-summary');
            const warning = document.getElementById('googleform-unknown-warning');
            const button = document.getElementById('btnLoadFailedGoogleFormStudents');
            if (!banner) return;
            if (banner.classList) banner.classList.remove('hidden');

            if (summary) {
                if (failedStudents.length > 0) {
                    const excludedParts = [];
                    if (verifiedCount > 0) excludedParts.push(`${verifiedCount} đã thành công`);
                    if (unknownCount > 0) excludedParts.push(`${unknownCount} không rõ kết quả`);
                    const excludedNote = excludedParts.length > 0
                        ? ` (${excludedParts.join(', ')} được loại trừ để tránh nộp trùng)`
                        : '';
                    summary.textContent = `Có ${failedStudents.length} học viên lỗi an toàn để nạp lại${excludedNote}.`;
                } else {
                    const extraNote = verifiedCount > 0
                        ? `${verifiedCount} đã thành công, ${unknownCount} ở trạng thái UNKNOWN`
                        : `${unknownCount} ở trạng thái UNKNOWN`;
                    summary.textContent = `Không có học viên lỗi nào đủ điều kiện tự động nạp lại (${extraNote}).`;
                }
            }

            if (warning) {
                if (unknownCount > 0) {
                    warning.textContent = `Cảnh báo: Có ${unknownCount} học viên ở trạng thái UNKNOWN (đã bấm gửi nhưng chưa xác nhận được kết quả). Hệ thống KHÔNG đưa các học viên này vào nút nạp lại — vui lòng kiểm tra thủ công trên Google Form trước khi thao tác.`;
                    if (warning.classList) warning.classList.remove('hidden');
                } else {
                    warning.textContent = '';
                    if (warning.classList) warning.classList.add('hidden');
                }
            }

            if (button) {
                if (failedStudents.length > 0) {
                    button.textContent = `Nạp lại ${failedStudents.length} học viên lỗi`;
                    button.disabled = Boolean(
                        ocrBusy || (typeof lmsStudentsFetchBusy !== 'undefined' && lmsStudentsFetchBusy)
                    );
                    if (button.classList) button.classList.remove('hidden');
                } else {
                    button.disabled = true;
                    if (button.classList) button.classList.add('hidden');
                }
            }
        }

        function loadFailedGoogleFormStudents() {
            if (
                ocrBusy
                || (typeof lmsStudentsFetchBusy !== 'undefined' && lmsStudentsFetchBusy)
                || !Array.isArray(googleformLastFailedStudents)
                || googleformLastFailedStudents.length === 0
            ) {
                return;
            }
            ocrStudents = googleformLastFailedStudents.map(student => ({
                name: String(student.name || ''),
                class_code: String(student.class_code || '')
            }));
            googleformLastFailedStudents = [];
            clearGoogleFormIdempotencyState();
            ensureGoogleFormIdempotencyKey(ocrStudents);
            renderOCRTable();

            if (typeof document === 'undefined' || typeof document.getElementById !== 'function') return;
            const summary = document.getElementById('googleform-failed-retry-summary');
            const button = document.getElementById('btnLoadFailedGoogleFormStudents');
            if (summary) {
                summary.textContent = `Đã nạp ${ocrStudents.length} học viên lỗi vào danh sách chờ nộp với mã đợt mới. Bấm “Bắt đầu Nộp Form” để gửi lại.`;
            }
            if (button) {
                button.disabled = true;
                if (button.classList) button.classList.add('hidden');
            }
        }

        function parseLmsClassCodesInput(rawText) {
            const tokens = String(rawText || '')
                .normalize('NFKC')
                .toUpperCase()
                .replace(/[–—]/g, '-')
                .split(/[,;\s]+/)
                .map(token => token.trim())
                .filter(Boolean);
            const result = [];
            const seen = new Set();
            for (const code of tokens) {
                if (!/^[A-Z0-9]{2,}(?:-[A-Z0-9]{2,})+$/.test(code)) {
                    throw new Error(`Mã lớp không hợp lệ: ${code}`);
                }
                if (!seen.has(code)) {
                    seen.add(code);
                    result.push(code);
                }
            }
            return result;
        }

        function setLmsStudentsFetchBusy(isBusy) {
            lmsStudentsFetchBusy = Boolean(isBusy);
            const btn = document.getElementById('btnFetchLmsStudents');
            const input = document.getElementById('lms-student-class-codes');
            if (btn) {
                btn.disabled = lmsStudentsFetchBusy || ocrBusy || googleformUploadInFlight > 0;
                btn.textContent = lmsStudentsFetchBusy ? 'Đang lấy từ LMS...' : 'Lấy từ LMS';
            }
            if (input) {
                input.disabled = lmsStudentsFetchBusy;
            }
            const ocrBtn = document.getElementById('btnRunOcr');
            if (ocrBtn) {
                ocrBtn.disabled = ocrBusy || lmsStudentsFetchBusy || googleformUploadInFlight > 0 || googleformUploadIds.length === 0;
            }
            const submitBtn = document.getElementById('btnSubmitGoogleForm');
            if (submitBtn) {
                submitBtn.disabled = ocrBusy || lmsStudentsFetchBusy || ocrStudents.length === 0;
            }
            const retryBtn = document.getElementById('btnLoadFailedGoogleFormStudents');
            if (retryBtn) {
                retryBtn.disabled = ocrBusy || lmsStudentsFetchBusy || googleformLastFailedStudents.length === 0;
            }
        }

        function setOcrBusy(isBusy) {
            ocrBusy = isBusy;
            const button = document.getElementById('btnRunOcr');
            if (button) {
                button.disabled = isBusy || (typeof lmsStudentsFetchBusy !== 'undefined' && lmsStudentsFetchBusy) || googleformUploadInFlight > 0 || googleformUploadIds.length === 0;
                button.textContent = isBusy ? 'Đang quét AI...' : 'Quét AI (Gemini Vision)';
            }
            const lmsBtn = document.getElementById('btnFetchLmsStudents');
            if (lmsBtn) {
                lmsBtn.disabled = isBusy || (typeof lmsStudentsFetchBusy !== 'undefined' && lmsStudentsFetchBusy) || googleformUploadInFlight > 0;
            }
            const submitBtn = document.getElementById('btnSubmitGoogleForm');
            if (submitBtn) {
                submitBtn.disabled = isBusy || (typeof lmsStudentsFetchBusy !== 'undefined' && lmsStudentsFetchBusy) || ocrStudents.length === 0;
            }
            const retryBtn = document.getElementById('btnLoadFailedGoogleFormStudents');
            if (retryBtn) {
                retryBtn.disabled = isBusy || (typeof lmsStudentsFetchBusy !== 'undefined' && lmsStudentsFetchBusy) || googleformLastFailedStudents.length === 0;
            }
        }

        function setOcrMessage(message, isError = false) {
            const tbody = document.getElementById('ocr-results-table');
            const tr = document.createElement('tr');
            const td = document.createElement('td');
            td.colSpan = 3;
            td.className = `px-5 py-8 text-center ${isError ? 'text-rose-400' : 'text-gray-500'}`;
            td.textContent = message;
            tr.appendChild(td);
            tbody.replaceChildren(tr);
        }

        async function fetchLmsStudentsForGoogleForm() {
            if ((typeof lmsStudentsFetchBusy !== 'undefined' && lmsStudentsFetchBusy) || ocrBusy) return;
            if (!canStartAnotherJob()) return;
            const input = document.getElementById('lms-student-class-codes');
            const rawValue = input ? input.value : '';
            let classCodes = [];
            try {
                classCodes = parseLmsClassCodesInput(rawValue);
            } catch (validationErr) {
                alert(validationErr.message || 'Mã lớp không hợp lệ.');
                return;
            }
            if (classCodes.length === 0) {
                alert('Vui lòng nhập ít nhất 1 mã lớp LMS (ví dụ: VT-C4K-GA41).');
                return;
            }
            if (classCodes.length > 20) {
                alert('Tối đa 20 mã lớp mỗi lần lấy danh sách học viên từ LMS.');
                return;
            }
            ocrStudents = [];
            clearGoogleFormFailedRetryBanner();
            setLmsStudentsFetchBusy(true);
            setOcrMessage(`Đang lấy danh sách học viên từ LMS (${classCodes.join(', ')})...`);
            try {
                const res = await fetch('/api/googleform/fetch-lms-students', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ class_codes: classCodes })
                });
                let data = {};
                try {
                    data = await res.json();
                } catch (parseErr) {
                    data = {};
                }
                if (!res.ok || !data.job_id) {
                    const detail = data && data.detail;
                    const detailMsg = detail && typeof detail === 'object'
                        ? (detail.message || detail.code)
                        : detail;
                    throw new Error(detailMsg || data.error || data.message || 'Không tạo được job lấy học viên từ LMS.');
                }
                trackJob(data.job_id);
            } catch (err) {
                setLmsStudentsFetchBusy(false);
                setOcrMessage(err.message || 'Lỗi kết nối máy chủ!', true);
            }
        }

        async function runOCR() {
            if (ocrBusy || (typeof lmsStudentsFetchBusy !== 'undefined' && lmsStudentsFetchBusy)) return;
            if (!canStartAnotherJob() || googleformUploadIds.length === 0) return;
            ocrStudents = [];
            clearGoogleFormFailedRetryBanner();
            setOcrBusy(true);
            setOcrMessage('Đang xử lý phân tích hình ảnh...');
            try {
                const pendingUploadIds = [...googleformUploadIds];
                const res = await fetch('/api/googleform/run-ocr', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ upload_ids: pendingUploadIds })
                });
                const data = await res.json();
                if (!res.ok || !data.job_id) throw new Error(data.detail || data.error || 'Không tạo được job OCR.');
                googleformUploadIds = [];
                trackJob(data.job_id);
            } catch (err) {
                setOcrBusy(false);
                setOcrMessage(err.message || 'Lỗi kết nối máy chủ!', true);
            }
        }

        function renderOCRTable() {
            const tbody = document.getElementById('ocr-results-table');
            tbody.replaceChildren();
            if (ocrStudents.length === 0) {
                setOcrMessage('Không trích xuất được học viên nào.');
                document.getElementById('btnSubmitGoogleForm').disabled = true;
                return;
            }
            ocrStudents.forEach((student, index) => {
                const tr = document.createElement('tr');
                tr.className = 'hover:bg-slate-50 transition-colors';
                ['name', 'class_code'].forEach(field => {
                    const td = document.createElement('td');
                    td.className = 'px-4 py-2 text-slate-700';
                    const input = document.createElement('input');
                    input.type = 'text';
                    input.value = String(student[field] || '');
                    input.className = 'bg-white border border-slate-200 focus:border-blue-500 rounded px-2 py-1 outline-none w-full text-xs text-slate-800';
                    input.addEventListener('change', event => {
                        ocrStudents[index][field] = event.target.value;
                        if (ocrStudents.length > 0 && typeof ensureGoogleFormIdempotencyKey === 'function') {
                            ensureGoogleFormIdempotencyKey(ocrStudents);
                        }
                    });
                    td.appendChild(input);
                    tr.appendChild(td);
                });
                const action = document.createElement('td');
                action.className = 'px-3 py-2 text-center';
                const remove = document.createElement('button');
                remove.className = 'text-rose-600 hover:text-white hover:bg-rose-600 w-7 h-7 rounded-lg transition-colors font-bold';
                remove.textContent = '×';
                remove.addEventListener('click', () => {
                    ocrStudents.splice(index, 1);
                    if (ocrStudents.length > 0 && typeof ensureGoogleFormIdempotencyKey === 'function') {
                        ensureGoogleFormIdempotencyKey(ocrStudents);
                    } else if (ocrStudents.length === 0) {
                        clearGoogleFormIdempotencyState();
                    }
                    renderOCRTable();
                });
                action.appendChild(remove);
                tr.appendChild(action);
                tbody.appendChild(tr);
            });
            document.getElementById('btnSubmitGoogleForm').disabled = false;
        }

        async function fetchMappings() {
            const tbody = document.getElementById('mapping-table');
            const countBadge = document.getElementById('mapping-count-badge');
            try {
                const res = await fetch('/api/googleform/mappings');
                if (!res.ok) throw new Error('Không tải được cấu hình mapping.');
                const data = await res.json();
                if (!data || !Array.isArray(data.mappings)) throw new Error('Dữ liệu cấu hình không hợp lệ.');
                if (data.mappings.length > 0) {
                    if (countBadge) {
                        countBadge.textContent = `Đang áp dụng ${data.mappings.length} quy tắc điền tự động`;
                        countBadge.className = 'ml-2 rounded-full bg-emerald-50 border border-emerald-200 px-2.5 py-0.5 text-[11px] font-semibold text-emerald-700';
                    }
                    tbody.replaceChildren();
                    data.mappings.forEach(mapping => {
                        const tr = document.createElement('tr');
                        tr.className = 'hover:bg-slate-50 transition-colors group';
                        const question = document.createElement('td');
                        question.className = 'px-4 py-2.5 text-slate-700 font-medium';
                        question.textContent = String(mapping.question || '');
                        const type = document.createElement('td');
                        type.className = 'px-4 py-2.5 text-xs text-slate-500';
                        type.textContent = mapping.field_type === 'radio' ? 'Trắc nghiệm' : (['select', 'dropdown'].includes(mapping.field_type) ? 'Hộp chọn' : 'Văn bản');
                        const value = document.createElement('td');
                        value.className = 'px-4 py-2.5 text-emerald-700 font-mono text-xs font-semibold';
                        value.textContent = String(mapping.value || '');
                        const action = document.createElement('td');
                        action.className = 'px-4 py-2.5 text-center';
                        const remove = document.createElement('button');
                        remove.className = 'text-rose-600 hover:text-rose-800 font-semibold text-xs transition-colors';
                        remove.textContent = 'Xóa';
                        remove.addEventListener('click', () => deleteMapping(Number(mapping.id)));
                        action.appendChild(remove);
                        tr.append(question, type, value, action);
                        tbody.appendChild(tr);
                    });
                } else {
                    if (countBadge) {
                        countBadge.textContent = 'Chưa có quy tắc điền tự động';
                        countBadge.className = 'ml-2 rounded-full bg-amber-50 border border-amber-200 px-2.5 py-0.5 text-[11px] font-semibold text-amber-800';
                    }
                    renderTableMessage(tbody, 4, 'Chưa có cấu hình mapping nào.');
                }
            } catch (err) {
                if (countBadge) {
                    countBadge.textContent = 'Không tải được cấu hình';
                    countBadge.className = 'ml-2 rounded-full bg-rose-50 border border-rose-200 px-2.5 py-0.5 text-[11px] font-semibold text-rose-700';
                }
                if (tbody && tbody.children.length <= 1) {
                    renderTableMessage(tbody, 4, 'Không tải được cấu hình mapping từ máy chủ.');
                }
            }
        }

        async function addMapping() {
            const q = document.getElementById('map-question').value;
            const t = document.getElementById('map-type').value;
            const v = document.getElementById('map-value').value;
            if (!q || !v) return alert("Vui lòng điền đủ câu hỏi và giá trị!");
            try {
                await fetch('/api/googleform/mappings', {
                    method: 'POST', headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ question: q, field_type: t, value: v })
                });
                document.getElementById('map-question').value = '';
                document.getElementById('map-value').value = '';
                fetchMappings();
            } catch (err) { alert("Lỗi lưu cấu hình"); }
        }

        async function deleteMapping(id) {
            try { await fetch('/api/googleform/mappings/' + id, { method: 'DELETE' }); fetchMappings(); } catch (err) {}
        }

        function formatGoogleFormAuditTimestamp(isoValue) {
            const raw = String(isoValue || '').trim();
            if (!raw) return '—';
            const parsed = new Date(raw);
            if (Number.isNaN(parsed.getTime())) return raw;
            try {
                return parsed.toLocaleString('vi-VN', {
                    hour: '2-digit',
                    minute: '2-digit',
                    day: '2-digit',
                    month: '2-digit',
                    year: 'numeric',
                    hour12: false
                });
            } catch (err) {
                return raw;
            }
        }

        function renderGoogleFormUnresolvedAudits(items) {
            if (typeof document === 'undefined' || typeof document.getElementById !== 'function') return;
            const panel = document.getElementById('googleform-unresolved-audits-panel');
            const summary = document.getElementById('googleform-unresolved-audits-summary');
            const listEl = document.getElementById('googleform-unresolved-audits-list');
            if (!panel || !listEl) return;

            const safeItems = Array.isArray(items) ? items : [];
            if (safeItems.length === 0) {
                if (panel.classList) panel.classList.add('hidden');
                if (summary) summary.textContent = '';
                listEl.replaceChildren();
                return;
            }

            if (panel.classList) panel.classList.remove('hidden');
            if (summary) {
                summary.textContent = `Cần kiểm tra thủ công: ${safeItems.length} ca nộp Google Form chưa rõ kết quả (UNKNOWN).`;
            }
            listEl.replaceChildren();

            safeItems.forEach(item => {
                if (!item || typeof item !== 'object') return;
                const auditId = Number(item.audit_id);
                const isResolving = googleformResolvingAuditIds.has(auditId);
                const canResolve = Boolean(item.can_resolve) && Number.isInteger(auditId) && auditId > 0;

                const row = document.createElement('div');
                row.className = 'rounded-xl border border-rose-300 bg-white px-3.5 py-2.5 flex flex-wrap items-center justify-between gap-3 shadow-sm';

                const infoWrap = document.createElement('div');
                infoWrap.className = 'min-w-0 flex-1 space-y-1';

                const headerLine = document.createElement('div');
                headerLine.className = 'flex flex-wrap items-center gap-1.5 text-xs';

                const studentEl = document.createElement('span');
                studentEl.className = 'font-extrabold text-slate-900';
                const studentName = String(item.student_name || '').trim() || 'Chưa rõ học viên';
                const classCode = String(item.class_code || '').trim();
                studentEl.textContent = classCode ? `${studentName} (${classCode})` : studentName;
                headerLine.appendChild(studentEl);

                if (item.job_id !== null && item.job_id !== undefined) {
                    const jobBadge = document.createElement('span');
                    jobBadge.className = 'rounded bg-slate-100 border border-slate-300 px-1.5 py-0.5 text-[10px] font-bold text-slate-700 font-mono';
                    jobBadge.textContent = `Job #${item.job_id}`;
                    headerLine.appendChild(jobBadge);
                }

                const outcomeBadge = document.createElement('span');
                outcomeBadge.className = 'rounded bg-rose-100 border border-rose-300 px-1.5 py-0.5 text-[10px] font-extrabold text-rose-800 uppercase';
                outcomeBadge.textContent = String(item.outcome || 'UNKNOWN');
                headerLine.appendChild(outcomeBadge);

                const modeBadge = document.createElement('span');
                modeBadge.className = 'rounded bg-amber-50 border border-amber-300 px-1.5 py-0.5 text-[10px] font-bold text-amber-900';
                modeBadge.textContent = item.mode === 'production' ? 'Production' : 'Dry-run';
                headerLine.appendChild(modeBadge);

                const timeEl = document.createElement('span');
                timeEl.className = 'text-[11px] font-mono text-slate-500';
                timeEl.textContent = formatGoogleFormAuditTimestamp(item.completed_at || item.created_at);
                headerLine.appendChild(timeEl);

                infoWrap.appendChild(headerLine);

                if (item.error_message) {
                    const errLine = document.createElement('p');
                    errLine.className = 'text-[11px] font-medium text-rose-700 leading-snug break-words';
                    errLine.textContent = String(item.error_message);
                    infoWrap.appendChild(errLine);
                }

                if (!canResolve) {
                    const waitLine = document.createElement('p');
                    waitLine.className = 'text-[11px] font-bold text-amber-800';
                    waitLine.textContent = 'Job nộp Google Form đang chạy — vui lòng chờ job kết thúc trước khi xác nhận thủ công.';
                    infoWrap.appendChild(waitLine);
                }

                const actionsWrap = document.createElement('div');
                actionsWrap.className = 'flex flex-wrap items-center gap-2 shrink-0';

                const btnSubmitted = document.createElement('button');
                btnSubmitted.type = 'button';
                btnSubmitted.className = 'px-3 py-1.5 rounded-lg border-2 border-emerald-700 bg-emerald-600 hover:bg-emerald-700 text-white text-[11px] font-extrabold disabled:opacity-50 disabled:cursor-not-allowed transition-colors';
                btnSubmitted.textContent = isResolving ? 'Đang lưu...' : 'Đã vào Form';
                btnSubmitted.disabled = !canResolve || isResolving;
                btnSubmitted.setAttribute('data-audit-resolution', 'CONFIRMED_SUBMITTED');
                btnSubmitted.onclick = () => resolveGoogleFormUnresolvedAudit(auditId, 'CONFIRMED_SUBMITTED', item);

                const btnNotSubmitted = document.createElement('button');
                btnNotSubmitted.type = 'button';
                btnNotSubmitted.className = 'px-3 py-1.5 rounded-lg border-2 border-slate-700 bg-slate-800 hover:bg-slate-900 text-white text-[11px] font-extrabold disabled:opacity-50 disabled:cursor-not-allowed transition-colors';
                btnNotSubmitted.textContent = isResolving ? 'Đang lưu...' : 'Chưa vào Form';
                btnNotSubmitted.disabled = !canResolve || isResolving;
                btnNotSubmitted.setAttribute('data-audit-resolution', 'CONFIRMED_NOT_SUBMITTED');
                btnNotSubmitted.onclick = () => resolveGoogleFormUnresolvedAudit(auditId, 'CONFIRMED_NOT_SUBMITTED', item);

                actionsWrap.append(btnSubmitted, btnNotSubmitted);
                row.append(infoWrap, actionsWrap);
                listEl.appendChild(row);
            });
        }

        async function fetchGoogleFormUnresolvedAudits() {
            const reqSeq = ++googleformUnresolvedFetchSeq;
            try {
                const res = await fetch('/api/googleform/unresolved-audits');
                if (!res.ok) return;
                const data = await res.json();
                if (reqSeq !== googleformUnresolvedFetchSeq) return;
                googleformUnresolvedAudits = Array.isArray(data && data.items) ? data.items : [];
                renderGoogleFormUnresolvedAudits(googleformUnresolvedAudits);
            } catch (err) {
                // Keep existing panel state on transient network error
            }
        }

        async function resolveGoogleFormUnresolvedAudit(auditId, resolution, item = null) {
            const numericId = Number(auditId);
            if (!Number.isInteger(numericId) || numericId <= 0) return;
            if (resolution !== 'CONFIRMED_SUBMITTED' && resolution !== 'CONFIRMED_NOT_SUBMITTED') return;
            if (googleformResolvingAuditIds.has(numericId)) return;

            const studentName = String((item && item.student_name) || '').trim();
            const classCode = String((item && item.class_code) || '').trim();
            const label = studentName && classCode
                ? `${studentName} (${classCode})`
                : (studentName || `audit #${numericId}`);
            const confirmMsg = resolution === 'CONFIRMED_SUBMITTED'
                ? `Xác nhận bạn đã kiểm tra trên Google Form và học viên "${label}" ĐÃ CÓ phản hồi? Hệ thống sẽ đóng trạng thái UNKNOWN thành VERIFIED (không gửi lại).`
                : `Xác nhận bạn đã kiểm tra trên Google Form và học viên "${label}" CHƯA CÓ phản hồi? Hệ thống sẽ đóng trạng thái UNKNOWN thành FAILED (không tự gửi lại).`;
            if (!confirm(confirmMsg)) return;

            googleformResolvingAuditIds.add(numericId);
            renderGoogleFormUnresolvedAudits(googleformUnresolvedAudits);
            try {
                const res = await fetch(`/api/googleform/audits/${numericId}/resolve`, {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({
                        resolution,
                        confirm_manual_check: true
                    })
                });
                let data = {};
                try {
                    data = await res.json();
                } catch (parseErr) {
                    data = {};
                }
                if (!res.ok) {
                    const detail = data && data.detail;
                    const detailMsg = detail && typeof detail === 'object'
                        ? (detail.message || detail.code)
                        : detail;
                    throw new Error(detailMsg || data.error || data.message || `Không thể cập nhật (HTTP ${res.status}).`);
                }
                googleformResolvingAuditIds.delete(numericId);
                await fetchGoogleFormUnresolvedAudits();
                if (typeof fetchGoogleFormHistory === 'function') {
                    fetchGoogleFormHistory();
                }
                if (typeof refreshCurrentZaloPreflight === 'function') {
                    refreshCurrentZaloPreflight();
                }
            } catch (err) {
                googleformResolvingAuditIds.delete(numericId);
                renderGoogleFormUnresolvedAudits(googleformUnresolvedAudits);
                alert(`Không thể xác nhận thủ công: ${err.message || 'Lỗi kết nối máy chủ.'}`);
            }
        }

        async function fetchGoogleFormHistory() {
            try {
                const res = await fetch('/api/googleform/history');
                const data = await res.json();
                const tbody = document.getElementById('form-history-table');
                if (data.history && data.history.length > 0) {
                    tbody.replaceChildren();
                    data.history.forEach(history => {
                        const tr = document.createElement('tr');
                        tr.className = 'hover:bg-slate-50 transition-colors';
                        const time = document.createElement('td');
                        time.className = 'px-3.5 py-2.5 text-[11px] text-slate-500 font-mono';
                        time.textContent = String(history.submitted_at || '');
                        const student = document.createElement('td');
                        student.className = 'px-3.5 py-2.5 text-xs font-medium text-slate-800';
                        student.textContent = `${history.student_name || ''} (${history.class_code || ''})`;
                        const status = document.createElement('td');
                        const isSuccess = String(history.status || '').includes('Thành công');
                        status.className = `px-3.5 py-2.5 text-xs font-semibold ${isSuccess ? 'text-emerald-700' : 'text-rose-600'}`;
                        const statusLabel = document.createElement('div');
                        statusLabel.textContent = String(history.status || '');
                        status.appendChild(statusLabel);
                        if (history.error_message) {
                            const errorMessage = document.createElement('div');
                            errorMessage.className = 'mt-1 whitespace-pre-wrap break-words text-[11px] font-normal leading-relaxed text-rose-600';
                            errorMessage.textContent = String(history.error_message);
                            status.appendChild(errorMessage);
                        }
                        const actionTd = document.createElement('td');
                        actionTd.className = 'px-3.5 py-2.5 text-xs text-center whitespace-nowrap';
                        if (history.screenshot_path) {
                            const viewBtn = document.createElement('button');
                            viewBtn.type = 'button';
                            viewBtn.className = 'px-2 py-1 bg-indigo-50 text-indigo-700 hover:bg-indigo-100 rounded border border-indigo-200 mr-1.5 transition text-[11px] font-semibold';
                            viewBtn.innerHTML = '<i class="fa-solid fa-image mr-1"></i>Xem hình';
                            viewBtn.onclick = () => openImageModal(`/api/googleform/submissions/${history.id}/screenshot`);

                            const deleteBtn = document.createElement('button');
                            deleteBtn.type = 'button';
                            deleteBtn.className = 'px-2 py-1 bg-rose-50 text-rose-700 hover:bg-rose-100 rounded border border-rose-200 transition text-[11px] font-semibold';
                            deleteBtn.innerHTML = '<i class="fa-solid fa-trash-can mr-1"></i>Xóa hình';
                            deleteBtn.onclick = () => deleteSubmissionScreenshot(history.id);

                            actionTd.append(viewBtn, deleteBtn);
                        } else {
                            const emptySpan = document.createElement('span');
                            emptySpan.className = 'text-slate-400 text-xs';
                            emptySpan.textContent = '—';
                            actionTd.appendChild(emptySpan);
                        }
                        tr.append(time, student, status, actionTd);
                        tbody.appendChild(tr);
                    });
                } else {
                    renderTableMessage(tbody, 4, 'Chưa có lịch sử nộp.');
                }
            } catch (err) {}
        }

        async function deleteSubmissionScreenshot(id) {
            if (!confirm("Bạn có chắc chắn muốn xóa ảnh chụp màn hình này?")) return;
            try {
                const res = await fetch(`/api/googleform/submissions/${id}/screenshot`, { method: 'DELETE' });
                if (res.ok) {
                    fetchGoogleFormHistory();
                } else {
                    alert("Không thể xóa ảnh chụp.");
                }
            } catch (err) {
                alert("Lỗi khi gửi yêu cầu xóa ảnh.");
            }
        }

        async function clearGoogleFormHistory() {
            if (!confirm("Bạn có chắc chắn muốn xóa toàn bộ lịch sử nộp form và các ảnh chụp liên quan?")) return;
            try {
                const res = await fetch('/api/googleform/history', { method: 'DELETE' });
                if (res.ok) {
                    fetchGoogleFormHistory();
                } else {
                    alert("Không thể xóa lịch sử nộp form.");
                }
            } catch (err) {
                alert("Lỗi khi gửi yêu cầu xóa lịch sử.");
            }
        }

        async function submitGoogleForm() {
            if (ocrStudents.length === 0) return alert("Danh sách học viên trống! Hãy lấy từ LMS hoặc quét AI trước.");
            if (ocrStudents.length > 200) return alert("Số lượng học viên vượt quá giới hạn 200 học viên mỗi đợt.");
            if ((typeof lmsStudentsFetchBusy !== 'undefined' && lmsStudentsFetchBusy) || ocrBusy) return;
            if (!canStartAnotherJob()) return;
            const intentKey = ensureGoogleFormIdempotencyKey(ocrStudents);
            if (!confirm(`Sẽ nộp form cho ${ocrStudents.length} học viên. Bắt đầu ngay?`)) return;
            try {
                const res = await fetch('/api/googleform/submit', {
                    method: 'POST', headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({
                        students: ocrStudents,
                        idempotency_key: intentKey
                    })
                });
                let data = {};
                try {
                    data = await res.json();
                } catch (parseError) {
                    data = {};
                }
                if (!res.ok) {
                    const detail = data && data.detail;
                    const detailMessage = detail && typeof detail === 'object'
                        ? (detail.message || detail.code)
                        : detail;
                    throw new Error(
                        detailMessage || data.error || data.message ||
                        `Máy chủ từ chối yêu cầu (HTTP ${res.status}).`
                    );
                }
                if (!data.job_id) {
                    throw new Error(data.detail || data.error || 'Máy chủ không trả về mã job.');
                }
                trackJob(data.job_id);
                alert(data.message || 'Đã bắt đầu xử lý Google Form.');
            } catch (err) {
                alert(`Không thể bắt đầu nộp Google Form: ${err.message || 'Lỗi kết nối máy chủ.'}`);
            }
        }
