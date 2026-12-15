# MindX Auto — Zalo, LMS & BCNB Automation

<p align="left">
  <img src="https://img.shields.io/badge/Python-3.14-3776AB?logo=python&logoColor=white" alt="Python 3.14" />
  <img src="https://img.shields.io/badge/FastAPI-0.136-009688?logo=fastapi&logoColor=white" alt="FastAPI" />
  <img src="https://img.shields.io/badge/Playwright-Chromium-2EAD33?logo=playwright&logoColor=white" alt="Playwright" />
  <img src="https://img.shields.io/badge/Database-SQLite%20%2B%20aiosqlite-003B57?logo=sqlite&logoColor=white" alt="SQLite" />
  <img src="https://img.shields.io/badge/AI-Google%20Gemini-4285F4?logo=googlegemini&logoColor=white" alt="Gemini" />
  <img src="https://img.shields.io/badge/Tests-858%20Passing-16A34A" alt="Tests Passing" />
  <img src="https://img.shields.io/badge/Branch%20Coverage-80.9%25-2563EB" alt="Coverage" />
</p>

**MindX Auto (`zaloAutomation`)** là hệ thống vận hành cục bộ trên Windows hỗ trợ kiểm tra báo cáo giảng dạy, tổng hợp công việc giáo viên trên **MindX LMS & Teaching**, đồng bộ trạng thái bảng kiểm tra nhận xét (**Teaching / BCNB**) và tự động hóa điền **Google Form** theo triết lý **Fail-Closed** (luôn xem trước, kiểm chứng bằng chứng rõ ràng, lưu vết kiểm toán và không bao giờ suy đoán khi dữ liệu mơ hồ).

---

## Tính năng cốt lõi

### 1. Quét Báo Cáo Zalo & Tích BCNB (`Zalo Auto`)
- **Luồng hoàn thành tuần 2 nút (`DEC-060`) & Dò kế hoạch 2 tuần (`Auto Discovery`)**: Thu thập bảng lớp học trên Teaching (`BCNB` hỗ trợ song song bố cục **13 cột Teaching 2026-12** và **15 cột legacy**), đối chiếu danh sách nhóm lớp Zalo theo mã lớp chuẩn, phát hiện dòng thiếu/mơ hồ (`dropped_rows`) và đóng băng snapshot bất biến trước khi quét; Nút `2. Quét hoàn thành` tự động chạy quét đầy đủ ở Lần 1 và quét chọn lọc các lớp lỗi ở Lần 2+ xuyên snapshot.
- **Quét Zalo có bằng chứng hình ảnh**: Phân loại báo cáo buổi học theo luật kết hợp AI gợi ý có kiểm soát, chụp ảnh minh chứng độ nét cao (`2x`, hỗ trợ phóng to `100% / 185% / 260%`), nhận diện fail-closed giới hạn lịch sử 14 ngày Zalo Web, tự động hoãn các buổi chưa kết thúc giờ học (`⏳ Chưa tới giờ kiểm tra`), hỗ trợ **Quét lại chọn lọc (`Selective Re-scan`)** và **Duyệt tay 1-Click** gắn chữ ký `SHA-256` của ảnh bằng chứng.
- **Chế độ mặc định chỉ-Zalo (`ZALO_LMS_CHECK_ENABLED=false`, `DEC-065`) & Tùy chọn kiểm định LMS/SPCK**: Mặc định chỉ kiểm tra và tích `NX Zalo`, bảo toàn byte-for-byte ghi chú Teaching AI QC trên BCNB và lọc sạch PII tên học viên trên API/UI/CSV/Email; khi bật lại `ZALO_LMS_CHECK_ENABLED=true`, hỗ trợ đầy đủ kiểm định nội dung bài học, nhận xét từng học viên và SPCK Buổi 12–14 khử PII.
- **Tự động cập nhật BCNB có đọc ngược (`Read-back Verification`)**: Tách biệt độc lập thao tác tích checkbox và thao tác cập nhật cột `Mô tả vấn đề (TE/TF/QC)`, bảo toàn nguyên vẹn ghi chú thủ công của QC và xác minh lại dữ liệu trên DOM sau khi lưu.

### 2. Trang Riêng "Báo Cáo GV" (LMS & Teaching + Mail Nhắc Việc SMTP)
- **Tổng hợp 8 đầu việc chỉ-đọc (`TEACHER_OPS_SYNC`, `DEC-061`, `DEC-064`)**: Đọc trực tiếp MindX LMS GraphQL và Teaching GET chỉ-đọc (`0 /hocbu.php`, `0` PII học viên) để tổng hợp Điểm danh, Nội dung bài học & B14 Top 1–3, Nhận xét LMS, BTVN/Checkpoint chưa chấm, SPCK B12–14 theo từng buổi, Thư cuối khóa B14, Dự án SPCK / Điểm tổng kết Teaching (chống nhiễu lớp `<B7`) và NX Zalo/LMS 48h.
- **Giao diện Theo GV / Theo Lớp & 3 luồng Mail SMTP có kiểm toán (`DEC-062`, `DEC-064`)**: Hiển thị KPI bấm lọc nhanh kèm biến động `Delta ▼/▲`, nút `Copy Zalo nhóm`, cùng 3 luồng gửi Mail SMTP có xem trước, `preview_digest` và chặn gửi trùng (`Mail` lẻ từng GV, `Gửi Mail hàng loạt` tối đa 30 GV, và `Gửi Mail Quản lý` kèm CSV), đi kèm lịch tự động quét chỉ-đọc phía server (tắt mặc định).

### 3. Tra Cứu Lịch Sử Tuần, Xuất CSV Lỗi & Gửi Email Quản Lý
- **Tổng hợp tuần chuẩn xác & Tương thích lịch sử (DB-B)**: Hợp nhất kết quả quét nền, các lượt quét lại chọn lọc, lịch sử duyệt tay và dữ liệu lịch sử cũ trong SQLite theo đúng khóa buổi học.
- **Phân cấp mức độ cảnh báo trực quan**:
  - **Mức Đỏ (`❌`)**: Chưa gửi báo cáo Zalo (`❌ Chưa nhận xét`) hoặc (khi bật kiểm tra LMS) chưa hoàn tất nhận xét buổi học trên LMS.
  - **Mức Cảnh báo Vàng (`⚠️`)**: Cảnh báo SPCK khi bật kiểm tra LMS, kèm danh sách nhắc nhở chi tiết từng hạng mục QC (đã lọc PII Teaching AI QC).
- **Đa định dạng xuất bản**: Xuất file CSV chuẩn `UTF-8 BOM` (**7 cột** mặc định ở chế độ chỉ-Zalo, **8 cột** khi bật lại LMS), bảng HTML tương thích Webmail doanh nghiệp / Gmail, sao chép nhanh danh sách nhắc giảng viên 1-Click và gửi SMTP TLS có kiểm soát `allowlist` người nhận.

### 4. Đối Chiếu & Tích LMS Tự Động (sau cờ `ZALO_LMS_CHECK_ENABLED=true`)
- Quét trực tiếp danh sách lớp quá hạn điểm danh / nhận xét trên Web LMS (hoặc từ ảnh chụp), đối chiếu với bảng BCNB tuần hiện tại để dựng bảng xem trước **Dự kiến tick** vs **Không tick** (khi `ZALO_LMS_CHECK_ENABLED=false`, các endpoint `/api/lms/*` dừng fail-closed `409 LMS_CHECK_DISABLED`).
- Cho phép chọn/bỏ chọn từng lớp, khóa toàn vẹn kế hoạch bằng mã băm dùng một lần (`plan_digest` + `selection_digest`) trước khi thực thi.

### 5. Trích Xuất Học Viên & Điền Google Form
- Lấy trực tiếp danh sách học viên đang học theo mã lớp từ LMS (hỗ trợ cả lớp không quá hạn và hậu tố `-HB`) hoặc trích xuất qua OCR Gemini từ ảnh danh sách lớp.
- Hỗ trợ cấu hình ánh xạ câu hỏi (`Q&A Mapping`), câu hỏi trắc nghiệm / dropdown, khóa chống gửi trùng (`idempotency`), giới hạn tốc độ và lưu ảnh chụp biểu mẫu đã ẩn danh tên học viên.

---

## Kiến trúc tổng quan

```mermaid
flowchart LR
    UI["Giao diện Web Tactile 3D<br/>(Jinja2 + Vanilla JS)"] --> API["FastAPI App & Routers<br/>(Auth, CSRF, Rate/Body Guard)"]
    API --> JD["Job Dispatcher<br/>(Heartbeat, Cancel, Lease)"]
    JD --> SVC["Core Services<br/>(Zalo, Báo cáo GV, LMS/SPCK QC, BCNB, Form, Email)"]
    SVC --> DB[("SQLite + aiosqlite<br/>(19 bảng + External Audit)")]
    SVC --> PW["Playwright Gateways<br/>(Persistent Profile Lock)"]
    SVC --> AI["Gemini AI Gateways<br/>(OCR & PII-Scrubbed Review)"]
    PW --> EXT["Hệ thống ngoài<br/>(Zalo Web · LMS · Teaching BCNB · Google Form)"]
```

| Thành phần | Công nghệ sử dụng |
|---|---|
| **Backend & API** | Python `3.14`, FastAPI `0.136`, Uvicorn `0.49` (`57` paths / `60` OpenAPI operations) |
| **Tự động hóa trình duyệt** | Playwright `1.60` (Chromium, persistent profile + file lock độc quyền) |
| **AI & Xử lý ngôn ngữ/ảnh** | Google Gemini (`google-genai`), kết hợp bộ phân loại luật tất định |
| **Cơ sở dữ liệu** | SQLite (`aiosqlite`), migration có kiểm tra checksum, sao lưu nóng & diễn tập khôi phục |
| **Giao diện người dùng** | Jinja2 Templates, Vanilla JavaScript, Tactile High-Contrast UI (WCAG AA) |
| **Kiểm định chất lượng** | `unittest` (`858` tests), `coverage` (`80.9%` branch), `ruff`, `mypy` (`84` files), Node JS contract check |

---

## Cấu trúc thư mục

```text
zaloAutomation/
├── main.py                     # Khởi tạo FastAPI app, middleware bảo mật & gắn 12 routers
├── api/                        # 12 module HTTP routes (Zalo, Workflow, Báo cáo GV, LMS, Google Form, Jobs, Auth, Health...)
├── core/                       # Cấu hình bất biến, DI Container, phân quyền RBAC & kiểm tra readiness
├── services/                   # Nghiệp vụ cốt lõi (quét Zalo, Workflow, Báo cáo GV, chấm LMS/SPCK, ghi BCNB, Email, Dispatcher)
├── classifiers/                # Bộ phân loại tin nhắn báo cáo Zalo theo luật & trích xuất ngày/buổi
├── googleform_autosubmit/      # Cấu hình môi trường, OCR danh sách lớp & trình điền Google Form
├── repositories/               # Truy cập dữ liệu SQLite (jobs, snapshots, reports, external_action_audit)
├── db/                         # Quản lý schema, migrations, sao lưu nóng & kiểm tra khôi phục
├── templates/ & static/        # Giao diện 5 khu vực (Zalo Auto, Báo cáo GV, Nộp Google Form, Cấu hình Nhóm, Chẩn đoán & Nhật ký)
├── scripts/                    # Khởi chạy local, kiểm tra bảo mật/bí mật, sao lưu & công cụ vận hành
├── tests/                      # 858 bài kiểm thử tự động & các cổng kiểm tra hợp đồng giao diện/kiến trúc
├── START.bat                   # Script khởi động nhanh ứng dụng trên Windows
├── DANG_NHAP_ZALO.bat          # Script mở hồ sơ trình duyệt để đăng nhập sẵn Zalo Web
└── CHECK_QUALITY.ps1           # Cổng kiểm định chất lượng toàn diện (chế độ cô lập -Isolated)
```

---

## Cài đặt & Khởi chạy nhanh (Windows)

### 1. Chuẩn bị môi trường
Yêu cầu **Python 3.14** và **Node.js** (phục vụ kiểm tra hợp đồng JavaScript giao diện):

```powershell
python -m venv venv
.\venv\Scripts\python.exe -m pip install -r requirements.lock.txt
.\venv\Scripts\python.exe -m playwright install chromium
```

### 2. Cấu hình biến môi trường
Sao chép tệp mẫu `.env.example` thành `.env` và điền thông tin vận hành cục bộ (tuyệt đối không đưa `.env` lên Git):

```powershell
Copy-Item .env.example .env
```

> **Lưu ý an toàn mặc định**: Giữ `BCNB_DRY_RUN=true` và `GOOGLE_FORM_MODE=dry-run` khi chạy thử nghiệm để hệ thống chỉ lập kế hoạch và mô phỏng mà không ghi ra hệ thống ngoài.

### 3. Đăng nhập phiên Zalo & Khởi động ứng dụng
1. Chạy `DANG_NHAP_ZALO.bat` trong lần đầu tiên để quét mã QR đăng nhập Zalo Web vào hồ sơ trình duyệt cục bộ, sau đó đóng cửa sổ trình duyệt.
2. Chạy `START.bat` (hoặc `.\venv\Scripts\python.exe -m scripts.run_local`).
3. Mở trình duyệt tại `http://127.0.0.1:8000` và kiểm tra trạng thái sẵn sàng tại `http://127.0.0.1:8000/api/health/ready` (`"ready": true`).

> Kiến trúc hiện tại được thiết kế cho **một tiến trình ứng dụng duy nhất** trên máy vận hành nhằm bảo vệ khóa hồ sơ trình duyệt (`zalo-profile.lock`) và cơ sở dữ liệu SQLite.

---

## Kiểm tra chất lượng mã nguồn

Chạy toàn bộ cổng kiểm tra chất lượng trong môi trường cô lập hoàn toàn (dùng dữ liệu tạm, tự động chặn trình duyệt thật, Gemini thật và SMTP thật):

```powershell
powershell -ExecutionPolicy Bypass -File .\CHECK_QUALITY.ps1 -Isolated
```

Kiểm tra nhanh hợp đồng JavaScript giao diện hoặc kiểm tra rò rỉ bí mật:

```powershell
node tests/check_template_js.js
.\venv\Scripts\python.exe -X utf8 -B -m scripts.phase9a_audit
```

---

## Nguyên tắc an toàn dữ liệu & vận hành

1. **Bảo vệ dữ liệu nhạy cảm & PII**: Không bao giờ lưu `.env`, `database.db`, `runtime/`, `zalo_session/`, ảnh chụp minh chứng thật hoặc thông tin cá nhân học viên vào Git. Nội dung nhận xét gửi qua AI đều được khử PII tự động hai lớp.
2. **Fail-Closed trước dữ liệu mơ hồ**: Lịch sử Zalo chưa đồng bộ đủ, mã lớp trùng/thiếu hoặc phản hồi mạng bất thường đều được giữ ở trạng thái `Cần kiểm tra thủ công` (`CATEGORY_REVIEW`), không tự động suy diễn hay ghi đè.
3. **Xem trước & Lưu vết kiểm toán (`Audit Trail`)**: Mọi thao tác cập nhật ra bên ngoài (BCNB/Teaching, LMS, Google Form, Email) đều ghi nhận ý định vào `external_action_audit`, không tự phát lại mù quáng các tác vụ production bị gián đoạn và luôn hỗ trợ sao lưu SQLite trước khi nâng cấp.

---

## Tài liệu dự án

- [PROJECT_SUMMARY.md](PROJECT_SUMMARY.md) — Đặc tả kiến trúc, luồng dữ liệu và hợp đồng nghiệp vụ tổng quan.
- [PROJECT_STATE.md](PROJECT_STATE.md) — Snapshot ngắn gọn về trạng thái kiểm chứng gần nhất và lưu ý vận hành mở.
- [CHANGELOG.md](CHANGELOG.md) — Nhật ký chi tiết lịch sử phát triển tính năng và các bản vá kỹ thuật.
- [PROJECT_DECISIONS.md](PROJECT_DECISIONS.md) — Sổ ghi nối tiếp các quyết định kiến trúc, an toàn và quy trình (`DEC-001` → nay).
- [CLASS_LIFECYCLE.md](CLASS_LIFECYCLE.md) — Quy tắc nghiệp vụ về vòng đời mã lớp và khóa học.
- [AGENTS.md](AGENTS.md) — Quy tắc điều phối và cổng kiểm chứng dành cho lập trình viên & AI Agent.
