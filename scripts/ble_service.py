"""BLE worker lifecycle: connect, poll, register a device."""
from __future__ import annotations

import asyncio


def history_log_due(last_log: float, now: float, interval: float) -> bool:
    """A zero interval disables periodic history writes."""
    return interval > 0 and now - last_log >= interval


class BleService:
    def __init__(self, app):
        self.app = app
        self._lifecycle = None
        self._lifecycle_loop = None

    def _lifecycle_lock(self) -> asyncio.Lock:
        loop = asyncio.get_running_loop()
        if self._lifecycle is None or self._lifecycle_loop is not loop:
            self._lifecycle = asyncio.Lock()
            self._lifecycle_loop = loop
        return self._lifecycle

    def _bluetooth_enabled(self) -> bool:
        fn = getattr(self.app, "use_bluetooth", None)
        return bool(fn()) if callable(fn) else True

    async def pause_all(self):
        """Stop every BLE worker and scan for `server.useBluetooth=false`."""
        async with self._lifecycle_lock():
            tasks = []
            with self.app.LOCK:
                for addr, entry in self.app.REGISTRY.devices.items():
                    task = entry.get("task")
                    entry.update(connected=False, error="bt_disabled",
                                 error_detail=None)
                    if task is not None and not task.done():
                        tasks.append((addr, task))
                    elif task is not None:
                        entry["task"] = None
            for _addr, task in tasks:
                task.cancel()
            if tasks:
                await self.app.asyncio.gather(
                    *(task for _addr, task in tasks), return_exceptions=True)
            with self.app.LOCK:
                for addr, task in tasks:
                    entry = self.app.REGISTRY.devices.get(addr)
                    if entry is not None and entry.get("task") is task:
                        entry["task"] = None
            cancel_scan = getattr(self.app.SCAN_SERVICE, "cancel_active_scan", None)
            if callable(cancel_scan):
                scan_task = cancel_scan()
                if scan_task is not None:
                    await self.app.asyncio.gather(scan_task,
                                                  return_exceptions=True)
            self.app.log_event(
                "Bluetooth disabled in settings; local polling paused",
                self.app.LOG_MISC)

    async def resume_all(self):
        """Restart BLE workers for unpaused local devices after re-enabling."""
        async with self._lifecycle_lock():
            if not self._bluetooth_enabled():
                return
            with self.app.LOCK:
                for addr, entry in self.app.REGISTRY.devices.items():
                    if entry.get("paused"):
                        continue
                    task = entry.get("task")
                    if task is not None and not task.done():
                        continue
                    entry.update(connected=False, error="starting",
                                 error_detail=None)
                    name = entry.get("name") or addr
                    entry["task"] = self.app.asyncio.create_task(
                        self.app.worker(addr, name))
            self.app.log_event(
                "Bluetooth enabled in settings; resuming local polling",
                self.app.LOG_MISC)

    async def worker(self, addr: str, name: str):
        label = name
        retries = 0
        attempt = 0
        while True:
            if not self._bluetooth_enabled():
                self.app.set_entry(addr, connected=False, error="bt_disabled",
                                   error_detail=None)
                return
            with self.app.LOCK:
                entry = self.app.REGISTRY.devices.get(addr) or {}
                if entry.get('paused'):
                    return
                public = entry.get('name') or label
                original = entry.get('original_name') or public
                label = public
                protocol = self.app.registry.by_id(entry.get('protocol')) or self.app.registry.match_name(original)
            if protocol is None:
                self.app.set_entry(addr, connected=False, error='unsupported BMS protocol')
                self.app.log_event(f'{label}: no protocol driver for this battery', self.app.LOG_ERROR)
                await self.app.asyncio.sleep(10)
                continue
            base = (entry.get('logger').base if entry.get('logger') else '') or self.app._sanitize_csv_name(original)
            reader = self.app.bms_ble.BleReader(protocol, on_frame=lambda frame, _data: self.app.capture_raw(base, protocol.id, frame))
            attempt += 1
            dev = None
            via = 'scan'
            try:
                self.app.set_entry(addr, connected=False, error='scanning', error_detail=None, last_attempt=self.app.time.time(), attempts=attempt, protocol=protocol.id, protocol_label=protocol.label)
                self.app.log_event(f'{label}: search #{attempt} for {addr} ({protocol.label})', self.app.LOG_DEBUG)
                try:
                    dev = await self.app.BleakScanner.find_device_by_address(addr, timeout=6)
                except Exception as exc:
                    self.app.log_event(f'{label}: address lookup failed: {self.app.bms_ble.describe_error(exc)}', self.app.LOG_WARNING)
                if dev is not None:
                    rssi = getattr(dev, 'rssi', None)
                    self.app.log_event(f'{label}: found by address ({addr}' + (f', {rssi} dBm)' if rssi is not None else ')'), self.app.LOG_DEBUG)
                else:
                    self.app.log_event(f'{label}: no advertisement, searching by name', self.app.LOG_DEBUG)
                    found = await self.app.discover([original])
                    if found:
                        if found[0]['address'] != addr:
                            old, addr = (addr, found[0]['address'])
                            with self.app.LOCK:
                                if old in self.app.REGISTRY.devices and addr not in self.app.REGISTRY.devices:
                                    self.app.REGISTRY.devices[addr] = self.app.REGISTRY.devices.pop(old)
                                if old in self.app.REGISTRY.last_values and addr not in self.app.REGISTRY.last_values:
                                    self.app.REGISTRY.last_values[addr] = self.app.REGISTRY.last_values.pop(old)
                            self.app.save_known_devices(force=True)
                            self.app.save_last_values(force=True)
                            self.app.log_event(f'{label}: address changed {old} -> {addr}')
                        dev = await self.app.BleakScanner.find_device_by_address(addr, timeout=6)
                        if dev is not None:
                            rssi = getattr(dev, 'rssi', None)
                            self.app.log_event(f'{label}: found by name ({addr}' + (f', {rssi} dBm)' if rssi is not None else ')'), self.app.LOG_DEBUG)
                    if dev is None:
                        retries += 1
                        self.app.set_entry(addr, error='not in range')
                        via = 'direct'
                        self.app.log_event(f'{label}: not advertised (miss #{retries}); direct connect to {addr}', self.app.LOG_DEBUG)
                if dev is not None:
                    rssi = getattr(dev, 'rssi', None)
                    if rssi is not None:
                        self.app.SCAN_SERVICE.note_link_rssi(addr, rssi)
                adv_name = (getattr(dev, 'name', None) or '').strip() if dev else ''
                if adv_name:
                    adv_original = self.app.registry.display_name(adv_name)
                    if adv_original:
                        changed = False
                        with self.app.LOCK:
                            current = self.app.REGISTRY.devices.get(addr) or {}
                            old_name = current.get('name')
                            old_original = current.get('original_name')
                            if current and old_original != adv_original:
                                current['original_name'] = adv_original
                                if old_name in (None, '', old_original):
                                    current['name'] = adv_original
                                changed = True
                        if changed:
                            self.app.save_known_devices(force=True)
                self.app.set_entry(addr, error='connecting' if dev is not None else 'connecting (direct)')
                target = dev if dev is not None else addr
                async with self.app.BleakClient(target, timeout=20) as client:
                    await client.start_notify(protocol.notify_uuid, reader.on_notify)
                    await reader.establish(client)
                    retries = 0
                    self.app.set_entry(addr, connected=True, error=None, error_detail=None, protocol=protocol.id, protocol_label=protocol.label, connected_since=self.app.time.time())
                    self.app.mark_bluetooth_ok()
                    self.app.log_event(f'{label}: connected via {via} ({addr}, {protocol.label})')
                    fails = 0
                    while client.is_connected:
                        await self.app.SCAN_SERVICE.wait_manual_scan_done()
                        if not self._bluetooth_enabled():
                            self.app.set_entry(addr, connected=False,
                                               error="bt_disabled",
                                               error_detail=None)
                            self.app.log_event(f'{label}: Bluetooth disabled in settings, releasing link')
                            break
                        with self.app.LOCK:
                            paused = bool((self.app.REGISTRY.devices.get(addr) or {}).get('paused'))
                        if paused:
                            self.app.log_event(f'{label}: monitoring stopped, releasing Bluetooth')
                            break
                        data = await reader.read_data(client)
                        if data:
                            ts = self.app.time.time()
                            first_frame = False
                            with self.app.LOCK:
                                e = self.app.REGISTRY.devices[addr]
                                e.update(connected=True, error=None, data=data, updated=ts, protocol_ok=True, protocol=protocol.id, protocol_label=protocol.label, polls=e.get('polls', 0) + 1, misses=0, rtt_ms=reader.last_rtt_ms)
                                first_frame = e.get('polls') == 1
                                self.app.remember_last(addr, label, data, ts, protocol.id)
                                e['history'].append([round(ts, 1), round(data['pack_mv'] / 1000, 3), round(data['current_a'], 2), data['soc']] + [round(c / 1000, 3) for c in data['cells_mv']])
                                dev_log = None
                                if history_log_due(e.get('last_log', 0), ts, self.app.LOG_INTERVAL):
                                    e['last_log'] = ts
                                    dev_log = (e['logger'], data, ts)
                                self.app.refresh_groups(ts, self.app.device_lookup(merge=self.app.merge_same_device()))
                            self.app.save_last_values()
                            if first_frame:
                                self.app.save_known_devices(force=True)
                                info = await reader.read_version(client)
                                version = info.get('version') or data.get('software_version')
                                if info or version:
                                    self.app.set_entry(addr, bms_version=version, bms_hardware=info.get('hardware'))
                                    with self.app.LOCK:
                                        rec = self.app.REGISTRY.last_values.get(addr)
                                        if rec is not None:
                                            rec['bms_version'] = version
                                            rec['bms_hardware'] = info.get('hardware')
                                    self.app.save_last_values(force=True)
                                    self.app.save_known_devices(force=True)
                                    self.app.log_event(f"{label}: BMS {version or '?'} · {info.get('hardware') or 'hardware ?'}")
                            if dev_log:
                                dev_log[0].append(dev_log[1], dev_log[2])
                            print(f"[{self.app.time.strftime('%H:%M:%S')}] {label}: {data['pack_mv'] / 1000:.3f}V {data['current_a']:+.2f}A SOC {data['soc']}% cells {','.join((f'{c / 1000:.3f}' for c in data['cells_mv']))} d={data['delta_mv']}mV")
                            fails = 0
                            await self.app.asyncio.sleep(self.app.POLL_INTERVAL * self.app.random.uniform(0.9, 1.1))
                        else:
                            if self.app.SCAN_SERVICE.manual_scan_active():
                                await self.app.SCAN_SERVICE.wait_manual_scan_done()
                                continue
                            fails += 1
                            self.app.set_entry(addr, error='no/short response from BMS', misses=fails)
                            if fails >= 3:
                                break
                            await self.app.asyncio.sleep(min(8.0, 1.0 * 2 ** (fails - 1)))
                    self.app.log_event(f'{label}: link closed')
                with self.app.LOCK:
                    paused = bool((self.app.REGISTRY.devices.get(addr) or {}).get('paused'))
                if paused:
                    return
                if not self._bluetooth_enabled():
                    self.app.set_entry(addr, connected=False, error="bt_disabled",
                                       error_detail=None)
                    return
            except Exception as exc:
                detail = self.app.bms_ble.describe_error(exc)
                not_found = dev is None and self.app.bms_ble.looks_not_found(exc)
                short = 'not in range' if not_found else self.app._device_error(exc)
                if not not_found:
                    reason, message = self.app._bt_failure(exc)
                    if reason != 'error':
                        with self.app.LOCK:
                            self.app.SCAN_SERVICE.bt_status.update(ok=False, reason=reason, message=message, checked=self.app.time.time())
                self.app.set_entry(addr, connected=False, error=short, error_detail=detail, last_error_at=self.app.time.time())
                self.app.log_event(f"{label}: {('not in range' if not_found else 'connection failed')}: {detail}", self.app.LOG_WARNING)
                if not not_found:
                    self.app.traceback.print_exc()
                if dev is None and via != 'direct':
                    retries += 1
            wait = 4 if dev is not None else min(30, 4 * max(1, retries))
            await self.app.asyncio.sleep(wait * self.app.random.uniform(0.9, 1.1))

    async def register_device(self, address: str, name: str, rssi=None, last: dict | None=None, manual: bool=False, info: dict | None=None, protocol: str | None=None, paused: bool | None=None) -> bool:
        """Create a device entry and start its worker. Must be called from the event loop.

        `last` is a saved snapshot {"data", "updated"} (or None); without one the
        newest CSV row is used, so the dashboard has values before the first frame.
        Adding a battery never publishes it: only an explicit edit may set `shared`.
        """
        saved = last if isinstance(last, dict) else {}
        raw_name = self.app.registry.display_name(name)
        saved_public = str(saved.get('name') or '').strip()
        public = saved_public or raw_name
        seen_name = (self.app.SCAN_SERVICE.seen.get(address) or {}).get('name')
        saved_original = saved.get('original_name')
        if saved_original and self.app.registry.display_name(saved_original) != public:
            original = self.app.registry.display_name(saved_original)
        else:
            original = self.app.registry.display_name(seen_name or saved_original or raw_name)
        original = original or public
        seen_raw = (self.app.SCAN_SERVICE.seen.get(address) or {}).get('name')
        for known in {public, original, address, raw_name, seen_name, seen_raw}:
            if known and known in self.app.REGISTRY.ignored:
                with self.app.LOCK:
                    self.app.REGISTRY.ignored.discard(known)
                self.app.save_ignored()
        with self.app.LOCK:
            if address in self.app.REGISTRY.devices:
                return False
        log_base = self.app._resolve_log_base(public, original, saved.get('log_name'))
        logger = self.app.make_logger(self.app._sanitize_csv_name(log_base))
        seed_data, seed_updated = ({}, None)
        if isinstance(last, dict) and isinstance(last.get('data'), dict) and last['data']:
            seed_data = last['data']
            seed_updated = last.get('updated')
        if not seed_data:
            found = self.app.csv_last_record(logger)
            if found:
                seed_data, seed_updated = found
        matched = self.app.registry.match_name(original) if original else None
        resolved = protocol or (isinstance(last, dict) and last.get('protocol')) or (matched.id if matched else None)
        is_paused = bool(paused if paused is not None else isinstance(last, dict) and last.get('paused'))
        bt_off = not self._bluetooth_enabled()
        entry = {'id': address, 'name': public, 'original_name': original, 'log_name': logger.base, 'connected': False, 'error': 'paused' if is_paused else 'bt_disabled' if bt_off else 'starting', 'error_detail': None, 'updated': seed_updated, 'polls': 0, 'data': dict(seed_data), 'restored': bool(seed_data), 'manual': bool(manual or (isinstance(last, dict) and last.get('manual'))), 'protocol_ok': bool(info), 'shared': bool(isinstance(last, dict) and last.get('shared')), 'paused': is_paused, 'task': None, 'protocol': resolved, 'protocol_label': self.app.registry.label(resolved), 'bms_version': (info or {}).get('version') or (isinstance(last, dict) and last.get('bms_version')), 'bms_hardware': (info or {}).get('hardware') or (isinstance(last, dict) and last.get('bms_hardware')), 'attempts': 0, 'last_attempt': None, 'connected_since': None, 'history': self.app.deque(maxlen=self.app.HISTORY_MAX), 'logger': logger, 'last_log': 0.0}
        entry['history'].extend(self.app.load_log_points(entry['logger'], self.app.LOAD_HOURS))
        with self.app.LOCK:
            if address in self.app.REGISTRY.devices:
                return False
            self.app.REGISTRY.devices[address] = entry
        origin = '  (restored)' if last else '  (added manually)' if manual else ''
        self.app.log_event(f'{public}  {address}' + (f'  {rssi} dBm' if rssi is not None else '') + origin + ('  (last data restored)' if seed_data else '') + ('  (monitoring paused)' if is_paused else ''), self.app.LOG_MISC)
        self.app.save_known_devices(force=True)
        if not is_paused and not bt_off:
            task = self.app.asyncio.create_task(self.app.worker(address, public))
            with self.app.LOCK:
                if address in self.app.REGISTRY.devices:
                    self.app.REGISTRY.devices[address]['task'] = task
                else:
                    task.cancel()
        return True
