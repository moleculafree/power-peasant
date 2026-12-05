"""Shared HTTP transport for the dashboard API."""
from __future__ import annotations

import gzip
import json
from http.server import BaseHTTPRequestHandler


class BaseHandler(BaseHTTPRequestHandler):
    """HTTP/1.1 transport helpers: auth-free, with JSON/gzip replies."""

    protocol_version = "HTTP/1.1"

    def _is_local(self) -> bool:
        return self.client_address[0] in ("127.0.0.1", "::1", "::ffff:127.0.0.1")

    def _send(self, body: bytes, ctype="application/json", code=200):
        try:
            if code >= 400:
                self.close_connection = True
            accept = (self.headers.get("Accept-Encoding") or "").lower()
            compressed = (ctype.startswith("application/json")
                          and "gzip" in accept and len(body) >= 512)
            payload = gzip.compress(body, 5) if compressed else body
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(payload)))
            if compressed:
                self.send_header("Content-Encoding", "gzip")
                self.send_header("Vary", "Accept-Encoding")
            if code >= 400:
                self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(payload)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
            # the chart aborts stale requests on purpose; do not spam the log
            pass

    def _read_json(self):
        """Read the request body as JSON; an empty body is an empty object."""
        length = int(self.headers.get("Content-Length") or 0)
        return json.loads(self.rfile.read(length) or b"{}")

    def _reply(self, payload, code=200):
        self._send(json.dumps(payload).encode(), code=code)

    def _reply_error(self, message, code=400):
        self._reply({"ok": False, "error": str(message)}, code=code)

    def _require_local(self) -> bool:
        """Answer 403 for a non-loopback request and report whether to stop."""
        if self._is_local():
            return True
        self._reply_error("local only", 403)
        return False
