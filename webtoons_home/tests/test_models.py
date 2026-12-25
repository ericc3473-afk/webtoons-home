import unittest

from webtoons_home.models import (
    ALLOWED_MEDIA_HOSTS,
    absolute_url,
    clean_text,
    is_allowed_media_url,
    make_card,
    media_proxy_url,
)


class ModelHelperTests(unittest.TestCase):
    def test_absolute_url_resolves_relative_http_links_and_rejects_unsafe_schemes(self):
        self.assertEqual(
            absolute_url("https://www.webtoons.com/en/", "/en/originals"),
            "https://www.webtoons.com/en/originals",
        )
        self.assertEqual(
            absolute_url("https://www.webtoons.com/en/", "https://creators.webtoon.com/en"),
            "https://creators.webtoon.com/en",
        )
        for unsafe in (None, "", "#", "#content", "javascript:alert(1)", "data:text/html,x", "mailto:a@b.c"):
            with self.subTest(unsafe=unsafe):
                self.assertIsNone(absolute_url("https://www.webtoons.com/en/", unsafe))

    def test_media_proxy_allows_only_https_allowlisted_hosts(self):
        allowed = "https://webtoon-phinf.pstatic.net/a.jpg?type=q90"
        self.assertTrue(is_allowed_media_url(allowed))
        self.assertEqual(
            media_proxy_url(allowed),
            "/media?u=https%3A%2F%2Fwebtoon-phinf.pstatic.net%2Fa.jpg%3Ftype%3Dq90",
        )
        for bad in (
            None,
            "",
            "http://webtoon-phinf.pstatic.net/a.jpg",
            "https://evil.test/a.jpg",
            "https://webtoons-static.pstatic.net.evil.test/a.jpg",
            "https://webtoon-phinf.pstatic.net:444/a.jpg",
        ):
            with self.subTest(bad=bad):
                self.assertFalse(is_allowed_media_url(bad))
                self.assertIsNone(media_proxy_url(bad))
        self.assertEqual(
            ALLOWED_MEDIA_HOSTS,
            frozenset({"webtoon-phinf.pstatic.net", "webtoons-static.pstatic.net", "ssl.pstatic.net"}),
        )

    def test_clean_text_normalizes_whitespace_and_none(self):
        self.assertEqual(clean_text(None), "")
        self.assertEqual(clean_text("  A \n  title\t"), "A title")
        self.assertEqual(clean_text("  "), "")

    def test_make_card_rejects_blank_title_and_unsafe_urls(self):
        self.assertIsNone(make_card(title=" ", url="https://www.webtoons.com/en/a", image_url=None))
        self.assertIsNone(make_card(title="X", url="javascript:alert(1)", image_url=None))
        self.assertIsNone(make_card(title="X", url="#", image_url=None))

    def test_make_card_builds_proxied_card_and_trims_fields(self):
        card = make_card(
            title="  A  Title ",
            url="https://www.webtoons.com/en/drama/a/list?title_no=1",
            image_url="https://webtoon-phinf.pstatic.net/x.jpg?type=q90",
            genre=" Drama ",
            rank=2,
            delta_text=" up 34 ",
            meta_text=" 6.2M ",
            badge=" UP ",
        )
        self.assertEqual(card["title"], "A Title")
        self.assertEqual(card["genre"], "Drama")
        self.assertEqual(card["url"], "https://www.webtoons.com/en/drama/a/list?title_no=1")
        self.assertEqual(card["image_url"], "https://webtoon-phinf.pstatic.net/x.jpg?type=q90")
        self.assertEqual(card["thumb_url"], "/media?u=https%3A%2F%2Fwebtoon-phinf.pstatic.net%2Fx.jpg%3Ftype%3Dq90")
        self.assertEqual(card["rank"], 2)
        self.assertEqual(card["delta_text"], "up 34")
        self.assertEqual(card["meta_text"], "6.2M")
        self.assertEqual(card["badge"], "UP")

    def test_make_card_drops_disallowed_image_but_keeps_valid_card(self):
        card = make_card(
            title="Valid",
            url="https://www.webtoons.com/en/drama/a/list?title_no=1",
            image_url="https://evil.test/x.jpg",
            genre=None,
        )
        self.assertIsNotNone(card)
        self.assertIsNone(card["image_url"])
        self.assertIsNone(card["thumb_url"])
        self.assertIsNone(card["rank"])


if __name__ == "__main__":
    unittest.main()
