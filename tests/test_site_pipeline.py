#!/usr/bin/env python3
"""Offline checks for the public build and the actual SEO command-line entry point."""
from __future__ import annotations

import base64
import contextlib
import csv
import html
import io
import json
import os
from pathlib import Path
import re
import socket
import sys
import tempfile
import time
import unittest
from unittest import mock
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
import zipfile
from html.parser import HTMLParser
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
ORIGIN = "https://www.example.com"
INDEX_NOW = "https://api.indexnow.org/indexnow"
BAIDU = "https://push.example.org/urls"
TOOLS = {"reconcile": "reconcile", "merge-dedup": "merge", "csv-gbk-fix": "merge"}


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


class Page(HTMLParser):
    """Inspect markup instead of matching JSON-LD or canonical strings in comments."""

    def __init__(self, path):
        super().__init__()
        self.canonicals = []
        self.documents = []
        self.assets = []
        self.script = None
        self.reconcile_depth = 0
        self.reconcile_actions = []
        self.ids = set()
        self.source = path.read_text(encoding="utf-8")
        self.feed(self.source)
        self.close()

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        element_id = attrs.get("id")
        if element_id:
            self.ids.add(element_id)
        if tag == "div" and (self.reconcile_depth or element_id == "pane-reconcile"):
            self.reconcile_depth += 1
        if self.reconcile_depth:
            is_button = tag == "button" or attrs.get("type") in ("button", "submit")
            if is_button or tag == "a" or "download" in attrs:
                self.reconcile_actions.append((tag, element_id, attrs.get("href"), "download" in attrs))
        if tag == "link" and attrs.get("rel") == "canonical":
            self.canonicals.append(attrs.get("href"))
        if tag == "script" and attrs.get("type") == "application/ld+json":
            self.script = []
        if tag == "script" and attrs.get("src"):
            self.assets.append(attrs["src"])
        if tag == "link" and attrs.get("rel") == "stylesheet":
            self.assets.append(attrs["href"])

    def handle_data(self, data):
        if self.script is not None:
            self.script.append(data)

    def handle_endtag(self, tag):
        if tag == "div" and self.reconcile_depth:
            self.reconcile_depth -= 1
        if tag == "script" and self.script is not None:
            value = json.loads("".join(self.script))
            self.documents.extend(value if isinstance(value, list) else [value])
            self.script = None


def refuse_network(*args, **kwargs):
    raise AssertionError("network disabled during tests")


class IsolatedCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        stack = contextlib.ExitStack()
        cls.addClassCleanup(stack.close)
        enter = stack.enter_context
        cls.temp = Path(enter(tempfile.TemporaryDirectory(prefix="offline-site-")))
        cls.dist = cls.temp / "dist"
        cls.config = cls.temp / "site.config.json"
        cls.blocked = enter(mock.patch("socket.getaddrinfo", side_effect=refuse_network))
        cls.connect = enter(mock.patch.object(socket.socket, "connect", side_effect=refuse_network))
        cls.connect_ex = enter(mock.patch.object(socket.socket, "connect_ex", side_effect=refuse_network))
        cls.unexpected = enter(mock.patch("urllib.request.urlopen", side_effect=refuse_network))
        enter(mock.patch.dict(os.environ, {"BAIDU_PUSH_URL": BAIDU, "LLM_API_KEY": "",
                                          "DEPLOY_CHECK_ATTEMPTS": "3", "DEPLOY_CHECK_DELAY": "2"}))
        enter(mock.patch.object(sys, "dont_write_bytecode", True))
        enter(mock.patch.object(sys, "path", [str(ROOT / "scripts"), *sys.path]))
        import build_site
        import auto_seo_agent
        cls.builder = build_site
        cls.agent = auto_seo_agent
        enter(mock.patch.object(build_site, "DIST_DIR", cls.dist))
        for module in (build_site, auto_seo_agent):
            enter(mock.patch.object(module, "CONFIG_PATH", cls.config))
        cls.cfg = read_json(ROOT / "site.config.json")
        cls.cfg.update(site_url=ORIGIN, indexnow_key="a" * 32,
                       checkout_url_cn=ORIGIN + "/product", checkout_url_global="")
        cls.config.write_text(json.dumps(cls.cfg), encoding="utf-8")

    def tearDown(self):
        for guard in (self.blocked, self.connect, self.connect_ex, self.unexpected):
            attempted = guard.called
            guard.reset_mock()
            self.assertFalse(attempted, "unexpected network operation blocked")

    def invoke(self, flag):
        output = io.StringIO()
        with mock.patch.object(sys, "argv", ["auto_seo_agent.py", flag]), \
                contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
            result = self.agent.main()
        return result, output.getvalue()


# Match code signatures even if a paid artifact has been renamed. Never log values.
PRIVATE_CODE = re.compile(
    rb"\b(?:build(?:XlsxBlob|ZipStore)|btnExport(?:Rec|Merge)Xlsx)\b"
    rb"|application/vnd\.openxmlformats-officedocument\.spreadsheetml\.sheet\.main\+xml"
    rb"|xl/worksheets/sheet1\.xml.{0,60}(?:encode|worksheetXml)", re.I
)
SECRET = re.compile(
    rb"(?:sk-(?:proj-|svcacct-)?[A-Za-z0-9_-]{20,}|gh[pousr]_[a-zA-Z0-9]{30,}"
    rb"|github_pat_[A-Za-z0-9_]{40,}|AKIA[A-Z0-9]{16}|AIza[\w-]{35}"
    rb"|-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----"
    rb"|(?:open\.feishu\.cn/open-apis/bot/v2/hook/|qyapi\.weixin\.qq\.com/cgi-bin/webhook/send\?key=)[\w-]{16,}"
    rb"|(?:data\.zz\.baidu\.com|oapi\.dingtalk\.com)[^\s\"']*token=[\w-]{8,}"
    rb"|(?:api[_-]?key|app[_-]?secret|access[_-]?token|password|client[_-]?secret)"
    rb"[\"']?\s*[:=]\s*[\"']?(?!os\.environ\b|os\.getenv\b|process\.env\b|replace|example|dummy|your[_-]|placeholder)[\w.-]{12,}"
    rb"|authorization[\"']?\s*[:=]\s*[\"']?bearer\s+[\w.-]{16,})", re.I
)


def scan_bytes(name, data):
    issues = []
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        data = data.decode("utf-16").encode()
    if PRIVATE_CODE.search(data):
        issues.append(f"{name} (Pro export code)")
    if SECRET.search(data):
        issues.append(f"{name} (credential-like content)")
    return issues


def scan_tree(root):
    issues = []
    for folder, dirs, files in os.walk(root, followlinks=False):
        dirs[:] = [d for d in dirs if d not in (".git", "__pycache__")]
        for name in files:
            path = Path(folder) / name
            relative = path.relative_to(root)
            if path.is_symlink():
                issues.append(f"{relative} (unverified link)")
                continue
            if name in (".env", "表格离线合并与对账工具.html") or "Pro完整版" in name:
                issues.append(f"{relative} (private file)")
            data = path.read_bytes()
            issues.extend(scan_bytes(relative, data))
            if path.suffix.lower() == ".zip":
                with zipfile.ZipFile(io.BytesIO(data)) as archive:
                    for member in archive.infolist():
                        if member.is_dir():
                            continue
                        entry = f"{relative}!{member.filename}"
                        if member.flag_bits & 1 or member.filename.lower().endswith(".zip"):
                            issues.append(f"{entry} (unverified archive)")
                            continue
                        issues.extend(scan_bytes(entry, archive.read(member)))
    return issues


class SiteTests(IsolatedCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.scenarios = read_json(ROOT / "content/scenarios.json")["scenarios"]
        cls.articles = cls.builder.load_articles()
        cls.builder.build_all()

    def check_page(self, route, kinds):
        path = self.dist / route.strip("/") / "index.html"
        self.assertTrue(path.is_file(), f"missing {route}index.html")
        page = Page(path)
        self.assertEqual(page.canonicals, [ORIGIN + route])
        for doc in page.documents:
            self.assertIn(doc.get("@context"), ("https://schema.org", "https://schema.org/"))
            self.assertTrue(doc.get("@type") or doc.get("@graph"))
        nodes = [node for doc in page.documents for node in doc.get("@graph", [doc])]
        types = {node["@type"] for node in nodes}
        self.assertTrue(types.intersection(kinds), f"{route} JSON-LD types: {sorted(types)}")
        if route == "/" or route.startswith("/tools/"):
            self.assertFalse(any(urlsplit(url).netloc for url in page.assets), route)
            self.assertIsNone(re.search(r"__(?:MAX_[A-Z_]+|PRO_PRICE|CORE_ENGINE|DEFAULT_TAB|DEMO_DATASET)__", page.source),
                              f"{route} has unexpanded template variables")
            self.assertIn("<script>", page.source, f"{route} missing embedded tool")
        return page

    def test_workflow_schedule_and_gates(self):
        workflow = (ROOT / ".github/workflows/daily-seo-publish.yml").read_text(encoding="utf-8-sig")
        active = "\n".join(line for line in workflow.splitlines() if not line.lstrip().startswith("#"))
        schedules = re.findall(r"""(?m)^\s*-\s*cron:\s*['"]([^'"]+)['"]""", active)
        self.assertEqual(schedules, ["0 2 * * 2,5"])
        self.assertRegex(active, r"(?m)^\s*LLM_MODEL:\s*\$\{\{\s*secrets\.LLM_MODEL\s*\|\|\s*'deepseek-flash'\s*}}")
        self.assertNotRegex(active, r"\bsleep\s+30s?\b")
        # Only count actual commands in run steps, never names, echo statements or comments.
        commands = []
        for step in re.finditer(r"(?m)^([ ]+)run:[ \t]*([^\n]+)\n?((?:^\1[ ]+[^\n]*\n?)*)", active):
            command, body = step.group(2, 3)
            block = body if command.strip() in ("|", "|-", ">") else command
            commands.extend(line.strip() for line in block.splitlines())
        normalized = [re.sub(r"^python3 ", "python ", command) for command in commands]
        generate = normalized.index("python scripts/auto_seo_agent.py")
        self.assertIn("node tests/test_core_engine.mjs", normalized[:generate])
        self.assertIn("python tests/test_site_pipeline.py", normalized[:generate])
        self.assertIn("python tests/test_site_pipeline.py", normalized[generate + 1:normalized.index("git push")])

    def test_free_reconciliation_controls(self):
        for route in ["", *(f"tools/{slug}" for slug in TOOLS)]:
            page = Page(self.dist / route / "index.html")
            self.assertIn("pane-reconcile", page.ids, route)
            self.assertIn("btnExportMergeCsv", page.ids, route)
            self.assertFalse(any(re.search(r"export.*rec.*(?:csv|xlsx)", key, re.I) for key in page.ids))
            self.assertIn(("button", "btnRunRec", None, False), page.reconcile_actions)
            for tag, key, href, download in page.reconcile_actions:
                self.assertFalse(download, route)
                if tag == "a":
                    self.assertEqual(href, "#pro-upgrade", route)
                else:
                    self.assertEqual(key, "btnRunRec", f"unexpected reconciliation control in /{route}")
            for key, limit in (("MERGE_MAX_FILES", 2), ("MERGE_MAX_ROWS", 50), ("RECONCILE_PREVIEW_ROWS", 10)):
                self.assertTrue(re.search(rf"\bconst\s+{key}\s*=\s*{limit}\s*;", page.source),
                                f"unexpected {key} at /{route}")

    def test_html_and_json_text_roundtrip(self):
        label = '订单 A&B <对账> "含税" 及 </说明>'
        metadata = {"@context": "https://schema.org", "@type": "Article", "headline": label}
        rendered = self.builder.render_shell(
            self.cfg, title=label, description=label, canonical_path="/sample/",
            body_html="", json_ld=[metadata],
        )
        self.assertIn("<title>" + html.escape(label) + "</title>", rendered)
        self.assertIn('name="description" content="' + html.escape(label) + '"', rendered)
        page_file = self.temp / "sample.html"
        page_file.write_text(rendered, encoding="utf-8")
        self.assertEqual(Page(page_file).documents, [metadata])
        inline = self.builder.safe_json_for_script({"label": label})
        self.assertEqual(json.loads(inline)["label"], label)
        self.assertNotIn("</", inline)

    def test_home_and_guides(self):
        self.check_page("/", {"SoftwareApplication", "WebApplication"})
        for name in ("guides/index.html", "_headers", "robots.txt"):
            self.assertTrue((self.dist / name).is_file(), name)
        self.assertTrue(self.articles)
        for article in self.articles:
            route = "/guides/" + article["slug"] + "/"
            page = self.check_page(route, {"Article", "TechArticle", "BlogPosting"})
            if article.get("faq"):
                self.assertIn("FAQPage", [d.get("@type") for d in page.documents])

    def test_404(self):
        path = self.dist / "404.html"
        if not path.is_file() or not path.stat().st_size:
            self.fail("missing dist/404.html")

    def test_scenarios(self):
        self.assertCountEqual([s["slug"] for s in self.scenarios], TOOLS.keys())
        for item in self.scenarios:
            slug = item["slug"]
            self.assertEqual(item["default_tab"], TOOLS[slug])
            for field in ("title", "h1", "lead", "description"):
                self.assertTrue(item[field].strip())
            self.assertIn(len(item["guide_sections"]), (2, 3))
            self.assertEqual(len(item["faq"]), 2)
            for faq in item["faq"]:
                self.assertTrue(faq["q"] and faq["a"])
            for section in item["guide_sections"]:
                self.assertTrue(section["heading"] and all(section["paragraphs"]))
            demo = item["demo_dataset"]
            tables = [demo["recA"], demo["recB"]] if slug == "reconcile" else demo["mergeFiles"]
            self.assertEqual(len(tables), 1 if slug == "csv-gbk-fix" else 2)
            for table in tables:
                self.assertTrue(table["name"] and table["rows"])
                for row in table["rows"]:
                    self.assertCountEqual(row.keys(), table["headers"])
            if slug == "csv-gbk-fix":
                raw = base64.b64decode(demo["csv_base64"], validate=True)
                with self.assertRaises(UnicodeDecodeError):
                    raw.decode("utf-8")
                rows = list(csv.DictReader(io.StringIO(raw.decode("gbk"))))
                self.assertEqual(rows, tables[0]["rows"])
                self.assertTrue(all(re.fullmatch(r"\d{18}", r["订单号"]) for r in rows))
                self.assertTrue(rows[0]["订单号"].startswith("00"))

    def test_order_samples(self):
        data = {s["slug"]: s["demo_dataset"] for s in self.scenarios}
        pair = data["reconcile"]
        orders = {r[pair["keyA"]]: r[pair["valA"]] for r in pair["recA"]["rows"]}
        receipts = {r[pair["keyB"]]: r[pair["valB"]] for r in pair["recB"]["rows"]}
        self.assertEqual(orders.keys() - receipts.keys(), {"SG-103"})
        self.assertEqual(receipts.keys() - orders.keys(), {"SG-104"})
        self.assertEqual(orders["SG-101"], receipts["SG-101"])
        self.assertNotEqual(orders["SG-102"], receipts["SG-102"])
        self.assertEqual((orders["SG-105"], receipts["SG-105"]), ("待核", "0"))
        self.assertEqual((orders["SG-106"], receipts["SG-106"]), ("(1,200.00)", "-1200.00"))
        first, second = data["merge-dedup"]["mergeFiles"]
        self.assertCountEqual(first["headers"], second["headers"])
        self.assertNotEqual(first["headers"], second["headers"])
        self.assertTrue(any(not any(r.values()) for r in first["rows"]))
        key = data["merge-dedup"]["dedupCol"]
        left = {r[key].strip() for r in first["rows"]}
        right = {r[key].strip() for r in second["rows"]}
        self.assertEqual(left & right, {"MD-202"})
        self.assertTrue(any(r[key] != r[key].strip() for r in first["rows"]))

    def test_tool_pages(self):
        missing = [s for s in TOOLS if not (self.dist / "tools" / s / "index.html").is_file()]
        if missing:
            self.fail("missing tools: " + ", ".join(missing))
        for item in self.scenarios:
            page = self.check_page("/tools/" + item["slug"] + "/",
                                   {"SoftwareApplication", "WebApplication", "WebPage", "HowTo"})
            self.assertTrue(html.escape(item["h1"]) in page.source, item["slug"] + " missing h1")

    def test_sitemap(self):
        tree = ET.parse(self.dist / "sitemap.xml")
        ns = "{http://www.sitemaps.org/schemas/sitemap/0.9}"
        self.assertEqual(tree.getroot().tag, ns + "urlset")
        expected = [ORIGIN + "/", ORIGIN + "/guides/"]
        expected.extend(f"{ORIGIN}/guides/{a['slug']}/" for a in self.articles)
        expected.extend(f"{ORIGIN}/tools/{slug}/" for slug in TOOLS)
        links = [u.findtext(ns + "loc") for u in tree.findall(ns + "url")]
        self.assertEqual(len(links), len(set(links)), "duplicate sitemap URL")
        missing = sorted(set(expected) - set(links))
        extra = sorted(set(links) - set(expected))
        if missing or extra:
            self.fail(f"sitemap missing={missing}, extra={extra}")

    def test_public_files(self):
        issues = scan_tree(ROOT) + scan_tree(self.dist)
        self.assertFalse(issues, ", ".join(issues))

    def test_scan_signatures(self):
        self.assertIsNone(SECRET.search(b'api_key = os.environ.get("LLM_API_KEY", "")'))
        self.assertIsNotNone(SECRET.search(b'api_key = "' + b'x' * 24 + b'"'))
        private = b"function build" + b"XlsxBlob() {}"
        self.assertIsNotNone(PRIVATE_CODE.search(private))
        with tempfile.TemporaryDirectory(dir=self.temp) as folder:
            with zipfile.ZipFile(Path(folder) / "bundle.zip", "w", zipfile.ZIP_DEFLATED) as archive:
                archive.writestr("renamed.html", private)
            self.assertTrue(any("renamed.html" in issue for issue in scan_tree(folder)))

    def test_dry_run(self):
        queue = self.temp / "topics_queue.json"
        topic = dict(slug="offline", keyword="对账", audience="门店", angle="漏单", status="pending")
        queue.write_text(json.dumps({"topics": [topic]}), encoding="utf-8")
        with mock.patch.object(self.agent, "QUEUE_PATH", queue):
            result, output = self.invoke("--dry-run")
        self.assertEqual(result, 0)
        self.assertIn("[DRY-RUN OK]", output)
        self.assertEqual(read_json(queue)["topics"], [topic])


class PushTests(IsolatedCase):
    def setUp(self):
        latest = self.builder.load_articles()[0]
        self.target = ORIGIN + "/guides/" + latest["slug"] + "/"
        self.title = latest["title"]
        self.requests = []
        self.config.write_text(json.dumps(self.cfg), encoding="utf-8")

    def simulate(self, status=200, *, canonical=None, title=None, offline=False,
                 transient=(), failed_post=None):
        attempts = iter(transient)
        link = canonical if canonical is not None else self.target
        heading = title if title is not None else self.title
        page = (f'<html><head><title>{html.escape(heading)} — OfflineSheet</title>'
                f'<link rel="canonical" href="{link}" /></head>'
                f'<body><h1>{html.escape(heading)}</h1></body></html>')

        def respond(request, data=None, **kwargs):
            if isinstance(request, str):
                request = urllib.request.Request(request, data=data)
            method, url = request.get_method(), request.full_url
            self.requests.append((method, url, request.data))
            if method == "GET":
                if offline:
                    raise urllib.error.URLError("offline")
                code = next(attempts, status)
                if isinstance(code, Exception):
                    raise code
                if code >= 400:
                    raise urllib.error.HTTPError(url, code, "not ready", {}, io.BytesIO())
                body = page.encode()
            else:
                if url == failed_post:
                    raise urllib.error.URLError("mock push unavailable")
                body, code = b'{"success": 3}', 200
            response = io.BytesIO(body)
            response.status = response.code = code
            response.getcode = lambda: code
            response.geturl = lambda: url
            return response

        with mock.patch.object(urllib.request, "urlopen", side_effect=respond), \
                mock.patch.object(time, "sleep", return_value=None) as sleep:
            result = self.invoke("--push-latest")
            self.delays = sleep.call_args_list
            return result

    def test_placeholder(self):
        self.config.write_text(json.dumps(dict(self.cfg, site_url="https://your-site.pages.dev")),
                               encoding="utf-8")
        result, output = self.simulate()
        self.assertEqual(result, 0)
        self.assertFalse(self.requests, "placeholder domain triggered a request")
        self.assertIn("[PUSH SKIP]", output)

    def check_skip(self, **options):
        self.simulate(**options)
        if any(method != "GET" for method, _, _ in self.requests):
            self.fail("push attempted before deployment was verified")
        self.assertTrue(self.requests, "deployment check did not run")
        self.assertTrue(all(url == self.target for _, url, _ in self.requests),
                        "wrong deployment check URL")

    def test_http_404(self):
        self.check_skip(status=404)

    def test_non_200_with_valid_body(self):
        self.check_skip(status=202)

    def test_wrong_canonical(self):
        self.check_skip(canonical=ORIGIN + "/")

    def test_wrong_title(self):
        self.check_skip(title="Unrelated home page")

    def test_unreachable(self):
        self.check_skip(offline=True)

    def test_retry_then_publish_once(self):
        result, _ = self.simulate(transient=(TimeoutError("mock timeout"), 503))
        self.assertEqual(result, 0)
        self.assertEqual(self.delays, [mock.call(2), mock.call(2)])
        self.assertEqual([(method, url) for method, url, _ in self.requests[:3]],
                         [("GET", self.target)] * 3)
        self.assertCountEqual([(method, url) for method, url, _ in self.requests[3:]],
                              [("POST", INDEX_NOW), ("POST", BAIDU)])

    def test_retry_budget(self):
        self.check_skip(status=503)
        self.assertEqual(len(self.requests), 3)
        self.assertEqual(self.delays, [mock.call(2), mock.call(2)])

    def test_push_failure_is_reported_and_other_channel_runs(self):
        _, output = self.simulate(failed_post=INDEX_NOW)
        self.assertIn("[IndexNow WARN]", output)
        self.assertIn("[Baidu Push]", output)
        self.assertEqual([url for method, url, _ in self.requests if method == "POST"],
                         [INDEX_NOW, BAIDU])

    def test_verified_page(self):
        result, _ = self.simulate()
        self.assertEqual(result, 0)
        if not self.requests or self.requests[0][:2] != ("GET", self.target):
            self.fail("expected GET of latest article before push")
        posts = [(url, data) for method, url, data in self.requests if method == "POST"]
        self.assertCountEqual([url for url, _ in posts], [INDEX_NOW, BAIDU])
        payloads = dict(posts)
        self.assertIn(self.target, json.loads(payloads[INDEX_NOW])["urlList"])
        self.assertIn(self.target, payloads[BAIDU].decode().splitlines())


if __name__ == "__main__":
    suite = unittest.defaultTestLoader.loadTestsFromModule(sys.modules[__name__])
    result = unittest.TestResult()
    test_names = [case.id() for group in suite for case in group]
    suite.run(result)
    if not result.errors and not result.skipped:
        failed = {case.id() for case, _ in result.failures}
        print("[PASS]", ", ".join(name.split(".")[-1] for name in test_names if name not in failed))
    for case, message in result.failures + result.errors:
        print(f"[FAIL] {case.id().split('.')[-1]}: {message.strip().splitlines()[-1]}")
    print(f"Ran {result.testsRun} tests: failures={len(result.failures)}, "
          f"errors={len(result.errors)}, skipped={len(result.skipped)}")
    raise SystemExit(0 if result.wasSuccessful() else 1)
