import json
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from webtoons_home.locker import LockerConfig, LockerService, OgadsError, client_ip
from webtoons_home.media import MediaError
from webtoons_home.server import AppState, HomeService, RedeemLog, create_server, load_fixture

FIXTURES = Path(__file__).resolve().parent / "fixtures"
GOOD_MEDIA = "https://webtoon-phinf.pstatic.net/a.jpg?type=q90"


class FakeMedia:
    def __init__(self):
        self.calls = []

    def get(self, url):
        self.calls.append(url)
        if url != GOOD_MEDIA:
            raise MediaError("upstream failed")
        return b"fake-image-bytes", "image/jpeg"


class HomeServiceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cache_dir = Path(self.tmp.name) / "cache"

    def tearDown(self):
        self.tmp.cleanup()

    def test_fresh_cache_skips_loader_and_refetches_after_ttl(self):
        now = [1000.0]
        payload = {"fetched_at": "2026-12-20T00:00:00Z", "sections": [], "stats": {"sections": 0, "cards": 3}}
        calls = []

        def loader():
            calls.append(now[0])
            return dict(payload)

        service = HomeService(self.cache_dir, ttl=120, loader=loader, now=lambda: now[0])
        first, status = service.get_home()
        self.assertEqual(status, 200)
        self.assertFalse(first["stale"])
        self.assertEqual(last := len(calls), 1)

        second, status = service.get_home()
        self.assertEqual(status, 200)
        self.assertFalse(second["stale"])
        self.assertEqual(len(calls), 1)
        self.assertTrue((self.cache_dir / "home.json").is_file())
        self.assertEqual(service.health()["count"], 3)
        self.assertEqual(service.health()["cache_age_s"], 0.0)

        now[0] = 1121.0
        third, status = service.get_home()
        self.assertEqual(status, 200)
        self.assertFalse(third["stale"])
        self.assertEqual(len(calls), 2)
        self.assertEqual(service.health()["cache_age_s"], 0.0)

    def test_loader_failure_returns_stale_cache(self):
        now = [2000.0]
        calls = {"n": 0}

        def loader():
            calls["n"] += 1
            if calls["n"] == 2:
                raise RuntimeError("tor offline")
            return {"fetched_at": "t1", "sections": [{"id": "x"}], "stats": {"cards": 9}}

        service = HomeService(self.cache_dir, ttl=30, loader=loader, now=lambda: now[0])
        first, _ = service.get_home()
        self.assertFalse(first["stale"])
        now[0] = 2040.0
        second, status = service.get_home()
        self.assertEqual(status, 200)
        self.assertTrue(second["stale"])
        self.assertIn("tor offline", second["error"])
        self.assertEqual(second["sections"], [{"id": "x"}])
        self.assertTrue(service.health()["stale"])
        self.assertEqual(service.health()["cache_age_s"], 40.0)

    def test_loader_failure_without_cache_returns_502(self):
        def loader():
            raise RuntimeError("network down")

        service = HomeService(self.cache_dir, ttl=30, loader=loader)
        payload, status = service.get_home()
        self.assertEqual(status, 502)
        self.assertTrue(payload["stale"])
        self.assertIn("network down", payload["error"])
        self.assertFalse((self.cache_dir / "home.json").exists())

    def test_concurrent_requests_share_one_load(self):
        started = threading.Event()
        release = threading.Event()
        calls = []

        def loader():
            calls.append(1)
            started.set()
            release.wait(timeout=5)
            return {"fetched_at": "t", "sections": [], "stats": {"cards": 1}}

        service = HomeService(self.cache_dir, ttl=120, loader=loader)
        results = []
        errors = []

        def worker():
            try:
                results.append(service.get_home())
            except Exception as exc:  # pragma: no cover - asserted below
                errors.append(exc)

        first = threading.Thread(target=worker)
        second = threading.Thread(target=worker)
        first.start()
        self.assertTrue(started.wait(timeout=5))
        second.start()
        time.sleep(0.15)
        self.assertEqual(len(calls), 1)
        release.set()
        first.join(timeout=5)
        second.join(timeout=5)
        self.assertFalse(first.is_alive() or second.is_alive())
        self.assertEqual(errors, [])
        self.assertEqual(len(calls), 1)
        self.assertEqual([status for _, status in results], [200, 200])

    def test_corrupt_cache_file_is_ignored_and_replaced(self):
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        (self.cache_dir / "home.json").write_text("{broken json", encoding="utf-8")
        service = HomeService(
            self.cache_dir,
            ttl=120,
            loader=lambda: {"fetched_at": "fresh", "sections": [], "stats": {"cards": 2}},
        )
        payload, status = service.get_home()
        self.assertEqual(status, 200)
        self.assertFalse(payload["stale"])
        on_disk = json.loads((self.cache_dir / "home.json").read_text(encoding="utf-8"))
        self.assertEqual(on_disk["fetched_at"], "fresh")

    def test_load_fixture_produces_valid_payload(self):
        payload = load_fixture(FIXTURES / "home.html")
        self.assertEqual(payload["stats"], {"sections": 6, "cards": 292})
        self.assertEqual(payload["warnings"], [])
        self.assertIn("disney_banner", payload["css_art"])


class HttpServerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.static_dir = root / "static"
        self.static_dir.mkdir()
        (self.static_dir / "index.html").write_text(
            "<!doctype html><html><body><header id='site-header'></header>"
            "<div id='content-locker-slot'></div></body></html>",
            encoding="utf-8",
        )
        (self.static_dir / "app.js").write_text("console.log('fixture');", encoding="utf-8")
        (self.static_dir / "styles.css").write_text("body { color: #000; }", encoding="utf-8")
        self.media = FakeMedia()
        self.home = HomeService(
            root / "cache",
            ttl=120,
            loader=lambda: load_fixture(FIXTURES / "home.html"),
        )
        self.redeem_path = root / "redeem_submissions.jsonl"
        state = AppState(
            home_service=self.home,
            media_service=self.media,
            static_dir=self.static_dir,
            redeem_log=RedeemLog(self.redeem_path),
            tor_active=lambda: False,
        )
        self.server = create_server("127.0.0.1", 0, state)
        self.port = self.server.server_address[1]
        self.base = f"http://127.0.0.1:{self.port}"
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)
        self.assertFalse(self.thread.is_alive())
        self.tmp.cleanup()

    def request(self, path):
        try:
            with urllib.request.urlopen(self.base + path, timeout=5) as response:
                return response.status, dict(response.headers), response.read()
        except urllib.error.HTTPError as exc:
            return exc.code, dict(exc.headers), exc.read()

    def test_index_static_and_home_api(self):
        status, headers, body = self.request("/")
        self.assertEqual(status, 200)
        self.assertIn("text/html", headers.get("Content-Type", ""))
        self.assertIn(b"content-locker-slot", body)

        status, headers, body = self.request("/static/app.js")
        self.assertEqual(status, 200)
        self.assertIn("javascript", headers.get("Content-Type", ""))
        self.assertEqual(body, b"console.log('fixture');")

        status, headers, body = self.request("/static/styles.css")
        self.assertEqual(status, 200)
        self.assertIn("text/css", headers.get("Content-Type", ""))

        status, headers, body = self.request("/api/home")
        self.assertEqual(status, 200)
        self.assertIn("no-store", headers.get("Cache-Control", ""))
        payload = json.loads(body)
        self.assertEqual(payload["stats"], {"sections": 6, "cards": 292})
        self.assertFalse(payload["stale"])

        status, _, body = self.request("/healthz")
        self.assertEqual(status, 200)
        health = json.loads(body)
        self.assertTrue(health["ok"])
        self.assertFalse(health["tor"])
        self.assertEqual(health["count"], 292)

    def test_media_allowlist_and_response_headers(self):
        encoded = urllib.parse.quote(GOOD_MEDIA, safe="")
        status, headers, body = self.request("/media?u=" + encoded)
        self.assertEqual(status, 200)
        self.assertEqual(body, b"fake-image-bytes")
        self.assertEqual(headers.get("Content-Type"), "image/jpeg")
        self.assertEqual(headers.get("Cache-Control"), "public, max-age=86400")
        self.assertEqual(self.media.calls, [GOOD_MEDIA])

        bad = urllib.parse.quote("https://evil.test/a.jpg", safe="")
        for path in ("/media", "/media?u=", "/media?u=" + bad):
            with self.subTest(path=path):
                status, _, _ = self.request(path)
                self.assertEqual(status, 400)
        self.assertEqual(len(self.media.calls), 1)

    def post(self, path, data):
        request = urllib.request.Request(
            self.base + path,
            data=data,
            method="POST",
            headers={"Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(request, timeout=5) as response:
                return response.status, dict(response.headers), response.read()
        except urllib.error.HTTPError as exc:
            return exc.code, dict(exc.headers), exc.read()

    def test_redeem_endpoint_records_username_and_rejects_bad_requests(self):
        status, headers, body = self.post("/api/redeem", json.dumps({"username": "  night_owl_42  "}).encode("utf-8"))
        self.assertEqual(status, 200)
        self.assertIn("no-store", headers.get("Cache-Control", ""))
        self.assertEqual(json.loads(body), {"ok": True, "username": "night_owl_42"})

        lines = self.redeem_path.read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(lines), 1)
        entry = json.loads(lines[0])
        self.assertEqual(entry["username"], "night_owl_42")
        self.assertRegex(entry["ts"], r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")

        bad_bodies = [
            (b"", 400),
            (b"not json", 400),
            (b"[]", 400),
            (b"{}", 400),
            (json.dumps({"username": ""}).encode(), 400),
            (json.dumps({"username": "   "}).encode(), 400),
            (json.dumps({"username": "x" * 65}).encode(), 400),
            (json.dumps({"username": "bad\nname"}).encode(), 400),
            (json.dumps({"username": 42}).encode(), 400),
            (b"{" + b" " * 5000 + b"}", 413),
        ]
        for data, expected in bad_bodies:
            with self.subTest(data=data[:40]):
                status, _, body = self.post("/api/redeem", data)
                self.assertEqual(status, expected)
                self.assertFalse(json.loads(body)["ok"])

        status, _, _ = self.post("/api/other", b"{}")
        self.assertEqual(status, 404)
        self.assertEqual(len(self.redeem_path.read_text(encoding="utf-8").splitlines()), 1)

    def test_media_upstream_failure_and_not_found_paths(self):
        other = urllib.parse.quote("https://webtoon-phinf.pstatic.net/b.jpg", safe="")
        status, _, _ = self.request("/media?u=" + other)
        self.assertEqual(status, 502)
        for path in ("/nope", "/static/server.py", "/static/%2e%2e/server.py", "/static/"):
            with self.subTest(path=path):
                status, _, _ = self.request(path)
                self.assertEqual(status, 404)


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class BoomClient:
    def fetch(self, **kwargs):
        raise OgadsError("boom")


class StaticClient:
    def __init__(self, offers):
        self.offers = offers
        self.calls = []

    def fetch(self, **kwargs):
        self.calls.append(kwargs)
        return [dict(offer) for offer in self.offers]


LIVE_OFFER = {
    "id": "7",
    "name": "Game",
    "description": "Play",
    "image_url": "https://img.example/x.png",
    "tracking_url": "https://trk.example/7",
}


class LockerRouteTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.static_dir = self.root / "static"
        self.static_dir.mkdir()
        (self.static_dir / "demo_offer.html").write_text(
            "<!doctype html><html><body><h1>Complete this offer</h1>"
            "<button>I Finished the Offer</button></body></html>",
            encoding="utf-8",
        )
        self.redeem_path = self.root / "redeem_submissions.jsonl"
        self.servers = []
        self.cache_dir = self.root / "cache"
        self.journal_path = self.root / "locker_events.jsonl"

    def tearDown(self):
        for server, thread in self.servers:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)
            self.assertFalse(thread.is_alive())
        self.tmp.cleanup()

    def start(self, config=None, client=None, with_locker=True):
        redeem_log = RedeemLog(self.redeem_path)
        locker = None
        if with_locker:
            locker = LockerService(
                journal_path=self.journal_path,
                config=config or LockerConfig(),
                validate_username=RedeemLog.normalize,
                record_username=redeem_log.record,
                ogads_client=client,
            )
        state = AppState(
            home_service=HomeService(
                self.cache_dir,
                ttl=120,
                loader=lambda: load_fixture(FIXTURES / "home.html"),
            ),
            media_service=FakeMedia(),
            static_dir=self.static_dir,
            redeem_log=redeem_log,
            tor_active=lambda: False,
            locker=locker,
        )
        server = create_server("127.0.0.1", 0, state)
        thread = threading.Thread(
            target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True
        )
        thread.start()
        self.servers.append((server, thread))
        return f"http://127.0.0.1:{server.server_address[1]}"

    def request(self, base, path, *, method="GET", data=None, headers=None, follow=True):
        request = urllib.request.Request(base + path, data=data, method=method, headers=headers or {})
        opener = urllib.request.build_opener() if follow else urllib.request.build_opener(NoRedirect)
        try:
            with opener.open(request, timeout=5) as response:
                return response.status, dict(response.headers), response.read()
        except urllib.error.HTTPError as exc:
            return exc.code, dict(exc.headers), exc.read()

    def post_json(self, base, path, payload, headers=None):
        data = json.dumps(payload).encode("utf-8")
        merged = {"Content-Type": "application/json"}
        merged.update(headers or {})
        return self.request(base, path, method="POST", data=data, headers=merged)

    def post_form(self, base, path, fields):
        data = urllib.parse.urlencode(fields).encode("utf-8")
        return self.request(
            base,
            path,
            method="POST",
            data=data,
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )

    @staticmethod
    def header(headers, name):
        for key, value in headers.items():
            if key.lower() == name.lower():
                return value
        return None

    def create_session(self, base, username="alice", headers=None):
        status, _, body = self.post_json(base, "/api/locker/session", {"username": username}, headers=headers)
        self.assertEqual(status, 200)
        return json.loads(body)["session"]

    def test_client_ip_prefers_x_forwarded_for(self):
        self.assertEqual(client_ip({"X-Forwarded-For": "9.8.7.6, 1.1.1.1"}, "127.0.0.1"), "9.8.7.6")
        self.assertEqual(client_ip({}, "127.0.0.1"), "127.0.0.1")
        self.assertEqual(client_ip({"X-Forwarded-For": ""}, "127.0.0.1"), "127.0.0.1")

    def test_session_route_creates_and_records_username(self):
        base = self.start()
        status, headers, body = self.post_json(base, "/api/locker/session", {"username": "  alice  "})
        self.assertEqual(status, 200)
        self.assertIn("no-store", self.header(headers, "Cache-Control"))
        payload = json.loads(body)
        self.assertTrue(payload["ok"])
        self.assertRegex(payload["session"], r"^[0-9a-f]{32}$")
        self.assertEqual(payload["username"], "alice")
        self.assertEqual(payload["offers_required"], 1)
        self.assertEqual(payload["recheck_ms"], 4000)
        self.assertTrue(payload["demo"])

        lines = self.redeem_path.read_text(encoding="utf-8").splitlines()
        self.assertEqual([json.loads(line)["username"] for line in lines], ["alice"])

        for data, expected in [
            (json.dumps({"username": "   "}).encode(), 400),
            (json.dumps({"username": "x" * 65}).encode(), 400),
            (b"[]", 400),
            (b"not json", 400),
            (b"{" + b" " * 5000 + b"}", 413),
        ]:
            with self.subTest(data=data[:24]):
                status, _, body = self.request(
                    base,
                    "/api/locker/session",
                    method="POST",
                    data=data,
                    headers={"Content-Type": "application/json"},
                )
                self.assertEqual(status, expected)
                self.assertFalse(json.loads(body)["ok"])

    def test_offers_route_demo_shape(self):
        base = self.start()
        sid = self.create_session(base)
        status, headers, body = self.request(base, f"/api/offers?session={sid}")
        self.assertEqual(status, 200)
        self.assertIn("no-store", self.header(headers, "Cache-Control"))
        payload = json.loads(body)
        self.assertTrue(payload["ok"])
        self.assertTrue(payload["demo"])
        offers = payload["offers"]
        self.assertEqual(len(offers), 4)
        self.assertEqual([offer["id"] for offer in offers], ["demo-1", "demo-2", "demo-3", "demo-4"])
        for offer in offers:
            self.assertEqual(set(offer.keys()), {"id", "name", "description", "image_url"})

        status, _, _ = self.request(base, "/api/offers?session=ghost")
        self.assertEqual(status, 404)

    def test_click_route_redirects_to_demo_offer(self):
        base = self.start()
        sid = self.create_session(base)
        status, _, _ = self.request(base, f"/api/offers?session={sid}")
        self.assertEqual(status, 200)
        status, headers, _ = self.request(
            base, f"/api/locker/click?session={sid}&offer_id=demo-1", follow=False
        )
        self.assertEqual(status, 302)
        self.assertEqual(
            self.header(headers, "Location"),
            f"/demo/offer?session={sid}&offer_id=demo-1",
        )

        status, headers, body = self.request(base, f"/demo/offer?session={sid}&offer_id=demo-1")
        self.assertEqual(status, 200)
        self.assertEqual(self.header(headers, "Content-Type"), "text/html; charset=utf-8")
        self.assertIn(b"offer", body)

        status, _, _ = self.request(base, f"/api/locker/click?session={sid}&offer_id=nope", follow=False)
        self.assertEqual(status, 404)

    def test_postback_get_and_post_complete_flow(self):
        base = self.start()
        sid = self.create_session(base, headers={"X-Forwarded-For": "9.8.7.6, 1.1.1.1"})
        status, _, _ = self.request(base, f"/api/offers?session={sid}")
        self.assertEqual(status, 200)
        status, _, _ = self.request(
            base, f"/api/locker/click?session={sid}&offer_id=demo-1", follow=False
        )
        self.assertEqual(status, 302)

        status, _, body = self.request(
            base, f"/api/locker/postback?aff_sub4={sid}&offer_id=demo-1&ip=9.8.7.6"
        )
        self.assertEqual(status, 200)
        self.assertTrue(json.loads(body)["complete"])

        status, _, body = self.request(base, f"/api/locker/status?session={sid}")
        self.assertEqual(status, 200)
        status_payload = json.loads(body)
        self.assertTrue(status_payload["complete"])
        self.assertEqual(status_payload["status"], "completed")

        status, _, body = self.post_form(
            base,
            "/api/locker/postback",
            {"aff_sub4": sid, "offer_id": "demo-1", "ip": "9.8.7.6"},
        )
        self.assertEqual(status, 200)
        self.assertTrue(json.loads(body)["complete"])
        status, _, body = self.request(base, f"/api/locker/status?session={sid}")
        self.assertEqual(json.loads(body)["completed_count"], 1)

        sid2 = self.create_session(base, username="bob")
        status, _, _ = self.request(base, f"/api/offers?session={sid2}")
        self.assertEqual(status, 200)
        self.request(base, f"/api/locker/click?session={sid2}&offer_id=demo-2", follow=False)
        status, _, body = self.post_json(
            base,
            "/api/locker/postback?token=",
            {"aff_sub4": sid2, "offer_id": "demo-2", "ip": "127.0.0.1"},
        )
        self.assertEqual(status, 200)
        self.assertTrue(json.loads(body)["complete"])

        status, _, body = self.post_json(
            base, "/api/locker/demo-complete", {"session": sid2, "offer_id": "demo-2"}
        )
        self.assertEqual(status, 200)
        self.assertTrue(json.loads(body)["ok"])

    def test_offers_route_maps_client_error_to_502(self):
        base = self.start(config=LockerConfig(ogads_api_key="live-key"), client=BoomClient())
        sid = self.create_session(base)
        status, _, body = self.request(base, f"/api/offers?session={sid}")
        self.assertEqual(status, 502)
        self.assertEqual(json.loads(body), {"ok": False, "error": "couldn't load offers"})

    def test_live_mode_gates_demo_endpoints(self):
        client = StaticClient([LIVE_OFFER])
        base = self.start(config=LockerConfig(ogads_api_key="live-key"), client=client)
        sid = self.create_session(base)

        status, _, _ = self.request(base, f"/demo/offer?session={sid}&offer_id=7")
        self.assertEqual(status, 404)

        status, _, _ = self.post_json(base, "/api/locker/demo-complete", {"session": sid, "offer_id": "7"})
        self.assertEqual(status, 403)

        status, _, body = self.request(base, f"/api/offers?session={sid}")
        self.assertEqual(status, 200)
        payload = json.loads(body)
        self.assertFalse(payload["demo"])
        self.assertEqual(set(payload["offers"][0].keys()), {"id", "name", "description", "image_url"})
        self.assertEqual(client.calls[0]["aff_sub4"], sid)
        self.assertEqual(client.calls[0]["aff_sub5"], "alice")

        status, headers, _ = self.request(
            base, f"/api/locker/click?session={sid}&offer_id=7", follow=False
        )
        self.assertEqual(status, 302)
        self.assertEqual(self.header(headers, "Location"), "https://trk.example/7")

        status, _, body = self.request(
            base, f"/api/locker/postback?aff_sub4={sid}&offer_id=7&ip=127.0.0.1"
        )
        self.assertEqual(status, 200)
        self.assertTrue(json.loads(body)["complete"])

    def test_redeem_route_unchanged(self):
        base = self.start()
        status, headers, body = self.post_json(base, "/api/redeem", {"username": "night_owl_42"})
        self.assertEqual(status, 200)
        self.assertIn("no-store", self.header(headers, "Cache-Control"))
        self.assertEqual(json.loads(body), {"ok": True, "username": "night_owl_42"})

        status, _, _ = self.post_json(base, "/api/other", {})
        self.assertEqual(status, 404)

    def test_locker_routes_disabled_without_service(self):
        base = self.start(with_locker=False)
        status, _, body = self.post_json(base, "/api/locker/session", {"username": "alice"})
        self.assertEqual(status, 503)
        self.assertEqual(json.loads(body), {"ok": False, "error": "locker disabled"})
        status, _, _ = self.request(base, "/api/offers?session=ghost")
        self.assertEqual(status, 503)
        status, _, _ = self.request(base, "/api/locker/status?session=ghost")
        self.assertEqual(status, 503)
        status, _, _ = self.request(base, "/demo/offer?session=ghost&offer_id=demo-1")
        self.assertEqual(status, 404)


if __name__ == "__main__":
    unittest.main()
