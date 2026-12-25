import json
import re
import tempfile
import threading
import unittest
import urllib.request
from pathlib import Path

from bs4 import BeautifulSoup
from playwright.sync_api import sync_playwright

from webtoons_home import scrape_home
from webtoons_home.locker import LockerConfig, LockerService
from webtoons_home.media import MediaError
from webtoons_home.server import AppState, HomeService, RedeemLog, create_server, load_fixture

FIXTURES = Path(__file__).resolve().parent / "fixtures"
PACKAGE_DIR = Path(__file__).resolve().parent.parent
STATIC_DIR = PACKAGE_DIR / "static"

TINY_SVG = (
    '<svg xmlns="http://www.w3.org/2000/svg" width="232" height="301" '
    'viewBox="0 0 232 301"><rect width="232" height="301" fill="#00d564"/></svg>'
)


class StubMedia:
    """Serve a tiny SVG for allowlisted artwork without touching the network."""

    def get(self, url):
        if "webtoon-phinf.pstatic.net" in url or "webtoons-static.pstatic.net" in url or "ssl.pstatic.net" in url:
            return TINY_SVG.encode("utf-8"), "image/svg+xml"
        raise MediaError("not stubbed")


class StaticShellTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.index_html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
        cls.css = (STATIC_DIR / "styles.css").read_text(encoding="utf-8")
        cls.js = (STATIC_DIR / "app.js").read_text(encoding="utf-8")
        cls.soup = BeautifulSoup(cls.index_html, "lxml")

    def test_locker_slot_holds_redeem_box_immediately_after_header(self):
        header = self.soup.select_one("header#site-header.site-header")
        self.assertIsNotNone(header)
        slot = header.find_next_sibling()
        self.assertEqual(slot.name, "div")
        self.assertEqual(slot.get("id"), "content-locker-slot")
        self.assertEqual(slot.get("data-slot"), "content-locker")
        self.assertIsNone(slot.get("aria-hidden"))
        self.assertIn("content-locker-slot", slot.get("class") or [])

        form = slot.select_one("form#redeem-form.redeem-box")
        self.assertIsNotNone(form)
        copy = form.select_one(".redeem-copy")
        self.assertIsNotNone(copy)
        copy_text = copy.get_text(" ", strip=True)
        self.assertIn("1,000 coins", copy_text)
        self.assertIn("WEBTOON Premium", copy_text)
        username = form.select_one('input#redeem-username.redeem-input[name="username"]')
        self.assertIsNotNone(username)
        self.assertEqual(username.get("type"), "text")
        self.assertEqual(username.get("placeholder"), "Enter your username")
        button = form.select_one("button.redeem-button")
        self.assertIsNotNone(button)
        self.assertEqual(button.get("type"), "submit")
        self.assertEqual(button.get_text(strip=True), "REDEEM")
        status = form.select_one(".redeem-status")
        self.assertIsNotNone(status)
        self.assertEqual(status.get("role"), "status")

        wrap = self.soup.select_one("#wrap")
        self.assertIsNotNone(wrap)
        ordered = [child for child in wrap.find_all(recursive=False)]
        ids = [(child.name, child.get("id")) for child in ordered]
        self.assertEqual(
            ids,
            [
                ("header", "site-header"),
                ("div", "content-locker-slot"),
                ("main", "sections-root"),
                ("footer", "footer-root"),
            ],
        )
        main = self.soup.select_one("main#sections-root")
        self.assertIsNotNone(main.select_one(".skeleton"))
        self.assertEqual(main.get_text(strip=True), "")
        self.assertIn("aria-live", main.attrs)

    def test_shell_uses_only_local_assets_and_no_inline_script_code(self):
        self.assertIsNotNone(self.soup.select_one('link[rel="stylesheet"][href="/static/styles.css"]'))
        self.assertIsNotNone(self.soup.select_one('script[defer][src="/static/app.js"]'))
        self.assertIsNotNone(self.soup.select_one('script[defer][src="/static/locker.js"]'))
        scripts = self.soup.find_all("script")
        self.assertEqual({script.get("src") for script in scripts}, {"/static/app.js", "/static/locker.js"})
        for script in scripts:
            self.assertEqual(script.get_text(strip=True), "")

    def test_redeem_box_css_rules_and_narrow_layout(self):
        self.assertIn("#content-locker-slot {", self.css)
        self.assertIn("padding: 18px 24px 0;", self.css)
        self.assertIn(".redeem-box {", self.css)
        self.assertIn(".redeem-button {", self.css)
        self.assertIn("background: var(--wt-green);", self.css)
        self.assertIn(".redeem-input", self.css)
        self.assertIn(".redeem-status.is-error", self.css)
        self.assertIn(".redeem-status.is-success", self.css)
        self.assertIn("--wt-green: #00D564", self.css)
        mobile = self.css.split("@media (max-width: 720px)", 1)[1]
        self.assertIn("padding: 12px 14px 0;", mobile)
        self.assertIn("grid-template-columns: 1fr;", mobile)

    def test_app_js_fetches_local_api_without_html_injection_primitives(self):
        self.assertIn("/api/home", self.js)
        locker_js = (STATIC_DIR / "locker.js").read_text(encoding="utf-8")
        self.assertIn("/api/offers?session=", locker_js)
        for source in (self.js, locker_js):
            for primitive in (
                "innerHTML",
                "outerHTML",
                "insertAdjacentHTML",
                "document.write",
                "eval(",
                "new Function",
                "javascript:",
                "srcdoc",
            ):
                with self.subTest(primitive=primitive):
                    self.assertNotIn(primitive, source)


class BrowserTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cache_dir = Path(cls.tmp.name) / "cache"
        cls.home = HomeService(
            cache_dir,
            ttl=120,
            loader=lambda: load_fixture(FIXTURES / "home.html"),
        )
        cls.redeem_path = Path(cls.tmp.name) / "redeem_submissions.jsonl"
        redeem_log = RedeemLog(cls.redeem_path)
        cls.locker = LockerService(
            journal_path=Path(cls.tmp.name) / "locker_events.jsonl",
            config=LockerConfig(recheck_ms=250),
            validate_username=RedeemLog.normalize,
            record_username=redeem_log.record,
        )
        state = AppState(
            home_service=cls.home,
            media_service=StubMedia(),
            static_dir=STATIC_DIR,
            redeem_log=redeem_log,
            tor_active=lambda: False,
            locker=cls.locker,
        )
        cls.server = create_server("127.0.0.1", 0, state)
        cls.port = cls.server.server_address[1]
        cls.base = f"http://127.0.0.1:{cls.port}"
        cls.thread = threading.Thread(
            target=cls.server.serve_forever,
            kwargs={"poll_interval": 0.02},
            daemon=True,
        )
        cls.thread.start()
        with urllib.request.urlopen(cls.base + "/api/home", timeout=10) as response:
            cls.payload = json.loads(response.read())
        html = (FIXTURES / "home.html").read_text(encoding="utf-8")
        css = (FIXTURES / "home.css").read_text(encoding="utf-8")
        cls.no_state_payload = scrape_home.parse_homepage(
            html.replace("window.__homeState__", "window.__noState__"),
            css_texts=[css],
        )
        cls.pw = sync_playwright().start()
        cls.browser = cls.pw.chromium.launch(headless=True)

    @classmethod
    def tearDownClass(cls):
        try:
            cls.browser.close()
        finally:
            cls.pw.stop()
            cls.server.shutdown()
            cls.server.server_close()
            cls.thread.join(timeout=5)
            cls.tmp.cleanup()

    def new_page(self, *, screenshot_path=None):
        context = self.browser.new_context(viewport={"width": 1440, "height": 1000})
        page = context.new_page()
        errors = []
        console_errors = []

        def on_page_error(exc):
            errors.append(str(exc))

        def on_console(message):
            if message.type == "error":
                console_errors.append(message.text)

        page.on("pageerror", on_page_error)
        page.on("console", on_console)
        page.route(
            re.compile(r"/media\?"),
            lambda route: route.fulfill(status=200, content_type="image/svg+xml", body=TINY_SVG),
        )

        def opener():
            page.goto(self.base + "/", wait_until="domcontentloaded")
            return page

        return context, page, errors, console_errors, opener

    def open_home(self, *, viewport=None, media="svg", api_payload=None, api_status=200, screenshot_path=None):
        context, page, errors, console_errors, opener = self.new_page()
        if viewport is not None:
            page.set_viewport_size(viewport)
        if media == "abort":
            page.unroute(re.compile(r"/media\?"))
            page.route(re.compile(r"/media\?"), lambda route: route.abort())
        if api_payload is not None or api_status != 200:
            body = json.dumps(api_payload) if api_payload is not None else '{"error": "down", "stale": true}'
            page.route(
                re.compile(r"/api/home$"),
                lambda route: route.fulfill(
                    status=api_status,
                    content_type="application/json",
                    body=body,
                ),
            )
        opener()
        page.wait_for_load_state("domcontentloaded")
        if screenshot_path is not None:
            page.wait_for_function("document.querySelectorAll('.card-link').length === 292")
            page.wait_for_timeout(250)
            page.screenshot(path=str(screenshot_path), full_page=False)
        return context, page, errors, console_errors

    def test_homepage_renders_all_sections_cards_header_and_footer(self):
        context, page, errors, console_errors = self.open_home()
        try:
            page.wait_for_function("document.querySelectorAll('.card-link').length === 292")
            self.assertEqual(page.locator("section.section").count(), 6)
            self.assertEqual(page.locator(".card-link").count(), 292)
            self.assertEqual(page.locator(".tab-panel:not([hidden])").count(), 3)

            self.assertEqual(page.locator(".gnb-left a").count(), 4)
            self.assertEqual(page.locator(".gnb-right a").count(), 3)
            self.assertEqual(page.locator("header .logo-link").get_attribute("href"), "https://www.webtoons.com/en/")
            self.assertEqual(page.locator("header .login-link").get_attribute("href"), "https://www.webtoons.com/en/login")
            self.assertTrue(page.locator("header .login-link").inner_text().strip())
            self.assertEqual(page.locator("header .gnb-left a").first.get_attribute("href"), "https://www.webtoons.com/en/originals")

            self.assertEqual(page.locator("footer .foot-app a").count(), 2)
            self.assertEqual(page.locator("footer .foot-social a").count(), 4)
            self.assertGreaterEqual(page.locator("footer .foot-links a").count(), 10)
            self.assertIn("NAVER WEBTOON", page.locator("footer .foot-copyright").inner_text())
            self.assertEqual(page.locator("footer .go-top").get_attribute("href"), "https://www.webtoons.com/en/")
            self.assertGreater(page.locator("footer .foot-logo").count(), 0)

            slot = page.locator("#content-locker-slot")
            self.assertIsNone(slot.get_attribute("aria-hidden"))
            self.assertIn("1,000 coins", slot.locator(".redeem-copy").inner_text())
            self.assertIn("WEBTOON Premium", slot.locator(".redeem-copy").inner_text())
            username = slot.locator('input[name="username"]')
            self.assertEqual(username.count(), 1)
            self.assertEqual(username.get_attribute("placeholder"), "Enter your username")
            button = slot.locator("button.redeem-button")
            self.assertEqual(button.inner_text().strip(), "REDEEM")
            self.assertTrue(button.is_visible())
            self.assertEqual(button.evaluate("el => getComputedStyle(el).backgroundColor"), "rgb(0, 213, 100)")

            page.evaluate("window.scrollTo(0, 0)")
            slot_box = slot.bounding_box()
            header_box = page.locator("#site-header").bounding_box()
            box_box = page.locator("#redeem-form").bounding_box()
            trending_box = page.locator('section[data-section-id="top_ranking"]').bounding_box()
            self.assertAlmostEqual(slot_box["y"], header_box["y"] + header_box["height"], delta=1.0)
            self.assertAlmostEqual(box_box["y"], slot_box["y"] + 18, delta=1.5)
            self.assertGreaterEqual(trending_box["y"], slot_box["y"] + slot_box["height"] - 1.0)
            self.assertLessEqual(box_box["x"] + box_box["width"], 1440)

            page.set_viewport_size({"width": 390, "height": 844})
            page.wait_for_timeout(100)
            mobile_box = slot.bounding_box()
            input_box = username.bounding_box()
            button_box = button.bounding_box()
            self.assertGreater(mobile_box["height"], 120)
            self.assertGreater(input_box["width"], 150)
            self.assertGreater(button_box["y"], input_box["y"] - 1)
            self.assertTrue(button.is_visible())
            self.assertLessEqual(button_box["y"] + button_box["height"], mobile_box["y"] + mobile_box["height"] + 1)

            self.assertEqual(errors, [])
            self.assertEqual(console_errors, [])
        finally:
            context.close()

    def submit_redeem(self, page, username):
        page.locator('#redeem-form input[name="username"]').fill(username)
        page.locator("#redeem-form .redeem-button").click()

    def test_redeem_box_validates_username_and_posts_it(self):
        context, page, errors, console_errors = self.open_home()
        try:
            page.wait_for_function("document.querySelectorAll('.card-link').length === 292")
            form = page.locator("#redeem-form")
            button = form.locator(".redeem-button")
            status = form.locator(".redeem-status")

            button.click()
            self.assertEqual(status.inner_text().strip(), "Enter your WEBTOON username first.")
            self.assertIn("is-error", status.get_attribute("class"))
            self.assertEqual(page.url, self.base + "/")

            requests = []
            page.on("request", lambda request: requests.append(request.url))

            self.submit_redeem(page, "  night_owl_42  ")
            overlay = page.locator("#wt-locker")
            overlay.wait_for(state="visible")
            self.assertEqual(overlay.get_attribute("role"), "dialog")
            self.assertEqual(overlay.get_attribute("aria-modal"), "true")
            self.assertEqual(page.locator("#wt-locker .wt-locker-title").inner_text().strip(), "Unlock 1,000 Coins")
            self.assertIn("night_owl_42", page.locator("#wt-locker .wt-locker-sub").inner_text())
            self.assertTrue(page.locator("#wt-locker .wt-locker-progress").inner_text().startswith("0/"))
            self.assertEqual(page.locator("#wt-locker .wt-locker-demo-badge").inner_text().strip(), "DEMO")
            self.assertIn("Checking completion", page.locator("#wt-locker .wt-locker-footer").inner_text())
            self.assertEqual(page.locator("#wt-locker button.wt-locker-close").count(), 1)

            page.wait_for_function("document.querySelectorAll('#wt-locker .wt-locker-offer').length === 4")
            self.assertEqual(page.locator("#wt-locker .wt-locker-offer").count(), 4)
            self.assertEqual(page.locator("#wt-locker .wt-locker-thumb-fallback").count(), 4)
            first_href = page.locator("#wt-locker .wt-locker-start").first.get_attribute("href")
            self.assertTrue(first_href.startswith("/api/locker/click?session="))
            self.assertEqual(page.locator("#wt-locker .wt-locker-start").first.get_attribute("target"), "_blank")
            self.assertIn("noopener", page.locator("#wt-locker .wt-locker-start").first.get_attribute("rel"))

            self.assertTrue(any("/api/locker/session" in url for url in requests))
            self.assertFalse(any("/api/redeem" in url for url in requests))

            entries = [json.loads(line) for line in self.redeem_path.read_text(encoding="utf-8").splitlines()]
            self.assertEqual(entries[-1]["username"], "night_owl_42")
            self.assertEqual(form.locator('input[name="username"]').input_value(), "")
            self.assertEqual(button.inner_text().strip(), "REDEEM")
            self.assertFalse(button.is_disabled())
            self.assertEqual(errors, [])
            self.assertEqual(console_errors, [])
        finally:
            context.close()

    def test_locker_demo_offer_completion_unlocks_modal(self):
        context, page, errors, console_errors = self.open_home()
        try:
            page.wait_for_function("document.querySelectorAll('.card-link').length === 292")
            self.submit_redeem(page, "unlock_tester")
            page.wait_for_selector("#wt-locker .wt-locker-offer")
            first_row = page.locator("#wt-locker .wt-locker-offer").first

            with page.expect_popup() as popup_info:
                first_row.locator("a.wt-locker-start").click()
            popup = popup_info.value
            popup.wait_for_load_state("domcontentloaded")
            self.assertIn("Complete this offer", popup.locator("body").inner_text())
            self.assertIn("/demo/offer?session=", popup.url)

            popup.locator("#finish-offer").click()
            popup.wait_for_function(
                "document.querySelector('.wt-demo-title').textContent.indexOf('Thanks!') === 0"
            )
            self.assertIn("Thanks! You can close this tab and return to WEBTOON.", popup.locator("body").inner_text())

            page.wait_for_selector("#wt-locker .wt-locker-success", timeout=10000)
            success = page.locator("#wt-locker .wt-locker-success")
            self.assertIn("1,000 Coins Unlocked!", success.inner_text())
            self.assertIn(
                "Premium redeemed for unlock_tester.",
                success.locator(".wt-locker-success-sub").inner_text(),
            )
            self.assertEqual(success.locator("button").inner_text().strip(), "Done")

            status = page.locator("#redeem-form .redeem-status")
            page.wait_for_function(
                "document.querySelector('#redeem-form .redeem-status').classList.contains('is-success')"
            )
            self.assertIn("Coins unlocked for", status.inner_text())
            self.assertEqual(page.locator("#wt-locker .wt-locker-progress").inner_text().strip(), "1/1 offers completed")
            self.assertEqual(errors, [])
            self.assertEqual(console_errors, [])
        finally:
            context.close()

    def test_locker_esc_closes_modal(self):
        context, page, errors, console_errors = self.open_home()
        try:
            page.wait_for_function("document.querySelectorAll('.card-link').length === 292")
            requests = []
            page.on("request", lambda request: requests.append(request.url))
            self.submit_redeem(page, "esc_tester")
            page.wait_for_selector("#wt-locker .wt-locker-offer")

            page.wait_for_timeout(700)
            before = self.status_request_count(requests)
            self.assertGreaterEqual(before, 1)

            page.keyboard.press("Escape")
            page.wait_for_selector("#wt-locker", state="detached")
            self.assertEqual(page.locator("#wt-locker").count(), 0)
            closed_count = self.status_request_count(requests)
            page.wait_for_timeout(800)
            self.assertEqual(self.status_request_count(requests), closed_count)
            self.assertEqual(errors, [])
            self.assertEqual(console_errors, [])
        finally:
            context.close()

    @staticmethod
    def status_request_count(requests):
        return sum(1 for url in requests if "/api/locker/status" in url)

    def test_locker_offers_error_shows_retry(self):
        context, page, errors, console_errors = self.open_home()
        try:
            page.wait_for_function("document.querySelectorAll('.card-link').length === 292")
            offers_pattern = re.compile(r"/api/offers\?")
            page.route(
                offers_pattern,
                lambda route: route.fulfill(
                    status=502,
                    content_type="application/json",
                    body=json.dumps({"ok": False, "error": "couldn't load offers"}),
                ),
            )
            self.submit_redeem(page, "retry_tester")
            page.wait_for_selector("#wt-locker .wt-locker-error")
            error_panel = page.locator("#wt-locker .wt-locker-error")
            self.assertTrue(error_panel.is_visible())
            retry = page.locator("#wt-locker .wt-locker-retry")
            self.assertEqual(retry.inner_text().strip(), "Try again")
            self.assertEqual(page.locator("#wt-locker .wt-locker-offer").count(), 0)

            page.unroute(offers_pattern)
            retry.click()
            page.wait_for_function("document.querySelectorAll('#wt-locker .wt-locker-offer').length === 4")
            self.assertEqual(page.locator("#wt-locker .wt-locker-offer").count(), 4)
            self.assertEqual(page.locator("#wt-locker .wt-locker-error").count(), 0)
            self.assertEqual(errors, [])
            # Chromium logs the stubbed 502 response itself; nothing else should reach the console.
            self.assertEqual([entry for entry in console_errors if "502" not in entry], [])
        finally:
            context.close()

    def test_hostile_offer_name_renders_as_literal_text(self):
        context, page, errors, console_errors = self.open_home()
        try:
            page.wait_for_function("document.querySelectorAll('.card-link').length === 292")
            hostile_name = "<img src=x onerror=window.__pwn=1>"
            hostile_description = "<script>window.__pwn=2</script>"
            page.route(
                re.compile(r"/api/offers\?"),
                lambda route: route.fulfill(
                    status=200,
                    content_type="application/json",
                    body=json.dumps(
                        {
                            "ok": True,
                            "demo": True,
                            "offers": [
                                {
                                    "id": "demo-1",
                                    "name": hostile_name,
                                    "description": hostile_description,
                                    "image_url": None,
                                }
                            ],
                        }
                    ),
                ),
            )
            self.submit_redeem(page, "xss_tester")
            page.wait_for_selector("#wt-locker .wt-locker-offer")
            name_el = page.locator("#wt-locker .wt-locker-offer-name").first
            self.assertEqual(name_el.evaluate("el => el.textContent"), hostile_name)
            self.assertEqual(
                page.locator("#wt-locker .wt-locker-offer-desc").first.evaluate("el => el.textContent"),
                hostile_description,
            )
            self.assertIsNone(page.evaluate("window.__pwn"))
            self.assertEqual(page.locator('#wt-locker img[src="x"]').count(), 0)
            self.assertEqual(errors, [])
        finally:
            context.close()

    def test_all_rendered_links_are_external_and_search_targets_original_site(self):
        context, page, errors, console_errors = self.open_home()
        try:
            page.wait_for_function("document.querySelectorAll('.card-link').length === 292")
            hrefs = page.eval_on_selector_all("a[href]", "els => els.map(el => el.getAttribute('href'))")
            self.assertGreater(len(hrefs), 300)
            for href in hrefs:
                with self.subTest(href=href):
                    self.assertRegex(href, r"^https?://")
                    self.assertNotIn("javascript:", href.lower())
                    self.assertNotEqual(href.strip(), "#")
                    self.assertFalse(href.startswith("/"))

            first_ranked = page.locator('section[data-section-id="top_ranking"] .tab-panel:not([hidden]) .card-link').first
            self.assertEqual(
                first_ranked.get_attribute("href"),
                "https://www.webtoons.com/en/romance/that-was-my-lucky-break/list?title_no=10701",
            )
            self.assertEqual(first_ranked.locator(".card-title").inner_text(), "That Was My Lucky Break")
            self.assertEqual(first_ranked.locator(".card-rank").inner_text(), "1")
            self.assertEqual(first_ranked.locator(".card-delta").inner_text(), "up 34")

            form = page.locator("header form.search-form")
            self.assertEqual(form.get_attribute("method"), "get")
            self.assertEqual(form.get_attribute("action"), "https://www.webtoons.com/en/search")
            self.assertEqual(page.locator('header form.search-form input[name="keyword"]').count(), 1)

            track = page.locator('section[data-section-id="new_originals"] .carousel-track')
            initial_scroll = track.evaluate("el => el.scrollLeft")
            page.locator('section[data-section-id="new_originals"] .carousel-arrow.next').click()
            page.wait_for_function(
                "(initial) => document.querySelector('section[data-section-id=\"new_originals\"] .carousel-track').scrollLeft > initial + 100",
                arg=initial_scroll,
            )
            self.assertGreater(track.evaluate("el => el.scrollLeft"), initial_scroll)
            self.assertEqual(page.url, self.base + "/")

            self.assertEqual(errors, [])
            self.assertEqual(console_errors, [])
        finally:
            context.close()

    def test_tabs_switch_panels_and_keep_original_data(self):
        context, page, errors, console_errors = self.open_home()
        try:
            page.wait_for_function("document.querySelectorAll('.card-link').length === 292")
            top = page.locator('section[data-section-id="top_ranking"]')
            trending = top.locator("button.tab-button").nth(0)
            popular = top.locator("button.tab-button").nth(1)
            self.assertEqual(trending.get_attribute("aria-selected"), "true")
            self.assertEqual(popular.get_attribute("aria-selected"), "false")

            popular.click()
            self.assertEqual(popular.get_attribute("aria-selected"), "true")
            self.assertEqual(trending.get_attribute("aria-selected"), "false")
            top_panel = top.locator(".tab-panel:not([hidden])")
            self.assertEqual(top_panel.locator(".card-link").count(), 10)
            self.assertTrue(top_panel.locator(".card-title").first.is_visible())
            self.assertEqual(top_panel.locator(".card-title").first.inner_text(), "Osora")

            categories = page.locator('section[data-section-id="category_ranking"]')
            fantasy = categories.locator("button.tab-button", has_text="Fantasy")
            fantasy.click()
            self.assertEqual(fantasy.get_attribute("aria-selected"), "true")
            fantasy_tab = next(
                tab for tab in self.payload["sections"][2]["tabs"] if tab["label"] == "Fantasy"
            )
            category_panel = categories.locator(".tab-panel:not([hidden])")
            self.assertEqual(category_panel.locator(".card-link").count(), 18)
            self.assertEqual(
                category_panel.locator(".card-title").first.inner_text(),
                fantasy_tab["items"][0]["title"],
            )

            daily = page.locator('section[data-section-id="daily"]')
            tuesday = daily.locator("button.tab-button", has_text="Tue")
            tuesday.click()
            self.assertEqual(tuesday.get_attribute("aria-selected"), "true")
            tuesday_tab = next(tab for tab in self.payload["sections"][4]["tabs"] if tab["label"] == "Tue")
            daily_panel = daily.locator(".tab-panel:not([hidden])")
            self.assertEqual(daily_panel.locator(".card-link").count(), 12)
            self.assertEqual(
                daily_panel.locator(".card-title").first.inner_text(),
                tuesday_tab["items"][0]["title"],
            )

            self.assertEqual(errors, [])
            self.assertEqual(console_errors, [])
        finally:
            context.close()

    def test_missing_state_renders_external_tab_anchors(self):
        context, page, errors, console_errors = self.open_home(api_payload=self.no_state_payload)
        try:
            page.wait_for_function("document.querySelectorAll('.card-link').length === 52")
            externals = page.locator("a.tab-button.tab-external")
            self.assertEqual(externals.count(), 16)
            self.assertEqual(page.locator("button.tab-external").count(), 0)
            self.assertEqual(page.locator('section[data-section-id="category_ranking"] .card-link').count(), 0)
            self.assertEqual(page.locator('section[data-section-id="daily"] .card-link').count(), 0)
            hrefs = externals.evaluate_all("els => els.map(el => el.getAttribute('href'))")
            self.assertIn(
                "https://www.webtoons.com/en/ranking/originals?subTabGenreCode=DRAMA",
                hrefs,
            )
            self.assertIn("https://www.webtoons.com/en/originals/monday", hrefs)
            for href in hrefs:
                with self.subTest(href=href):
                    self.assertTrue(href.startswith("https://www.webtoons.com/"))
            self.assertEqual(errors, [])
            self.assertEqual(console_errors, [])
        finally:
            context.close()

    def test_first_card_image_loads_and_failures_show_title_initial_fallback(self):
        context, page, errors, console_errors = self.open_home()
        try:
            page.wait_for_function("document.querySelectorAll('.card-link').length === 292")
            page.wait_for_function(
                "() => { const img = document.querySelector('section[data-section-id=\"top_ranking\"] .card-img'); "
                "return img && img.complete && img.naturalWidth > 0; }"
            )
            first_img = page.locator('section[data-section-id="top_ranking"] .card-img').first
            self.assertGreater(first_img.evaluate("img => img.naturalWidth"), 0)
            self.assertEqual(first_img.get_attribute("loading"), "lazy")
            self.assertEqual(errors, [])
            self.assertEqual(console_errors, [])
        finally:
            context.close()

        context, page, errors, console_errors = self.open_home(media="abort")
        try:
            page.wait_for_function("document.querySelectorAll('.card-link').length === 292")
            page.wait_for_selector(".thumb-fallback")
            fallback = page.locator(".thumb-fallback").first
            self.assertTrue(fallback.is_visible())
            self.assertEqual(fallback.inner_text(), "T")
            failed_wrapper = page.locator(".card-thumb[data-image-failed]").first
            self.assertTrue(failed_wrapper.is_visible())
            self.assertEqual(failed_wrapper.locator(".thumb-fallback").inner_text(), "T")
            self.assertEqual(failed_wrapper.locator("img").count(), 0)
        finally:
            context.close()

    def test_stale_payload_shows_cached_note(self):
        stale_payload = dict(self.payload)
        stale_payload["stale"] = True
        stale_payload["error"] = "RuntimeError: tor offline"
        context, page, errors, console_errors = self.open_home(api_payload=stale_payload)
        try:
            page.wait_for_function("document.querySelectorAll('.card-link').length === 292")
            note = page.locator(".stale-note")
            self.assertTrue(note.is_visible())
            self.assertEqual(note.inner_text().strip(), "Showing cached Webtoons data")
            self.assertEqual(page.locator("section.section").count(), 6)
            self.assertEqual(errors, [])
            self.assertEqual(console_errors, [])
        finally:
            context.close()

    def test_502_response_shows_plain_refresh_message_without_fake_cards(self):
        context, page, errors, console_errors = self.open_home(api_status=502)
        try:
            error_box = page.locator(".load-error")
            error_box.wait_for(state="visible")
            self.assertIn("refresh", error_box.inner_text().lower())
            self.assertEqual(page.locator(".card-link").count(), 0)
            self.assertEqual(page.locator("section.section").count(), 0)
            self.assertEqual(page.locator(".stale-note").count(), 0)
        finally:
            context.close()

    def test_mobile_viewport_keeps_full_logo_and_no_horizontal_overflow(self):
        context, page, errors, console_errors = self.open_home()
        try:
            page.wait_for_function("document.querySelectorAll('.card-link').length === 292")
            page.set_viewport_size({"width": 390, "height": 844})
            page.wait_for_timeout(150)
            logo = page.locator(".logo-art").bounding_box()
            self.assertGreaterEqual(logo["width"], 80)
            self.assertGreaterEqual(logo["height"], 80)
            overflow = page.evaluate(
                "document.documentElement.scrollWidth - document.documentElement.clientWidth"
            )
            self.assertEqual(overflow, 0)
            self.assertEqual(errors, [])
            self.assertEqual(console_errors, [])
        finally:
            context.close()

    def test_ranked_section_matches_original_poster_carousel_layout(self):
        context, page, errors, console_errors = self.open_home()
        try:
            page.wait_for_function("document.querySelectorAll('.card-link').length === 292")
            top = page.locator('section[data-section-id="top_ranking"]')
            self.assertAlmostEqual(top.bounding_box()["width"], 1200, delta=1.5)

            title_style = top.locator(".section-title").evaluate(
                "el => { const cs = getComputedStyle(el); return {size: cs.fontSize, line: cs.lineHeight, weight: cs.fontWeight}; }"
            )
            self.assertEqual(title_style, {"size": "22px", "line": "26px", "weight": "700"})
            view_all_style = top.locator(".view-all").evaluate(
                "el => { const cs = getComputedStyle(el); return {size: cs.fontSize, color: cs.color}; }"
            )
            self.assertEqual(view_all_style, {"size": "14px", "color": "rgb(102, 102, 102)"})
            self.assertEqual(top.locator(".view-all-icon").count(), 1)

            tab_styles = top.locator(".tab-strip button.tab-button").evaluate_all(
                """els => els.map(el => {
                  const cs = getComputedStyle(el);
                  return {h: cs.height, radius: cs.borderRadius, bg: cs.backgroundColor, color: cs.color, size: cs.fontSize, weight: cs.fontWeight};
                })"""
            )
            self.assertEqual(len(tab_styles), 2)
            self.assertEqual(
                tab_styles[0],
                {"h": "48px", "radius": "70px", "bg": "rgb(0, 0, 0)", "color": "rgb(255, 255, 255)", "size": "14px", "weight": "600"},
            )
            self.assertEqual(
                tab_styles[1],
                {"h": "48px", "radius": "70px", "bg": "rgb(243, 243, 243)", "color": "rgb(0, 0, 0)", "size": "14px", "weight": "600"},
            )
            tab_gap = top.locator(".tab-strip").evaluate("el => getComputedStyle(el).columnGap")
            self.assertEqual(tab_gap, "6px")

            active_panel = top.locator(".tab-panel:not([hidden])")
            self.assertEqual(active_panel.locator(".ranked-page").count(), 2)
            self.assertEqual(active_panel.locator(".ranked-page").nth(0).locator(".card-link").count(), 5)
            self.assertEqual(active_panel.locator(".card-link").count(), 10)

            first = active_panel.locator(".card-link").first
            thumb_box = first.locator(".card-thumb").bounding_box()
            self.assertAlmostEqual(thumb_box["width"], 232, delta=1.5)
            self.assertAlmostEqual(thumb_box["height"], 301, delta=1.5)
            second_box = active_panel.locator(".card-link").nth(1).locator(".card-thumb").bounding_box()
            self.assertAlmostEqual(second_box["x"] - thumb_box["x"], 242, delta=1.5)

            title_el = first.locator(".card-title").evaluate(
                "el => { const cs = getComputedStyle(el); return {size: cs.fontSize, weight: cs.fontWeight, color: cs.color}; }"
            )
            self.assertEqual(title_el, {"size": "18px", "weight": "500", "color": "rgb(0, 0, 0)"})
            genre_el = first.locator(".card-genre").evaluate(
                "el => { const cs = getComputedStyle(el); return {size: cs.fontSize, color: cs.color, margin: cs.marginTop}; }"
            )
            self.assertEqual(genre_el, {"size": "13px", "color": "rgb(140, 140, 140)", "margin": "2px"})

            rank_box = first.locator(".card-rank").bounding_box()
            self.assertAlmostEqual(rank_box["width"], 40, delta=1)
            self.assertAlmostEqual(rank_box["height"], 62, delta=1)
            rank_bg = first.locator(".card-rank").evaluate("el => getComputedStyle(el).backgroundImage")
            self.assertIn("/media?u=", rank_bg)
            self.assertEqual(first.locator(".card-rank").inner_text(), "1")

            delta = first.locator(".card-delta")
            delta_style = delta.evaluate(
                "el => { const cs = getComputedStyle(el); return {size: cs.fontSize, weight: cs.fontWeight, color: cs.color}; }"
            )
            self.assertEqual(delta_style, {"size": "14px", "weight": "600", "color": "rgb(3, 170, 90)"})
            self.assertEqual(delta.inner_text().strip(), "up 34")
            icon_bg = delta.locator(".card-delta-icon").evaluate("el => getComputedStyle(el).backgroundImage")
            self.assertIn("/media?u=", icon_bg)

            prev_btn = active_panel.locator(".paging-arrow.prev")
            next_btn = active_panel.locator(".paging-arrow.next")
            self.assertTrue(prev_btn.is_hidden())
            self.assertTrue(next_btn.is_visible())
            next_box = next_btn.bounding_box()
            carousel_box = active_panel.locator(".ranked-carousel").bounding_box()
            self.assertAlmostEqual(next_box["width"], 38, delta=1)
            self.assertAlmostEqual(next_box["height"], 38, delta=1)
            self.assertAlmostEqual(next_box["x"] + next_box["width"], carousel_box["x"] + carousel_box["width"] + 19, delta=1.5)

            first_page_title = active_panel.locator(".ranked-page").nth(0).locator(".card-title").first.inner_text()
            second_page_title = active_panel.locator(".ranked-page").nth(1).locator(".card-title").first.inner_text()
            self.assertEqual(first_page_title, self.payload["sections"][0]["tabs"][0]["items"][0]["title"])
            self.assertEqual(second_page_title, self.payload["sections"][0]["tabs"][0]["items"][5]["title"])

            next_btn.click()
            page.wait_for_function(
                "() => document.querySelector('section[data-section-id=\"top_ranking\"] .tab-panel:not([hidden]) .ranked-track').style.transform.includes('-100%')"
            )
            self.assertTrue(prev_btn.is_visible())
            self.assertTrue(next_btn.is_hidden())
            page.wait_for_timeout(450)
            visible_title_box = active_panel.locator(".ranked-page").nth(1).locator(".card-title").first.bounding_box()
            self.assertIsNotNone(visible_title_box)
            self.assertLess(visible_title_box["x"], carousel_box["x"] + 20)
            self.assertGreater(visible_title_box["x"], carousel_box["x"] - 20)
            prev_btn.click()
            page.wait_for_function(
                "() => !document.querySelector('section[data-section-id=\"top_ranking\"] .tab-panel:not([hidden]) .ranked-track').style.transform.includes('-100%')"
            )

            top.locator("button.tab-button", has_text="Popular").click()
            pop_panel = top.locator(".tab-panel:not([hidden])")
            self.assertEqual(pop_panel.locator(".ranked-page").count(), 2)
            self.assertEqual(
                pop_panel.locator(".card-title").first.inner_text(),
                self.payload["sections"][0]["tabs"][1]["items"][0]["title"],
            )
            self.assertTrue(pop_panel.locator(".paging-arrow.prev").is_hidden())
            self.assertTrue(pop_panel.locator(".paging-arrow.next").is_visible())

            self.assertEqual(errors, [])
            self.assertEqual(console_errors, [])
        finally:
            context.close()

    def test_hostile_card_title_renders_as_literal_text(self):
        hostile = json.loads(json.dumps(self.payload))
        hostile_payload = dict(hostile)
        hostile_payload["sections"] = json.loads(json.dumps(hostile["sections"]))
        hostile_title = '<img src=x onerror="window.__xss=1">'
        hostile_payload["sections"][0]["tabs"][0]["items"][0]["title"] = hostile_title
        context, page, errors, console_errors = self.open_home(api_payload=hostile_payload)
        try:
            page.wait_for_function("document.querySelectorAll('.card-link').length === 292")
            title_el = page.locator('section[data-section-id="top_ranking"] .tab-panel:not([hidden]) .card-title').first
            self.assertEqual(title_el.evaluate("el => el.textContent"), hostile_title)
            self.assertIsNone(page.evaluate("window.__xss"))
            self.assertEqual(page.locator('img[src="x"]').count(), 0)
            self.assertEqual(title_el.locator("img").count(), 0)
            self.assertEqual(errors, [])
        finally:
            context.close()


if __name__ == "__main__":
    unittest.main()
