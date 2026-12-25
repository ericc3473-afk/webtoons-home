import unittest
from pathlib import Path

from webtoons_home.models import is_allowed_media_url
from webtoons_home.scrape_home import extract_css_art, extract_embedded_state

FIXTURES = Path(__file__).resolve().parent / "fixtures"


class EmbeddedStateTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.html = (FIXTURES / "home.html").read_text(encoding="utf-8")
        cls.css = (FIXTURES / "home.css").read_text(encoding="utf-8")

    def test_fixture_state_has_all_ranking_genres_and_daily_tabs(self):
        state, warnings = extract_embedded_state(self.html)
        self.assertEqual(warnings, [])
        self.assertEqual(len(state["ranking_genres"]), 17)
        self.assertEqual(len(state["daily_tabs"]), 8)
        self.assertTrue(all(len(items) == 18 for items in state["ranking_genres"][:12]))
        self.assertEqual([len(items) for items in state["daily_tabs"]], [12] * 8)
        self.assertEqual(
            state["ranking_genres"][0][0]["title"],
            "The Price Is Your Everything",
        )
        self.assertEqual(state["daily_tabs"][0][0]["title"], "Situationship")

    def test_missing_or_broken_state_returns_empty_lists_and_warnings(self):
        missing, missing_warnings = extract_embedded_state("<html><body>No state</body></html>")
        self.assertEqual(missing, {"ranking_genres": [], "daily_tabs": []})
        self.assertTrue(missing_warnings)

        broken_html = """
        <script>window.__homeState__ = { homeParam: {
          rankingTitleListByGenreList: [[{"title": "broken"}],
          dailyTitleListByTabList: not-json
        } };</script>
        """
        broken, broken_warnings = extract_embedded_state(broken_html)
        self.assertEqual(broken, {"ranking_genres": [], "daily_tabs": []})
        self.assertTrue(broken_warnings)

    def test_css_art_extracts_banner_and_icon_sprites(self):
        art = extract_css_art([self.css])
        self.assertEqual(
            art["disney_banner"]["url"],
            "https://webtoons-static.pstatic.net/image/static/pc/main_banner_disney_v2.png",
        )
        self.assertTrue(art["disney_banner"]["thumb_url"].startswith("/media?u="))
        for key in ("header_logo", "google_play", "facebook"):
            with self.subTest(key=key):
                self.assertIn(key, art)
                self.assertIn("background_size", art[key])
                self.assertIn("background_position", art[key])
                self.assertTrue(art[key]["url"].startswith("https://"))
                self.assertTrue(art[key]["thumb_url"].startswith("/media?u="))
        for entry in art.values():
            self.assertTrue(is_allowed_media_url(entry["url"]))
            self.assertTrue(entry["thumb_url"].startswith("/media?u="))

    def test_css_art_extracts_ranked_section_sprites(self):
        art = extract_css_art([self.css])
        for n in range(1, 11):
            key = f"rank_{n}"
            with self.subTest(key=key):
                self.assertIn(key, art)
                self.assertEqual(art[key]["background_size"], "2126px 2048px")
                self.assertIn("background_position", art[key])
                self.assertTrue(art[key]["thumb_url"].startswith("/media?u="))
        self.assertEqual(art["rank_1"]["background_position"], "-2037px -1358px")
        self.assertEqual(art["rank_10"]["background_position"], "-1470px -1605px")
        self.assertEqual(art["delta_up"]["background_position"], "-1376px -762px")
        self.assertEqual(art["delta_down"]["background_position"], "-1358px -762px")
        self.assertEqual(art["view_all_arrow"]["background_position"], "-1919px -1653px")
        self.assertEqual(art["paging_arrow"]["background_position"], "-2034px -1723px")

    def test_css_art_skips_unsafe_urls_and_missing_selectors(self):
        css = """
        .btn_foot_facebook { background-image: url(javascript:alert(1)); }
        .btn_foot_youtube { background-image: url(https://evil.test/sprite.svg); }
        .btn_foot_twitter { background-image: url(data:image/svg+xml;base64,AAAA); }
        .unrelated { background: url(https://webtoons-static.pstatic.net/image/static/pc/main_banner_disney_v2.png); }
        """
        art = extract_css_art([css])
        self.assertEqual(art, {})

    def test_css_art_empty_input(self):
        self.assertEqual(extract_css_art([]), {})
        self.assertEqual(extract_css_art(["not css at all"]), {})


if __name__ == "__main__":
    unittest.main()
