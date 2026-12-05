"""Application composition root.

The context is intentionally a small dataclass: services own their state, the
context only wires them together.  ``pp_monitor.get_app()`` creates it lazily
so tests can replace paths/registries before the first request.
"""
from __future__ import annotations

from dataclasses import dataclass

from devices import DeviceRegistry
from journal import Journal
from scan_service import ScanService


@dataclass
class AppContext:
    journal: Journal
    devices: DeviceRegistry
    scanner: ScanService
