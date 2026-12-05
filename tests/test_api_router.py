"""The API route table is explicit and points at real handler methods."""

import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import pp_monitor as pq
from api.router import ApiRouter, RequestContext, ROUTER


class DummyHandler:
    def __init__(self):
        self.calls = []

    def _get_one(self, url, query):
        self.calls.append(("get", url.path, query))

    def _post_one(self, url, query):
        self.calls.append(("post", url.path, query))


class ApiRouterTest(unittest.TestCase):
    def test_every_route_points_at_a_handler_method(self):
        for name in ROUTER.get_routes.values():
            self.assertTrue(callable(getattr(pq.Handler, name, None)), name)
        for name in ROUTER.post_routes.values():
            self.assertTrue(callable(getattr(pq.Handler, name, None)), name)

    def test_dispatch_get(self):
        router = ApiRouter({"/x": "_get_one"}, {})
        handler = DummyHandler()
        url = SimpleNamespace(path="/x")

        self.assertTrue(router.dispatch_get(handler, url, {"a": ["1"]}))
        self.assertEqual(handler.calls, [("get", "/x", {"a": ["1"]})])
        self.assertFalse(router.dispatch_get(handler, SimpleNamespace(path="/no"), {}))

    def test_dispatch_post(self):
        router = ApiRouter({}, {"/x": "_post_one"})
        handler = DummyHandler()
        url = SimpleNamespace(path="/x")

        self.assertTrue(router.dispatch_post(handler, url, {}))
        self.assertEqual(handler.calls, [("post", "/x", {})])
        self.assertFalse(router.dispatch_post(handler, SimpleNamespace(path="/no"), {}))

    def test_request_context_path(self):
        ctx = RequestContext(handler=object(), url=SimpleNamespace(path="/api/x"),
                             query={}, body={})
        self.assertEqual(ctx.path, "/api/x")


if __name__ == "__main__":
    unittest.main()
