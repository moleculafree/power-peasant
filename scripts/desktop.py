"""Desktop shell: pywebview window, tray icon and restart helpers."""
from __future__ import annotations

import base64
import getpass
import json
import os
import re
import subprocess
import sys
import threading
import time
import webbrowser
from pathlib import Path

from config_service import about_repo

TRAY_LABELS = {
    "uk": {
        "open": "Відкрити дашборд",
        "settings": "Налаштування",
        "project": "Сторінка проекту",
        "donate": "Донати",
        "exit": "Вийти з Power Peasant",
    },
    "en": {
        "open": "Open dashboard",
        "settings": "Settings",
        "project": "Project page",
        "donate": "Donations",
        "exit": "Exit Power Peasant",
    },
    "de": {
        "open": "Dashboard öffnen",
        "settings": "Einstellungen",
        "project": "Projektseite",
        "donate": "Spenden",
        "exit": "Power Peasant beenden",
    },
}
# Funding.yml custom links open through GitHub's sponsor dialog; ui.about.donate
# overrides this when the user configured an extra donation URL.
DONATE_URL = "https://github.com/moleculafree/power-peasant?sponsor=1"

TRAY_STATE_LABELS = {
    "uk": {"charging": "заряд", "discharging": "розряд",
           "idle": "очікування", "full": "повний заряд"},
    "en": {"charging": "charging", "discharging": "discharging",
           "idle": "idle", "full": "full charge"},
    "de": {"charging": "Laden", "discharging": "Entladen",
           "idle": "Leerlauf", "full": "voll geladen"},
}

_TRAY_STATE_KEYS = {"idle": "bmsIdle", "charging": "bmsCharging",
                    "discharging": "bmsDischarging", "full": "bmsFull"}
_TRAY_STATE_CACHE: dict[str, dict] = {}


class RawFileBridge:
    """Native file picker exposed to the dashboard through pywebview's JS API.

    WebView2 file inputs are not reliable in every desktop runtime, so the
    dashboard prefers this bridge when it runs inside the embedded window.
    """

    MAX_BYTES = 5 * 1024 * 1024
    FILTERS = ("Raw journal (*.bin;*.bin.gz;*.gz)", "All files (*.*)")

    def __init__(self, webview_module=None):
        self._webview = webview_module
        self._window = None

    def _bind(self, window):
        self._window = window

    def pick_raw_file(self):
        if self._window is None or self._webview is None:
            return {"ok": False, "error": "unavailable"}
        dialog = getattr(self._webview, "FileDialog", None)
        dialog_type = dialog.OPEN if dialog is not None else 10
        try:
            result = self._window.create_file_dialog(
                dialog_type, allow_multiple=False, file_types=self.FILTERS)
        except Exception as exc:
            return {"ok": False, "error": str(exc)}
        if not result:
            return {"ok": False, "cancelled": True}
        path = Path(result[0])
        try:
            if path.stat().st_size > self.MAX_BYTES:
                return {"ok": False, "error": "file too large"}
            data = path.read_bytes()
        except OSError as exc:
            return {"ok": False, "error": str(exc)}
        return {"ok": True, "name": path.name,
                "data_base64": base64.b64encode(data).decode("ascii")}


class DesktopShell:
    def __init__(self, *, root, data_dir_fn, config_fn, lock, groups_service,
                 devices_fn, federation, device_lookup, merge_same_device,
                 remote_groups):
        self.root = Path(root)
        self.data_dir_fn = data_dir_fn
        self.config_fn = config_fn
        self.lock = lock
        self.groups_service = groups_service
        self.devices_fn = devices_fn
        self.federation = federation
        self.device_lookup = device_lookup
        self.merge_same_device = merge_same_device
        self.remote_groups = remote_groups
        self._ui_proc = None
        self._tray_icon = None

    def tray_language(self) -> str:
        try:
            lang = str((self.config_fn().get("ui") or {}).get("language")
                       or "en")
        except Exception:
            lang = "en"
        return lang if lang in TRAY_LABELS else "en"

    def tray_labels(self) -> dict[str, str]:
        return TRAY_LABELS[self.tray_language()]

    def tray_state_label(self, state: str) -> str:
        lang = self.tray_language()
        table = _TRAY_STATE_CACHE.get(lang)
        if table is None:
            try:
                table = json.loads(
                    (self.root / "assets" / "ui" / "i18n" / f"{lang}.json")
                    .read_text(encoding="utf-8"))
            except Exception:
                table = {}
            _TRAY_STATE_CACHE[lang] = table
        return (table.get(_TRAY_STATE_KEYS.get(state, ""))
                or TRAY_STATE_LABELS[lang].get(state, state))

    @staticmethod
    def tray_state(data: dict, group: bool = False):
        current = data.get("current_a")
        if group:
            members = [m for m in (data.get("members") or [])
                       if isinstance(m, dict)]
            if members and all(m.get("connected") and m.get("full_charge")
                               for m in members):
                return "full"
        else:
            if data.get("full_charge"):
                return "full"
            state = data.get("bms_state")
            if state in ("charging", "discharging", "idle", "full"):
                return state
            state = data.get("state")
            if state in ("charging", "discharging", "idle"):
                return state
        if isinstance(current, (int, float)) and not isinstance(current, bool):
            if current > 0.05:
                return "charging"
            if current < -0.05:
                return "discharging"
            return "idle"
        return None

    def tray_target(self, selected: str):
        if selected:
            group = next((g for g in self.groups_service.groups
                          if str(g.get("id")) == selected), None)
            if group:
                return (group.get("name") or selected,
                        group.get("data") or {}, True)
            if "/" in selected:
                remote = next((g for g in self.remote_groups()
                               if str(g.get("id")) == selected), None)
                if remote:
                    return (remote.get("name") or selected,
                            remote.get("data") or {}, True)
            by_id, by_name = self.device_lookup(
                merge=self.merge_same_device())
            entry = by_id.get(selected) or by_name.get(selected)
            if entry:
                return (entry.get("name") or selected,
                        entry.get("data") or {}, False)
        for group in self.groups_service.groups:
            if group.get("hidden"):
                continue
            data = group.get("data") or {}
            if data:
                return group.get("name") or "", data, True
        by_id, _ = self.device_lookup(merge=self.merge_same_device())
        for ident, entry in by_id.items():
            data = entry.get("data") or {}
            if data:
                return entry.get("name") or ident, data, False
        return None

    def tray_tooltip(self, base: str = "Power Peasant") -> str:
        try:
            ui = self.config_fn().get("ui") or {}
            tray = ui.get("tray") or {}
            show_soc = bool(tray.get("showSoc"))
            show_state = bool(tray.get("showState"))
            selected = str((ui.get("view") or {}).get("selected") or "")
        except Exception:
            return base
        if not (show_soc or show_state):
            return base
        try:
            with self.lock:
                target = self.tray_target(selected)
        except Exception as exc:
            print(f"[-] tray: {exc}")
            return base
        if not target:
            return base
        name, data, is_group = target
        parts = []
        if show_soc:
            soc = data.get("soc")
            if isinstance(soc, (int, float)) and not isinstance(soc, bool):
                parts.append(f"{int(round(soc))}%")
        if show_state:
            state = self.tray_state(data, is_group)
            if state:
                parts.append(self.tray_state_label(state))
        if not parts:
            return base
        label = str(name or "").strip()[:64]
        text = f"{label}: {' · '.join(parts)}" if label else " · ".join(parts)
        return f"{base}\n{text}"[:127]

    @staticmethod
    def _inherited_args() -> list[str]:
        """argv without our own window/tray flags (they are re-added)."""
        skip = {"--ui-only", "--ui-settings", "--tray"}
        out = []
        argv = list(sys.argv[1:])
        index = 0
        while index < len(argv):
            arg = argv[index]
            index += 1
            if arg in skip:
                continue
            if arg == "--restart-delay":
                index += 1
                continue
            out.append(arg)
        return out

    @staticmethod
    def restart_command(delay: float = 2.0,
                        tray_only: bool = False) -> list[str]:
        """Command line that starts this application after the port is released."""
        extra = ["--tray"] if tray_only else []
        tail = extra + DesktopShell._inherited_args()
        if getattr(sys, "frozen", False):
            return [sys.executable, "--restart-delay", str(delay)] + tail
        return [sys.executable, sys.argv[0], "--restart-delay",
                str(delay)] + tail

    def restart_process(self) -> None:
        try:
            lazy = self.lazy_window_enabled()
            had_window = lazy and self.ui_window_exists()
            if lazy:
                self.close_ui()
            # Without an open window the replacement must not spawn one.
            subprocess.Popen(
                self.restart_command(tray_only=lazy and not had_window),
                close_fds=True)
            os._exit(0)
        except Exception as exc:
            print(f"[-] restart failed: {type(exc).__name__}: {exc}")

    def schedule_restart(self, delay: float = 0.8) -> None:
        """Replace the process shortly after the HTTP response is flushed."""
        threading.Timer(delay, self.restart_process).start()

    # ---------------------------------------------------- window helpers ---
    def lazy_window_enabled(self) -> bool:
        """Unload the WebView2 window when it is closed (default)."""
        try:
            ui = self.config_fn().get("ui") or {}
            return bool((ui.get("tray") or {}).get("lazyWindow", True))
        except Exception:
            return True

    def ui_command(self, host: str, port: int, settings: bool = False) -> list[str]:
        """Command line of the lightweight dashboard window process."""
        if getattr(sys, "frozen", False):
            base = [sys.executable]
        else:
            base = [sys.executable, sys.argv[0]]
        command = base + ["--ui-only", "--host", host, "--port", str(port)]
        if settings:
            command.append("--ui-settings")
        return command

    def ui_alive(self) -> bool:
        proc = self._ui_proc
        return bool(proc is not None and proc.poll() is None)

    @staticmethod
    def _set_hidden(window, hidden: bool) -> None:
        """Pause/resume the page pollers; WebView2 hides this from visibility."""
        try:
            window.evaluate_js(
                f"ppSetHidden({'true' if hidden else 'false'})")
        except Exception as exc:
            print(f"[-] window: cannot pause pollers: {exc}")

    def spawn_ui(self, host: str, port: int, settings: bool = False) -> None:
        """Start the dashboard in its own process so WebView2 dies with it."""
        if self.ui_alive():
            return
        try:
            kwargs = {"close_fds": True}
            if sys.platform == "win32":
                kwargs["creationflags"] = getattr(
                    subprocess, "CREATE_NO_WINDOW", 0)
            command = self.ui_command(host, port, settings)
            self._ui_proc = subprocess.Popen(command, **kwargs)
        except Exception as exc:
            print(f"[-] window: cannot start {type(exc).__name__}: {exc}")
            self._ui_proc = None

    @staticmethod
    def _win32_user32():
        """user32 with 64-bit-safe handle signatures (HWND is a pointer)."""
        import ctypes
        user32 = ctypes.windll.user32
        user32.FindWindowW.restype = ctypes.c_void_p
        user32.FindWindowW.argtypes = [ctypes.c_wchar_p, ctypes.c_wchar_p]
        return ctypes, user32

    @classmethod
    def ui_window_exists(cls, title: str = "Power Peasant") -> bool:
        if sys.platform != "win32":
            return False
        try:
            _ctypes, user32 = cls._win32_user32()
            return bool(user32.FindWindowW(None, title))
        except Exception:
            return False

    @classmethod
    def focus_ui(cls, title: str = "Power Peasant") -> bool:
        """Bring an already open dashboard to the front."""
        if sys.platform != "win32":
            return False
        try:
            ctypes, user32 = cls._win32_user32()
            hwnd = user32.FindWindowW(None, title)
            if not hwnd:
                return False
            user32.IsIconic.argtypes = [ctypes.c_void_p]
            user32.ShowWindow.argtypes = [ctypes.c_void_p, ctypes.c_int]
            user32.SetForegroundWindow.argtypes = [ctypes.c_void_p]
            if user32.IsIconic(hwnd):
                user32.ShowWindow(hwnd, 9)  # SW_RESTORE
            user32.SetForegroundWindow(hwnd)
            return True
        except Exception:
            return False

    def open_dashboard(self, host: str, port: int) -> None:
        """Tray action: focus the open window or start a fresh UI process."""
        if self.focus_ui():
            return
        self.spawn_ui(host, port)

    def close_ui(self, title: str = "Power Peasant") -> None:
        """Close the dashboard window (spawned child or any matching window)."""
        proc = self._ui_proc
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
            except Exception as exc:
                print(f"[-] window: cannot stop: {exc}")
            self._ui_proc = None
            return
        self._ui_proc = None
        if sys.platform != "win32":
            return
        try:
            ctypes, user32 = self._win32_user32()
            user32.PostMessageW.argtypes = [ctypes.c_void_p, ctypes.c_uint,
                                            ctypes.c_void_p, ctypes.c_void_p]
            hwnd = user32.FindWindowW(None, title)
            if hwnd:
                user32.PostMessageW(hwnd, 0x0010, 0, 0)  # WM_CLOSE
        except Exception as exc:
            print(f"[-] window: cannot close: {exc}")

    def _wait_ui_closed(self, timeout: float = 3.0) -> None:
        """Give a killed UI child a moment to release its window handle."""
        deadline = time.monotonic() + timeout
        while self.ui_window_exists() and time.monotonic() < deadline:
            time.sleep(0.05)

    def open_settings(self, host: str, port: int) -> None:
        """Tray Settings for lazy/tray processes: reopen the window on #settings."""
        self.close_ui()
        self._wait_ui_closed()
        self.spawn_ui(host, port, settings=True)

    # ------------------------------------------------------------- tray ---
    def project_url(self) -> str:
        try:
            about = (self.config_fn().get("ui") or {}).get("about") or {}
        except Exception:
            about = {}
        return about_repo(about.get("repo"))

    def donate_url(self) -> str:
        try:
            about = (self.config_fn().get("ui") or {}).get("about") or {}
        except Exception:
            about = {}
        extra = str(about.get("donate") or "").strip()
        return extra or DONATE_URL

    def open_url(self, url: str) -> None:
        try:
            webbrowser.open(url)
        except Exception as exc:
            print(f"[-] tray: cannot open {url}: {exc}")

    def open_project(self) -> None:
        self.open_url(self.project_url())

    def open_donate(self) -> None:
        self.open_url(self.donate_url())

    def _tray_image(self):
        from PIL import Image
        try:
            with Image.open(self.root / "assets" / "ui" / "logo.png") as source:
                image = source.convert("RGBA")
                image.load()
            return image.resize((64, 64), Image.LANCZOS)
        except Exception as exc:
            print(f"[-] tray icon: {exc}")
            return Image.new("RGBA", (64, 64), (88, 166, 255, 255))

    def create_tray(self, on_open, on_exit=None, on_settings=None):
        """Create the pystray icon and start its tooltip thread.

        Returns ``(icon, state, setup)``; the caller runs ``icon.run(setup=...)``
        because pystray needs a thread with a message pump.
        """
        import pystray

        class TrayIcon(pystray.Icon):
            """Win32 tray icon: a double click opens the dashboard."""

            def __init__(self, *args, **kwargs):
                super().__init__(*args, **kwargs)
                self._last_click = 0.0
                self._click_lock = threading.Lock()

            def __call__(self):
                now = time.monotonic()
                with self._click_lock:
                    last = self._last_click
                    double = last > 0 and (now - last) <= 0.5
                    self._last_click = 0.0 if double else now
                if double:
                    on_open()

        state = {"icon": None, "ready": False, "quitting": False,
                 "minimized": False}
        state_lock = threading.Lock()

        def quit_app(*_args):
            with state_lock:
                if state["quitting"]:
                    return
                state["quitting"] = True
                icon = state["icon"]
            if icon is not None:
                try:
                    icon.stop()
                except Exception as exc:
                    print(f"[-] tray: {exc}")
            if on_exit is not None:
                try:
                    on_exit()
                except Exception as exc:
                    print(f"[-] tray: {exc}")

        labels = self.tray_labels()
        icon = TrayIcon("PowerPeasant", self._tray_image(), "Power Peasant",
                        pystray.Menu(
                            pystray.MenuItem(
                                labels["open"], lambda *_args: on_open()),
                            pystray.Menu.SEPARATOR,
                            pystray.MenuItem(
                                labels["settings"],
                                lambda *_args: (on_settings or on_open)()),
                            pystray.MenuItem(
                                labels["project"],
                                lambda *_args: self.open_project()),
                            pystray.MenuItem(
                                labels["donate"],
                                lambda *_args: self.open_donate()),
                            pystray.Menu.SEPARATOR,
                            pystray.MenuItem(labels["exit"], quit_app),
                        ))
        state["icon"] = icon

        def tray_setup(icon):
            try:
                icon.visible = True
            except Exception as exc:
                print(f"[-] tray: cannot show the icon: {exc}")
                return
            state["ready"] = True

        def tray_status_loop():
            while not state["quitting"]:
                try:
                    title = self.tray_tooltip()
                    if title != icon.title:
                        icon.title = title
                except Exception as exc:
                    print(f"[-] tray: {exc}")
                time.sleep(2.0)

        threading.Thread(target=tray_status_loop, daemon=True,
                         name="tray-status").start()
        return icon, state, tray_setup

    def run_tray(self, on_open, on_exit=None, on_ready=None,
                 on_settings=None) -> bool:
        """Blocking tray loop without a WebView2 window (lazy mode)."""
        try:
            icon, state, tray_setup = self.create_tray(
                on_open, on_exit, on_settings=on_settings)
        except Exception as exc:
            print(f"[-] tray unavailable ({exc}); using the window mode")
            return False
        self._tray_icon = icon
        started = {"shown": False}

        def setup(icon):
            tray_setup(icon)
            started["shown"] = bool(state["ready"])
            if on_ready is None:
                return
            try:
                on_ready()
            except Exception as exc:
                print(f"[-] tray: {exc}")

        try:
            icon.run(setup=setup)
        except Exception as exc:
            print(f"[-] tray: {exc}")
            return False
        finally:
            state["quitting"] = True
            self._tray_icon = None
            try:
                icon.stop()
            except Exception:
                pass
        return started["shown"]

    def open_window(self, url: str, tray: bool = True) -> None:
        """Blocking embedded window (pywebview + WebView2 on Windows)."""
        try:
            import webview
        except Exception as exc:
            print(f"[-] embedded window unavailable ({exc}); open {url} manually")
            return
        try:
            webview.settings["ALLOW_DOWNLOADS"] = True
        except Exception as exc:
            print(f"[-] webview downloads: {exc}")
        try:
            user = re.sub(r"[^A-Za-z0-9_.-]", "_", getpass.getuser() or "user")
        except Exception:
            user = "user"
        storage = self.data_dir_fn() / "webview" / user
        try:
            storage.mkdir(parents=True, exist_ok=True)
            webview_kwargs = {"private_mode": False,
                              "storage_path": str(storage)}
        except OSError as exc:
            print(f"[-] webview cache: {exc} (using a temporary profile)")
            webview_kwargs = {}
        bridge = RawFileBridge(webview)
        window = webview.create_window(
            "Power Peasant", url, width=1120, height=840, min_size=(860, 620),
            js_api=bridge)
        bridge._bind(window)
        state = {"icon": None, "ready": False, "quitting": False,
                 "minimized": False}

        def on_minimized():
            state["minimized"] = True
            self._set_hidden(window, True)

        def on_restored():
            state["minimized"] = False
            self._set_hidden(window, False)

        def on_maximized():
            state["minimized"] = False
            self._set_hidden(window, False)

        window.events.minimized += on_minimized
        window.events.restored += on_restored
        window.events.maximized += on_maximized

        if not tray:
            webview.start(**webview_kwargs)
            return

        def show_window(*_args):
            try:
                if state["minimized"]:
                    window.restore()
                    state["minimized"] = False
                window.show()
                self._set_hidden(window, False)
            except Exception as exc:
                print(f"[-] tray: cannot show the window: {exc}")

        def show_settings(*_args):
            show_window()
            try:
                window.evaluate_js("openSettings()")
            except Exception as exc:
                print(f"[-] tray: cannot open settings: {exc}")

        def quit_app(*_args):
            try:
                window.destroy()
            except Exception as exc:
                print(f"[-] tray: cannot close the window: {exc}")
            os._exit(0)

        try:
            icon, state, tray_setup = self.create_tray(
                show_window, quit_app, on_settings=show_settings)
        except Exception as exc:
            print(f"[-] tray unavailable ({exc}); closing the window exits the app")
            webview.start(**webview_kwargs)
            return
        self._tray_icon = icon

        def close_to_tray() -> bool:
            try:
                ui = self.config_fn().get("ui") or {}
                return bool((ui.get("tray") or {}).get("closeToTray", True))
            except Exception:
                return True

        def on_closing():
            if (state["quitting"] or not state["ready"]
                    or not close_to_tray()):
                return True
            self._set_hidden(window, True)
            try:
                window.hide()
            except Exception as exc:
                print(f"[-] tray: cannot hide the window: {exc}")
                return True
            return False

        def tray_loop():
            try:
                icon.run(setup=tray_setup)
            except Exception as exc:
                print(f"[-] tray: {exc}")

        threading.Thread(target=tray_loop, daemon=True, name="tray").start()
        window.events.closing += on_closing
        window.events.minimized += on_minimized
        window.events.restored += on_restored
        window.events.maximized += on_maximized
        try:
            webview.start(**webview_kwargs)
        finally:
            state["quitting"] = True
            self._tray_icon = None
            try:
                icon.stop()
            except Exception:
                pass
