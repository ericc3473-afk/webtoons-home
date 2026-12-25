"""Allowlisted artwork fetching with disk cache and optional Tor fallback."""

from __future__ import annotations

import hashlib
import os
import threading
import uuid
from pathlib import Path
from typing import Callable

from curl_cffi import requests as creq

from webtoons_home.models import is_allowed_media_url
from webtoons_home.scrape_home import USER_AGENT


class MediaError(RuntimeError):
    """Raised when an allowlisted image cannot be fetched from any route."""


_IMAGE_HEADERS = {
    "User-Agent": USER_AGENT,
    "Referer": "https://www.webtoons.com/",
    "Accept": "image/avif,image/webp,image/apng,image/svg+xml,image/*,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
}


def _http_get(
    url: str,
    headers: dict[str, str],
    proxies: dict[str, str] | None = None,
    timeout: int = 15,
) -> tuple[int, str, bytes]:
    kwargs = {
        "headers": headers,
        "impersonate": "chrome",
        "timeout": timeout,
    }
    if proxies:
        kwargs["proxies"] = proxies
    response = creq.get(url, **kwargs)
    content_type = response.headers.get("content-type", "") if response.headers else ""
    return response.status_code, content_type, response.content or b""


class MediaService:
    """Fetch allowlisted artwork direct or through Tor, caching bytes on disk."""

    def __init__(
        self,
        cache_dir: Path,
        proxies_provider: Callable[[], list[str]] | None = None,
        *,
        timeout: int = 15,
        max_concurrent: int = 8,
    ):
        self.cache_dir = Path(cache_dir)
        self.proxies_provider = proxies_provider
        self.timeout = timeout
        self._semaphore = threading.Semaphore(max(1, int(max_concurrent)))
        self._locks_guard = threading.Lock()
        self._url_locks: dict[str, threading.Lock] = {}

    def _url_lock(self, url: str) -> threading.Lock:
        with self._locks_guard:
            lock = self._url_locks.get(url)
            if lock is None:
                lock = threading.Lock()
                self._url_locks[url] = lock
            return lock

    def _paths(self, url: str) -> tuple[Path, Path]:
        digest = hashlib.sha256(url.encode("utf-8")).hexdigest()
        return self.cache_dir / f"{digest}.bin", self.cache_dir / f"{digest}.ct"

    def _read_cache(self, url: str) -> tuple[bytes, str] | None:
        data_path, type_path = self._paths(url)
        try:
            if not (data_path.is_file() and type_path.is_file()):
                return None
            data = data_path.read_bytes()
            content_type = type_path.read_text(encoding="utf-8").strip()
            if data and content_type.startswith("image/"):
                return data, content_type
        except OSError:
            return None
        return None

    def _write_cache(self, url: str, data: bytes, content_type: str) -> None:
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        data_path, type_path = self._paths(url)
        suffix = uuid.uuid4().hex
        data_tmp = data_path.with_name(f"{data_path.name}.{suffix}.tmp")
        type_tmp = type_path.with_name(f"{type_path.name}.{suffix}.tmp")
        try:
            data_tmp.write_bytes(data)
            type_tmp.write_text(content_type, encoding="utf-8")
            os.replace(data_tmp, data_path)
            os.replace(type_tmp, type_path)
        finally:
            for leftover in (data_tmp, type_tmp):
                try:
                    if leftover.exists():
                        leftover.unlink()
                except OSError:
                    pass

    @staticmethod
    def _valid_response(status: int, content_type: str, body: bytes) -> bool:
        return (
            status == 200
            and content_type.strip().lower().startswith("image/")
            and bool(body)
        )

    def _download(self, url: str) -> tuple[bytes, str]:
        try:
            status, content_type, body = _http_get(url, _IMAGE_HEADERS, timeout=self.timeout)
            if self._valid_response(status, content_type, body):
                return body, content_type.strip()
        except Exception:  # noqa: BLE001 - fall through to Tor
            pass

        proxies: list[str] = []
        if self.proxies_provider is not None:
            try:
                proxies = [proxy for proxy in self.proxies_provider() if proxy]
            except Exception:  # noqa: BLE001 - direct-only if Tor is unavailable
                proxies = []

        for proxy in proxies:
            try:
                status, content_type, body = _http_get(
                    url,
                    _IMAGE_HEADERS,
                    proxies={"http": proxy, "https": proxy},
                    timeout=self.timeout,
                )
                if self._valid_response(status, content_type, body):
                    return body, content_type.strip()
            except Exception:  # noqa: BLE001 - rotate to next proxy
                continue
        raise MediaError(f"failed to fetch image: {url}")

    def get(self, url: str) -> tuple[bytes, str]:
        if not is_allowed_media_url(url):
            raise ValueError("media host is not allowlisted")
        cached = self._read_cache(url)
        if cached is not None:
            return cached
        lock = self._url_lock(url)
        with lock:
            cached = self._read_cache(url)
            if cached is not None:
                return cached
            with self._semaphore:
                data, content_type = self._download(url)
            if not self._valid_response(200, content_type, data):
                raise MediaError(f"invalid image response: {url}")
            self._write_cache(url, data, content_type)
            return data, content_type
