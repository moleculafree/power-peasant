"""FederationService owns the remote-server cache."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from federation import FederationService, remote_entry_status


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


class RemoteEntryStatusTest(unittest.TestCase):
    NOW = 1000.0

    def state(self, **overrides):
        data = {"ts": self.NOW, "devices": []}
        data.update(overrides.pop("data", {}))
        state = {"status": "online", "checked": self.NOW, "data": data,
                 "error": None}
        state.update(overrides)
        return state

    def entry(self, **overrides):
        entry = {"id": "aa", "connected": True, "updated": self.NOW - 1.0,
                 "error": None, "data": {"soc": 50}}
        entry.update(overrides)
        return entry

    def test_fresh_connected_sample_is_live(self):
        status = remote_entry_status(self.state(), self.entry(), self.NOW, 10.0)
        self.assertTrue(status.live)
        self.assertIsNone(status.error)

    def test_slow_phone_poll_uses_its_own_interval(self):
        data = {"pollIntervalSec": 60.0}
        entry = self.entry(updated=self.NOW - 59.0)
        status = remote_entry_status(self.state(data=data), entry, self.NOW, 10.0)
        self.assertTrue(status.live)

    def test_default_threshold_is_sixty_seconds(self):
        live = remote_entry_status(
            self.state(), self.entry(updated=self.NOW - 59.0), self.NOW, 10.0)
        self.assertTrue(live.live)
        status = remote_entry_status(
            self.state(), self.entry(updated=self.NOW - 61.0), self.NOW, 10.0)
        self.assertFalse(status.live)
        self.assertEqual(status.error, "stale_data")

    def test_phone_scan_pause_grace_keeps_recent_sample_live(self):
        data = {"pollIntervalSec": 4.0}
        # max(60, 3 * 4 + 30) = 60; a 30 s scan pause must not look offline.
        status = remote_entry_status(
            self.state(data=data), self.entry(updated=self.NOW - 45.0),
            self.NOW, 10.0)
        self.assertTrue(status.live)
        stale = remote_entry_status(
            self.state(data=data), self.entry(updated=self.NOW - 61.0),
            self.NOW, 10.0)
        self.assertFalse(stale.live)
        self.assertEqual(stale.error, "stale_data")

    def test_long_owner_poll_gets_factor_and_scan_grace(self):
        data = {"pollIntervalSec": 20.0}
        # max(60, 3 * 20 + 30) = 90 s
        self.assertTrue(remote_entry_status(
            self.state(data=data), self.entry(updated=self.NOW - 89.0),
            self.NOW, 10.0).live)
        status = remote_entry_status(
            self.state(data=data), self.entry(updated=self.NOW - 91.0),
            self.NOW, 10.0)
        self.assertFalse(status.live)
        self.assertEqual(status.error, "stale_data")

    def test_stale_remote_transport_is_offline(self):
        state = self.state(checked=self.NOW - 31.0)
        status = remote_entry_status(state, self.entry(), self.NOW, 10.0)
        self.assertFalse(status.live)
        self.assertEqual(status.error, "server offline")
        self.assertEqual(status.error_detail, "remote status is stale")

    def test_offline_server_keeps_its_error_as_detail(self):
        state = self.state(status="offline", error="timed out")
        status = remote_entry_status(state, self.entry(), self.NOW, 10.0)
        self.assertFalse(status.live)
        self.assertEqual(status.error, "server offline")
        self.assertEqual(status.error_detail, "timed out")

    def test_missing_payload_ts_falls_back_to_hub_clock(self):
        state = self.state(data={"ts": None})
        status = remote_entry_status(state, self.entry(), self.NOW, 10.0)
        self.assertTrue(status.live)

    def test_invalid_timestamps_and_flags_are_not_live(self):
        for entry in (
            self.entry(updated=float("nan")),
            self.entry(updated=True),
            self.entry(updated=None),
            self.entry(connected=False),
        ):
            status = remote_entry_status(self.state(), entry, self.NOW, 10.0)
            self.assertFalse(status.live)
        self.assertTrue(
            remote_entry_status(self.state(), self.entry(updated=self.NOW + 1.0),
                                self.NOW, 10.0).live)


if __name__ == "__main__":
    unittest.main()
