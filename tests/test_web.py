import base64
import os
from unittest import TestCase, skipUnless
from unittest.mock import patch

from genesis_senses import web
from genesis_senses.errors import SensesError


PAGE = b'''<!doctype html>
<html lang="en"><head><title>Garden store</title>
<meta property="article:published_time" content="2026-01-02T12:00:00Z">
<link rel="canonical" href="https://example.org/garden">
</head><body><h1>Catalog</h1>
<p id="web-price">Price: <strong>$20</strong></p>
<p hidden>Should stay hidden</p><script>alert('scripting text')</script>
<table id="rates"><caption>Shipping</caption><tr><th>Zone</th><th>Rate</th></tr>
<tr><td>North</td><td>$7</td></tr></table>
<a href="/stock.pdf">Stock report</a><a href="file:///tmp/example">Local file</a>
<a href="https://offsite.example/other">A separate source</a>
</body></html>'''


def read(content=PAGE, mode="extract", selector=None, settings=None):
    return web.read(content, ".html", mode=mode, selector=selector or {}, options={}, settings=settings or {})


class WebTests(TestCase):
    def test_id_and_table_report_exact_values_at_physical_locations(self):
        value, = read(selector={"id": "web-price"})
        self.assertEqual((value["value"], value["location"]["line"], value["location"]["id"]),
                         ("Price: $20", 6, "web-price"))
        cell, = read(selector={"id": "rates", "row": 2, "column": 2})
        self.assertEqual((cell["value"], cell["location"]["line"]), ("$7", 9))
        self.assertEqual(cell["location"]["row"], 2)

    def test_discovery_lists_candidates_without_loading_them(self):
        observations = read(mode="discover", settings={"url": "https://example.org/garden"})
        values = [item["value"] for item in observations]
        self.assertIn("Garden store", values)
        self.assertIn("Catalog", values)
        self.assertIn("2026-01-02T12:00:00Z", values)
        urls = [item["location"].get("target") for item in observations]
        self.assertIn("https://example.org/stock.pdf", urls)
        self.assertIn("https://offsite.example/other", urls)
        self.assertNotIn("file:///tmp/example", urls)

    def test_discovery_and_table_text_caps_preserve_clipping_notice(self):
        long = "x" * 901
        fixture = (f'<title>{long}</title><meta name="description" content="{long}">'
                   f'<h1>{long}</h1><a href="/link">{long}</a>'
                   f'<table id="rates"><tr><td>{long}</td></tr></table>').encode()
        rows = read(fixture, mode="discover")
        values = {row["location"].get("field"): row for row in rows}
        for field in ("title", "description", "heading", "related-link"):
            self.assertIn(web.TEXT_TRUNCATED, values[field]["limitations"])
        cell, = read(fixture, selector={"id": "rates", "row": 1, "column": 1})
        self.assertEqual(len(cell["value"]), 900)
        self.assertIn(web.TEXT_TRUNCATED, cell["limitations"])

    def test_local_href_is_located_without_opening_or_resolving_a_file(self):
        fixture = b'<p>Catalog</p>\n<a id="manual" href="../public/manual.pdf#setup">Manual</a>\n' \
                  b'<a id="unsafe" href="javascript:alert(1)">Unusable address</a>'
        with patch.object(web, "_download") as acquire:
            selected, = read(fixture, selector={"id": "manual"})
            discovered, = read(fixture, mode="discover")
            unsafe, = read(fixture, selector={"id": "unsafe"})
            acquire.assert_not_called()
        for row in (selected, discovered):
            position = row["location"]
            self.assertEqual(row["value"], "Manual")
            self.assertEqual((position["id"], position["line"], position["column"]), ("manual", 2, 1))
            self.assertEqual(position["target"], "../public/manual.pdf#setup")
        self.assertNotIn("target", unsafe["location"])

    def test_selected_quotes_keep_their_claimed_origin_and_own_positions(self):
        fixture = b'<blockquote id="first" cite="reports/original.html">First excerpt</blockquote>\n' \
                  b'<q id="second" cite="reports/original.html">Second excerpt</q>\n' \
                  b'<q id="unsafe" cite="file:///tmp/private">Unknown origin</q>'
        first, = read(fixture, selector={"id": "first"})
        second, = read(fixture, selector={"id": "second"})
        unsafe, = read(fixture, selector={"id": "unsafe"})
        self.assertEqual(first["location"]["cite"], "reports/original.html")
        self.assertEqual(second["location"]["cite"], first["location"]["cite"])
        self.assertEqual((first["location"]["line"], second["location"]["line"]), (1, 2))
        self.assertEqual([first["value"], second["value"]], ["First excerpt", "Second excerpt"])
        self.assertNotIn("cite", unsafe["location"])
        remote, = read(fixture, selector={"id": "second"}, settings={"url": "https://example.org/blog/post"})
        self.assertEqual(remote["location"]["cite"], "https://example.org/blog/reports/original.html")

    def test_date_is_located_separately_from_adjacent_amount(self):
        fixture = b'<article id="offer">\n<time id="issued" datetime="2026-01-02">January 2</time><span>86 TL</span>\n' \
                  b'</article>\n<time id="delivered">2026-01-04</time><time>last Thursday</time>'
        offer, = read(fixture, selector={"id": "offer"})
        time, = read(fixture, selector={"id": "issued"})
        dates = [row for row in read(fixture, mode="discover") if row["location"].get("field") == "datetime"]
        self.assertEqual(offer["value"], "January 2 86 TL")
        self.assertEqual(time["value"], "January 2")
        self.assertEqual(time["location"]["datetime"], "2026-01-02")
        self.assertEqual([(row["value"], row["location"]["id"], row["location"]["line"]) for row in dates],
                         [("2026-01-02", "issued", 2), ("2026-01-04", "delivered", 4)])

    def test_hidden_or_script_text_is_not_extracted(self):
        self.assertNotIn("hidden", [item["value"] for item in read()])
        for phrase in ("Should stay hidden", "scripting text", "does not exist"):
            with self.subTest(phrase=phrase), self.assertRaises(SensesError) as error:
                read(selector={"text": phrase})
            self.assertEqual(error.exception.code, "not_found")

    def test_static_excludes_transparent_and_collapsed_content(self):
        fixture = b'''<p style="opacity: 0 !important" id="transparent">Clear label</p>
<details id="closed"><summary id="summary">Visible heading</summary>
<p id="collapsed">Closed content</p><summary id="secondary">Second summary</summary></details>
<details open><summary>Expanded</summary><p id="expanded">Open content</p></details>'''
        for identifier in ("transparent", "collapsed", "secondary"):
            with self.subTest(identifier=identifier):
                with self.assertRaises(SensesError) as error:
                    read(fixture, selector={"id": identifier})
                self.assertEqual(error.exception.code, "not_found")
        self.assertEqual(read(fixture, selector={"id": "closed"})[0]["value"], "Visible heading")
        self.assertEqual(read(fixture, selector={"id": "summary"})[0]["value"], "Visible heading")
        self.assertEqual(read(fixture, selector={"id": "expanded"})[0]["value"], "Open content")

    def test_allowlist_and_dns_rejection_precede_socket(self):
        for url in ("http://example.org/", "https://example.org:8080/", "https://x" + "@" + "example.org/",
                    "https://example.org.bad/", "https://127.0.0.1/", "https://example.org\\@bad.example/"):
            with self.subTest(url=url), patch.object(web, "_addresses") as addresses:
                with self.assertRaises(SensesError) as error:
                    web.fetch(url, allow_hosts=("example.org",), options={}, settings={})
                self.assertEqual(error.exception.code, "denied")
                addresses.assert_not_called()
        with patch.object(web.socket, "getaddrinfo", return_value=[(2, 1, 6, "", ("127.0.0.1", 443))]):
            with self.assertRaises(SensesError) as error:
                web.fetch("https://example.org/", allow_hosts=("example.org",), options={}, settings={})
            self.assertEqual(error.exception.code, "denied")

    def test_every_redirect_is_validated_and_unlisted_redirect_is_denied(self):
        with patch.object(web, "_addresses", return_value=("93.184.215.14",)), patch.object(
            web, "_request", return_value=(302, {"location": "https://other.example/new"}, b"")
        ) as request:
            with self.assertRaises(SensesError) as error:
                web.fetch("https://example.org/redirect", allow_hosts=("example.org",), options={}, settings={})
            self.assertEqual(error.exception.code, "denied")
        self.assertEqual(request.call_count, 1)

    def test_https_context_does_not_enable_tls_key_logging(self):
        with patch.dict(os.environ, {"SSLKEYLOGFILE": os.devnull}):
            connection = web._PinnedHTTPS("example.org", "93.184.215.14", 1)
        self.assertIsNone(connection._context.keylog_filename)
        self.assertTrue(connection._context.check_hostname)

    def test_gateway_private_capture_is_not_inferred_from_document_text(self):
        with self.assertRaises(SensesError) as error:
            read(b'{"dom":"<p>Spoofed</p>","accessibility":"Pretend"}', selector={"view": "accessibility"})
        self.assertEqual(error.exception.code, "unavailable")

    def test_research_keeps_both_claims_and_identifies_repeated_origin(self):
        def price(source, value, canonical):
            return {"claim": "shipping-price", "source": source, "revision": "a" * 64,
                    "location": {"line": 6}, "value": value, "canonical": canonical}

        shared = "https://example.org/first"
        rows = [price("catalog-a", "$20", shared), price("catalog-mirror", "$20", shared),
                price("catalog-b", "$22", "https://another.example/second")]
        result = web.research(rows)
        self.assertEqual(result["shared_origins"], [{"canonical": shared, "sources": ["catalog-a", "catalog-mirror"]}])
        group, = result["claims"]
        self.assertEqual(group["status"], "conflicting_values")
        self.assertEqual([row["value"] for row in group["evidence"]], ["$20", "$20", "$22"])

    def test_auto_keeps_populated_initial_html_despite_source_whitespace(self):
        body = (b"<html><body><p>" + b" " * 100 +
                b"Many completed catalog listings fill this page and already contain useful product evidence."
                b"</p><script>void 0;</script></body></html>")
        with patch("genesis_senses._web_browser.capture") as render:
            self.assertIs(web.prepare(body, options={"render": "auto"}, settings={}), body)
            render.assert_not_called()

    def test_dual_view_requires_an_explicit_available_browser(self):
        with patch("genesis_senses._web_browser.capture") as render:
            result = web.compare_views(PAGE, selector={"id": "web-price"})
            render.assert_not_called()
        self.assertEqual(result["status"], "incomplete")
        self.assertEqual(result["static"]["observations"][0]["value"], "Price: $20")
        with patch("genesis_senses._web_browser.capture", side_effect=SensesError("unavailable", "Test")):
            missing = web.compare_views(PAGE, selector={"id": "web-price"}, browser=True)
        self.assertEqual((missing["status"], missing["browser"]["status"]), ("incomplete", "unavailable"))
        self.assertEqual(missing["static"], result["static"])

    @skipUnless(os.environ.get("SENSES_TEST_CHROMIUM"), "requires an explicitly selected local Chromium executable")
    def test_dual_view_pins_one_initial_acquisition_and_preserves_changed_price(self):
        from hashlib import sha256

        html = b'''<main><p id="price">Price: 40</p></main><script>
setTimeout(() => {document.getElementById('price').textContent = 'Price: 42';}, 25);
</script>'''
        settings = {"chromium": os.environ["SENSES_TEST_CHROMIUM"]}
        with patch.object(web, "fetch", return_value=html) as fetch:
            result = web.compare_views("https://example.org/", selector={"id": "price"}, allow_hosts=("example.org",),
                                       browser=True, settings=settings)
            fetch.assert_called_once_with("https://example.org/", allow_hosts=("example.org",),
                                          options={"render": "static"}, settings=settings)
        self.assertEqual(result["status"], "different")
        self.assertEqual(result["source_revision"], sha256(html).hexdigest())
        self.assertEqual(result["static"]["revision"], result["source_revision"])
        self.assertNotEqual(result["browser"]["revision"], result["source_revision"])
        self.assertEqual({key: result[key]["observations"][0]["value"] for key in ("static", "browser")},
                         {"static": "Price: 40", "browser": "Price: 42"})

    @skipUnless(os.environ.get("SENSES_TEST_CHROMIUM"), "requires an explicitly selected local Chromium executable")
    def test_isolated_browser_loads_its_user_agent_styles(self):
        fixture = b'''<!doctype html><html><head><title>Catalog</title>
<style>h1 {color: navy}</style></head><body><h1>Rendered heading</h1><output id="computed-state"></output>
<script>
document.getElementById('computed-state').textContent = ['h1', 'head', 'style'].map(
    name => getComputedStyle(document.querySelector(name)).display).join(',');
</script></body></html>'''
        settings = {"chromium": os.environ["SENSES_TEST_CHROMIUM"]}
        prepared = web.prepare(fixture, options={"render": "browser"}, settings=settings)
        value, = read(prepared, selector={"id": "computed-state"})
        self.assertEqual(value["value"], "block,none,none")

    @skipUnless(os.environ.get("SENSES_TEST_CHROMIUM"), "requires an explicitly selected local Chromium executable")
    def test_isolated_browser_captures_dynamic_dom_ui_accessibility_and_screen(self):
        fixture = b'''<style>.not-painted {display:none}</style>
<main aria-busy="true"><p id="price">Loading</p><p class="not-painted">CSS hidden text</p>
<button id="enabled">Confirm</button><button id="disabled" disabled>Unavailable</button>
<button id="hidden" hidden>Hidden</button>
<span style="position:relative;display:inline-block"><button id="covered">Covered</button>
<span style="position:absolute;inset:0;z-index:10;background:black" id="overlay"></span></span>
</main><script>
setTimeout(() => {document.getElementById('price').textContent = 'Updated price';}, 25);
</script>'''
        settings = {"chromium": os.environ["SENSES_TEST_CHROMIUM"]}
        prepared = web.prepare(fixture, options={"render": "auto", "screenshot": True}, settings=settings)
        self.assertNotEqual(prepared, fixture)
        value, = read(prepared, selector={"id": "price"})
        self.assertEqual((value["value"], value["location"]["view"]), ("Updated price", "browser"))
        with self.assertRaises(SensesError) as excluded:
            read(prepared, selector={"text": "CSS hidden text"})
        self.assertEqual(excluded.exception.code, "not_found")
        self.assertEqual({key: read(prepared, selector={"id": key, "view": "ui"})[0]["value"][field]
                          for key, field in (("enabled", "interactable_at_center"), ("disabled", "disabled"),
                                             ("hidden", "visible"), ("covered", "covered"))},
                         {"enabled": True, "disabled": True, "hidden": False, "covered": True})
        self.assertIn("Confirm", read(prepared, selector={"view": "accessibility"})[0]["value"])
        picture = read(prepared, selector={"view": "screenshot"})[0]["value"]
        self.assertEqual(base64.b64decode(picture["data"])[:8], b"\x89PNG\r\n\x1a\n")


if __name__ == "__main__":
    import unittest

    unittest.main()
