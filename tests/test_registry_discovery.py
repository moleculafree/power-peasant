"""Tests for driver auto-discovery: a new module needs no registry edit."""

import sys
import tempfile
import types
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from protocols import registry
from protocols.base import BmsProtocol


class _Stub(BmsProtocol):
    """Concrete driver skeleton for discovery tests."""

    id = "stub"
    label = "STUB"

    def request(self, kind):
        return b""

    def frame_size(self, buf, kind):
        return None

    def parse_data(self, frame):
        return None


class _AbstractStub(BmsProtocol):
    """Keeps the abstract methods: must be ignored by discovery."""

    id = "abstract"


def _module(name, *classes):
    module = types.ModuleType(name)
    for cls in classes:
        setattr(module, cls.__name__, cls)
    return module


class DriverModulesTest(unittest.TestCase):
    def test_lists_driver_files_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name in ("pq.py", "jbd.py", "base.py", "_private.py",
                         "__init__.py", "notes.txt"):
                (root / name).write_text("", encoding="utf-8")
            self.assertEqual(registry._driver_modules(root), ["jbd", "pq"])

    def test_empty_directory(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(registry._driver_modules(Path(tmp)), [])


class DriversFromModuleTest(unittest.TestCase):
    def test_instantiates_concrete_drivers(self):
        drivers = registry._drivers_from_module(
            _module("fake", _Stub, _AbstractStub, object, str))
        self.assertEqual([driver.id for driver in drivers], ["stub"])

    def test_ignores_the_contract_itself(self):
        self.assertEqual(
            registry._drivers_from_module(_module("fake", BmsProtocol)), [])

    def test_a_dropped_file_registers_itself(self):
        found = {}
        registry._collect(found, _module("protocols.newdriver", _Stub))
        self.assertEqual(sorted(found), ["stub"])
        self.assertIsInstance(found["stub"], _Stub)

    def test_duplicate_id_is_rejected(self):
        module = _module("protocols.dupes", _Stub, type("Other", (_Stub,), {}))
        with self.assertRaises(RuntimeError) as ctx:
            registry._collect({}, module)
        self.assertIn("duplicate protocol id 'stub'", str(ctx.exception))
        self.assertIn("protocols.dupes", str(ctx.exception))


class DiscoveredRegistryTest(unittest.TestCase):
    def test_package_drivers_are_discovered(self):
        ids = [protocol.id for protocol in registry.PROTOCOLS]
        self.assertEqual(ids, sorted(ids))
        self.assertEqual(set(ids), {"pq", "jbd", "jk", "bluetti"})

    def test_known_drivers_resolve(self):
        self.assertIsNotNone(registry.by_id("pq"))
        self.assertIsNotNone(registry.by_id("jbd"))
        self.assertIsNotNone(registry.by_id("jk"))
        self.assertIsNotNone(registry.by_id("bluetti"))
        self.assertIsNone(registry.by_id("nope"))


if __name__ == "__main__":
    unittest.main()
