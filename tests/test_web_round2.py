import asyncio
import os
from hashlib import sha256
from unittest import TestCase, skipUnless
from unittest.mock import AsyncMock, Mock, patch

from genesis_senses import web, _web_browser
from genesis_senses.errors import SensesError
from examples.field_proof import offer_fields_match


URL = "https://example.org/item"
INITIAL = b'''<p id="price">40 TL</p><p id="stock">In stock</p>
<time id="updated" datetime="2026-01-02">Today</time>
<select id="size"><option value="s" selected>Small</option><option value="l">Large</option></select>
<q id="claim" cite="first.html">The same text</q>'''
RENDERED = '''<p id="price">42 TL</p><p id="stock">In stock</p>
<time id="updated" datetime="2026-01-03">Today</time>
<select id="size"><option value="s">Small</option><option value="l" selected>Large</option></select>
<q id="claim" cite="second.html">The same text</q>'''
SELECTORS = {"price": {"id": "price"}, "stock": {"id": "stock"},
             "date": {"id": "updated", "field": "datetime"}, "option": {"id": "size", "field": "selection"},
             "origin": {"id": "claim", "field": "cite"}}


def observation(pair, side):
    row, = pair[side]["observations"]
    return row


def packet(dom=RENDERED):
    return {"dom": dom, "accessibility": "", "ui": [], "screenshot": None,
            "runtime": "test", "viewport": {"width": 960, "height": 540}}


class WebRoundTwoTests(TestCase):
    def test_page_reads_and_renders_once_for_multiple_critical_fields(self):
        with patch.object(web, "fetch", return_value=web._CaptureBytes(INITIAL, url=URL)) as fetch, \
             patch.object(_web_browser, "capture", return_value=packet()) as capture:
            result = web.compare_page(URL, selectors=SELECTORS, allow_hosts=("example.org",), browser=True)
        self.assertEqual(fetch.call_count, 1)
        self.assertEqual(capture.call_count, 1)
        self.assertEqual(result["status"], "complete")
        self.assertEqual(result["source_revision"], sha256(INITIAL).hexdigest())
        fields = result["fields"]
        self.assertEqual({name: fields[name]["status"] for name in SELECTORS},
                         {"price": "different", "stock": "same", "date": "different", "option": "different",
                          "origin": "different"})
        self.assertEqual({item["browser"]["revision"] for item in fields.values()},
                         {fields["price"]["browser"]["revision"]})
        self.assertEqual({item["static"]["revision"] for item in fields.values()}, {result["source_revision"]})
        self.assertEqual(observation(fields["date"], "browser")["value"], "2026-01-03")
        self.assertEqual(observation(fields["option"], "browser")["value"], [{"value": "l", "label": "Large"}])
        selected = observation(fields["origin"], "static")
        self.assertEqual(selected["value"], "https://example.org/first.html")
        self.assertEqual((selected["location"]["id"], selected["location"]["line"]), ("claim", 4))

    def test_missing_permission_or_renderer_reports_incomplete(self):
        selectors = {"price": SELECTORS["price"]}
        with patch.object(_web_browser, "capture") as capture:
            disabled = web.compare_page(INITIAL, selectors=selectors)
            denied = web.compare_page(URL, selectors=selectors, browser=True)
            capture.assert_not_called()
        self.assertEqual((disabled["status"], denied["status"]), ("incomplete", "incomplete"))
        self.assertEqual(disabled["fields"]["price"]["browser"]["status"], "disabled")
        self.assertEqual(observation(disabled["fields"]["price"], "static")["value"], "40 TL")
        self.assertIsNone(denied["source_revision"])
        self.assertEqual(denied["fields"]["price"]["static"]["observations"], [])
        with patch.object(_web_browser, "capture", side_effect=SensesError("unavailable", "Test")):
            unavailable = web.compare_page(INITIAL, selectors=selectors, browser=True)
        self.assertEqual(unavailable["fields"]["price"]["browser"]["status"], "unavailable")
        self.assertEqual(unavailable["fields"]["price"]["static"], disabled["fields"]["price"]["static"])

    def test_ambiguity_does_not_erase_independent_field_evidence(self):
        selectors = {name: SELECTORS[name] for name in ("price", "stock")}
        duplicated = INITIAL + b'<p id="price">99 TL</p>'
        with patch.object(_web_browser, "capture", return_value=packet()):
            result = web.compare_page(duplicated, selectors=selectors, browser=True)
        self.assertEqual(result["status"], "incomplete")
        self.assertEqual(result["fields"]["price"]["static"]["status"], "invalid_source")
        self.assertEqual(observation(result["fields"]["price"], "browser")["value"], "42 TL")
        self.assertEqual(result["fields"]["stock"]["status"], "same")

    def test_task_refuses_unshared_origin_before_reading(self):
        pages = {"first": {"source": URL, "selectors": SELECTORS},
                 "second": {"source": "https://elsewhere.example/item", "selectors": SELECTORS}}
        with patch.object(web, "fetch") as fetch, self.assertRaises(SensesError) as error:
            web.compare_pages(pages, browser=True, allow_hosts=("example.org", "elsewhere.example"))
        self.assertEqual(error.exception.code, "invalid_request")
        fetch.assert_not_called()

    def test_task_keeps_completed_captures_when_other_page_is_unavailable(self):
        pages = {name: {"source": INITIAL, "selectors": {"price": SELECTORS["price"]}} for name in ("one", "two")}
        with patch.object(_web_browser, "capture_many", return_value=[packet(), SensesError("unavailable", "Test")]) as worker:
            result = web.compare_pages(pages, browser=True)
        self.assertEqual(worker.call_count, 1)
        self.assertEqual(result["status"], "incomplete")
        self.assertEqual(result["pages"]["one"]["fields"]["price"]["status"], "different")
        self.assertEqual(result["pages"]["two"]["fields"]["price"]["browser"]["status"], "unavailable")

    def test_interrupted_worker_keeps_complete_wire_rows(self):
        wire = b'{"index":0,"capture":{"dom":"<p>Complete</p>"}}\n{"index":1,"capture":{"dom":"partial'
        first, second = _web_browser._worker_results(wire, 2)
        self.assertEqual(first, {"dom": "<p>Complete</p>"})
        self.assertEqual(second.code, "unavailable")

    def test_single_capture_rejects_torn_row_or_nonzero_worker(self):
        complete = b'{"index":0,"capture":{"dom":"<p>Complete</p>"}}'
        for returncode, wire in ((0, complete), (1, complete + b"\n")):
            with self.subTest(returncode=returncode), patch.object(_web_browser.subprocess, "Popen") as spawn:
                process = spawn.return_value
                process.returncode = returncode
                process.communicate.return_value = (wire, b"")
                with self.assertRaises(SensesError) as error:
                    _web_browser.capture("<p>Initial</p>", url=None, assets=False, screenshot=False, settings={})
                self.assertEqual(error.exception.code, "unavailable")

    def test_complete_describes_processing_without_confirming_evidence(self):
        selectors = {"price": {"id": "price"}, "missing": {"id": "no-value"}}
        with patch.object(_web_browser, "capture", return_value=packet("<p>No price</p>")):
            result = web.compare_page(INITIAL, selectors=selectors, browser=True)
            single = web.compare_views(INITIAL, selector=selectors["price"], browser=True)
        self.assertEqual(result["status"], "complete")
        self.assertEqual(result["fields"]["price"], single)
        self.assertEqual((single["status"], single["static"]["status"], single["browser"]["status"]),
                         ("different", "located", "not_found"))
        self.assertEqual(result["fields"]["missing"]["status"], "no_evidence")

    def test_offer_gate_requires_fresh_complete_fields_and_expected_unit(self):
        html = b'<p id="price">40 TL</p><p id="tax">20%</p>'
        selectors = {name: {"id": name} for name in ("price", "tax")}
        with patch.object(_web_browser, "capture", return_value=packet(html.decode())):
            page = web.compare_page(html, selectors=selectors, browser=True)
        record = {"source_revision": sha256(html).hexdigest(),
                  "browser_revision": page["fields"]["price"]["browser"]["revision"],
                  "expected": {"price": "40 TL", "tax": "20%"}}
        self.assertTrue(offer_fields_match(page, **record))
        for change in ({"source_revision": "old"}, {"browser_revision": "old"},
                       {"expected": {"price": "40 USD", "tax": "20%"}}):
            self.assertFalse(offer_fields_match(page, **(record | change)))
        for rendered in ('<p id="price">40 TL</p>', '<p id="price">41 TL</p><p id="tax">20%</p>'):
            with patch.object(_web_browser, "capture", return_value=packet(rendered)):
                found = web.compare_page(html, selectors=selectors, browser=True)
            self.assertEqual(found["status"], "complete")
            self.assertFalse(offer_fields_match(found, **(record | {
                "browser_revision": found["fields"]["price"]["browser"]["revision"]})))
        self.assertFalse(offer_fields_match(web.compare_page(html, selectors=selectors), **record))

    def test_offer_gate_rejects_attribute_evidence_instead_of_visible_price(self):
        cases = ((b'<time id="price" datetime="40 TL"></time>', {"id": "price"}),
                 (b'<time id="price" datetime="40 TL">100 TL</time>',
                  {"id": "price", "field": "datetime"}),
                 (b'<a id="price" href="40 TL"></a>', {"id": "price"}),
                 (b'<q id="price" cite="40 TL"></q>', {"id": "price"}))
        for html, selector in cases:
            with self.subTest(html=html, selector=selector):
                with patch.object(_web_browser, "capture", return_value=packet(html.decode())):
                    page = web.compare_page(html, selectors={"price": selector}, browser=True)
                pair = page["fields"]["price"]
                self.assertEqual(pair["status"], "same")
                self.assertEqual(observation(pair, "browser")["value"], "40 TL")
                self.assertFalse(offer_fields_match(page, source_revision=page["source_revision"],
                    browser_revision=pair["browser"]["revision"], expected={"price": "40 TL"}))

    def test_equal_bounded_prefix_has_explicit_truncation_limitation(self):
        prefix = "x" * web.TEXT_LIMIT
        for tail, clipped in (("", False), ("   ", False), (" A", True), ("A", True)):
            with self.subTest(tail=tail):
                html = f'<p id="price">{prefix}{tail}</p>'.encode()
                rendered = f'<p id="price">{prefix}{tail.replace("A", "B")}</p>'
                with patch.object(_web_browser, "capture", return_value=packet(rendered)):
                    page = web.compare_page(html, selectors={"price": {"id": "price"}}, browser=True)
                field = page["fields"]["price"]
                self.assertEqual(field["status"], "same")
                for view in ("static", "browser"):
                    row = observation(field, view)
                    self.assertEqual(row["value"], prefix)
                    self.assertEqual(web.TEXT_TRUNCATED in row["limitations"], clipped)
                self.assertEqual(offer_fields_match(page, source_revision=page["source_revision"],
                    browser_revision=field["browser"]["revision"], expected={"price": prefix}), not clipped)

    def test_option_fallback_text_reports_clipping(self):
        label = "x" * (web.TEXT_LIMIT + 1)
        html = f'<select id="size"><option selected>{label}</option></select>'.encode()
        with patch.object(_web_browser, "capture", return_value=packet(html.decode())):
            pair = web.compare_views(html, selector={"id": "size", "field": "selection"}, browser=True)
        for view in ("static", "browser"):
            row = observation(pair, view)
            self.assertEqual(len(row["value"][0]["label"]), web.TEXT_LIMIT)
            self.assertIn(web.TEXT_TRUNCATED, row["limitations"])

    def test_rendered_only_price_does_not_imply_static_evidence(self):
        with patch.object(_web_browser, "capture", return_value=packet()):
            result = web.compare_page(b"<p>Loading</p>", selectors={"price": SELECTORS["price"]}, browser=True)
        price = result["fields"]["price"]
        self.assertEqual((result["status"], price["status"]), ("complete", "different"))
        self.assertEqual((price["static"]["status"], price["static"]["observations"]), ("not_found", []))
        self.assertEqual(observation(price, "browser")["value"], "42 TL")

    def test_task_requests_two_slots_only_for_local_bytes_without_assets(self):
        selectors = {"price": SELECTORS["price"]}
        local = {name: {"source": INITIAL, "selectors": selectors} for name in ("a", "b")}
        remote = {name: {"source": URL, "selectors": selectors} for name in ("a", "b")}
        for pages, assets, expected in ((local, False, True), (local, True, False), (remote, False, False),
                                         ({"one": local["a"]}, False, False)):
            with self.subTest(assets=assets, expected=expected), \
                 patch.object(web, "fetch", return_value=web._CaptureBytes(INITIAL, url=URL)), \
                 patch.object(_web_browser, "capture_many", return_value=[packet()] * len(pages)) as worker:
                result = web.compare_pages(pages, browser=True, browser_assets=assets, allow_hosts=("example.org",))
            self.assertEqual(result["status"], "complete")
            self.assertIs(worker.call_args.kwargs.get("parallel", False), expected)

    def test_parallel_worker_caps_active_contexts_at_two(self):
        active = 0
        peak = 0

        async def capture(_, job, *, check_stability):
            nonlocal active, peak
            self.assertTrue(check_stability)
            active += 1
            peak = max(peak, active)
            await asyncio.sleep(0)
            active -= 1
            return {"dom": job["html"]}

        async def run_jobs():
            return [item async for item in _web_browser._capture_jobs(None, jobs, parallel=True)]

        jobs = [{"html": str(index), "url": None, "assets": False} for index in range(5)]
        with patch.object(_web_browser, "_capture_page", side_effect=capture):
            rows = asyncio.run(run_jobs())
        self.assertEqual(peak, 2)
        self.assertEqual({row["index"]: row["capture"]["dom"] for row in rows},
                         {index: str(index) for index in range(5)})

    def test_worker_rechecks_scope_before_opening_two_contexts(self):
        jobs = [{"html": "one", "url": URL, "assets": False}, {"html": "two", "url": None, "assets": True}]
        visited = []

        async def capture(_, job, *, check_stability):
            self.assertFalse(check_stability)
            visited.append("start " + job["html"])
            await asyncio.sleep(0)
            visited.append("end " + job["html"])
            return {"dom": job["html"]}

        async def run_jobs():
            return [item async for item in _web_browser._capture_jobs(None, jobs, parallel=True)]

        with patch.object(_web_browser, "_capture_page", side_effect=capture):
            rows = asyncio.run(run_jobs())
        self.assertEqual([row["index"] for row in rows], [0, 1])
        self.assertEqual(visited, ["start one", "end one", "start two", "end two"])

    def test_parallel_stability_retry_keeps_one_rendered_moment(self):
        before = ["<p>Old</p>", [{"id": "price", "disabled": True}]]
        after = ["<p>Final</p>", [{"id": "price", "disabled": False}]]
        page = Mock()
        page.evaluate = AsyncMock(side_effect=[before, after, after, after])
        page.locator.return_value.aria_snapshot = AsyncMock(side_effect=["Old", "Final"])
        page.screenshot = AsyncMock(side_effect=[b"old", b"final"])
        capture = asyncio.run(_web_browser._snapshot_page(page, screenshot=True, check_stability=True))
        self.assertEqual((capture["dom"], capture["ui"], capture["accessibility"], capture["screenshot"]),
                         (after[0], after[1], "Final", "ZmluYWw="))
        page.evaluate = AsyncMock(side_effect=[before, after, before, after])
        page.locator.return_value.aria_snapshot = AsyncMock(return_value="Changing")
        with self.assertRaises(SensesError) as error:
            asyncio.run(_web_browser._snapshot_page(page, screenshot=False, check_stability=True))
        self.assertEqual(error.exception.code, "stale")

    def test_async_route_preserves_the_offline_and_host_boundaries(self):
        async def routed(assets, request_url, resource_type):
            handler = _web_browser._router("https://example.org/item", "<p>Content</p>", assets)
            initial = Mock(request=Mock(url="https://example.org/item", resource_type="document", method="GET"),
                           fulfill=AsyncMock(), abort=AsyncMock())
            asset = Mock(request=Mock(url=request_url, resource_type=resource_type, method="GET"),
                         fulfill=AsyncMock(), abort=AsyncMock())
            await handler(initial)
            await handler(asset)
            initial.fulfill.assert_awaited_once()
            return asset

        with patch.object(web, "_download", return_value=("https://example.org/file", "text/css", b"")) as download:
            for assets, url in ((False, "https://example.org/file"), (True, "https://elsewhere.example/file")):
                asyncio.run(routed(assets, url, "stylesheet")).abort.assert_awaited_once()
            download.assert_not_called()
            requested = asyncio.run(routed(True, "https://example.org/file", "stylesheet"))
            requested.fulfill.assert_awaited_once()
            download.assert_called_once()

    def test_distinct_final_redirect_origins_do_not_share_a_browser(self):
        selectors = {"price": SELECTORS["price"]}
        pages = {"a": {"source": URL, "selectors": selectors},
                 "b": {"source": "https://example.org/elsewhere", "selectors": selectors}}
        fetched = [web._CaptureBytes(INITIAL, url=URL),
                   web._CaptureBytes(INITIAL, url="https://elsewhere.example/other")]
        with patch.object(web, "fetch", side_effect=fetched), patch.object(_web_browser, "capture_many") as worker:
            result = web.compare_pages(pages, browser=True, allow_hosts=("example.org", "elsewhere.example"))
        worker.assert_not_called()
        for page in result["pages"].values():
            self.assertEqual(page["status"], "incomplete")
            self.assertEqual(page["fields"]["price"]["browser"]["status"], "denied")
            self.assertEqual(observation(page["fields"]["price"], "static")["value"], "40 TL")

    @skipUnless(os.environ.get("SENSES_TEST_CHROMIUM"), "requires an explicitly selected local Chromium executable")
    def test_real_task_uses_fresh_contexts_and_preserves_ui_evidence_kinds(self):
        first = INITIAL + b'''<button id="submit" disabled>Order</button><output id="session">Initial</output>
<script>localStorage.setItem('marker','first'); document.cookie = 'probe=first';
document.getElementById('session').textContent = 'First';
document.getElementById('submit').disabled = false;
document.getElementById('size').value = 'l';</script>'''
        second = b'''<output id="session">Initial</output>
<script>document.getElementById('session').textContent = localStorage.getItem('marker') || document.cookie || 'Clean';</script>'''
        selectors = {"scope": {"id": "session"}}
        pages = {"first": {"source": first, "selectors": selectors | {"ui": {"id": "submit", "view": "ui"},
                                                                    "option": SELECTORS["option"]}},
                 "second": {"source": second, "selectors": selectors}}
        result = web.compare_pages(pages, browser=True, settings={"chromium": os.environ["SENSES_TEST_CHROMIUM"]})
        self.assertEqual(result["status"], "complete")
        one, two = result["pages"]["first"]["fields"], result["pages"]["second"]["fields"]
        self.assertEqual([observation(item["scope"], "browser")["value"] for item in (one, two)], ["First", "Clean"])
        self.assertEqual(observation(one["option"], "browser")["value"], [{"value": "l", "label": "Large"}])
        initial, computed = [observation(one["ui"], side) for side in ("static", "browser")]
        self.assertEqual((initial["kind"], computed["kind"]), ("extraction", "measurement"))
        self.assertEqual((initial["value"]["disabled"], computed["value"]["disabled"]), (True, False))
        self.assertEqual((initial["location"]["id"], computed["location"]["id"]), ("submit", "submit"))
        self.assertEqual(len(computed["location"]["bounds"]), 4)
        self.assertEqual(one["ui"]["status"], "observed")
