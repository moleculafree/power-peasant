"""Protocol registry: self-registered drivers and advertisement matching.

A driver is any module of this package that defines a concrete
``BmsProtocol`` subclass with an ``id``. Dropping a new module into
``scripts/protocols/`` is enough: it is discovered on import, no list to edit
here. Drivers are ordered by id, which is deterministic and independent of the
file system.

The frozen desktop build scans the packaged sources (see
``packaging/PowerPeasant.spec``); when the directory is missing or empty the
registry refuses to start instead of silently running without drivers.
"""

from __future__ import annotations

import importlib
import inspect
from pathlib import Path

from .base import Advertisement, BmsProtocol

# Modules of this package that are infrastructure, not drivers.
_SKIP = {"base", "registry"}


def _package_dir() -> Path:
    return Path(__file__).resolve().parent


def _driver_modules(directory: Path) -> list[str]:
    """Module stems in `directory` that may define a driver."""
    return sorted(path.stem for path in Path(directory).glob("*.py")
                  if path.stem not in _SKIP and not path.stem.startswith("_"))


def _drivers_from_module(module) -> list[BmsProtocol]:
    """Concrete ``BmsProtocol`` subclasses defined by one module instance each."""
    drivers: list[BmsProtocol] = []
    for value in vars(module).values():
        if (not isinstance(value, type) or value is BmsProtocol
                or not issubclass(value, BmsProtocol)
                or inspect.isabstract(value) or not getattr(value, "id", None)):
            continue
        drivers.append(value())
    return drivers


def _collect(found: dict[str, BmsProtocol], module) -> None:
    for driver in _drivers_from_module(module):
        if driver.id in found:
            raise RuntimeError(
                f"duplicate protocol id {driver.id!r} in {module.__name__}")
        found[driver.id] = driver


def _discover() -> tuple[BmsProtocol, ...]:
    names = _driver_modules(_package_dir())
    if not names:
        raise RuntimeError(
            "no BMS protocol drivers found in "
            f"{_package_dir()}; the frozen build must ship the sources "
            "(packaging/PowerPeasant.spec)")
    found: dict[str, BmsProtocol] = {}
    for name in names:
        _collect(found, importlib.import_module(f"{__package__}.{name}"))
    return tuple(sorted(found.values(), key=lambda driver: driver.id))


PROTOCOLS: tuple[BmsProtocol, ...] = _discover()


def all_protocols() -> tuple[BmsProtocol, ...]:
    return PROTOCOLS


def by_id(protocol_id: str | None) -> BmsProtocol | None:
    for protocol in PROTOCOLS:
        if protocol.id == protocol_id:
            return protocol
    return None


def label(protocol_id: str | None) -> str | None:
    protocol = by_id(protocol_id)
    return protocol.label if protocol else None


def match_name(name: str) -> BmsProtocol | None:
    for protocol in PROTOCOLS:
        if protocol.matches_name(name):
            return protocol
    return None


def match_adv(adv: Advertisement) -> BmsProtocol | None:
    for protocol in PROTOCOLS:
        if protocol.matches(adv):
            return protocol
    return None


def is_bms(adv: Advertisement) -> bool:
    """Whether any registered protocol could talk to this advertisement."""
    if match_adv(adv) is not None:
        return True
    services = {u.lower() for u in adv.service_uuids}
    return any(u.lower() in services for protocol in PROTOCOLS
               for u in protocol.service_uuids)


def candidates(adv: Advertisement | None = None) -> list[BmsProtocol]:
    """Protocols worth probing for an advertisement (best first, no duplicates).

    A recognition-only driver labels the device but is never probed and never
    turns into a battery candidate.
    """
    out: list[BmsProtocol] = []
    name = adv.name if adv is not None else None
    if adv is not None:
        matched = match_adv(adv)
        if matched:
            if not matched.can_probe(name):
                return []
            out.append(matched)
    services = {u.lower() for u in (adv.service_uuids if adv else ())}
    for protocol in PROTOCOLS:
        if protocol in out or not protocol.can_probe(name):
            continue
        if not services or any(u.lower() in services for u in protocol.service_uuids):
            out.append(protocol)
    return out


def display_name(name: str | None) -> str:
    raw = (name or "").strip()
    protocol = match_name(raw)
    return protocol.display_name(raw) if protocol else raw
