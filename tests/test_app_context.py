"""The composition root is lazy and rebuildable after test patching."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import pp_monitor as pq
from app_context import AppContext


class AppContextTest(unittest.TestCase):
    def tearDown(self):
        pq.reset_app()

    def test_get_app_returns_the_three_services(self):
        app = pq.get_app()

        self.assertIsInstance(app, AppContext)
        self.assertIs(app.journal, pq.JOURNAL)
        self.assertIs(app.devices, pq.REGISTRY)
        self.assertIs(app.scanner, pq.SCAN_SERVICE)

    def test_get_app_is_cached(self):
        self.assertIs(pq.get_app(), pq.get_app())

    def test_reset_app_builds_a_fresh_context(self):
        first = pq.get_app()
        pq.reset_app()
        second = pq.get_app()

        self.assertIsNot(first, second)
        self.assertIs(second.devices, pq.REGISTRY)


if __name__ == "__main__":
    unittest.main()
