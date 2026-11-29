"""Protocol registry and advertisement matching."""

from __future__ import annotations

from .base import Advertisement, BmsProtocol
from .pq import PqProtocol

PROTOCOLS: tuple[BmsProtocol, ...] = (
    PqProtocol(),
)


def all_protocols() -> tuple[BmsProtocol, ...]:
    return PROTOCOLS


def by_id(protocol_id: str | None) -> BmsProtocol | None:
    for protocol in PROTOCOLS:
        if protocol.id == protocol_id:
            return protocol
    return None


# The raw journal stores this 1-based index, so new drivers must be appended to
# PROTOCOLS (never reordered) to keep older journals decodable.
def index_of(protocol_id: str | None) -> int:
    for index, protocol in enumerate(PROTOCOLS, 1):
        if protocol.id == protocol_id:
            return index
    return 0


def by_index(index: int) -> BmsProtocol | None:
    try:
        return PROTOCOLS[int(index) - 1] if int(index) >= 1 else None
    except (TypeError, ValueError, IndexError):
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
    """Protocols worth probing for an advertisement (best first, no duplicates)."""
    out: list[BmsProtocol] = []
    if adv is not None:
        matched = match_adv(adv)
        if matched:
            out.append(matched)
    services = {u.lower() for u in (adv.service_uuids if adv else ())}
    for protocol in PROTOCOLS:
        if protocol in out:
            continue
        if not services or any(u.lower() in services for u in protocol.service_uuids):
            out.append(protocol)
    return out


def display_name(name: str | None) -> str:
    raw = (name or "").strip()
    protocol = match_name(raw)
    return protocol.display_name(raw) if protocol else raw
