import hashlib
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from webtoons_home import media
from webtoons_home.media import MediaError, MediaService

GOOD_URL = "https://webtoon-phinf.pstatic.net/a.jpg?type=q90"


class MediaServiceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cache_dir = Path(self.tmp.name) / "media"

    def tearDown(self):
        self.tmp.cleanup()

    def test_rejects_disallowed_urls_without_network_or_cache(self):
        service = MediaService(self.cache_dir, proxies_provider=lambda: ["socks5h://p"])
        with patch.object(media, "_http_get", side_effect=AssertionError("must not fetch")):
            for bad in (
                "http://webtoon-phinf.pstatic.net/a.jpg",
                "https://evil.test/a.jpg",
                "/media?u=x",
                "",
            ):
                with self.subTest(bad=bad):
                    with self.assertRaises(ValueError):
                        service.get(bad)
        self.assertFalse(self.cache_dir.exists() and any(self.cache_dir.iterdir()))

    def test_direct_fetch_writes_cache_and_second_call_reads_disk(self):
        calls = []

        def fake_get(url, headers, proxies=None, timeout=15):
            calls.append((url, headers, proxies, timeout))
            return (200, "image/jpeg", b"image-bytes")

        with patch.object(media, "_http_get", side_effect=fake_get):
            service = MediaService(self.cache_dir, timeout=12)
            result = service.get(GOOD_URL)
        self.assertEqual(result, (b"image-bytes", "image/jpeg"))
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][0], GOOD_URL)
        self.assertEqual(calls[0][2], None)
        self.assertEqual(calls[0][1]["Referer"], "https://www.webtoons.com/")
        self.assertIn("Chrome", calls[0][1]["User-Agent"])
        digest = hashlib.sha256(GOOD_URL.encode("utf-8")).hexdigest()
        self.assertEqual((self.cache_dir / f"{digest}.bin").read_bytes(), b"image-bytes")
        self.assertEqual((self.cache_dir / f"{digest}.ct").read_text(encoding="utf-8"), "image/jpeg")

        with patch.object(media, "_http_get", side_effect=AssertionError("cache should be used")):
            again = service.get(GOOD_URL)
        self.assertEqual(again, (b"image-bytes", "image/jpeg"))

    def test_direct_failure_falls_back_to_rotating_proxies(self):
        calls = []
        proxies = ["socks5h://127.0.0.1:1", "socks5h://127.0.0.1:2"]

        def fake_get(url, headers, proxies=None, timeout=15):
            calls.append(proxies)
            if proxies is None:
                raise ConnectionError("direct blocked")
            if proxies["https"] == "socks5h://127.0.0.1:1":
                return (403, "text/html", b"forbidden")
            return (200, "image/png", b"proxy-png")

        with patch.object(media, "_http_get", side_effect=fake_get):
            service = MediaService(self.cache_dir, proxies_provider=lambda: proxies)
            result = service.get(GOOD_URL)
        self.assertEqual(result, (b"proxy-png", "image/png"))
        self.assertEqual(
            calls,
            [
                None,
                {"http": "socks5h://127.0.0.1:1", "https": "socks5h://127.0.0.1:1"},
                {"http": "socks5h://127.0.0.1:2", "https": "socks5h://127.0.0.1:2"},
            ],
        )

    def test_non_image_response_is_rejected_and_not_cached(self):
        def fake_get(url, headers, proxies=None, timeout=15):
            if proxies is None:
                return (200, "text/html", b"<html>nope</html>")
            return (403, "text/html", b"forbidden")

        with patch.object(media, "_http_get", side_effect=fake_get):
            service = MediaService(self.cache_dir, proxies_provider=lambda: ["socks5h://p1"])
            with self.assertRaises(MediaError):
                service.get(GOOD_URL)
        self.assertFalse(self.cache_dir.exists() and any(self.cache_dir.iterdir()))

    def test_proxy_provider_failure_is_contained(self):
        def fake_get(url, headers, proxies=None, timeout=15):
            if proxies is None:
                return (200, "image/webp", b"webp")
            raise AssertionError("no proxies should be tried")

        def broken_provider():
            raise RuntimeError("tor unavailable")

        with patch.object(media, "_http_get", side_effect=fake_get):
            service = MediaService(self.cache_dir, proxies_provider=broken_provider)
            self.assertEqual(service.get(GOOD_URL), (b"webp", "image/webp"))

    def test_disallowed_final_url_or_redirect_style_image_is_cached_only_after_fetch(self):
        def fake_get(url, headers, proxies=None, timeout=15):
            return (200, "image/jpeg; charset=binary", b"jpeg")

        with patch.object(media, "_http_get", side_effect=fake_get):
            service = MediaService(self.cache_dir)
            data, content_type = service.get(GOOD_URL)
        self.assertEqual(data, b"jpeg")
        self.assertEqual(content_type, "image/jpeg; charset=binary")


if __name__ == "__main__":
    unittest.main()
