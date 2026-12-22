"""HTTP route table and request context (PPQ P5)."""
from __future__ import annotations

from dataclasses import dataclass


@dataclass
class RequestContext:
    """Everything a route handler will need once it leaves Handler."""
    handler: object
    url: object
    query: dict
    body: dict | None = None

    @property
    def path(self) -> str:
        return getattr(self.url, "path", "")


GET_ROUTES = {
        "/api/config": "_get_config",
        "/api/storage": "_get_storage",
        "/api/storage/progress": "_get_storage_progress",
        "/api/storage/raw": "_get_storage_raw",
        "/api/storage/raw/download": "_get_storage_raw_download",
        "/api/raw/sources": "_get_raw_sources",
        "/api/raw/frames": "_get_raw_frames",
        "/api/data": "_get_data",
        "/api/meta": "_get_meta",
        "/api/clients": "_get_clients",
        "/api/journal": "_get_journal",
        "/api/servers": "_get_servers",
        "/api/servers/sync/status": "_get_servers_sync_status",
        "/api/servers/catalog": "_get_servers_catalog",
        "/api/scan/history": "_get_scan_history",
        "/api/about": "_get_about",
        "/api/update": "_get_update",
        "/api/history": "_get_history",
        "/api/history/rows": "_get_history_rows",
        "/api/history/point": "_get_history_point",
        "/api/history/export": "_get_history_export",
    }

POST_ROUTES = {
        "/api/view": "_post_view",
        "/api/journal/clear": "_post_journal_clear",
        "/api/config": "_post_config",
        "/api/storage/raw-transfer": "_post_storage_raw_transfer",
        "/api/raw/decode": "_post_raw_decode",
        "/api/raw/import": "_post_raw_import",
        "/api/storage/vacuum": "_post_storage_vacuum",
        "/api/storage/purge": "_post_storage_purge",
        "/api/storage/switch": "_post_storage_switch",
        "/api/app/restart": "_post_app_restart",
        "/api/server/token": "_post_server_token",
        "/api/servers/token": "_post_servers_token",
        "/api/servers/sync": "_post_servers_sync",
        "/api/servers/sync/cancel": "_post_servers_sync_cancel",
        "/api/servers/hide": "_post_servers_hide",
        "/api/servers/show": "_post_servers_show",
        "/api/servers/add": "_post_servers_add",
        "/api/servers": "_post_servers",
        "/api/servers/visibility": "_post_servers_visibility",
        "/api/bluetooth/check": "_post_bluetooth_check",
        "/api/scan": "_post_scan",
        "/api/scan/clear": "_post_scan_clear",
        "/api/devices": "_post_devices",
        "/api/devices/remove": "_post_devices_remove",
        "/api/devices/forget": "_post_devices_forget",
        "/api/devices/update": "_post_devices_update",
        "/api/devices/rebuild": "_post_devices_rebuild",
        "/api/devices/share": "_post_devices_share",
        "/api/groups/share": "_post_groups_share",
        "/api/groups/fork": "_post_groups_fork",
        "/api/groups/update": "_post_groups_update",
        "/api/groups/delete": "_post_groups_delete",
        "/api/groups/restore": "_post_groups_restore",
        "/api/groups": "_post_groups",
    }


class ApiRouter:
    def __init__(self, get_routes: dict[str, str], post_routes: dict[str, str]):
        self.get_routes = dict(get_routes)
        self.post_routes = dict(post_routes)

    def dispatch_get(self, handler, url, query) -> bool:
        name = self.get_routes.get(url.path)
        if name is None:
            return False
        getattr(handler, name)(url, query)
        return True

    def dispatch_post(self, handler, url, query) -> bool:
        name = self.post_routes.get(url.path)
        if name is None:
            return False
        getattr(handler, name)(url, query)
        return True


ROUTER = ApiRouter(GET_ROUTES, POST_ROUTES)
