"""Lazy window: the tray runs without WebView2, the UI lives in a child."""
import io
import sys
import tempfile
import threading
import types
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import pp_monitor as pq
import desktop as desktop_module
import runtime

runtime.app = pq


def make_shell(config=None):
    cfg = {} if config is None else config
    return pq.DesktopShell(
        root=ROOT,
        data_dir_fn=lambda: ROOT / "data",
        config_fn=lambda: cfg,
        lock=threading.Lock(),
        groups_service=mock.Mock(groups=[]),
        devices_fn=lambda: {},
        federation=mock.Mock(),
        device_lookup=lambda *a, **k: ({}, {}),
        merge_same_device=lambda: False,
        remote_groups=lambda: [],
    )


class LazyConfigTest(unittest.TestCase):
    def test_enabled_by_default(self):
        self.assertTrue(make_shell({}).lazy_window_enabled())

    def test_can_be_disabled(self):
        shell = make_shell({"ui": {"tray": {"lazyWindow": False}}})
        self.assertFalse(shell.lazy_window_enabled())

    def test_broken_config_keeps_the_safe_default(self):
        def fail():
            raise OSError("no config")
        shell = make_shell({})
        shell.config_fn = fail
        self.assertTrue(shell.lazy_window_enabled())


class UiCommandTest(unittest.TestCase):
    def test_frozen_uses_the_executable(self):
        with mock.patch.object(sys, "frozen", True, create=True):
            command = make_shell({}).ui_command("127.0.0.1", 8791)
        self.assertEqual(command, [sys.executable, "--ui-only",
                                   "--host", "127.0.0.1", "--port", "8791"])

    def test_source_run_keeps_the_script(self):
        with mock.patch.object(sys, "frozen", False, create=True), \
                mock.patch.object(sys, "argv", [r"C:\pp\pp_monitor.py"]):
            command = make_shell({}).ui_command("0.0.0.0", 9000)
        self.assertEqual(command, [sys.executable, r"C:\pp\pp_monitor.py",
                                   "--ui-only", "--host", "0.0.0.0",
                                   "--port", "9000"])

    def test_settings_flag_opens_the_child_into_settings(self):
        with mock.patch.object(sys, "frozen", True, create=True):
            command = make_shell({}).ui_command("127.0.0.1", 8791, settings=True)
        self.assertEqual(command, [sys.executable, "--ui-only",
                                   "--host", "127.0.0.1", "--port", "8791",
                                   "--ui-settings"])


class SpawnUiTest(unittest.TestCase):
    def test_spawns_one_child_and_reuses_it(self):
        shell = make_shell({})
        proc = mock.Mock()
        proc.poll.return_value = None
        with mock.patch.object(desktop_module.subprocess, "Popen", return_value=proc) as popen:
            shell.spawn_ui("127.0.0.1", 8791)
            shell.spawn_ui("127.0.0.1", 8791)
        popen.assert_called_once()
        self.assertTrue(shell.ui_alive())

    def test_spawns_again_after_the_child_exits(self):
        shell = make_shell({})
        proc = mock.Mock()
        proc.poll.return_value = None
        with mock.patch.object(desktop_module.subprocess, "Popen", return_value=proc) as popen:
            shell.spawn_ui("127.0.0.1", 8791)
            proc.poll.return_value = 0
            self.assertFalse(shell.ui_alive())
            shell.spawn_ui("127.0.0.1", 8791)
        self.assertEqual(popen.call_count, 2)

    def test_startup_error_is_reported_without_crashing(self):
        shell = make_shell({})
        with mock.patch.object(desktop_module.subprocess, "Popen",
                               side_effect=OSError("no exe")), \
                mock.patch("builtins.print") as printed:
            shell.spawn_ui("127.0.0.1", 8791)
        self.assertFalse(shell.ui_alive())
        self.assertTrue(printed.called)

    def test_settings_spawn_passes_the_deep_link_flag(self):
        shell = make_shell({})
        proc = mock.Mock()
        proc.poll.return_value = None
        with mock.patch.object(desktop_module.subprocess, "Popen",
                               return_value=proc) as popen:
            shell.spawn_ui("127.0.0.1", 8791, settings=True)
        self.assertIn("--ui-settings", popen.call_args[0][0])


class OpenDashboardTest(unittest.TestCase):
    def test_focuses_an_open_window_instead_of_spawning(self):
        shell = make_shell({})
        with mock.patch.object(shell, "focus_ui", return_value=True), \
                mock.patch.object(shell, "spawn_ui") as spawn:
            shell.open_dashboard("127.0.0.1", 8791)
        spawn.assert_not_called()

    def test_starts_the_window_when_none_is_open(self):
        shell = make_shell({})
        with mock.patch.object(shell, "focus_ui", return_value=False), \
                mock.patch.object(shell, "spawn_ui") as spawn:
            shell.open_dashboard("127.0.0.1", 8791)
        spawn.assert_called_once_with("127.0.0.1", 8791)


class OpenSettingsTest(unittest.TestCase):
    def test_reopens_the_window_on_the_settings_page(self):
        shell = make_shell({})
        with mock.patch.object(shell, "close_ui") as close, \
                mock.patch.object(shell, "ui_window_exists", return_value=False), \
                mock.patch.object(shell, "spawn_ui") as spawn:
            shell.open_settings("127.0.0.1", 8791)
        close.assert_called_once()
        spawn.assert_called_once_with("127.0.0.1", 8791, settings=True)


class CloseUiTest(unittest.TestCase):
    def test_terminates_the_spawned_child(self):
        shell = make_shell({})
        proc = mock.Mock()
        proc.poll.return_value = None
        shell._ui_proc = proc
        shell.close_ui()
        proc.terminate.assert_called_once()
        self.assertIsNone(shell._ui_proc)

    def test_posts_wm_close_to_an_untracked_window(self):
        shell = make_shell({})
        user32 = mock.Mock()
        user32.FindWindowW.return_value = 42
        ctypes = mock.Mock()
        ctypes.windll.user32 = user32
        with mock.patch.dict(sys.modules, {"ctypes": ctypes}), \
                mock.patch.object(sys, "platform", "win32"):
            shell.close_ui("Power Peasant")
        user32.PostMessageW.assert_called_once_with(42, 0x0010, 0, 0)


class RestartCommandTest(unittest.TestCase):
    def test_window_is_reopened_by_default(self):
        with mock.patch.object(sys, "frozen", True, create=True), \
                mock.patch.object(sys, "argv", [r"C:\PowerPeasant.exe",
                                                "--port", "8791"]):
            command = pq.restart_command(2.0)
        self.assertEqual(command, [sys.executable, "--restart-delay", "2.0",
                                   "--port", "8791"])
        self.assertNotIn("--tray", command)

    def test_tray_only_restart_drops_control_flags(self):
        with mock.patch.object(sys, "frozen", True, create=True), \
                mock.patch.object(sys, "argv",
                                  [r"C:\PowerPeasant.exe", "--tray",
                                   "--ui-only", "--port", "8791"]):
            command = pq.restart_command(2.0, tray_only=True)
        self.assertEqual(command, [sys.executable, "--restart-delay", "2.0",
                                   "--tray", "--port", "8791"])


class RuntimeHooksTest(unittest.TestCase):
    """runtime.py drives the shell through these module-level hooks."""

    def test_lazy_window_hooks_are_exported(self):
        for name in ("lazy_window_enabled", "spawn_ui", "open_dashboard",
                     "close_ui", "run_tray", "ui_window_exists", "focus_ui"):
            self.assertTrue(callable(getattr(pq, name, None)), name)


class Win32WindowTest(unittest.TestCase):
    def fake_ctypes(self, hwnd=42, iconic=False):
        ctypes = mock.Mock()
        user32 = ctypes.windll.user32
        user32.FindWindowW.return_value = hwnd
        user32.IsIconic.return_value = iconic
        return ctypes, user32

    def test_other_platforms_have_no_native_window(self):
        shell = make_shell({})
        with mock.patch.object(sys, "platform", "linux"):
            self.assertFalse(shell.ui_window_exists())
            self.assertFalse(shell.focus_ui())

    def test_existing_window_is_detected(self):
        shell = make_shell({})
        ctypes, _user32 = self.fake_ctypes()
        with mock.patch.dict(sys.modules, {"ctypes": ctypes}), \
                mock.patch.object(sys, "platform", "win32"):
            self.assertTrue(shell.ui_window_exists())

    def test_focus_restores_a_minimized_window(self):
        shell = make_shell({})
        ctypes, user32 = self.fake_ctypes(iconic=True)
        with mock.patch.dict(sys.modules, {"ctypes": ctypes}), \
                mock.patch.object(sys, "platform", "win32"):
            self.assertTrue(shell.focus_ui())
        user32.ShowWindow.assert_called_once_with(42, 9)
        user32.SetForegroundWindow.assert_called_once_with(42)

    def test_missing_window_is_not_focused(self):
        shell = make_shell({})
        ctypes, user32 = self.fake_ctypes(hwnd=0)
        with mock.patch.dict(sys.modules, {"ctypes": ctypes}), \
                mock.patch.object(sys, "platform", "win32"):
            self.assertFalse(shell.focus_ui())
        user32.SetForegroundWindow.assert_not_called()


class RunTrayTest(unittest.TestCase):
    def make_tray(self, shell, ready=True, error=None):
        state = {"ready": False, "quitting": False}
        icon = mock.Mock()

        def tray_setup(_icon):
            state["ready"] = ready

        def run(setup=None):
            if error is not None:
                raise error
            if setup is not None:
                setup(icon)

        icon.run.side_effect = run
        return icon, state, tray_setup

    def test_ready_tray_starts_the_window(self):
        shell = make_shell({})
        icon, state, tray_setup = self.make_tray(shell)
        opened = mock.Mock()
        with mock.patch.object(shell, "create_tray",
                               return_value=(icon, state, tray_setup)):
            self.assertTrue(shell.run_tray(lambda: None, on_ready=opened))
        opened.assert_called_once()

    def test_invisible_icon_reports_failure(self):
        shell = make_shell({})
        icon, state, tray_setup = self.make_tray(shell, ready=False)
        with mock.patch.object(shell, "create_tray",
                               return_value=(icon, state, tray_setup)):
            self.assertFalse(shell.run_tray(lambda: None))

    def test_tray_loop_error_reports_failure(self):
        shell = make_shell({})
        icon, state, tray_setup = self.make_tray(shell, error=OSError("boom"))
        with mock.patch.object(shell, "create_tray",
                               return_value=(icon, state, tray_setup)):
            self.assertFalse(shell.run_tray(lambda: None))


class InheritedArgsTest(unittest.TestCase):
    def test_control_flags_are_not_inherited(self):
        argv = [r"C:\PowerPeasant.exe", "--tray", "--ui-only", "--ui-settings",
                "--restart-delay", "5", "--port", "8791"]
        with mock.patch.object(sys, "argv", argv):
            self.assertEqual(desktop_module.DesktopShell._inherited_args(),
                             ["--port", "8791"])


class RestartProcessTest(unittest.TestCase):
    def restart(self, shell, window_open):
        with mock.patch.object(shell, "ui_window_exists", return_value=window_open), \
                mock.patch.object(shell, "close_ui") as close, \
                mock.patch.object(desktop_module.subprocess, "Popen") as popen, \
                mock.patch.object(desktop_module.os, "_exit",
                                  side_effect=SystemExit) as exit_, \
                mock.patch.object(sys, "frozen", True, create=True), \
                mock.patch.object(sys, "argv", [r"C:\PowerPeasant.exe"]):
            with self.assertRaises(SystemExit):
                shell.restart_process()
        exit_.assert_called_once_with(0)
        return close, popen.call_args[0][0]

    def test_lazy_restart_with_an_open_window_closes_it(self):
        shell = make_shell({"ui": {"tray": {"lazyWindow": True}}})
        close, command = self.restart(shell, window_open=True)
        close.assert_called_once()
        self.assertNotIn("--tray", command)

    def test_lazy_restart_without_a_window_stays_in_the_tray(self):
        shell = make_shell({"ui": {"tray": {"lazyWindow": True}}})
        close, command = self.restart(shell, window_open=False)
        close.assert_called_once()
        self.assertIn("--tray", command)

    def test_classic_restart_keeps_the_window_mode(self):
        shell = make_shell({"ui": {"tray": {"lazyWindow": False}}})
        close, command = self.restart(shell, window_open=True)
        close.assert_not_called()
        self.assertNotIn("--tray", command)


class SetupLoggingTest(unittest.TestCase):
    def call(self, tmp, name="monitor.log", rotate=True, frozen=True):
        with mock.patch.object(sys, "frozen", frozen, create=True), \
                mock.patch.object(pq, "DATA_DIR", Path(tmp)), \
                mock.patch.object(pq, "log_event") as logged, \
                mock.patch.object(sys, "stdout", io.StringIO()), \
                mock.patch.object(sys, "stderr", io.StringIO()):
            runtime.setup_logging(name, rotate)
            try:
                sys.stdout.close()
            except Exception:
                pass
        return logged

    def test_frozen_start_rotates_the_named_log(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "monitor.log"
            path.write_text("old", encoding="utf-8")
            logged = self.call(tmp)
            self.assertEqual((Path(tmp) / "monitor.log.prev")
                             .read_text(encoding="utf-8"), "old")
            self.assertTrue(path.exists())
            self.assertTrue(logged.called)

    def test_rotation_can_be_skipped(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "monitor-ui.log"
            path.write_text("keep", encoding="utf-8")
            self.call(tmp, "monitor-ui.log", rotate=False)
            self.assertEqual(path.read_text(encoding="utf-8"), "keep")
            self.assertFalse((Path(tmp) / "monitor-ui.log.prev").exists())

    def test_source_runs_do_not_touch_the_log(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.call(tmp, frozen=False)
            self.assertFalse((Path(tmp) / "monitor.log").exists())


class CreateTrayTest(unittest.TestCase):
    class MenuItem:
        def __init__(self, text, action):
            self.text = text
            self.action = action

    class Menu:
        SEPARATOR = object()

        def __init__(self, *items):
            self.items = items

    class Icon:
        def __init__(self, name, icon, title, menu):
            self.name = name
            self.icon = icon
            self.title = title
            self.menu = menu
            self.stopped = False

        def stop(self):
            self.stopped = True

    def create(self, on_open=None, on_exit=None, on_settings=None, config=None):
        shell = make_shell({} if config is None else config)
        fake = types.SimpleNamespace(Icon=self.Icon, Menu=self.Menu,
                                     MenuItem=self.MenuItem)
        with mock.patch.dict(sys.modules, {"pystray": fake}), \
                mock.patch.object(shell, "_tray_image", return_value="img"):
            icon, state, setup = shell.create_tray(
                on_open or mock.Mock(), on_exit, on_settings=on_settings)
        return shell, icon, state, setup

    def test_menu_items_are_localised_and_grouped_by_separators(self):
        _shell, icon, _state, _setup = self.create()
        labels = pq.TRAY_LABELS["en"]
        items = icon.menu.items
        self.assertEqual(len(items), 7)
        self.assertEqual(items[0].text, labels["open"])
        self.assertIs(items[1], self.Menu.SEPARATOR)
        self.assertEqual(items[2].text, labels["settings"])
        self.assertEqual(items[3].text, labels["project"])
        self.assertEqual(items[4].text, labels["donate"])
        self.assertIs(items[5], self.Menu.SEPARATOR)
        self.assertEqual(items[6].text, labels["exit"])
        self.assertEqual(icon.title, "Power Peasant")

    def test_double_click_opens_the_dashboard(self):
        opened = mock.Mock()
        with mock.patch.object(desktop_module.time, "monotonic",
                               side_effect=[10.0, 10.2]):
            _shell, icon, _state, _setup = self.create(opened)
            icon()
            icon()
        opened.assert_called_once()

    def test_settings_action_uses_its_callback(self):
        on_settings = mock.Mock()
        _shell, icon, _state, _setup = self.create(on_settings=on_settings)
        icon.menu.items[2].action()
        on_settings.assert_called_once()

    def test_project_and_donate_open_their_links_in_the_browser(self):
        config = {"ui": {"about": {
            "repo": "https://example.test/project",
            "donate": "https://example.test/give"}}}
        _shell, icon, _state, _setup = self.create(config=config)
        with mock.patch.object(desktop_module.webbrowser, "open") as opened:
            icon.menu.items[3].action()
            icon.menu.items[4].action()
        self.assertEqual(opened.call_args_list, [
            mock.call("https://example.test/project"),
            mock.call("https://example.test/give"),
        ])

    def test_project_and_donate_fall_back_to_default_urls(self):
        _shell, icon, _state, _setup = self.create(config={})
        with mock.patch.object(desktop_module.webbrowser, "open") as opened:
            icon.menu.items[3].action()
            icon.menu.items[4].action()
        self.assertEqual(opened.call_args_list, [
            mock.call("https://moleculafree.github.io/power-peasant/"),
            mock.call("https://github.com/moleculafree/power-peasant?sponsor=1"),
        ])

    def test_exit_action_stops_the_icon_and_runs_the_callback(self):
        on_exit = mock.Mock()
        _shell, icon, state, _setup = self.create(on_exit=on_exit)
        icon.menu.items[6].action()
        on_exit.assert_called_once()
        self.assertTrue(icon.stopped)
        self.assertTrue(state["quitting"])


class TrayImageTest(unittest.TestCase):
    def test_logo_is_loaded_and_resized(self):
        shell = make_shell({})
        source = mock.MagicMock()
        source.convert.return_value.resize.return_value = "resized"
        image = mock.MagicMock()
        image.open.return_value.__enter__.return_value = source
        with mock.patch.dict(sys.modules, {
                "PIL": types.SimpleNamespace(Image=image)}):
            self.assertEqual(shell._tray_image(), "resized")

    def test_failure_falls_back_to_a_plain_icon(self):
        shell = make_shell({})
        image = mock.Mock()
        image.open.side_effect = OSError("missing")
        image.new.return_value = "fallback"
        with mock.patch.dict(sys.modules, {
                "PIL": types.SimpleNamespace(Image=image)}):
            self.assertEqual(shell._tray_image(), "fallback")


class OpenWindowTrayTest(unittest.TestCase):
    class Handlers(list):
        def __iadd__(self, handler):
            self.append(handler)
            return self

    def fake_window(self):
        window = mock.Mock()
        window.events = types.SimpleNamespace(
            closing=self.Handlers(), minimized=self.Handlers(),
            restored=self.Handlers(), maximized=self.Handlers())
        return window

    def open_window(self, close_to_tray=True, during_start=None, tray=True):
        shell = make_shell({"ui": {"tray": {"closeToTray": close_to_tray}}})
        window = self.fake_window()
        state = {"icon": None, "ready": False, "quitting": False,
                 "minimized": False}
        icon = mock.Mock()
        icon.run.side_effect = lambda setup: setup(icon)
        captured = {}

        def fake_create_tray(on_open, on_exit=None, on_settings=None):
            captured["open"] = on_open
            captured["settings"] = on_settings
            captured["exit"] = on_exit
            state["ready"] = True
            return icon, state, lambda _icon: None

        def start(**_kwargs):
            if during_start is not None:
                during_start(window, state, captured)

        webview = types.SimpleNamespace(
            settings={}, create_window=mock.Mock(return_value=window),
            start=mock.Mock(side_effect=start))
        with mock.patch.dict(sys.modules, {"webview": webview}):
            if tray:
                with mock.patch.object(shell, "create_tray",
                                       side_effect=fake_create_tray):
                    shell.open_window("http://127.0.0.1:1/", tray=True)
            else:
                shell.open_window("http://127.0.0.1:1/", tray=False)
        return window, state, captured

    def test_open_and_close_actions_are_wired_to_the_window(self):
        result = {}

        def during(window, state, captured):
            captured["open"]()
            result["ready"] = state["ready"]
            result["close"] = window.events.closing[0]()
            with mock.patch.object(desktop_module.os, "_exit",
                                   side_effect=SystemExit):
                with self.assertRaises(SystemExit):
                    captured["exit"]()

        window, _state, _captured = self.open_window(during_start=during)
        self.assertTrue(result["ready"])
        window.show.assert_called_once()
        self.assertFalse(result["close"])
        window.hide.assert_called_once()
        window.destroy.assert_called_once()
        window.evaluate_js.assert_any_call("ppSetHidden(true)")
        window.evaluate_js.assert_any_call("ppSetHidden(false)")

    def test_close_quits_when_close_to_tray_is_disabled(self):
        result = {}

        def during(window, _state, _captured):
            result["close"] = window.events.closing[0]()

        window, _state, _captured = self.open_window(
            close_to_tray=False, during_start=during)
        self.assertTrue(result["close"])
        window.hide.assert_not_called()
        window.evaluate_js.assert_not_called()

    def test_tray_settings_shows_the_window_and_opens_settings(self):
        def during(_window, _state, captured):
            captured["settings"]()

        window, _state, _captured = self.open_window(during_start=during)
        window.show.assert_called_once()
        window.evaluate_js.assert_any_call("openSettings()")

    def test_minimized_window_pauses_pollers_without_a_tray(self):
        def during(window, _state, _captured):
            window.events.minimized[0]()
            window.events.restored[0]()

        window, _state, _captured = self.open_window(
            tray=False, during_start=during)
        window.evaluate_js.assert_any_call("ppSetHidden(true)")
        window.evaluate_js.assert_any_call("ppSetHidden(false)")


class RuntimeAttachTest(unittest.TestCase):
    """runtime.main: --ui-only and the 'already running' attach path."""

    def run_main(self, argv, port_open=True, window_exists=False,
                 about=None):
        app = mock.MagicMock()
        app._port_open.return_value = port_open
        app._about_at.return_value = about if about is not None else {
            "name": "Power Peasant", "frozen": False}
        app.get_config.return_value = {"server": {}}
        app.ui_window_exists.return_value = window_exists
        with mock.patch.object(runtime, "app", app), \
                mock.patch.object(sys, "argv", ["pp_monitor.py"] + argv), \
                mock.patch.object(runtime, "setup_logging"):
            runtime.main()
        return app

    def test_ui_only_opens_a_window_for_the_running_server(self):
        app = self.run_main(["--ui-only"])
        app.open_window.assert_called_once_with("http://127.0.0.1:8791/",
                                                tray=False)
        app.migrate_storage_layout.assert_not_called()

    def test_ui_only_settings_opens_the_window_on_the_settings_hash(self):
        app = self.run_main(["--ui-only", "--ui-settings"])
        app.open_window.assert_called_once_with(
            "http://127.0.0.1:8791/#settings", tray=False)

    def test_ui_only_fails_softly_without_a_server(self):
        app = self.run_main(["--ui-only"], port_open=False)
        app.open_window.assert_not_called()

    def test_second_launch_attaches_instead_of_migrating(self):
        app = self.run_main(["--window"])
        app.open_window.assert_called_once()
        app.migrate_storage_layout.assert_not_called()

    def test_second_launch_focuses_an_open_window(self):
        app = self.run_main(["--window"], window_exists=True)
        app.focus_ui.assert_called_once()
        app.open_window.assert_not_called()


if __name__ == "__main__":
    unittest.main()
