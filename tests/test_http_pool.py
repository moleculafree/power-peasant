import gzip
import json
import sys
import unittest
from pathlib import Path
from unittest import mock
from urllib.error import HTTPError

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import http_pool


class FakeResponse:
    def __init__(self, payload=None, status=200, reason="OK", will_close=False,
                 headers=None, body=None):
        self.body = (body if body is not None
                     else json.dumps(payload if payload is not None else {}).encode("utf-8"))
        self.status = status
        self.reason = reason
        self.will_close = will_close
        self.headers = headers or {}

    def read(self, limit=None):
        return self.body

    def getheader(self, name):
        return self.headers.get(name)


class FakeConnection:
    instances = []
    response = FakeResponse({"ok": 1})

    def __init__(self, host, port):
        self.host = host
        self.port = port
        self.requests = []
        self.closed = False
        self.timeout = None
        FakeConnection.instances.append(self)

    def request(self, method, path, body=None, headers=None):
        self.requests.append((method, path, body, headers))

    def getresponse(self):
        return FakeConnection.response

    def close(self):
        self.closed = True


class JsonHttpClientTest(unittest.TestCase):
    def setUp(self):
        FakeConnection.instances = []
        FakeConnection.response = FakeResponse({"ok": 1})

    def _client(self):
        return http_pool.JsonHttpClient()

    def test_get_reuses_the_connection(self):
        with mock.patch("http.client.HTTPConnection", FakeConnection):
            client = self._client()
            self.assertEqual(client.request("http://pi:8791/api/data", timeout=1),
                             {"ok": 1})
            self.assertEqual(client.request("http://pi:8791/api/data", timeout=1),
                             {"ok": 1})

        self.assertEqual(len(FakeConnection.instances), 1)
        conn = FakeConnection.instances[0]
        self.assertEqual(len(conn.requests), 2)
        self.assertEqual(conn.requests[0][0], "GET")
        self.assertEqual(conn.requests[0][1], "/api/data")
        self.assertEqual(conn.requests[0][3]["User-Agent"], "PowerPeasant")

    def test_post_serializes_json(self):
        with mock.patch("http.client.HTTPConnection", FakeConnection):
            self._client().request("http://pi:8791/api/scan", payload={}, timeout=1)
        conn = FakeConnection.instances[0]
        method, path, body, headers = conn.requests[0]
        self.assertEqual(method, "POST")
        self.assertEqual(json.loads(body.decode()), {})
        self.assertEqual(headers["Content-Type"], "application/json")

    def test_token_is_sent_in_both_headers(self):
        with mock.patch("http.client.HTTPConnection", FakeConnection):
            self._client().request("http://pi:8791/api/data", timeout=1, token="secret")
        headers = FakeConnection.instances[0].requests[0][3]
        self.assertEqual(headers["Authorization"], "Bearer secret")
        self.assertEqual(headers["X-Api-Key"], "secret")

    def test_user_agent_identity_is_sent(self):
        with mock.patch("http.client.HTTPConnection", FakeConnection):
            self._client().request(
                "http://pi:8791/api/data", timeout=1, token="secret",
                headers={"User-Agent": "PowerPeasant/1.2.3 (Home)"})
        headers = FakeConnection.instances[0].requests[0][3]
        self.assertEqual(headers["User-Agent"], "PowerPeasant/1.2.3 (Home)")
        self.assertEqual(headers["Authorization"], "Bearer secret")
        self.assertNotIn("X-PowerPeasant-Client", headers)

    def test_will_close_reconnects_on_the_next_request(self):
        FakeConnection.response = FakeResponse({"ok": 1}, will_close=True)
        with mock.patch("http.client.HTTPConnection", FakeConnection):
            client = self._client()
            client.request("http://pi:8791/api/data", timeout=1)
            client.request("http://pi:8791/api/data", timeout=1)
        self.assertEqual(len(FakeConnection.instances), 2)

    def test_http_error_status_is_raised(self):
        FakeConnection.response = FakeResponse({"ok": 0}, status=400,
                                               reason="Bad Request")
        with mock.patch("http.client.HTTPConnection", FakeConnection):
            with self.assertRaises(HTTPError):
                self._client().request("http://pi:8791/api/data", timeout=1)

    def test_gzip_response_is_decoded(self):
        body = gzip.compress(json.dumps({"ok": 2}).encode("utf-8"))
        FakeConnection.response = FakeResponse(
            headers={"Content-Encoding": "gzip"}, body=body)
        with mock.patch("http.client.HTTPConnection", FakeConnection):
            result = self._client().request("http://pi:8791/api/data", timeout=1)
        self.assertEqual(result, {"ok": 2})
        headers = FakeConnection.instances[0].requests[0][3]
        self.assertEqual(headers["Accept-Encoding"], "gzip")

    def test_request_bytes_returns_binary_with_auth(self):
        body = b"\x50\x50\x52\x32\x01\x02"
        FakeConnection.response = FakeResponse(body=body)
        with mock.patch("http.client.HTTPConnection", FakeConnection):
            result = self._client().request_bytes(
                "http://pi:8791/api/storage/raw/download?name=x.bin",
                timeout=1, token="secret", max_bytes=1024)
        self.assertEqual(result, body)
        headers = FakeConnection.instances[0].requests[0][3]
        self.assertEqual(headers["Authorization"], "Bearer secret")
        self.assertEqual(headers["X-Api-Key"], "secret")

    def test_request_bytes_raises_on_http_error(self):
        FakeConnection.response = FakeResponse(
            body=b"{}", status=403, reason="Forbidden")
        with mock.patch("http.client.HTTPConnection", FakeConnection):
            with self.assertRaises(HTTPError):
                self._client().request_bytes(
                    "http://pi:8791/api/storage/raw/download", timeout=1)


if __name__ == "__main__":
    unittest.main()
