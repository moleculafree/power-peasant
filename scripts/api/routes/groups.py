"""Group mutation routes moved out of the Handler god object."""
from __future__ import annotations

import uuid


class GroupRoutes:
    def __init__(self, *, sanitize_id, groups_payload, save_groups_file,
                 make_group, aggregate, device_lookup, merge_same_device,
                 groups_service, lock, server_by_id, merge_cfg, default_config,
                 get_config, clean_config, save_config, config_lock,
                 update_group, delete_group, delete_group_permanent,
                 restore_group, set_groups, log_event, log_misc):
        self.sanitize_id = sanitize_id
        self.groups_payload = groups_payload
        self.save_groups_file = save_groups_file
        self.make_group = make_group
        self.aggregate = aggregate
        self.device_lookup = device_lookup
        self.merge_same_device = merge_same_device
        self.groups_service = groups_service
        self.lock = lock
        self.server_by_id = server_by_id
        self.merge_cfg = merge_cfg
        self.default_config = default_config
        self.get_config = get_config
        self.clean_config = clean_config
        self.save_config = save_config
        self.config_lock = config_lock
        self.update_group = update_group
        self.delete_group = delete_group
        self.delete_group_permanent = delete_group_permanent
        self.restore_group = restore_group
        self.set_groups = set_groups
        self.log_event = log_event
        self.log_misc = log_misc

    def share(self, handler):
        try:
            body = handler._read_json()
            gid = self.sanitize_id(body.get("id"))
            shared = bool(body.get("shared"))
            with self.lock:
                group = next((g for g in self.groups_service.groups
                              if g["id"] == gid), None)
                if not group:
                    handler._reply_error("unknown group", 404)
                    return
                group["shared"] = shared
                payload = self.groups_payload()
            self.save_groups_file(payload)
            handler._reply({"ok": True, "id": gid, "shared": shared})
        except Exception as exc:
            handler._reply_error(str(exc), 400)

    def fork(self, handler):
        try:
            body = handler._read_json()
            server = str(body.get("server") or "")
            gid = str(body.get("id") or "")
            name = str(body.get("name") or "Group")
            mode = str(body.get("mode") or "parallel")
            raw_members = body.get("members")
            members = ([str(m) for m in raw_members]
                       if isinstance(raw_members, list) else [])
            shared = bool(body.get("shared"))
            if (not server or not gid or server == "local"
                    or not self.server_by_id(server)):
                handler._reply_error("unknown server", 404)
                return
            namespaced = [m if m.startswith(server + "/") else f"{server}/{m}"
                          for m in members]
            new_id = uuid.uuid4().hex
            with self.lock:
                group = self.make_group({"id": new_id, "name": name,
                                         "mode": mode,
                                         "members": namespaced,
                                         "shared": shared})
                group["data"] = self.aggregate(
                    group, self.device_lookup(merge=self.merge_same_device()))
                self.groups_service.groups.append(group)
                payload = self.groups_payload()
            self.save_groups_file(payload)
            with self.config_lock:
                cfg = self.merge_cfg(self.default_config, self.get_config())
                item = next((s for s in cfg["servers"]["items"]
                             if s.get("id") == server), None)
                if item:
                    hidden = set(item.get("hiddenGroups") or [])
                    hidden.add(gid)
                    item["hiddenGroups"] = sorted(hidden)
                    cfg = self.clean_config(cfg)
                    self.save_config(cfg)
            handler._reply({"ok": True, "group": {
                "id": new_id, "name": group["name"], "mode": group["mode"],
                "members": group["members"]}})
        except Exception as exc:
            handler._reply_error(str(exc), 400)

    def update(self, handler):
        try:
            body = handler._read_json()
            server = str(body.get("server") or "local")
            gid = str(body.get("id") or "")
            name = str(body.get("name") or "Group")
            mode = str(body.get("mode") or "parallel")
            raw_members = body.get("members")
            members = ([str(m) for m in raw_members]
                       if isinstance(raw_members, list) else [])
            shared = bool(body.get("shared")) if "shared" in body else None
            if not gid:
                raise ValueError("group id is required")
            if server != "local":
                handler._reply_error("remote groups are local copies", 400)
                return
            result = self.update_group(gid, name, mode, members, shared)
            if not result:
                handler._reply_error("unknown group", 404)
                return
            self.log_event(f"group saved: {name}", self.log_misc)
            handler._reply({"ok": True, "group": result})
        except Exception as exc:
            handler._reply_error(str(exc), 400)

    def delete(self, handler):
        try:
            body = handler._read_json()
            server = str(body.get("server") or "local")
            gid = str(body.get("id") or "")
            if server != "local":
                handler._reply_error("remote groups are local copies", 400)
                return
            permanent = bool(body.get("permanent"))
            ok = (self.delete_group_permanent(gid) if permanent
                  else self.delete_group(gid))
            if ok:
                action = "deleted permanently" if permanent else "removed"
                self.log_event(f"group {action}: {gid}", self.log_misc)
            handler._reply({"ok": ok, "permanent": permanent},
                           code=200 if ok else 404)
        except Exception as exc:
            handler._reply_error(str(exc), 400)

    def restore(self, handler):
        try:
            body = handler._read_json()
            gid = str(body.get("id") or "")
            ok = self.restore_group(gid)
            if ok:
                self.log_event(f"group restored: {gid}", self.log_misc)
            handler._reply({"ok": ok}, code=200 if ok else 404)
        except Exception as exc:
            handler._reply_error(str(exc), 400)

    def save_all(self, handler):
        try:
            body = handler._read_json()
            items = body.get("groups", [])
            if not isinstance(items, list):
                raise ValueError("groups must be a list")
            items = [g for g in items if isinstance(g, dict) and g.get("name")]
            saved = self.set_groups(items)
            with self.lock:
                lookup = self.device_lookup(merge=self.merge_same_device())
                for g in self.groups_service.groups:
                    g["data"] = self.aggregate(g, lookup)
            handler._reply({"ok": True, "groups": saved})
        except (ValueError, TypeError) as exc:
            handler._reply_error(str(exc), 400)
