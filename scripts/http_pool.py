"""Keep-alive JSON HTTP client for remote Power Peasant servers."""

from __future__ import annotations

import gzip
import http.client
import json
import threading
from urllib.error import HTTPError
from urllib.parse import urlparse


class JsonHttpClient:
    """Small pooled client: one connection per host, retried once on close."""

    def __init__(self, max_bytes: int = 8_000_000):
        self._max_bytes = int(max_bytes)
        self._guard = threading.Lock()
        self._locks: dict[tuple, threading.Lock] = {}
        self._pool: dict[tuple, http.client.HTTPConnection] = {}

    @staticmethod
    def _key(url: str) -> tuple:
        parsed = urlparse(url)
        default = 443 if parsed.scheme == "https" else 80
        return parsed.scheme, parsed.hostname, parsed.port or default

    def _connection(self, url: str):
        parsed = urlparse(url)
        key = self._key(url)
        with self._guard:
            lock = self._locks.setdefault(key, threading.Lock())
            conn = self._pool.get(key)
        if conn is None:
            cls = (http.client.HTTPSConnection if parsed.scheme == "https"
                   else http.client.HTTPConnection)
            conn = cls(parsed.hostname, parsed.port or
                       (443 if parsed.scheme == "https" else 80))
            with self._guard:
                self._pool[key] = conn
        return key, conn, lock, parsed

    def _drop(self, key: tuple, conn: http.client.HTTPConnection):
        with self._guard:
            if self._pool.get(key) is conn:
                self._pool.pop(key, None)
        try:
            conn.close()
        except Exception:
            pass

    def _request_raw(self, url: str, payload=None, timeout: float = 2.5,
                     token: str | None = None, headers: dict | None = None,
                     max_bytes: int | None = None):
        data = None
        request_headers = {"User-Agent": "PowerPeasant",
                           "Accept-Encoding": "gzip"}
        if headers:
            request_headers.update({str(k): str(v) for k, v in headers.items()})
        headers = request_headers
        if token:
            headers["Authorization"] = f"Bearer {token}"
            headers["X-Api-Key"] = token
        if payload is not None:
            data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json"
        method = "POST" if data is not None else "GET"
        key, conn, lock, parsed = self._connection(url)
        path = parsed.path or "/"
        if parsed.query:
            path += "?" + parsed.query
        limit = self._max_bytes if max_bytes is None else int(max_bytes)
        with lock:
            response = None
            for attempt in (0, 1):
                try:
                    conn.timeout = timeout
                    conn.request(method, path, body=data, headers=headers)
                    response = conn.getresponse()
                    raw = response.read(limit)
                    break
                except (http.client.HTTPException, OSError):
                    self._drop(key, conn)
                    if attempt:
                        raise
                    key, conn, lock, parsed = self._connection(url)
                    path = parsed.path or "/"
                    if parsed.query:
                        path += "?" + parsed.query
            status = int(getattr(response, "status", 0) or 0)
            reason = getattr(response, "reason", "")
            if (getattr(response, "getheader", lambda name: None)(
                    "Content-Encoding") or "").lower() == "gzip":
                raw = gzip.decompress(raw)
            will_close = bool(getattr(response, "will_close", True))
            if not getattr(response, "isclosed", lambda: True)():
                will_close = True
            if will_close:
                self._drop(key, conn)
        return status, reason, raw

    def request(self, url: str, payload=None, timeout: float = 2.5,
                token: str | None = None,
                headers: dict | None = None) -> dict:
        status, reason, raw = self._request_raw(
            url, payload=payload, timeout=timeout, token=token, headers=headers)
        if status >= 400:
            raise HTTPError(url, status, reason, None, None)
        result = json.loads(raw.decode("utf-8"))
        if not isinstance(result, dict):
            raise ValueError("server returned a non-object payload")
        return result

    def request_bytes(self, url: str, timeout: float = 2.5,
                      token: str | None = None, headers: dict | None = None,
                      max_bytes: int | None = None) -> bytes:
        status, reason, raw = self._request_raw(
            url, timeout=timeout, token=token, headers=headers,
            max_bytes=max_bytes)
        if status >= 400:
            raise HTTPError(url, status, reason, None, None)
        return raw
