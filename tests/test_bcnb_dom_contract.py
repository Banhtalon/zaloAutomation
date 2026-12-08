"""Behavioural DOM contract tests for BCNB helpers against a synthetic BCNB.

All network traffic is fulfilled locally by Playwright routing; any request to
an unexpected URL is aborted, so these tests never reach the real BCNB.
"""

import json
import unittest
from urllib.parse import parse_qs, urlsplit

from playwright.async_api import async_playwright

from services import bcnb_safety
from services.zalo_discovery_collection import (
    MAX_CLASS_STATUS_ROWS,
    BcnbClassStatusError,
    collect_bcnb_class_states,
)

BASE = "https://bcnb.synthetic.test"
DEFAULT_WEEK = 44
DEFAULT_YEAR = 2026


DATE_RANGE_LABEL = "Tuần (01/01/2026 - 07/01/2026)"
LABELS = (DATE_RANGE_LABEL, "Xem", "Lọc lịch")


def _render(week, year, *, variant, label=DATE_RANGE_LABEL):
    submit_attrs = ""
    extra = ""
    form_submit = '<button type="submit" {attrs} class="btn">' + label + "</button>"
    if variant == "disabled":
        submit_attrs = "disabled"
    elif variant == "foreign":
        # The only visible submit belongs to a different POST form.
        form_submit = ""
        extra = (
            '<form id="other" method="POST" action="/mutate"></form>'
            f'<button type="submit" form="other">{label}</button>'
        )
    elif variant == "foreign_nested":
        # Nested inside the week form markup but owned by a POST form.
        submit_attrs = 'form="other"'
        extra = '<form id="other" method="POST" action="/mutate"></form>'
    elif variant == "formmethod_post":
        submit_attrs = 'formmethod="post"'
    elif variant == "formaction":
        submit_attrs = 'formaction="/mutate"'
    elif variant == "client_only":
        submit_attrs = "onclick=\"event.preventDefault()\""
    method = "POST" if variant == "post_form" else "GET"
    return f"""<!doctype html><html><body>
<form method="{method}" action="/check_nhanxet.php">
  <input id="week-input" type="number" name="week" value="{week}">
  <input id="year-input" type="number" name="year" value="{year}">
  {form_submit.format(attrs=submit_attrs)}
</form>
{extra}
<table><thead><tr><th>Mã lớp</th><th>Buổi</th><th>NX Zalo</th></tr></thead>
<tbody><tr><td>VT-C4K-SI25</td><td>3</td><td><input type="checkbox"></td></tr></tbody></table>
<script>
  const currentWeek = {DEFAULT_WEEK};
  const currentYear = {DEFAULT_YEAR};
  const selectedWeek = {week};
  const selectedYear = {year};
</script>
</body></html>"""


class FakeJobRepo:
    async def ensure_not_cancelled(self, _job_id):
        return None


class BcnbDomContractTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.playwright = await async_playwright().start()
        self.browser = await self.playwright.chromium.launch(headless=True)
        self.context = await self.browser.new_context()
        self.requests = []
        self.variant = "ok"
        self.label = DATE_RANGE_LABEL
        self.status_payload = None
        await self.context.route("**/*", self._handle)
        self.page = await self.context.new_page()

    async def asyncTearDown(self):
        await self.context.close()
        await self.browser.close()
        await self.playwright.stop()

    async def _handle(self, route):
        request = route.request
        self.requests.append((request.method, request.url))
        parts = urlsplit(request.url)
        if not request.url.startswith(BASE):
            await route.abort()
            return
        query = parse_qs(parts.query)
        if parts.path == "/check_nhanxet.php" and request.method == "GET":
            week = int(query.get("week", [DEFAULT_WEEK])[0])
            year = int(query.get("year", [DEFAULT_YEAR])[0])
            await route.fulfill(
                status=200,
                content_type="text/html; charset=utf-8",
                body=_render(week, year, variant=self.variant, label=self.label),
            )
            return
        if parts.path == "/hocsinh.php" and request.method == "GET":
            await route.fulfill(
                status=200,
                content_type="application/json",
                body=json.dumps(self.status_payload(query)),
            )
            return
        await route.fulfill(status=405, body="blocked")

    def _non_get_requests(self):
        return [item for item in self.requests if item[0] != "GET"]

    async def _open(self, variant, label=DATE_RANGE_LABEL):
        self.variant = variant
        self.label = label
        await self.page.goto(f"{BASE}/check_nhanxet.php")

    async def test_date_range_submit_of_get_form_switches_server_week(self):
        for label in LABELS:
            with self.subTest(label=label):
                self.requests.clear()
                await self._open("ok", label)

                result = await bcnb_safety.select_week_checked(self.page, 43, 2026)

                self.assertEqual(result, (43, 2026))
                self.assertTrue(any("week=43" in url for _m, url in self.requests))
                self.assertEqual(self._non_get_requests(), [])

    async def test_unsafe_submit_controls_are_rejected(self):
        variants = (
            "disabled",
            "foreign",
            "foreign_nested",
            "formmethod_post",
            "formaction",
            "post_form",
        )
        for label in LABELS:
            for variant in variants:
                with self.subTest(label=label, variant=variant):
                    self.requests.clear()
                    await self._open(variant, label)
                    with self.assertRaisesRegex(RuntimeError, "Không xác định"):
                        await bcnb_safety.select_week_checked(self.page, 43, 2026)
                    self.assertEqual(self._non_get_requests(), [])
                    self.assertFalse(any("/mutate" in url for _m, url in self.requests))

    async def test_client_only_input_change_without_server_apply_fails_closed(self):
        await self._open("client_only")

        with self.assertRaisesRegex(RuntimeError, "máy chủ chưa áp dụng"):
            await bcnb_safety.select_week_checked(self.page, 43, 2026)

    async def test_collector_requests_full_page_and_maps_null_status_to_unknown(self):
        rows = [
            {"student_name": "Synthetic A", "class_code": "VT-A01", "class_status": "Finished"},
            {"student_name": "Synthetic B", "class_code": "VT-A01", "class_status": None},
            {"student_name": "Synthetic C", "class_code": "VT-B02", "class_status": "Finished"},
            {"student_name": "Synthetic D", "class_code": "VT-C03", "class_status": "  "},
        ] + [
            {"student_name": f"S{i}", "class_code": "VT-D04", "class_status": "Running"}
            for i in range(20)
        ]

        def paginated(query):
            start = int(query.get("start", ["0"])[0])
            length = int(query.get("length", ["15"])[0])
            if length < 0:
                length = 15
            return {
                "draw": 1,
                "recordsTotal": len(rows),
                "recordsFiltered": len(rows),
                "data": rows[start:start + length],
            }

        self.status_payload = paginated
        await self._open("ok")

        result = await collect_bcnb_class_states(
            self.page,
            1,
            job_repo=FakeJobRepo(),
            status_url=f"{BASE}/hocsinh.php?datatable=students",
        )

        states = {(item["class_code"], item["class_status"]) for item in result}
        self.assertEqual(
            states,
            {
                ("VT-A01", "FINISHED"),
                ("VT-A01", "UNKNOWN"),
                ("VT-B02", "FINISHED"),
                ("VT-C03", "UNKNOWN"),
                ("VT-D04", "RUNNING"),
            },
        )
        self.assertNotIn("synthetic", json.dumps(result).lower())
        status_urls = [url for _m, url in self.requests if "/hocsinh.php" in url]
        self.assertTrue(status_urls)
        query = parse_qs(urlsplit(status_urls[-1]).query)
        self.assertEqual(query["length"], [str(MAX_CLASS_STATUS_ROWS)])
        self.assertEqual(query["start"], ["0"])

    async def test_collector_rejects_server_that_ignores_length(self):
        rows = [
            {"class_code": f"VT-X{i:02d}", "class_status": "Finished"} for i in range(20)
        ]
        self.status_payload = lambda _query: {
            "draw": 1,
            "recordsTotal": len(rows),
            "recordsFiltered": len(rows),
            "data": rows[:15],
        }
        await self._open("ok")

        with self.assertRaises(BcnbClassStatusError):
            await collect_bcnb_class_states(
                self.page,
                2,
                job_repo=FakeJobRepo(),
                status_url=f"{BASE}/hocsinh.php?datatable=students",
            )

    async def test_teaching_2026_12_dom_contract_week_notice_columns_and_readback(self):
        # Synthetic Teaching 2026-12 13-col HTML (no currentWeek/currentYear JS vars)
        def _render_2026_12(week: int, year: int) -> str:
            is_cur = (week, year) == (50, 2026)
            notice = (
                '<div id="currentWeekNotice">Đang xem Tuần 50 (07/12/2026 - 13/12/2026)</div>'
                if is_cur
                else ""
            )
            reset_link = (
                ""
                if is_cur
                else '<a href="check_nhanxet.php" class="btn-clean">Tuần này</a>'
            )
            date_cell = "B14<br>07/12" if is_cur else "B13<br>30/11"
            sess_num = "14" if is_cur else "13"
            note_json = json.dumps("[Auto QC: [LMS] Thiếu xếp hạng]", ensure_ascii=False).replace(
                '"', "&quot;"
            )
            return f"""<!doctype html><html><body>
{notice}
<form method="GET" class="cnx-week-nav">
  <input id="week-input" type="number" name="week" value="{week}">
  <input id="year-input" type="number" name="year" value="{year}">
  <button type="submit" class="btn-clean-brand">Xem tuần</button>
  {reset_link}
</form>
<table>
  <thead><tr>
    <th>#</th><th>Mã lớp / Khối</th><th>Buổi</th><th>Giảng viên &amp; Trợ giảng</th>
    <th>ĐD LMS</th><th>Deadline Zalo</th><th>NX Zalo</th><th>Deadline LMS</th>
    <th>NX LMS</th><th>Mô tả vấn đề (QC)</th><th>Ghi chú Giảng viên</th>
    <th>Tình trạng</th><th>Thao tác</th>
  </tr></thead>
  <tbody>
    <tr data-session-id="9012" data-class-code="vt-rob-arma15" data-main-instructor="Nguyễn Văn A"
        data-ast-instructor="Trần Văn B" data-session-num="{sess_num}" data-block="Robotics">
      <td>1</td>
      <td><a class="cnx-class-link" href="hocsinh.php?class_code=VT-ROB-ARMA15">VT-ROB-ARMA15</a>
          <div><span class="cs-badge blk-robotics">Robotics</span> <span class="cnx-sub-meta">4 HS</span></div></td>
      <td><div class="fw-bold">{date_cell}</div></td>
      <td><span class="role-pill role-lec">LEC</span> <span>Nguyễn Văn A</span>
          <span class="role-pill role-ta">TA</span> <span>Trần Văn B</span></td>
      <td>4/4</td>
      <td>20:00 10/12/2026</td>
      <td><input type="checkbox" class="zalo-checkbox" checked></td>
      <td>20:00 10/12/2026</td>
      <td><input type="checkbox" class="lms-checkbox"></td>
      <td class="cnx-note-cell note-cell is-editable" data-note-type="checker" data-current-note="{note_json}">[Auto QC: [LMS] Thiếu xếp hạng]</td>
      <td class="cnx-note-cell note-cell is-editable" data-note-type="teacher" data-current-note="&quot;&quot;"><span class="cnx-note-placeholder">+ GV giải trình</span></td>
      <td>Đã hoàn tất nhận xét Zalo, chưa nhận xét LMS</td>
      <td></td>
    </tr>
  </tbody>
</table>
<script>
  const selectedWeek = {week};
  const selectedYear = {year};
</script>
</body></html>"""

        async def _route_2026_12(route):
            req = route.request
            parts = urlsplit(req.url)
            if not req.url.startswith(BASE):
                await route.abort()
                return
            query = parse_qs(parts.query)
            if parts.path == "/check_nhanxet.php" and req.method == "GET":
                w = int(query.get("week", ["50"])[0])
                y = int(query.get("year", ["2026"])[0])
                await route.fulfill(
                    status=200,
                    content_type="text/html; charset=utf-8",
                    body=_render_2026_12(w, y),
                )
                return
            await route.fulfill(status=405, body="blocked")

        ctx = await self.browser.new_context()
        try:
            await ctx.route("**/*", _route_2026_12)
            page = await ctx.new_page()
            # Start on previous week W49 -> read_current_week_checked must click "Tuần này" and verify W50
            await page.goto(f"{BASE}/check_nhanxet.php?week=49&year=2026")
            self.assertEqual(await bcnb_safety.read_current_week_checked(page), (50, 2026))
            self.assertEqual(await bcnb_safety.resolve_schedule_columns(page), (1, 2, 2, 5))
            self.assertEqual(await bcnb_safety.resolve_instructor_column(page), 3)
            self.assertTrue(
                await bcnb_safety.verify_checkbox_persisted(
                    page,
                    class_code="VT-ROB-ARMA15",
                    column_kind="report",
                    week=50,
                    year=2026,
                    lesson="14",
                    class_date_iso="2026-12-07",
                    session_id="9012",
                )
            )
            ok, obs = await bcnb_safety.verify_checker_note_persisted(
                page,
                class_code="VT-ROB-ARMA15",
                week=50,
                year=2026,
                expected_note="[Auto QC: [LMS] Thiếu xếp hạng]",
                lesson="14",
                class_date_iso="2026-12-07",
                session_id="9012",
            )
            self.assertTrue(ok)
            self.assertEqual(obs, "[Auto QC: [LMS] Thiếu xếp hạng]")
        finally:
            await ctx.close()

    async def test_collector_supports_grouped_pagination_html_fallback_and_fail_closed(self):
        # 3-page grouped endpoint with student PII fields that must NEVER appear in output
        pages = {
            1: [
                {"id": 1, "class_code": "VT-A01", "status": "Running", "students": [{"student_name": "Secret Student 1"}]},
                {"id": 2, "class_code": "VT-B02", "status": "Finished", "students": [{"student_name": "Secret Student 2"}]},
            ],
            2: [
                {"id": 3, "class_code": "VT-C03", "status": None, "students": [{"student_name": "Secret Student 3"}]},
                {"id": 4, "class_code": "VT-D04", "status": "  ", "students": [{"student_name": "Secret Student 4"}]},
            ],
            3: [
                {"id": 5, "class_code": "VT-E05", "status": "Pending", "students": [{"student_name": "Secret Student 5"}]},
            ],
        }
        mode = {"kind": "ok"}

        async def _route_grouped(route):
            req = route.request
            parts = urlsplit(req.url)
            if not req.url.startswith(BASE):
                await route.abort()
                return
            query = parse_qs(parts.query)
            if parts.path == "/check_nhanxet.php":
                await route.fulfill(status=200, content_type="text/html", body=_render(44, 2026, variant="ok"))
                return
            if parts.path == "/hocsinh.php":
                if query.get("datatable") == ["students"]:
                    # Teaching 2026-12 retired datatable=students -> returns full HTML page
                    await route.fulfill(
                        status=200,
                        content_type="text/html; charset=utf-8",
                        body="<!doctype html><html><head><title>Quản Lý Học Sinh</title></head><body>HTML</body></html>",
                    )
                    return
                if query.get("get_classes_grouped") == ["1"]:
                    pg = int(query.get("page", ["1"])[0])
                    if mode["kind"] == "ok":
                        body = {
                            "success": True,
                            "classes": pages[pg],
                            "pagination": {"page": pg, "per_page": 50, "total_classes": 5, "total_pages": 3},
                        }
                    elif mode["kind"] == "short_total":
                        body = {
                            "success": True,
                            "classes": pages[1],
                            "pagination": {"page": pg, "per_page": 50, "total_classes": 6, "total_pages": 1},
                        }
                    elif mode["kind"] == "dup_page":
                        body = {
                            "success": True,
                            "classes": pages[1],
                            "pagination": {"page": pg, "per_page": 50, "total_classes": 4, "total_pages": 2},
                        }
                    else:
                        body = {"success": False, "classes": [], "pagination": {"page": 1, "per_page": 50, "total_classes": 0, "total_pages": 1}}
                    await route.fulfill(
                        status=200,
                        content_type="application/json",
                        body=json.dumps(body),
                    )
                    return
            await route.fulfill(status=405, body="blocked")

        ctx = await self.browser.new_context()
        try:
            await ctx.route("**/*", _route_grouped)
            page = await ctx.new_page()
            await page.goto(f"{BASE}/check_nhanxet.php")

            # 1. Direct get_classes_grouped=1 multi-page collection + 0 PII
            res_direct = await collect_bcnb_class_states(
                page,
                10,
                job_repo=FakeJobRepo(),
                status_url=f"{BASE}/hocsinh.php?get_classes_grouped=1&teacher=&teacher_role=all&class_status=all",
            )
            self.assertEqual(
                {(r["class_code"], r["class_status"]) for r in res_direct},
                {
                    ("VT-A01", "RUNNING"),
                    ("VT-B02", "FINISHED"),
                    ("VT-C03", "UNKNOWN"),
                    ("VT-D04", "UNKNOWN"),
                    ("VT-E05", "PENDING"),
                },
            )
            self.assertNotIn("secret student", json.dumps(res_direct).lower())

            # 2. Legacy datatable=students URL returning HTML seamlessly switches to grouped pagination
            res_fallback = await collect_bcnb_class_states(
                page,
                11,
                job_repo=FakeJobRepo(),
                status_url=f"{BASE}/hocsinh.php?datatable=students",
            )
            self.assertEqual(res_fallback, res_direct)

            # 3. Fail-closed checks: total_classes mismatch, duplicate page loop, success=false
            for bad_kind in ("short_total", "dup_page", "failed"):
                mode["kind"] = bad_kind
                with self.subTest(bad_kind=bad_kind):
                    with self.assertRaises(BcnbClassStatusError):
                        await collect_bcnb_class_states(
                            page,
                            12,
                            job_repo=FakeJobRepo(),
                            status_url=f"{BASE}/hocsinh.php?get_classes_grouped=1",
                        )
        finally:
            await ctx.close()


if __name__ == "__main__":
    unittest.main()
