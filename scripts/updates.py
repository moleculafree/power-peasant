"""GitHub release check with a small on-disk cache.

The surrounding ``pp_monitor`` code owns the version/About information and the
``urlopen`` symbol, so they are injected per call: tests can keep patching
``pq.about_info`` and ``pq.urlopen``.
"""
from __future__ import annotations

import json
import re
import time
from urllib.request import Request, urlopen

UPDATE_API = "https://api.github.com/repos/moleculafree/power-peasant/releases/latest"
UPDATE_TTL = 24 * 3600


def version_tuple(value):
    match = re.match(r"^v?(\d+)\.(\d+)\.(\d+)$", str(value or "").strip())
    if not match:
        return None
    return tuple(int(part) for part in match.groups())


class UpdateService:
    """Compare the current version with the latest GitHub release."""

    def read_cache(self, path):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        return data if isinstance(data, dict) else None

    def save_cache(self, path, data: dict) -> None:
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(data, ensure_ascii=False),
                            encoding="utf-8")
        except OSError:
            pass

    def check(self, force: bool, *, update_file, about_fn,
              urlopen_fn=urlopen, now_fn=time.time) -> dict:
        current = str(about_fn().get("version") or "dev")
        current_tuple = version_tuple(current)
        now = now_fn()
        if current_tuple is None:
            return {"ok": True, "current": current, "update": False,
                    "disabled": True, "checked": now}

        cached = self.read_cache(update_file)
        if (not force and cached
                and cached.get("current") == current
                and now - float(cached.get("checked") or 0) < UPDATE_TTL):
            result = dict(cached)
            result["cached"] = True
            return result

        try:
            request = Request(UPDATE_API, headers={
                "Accept": "application/vnd.github+json",
                "User-Agent": f"PowerPeasant/{current}",
            })
            with urlopen_fn(request, timeout=5) as response:
                data = json.loads(response.read().decode("utf-8"))
            if not isinstance(data, dict):
                raise ValueError("unexpected release payload")
            tag = str(data.get("tag_name") or "").strip()
            latest_tuple = version_tuple(tag)
            if latest_tuple is None:
                raise ValueError(f"unexpected release tag: {tag!r}")
            latest_tag = tag if tag.lower().startswith("v") else f"v{tag}"
            url = data.get("html_url")
            if not isinstance(url, str) or not url.startswith(
                    "https://github.com/moleculafree/power-peasant/releases/"):
                url = ("https://github.com/moleculafree/power-peasant/"
                       f"releases/tag/{latest_tag}")
            result = {
                "ok": True,
                "current": current,
                "latest": latest_tag[1:],
                "latest_tag": latest_tag,
                "update": latest_tuple > current_tuple,
                "url": url,
                "published_at": data.get("published_at"),
                "checked": now,
                "cached": False,
            }
            self.save_cache(update_file, result)
            return result
        except Exception as exc:
            return {"ok": False, "current": current, "error": str(exc),
                    "checked": now, "cached": False}
