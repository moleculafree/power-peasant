"""FederationService owns the remote-server cache."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from federation import FederationService


class FederationServiceTest(unittest.TestCase):
    def test_put_update_and_forget(self):
        service = FederationService()
        service.put("pi", {"status": "online", "data": {}})
        service.update("pi", failures=2)

        self.assertEqual(service.get("pi")["failures"], 2)
        self.assertEqual(service.snapshot()["pi"]["status"], "online")

        self.assertEqual(service.forget(["pi"]), [])
        self.assertEqual(service.forget([]), ["pi"])
        self.assertIsNone(service.get("pi"))

    def test_clear(self):
        service = FederationService()
        service.put("pi", {"status": "online"})
        service.clear()
        self.assertEqual(service.remote, {})


if __name__ == "__main__":
    unittest.main()
