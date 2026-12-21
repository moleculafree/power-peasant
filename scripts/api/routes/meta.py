"""Config/meta/update routes moved out of the Handler god object."""
from __future__ import annotations


class MetaRoutes:
    """GET /api/config, /api/meta, /api/about, /api/update and config POSTs."""

    def __init__(self, *, public_config, ui_meta, about_info,
                 check_for_update, set_view, get_config, save_config,
                 merge_cfg, clean_config, config_lock, log_event, log_misc,
                 after_save=None):
        self.public_config = public_config
        self.ui_meta = ui_meta
        self.about_info = about_info
        self.check_for_update = check_for_update
        self.set_view = set_view
        self.get_config = get_config
        self.save_config = save_config
        self.merge_cfg = merge_cfg
        self.clean_config = clean_config
        self.config_lock = config_lock
        self.log_event = log_event
        self.log_misc = log_misc
        self.after_save = after_save

    def read_config(self, handler):
        handler._reply(self.public_config())

    def read_meta(self, handler):
        handler._reply(self.ui_meta())

    def read_about(self, handler):
        handler._reply(self.about_info())

    def read_update(self, handler, query):
        force = (query.get("force") or ["0"])[0].lower() in ("1", "true", "yes")
        handler._reply(self.check_for_update(force))

    def save_view(self, handler):
        try:
            body = handler._read_json()
            view = self.set_view(body)
            handler._reply({"ok": True, "view": view, "verified": True})
        except Exception as exc:
            handler._reply_error(str(exc), 400)

    def save_config_route(self, handler):
        try:
            body = handler._read_json()
            if not isinstance(body, dict):
                raise ValueError("config must be a JSON object")
            previous = self.get_config()
            with self.config_lock:
                cfg = self.clean_config(self.merge_cfg(self.get_config(), body))
                self.save_config(cfg)
            self.log_event("settings saved", self.log_misc)
            if self.after_save is not None:
                try:
                    self.after_save(previous, cfg)
                except Exception as exc:
                    self.log_event(f"settings apply failed: {exc}", self.log_misc)
            handler._reply({"ok": True, "config": self.public_config(),
                            "verified": True})
        except Exception as exc:
            handler._reply_error(str(exc), 400)
