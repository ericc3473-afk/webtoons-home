"""OGAds-backed content locker: config, session store, journal, offers client.

The session id doubles as the OGAds aff_sub4 tracking value; the username is
sent as aff_sub5. Conversions arrive as server postbacks and are matched
against recorded clicks. An empty/missing API key means demo mode: fixture
offers and a simulated postback, fully offline.
"""

from __future__ import annotations

import json
import os
import re
import threading
import time
import urllib.parse
import urllib.request
import uuid
from pathlib import Path
from typing import Callable

DEFAULT_OFFERS_ENDPOINT = "https://appcomplete.org/api/v2"
DEFAULT_SITE_URL = "http://127.0.0.1:8080/"
JOURNAL_MAX_AGE_S = 24 * 3600
MOBILE_UA_RE = re.compile(r"Mobile|Android|iPhone|iPad|iPod")


def _utc_iso(epoch: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(epoch))


def _is_http_url(value: object) -> bool:
    return isinstance(value, str) and (value.startswith("http://") or value.startswith("https://"))


def client_ip(headers, fallback: str) -> str:
    """First X-Forwarded-For hop when present, else the socket peer address."""
    value = None
    if headers is not None:
        getter = getattr(headers, "get", None)
        if callable(getter):
            value = getter("X-Forwarded-For")
        if value is None:
            try:
                items = headers.items()
            except AttributeError:
                items = ()
            for key, item in items:
                if isinstance(key, str) and key.lower() == "x-forwarded-for":
                    value = item
                    break
    if isinstance(value, str):
        first = value.split(",", 1)[0].strip()
        if first:
            return first
    return fallback


class OgadsError(Exception):
    """The OGAds offers request failed or returned a rejection."""


class OgadsClient:
    """Live offers via the OGAds Offer API. Never goes through Tor."""

    def __init__(self, config: LockerConfig, urlopen=None):
        self.config = config
        self._urlopen = urlopen

    def fetch(self, *, ip: str, user_agent: str, lang: str, aff_sub4: str, aff_sub5: str) -> list[dict]:
        params = {
            "ip": ip,
            "user_agent": user_agent,
            "lang": lang,
            "site": self.config.site_url,
            "aff_sub4": aff_sub4,
            "aff_sub5": aff_sub5,
        }
        ctype = self.config.ctype
        if ctype == "auto":
            if user_agent and MOBILE_UA_RE.search(user_agent):
                params["ctype"] = "1"
        elif ctype:
            params["ctype"] = str(ctype)
        if self.config.offer_limit > 0:
            params["max"] = str(self.config.offer_limit)
        url = f"{self.config.offers_endpoint}?{urllib.parse.urlencode(params)}"
        request = urllib.request.Request(url, headers={"Authorization": f"Bearer {self.config.ogads_api_key}"})
        urlopen = self._urlopen or urllib.request.urlopen
        try:
            with urlopen(request, timeout=15) as response:
                body = response.read()
        except Exception as exc:  # noqa: BLE001 - any transport failure
            raise OgadsError(f"{type(exc).__name__}: {exc}") from exc
        try:
            data = json.loads(body.decode("utf-8"))
        except (ValueError, UnicodeDecodeError) as exc:
            raise OgadsError("invalid offers response") from exc
        if not isinstance(data, dict) or not data.get("success"):
            reason = data.get("error") if isinstance(data, dict) else None
            raise OgadsError(reason if isinstance(reason, str) and reason else "offers request rejected")
        offers = []
        for raw in data.get("offers") or []:
            if not isinstance(raw, dict) or not _is_http_url(raw.get("link")):
                continue
            picture = raw.get("picture")
            offers.append(
                {
                    "id": str(raw.get("offerid")),
                    "name": raw.get("name_short") or "",
                    "description": raw.get("adcopy") or "",
                    "image_url": picture if isinstance(picture, str) and picture else None,
                    "tracking_url": raw["link"],
                }
            )
        return offers


DEMO_OFFERS = [
    {"id": "demo-1", "name": "Puzzle Quest", "description": "Install, open and finish the tutorial to unlock.", "image_url": None, "tracking_url": None},
    {"id": "demo-2", "name": "Coin Rush", "description": "Reach level 5 to unlock.", "image_url": None, "tracking_url": None},
    {"id": "demo-3", "name": "Word Villas", "description": "Play 2 quick games to unlock.", "image_url": None, "tracking_url": None},
    {"id": "demo-4", "name": "Spin Master", "description": "Open the app once to unlock.", "image_url": None, "tracking_url": None},
]


class LockerConfig:
    """Locker settings. Missing/invalid file or key => demo mode."""

    def __init__(
        self,
        *,
        ogads_api_key: str = "",
        offers_endpoint: str = DEFAULT_OFFERS_ENDPOINT,
        site_url: str = DEFAULT_SITE_URL,
        offers_required: int = 1,
        offer_limit: int = 0,
        ctype: str = "auto",
        postback_token: str = "",
        postback_sid_param: str = "aff_sub4",
        postback_offer_param: str = "offer_id",
        postback_ip_param: str = "ip",
        strict_ip_match: bool = True,
        recheck_ms: int = 4000,
        session_ttl_minutes: int = 120,
    ):
        self.ogads_api_key = ogads_api_key
        self.offers_endpoint = offers_endpoint
        self.site_url = site_url
        self.offers_required = max(1, offers_required)
        self.offer_limit = max(0, offer_limit)
        self.ctype = ctype
        self.postback_token = postback_token
        self.postback_sid_param = postback_sid_param
        self.postback_offer_param = postback_offer_param
        self.postback_ip_param = postback_ip_param
        self.strict_ip_match = strict_ip_match
        self.recheck_ms = max(250, recheck_ms)
        self.session_ttl_minutes = max(1, session_ttl_minutes)

    @property
    def demo_mode(self) -> bool:
        return not self.ogads_api_key

    @classmethod
    def load(cls, path: Path | None) -> "LockerConfig":
        data: dict = {}
        if path is not None:
            try:
                # utf-8-sig: Windows PowerShell 5.1 / Notepad save JSON with a BOM.
                loaded = json.loads(Path(path).read_text(encoding="utf-8-sig"))
                if isinstance(loaded, dict):
                    data = loaded
            except (OSError, ValueError):
                data = {}
        string_fields = {
            "ogads_api_key": "",
            "offers_endpoint": DEFAULT_OFFERS_ENDPOINT,
            "site_url": DEFAULT_SITE_URL,
            "ctype": "auto",
            "postback_token": "",
            "postback_sid_param": "aff_sub4",
            "postback_offer_param": "offer_id",
            "postback_ip_param": "ip",
        }
        kwargs: dict = {}
        for field, default in string_fields.items():
            value = data.get(field)
            kwargs[field] = value if isinstance(value, str) and value else default
        int_fields = {"offers_required": 1, "offer_limit": 0, "recheck_ms": 4000, "session_ttl_minutes": 120}
        for field, default in int_fields.items():
            value = data.get(field)
            kwargs[field] = value if isinstance(value, int) and not isinstance(value, bool) else default
        strict = data.get("strict_ip_match")
        kwargs["strict_ip_match"] = strict if isinstance(strict, bool) else True
        env_key = os.environ.get("OGADS_API_KEY")
        if env_key:
            kwargs["ogads_api_key"] = env_key
        return cls(**kwargs)


class LockerService:
    """Session store with append-only journal replay; thread-safe."""

    def __init__(
        self,
        *,
        journal_path: Path,
        config: LockerConfig,
        validate_username: Callable[[object], str | None],
        record_username: Callable[[str], None],
        now: Callable[[], float] = time.time,
        ogads_client: "OgadsClient | None" = None,
    ):
        self.journal_path = Path(journal_path)
        self.config = config
        self._validate_username = validate_username
        self._record_username = record_username
        self._now = now
        self._ogads_client = ogads_client
        self._lock = threading.Lock()
        self._sessions: dict[str, dict] = {}
        self._replay_journal()

    # -- journal ---------------------------------------------------------

    def _read_journal_events(self) -> list[dict]:
        try:
            raw = self.journal_path.read_text(encoding="utf-8")
        except OSError:
            return []
        events = []
        for line in raw.splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if isinstance(event, dict) and isinstance(event.get("type"), str):
                events.append(event)
        return events

    def _replay_journal(self) -> None:
        now = self._now()
        kept: list[dict] = []
        dropped = 0
        for event in self._read_journal_events():
            at = event.get("at")
            if not isinstance(at, (int, float)) or at < now - JOURNAL_MAX_AGE_S:
                dropped += 1
                continue
            self._apply_event(event)
            kept.append(event)
        if dropped and kept:
            self._write_journal_all(kept)
        elif dropped:
            # Everything aged out; empty the file.
            try:
                self.journal_path.parent.mkdir(parents=True, exist_ok=True)
                self.journal_path.write_text("", encoding="utf-8")
            except OSError:
                pass

    def _write_journal_all(self, events: list[dict]) -> None:
        try:
            self.journal_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.journal_path.with_name(f"{self.journal_path.name}.{uuid.uuid4().hex[:8]}.tmp")
            tmp.write_text(
                "".join(json.dumps(event, ensure_ascii=False) + "\n" for event in events),
                encoding="utf-8",
            )
            os.replace(tmp, self.journal_path)
        except OSError:
            pass

    def _journal(self, event_type: str, **fields) -> None:
        # Caller holds self._lock; ordering with replay is single-threaded
        # per construction because __init__ runs before the server accepts.
        event = {"ts": _utc_iso(self._now()), "at": self._now(), "type": event_type}
        event.update(fields)
        try:
            self.journal_path.parent.mkdir(parents=True, exist_ok=True)
            with self.journal_path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(event, ensure_ascii=False) + "\n")
        except OSError:
            pass

    def _apply_event(self, event: dict) -> None:
        etype = event["type"]
        if etype == "session":
            sid = event.get("session")
            if not isinstance(sid, str) or not sid:
                return
            at = event.get("at") if isinstance(event.get("at"), (int, float)) else 0.0
            self._sessions[sid] = {
                "sid": sid,
                "username": event.get("username", ""),
                "ip": event.get("ip", ""),
                "user_agent": event.get("user_agent", ""),
                "created_at": at,
                "updated_at": at,
                "offers_required": int(event.get("offers_required") or self.config.offers_required),
                "status": "pending",
                "offers": {},
                "clicks": {},
            }
            return
        sid = event.get("session")
        session = self._sessions.get(sid) if isinstance(sid, str) else None
        if session is None:
            return
        at = event.get("at") if isinstance(event.get("at"), (int, float)) else 0.0
        if at > session["updated_at"]:
            session["updated_at"] = at
        if etype == "click":
            offer_id = str(event.get("offer_id"))
            session["clicks"].setdefault(offer_id, {"clicked_at": at, "completed_at": None})
        elif etype == "conversion":
            offer_id = str(event.get("offer_id"))
            click = session["clicks"].get(offer_id)
            if click is not None:
                click["completed_at"] = at
        elif etype == "unlock":
            session["status"] = "completed"
        # postback_miss events are observability only; no state to restore.

    # -- sessions --------------------------------------------------------

    def _ttl_seconds(self) -> float:
        return self.config.session_ttl_minutes * 60.0

    def _expired(self, session: dict) -> bool:
        return session["status"] == "pending" and (self._now() - session["updated_at"]) > self._ttl_seconds()

    def get_session(self, sid: str) -> dict | None:
        with self._lock:
            session = self._sessions.get(sid)
            if session is None:
                return None
            if self._expired(session):
                self._sessions.pop(sid, None)
                return None
            return session

    def create_session(self, username: str, ip: str, user_agent: str) -> dict:
        valid = self._validate_username(username)
        if valid is None:
            raise ValueError("invalid username")
        sid = uuid.uuid4().hex
        now = self._now()
        with self._lock:
            session = {
                "sid": sid,
                "username": valid,
                "ip": ip,
                "user_agent": user_agent,
                "created_at": now,
                "updated_at": now,
                "offers_required": self.config.offers_required,
                "status": "pending",
                "offers": {},
                "clicks": {},
            }
            self._sessions[sid] = session
            self._journal(
                "session",
                session=sid,
                username=valid,
                ip=ip,
                user_agent=user_agent,
                offers_required=self.config.offers_required,
            )
        self._record_username(valid)
        return {
            "sid": sid,
            "username": valid,
            "offers_required": self.config.offers_required,
            "recheck_ms": self.config.recheck_ms,
            "demo": self.config.demo_mode,
        }

    def _completed_count(self, session: dict) -> int:
        return sum(1 for click in session["clicks"].values() if click.get("completed_at") is not None)

    def status(self, sid: str) -> tuple[dict, int]:
        with self._lock:
            session = self._sessions.get(sid)
            if session is None:
                return {"ok": False, "error": "unknown session"}, 404
            if self._expired(session):
                self._sessions.pop(sid, None)
                payload = {
                    "ok": True,
                    "status": "expired",
                    "complete": False,
                    "completed_count": self._completed_count(session),
                    "offers_required": session["offers_required"],
                    "username": session["username"],
                }
                return payload, 200
            payload = {
                "ok": True,
                "status": session["status"],
                "complete": session["status"] == "completed",
                "completed_count": self._completed_count(session),
                "offers_required": session["offers_required"],
                "username": session["username"],
            }
            return payload, 200

    # -- offers / clicks ---------------------------------------------------

    def _get_client(self) -> OgadsClient:
        if self._ogads_client is None:
            self._ogads_client = OgadsClient(self.config)
        return self._ogads_client

    @staticmethod
    def _client_offer(offer: dict) -> dict:
        return {
            "id": offer.get("id"),
            "name": offer.get("name"),
            "description": offer.get("description"),
            "image_url": offer.get("image_url"),
        }

    def get_offers(self, sid: str, ip: str, user_agent: str, lang: str) -> tuple[dict, int]:
        with self._lock:
            session = self._sessions.get(sid)
            if session is None:
                return {"ok": False, "error": "unknown session"}, 404
            if self._expired(session):
                self._sessions.pop(sid, None)
                return {"ok": False, "error": "expired"}, 410
            username = session["username"]

        if self.config.demo_mode:
            offers = [dict(offer) for offer in DEMO_OFFERS]
            self.set_offers(sid, offers)
            return {"ok": True, "demo": True, "offers": [self._client_offer(o) for o in offers]}, 200

        try:
            offers = self._get_client().fetch(ip=ip, user_agent=user_agent, lang=lang, aff_sub4=sid, aff_sub5=username)
        except OgadsError:
            return {"ok": False, "error": "couldn't load offers"}, 502
        self.set_offers(sid, offers)
        return {"ok": True, "demo": False, "offers": [self._client_offer(o) for o in offers]}, 200

    def set_offers(self, sid: str, offers: list[dict]) -> bool:
        with self._lock:
            session = self._sessions.get(sid)
            if session is None or self._expired(session):
                return False
            normalized = {}
            for offer in offers:
                if not isinstance(offer, dict) or offer.get("id") is None:
                    continue
                normalized[str(offer["id"])] = dict(offer)
            session["offers"] = normalized
            session["updated_at"] = self._now()
            return True

    def click(self, sid: str, offer_id: str) -> tuple[str | None, int]:
        offer_id = str(offer_id)
        with self._lock:
            session = self._sessions.get(sid)
            if session is None:
                return None, 404
            if self._expired(session):
                self._sessions.pop(sid, None)
                return None, 410
            offer = session["offers"].get(offer_id)
            if offer is None:
                return None, 404
            if self.config.demo_mode:
                redirect = f"/demo/offer?session={sid}&offer_id={offer_id}"
            else:
                tracking = offer.get("tracking_url")
                if not isinstance(tracking, str) or not tracking:
                    return None, 400
                if not (tracking.startswith("http://") or tracking.startswith("https://")):
                    return None, 400
                if "\r" in tracking or "\n" in tracking:
                    return None, 400
                redirect = tracking
            if offer_id not in session["clicks"]:
                session["clicks"][offer_id] = {"clicked_at": self._now(), "completed_at": None}
                session["updated_at"] = self._now()
                self._journal("click", session=sid, offer_id=offer_id, ip=session["ip"])
            return redirect, 302

    # -- completion ----------------------------------------------------------

    def _complete_click_locked(self, session: dict, offer_id: str, ip: str, raw: dict) -> tuple[dict, int]:
        # Caller holds self._lock.
        click = session["clicks"].get(offer_id)
        if click is None:
            return {"ok": False, "error": "no matching click"}, 404
        if click.get("completed_at") is not None:
            # Duplicate postback: idempotent, never re-counted.
            complete = session["status"] == "completed" or self._completed_count(session) >= session["offers_required"]
            return {"complete": complete}, 200
        if self.config.strict_ip_match and ip != session["ip"]:
            return {"ok": False, "error": "ip mismatch"}, 404
        now = self._now()
        click["completed_at"] = now
        session["updated_at"] = now
        self._journal("conversion", session=session["sid"], offer_id=offer_id, ip=ip, raw_postback=raw)
        if session["status"] == "pending" and self._completed_count(session) >= session["offers_required"]:
            session["status"] = "completed"
            self._journal("unlock", session=session["sid"], username=session["username"])
        return {"complete": session["status"] == "completed"}, 200

    def postback(self, params: dict) -> tuple[dict, int]:
        flat: dict[str, str] = {}
        for key, value in params.items():
            if isinstance(value, (list, tuple)):
                value = value[0] if value else ""
            if value is None:
                value = ""
            flat[str(key)] = value if isinstance(value, str) else str(value)
        if self.config.postback_token and flat.get("token", "") != self.config.postback_token:
            return {"ok": False, "error": "invalid token"}, 403
        sid = flat.get(self.config.postback_sid_param, "")
        offer_id = flat.get(self.config.postback_offer_param, "")
        ip = flat.get(self.config.postback_ip_param, "")
        with self._lock:
            session = self._sessions.get(sid)
            if session is None:
                self._journal("postback_miss", session=sid or None, raw_postback=flat)
                return {"ok": False, "error": "unknown session"}, 404
            if offer_id not in session["clicks"]:
                self._journal("postback_miss", session=sid, offer_id=offer_id or None, raw_postback=flat)
                return {"ok": False, "error": "no matching click"}, 404
            if self._expired(session):
                self._journal("postback_miss", session=sid, offer_id=offer_id, raw_postback=flat)
                return {"ok": False, "error": "session expired"}, 410
            return self._complete_click_locked(session, offer_id, ip, flat)

    def demo_complete(self, sid: str, offer_id: str) -> tuple[dict, int]:
        if not self.config.demo_mode:
            return {"ok": False, "error": "demo mode disabled"}, 403
        offer_id = str(offer_id)
        with self._lock:
            session = self._sessions.get(sid)
            if session is None:
                return {"ok": False, "error": "unknown session"}, 404
            if offer_id not in session["clicks"]:
                return {"ok": False, "error": "no matching click"}, 404
            if self._expired(session):
                return {"ok": False, "error": "session expired"}, 410
            payload, code = self._complete_click_locked(
                session,
                offer_id,
                session["ip"],
                {"session": sid, "offer_id": offer_id, "demo": True},
            )
            if code == 200:
                payload = {"ok": True, "complete": payload.get("complete", False)}
            return payload, code
