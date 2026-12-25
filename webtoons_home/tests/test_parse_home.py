import unittest
from pathlib import Path
from unittest.mock import patch

from webtoons_home import scrape_home
from webtoons_home.models import is_allowed_media_url
from webtoons_home.scrape_home import (
    HOME_URL,
    parse_homepage,
    repair_external_url,
)

FIXTURES = Path(__file__).resolve().parent / "fixtures"
URL_KEYS = {"url", "view_all_url", "external_url", "action_url", "top_url"}


def iter_urls(value):
    if isinstance(value, dict):
        for key, item in value.items():
            if key in URL_KEYS and item is not None:
                yield key, item
            yield from iter_urls(item)
    elif isinstance(value, list):
        for item in value:
            yield from iter_urls(item)


def iter_cards(value):
    if isinstance(value, dict):
        if "thumb_url" in value and "title" in value and "url" in value:
            yield value
        for item in value.values():
            yield from iter_cards(item)
    elif isinstance(value, list):
        for item in value:
            yield from iter_cards(item)


class FakeResponse:
    def __init__(self, status_code, text):
        self.status_code = status_code
        self.text = text


class ParseHomepageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.html = (FIXTURES / "home.html").read_text(encoding="utf-8")
        cls.css = (FIXTURES / "home.css").read_text(encoding="utf-8")
        cls.payload = parse_homepage(cls.html, css_texts=[cls.css])

    def test_all_sections_and_expected_counts(self):
        payload = self.payload
        self.assertEqual(payload["source_url"], HOME_URL)
        self.assertTrue(payload["fetched_at"].endswith("Z"))
        self.assertEqual(payload["stats"], {"sections": 6, "cards": 292})
        sections = payload["sections"]
        self.assertEqual(
            [section["id"] for section in sections],
            [
                "top_ranking",
                "now_on_webtoon",
                "category_ranking",
                "new_originals",
                "daily",
                "canvas",
            ],
        )
        self.assertEqual(
            [section["kind"] for section in sections],
            ["ranked_tabs", "banner", "tabs", "carousel", "tabs", "carousel"],
        )
        top = sections[0]
        self.assertEqual([tab["id"] for tab in top["tabs"]], ["trending", "popular"])
        self.assertEqual([len(tab["items"]) for tab in top["tabs"]], [10, 10])
        self.assertEqual(top["tabs"][0]["items"][0]["title"], "That Was My Lucky Break")
        self.assertEqual(top["tabs"][0]["items"][0]["delta_text"], "up 34")
        self.assertEqual(top["tabs"][0]["items"][0]["rank"], 1)
        self.assertEqual(top["tabs"][1]["items"][0]["title"], "Osora")

        banner = sections[1]
        self.assertEqual(banner["title"], "Now on WEBTOON")
        self.assertEqual(banner["url"], "https://www.webtoons.com/en/disney")
        self.assertEqual(banner["art"], "disney_banner")

        categories = sections[2]
        self.assertEqual(
            [tab["label"] for tab in categories["tabs"]],
            ["Drama", "Fantasy", "Comedy", "Action", "Slice of life", "Romance", "Superhero", "Sci-fi"],
        )
        self.assertEqual([len(tab["items"]) for tab in categories["tabs"]], [18] * 8)
        self.assertEqual(categories["tabs"][0]["items"][0]["title"], "The Price Is Your Everything")

        self.assertEqual([len(tab["items"]) for tab in sections[4]["tabs"]], [12] * 8)
        self.assertEqual(sections[4]["active_tab"], "saturday")
        self.assertEqual(sections[4]["tabs"][5]["items"][0]["title"], "Doom Breaker")
        self.assertEqual(len(sections[3]["items"]), 20)
        self.assertEqual(len(sections[5]["items"]), 12)
        self.assertEqual(sections[5]["view_all_url"], "https://www.webtoons.com/en/canvas")

    def test_cards_are_proxied_and_all_destinations_external(self):
        cards = list(iter_cards(self.payload))
        self.assertEqual(len(cards), 292)
        for card in cards:
            with self.subTest(title=card["title"]):
                self.assertTrue(card["title"])
                self.assertTrue(card["url"].startswith("https://www.webtoons.com/"))
                self.assertTrue(is_allowed_media_url(card["image_url"]))
                self.assertTrue(card["thumb_url"].startswith("/media?u="))
        urls = list(iter_urls(self.payload))
        self.assertTrue(urls)
        for key, url in urls:
            with self.subTest(key=key, url=url):
                self.assertRegex(url, r"^https?://")
                self.assertNotIn("javascript:", url.lower())

    def test_header_footer_and_link_repairs(self):
        header = self.payload["header"]
        self.assertEqual(
            [link["text"] for link in header["nav_left"]],
            ["ORIGINALS", "CATEGORIES", "RANKINGS", "CANVAS"],
        )
        self.assertEqual(
            [link["text"] for link in header["nav_right"]],
            ["WEBTOON SHOP", "CREATORS", "DASHBOARD"],
        )
        self.assertEqual(
            header["nav_right"][-1]["url"],
            "https://www.webtoons.com/en/dashboard/main",
        )
        self.assertEqual(header["login"]["url"], "https://www.webtoons.com/en/login")
        self.assertEqual(header["search"]["action_url"], "https://www.webtoons.com/en/search")

        footer = self.payload["footer"]
        self.assertEqual(footer["top_url"], HOME_URL)
        self.assertEqual(
            [badge["url"] for badge in footer["app"]["badges"]],
            [
                "https://play.google.com/store/apps/details?id=com.naver.linewebtoon&referrer=utm_source%3Dlinewebtoon%26utm_medium%3Dmobileweb",
                "https://itunes.apple.com/app/line-webtoon/id894546091?mt=8",
            ],
        )
        self.assertEqual(
            [social["label"] for social in footer["social"]],
            ["facebook", "instagram", "twitter", "youtube"],
        )
        links = {link["text"]: link["url"] for link in footer["links"]}
        self.assertEqual(links["About"], "https://about.webtoon.com")
        self.assertEqual(links["Feedback"], "https://webtoon.zendesk.com/hc/en-us/requests/new")
        self.assertEqual(links["Terms"], "https://www.webtoons.com/en/terms")
        self.assertEqual(links["Privacy"], "https://www.webtoons.com/en/terms/privacyPolicy")
        self.assertEqual(
            links["Do Not Sell or Share My Personal Information"],
            "https://www.webtoons.com/en/terms/privacyPolicy",
        )
        self.assertEqual(links["中文 (繁體)"], "https://www.webtoons.com/zh-hant/")
        self.assertEqual(links["Deutsch"], "https://www.webtoons.com/de/")
        self.assertIn("NAVER WEBTOON", footer["copyright"])

    def test_css_art_and_fallback_without_state(self):
        self.assertIn("disney_banner", self.payload["css_art"])
        self.assertIn("header_logo", self.payload["css_art"])
        no_state_html = self.html.replace("window.__homeState__", "window.__removedState__")
        payload = parse_homepage(no_state_html, css_texts=[self.css])
        self.assertTrue(payload["warnings"])
        categories = next(s for s in payload["sections"] if s["id"] == "category_ranking")
        daily = next(s for s in payload["sections"] if s["id"] == "daily")
        self.assertTrue(all(tab["items"] == [] for tab in categories["tabs"]))
        self.assertTrue(all(tab["external_url"] for tab in categories["tabs"]))
        self.assertTrue(all(tab["items"] == [] for tab in daily["tabs"]))
        self.assertTrue(all(tab["external_url"] for tab in daily["tabs"]))
        self.assertEqual(categories["tabs"][0]["external_url"], "https://www.webtoons.com/en/ranking/originals?subTabGenreCode=DRAMA")
        self.assertEqual(daily["tabs"][0]["external_url"], "https://www.webtoons.com/en/originals/monday")
        self.assertTrue(parse_homepage(self.html)["css_art"] == {})

    def test_repair_external_url(self):
        self.assertEqual(repair_external_url("Log In", [], "#"), "https://www.webtoons.com/en/login")
        self.assertEqual(repair_external_url("Go Top", ["btn_top"], "#"), HOME_URL)
        self.assertEqual(repair_external_url("English", ["ver_en", "_language"], "#"), HOME_URL)
        self.assertEqual(repair_external_url("Français", ["ver_fr"], "#"), "https://www.webtoons.com/fr/")
        self.assertIsNone(repair_external_url("Nope", [], "javascript:alert(1)"))


class FetchHomepageTests(unittest.TestCase):
    def test_fetch_homepage_retries_and_returns_html(self):
        calls = []

        def fake_get(url, **kwargs):
            calls.append((url, kwargs))
            if len(calls) == 1:
                raise TimeoutError("first attempt timed out")
            return FakeResponse(200, "<html>ok</html>")

        with patch.object(scrape_home.creq, "get", side_effect=fake_get):
            html = scrape_home.fetch_homepage(["socks5h://127.0.0.1:1", "socks5h://127.0.0.1:2"], attempts=2)
        self.assertEqual(html, "<html>ok</html>")
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0][0], HOME_URL)
        self.assertEqual(calls[0][1]["proxies"]["http"], "socks5h://127.0.0.1:1")
        self.assertEqual(calls[1][1]["proxies"]["http"], "socks5h://127.0.0.1:2")
        self.assertEqual(calls[0][1]["impersonate"], "chrome")

    def test_fetch_homepage_raises_after_all_attempts(self):
        with patch.object(scrape_home.creq, "get", return_value=FakeResponse(503, "no")):
            with self.assertRaises(RuntimeError):
                scrape_home.fetch_homepage(["socks5h://127.0.0.1:1"], attempts=3)


if __name__ == "__main__":
    unittest.main()
