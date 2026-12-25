"""Local HTTP server for the live Webtoons homepage look-alike."""

from __future__ import annotations

import argparse
import atexit
import json
import os
import shutil
import signal
import sys
import tempfile
import threading
import time
import uuid
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Callable
from urllib.parse import parse_qs, urlsplit

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from webtoons_home import scrape_home
from webtoons_home.locker import LockerConfig, LockerService, client_ip
from webtoons_home.media import MediaError, MediaService
from webtoons_home.models import is_allowed_media_url

STATIC_FILES = {
    "styles.css": "text/css; charset=utf-8",
    "app.js": "text/javascript; charset=utf-8",
    "locker.js": "text/javascript; charset=utf-8",
    "demo_offer.html": "text/html; charset=utf-8",
}
PLACEHOLDER_HTML = (
    "<!doctype html><html><body><header id='site-header'></header>"
    "<div id='content-locker-slot'></div></body></html>"
)


class HomeService:
    """Load the normalized homepage with TTL caching, single-flight, and stale fallback."""

    def __init__(
        self,
        cache_dir: Path,
        *,
        ttl: int = 120,
        loader: Callable[[], dict] | None = None,
        now: Callable[[], float] = time.time,
    ):
        self.cache_dir = Path(cache_dir)
        self.cache_path = self.cache_dir / "home.json"
        self.ttl = max(0, int(ttl))
        self.loader = loader
        self._now = now
        self._lock = threading.Lock()
        self._payload: dict | None = None
        self._saved_at: float | None = None
        self._stale = False
        self._last_error: str | None = None

    def _load_disk_locked(self) -> None:
        if self._payload is not None or not self.cache_path.is_file():
            return
        try:
            payload = json.loads(self.cache_path.read_text(encoding="utf-8"))
            if not isinstance(payload, dict):
                return
            self._payload = payload
            self._saved_at = self.cache_path.stat().st_mtime
            self._stale = False
        except (OSError, ValueError, TypeError):
            return

    def _write_disk(self, payload: dict) -> None:
        try:
            self.cache_dir.mkdir(parents=True, exist_ok=True)
            tmp = self.cache_path.with_name(f"home.{uuid.uuid4().hex}.tmp")
            try:
                tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
                os.replace(tmp, self.cache_path)
            finally:
                try:
                    if tmp.exists():
                        tmp.unlink()
                except OSError:
                    pass
        except OSError:
            # Memory cache still serves the fresh payload for this process.
            pass

    def _decorate(self, payload: dict, *, stale: bool, error: str | None = None) -> dict:
        result = dict(payload)
        result["stale"] = bool(stale)
        if error:
            result["error"] = error
        else:
            result.pop("error", None)
        return result

    def get_home(self) -> tuple[dict, int]:
        with self._lock:
            self._load_disk_locked()
            age = None
            if self._payload is not None and self._saved_at is not None:
                age = max(0.0, self._now() - self._saved_at)
            if self._payload is not None and age is not None and age < self.ttl:
                self._stale = False
                self._last_error = None
                return self._decorate(self._payload, stale=False), 200

            if self.loader is None:
                message = "no homepage loader configured"
                if self._payload is not None:
                    self._stale = True
                    self._last_error = message
                    return self._decorate(self._payload, stale=True, error=message), 200
                self._stale = True
                self._last_error = message
                return {"error": message, "stale": True}, 502

            try:
                payload = self.loader()
                if not isinstance(payload, dict):
                    raise ValueError("homepage loader returned invalid payload")
                fresh = dict(payload)
                fresh.pop("stale", None)
                fresh.pop("error", None)
                self._payload = fresh
                self._saved_at = self._now()
                self._stale = False
                self._last_error = None
                self._write_disk(fresh)
                return self._decorate(fresh, stale=False), 200
            except Exception as exc:  # noqa: BLE001 - stale fallback or 502
                message = f"{type(exc).__name__}: {exc}"
                self._stale = True
                self._last_error = message
                if self._payload is not None:
                    return self._decorate(self._payload, stale=True, error=message), 200
                return {"error": message, "stale": True}, 502

    def health(self) -> dict:
        with self._lock:
            self._load_disk_locked()
            age = None
            if self._saved_at is not None:
                age = round(max(0.0, self._now() - self._saved_at), 3)
            count = None
            if isinstance(self._payload, dict):
                stats = self._payload.get("stats")
                if isinstance(stats, dict) and isinstance(stats.get("cards"), int):
                    count = stats["cards"]
            result = {
                "cache_age_s": age,
                "count": count,
                "stale": bool(self._stale),
            }
            if self._last_error:
                result["error"] = self._last_error
            return result


def load_fixture(path: Path) -> dict:
    """Parse a saved homepage HTML file and optional sibling CSS file without network."""
    html_path = Path(path)
    html = html_path.read_text(encoding="utf-8")
    css_path = html_path.with_suffix(".css")
    css_texts = [css_path.read_text(encoding="utf-8")] if css_path.is_file() else []
    return scrape_home.parse_homepage(html, css_texts=css_texts)


class TorManager:
    """Lazily start the existing TorFleet and always stop/remove its runtime dir."""

    def __init__(self, count: int = 2, log: Callable[[str], None] | None = None):
        self.count = max(1, int(count))
        self._log = log or (lambda message: print(message, flush=True))
        self._fleet = None
        self._runtime: Path | None = None
        self._lock = threading.Lock()

    @property
    def active(self) -> bool:
        with self._lock:
            return self._fleet is not None

    def proxies(self) -> list[str]:
        with self._lock:
            if self._fleet is None:
                from tor_pool import TorFleet

                runtime = Path(tempfile.gettempdir()) / f"webtoons_home_tor_{os.getpid()}_{uuid.uuid4().hex[:8]}"
                if runtime.exists():
                    shutil.rmtree(runtime, ignore_errors=True)
                fleet = TorFleet(self.count, base_dir=str(runtime), log=self._log)
                try:
                    fleet.start()
                except Exception:
                    try:
                        fleet.stop()
                    except Exception:  # noqa: BLE001 - best-effort cleanup
                        pass
                    shutil.rmtree(runtime, ignore_errors=True)
                    raise
                self._fleet = fleet
                self._runtime = runtime
            return [instance.socks_url_dns for instance in self._fleet.instances]

    def stop(self) -> None:
        with self._lock:
            fleet = self._fleet
            runtime = self._runtime
            self._fleet = None
            self._runtime = None
        if fleet is not None:
            try:
                fleet.stop()
            except Exception as exc:  # noqa: BLE001 - continue cleanup
                self._log(f"Tor stop warning: {type(exc).__name__}: {exc}")
        if runtime is not None:
            shutil.rmtree(runtime, ignore_errors=True)


class RedeemLog:
    """Append username redemption requests as JSON lines."""

    MAX_USERNAME = 64
    MAX_BODY = 4096

    def __init__(self, path: Path):
        self.path = Path(path)
        self._lock = threading.Lock()

    @classmethod
    def normalize(cls, value: object) -> str | None:
        if not isinstance(value, str):
            return None
        username = value.strip()
        if not username or len(username) > cls.MAX_USERNAME:
            return None
        if any(ord(ch) < 32 or ord(ch) == 127 for ch in username):
            return None
        return username

    def record(self, username: str) -> None:
        entry = {"ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "username": username}
        line = json.dumps(entry, ensure_ascii=False) + "\n"
        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("a", encoding="utf-8") as handle:
                handle.write(line)


@dataclass
class AppState:
    home_service: HomeService
    media_service: MediaService
    static_dir: Path
    redeem_log: RedeemLog
    tor_active: Callable[[], bool] = lambda: False
    locker: LockerService | None = None


class AppHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def _handler_for(state: AppState):
    static_dir = Path(state.static_dir).resolve()

    class Handler(BaseHTTPRequestHandler):
        server_version = "WebtoonsHomeLocal/1.0"

        def log_message(self, fmt, *args):  # keep console output clean
            return

        def _send_bytes(self, status: int, data: bytes, content_type: str, cache_control: str | None = None):
            try:
                self.send_response(status)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(data)))
                self.send_header("X-Content-Type-Options", "nosniff")
                if cache_control:
                    self.send_header("Cache-Control", cache_control)
                self.end_headers()
                self.wfile.write(data)
            except (BrokenPipeError, ConnectionAbortedError, ConnectionResetError):
                # The browser navigated away or cancelled an in-flight image request.
                return

        def _send_json(self, status: int, payload: dict, cache_control: str = "no-store"):
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self._send_bytes(status, body, "application/json; charset=utf-8", cache_control)

        def _send_text(self, status: int, text: str):
            self._send_bytes(status, text.encode("utf-8"), "text/plain; charset=utf-8")

        def _send_locker_disabled(self):
            self._send_json(503, {"ok": False, "error": "locker disabled"})

        @staticmethod
        def _flatten_query(query: str) -> dict:
            return {key: values[0] for key, values in parse_qs(query, keep_blank_values=True).items()}

        def _read_body_limited(self, max_bytes: int):
            raw_length = self.headers.get("Content-Length")
            try:
                length = int(raw_length)
            except (TypeError, ValueError):
                return None, (411, {"ok": False, "error": "Content-Length required"})
            if length <= 0:
                return None, (400, {"ok": False, "error": "Empty request body"})
            if length > max_bytes:
                return None, (413, {"ok": False, "error": "Request body too large"})
            try:
                return self.rfile.read(length), None
            except OSError:
                return None, (400, {"ok": False, "error": "Could not read request body"})

        def do_GET(self):
            parsed = urlsplit(self.path)
            path = parsed.path

            if path == "/":
                index = static_dir / "index.html"
                try:
                    body = index.read_bytes()
                except OSError:
                    body = PLACEHOLDER_HTML.encode("utf-8")
                self._send_bytes(200, body, "text/html; charset=utf-8", "no-store")
                return

            if path == "/favicon.ico":
                self.send_response(204)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return

            if path.startswith("/static/"):
                name = path[len("/static/") :]
                if name not in STATIC_FILES:
                    self._send_text(404, "Not found")
                    return
                target = (static_dir / name).resolve()
                if target.parent != static_dir or not target.is_file():
                    self._send_text(404, "Not found")
                    return
                try:
                    body = target.read_bytes()
                except OSError:
                    self._send_text(404, "Not found")
                    return
                self._send_bytes(200, body, STATIC_FILES[name], "no-cache")
                return

            if path == "/api/home":
                payload, status = state.home_service.get_home()
                self._send_json(status, payload)
                return

            if path == "/demo/offer":
                if state.locker is None or not state.locker.config.demo_mode:
                    self._send_text(404, "Not found")
                    return
                target = (static_dir / "demo_offer.html").resolve()
                if target.parent != static_dir or not target.is_file():
                    self._send_text(404, "Not found")
                    return
                try:
                    body = target.read_bytes()
                except OSError:
                    self._send_text(404, "Not found")
                    return
                self._send_bytes(200, body, "text/html; charset=utf-8", "no-store")
                return

            if path == "/api/offers":
                if state.locker is None:
                    self._send_locker_disabled()
                    return
                query = parse_qs(parsed.query, keep_blank_values=True)
                sid = (query.get("session") or [""])[0]
                payload, status = state.locker.get_offers(
                    sid,
                    client_ip(self.headers, self.client_address[0]),
                    self.headers.get("User-Agent", ""),
                    self.headers.get("Accept-Language", ""),
                )
                self._send_json(status, payload)
                return

            if path == "/api/locker/click":
                if state.locker is None:
                    self._send_locker_disabled()
                    return
                query = parse_qs(parsed.query, keep_blank_values=True)
                sid = (query.get("session") or [""])[0]
                offer_id = (query.get("offer_id") or [""])[0]
                url, code = state.locker.click(sid, offer_id)
                if code == 302 and url:
                    self.send_response(302)
                    self.send_header("Location", url)
                    self.send_header("Content-Length", "0")
                    self.send_header("Cache-Control", "no-store")
                    self.end_headers()
                    return
                errors = {
                    404: "unknown session or offer",
                    410: "session expired",
                    400: "invalid tracking link",
                }
                self._send_json(code, {"ok": False, "error": errors.get(code, "click rejected")})
                return

            if path == "/api/locker/postback":
                if state.locker is None:
                    self._send_locker_disabled()
                    return
                payload, status = state.locker.postback(self._flatten_query(parsed.query))
                self._send_json(status, payload)
                return

            if path == "/api/locker/status":
                if state.locker is None:
                    self._send_locker_disabled()
                    return
                query = parse_qs(parsed.query, keep_blank_values=True)
                sid = (query.get("session") or [""])[0]
                payload, status = state.locker.status(sid)
                self._send_json(status, payload)
                return

            if path == "/healthz":
                health = state.home_service.health()
                result = {"ok": True, "tor": bool(state.tor_active())}
                result.update(health)
                self._send_json(200, result)
                return

            if path == "/media":
                query = parse_qs(parsed.query, keep_blank_values=True)
                url = (query.get("u") or [""])[0]
                if not is_allowed_media_url(url):
                    self._send_text(400, "Media host not allowlisted")
                    return
                try:
                    data, content_type = state.media_service.get(url)
                except ValueError:
                    self._send_text(400, "Media host not allowlisted")
                    return
                except (MediaError, Exception):  # noqa: BLE001 - upstream failure
                    self._send_text(502, "Media fetch failed")
                    return
                self._send_bytes(200, data, content_type, "public, max-age=86400")
                return

            self._send_text(404, "Not found")

        def _handle_locker_post(self) -> bool:
            parsed = urlsplit(self.path)
            path = parsed.path
            if path not in ("/api/locker/session", "/api/locker/postback", "/api/locker/demo-complete"):
                return False
            if state.locker is None:
                self._send_locker_disabled()
                return True

            if path == "/api/locker/postback":
                params = self._flatten_query(parsed.query)
                raw, error = self._read_body_limited(RedeemLog.MAX_BODY)
                if error is not None:
                    self._send_json(error[0], error[1])
                    return True
                content_type = (self.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
                if content_type == "application/json":
                    try:
                        body = json.loads(raw.decode("utf-8"))
                    except (UnicodeDecodeError, ValueError):
                        self._send_json(400, {"ok": False, "error": "Invalid JSON"})
                        return True
                    if not isinstance(body, dict):
                        self._send_json(400, {"ok": False, "error": "Invalid JSON"})
                        return True
                    for key, value in body.items():
                        if isinstance(value, str):
                            params[str(key)] = value
                        elif isinstance(value, (int, float)) and not isinstance(value, bool):
                            params[str(key)] = str(value)
                else:
                    try:
                        form = parse_qs(raw.decode("utf-8"), keep_blank_values=True)
                    except UnicodeDecodeError:
                        self._send_json(400, {"ok": False, "error": "Invalid form body"})
                        return True
                    params.update({key: values[0] for key, values in form.items()})
                payload, status = state.locker.postback(params)
                self._send_json(status, payload)
                return True

            raw, error = self._read_body_limited(RedeemLog.MAX_BODY)
            if error is not None:
                self._send_json(error[0], error[1])
                return True
            try:
                body = json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, ValueError):
                self._send_json(400, {"ok": False, "error": "Invalid JSON"})
                return True
            if not isinstance(body, dict):
                self._send_json(400, {"ok": False, "error": "Invalid JSON"})
                return True

            if path == "/api/locker/session":
                username = RedeemLog.normalize(body.get("username"))
                if username is None:
                    self._send_json(400, {"ok": False, "error": "Enter a valid username (1-64 characters)."})
                    return True
                try:
                    session = state.locker.create_session(
                        username,
                        client_ip(self.headers, self.client_address[0]),
                        self.headers.get("User-Agent", ""),
                    )
                except ValueError:
                    self._send_json(400, {"ok": False, "error": "Enter a valid username (1-64 characters)."})
                    return True
                except OSError:
                    self._send_json(500, {"ok": False, "error": "Could not save this redemption. Try again."})
                    return True
                self._send_json(
                    200,
                    {
                        "ok": True,
                        "session": session["sid"],
                        "username": session["username"],
                        "offers_required": session["offers_required"],
                        "recheck_ms": session["recheck_ms"],
                        "demo": session["demo"],
                    },
                )
                return True

            sid = body.get("session")
            offer_id = body.get("offer_id")
            payload, status = state.locker.demo_complete(
                sid if isinstance(sid, str) else "",
                offer_id if isinstance(offer_id, str) else "",
            )
            self._send_json(status, payload)
            return True

        def do_POST(self):
            if self._handle_locker_post():
                return
            path = urlsplit(self.path).path
            if path != "/api/redeem":
                self._send_json(404, {"ok": False, "error": "Not found"})
                return
            raw_length = self.headers.get("Content-Length")
            try:
                length = int(raw_length)
            except (TypeError, ValueError):
                self._send_json(411, {"ok": False, "error": "Content-Length required"})
                return
            if length <= 0:
                self._send_json(400, {"ok": False, "error": "Empty request body"})
                return
            if length > RedeemLog.MAX_BODY:
                self._send_json(413, {"ok": False, "error": "Request body too large"})
                return
            try:
                raw = self.rfile.read(length)
            except OSError:
                self._send_json(400, {"ok": False, "error": "Could not read request body"})
                return
            try:
                body = json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, ValueError):
                self._send_json(400, {"ok": False, "error": "Invalid JSON"})
                return
            username = RedeemLog.normalize(body.get("username") if isinstance(body, dict) else None)
            if username is None:
                self._send_json(400, {"ok": False, "error": "Enter a valid username (1-64 characters)."})
                return
            try:
                state.redeem_log.record(username)
            except OSError:
                self._send_json(500, {"ok": False, "error": "Could not save this redemption. Try again."})
                return
            self._send_json(200, {"ok": True, "username": username})

    return Handler


def create_server(host: str, port: int, state: AppState) -> AppHTTPServer:
    return AppHTTPServer((host, port), _handler_for(state))


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Local live Webtoons homepage look-alike")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8080)
    parser.add_argument("--ttl", type=int, default=120)
    parser.add_argument("--tor", type=int, default=2, help="number of Tor instances (default 2)")
    parser.add_argument("--no-tor", action="store_true", help="fetch homepage without Tor")
    parser.add_argument("--fixture", type=Path, help="serve saved homepage HTML fixture (no Tor required)")
    parser.add_argument(
        "--cache-dir",
        type=Path,
        default=Path(__file__).resolve().parent / "cache",
    )
    parser.add_argument(
        "--locker-config",
        type=Path,
        default=Path(__file__).resolve().parent / "locker_config.json",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    cache_dir = Path(args.cache_dir)
    static_dir = Path(__file__).resolve().parent / "static"
    tor: TorManager | None = None

    if args.fixture:
        fixture_path = Path(args.fixture)
        loader = lambda: load_fixture(fixture_path)  # noqa: E731
        proxies_provider = None
        tor_active = lambda: False  # noqa: E731
    else:
        if not args.no_tor:
            tor = TorManager(args.tor)
            proxies_provider = tor.proxies
            tor_active = lambda: tor.active  # noqa: E731
        else:
            proxies_provider = None
            tor_active = lambda: False  # noqa: E731

        def loader() -> dict:
            proxies = tor.proxies() if tor is not None else None
            return scrape_home.scrape_home(proxies)

    home_service = HomeService(cache_dir, ttl=args.ttl, loader=loader)
    media_service = MediaService(cache_dir / "media", proxies_provider=proxies_provider)
    data_dir = cache_dir.resolve().parent
    redeem_log = RedeemLog(data_dir / "redeem_submissions.jsonl")
    locker = LockerService(
        journal_path=data_dir / "locker_events.jsonl",
        config=LockerConfig.load(args.locker_config),
        validate_username=RedeemLog.normalize,
        record_username=redeem_log.record,
    )
    state = AppState(
        home_service=home_service,
        media_service=media_service,
        static_dir=static_dir,
        redeem_log=redeem_log,
        tor_active=tor_active,
        locker=locker,
    )
    server = create_server(args.host, args.port, state)
    actual_port = server.server_address[1]
    print(f"Webtoons local homepage: http://{args.host}:{actual_port}/", flush=True)
    if tor is not None:
        atexit.register(tor.stop)

    stop_once = threading.Event()

    def cleanup() -> None:
        if stop_once.is_set():
            return
        stop_once.set()
        try:
            server.server_close()
        finally:
            if tor is not None:
                tor.stop()

    def handle_signal(signum, frame) -> None:
        threading.Thread(target=server.shutdown, daemon=True).start()

    for sig_name in ("SIGINT", "SIGTERM"):
        sig = getattr(signal, sig_name, None)
        if sig is not None:
            try:
                signal.signal(sig, handle_signal)
            except (ValueError, OSError):
                pass

    try:
        server.serve_forever(poll_interval=0.2)
    except KeyboardInterrupt:
        pass
    finally:
        cleanup()
        try:
            server.shutdown()
        except Exception:  # noqa: BLE001 - already shutting down
            pass
        if tor is not None:
            try:
                atexit.unregister(tor.stop)
            except Exception:  # noqa: BLE001
                pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
