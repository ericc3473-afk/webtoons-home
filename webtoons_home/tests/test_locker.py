import json
import os
import re
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from webtoons_home.locker import LockerConfig, LockerService, OgadsClient, OgadsError


def validate(value):
    """Mimic RedeemLog.normalize without importing server.py into locker tests."""
    if not isinstance(value, str):
        return None
    username = value.strip()
    if not username or len(username) > 64:
        return None
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in username):
        return None
    return username


class LockerTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.journal = Path(self.tmp.name) / "locker_events.jsonl"
        self.recorded = []
        self.config = LockerConfig()

    def tearDown(self):
        self.tmp.cleanup()

    def make_service(self, config=None, now=None):
        return LockerService(
            journal_path=self.journal,
            config=config or self.config,
            validate_username=validate,
            record_username=self.recorded.append,
            now=now if now is not None else time.time,
        )

    def journal_lines(self):
        if not self.journal.is_file():
            return []
        return [json.loads(line) for line in self.journal.read_text(encoding="utf-8").splitlines() if line.strip()]


class LockerConfigTests(unittest.TestCase):
    def test_config_defaults_and_demo_mode(self):
        config = LockerConfig.load(Path("Z:/definitely/not/here/locker_config.json"))
        self.assertEqual(config.ogads_api_key, "")
        self.assertEqual(config.offers_endpoint, "https://appcomplete.org/api/v2")
        self.assertEqual(config.site_url, "http://127.0.0.1:8080/")
        self.assertEqual(config.offers_required, 1)
        self.assertEqual(config.offer_limit, 0)
        self.assertEqual(config.ctype, "auto")
        self.assertEqual(config.postback_token, "")
        self.assertEqual(config.postback_sid_param, "aff_sub4")
        self.assertEqual(config.postback_offer_param, "offer_id")
        self.assertEqual(config.postback_ip_param, "ip")
        self.assertTrue(config.strict_ip_match)
        self.assertEqual(config.recheck_ms, 4000)
        self.assertEqual(config.session_ttl_minutes, 120)
        self.assertTrue(config.demo_mode)

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "locker_config.json"
            path.write_text(json.dumps({"ogads_api_key": "k"}), encoding="utf-8")
            keyed = LockerConfig.load(path)
            self.assertFalse(keyed.demo_mode)
            self.assertEqual(keyed.offers_required, 1)

            path.write_text(json.dumps({"ogads_api_key": "k2", "offers_required": "nonsense"}), encoding="utf-8")
            bad_field = LockerConfig.load(path)
            self.assertEqual(bad_field.offers_required, 1)

            path.write_text("{not json", encoding="utf-8")
            broken = LockerConfig.load(path)
            self.assertTrue(broken.demo_mode)
            self.assertEqual(broken.offers_endpoint, "https://appcomplete.org/api/v2")

    def test_config_env_override(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "locker_config.json"
            path.write_text(json.dumps({"ogads_api_key": "from-file"}), encoding="utf-8")
            with mock.patch.dict(os.environ, {"OGADS_API_KEY": "envkey"}):
                config = LockerConfig.load(path)
            self.assertEqual(config.ogads_api_key, "envkey")
            self.assertFalse(config.demo_mode)

    def test_config_load_tolerates_utf8_bom(self):
        # PowerShell 5.1 / Notepad on Windows commonly save JSON as UTF-8 with BOM.
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "locker_config.json"
            payload = json.dumps({"ogads_api_key": "bom-key", "offers_required": 2})
            path.write_bytes(b"\xef\xbb\xbf" + payload.encode("utf-8"))
            config = LockerConfig.load(path)
            self.assertEqual(config.ogads_api_key, "bom-key")
            self.assertEqual(config.offers_required, 2)
            self.assertFalse(config.demo_mode)


class LockerServiceSessionTests(LockerTestCase):
    def test_create_session_valid(self):
        service = self.make_service()
        result = service.create_session("alice", "1.2.3.4", "TestUA/1.0")
        self.assertRegex(result["sid"], r"^[0-9a-f]{32}$")
        self.assertEqual(result["username"], "alice")
        self.assertEqual(result["offers_required"], 1)
        self.assertEqual(result["recheck_ms"], 4000)
        self.assertTrue(result["demo"])

        second = service.create_session("bob", "1.2.3.4", "TestUA/1.0")
        self.assertNotEqual(result["sid"], second["sid"])

        self.assertEqual(self.recorded, ["alice", "bob"])
        events = self.journal_lines()
        self.assertEqual([e["type"] for e in events], ["session", "session"])
        self.assertEqual(events[0]["session"], result["sid"])
        self.assertEqual(events[0]["username"], "alice")

        payload, code = service.status(result["sid"])
        self.assertEqual(code, 200)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["status"], "pending")
        self.assertFalse(payload["complete"])
        self.assertEqual(payload["completed_count"], 0)
        self.assertEqual(payload["offers_required"], 1)
        self.assertEqual(payload["username"], "alice")

    def test_create_session_invalid_username(self):
        service = self.make_service()
        for bad in ["   ", "x" * 65, None, 42]:
            with self.assertRaises(ValueError):
                service.create_session(bad, "1.2.3.4", "TestUA/1.0")
        self.assertEqual(self.recorded, [])
        self.assertEqual(self.journal_lines(), [])

    def test_unknown_session_status_is_404(self):
        service = self.make_service()
        payload, code = service.status("nope")
        self.assertEqual(code, 404)
        self.assertFalse(payload["ok"])
        self.assertIn("error", payload)

    def test_ttl_expiry(self):
        now = [1000.0]
        config = LockerConfig(session_ttl_minutes=1)
        service = self.make_service(config=config, now=lambda: now[0])
        result = service.create_session("alice", "1.2.3.4", "TestUA/1.0")
        now[0] = 1000.0 + 61 * 60
        payload, code = service.status(result["sid"])
        self.assertEqual(code, 200)
        self.assertEqual(payload["status"], "expired")
        self.assertFalse(payload["complete"])

    def test_journal_replay_restores_sessions(self):
        first = self.make_service()
        result = first.create_session("alice", "1.2.3.4", "TestUA/1.0")

        second = self.make_service()
        payload, code = second.status(result["sid"])
        self.assertEqual(code, 200)
        self.assertEqual(payload["status"], "pending")
        self.assertEqual(payload["username"], "alice")

    def test_journal_prune_drops_events_older_than_24h(self):
        now = [1_800_000_000.0]
        old_line = json.dumps({
            "ts": "2020-01-01T00:00:00Z",
            "at": now[0] - 25 * 3600,
            "type": "session",
            "session": "old-sid-123",
            "username": "olduser",
        })
        self.journal.parent.mkdir(parents=True, exist_ok=True)
        self.journal.write_text(old_line + "\n", encoding="utf-8")

        service = self.make_service(now=lambda: now[0])
        result = service.create_session("fresh", "1.2.3.4", "TestUA/1.0")

        self.assertEqual(service.status("old-sid-123")[1], 404)
        self.assertEqual(service.status(result["sid"])[1], 200)

        lines = self.journal_lines()
        self.assertTrue(all(e["session"] != "old-sid-123" for e in lines))
        self.assertGreaterEqual(len(lines), 1)


OFFERS = [
    {"id": "o1", "name": "Offer One", "description": "Do one.", "image_url": None, "tracking_url": "https://trk.example/1"},
    {"id": "o2", "name": "Offer Two", "description": "Do two.", "image_url": None, "tracking_url": "https://trk.example/2"},
]


class LockerClickPostbackTests(LockerTestCase):
    def pending_session(self, service, username="alice", ip="1.2.3.4"):
        result = service.create_session(username, ip, "TestUA/1.0")
        sid = result["sid"]
        self.assertTrue(service.set_offers(sid, OFFERS))
        return sid

    def test_click_registers_idempotently_and_redirects(self):
        service = self.make_service()
        sid = self.pending_session(service)

        url, code = service.click(sid, "o1")
        self.assertEqual(code, 302)
        self.assertEqual(url, f"/demo/offer?session={sid}&offer_id=o1")

        url, code = service.click(sid, "o1")
        self.assertEqual(code, 302)
        self.assertEqual(url, f"/demo/offer?session={sid}&offer_id=o1")

        clicks = [e for e in self.journal_lines() if e["type"] == "click" and e.get("offer_id") == "o1"]
        self.assertEqual(len(clicks), 1)

    def test_click_unknown_offer_or_session_is_404(self):
        service = self.make_service()
        sid = self.pending_session(service)
        self.assertEqual(service.click(sid, "nope"), (None, 404))
        self.assertEqual(service.click("ghost", "o1"), (None, 404))

    def test_click_expired_session_is_410(self):
        now = [1000.0]
        config = LockerConfig(session_ttl_minutes=1)
        service = self.make_service(config=config, now=lambda: now[0])
        sid = self.pending_session(service)
        now[0] = 1000.0 + 61 * 60
        self.assertEqual(service.click(sid, "o1"), (None, 410))

    def test_click_rejects_non_http_tracking_url(self):
        config = LockerConfig(ogads_api_key="live-key")
        service = self.make_service(config=config)
        sid = service.create_session("alice", "1.2.3.4", "TestUA/1.0")["sid"]
        self.assertTrue(service.set_offers(sid, [
            {"id": "good", "name": "Good", "description": "g", "image_url": None, "tracking_url": "https://trk.example/good"},
            {"id": "bad", "name": "Bad", "description": "b", "image_url": None, "tracking_url": "javascript:alert(1)"},
        ]))
        url, code = service.click(sid, "good")
        self.assertEqual((url, code), ("https://trk.example/good", 302))
        self.assertEqual(service.click(sid, "bad"), (None, 400))

    def test_postback_completes_click(self):
        service = self.make_service()
        sid = self.pending_session(service)
        service.click(sid, "o1")

        payload, code = service.postback({"aff_sub4": sid, "offer_id": "o1", "ip": "1.2.3.4"})
        self.assertEqual(code, 200)
        self.assertTrue(payload["complete"])

        status_payload, _ = service.status(sid)
        self.assertEqual(status_payload["status"], "completed")
        self.assertTrue(status_payload["complete"])
        self.assertEqual(status_payload["completed_count"], 1)

        conversions = [e for e in self.journal_lines() if e["type"] == "conversion"]
        self.assertEqual(len(conversions), 1)
        self.assertEqual(conversions[0]["session"], sid)
        self.assertEqual(conversions[0]["offer_id"], "o1")
        self.assertEqual(conversions[0]["raw_postback"]["ip"], "1.2.3.4")
        self.assertEqual([e["type"] for e in self.journal_lines()].count("unlock"), 1)

    def test_postback_token_required_when_configured(self):
        config = LockerConfig(postback_token="s3cret")
        service = self.make_service(config=config)
        sid = self.pending_session(service)
        service.click(sid, "o1")

        for bad in [{}, {"token": "wrong"}, {"aff_sub4": sid, "offer_id": "o1", "ip": "1.2.3.4", "token": "nope"}]:
            payload, code = service.postback(bad)
            self.assertEqual(code, 403)

        payload, code = service.status(sid)
        self.assertEqual(payload["status"], "pending")

        payload, code = service.postback({"aff_sub4": sid, "offer_id": "o1", "ip": "1.2.3.4", "token": "s3cret"})
        self.assertEqual(code, 200)
        self.assertTrue(payload["complete"])

    def test_postback_strict_ip_mismatch_is_404(self):
        service = self.make_service()
        sid = self.pending_session(service)
        service.click(sid, "o1")

        payload, code = service.postback({"aff_sub4": sid, "offer_id": "o1", "ip": "9.9.9.9"})
        self.assertEqual(code, 404)
        payload, _ = service.status(sid)
        self.assertEqual(payload["status"], "pending")

        relaxed_service = self.make_service(config=LockerConfig(strict_ip_match=False))
        relaxed_sid = self.pending_session(relaxed_service)
        relaxed_service.click(relaxed_sid, "o1")
        payload, code = relaxed_service.postback({"aff_sub4": relaxed_sid, "offer_id": "o1", "ip": "9.9.9.9"})
        self.assertEqual(code, 200)
        self.assertTrue(payload["complete"])

    def test_duplicate_postback_is_idempotent(self):
        service = self.make_service()
        sid = self.pending_session(service)
        service.click(sid, "o1")
        params = {"aff_sub4": sid, "offer_id": "o1", "ip": "1.2.3.4"}

        first, code = service.postback(dict(params))
        self.assertEqual(code, 200)
        second, code = service.postback(dict(params))
        self.assertEqual(code, 200)
        self.assertTrue(second["complete"])

        payload, _ = service.status(sid)
        self.assertEqual(payload["completed_count"], 1)
        events = self.journal_lines()
        self.assertEqual([e["type"] for e in events].count("conversion"), 1)
        self.assertEqual([e["type"] for e in events].count("unlock"), 1)

    def test_offers_required_two(self):
        config = LockerConfig(offers_required=2)
        service = self.make_service(config=config)
        sid = self.pending_session(service)
        service.click(sid, "o1")
        service.click(sid, "o2")

        payload, _ = service.postback({"aff_sub4": sid, "offer_id": "o1", "ip": "1.2.3.4"})
        self.assertFalse(payload["complete"])
        mid, _ = service.status(sid)
        self.assertEqual(mid["status"], "pending")
        self.assertEqual(mid["completed_count"], 1)

        payload, _ = service.postback({"aff_sub4": sid, "offer_id": "o2", "ip": "1.2.3.4"})
        self.assertTrue(payload["complete"])
        events = self.journal_lines()
        self.assertEqual([e["type"] for e in events].count("unlock"), 1)

    def test_postback_unknown_session_is_404_and_journals_raw(self):
        service = self.make_service()
        payload, code = service.postback({"aff_sub4": "ghost", "offer_id": "o1", "ip": "8.8.8.8"})
        self.assertEqual(code, 404)
        misses = [e for e in self.journal_lines() if e["type"] == "postback_miss"]
        self.assertEqual(len(misses), 1)
        self.assertEqual(misses[0]["raw_postback"]["aff_sub4"], "ghost")

        sid = self.pending_session(service)
        service.click(sid, "o1")
        payload, code = service.postback({"aff_sub4": sid, "offer_id": "never-clicked", "ip": "1.2.3.4"})
        self.assertEqual(code, 404)
        self.assertEqual(len([e for e in self.journal_lines() if e["type"] == "postback_miss"]), 2)

    def test_demo_complete_live_mode_is_403(self):
        config = LockerConfig(ogads_api_key="live-key")
        service = self.make_service(config=config)
        sid = service.create_session("alice", "1.2.3.4", "TestUA/1.0")["sid"]
        self.assertTrue(service.set_offers(sid, OFFERS))
        service.click(sid, "o1")
        payload, code = service.demo_complete(sid, "o1")
        self.assertEqual(code, 403)

    def test_demo_complete_flows_like_postback(self):
        service = self.make_service()
        sid = self.pending_session(service)
        service.click(sid, "o1")

        payload, code = service.demo_complete(sid, "o1")
        self.assertEqual(code, 200)
        self.assertTrue(payload["ok"])
        self.assertTrue(payload["complete"])

        status_payload, _ = service.status(sid)
        self.assertEqual(status_payload["status"], "completed")

    def test_journal_replay_restores_completed_state(self):
        first = self.make_service()
        sid = self.pending_session(first)
        first.click(sid, "o1")
        first.postback({"aff_sub4": sid, "offer_id": "o1", "ip": "1.2.3.4"})

        second = self.make_service()
        payload, code = second.status(sid)
        self.assertEqual(code, 200)
        self.assertTrue(payload["complete"])
        self.assertEqual(payload["status"], "completed")
        self.assertEqual(payload["completed_count"], 1)


class FakeResponse:
    def __init__(self, body):
        self._body = body if isinstance(body, bytes) else body.encode("utf-8")

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class FakeUrlopen:
    def __init__(self, body=None, error=None):
        self.body = body
        self.error = error
        self.captured = {}

    def __call__(self, request, timeout=None):
        from urllib.parse import parse_qs, urlparse

        parsed = urlparse(request.full_url)
        self.captured = {
            "base": parsed.scheme + "://" + parsed.netloc + parsed.path,
            "params": parse_qs(parsed.query),
            "headers": dict(request.header_items()),
            "timeout": timeout,
        }
        if self.error is not None:
            raise self.error
        return FakeResponse(self.body)


class FakeClient:
    def __init__(self, offers=None, error=None):
        self.offers = offers or []
        self.error = error
        self.calls = []

    def fetch(self, *, ip, user_agent, lang, aff_sub4, aff_sub5):
        self.calls.append({"ip": ip, "user_agent": user_agent, "lang": lang, "aff_sub4": aff_sub4, "aff_sub5": aff_sub5})
        if self.error is not None:
            raise self.error
        return self.offers


LIVE_OFFERS = [
    {"id": "7", "name": "Game", "description": "Play", "image_url": "https://img/x.png", "tracking_url": "https://trk/x"},
]


class OgadsClientTests(LockerTestCase):
    def test_client_builds_request_and_maps_fields(self):
        fake = FakeUrlopen(body=json.dumps({
            "success": True,
            "offers": [
                {"offerid": 7, "name_short": "Game", "adcopy": "Play", "picture": "https://img/x.png", "link": "https://trk/x"},
                {"offerid": 8, "name_short": "Bad", "adcopy": "b", "picture": None, "link": "javascript:alert(1)"},
            ],
        }))
        config = LockerConfig(ogads_api_key="testkey")
        client = OgadsClient(config, urlopen=fake)
        offers = client.fetch(ip="1.2.3.4", user_agent="Mozilla/5.0 Windows", lang="en-US", aff_sub4="s1", aff_sub5="alice")

        self.assertEqual(len(offers), 1)
        self.assertEqual(offers[0], {
            "id": "7",
            "name": "Game",
            "description": "Play",
            "image_url": "https://img/x.png",
            "tracking_url": "https://trk/x",
        })

        self.assertEqual(fake.captured["base"], "https://appcomplete.org/api/v2")
        params = fake.captured["params"]
        self.assertEqual(params["ip"], ["1.2.3.4"])
        self.assertEqual(params["user_agent"], ["Mozilla/5.0 Windows"])
        self.assertEqual(params["aff_sub4"], ["s1"])
        self.assertEqual(params["aff_sub5"], ["alice"])
        self.assertEqual(params["lang"], ["en-US"])
        self.assertEqual(params["site"], ["http://127.0.0.1:8080/"])
        self.assertNotIn("ctype", params)
        self.assertNotIn("max", params)
        self.assertIn(("Authorization", "Bearer testkey"), list(fake.captured["headers"].items()))
        self.assertEqual(fake.captured["timeout"], 15)

    def test_client_ctype_auto_mobile_vs_desktop(self):
        config = LockerConfig(ogads_api_key="testkey")
        fake = FakeUrlopen(body=json.dumps({"success": True, "offers": []}))
        client = OgadsClient(config, urlopen=fake)
        client.fetch(ip="1.2.3.4", user_agent="Mozilla/5.0 (Linux; Android 10; K) Mobile Safari", lang="en", aff_sub4="s", aff_sub5="u")
        self.assertEqual(fake.captured["params"]["ctype"], ["1"])

        fake2 = FakeUrlopen(body=json.dumps({"success": True, "offers": []}))
        client2 = OgadsClient(config, urlopen=fake2)
        client2.fetch(ip="1.2.3.4", user_agent="Mozilla/5.0 Windows NT", lang="en", aff_sub4="s", aff_sub5="u")
        self.assertNotIn("ctype", fake2.captured["params"])

    def test_client_error_paths(self):
        config = LockerConfig(ogads_api_key="testkey")

        raising = OgadsClient(config, urlopen=FakeUrlopen(error=RuntimeError("net down")))
        with self.assertRaises(OgadsError):
            raising.fetch(ip="1", user_agent="UA", lang="en", aff_sub4="s", aff_sub5="u")

        rejected = OgadsClient(config, urlopen=FakeUrlopen(body=json.dumps({"success": False, "error": "no offers"})))
        with self.assertRaises(OgadsError):
            rejected.fetch(ip="1", user_agent="UA", lang="en", aff_sub4="s", aff_sub5="u")

        garbage = OgadsClient(config, urlopen=FakeUrlopen(body="not json"))
        with self.assertRaises(OgadsError):
            garbage.fetch(ip="1", user_agent="UA", lang="en", aff_sub4="s", aff_sub5="u")

    def test_client_offer_limit_sent_when_configured(self):
        config = LockerConfig(ogads_api_key="testkey", offer_limit=5)
        fake = FakeUrlopen(body=json.dumps({"success": True, "offers": []}))
        client = OgadsClient(config, urlopen=fake)
        client.fetch(ip="1", user_agent="UA", lang="en", aff_sub4="s", aff_sub5="u")
        self.assertEqual(fake.captured["params"]["max"], ["5"])

        no_limit = OgadsClient(LockerConfig(ogads_api_key="testkey"), urlopen=FakeUrlopen(body=json.dumps({"success": True, "offers": []})))
        no_limit.fetch(ip="1", user_agent="UA", lang="en", aff_sub4="s", aff_sub5="u")
        self.assertNotIn("max", no_limit._urlopen.captured["params"])


class GetOffersTests(LockerTestCase):
    def make_configured_service(self, config, client=None, now=None):
        return LockerService(
            journal_path=self.journal,
            config=config,
            validate_username=validate,
            record_username=self.recorded.append,
            now=now if now is not None else time.time,
            ogads_client=client,
        )

    def test_get_offers_demo_returns_fixture_and_strips_tracking(self):
        service = self.make_service()
        sid = service.create_session("alice", "1.2.3.4", "TestUA/1.0")["sid"]

        payload, code = service.get_offers(sid, ip="1.2.3.4", user_agent="TestUA/1.0", lang="en-US")
        self.assertEqual(code, 200)
        self.assertTrue(payload["ok"])
        self.assertTrue(payload["demo"])
        offers = payload["offers"]
        self.assertEqual(len(offers), 4)
        self.assertEqual([o["id"] for o in offers], ["demo-1", "demo-2", "demo-3", "demo-4"])
        for offer in offers:
            self.assertEqual(set(offer.keys()), {"id", "name", "description", "image_url"})
            self.assertIsNone(offer["image_url"])

        url, code = service.click(sid, "demo-1")
        self.assertEqual(code, 302)
        self.assertEqual(url, f"/demo/offer?session={sid}&offer_id=demo-1")

    def test_get_offers_unknown_and_expired(self):
        service = self.make_service()
        payload, code = service.get_offers("ghost", ip="1", user_agent="UA", lang="en")
        self.assertEqual(code, 404)

        now = [1000.0]
        service = self.make_service(config=LockerConfig(session_ttl_minutes=1), now=lambda: now[0])
        sid = service.create_session("alice", "1.2.3.4", "UA")["sid"]
        now[0] = 1000.0 + 61 * 60
        payload, code = service.get_offers(sid, ip="1.2.3.4", user_agent="UA", lang="en")
        self.assertEqual(code, 410)

    def test_get_offers_live_maps_and_caches(self):
        fake = FakeClient(offers=[dict(LIVE_OFFERS[0])])
        config = LockerConfig(ogads_api_key="live-key")
        service = self.make_configured_service(config, client=fake)
        sid = service.create_session("alice", "5.6.7.8", "TestUA/1.0")["sid"]

        payload, code = service.get_offers(sid, ip="5.6.7.8", user_agent="TestUA/1.0", lang="en-US")
        self.assertEqual(code, 200)
        self.assertFalse(payload["demo"])
        self.assertEqual(len(payload["offers"]), 1)
        self.assertEqual(set(payload["offers"][0].keys()), {"id", "name", "description", "image_url"})

        self.assertEqual(len(fake.calls), 1)
        self.assertEqual(fake.calls[0]["aff_sub4"], sid)
        self.assertEqual(fake.calls[0]["aff_sub5"], "alice")

        url, code = service.click(sid, "7")
        self.assertEqual((url, code), ("https://trk/x", 302))

    def test_get_offers_live_error_is_502(self):
        fake = FakeClient(error=OgadsError("boom"))
        config = LockerConfig(ogads_api_key="live-key")
        service = self.make_configured_service(config, client=fake)
        sid = service.create_session("alice", "5.6.7.8", "TestUA/1.0")["sid"]

        payload, code = service.get_offers(sid, ip="5.6.7.8", user_agent="TestUA/1.0", lang="en-US")
        self.assertEqual(code, 502)
        self.assertEqual(payload, {"ok": False, "error": "couldn't load offers"})


if __name__ == "__main__":
    unittest.main()
