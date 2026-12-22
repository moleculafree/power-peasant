"""Local-only routes for the raw-frame viewer."""
from __future__ import annotations

import math

from raw_viewer import DEFAULT_LIMIT, MAX_LIMIT
from remote_raw import RemoteRawError


class RawRoutes:
    def __init__(self, viewer):
        self.viewer = viewer

    def sources(self, handler, query=None):
        if not handler._require_local():
            return
        query = query or {}
        server = str((query.get("server") or ["local"])[0]).strip() or "local"
        try:
            bases = self.viewer.bases(server)
            handler._reply({"ok": True, "server": server, "bases": bases})
        except ValueError as exc:
            handler._reply_error(str(exc), 400)
        except RemoteRawError as exc:
            handler._reply_error(str(exc), 502)
        except Exception as exc:
            handler._reply_error(str(exc), 500)

    def frames(self, handler, query):
        if not handler._require_local():
            return
        base = str((query.get("base") or [""])[0]).strip()
        server = str((query.get("server") or ["local"])[0]).strip() or "local"
        before = self._float(query, "before")
        since = self._float(query, "from")
        until = self._float(query, "to")
        limit = self._int(query, "limit", DEFAULT_LIMIT, 1, MAX_LIMIT)
        if since is not None and until is not None and since > until:
            handler._reply_error("invalid period", 400)
            return
        try:
            frames = self.viewer.recent(base, before=before, limit=limit,
                                        since=since, until=until,
                                        server=server)
            handler._reply({"ok": True, "server": server, "base": base,
                            "from": since, "to": until, "frames": frames})
        except ValueError as exc:
            handler._reply_error(str(exc), 400)
        except RemoteRawError as exc:
            handler._reply_error(str(exc), 502)
        except Exception as exc:
            handler._reply_error(str(exc), 500)

    def decode(self, handler):
        if not handler._require_local():
            return
        try:
            body = handler._read_json()
            if not isinstance(body, dict):
                raise ValueError("invalid request")
            protocol = str(body.get("protocol") or "").strip().lower() or None
            text = body.get("hex") or body.get("frame_hex") or ""
            payload = self.viewer.decode_text(
                protocol, str(text),
                ts=self._finite(body.get("ts")),
                base=self._optional_text(body.get("base")),
                source=self._optional_text(body.get("source")))
            handler._reply(payload)
        except ValueError as exc:
            handler._reply_error(str(exc), 400)
        except Exception as exc:
            handler._reply_error(str(exc), 500)

    def import_journal(self, handler):
        if not handler._require_local():
            return
        try:
            body = handler._read_json()
            if not isinstance(body, dict):
                raise ValueError("invalid request")
            data = self.viewer.decode_base64(body.get("data_base64") or "")
            limit = self._int({"limit": [body.get("limit", DEFAULT_LIMIT)]},
                              "limit", DEFAULT_LIMIT, 1, MAX_LIMIT)
            result = self.viewer.import_bytes(data, limit=limit)
            handler._reply({
                "ok": True,
                "name": self._optional_text(body.get("name")) or "",
                **result,
            })
        except ValueError as exc:
            handler._reply_error(str(exc), 400)
        except Exception as exc:
            handler._reply_error(str(exc), 500)

    @staticmethod
    def _optional_text(value) -> str | None:
        text = str(value or "").strip()
        return text or None

    @staticmethod
    def _finite(value) -> float | None:
        try:
            number = float(value)
        except (TypeError, ValueError):
            return None
        return number if math.isfinite(number) else None

    @staticmethod
    def _float(query: dict, name: str) -> float | None:
        return RawRoutes._finite((query.get(name) or [""])[0])

    @staticmethod
    def _int(query: dict, name: str, default: int, low: int, high: int) -> int:
        try:
            value = int((query.get(name) or [str(default)])[0])
        except (TypeError, ValueError):
            value = default
        return max(low, min(high, value))
