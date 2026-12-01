import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import client_identity as ci


class HeaderTest(unittest.TestCase):
    def test_utf8_name_round_trip(self):
        encoded = ci.encode_client_name("Дім · хаб")
        self.assertNotIn("Дім", encoded)
        self.assertEqual(ci.decode_client_name(encoded), "Дім · хаб")

    def test_control_characters_are_dropped(self):
        self.assertEqual(ci.decode_client_name("A%0AB"), "AB")
        self.assertEqual(ci.encode_client_name("A\nB"), "AB")

    def test_version_is_header_safe(self):
        self.assertEqual(ci.sanitize_version("v1.2.3 (build)"),
                         "v1.2.3build")
        self.assertEqual(len(ci.sanitize_version("x" * 80)), 32)

    def test_user_agent_carries_name_and_version(self):
        headers = ci.client_headers("Home", "1.2.3")
        self.assertEqual(headers, {"User-Agent": "PowerPeasant/1.2.3 (Home)"})
        self.assertEqual(ci.parse_user_agent(headers["User-Agent"]),
                         ("Home", "1.2.3", "hub"))

    def test_type_is_read_from_the_user_agent(self):
        self.assertEqual(ci.detect_type({"User-Agent": "Mozilla/5.0"}, None),
                         "web")
        self.assertEqual(ci.detect_type({}, "secret"), "api")
        self.assertEqual(ci.detect_type(
            {"User-Agent": "PowerQueenAndroid/2.0 (Pixel)"}, "secret"), "hub")
        self.assertEqual(ci.detect_type(
            {"User-Agent": "curl/8.5.0"}, "secret"), "api")

    def test_curl_version_is_not_our_version(self):
        self.assertEqual(ci.parse_user_agent("curl/8.5.0"), ("", "", None))
        self.assertEqual(ci.parse_user_agent("Python-urllib/3.13"),
                         ("", "", None))


class RegistryTest(unittest.TestCase):
    def setUp(self):
        self.registry = ci.ClientRegistry()

    def test_one_session_is_updated_not_duplicated(self):
        headers = {"User-Agent": "PowerPeasant/1.0 (Hub)"}
        self.registry.record("10.0.0.2", headers, "token", now=100)
        session = self.registry.record("10.0.0.2", headers, "token", now=110)
        self.assertEqual(len(self.registry), 1)
        self.assertEqual(session["requests"], 2)
        self.assertEqual(session["name"], "Hub")
        self.assertEqual(session["version"], "1.0")
        self.assertEqual(session["type"], "hub")
        self.assertEqual(session["first_seen"], 100)
        self.assertEqual(session["last_seen"], 110)

    def test_different_tokens_are_different_sessions(self):
        self.registry.record("10.0.0.2", {}, "one", now=100)
        self.registry.record("10.0.0.2", {}, "two", now=100)
        self.assertEqual(len(self.registry), 2)

    def test_web_clients_share_one_session_per_address(self):
        headers = {"User-Agent": "Mozilla/5.0"}
        self.registry.record("10.0.0.2", headers, None, now=100)
        self.registry.record("10.0.0.2", headers, None, now=101)
        self.assertEqual(len(self.registry), 1)
        self.assertEqual(self.registry.payload(now=101)["clients"][0]["type"],
                         "web")

    def test_duration_grows_while_active_and_freezes_when_idle(self):
        self.registry.record("10.0.0.2", {}, "token", now=100)
        active = self.registry.payload(now=130)["clients"][0]
        self.assertTrue(active["active"])
        self.assertAlmostEqual(active["duration"], 30)
        idle = self.registry.payload(now=200)["clients"][0]
        self.assertFalse(idle["active"])
        self.assertAlmostEqual(idle["duration"], 0)

    def test_old_sessions_are_pruned(self):
        registry = ci.ClientRegistry(ttl=10, keep=20, limit=10)
        registry.record("10.0.0.2", {}, "token", now=100)
        self.assertEqual(len(registry), 1)
        registry.payload(now=121)
        self.assertEqual(len(registry), 0)

    def test_registry_is_capped(self):
        registry = ci.ClientRegistry(ttl=60, keep=3600, limit=2)
        for i in range(4):
            registry.record(f"10.0.0.{i}", {}, None, now=100 + i)
        self.assertEqual(len(registry), 2)
        addresses = [row["address"] for row in registry.payload(now=104)["clients"]]
        self.assertEqual(addresses, ["10.0.0.3", "10.0.0.2"])

    def test_payload_never_contains_the_token(self):
        self.registry.record("10.0.0.2", {}, "super-secret", now=100)
        text = repr(self.registry.payload(now=100))
        self.assertNotIn("super-secret", text)


if __name__ == "__main__":
    unittest.main()
