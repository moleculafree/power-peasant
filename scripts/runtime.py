"""Runtime: CLI, startup wiring and the monitor loop."""
from __future__ import annotations

import argparse
import asyncio
import sys
import threading
import time
import webbrowser
from http.server import ThreadingHTTPServer

app = None  # set by pp_monitor's __main__ guard


async def run(args):
    app.MAIN_LOOP = asyncio.get_running_loop()
    count = 0
    restored = app.restored_records()
    if args.device:
        needles = [n.upper() for n in args.device]
        restored = {addr: rec for addr, rec in restored.items() if any((n in (rec.get('name') or '').upper() for n in needles))}
    for addr, rec in restored.items():
        if await app.register_device(addr, rec.get('name') or addr, None, last=rec, protocol=rec.get('protocol'), paused=rec.get('paused')):
            count += 1
    if restored:
        with_data = sum((1 for rec in restored.values() if rec.get('data')))
        app.log_event(f"restored {len(restored)} known batter{('y' if len(restored) == 1 else 'ies')} ({with_data} with the last received data)", app.LOG_MISC)
    if args.device and (not count):
        try:
            initial = await app.discover(args.device)
        except Exception as exc:
            initial = []
            print(f'[-] initial scan failed: {type(exc).__name__}: {exc}')
        for d in initial:
            if await app.register_device(d['address'], d['name'], d['rssi'], last=app.LAST_VALUES.get(d['address']), protocol=d.get('protocol')):
                count += 1
    app.migrate_group_members()
    with app.LOCK:
        app.DISCOVERY_DONE = True
        lookup = app.device_lookup(merge=app.merge_same_device())
        for g in app.GROUPS_SERVICE.groups:
            g['data'] = app.aggregate(g, lookup)
    if not count:
        print("[i] no batteries configured - use '+ Battery' in the dashboard")
    # Started after restore so a remote-only hub never touches the local radio.
    if sys.platform == 'win32':
        asyncio.create_task(app.bluetooth_radio_watch())
    while True:
        await asyncio.sleep(3600)

def setup_logging(name: str = 'monitor.log', rotate: bool = True):
    """Packaged (windowed) builds have no console: mirror output to data/<name>."""
    if not getattr(sys, 'frozen', False):
        return
    try:
        app.DATA_DIR.mkdir(parents=True, exist_ok=True)
        path = app.DATA_DIR / name
        prev = app.DATA_DIR / (name + '.prev')
        if rotate and path.exists():
            try:
                if prev.exists():
                    prev.unlink()
                path.replace(prev)
            except OSError:
                pass
        stream = open(path, 'a', encoding='utf-8', errors='replace', buffering=1)
        sys.stdout = stream
        sys.stderr = stream
        app.log_event(f'Power Peasant started; log -> {path}', app.LOG_MISC)
    except OSError:
        pass

def main():
    app.enable_journal()
    app.ensure_config()
    app.ensure_server_bind_config()
    ap = argparse.ArgumentParser()
    ap.add_argument('device', nargs='*', help='name fragments, e.g. B02556 B01607 (default: all in range)')
    ap.add_argument('--host', default=None, help='HTTP bind address (default from server.host in config: 127.0.0.1; use 0.0.0.0 for LAN)')
    ap.add_argument('--port', type=int, default=None, help='HTTP port (default from server.port in config: 8791)')
    ap.add_argument('--interval', type=float, default=None, help='BLE poll interval, seconds (default from config)')
    ap.add_argument('--log-interval', type=float, default=None, help='CSV row interval, seconds, 0 = off (default from config)')
    ap.add_argument('--history-hours', type=float, default=None, help='CSV history to preload, hours (default from config)')
    ap.add_argument('--all', action='store_true', help='with CLI name fragments: also add unnamed BMS-looking devices')
    ap.add_argument('--list', action='store_true', help='scan and print batteries')
    ap.add_argument('--no-browser', action='store_true')
    ap.add_argument('--window', action='store_true', help='open the dashboard in an embedded window')
    ap.add_argument('--no-window', action='store_true', help='never open the embedded window (server mode)')
    ap.add_argument('--tray', action='store_true', help='keep running in the tray without opening a window')
    ap.add_argument('--ui-only', action='store_true', help=argparse.SUPPRESS)
    ap.add_argument('--ui-settings', action='store_true', help=argparse.SUPPRESS)
    ap.add_argument('--restart-delay', type=float, default=0.0, help=argparse.SUPPRESS)
    raw = ap.add_mutually_exclusive_group()
    raw.add_argument('--raw-log', dest='raw_log', action='store_true', help='store raw BMS frames in data/raw (diagnostics)')
    raw.add_argument('--no-raw-log', dest='raw_log', action='store_false', help='do not store raw BLE frames (overrides Settings)')
    ap.add_argument('--raw-days', type=int, default=None, help='keep raw frames for N days (default from config: 7)')
    ap.add_argument('--raw-mode', choices=('archive', 'delete'), default=None, help='archive (default) or delete raw frames older than --raw-days')
    ap.add_argument('--rebuild-csv', action='store_true', help='re-decode raw frames into the active history backend and exit')
    ap.set_defaults(raw_log=None)
    args = ap.parse_args()
    if args.restart_delay > 0:
        time.sleep(max(0.0, float(args.restart_delay)))
    app.RAW_LOG_OVERRIDE = args.raw_log
    app.RAW_DAYS_OVERRIDE = args.raw_days
    app.RAW_MODE_OVERRIDE = args.raw_mode
    srv = app.get_config().get('server', {})
    if args.host is None:
        args.host = str(srv.get('host') or '127.0.0.1')
    if args.port is None:
        args.port = int(srv.get('port') or 8791)
    if not args.host.strip():
        args.host = '127.0.0.1'
    if not 1 <= args.port <= 65535:
        raise SystemExit(f'invalid port {args.port} (expected 1..65535)')
    app.BOUND_HOST, app.BOUND_PORT = (args.host, args.port)
    app.POLL_INTERVAL = max(0.5, args.interval if args.interval is not None else float(srv.get('pollIntervalSec', 2.0)))
    app.LOG_INTERVAL = args.log_interval if args.log_interval is not None else float(srv.get('logIntervalSec', 10.0))
    app.LOAD_HOURS = max(0.1, args.history_hours if args.history_hours is not None else float(srv.get('historyHours', 2.0)))
    app.SHOW_ALL = args.all
    local = '127.0.0.1' if args.host in ('0.0.0.0', '::') else args.host
    url = f'http://{local}:{args.port}/'
    frozen = bool(getattr(sys, 'frozen', False))
    use_window = (args.window or frozen) and (not args.no_window) and (not args.list)
    # A window-only child must not rotate the shared log or repeat the startup
    # work (migrations, history, remote sync) of the running instance.
    attach = bool(args.ui_only)
    if args.ui_only:
        info = (app._about_at(args.port, local)
                if app._port_open(args.port, local) else None)
        if not (info and info.get('name') == 'Power Peasant'):
            print(f'[-] no running Power Peasant on {url}')
            return
    elif use_window and app._port_open(args.port, local):
        info = app._about_at(args.port, local)
        same_app = bool(info and info.get('name') == 'Power Peasant')
        same_kind = bool(info) and bool(info.get('frozen')) == frozen
        if same_app and same_kind:
            attach = True
        else:
            new_port = app._find_free_port(args.port + 1, local)
            if new_port:
                print(f'[!] port {args.port} is used by another instance; using {new_port}')
                args.port = new_port
                app.BOUND_PORT = new_port
                url = f'http://{local}:{new_port}/'
            elif same_app:
                attach = True
            else:
                raise SystemExit(f'ports {args.port}-{args.port + 19} are busy')
    if attach:
        setup_logging(name='monitor-ui.log')
        if app.ui_window_exists():
            # One WebView2 profile, one window: focus the open dashboard
            # instead of starting a second renderer against the same storage.
            app.focus_ui()
            print(f'[i] dashboard already open - focused ({url})')
            return
        print(f'[i] already listening on port {args.port} - opening window')
        open_url = url + ('#settings' if args.ui_settings else '')
        app.open_window(open_url, tray=False)
        return
    setup_logging(name='monitor.log')
    if args.list:
        if not app.use_bluetooth():
            print('[i] Bluetooth is disabled in settings (server.useBluetooth=false)')
            return
        for d in asyncio.run(app.discover(args.device)):
            print(f"{d['rssi']:4d} dBm  {d['address']}  {d['name']}")
        return
    app.migrate_storage_layout()
    app.prepare_csv_history()
    if args.rebuild_csv:
        bases = app.raw_journal().bases()
        if not bases:
            print('[i] rebuild: no raw frames found')
        for base in bases:
            result = app.rebuild_history_from_raw(base)
            if result.get('ok'):
                print(f"[i] rebuild {base}: {result['rows']} rows in {result['files']} file(s), skipped {result.get('skipped', 0)}")
            else:
                print(f"[!] rebuild {base}: {result.get('error')}")
        return
    try:
        app.RAW_POLICY_AT_START = (app.raw_log_days(), app.raw_log_mode())
        result = app.raw_journal().maintain(*app.RAW_POLICY_AT_START)
        if result['archived'] or result['deleted']:
            print(f"[i] raw frames: archived {result['archived']}, deleted {result['deleted']}")
    except OSError as exc:
        print(f'[-] raw frames maintenance: {exc}')

    def _raw_prune_loop():
        while True:
            time.sleep(6 * 3600)
            try:
                app.raw_journal().maintain(*app.raw_policy_effective())
            except Exception as exc:
                print(f'[-] raw frames maintenance: {exc}')
    threading.Thread(target=_raw_prune_loop, daemon=True, name='raw-prune').start()
    try:
        app.migrate_local_storage()
    except Exception as exc:
        print(f'[-] local storage: {type(exc).__name__}: {exc}')
    app.load_groups()
    app.load_ignored()
    app.load_seen()
    app.load_last_values()
    app.load_known_devices()
    try:
        app.remote_archive()
        app.load_remote_archive_cache()
        app.remote_sync().start()
    except Exception as exc:
        print(f'[-] remote archive: {type(exc).__name__}: {exc}')
    app.start_remote_poller()
    try:
        server = ThreadingHTTPServer((args.host, args.port), app.Handler)
    except OSError as exc:
        raise SystemExit(f'cannot listen on {args.host}:{args.port} ({exc}); try --port/--host <other>')
    threading.Thread(target=server.serve_forever, daemon=True).start()
    print(f'[i] dashboard: {url}   (Ctrl+C to stop)')
    if args.host in ('0.0.0.0', '::'):
        print(f'[i] bound to {args.host}:{args.port} - reachable as http://<this-host-ip>:{args.port}/')
        if str((app.get_config().get('server') or {}).get('token') or ''):
            print('[i] remote API access requires the access token (Servers -> key)')
        else:
            print('[!] no access token set - the API is open on the LAN')
    history_path = app.local_database_path() if app.storage_backend() == 'sqlite' else app.csv_dir()
    print(f'[i] history:   {history_path}  (every {app.LOG_INTERVAL:.0f}s)')
    raw_days, raw_mode = app.raw_policy_effective()
    print(f"[i] raw frames: {('on' if app.raw_log_enabled() else 'off')}  (keep {raw_days} d, {raw_mode}, {app.raw_journal().dir})")
    if use_window or args.tray:
        loop = asyncio.new_event_loop()

        def _monitor_loop():
            asyncio.set_event_loop(loop)
            try:
                loop.run_until_complete(run(args))
            except Exception as exc:
                print(f'[-] monitor loop stopped: {exc}')
        threading.Thread(target=_monitor_loop, daemon=True).start()

        def open_dashboard():
            app.open_dashboard(local, args.port)

        if use_window and app.lazy_window_enabled():
            # The tray process stays light; the window is a child process that
            # releases every WebView2 process as soon as it is closed.
            served = app.run_tray(
                open_dashboard, app.close_ui,
                on_ready=lambda: app.spawn_ui(local, args.port),
                on_settings=lambda: app.open_settings(local, args.port))
            if served:
                server.shutdown()
                return
            app.close_ui()
            try:
                app.open_window(url)
            finally:
                server.shutdown()
            return
        if use_window:
            try:
                app.open_window(url)
            finally:
                server.shutdown()
            return
        try:
            app.run_tray(
                open_dashboard, app.close_ui,
                on_settings=lambda: app.open_settings(local, args.port))
        finally:
            server.shutdown()
        return
    if not args.no_browser:
        threading.Timer(0.8, lambda: webbrowser.open(url)).start()
    try:
        asyncio.run(run(args))
    except KeyboardInterrupt:
        print('\n[+] stopped')
    finally:
        server.shutdown()
