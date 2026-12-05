"""Architecture guardrails for the PPQ refactor.

These tests are intentionally static: they keep the dependency direction honest
while the modules are extracted from ``pp_monitor.py``.  They must stay cheap
and must not import the application (importing pywebview/bleak is unnecessary
for an import-graph check).
"""
from __future__ import annotations

import ast
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"


def module_name(path: Path) -> str:
    relative = path.relative_to(SCRIPTS).with_suffix("")
    parts = list(relative.parts)
    if parts[-1] == "__init__":
        parts.pop()
    return ".".join(parts)


def source_files() -> list[Path]:
    return sorted(SCRIPTS.rglob("*.py"))


def module_map() -> dict[str, Path]:
    result: dict[str, Path] = {}
    for path in source_files():
        result[module_name(path)] = path
    return result


def internal_imports(path: Path, known: set[str]) -> set[str]:
    """Return internal module names imported by ``path``.

    ``import storage`` -> ``storage``;
    ``from protocols.base import Advertisement`` -> ``protocols.base``;
    ``from protocols import registry`` -> ``protocols.registry`` when that
    module exists, otherwise ``protocols``.
    """
    tree = ast.parse(path.read_text(encoding="utf-8"))
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name in known:
                    imported.add(alias.name)
        elif isinstance(node, ast.ImportFrom):
            if node.level or not node.module:
                continue
            base = node.module
            if base in known:
                imported.add(base)
            for alias in node.names:
                candidate = f"{base}.{alias.name}"
                if candidate in known:
                    imported.add(candidate)
    return imported


class ImportGraphTest(unittest.TestCase):
    def setUp(self):
        self.known = set(module_map())

    def test_no_import_cycles(self):
        graph = {
            name: internal_imports(path, self.known)
            for name, path in module_map().items()
        }
        visiting: set[str] = set()
        done: set[str] = set()
        cycles: list[list[str]] = []

        def visit(node: str, stack: list[str]) -> None:
            if node in done:
                return
            if node in visiting:
                index = stack.index(node)
                cycles.append(stack[index:] + [node])
                return
            visiting.add(node)
            stack.append(node)
            for child in sorted(graph.get(node, ())):
                visit(child, stack)
            stack.pop()
            visiting.remove(node)
            done.add(node)

        for name in sorted(graph):
            visit(name, [])

        self.assertEqual(cycles, [], f"import cycles detected: {cycles}")

    def test_service_modules_do_not_import_the_entrypoint(self):
        offenders = []
        for name, path in module_map().items():
            if name == "pp_monitor":
                continue
            imports = internal_imports(path, self.known)
            if "pp_monitor" in imports:
                offenders.append(name)
        self.assertEqual(
            offenders, [],
            "service modules must not import pp_monitor; inject dependencies "
            f"through AppContext instead: {offenders}",
        )

    def test_entrypoint_has_main_guard(self):
        source = (SCRIPTS / "pp_monitor.py").read_text(encoding="utf-8")
        self.assertIn('if __name__ == "__main__"', source)


class HistorySourceOfTruthTest(unittest.TestCase):
    """Routes must not pick merge/scope per projection by themselves."""

    def test_history_routes_use_the_reader_only(self):
        source = (SCRIPTS / "api" / "routes" / "history.py").read_text(
            encoding="utf-8")
        for forbidden in ("history_rows_payload(", "history_point_payload(",
                          "history_export_batches("):
            self.assertNotIn(forbidden, source)
        self.assertIn("history_reader.", source)

    def test_merged_reader_is_the_only_policy_layer(self):
        source = (SCRIPTS / "history_service.py").read_text(encoding="utf-8")
        self.assertIn("class HistoryReader", source)
        self.assertIn("def merge_enabled", source)
        self.assertIn("def device_sources", source)
        self.assertIn("def source_idents", source)

    def test_group_history_uses_the_shared_resolver(self):
        service = (SCRIPTS / "history_service.py").read_text(encoding="utf-8")
        self.assertIn("from device_merge import DeviceSource", service)
        self.assertIn("def group_history_sources", service)
        monitor = (SCRIPTS / "pp_monitor.py").read_text(encoding="utf-8")
        self.assertIn("HISTORY_SERVICE.group_history_sources", monitor)
        self.assertNotIn("def group_history_sources", monitor)
        self.assertNotIn("by_canonical", monitor)
        self.assertNotIn("_history_part(", monitor)

    def test_device_and_group_share_one_source_model(self):
        merge = (SCRIPTS / "device_merge.py").read_text(encoding="utf-8")
        self.assertIn("class DeviceSource(dict)", merge)
        self.assertNotIn("class HistorySource", merge)
        service = (SCRIPTS / "history_service.py").read_text(encoding="utf-8")
        self.assertNotIn("class HistorySource", service)
        self.assertNotIn("class HistoryPart", service)


if __name__ == "__main__":
    unittest.main()
