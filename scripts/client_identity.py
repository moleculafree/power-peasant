"""Client identity in the standard User-Agent and an in-memory session registry.

Every Power Peasant instance that talks to a hub identifies itself with a
single ``User-Agent`` product token::

    PowerPeasant/1.2.3 (Home%20hub)

The product part names the client kind (PowerPeasant, PowerQueenAndroid,
PowerPeasantApi, ...), the version follows ``/`` and the optional parenthesised
comment carries the URL-encoded display name.  One field, no parallel
``X-PowerPeasant-*`` headers.

The receiving server keeps a small, local-only registry of those sessions for
the dashboard's "Local connections" block.  The registry is deliberately in
memory: it describes the current process, not a historical audit log.
"""

from __future__ import annotations

import hashlib
import re
import threading
import time
from urllib.parse import quote, unquote

CLIENT_TYPES = ("hub", "web", "api")

_PRODUCT_TYPES = {
    "powerpeasant": "hub",
    "powerqueenandroid": "hub",
    "powerpeasantandroid": "hub",
    "powerpeasantapi": "api",
    "powerpeasantweb": "web",
}
_UA_RE = re.compile(
    r"^(?P<product>PowerPeasant|PowerQueenAndroid|PowerPeasantAndroid|"
    r"PowerPeasantApi|PowerPeasantWeb)"
    r"(?:/(?P<version>[^\s()]+))?"
    r"(?:\s+\((?P<name>[^)]*)\))?"
    r"(?:\s|$)",
    re.IGNORECASE,
)
CLIENT_TTL = 60.0          # seconds without a request -> idle
CLIENT_KEEP = 3600.0       # seconds to keep an idle session
CLIENT_MAX = 200           # hard cap, oldest idle sessions are dropped first

_NAME_LIMIT = 64
_VERSION_LIMIT = 32
_VERSION_RE = re.compile(r"[^0-9A-Za-z._+-]")
_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")


def _header(headers, name: str) -> str:
    """Case-insensitive header lookup for HTTPMessage and plain dicts."""
    if headers is None:
        return ""
    try:
        value = headers.get(name)
    except AttributeError:
        value = None
    if value is not None:
        return str(value)
    items = getattr(headers, "items", None)
    if items:
        try:
            for key, value in items():
                if str(key).lower() == name.lower():
                    return str(value)
        except (TypeError, ValueError):
            pass
    return ""


def encode_client_name(value) -> str:
    """Percent-encode a UTF-8 client name so it is a valid HTTP header value."""
    text = _CONTROL_RE.sub("", str(value or "")).strip()[:_NAME_LIMIT]
    return quote(text, safe="") if text else ""


def decode_client_name(value) -> str:
    """Decode and sanitise a received client name."""
    text = unquote(str(value or ""))
    text = _CONTROL_RE.sub("", text).strip()
    return text[:_NAME_LIMIT]


def sanitize_version(value) -> str:
    """Keep a short, header-safe build version."""
    return _VERSION_RE.sub("", str(value or ""))[:_VERSION_LIMIT]


def parse_user_agent(value) -> tuple[str, str, str | None]:
    """Parse ``Product/Version (name)`` into (name, version, type).

    Unknown products are left for the token/browser fallback in
    :func:`detect_type`; curl's own version is never treated as ours.
    """
    text = str(value or "")
    match = _UA_RE.match(text)
    if match:
        product = match.group("product").lower()
        kind = _PRODUCT_TYPES.get(product)
        name = decode_client_name(match.group("name") or "")
        version = sanitize_version(match.group("version") or "")
        return name, version, kind
    if "mozilla" in text.lower() or "applewebkit" in text.lower():
        return "", "", "web"
    return "", "", None


def detect_type(headers, token: str | None) -> str:
    """Client type from the User-Agent, then token/browser fallback."""
    _name, _version, kind = parse_user_agent(_header(headers, "User-Agent"))
    if kind:
        return kind
    if token:
        return "api"
    return "api"


def client_headers(name, version, kind: str = "hub") -> dict:
    """One standard User-Agent that carries the client name and version."""
    kind = kind if kind in CLIENT_TYPES else "hub"
    product = {"hub": "PowerPeasant", "api": "PowerPeasantApi",
               "web": "PowerPeasantWeb"}.get(kind, "PowerPeasant")
    version = sanitize_version(version)
    agent = product + (f"/{version}" if version else "")
    encoded = encode_client_name(name)
    if encoded:
        agent += f" ({encoded})"
    return {"User-Agent": agent}


def _token_id(token: str | None) -> str:
    """Stable, non-reversible key component; the token itself is never stored."""
    text = str(token or "")
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:12] if text else ""


class ClientRegistry:
    """Thread-safe in-memory sessions of clients that reached this server."""

    def __init__(self, ttl: float = CLIENT_TTL, keep: float = CLIENT_KEEP,
                 limit: int = CLIENT_MAX):
        self._ttl = max(1.0, float(ttl))
        self._keep = max(self._ttl, float(keep))
        self._limit = max(1, int(limit))
        self._lock = threading.Lock()
        self._sessions: dict[tuple, dict] = {}

    def clear(self):
        with self._lock:
            self._sessions.clear()

    def __len__(self):
        with self._lock:
            return len(self._sessions)

    def record(self, address: str, headers, token: str | None = None,
               now: float | None = None) -> dict:
        """Record one successful request and return its current session."""
        now = time.time() if now is None else float(now)
        ip = str(address or "").strip() or "unknown"
        name, version, kind = parse_user_agent(
            _header(headers, "User-Agent"))
        if kind is None:
            kind = "api"
        token_id = _token_id(token) or ("web" if kind == "web" else "anon")
        key = (ip, token_id)
        with self._lock:
            session = self._sessions.get(key)
            if session is None:
                session = {
                    "address": ip,
                    "name": name,
                    "type": kind,
                    "version": version,
                    "first_seen": now,
                    "last_seen": now,
                    "requests": 0,
                }
                self._sessions[key] = session
            else:
                if name:
                    session["name"] = name
                if version:
                    session["version"] = version
                session["type"] = kind
                session["last_seen"] = now
            session["requests"] += 1
            self._prune(now)
            return dict(session)

    def payload(self, now: float | None = None) -> dict:
        """Serialisable, sorted list for GET /api/clients."""
        now = time.time() if now is None else float(now)
        with self._lock:
            self._prune(now)
            rows = [dict(item) for item in self._sessions.values()]
        out = []
        for item in rows:
            first = float(item.get("first_seen") or 0)
            last = float(item.get("last_seen") or first)
            active = (now - last) <= self._ttl
            end = now if active else last
            out.append({
                **item,
                "duration": max(0.0, end - first),
                "active": active,
            })
        out.sort(key=lambda row: (not row["active"], -float(row["last_seen"]),
                                  str(row["address"])))
        return {"now": now, "clients": out}

    def _prune(self, now: float):
        cutoff = now - self._keep
        for key in [k for k, v in self._sessions.items()
                    if float(v.get("last_seen") or 0) < cutoff]:
            self._sessions.pop(key, None)
        overflow = len(self._sessions) - self._limit
        if overflow <= 0:
            return
        oldest = sorted(self._sessions.items(),
                        key=lambda item: float(item[1].get("last_seen") or 0))
        for key, _session in oldest[:overflow]:
            self._sessions.pop(key, None)
