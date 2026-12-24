// ---- add battery modal ----
let battCatalog = {};

function catalogErrorText(err){
  const text = String(err || '');
  if(/401|unauthor|token/i.test(text)) return t('srvAuthNeeded');
  if(/not responded|unreachable|timed out|refused/i.test(text)) return t('srvUnreachableShort');
  return cleanTooltipText(text, 120);
}

function batteryCandidates(){
  const map = new Map();
  (scan.items || []).forEach(i => {
    if((i.server || 'local') !== 'local') return;
    if(isBms(i) && !i.known){
      const uid = i.uid || i.address;
      map.set(uid, {
        uid, address:i.address, name:i.display_name || i.name, rssi:i.rssi, ignored:!!i.ignored,
        encrypted:!!i.encrypted,
        bms_version:i.bms_version, bms_hardware:i.bms_hardware,
        in_air:true, server:i.server || 'local', server_name:i.server_name || ''
      });
    }
  });
  (scan.seen || []).forEach(r => {
    if((r.server || 'local') !== 'local') return;
    if(!isBms(r) || r.known) return;
    const uid = r.uid || r.address;
    const c = map.get(uid);
    if(c){ c.ignored = !!r.ignored; c.name = c.name || r.display_name || r.name;
           c.encrypted = !!(c.encrypted || r.encrypted);
           c.bms_version = c.bms_version || r.bms_version;
           c.bms_hardware = c.bms_hardware || r.bms_hardware; }
    else map.set(uid, {
      uid, address:r.address, name:r.display_name || r.name, rssi:r.last_rssi, ignored:!!r.ignored,
      encrypted:!!r.encrypted,
      bms_version:r.bms_version, bms_hardware:r.bms_hardware,
      in_air:false, last_seen:r.last_seen,
      server:r.server || 'local', server_name:r.server_name || ''
    });
  });
  const local = (servers || []).find(s => s.id === 'local');
  (local && local.hidden_devices || []).forEach(d => {
    const uid = d.address || d.id;
    const c = map.get(uid);
    if(c){ c.hiddenLocal = true; c.shown = false; return; }
    map.set(uid, {
      uid, address: uid, name: d.name || uid, rssi: null, ignored: false,
      bms_version: d.bms_version, bms_hardware: d.bms_hardware,
      in_air: false, last_seen: null, server: 'local', server_name: '',
      hiddenLocal: true, shown: false, shared: !!d.shared
    });
  });
  Object.entries(battCatalog).forEach(([sid, data]) => {
    if(!data || data.error) return;
    const srv = (servers || []).find(s => s.id === sid) || {};
    const sname = serverDisplayName(srv) || (data.server && data.server.name) || sid;
    (data.devices || []).forEach(d => {
      const uid = sid + '/' + d.id;
      const shown = (devices || []).some(x => x.id === uid);
      const c = map.get(uid);
      if(c){
        c.remoteKnown = true;
        c.shown = shown;
        c.server = sid;
        c.server_name = sname;
        return;
      }
      map.set(uid, {
        uid, address: d.id, name: d.name || d.id, rssi: null, ignored: false,
        bms_version: d.bms_version, bms_hardware: d.bms_hardware,
        in_air: false, last_seen: null, server: sid, server_name: sname,
        remoteKnown: true, shown, shared: d.shared !== false
      });
    });
  });
  return [...map.values()].filter(c => !c.ignored).sort((a,b) =>
    (b.in_air?1:0)-(a.in_air?1:0) || (b.rssi||-999)-(a.rssi||-999));
}

function renderBatteryList(){
  const q = ($('bfilter').value || '').trim().toLowerCase();
  const srv = $('bserver') ? $('bserver').value : 'all';
  const list = batteryCandidates().filter(c =>
    (srv === 'all' || !srv || c.server === srv) &&
    (!q || (c.name||'').toLowerCase().includes(q) || c.address.toLowerCase().includes(q)));
  const errors = Object.entries(battCatalog)
    .filter(([sid, d]) => d && d.error && (srv === 'all' || srv === sid))
    .map(([sid, d]) => {
      const server = (servers || []).find(s => s.id === sid) || {};
      return `<div class="brow mut"><div class="nm">${esc(serverDisplayName(server) || sid)}
        <div class="mut">${esc(catalogErrorText(d.error))}</div></div></div>`;
    });
  $('blist').innerHTML = (list.length || errors.length) ? list.map(c => {
    const shown = !!c.shown;
    const action = c.remoteKnown
      ? (shown ? `<span class="badge ok">${esc(t('battOnHub'))}</span>`
               : `<button class="iconbtn mini" data-bshow="${esc(c.server)}"
                    data-bid="${esc(c.address)}">${esc(t('addDo'))}</button>`)
      : `<button class="iconbtn mini" data-badd="${esc(c.address)}"
           data-bserver="${esc(c.server)}"${c.hiddenLocal ? ' data-bhidden="1"' : ''}>${esc(t('addDo'))}</button>`;
    const sub = c.in_air ? esc(c.address)
      : c.last_seen ? `${esc(c.address)} · ${ago(c.last_seen)}` : esc(c.address);
    return `<div class="brow">
      <div class="nm">
        <div>${c.name ? esc(c.name) : esc(t('unnamed'))}${SignalBars.icon(c.rssi, false)}${lockIcon(c.encrypted)}${verBadge(c.bms_version)}${serverBadge(c)}${c.shared ? ` <span class="browshare" title="${esc(t('share'))}">⇄</span>` : ''}</div>
        <div class="mut">${sub}</div>
      </div>
      <div>${c.ignored ? `<span class="badge">${t('stRemoved')}</span>` : ''}
           ${c.remoteKnown || c.hiddenLocal ? '' : (c.in_air ? `<span class="badge ok">${t('inAir')}</span>`
                                            : `<span class="badge">${t('notInAir')}</span>`)}</div>
      ${action}
    </div>`;
  }).join('') + errors.join('')
    : `<div class="brow mut">${t('noAvailable')}</div>`;
  document.querySelectorAll('[data-badd]').forEach(b => b.onclick = () => addBattery(b));
  document.querySelectorAll('[data-bshow]').forEach(b => b.onclick = () => addRemoteBattery(b));
}

async function loadBatteryCatalog(){
  const remotes = (servers || []).filter(s => s.id !== 'local');
  battCatalog = {};
  await Promise.all(remotes.map(async s => {
    try{
      const r = await fetch('/api/servers/catalog?server=' + encodeURIComponent(s.id),
                            {cache:'no-store'});
      const d = await r.json();
      battCatalog[s.id] = (d && d.ok) ? d : {error: (d && d.error) || 'error'};
    }catch(e){
      battCatalog[s.id] = {error: String(e)};
    }
  }));
  if($('bmodal').classList.contains('show')) renderBatteryList();
}

async function addRemoteBattery(btn){
  const label = btn ? btn.textContent : '';
  if(btn){ btn.disabled = true; btn.textContent = '…'; }
  const res = await postJson('/api/servers/show', {
    server: btn.dataset.bshow, kind: 'device', id: btn.dataset.bid
  });
  if(res.ok && res.data && res.data.ok){
    showToast(t('added', {name: btn.dataset.bid}));
  } else {
    showToast(t('addFailed', {err: apiError(res)}), true);
  }
  await poll();
  renderBatteryList(); render();
  if(btn && btn.isConnected){ btn.disabled = false; btn.textContent = label; }
}

async function unhideLocalBattery(btn){
  const label = btn ? btn.textContent : '';
  if(btn){ btn.disabled = true; btn.textContent = '…'; }
  const addr = btn.dataset.badd;
  const res = await postJson('/api/devices/update', {address: addr, hidden: false});
  if(res.ok && res.data && res.data.ok){
    showToast(t('added', {name: res.data.name || addr}));
  } else {
    showToast(t('addFailed', {err: apiError(res)}), true);
  }
  await poll();
  battTs = -1;
  renderBatteryList(); render();
  if(btn && btn.isConnected){ btn.disabled = false; btn.textContent = label; }
}

// single add path for every "＋ Add" button (battery dialog and scan history)
async function addDeviceByAddr(addr, btn, server){
  const label = btn ? btn.textContent : '';
  if(btn){ btn.disabled = true; btn.textContent = '…'; }
  const res = await postJson('/api/devices', {address: addr, server: server || 'local'});
  if(res.ok && res.data && res.data.ok){
    const dup = res.data.added === false;
    showToast(t(dup ? 'alreadyAdded' : 'added', {name: res.data.name || addr}));
  } else {
    showToast(t('addFailed', {err: apiError(res)}), true);
  }
  await poll();
  battTs = -1; scanRenderedTs = -1;
  renderBatteryList(); renderScan();
  if(btn && btn.isConnected){ btn.disabled = false; btn.textContent = label; }
}

function addBattery(btn){
  if(btn.dataset.bhidden === '1') return unhideLocalBattery(btn);
  return addDeviceByAddr(btn.dataset.badd, btn, btn.dataset.bserver || 'local');
}

function ensureBatteryBluetooth(target){
  const local = (servers || []).find(s => s.id === 'local');
  if(!local || (target !== 'all' && target !== 'local')) return false;
  const bt = local.bluetooth || {};
  if(bt.ok === true) return false;
  const seq = ++battBtCheckSeq;
  if(typeof bt.ok !== 'boolean') battBtChecking = true;
  syncScanButtons();
  postJson('/api/bluetooth/check').then(async res => {
    if(seq !== battBtCheckSeq) return;
    battBtChecking = false;
    if(!res.ok || !res.data){
      if($('bmodal').classList.contains('show')) syncScanButtons();
      return;
    }
    await poll();
    if(seq !== battBtCheckSeq || !$('bmodal').classList.contains('show')) return;
    const current = $('bserver') ? $('bserver').value : 'all';
    syncScanButtons();
    if(canScanTarget(current) && scanStale(current)) manualScan(null, current);
  }).catch(() => {
    if(seq !== battBtCheckSeq) return;
    battBtChecking = false;
    if($('bmodal').classList.contains('show')) syncScanButtons();
  });
  return true;
}

function openBatteryModal(){
  $('bfilter').value = '';
  emptyPrompted = true;
  battTs = -1;
  battCatalog = {};
  syncServerSelects();
  renderBatteryList();
  $('bmodal').classList.add('show');
  setTimeout(() => $('bfilter').focus(), 50);
  loadBatteryCatalog();
  const target = ($('bserver') && $('bserver').value)
    ? $('bserver').value : 'all';
  // ensureBatteryBluetooth() probes /api/bluetooth/check when the local radio
  // is unknown and re-checks a cached failure because Bluetooth may have been
  // switched back on.
  const checking = ensureBatteryBluetooth(target);
  if(!checking){
    battBtCheckSeq++;
    battBtChecking = false;
    syncScanButtons();
  }
  poll();
  if(checking) return;
  if(canScanTarget(target) && scanStale(target)) manualScan(null, target);
}

// ---- battery edit dialog ----
let editingDevice = null;

function deviceRawId(x){
  if(!x) return '';
  const sid = x.server || 'local';
  if(x.address) return String(x.address);
  if(sid !== 'local' && String(x.id).startsWith(sid + '/'))
    return String(x.id).slice(sid.length + 1);
  return String(x.id);
}

function openDevice(x){
  if(!x) return;
  editingDevice = x;
  const remote = !!(x.remote || (x.server && x.server !== 'local'));
  const sid = x.server || 'local';
  const addr = deviceRawId(x);
  $('devtitle').textContent = t('editBattery');
  $('devname').value = x.name || '';
  $('devname').disabled = remote;
  const original = x.original_name || x.name || '';
  $('devorigin').textContent = original || '—';
  $('devorigin').title = original;
  const direct = (x.shared_direct === undefined) ? !!x.shared : !!x.shared_direct;
  $('devshare').checked = direct;
  $('devshare').disabled = remote;
  $('devsharerow').classList.toggle('disabled', remote);
  $('devmonitor').checked = !x.paused;
  $('devmonitor').disabled = remote;
  $('devmonrow').classList.toggle('disabled', remote);
  $('devremotehint').style.display = remote ? '' : 'none';
  const srv = (servers || []).find(s => s.id === sid);
  const serverName = srv ? serverDisplayName(srv) : (x.server_name || 'Local');
  $('devmac').textContent = addr;
  $('devver').textContent = x.bms_version || '—';
  $('devver').title = hardwareLabel(x.bms_hardware);
  $('devproto').textContent = x.protocol_label || '—';
  const st = connState(x);
  const status = st === 'live' ? t('online')
    : st === 'paused' ? t('monitorPaused')
    : st === 'offline' ? (deviceErrorText(x) || t('offline'))
    : t('connecting');
  const dot = st === 'live' ? 'on'
    : (st === 'offline' ? 'off' : (st === 'paused' ? 'paused' : 'wait'));
  $('devstatus').innerHTML = `<span class="dot ${dot}"></span>${esc(status)}`;
  $('devserver').textContent = serverName;
  if(x.updated){
    $('devupdated').textContent = ago(x.updated);
    $('devupdated').title = new Date(x.updated * 1000).toLocaleString();
  } else {
    $('devupdated').textContent = '—';
    $('devupdated').title = '';
  }
  const memberKeys = new Set([x.name, x.id, addr, `${sid}/${addr}`].filter(Boolean));
  const memberOf = (groups || []).filter(g =>
    Array.isArray(g.members) && g.members.some(m => memberKeys.has(String(m))));
  $('devgroups').innerHTML = memberOf.length
    ? memberOf.map(g => `<span class="devgroup">${esc(g.name)}</span>`).join('')
    : `<span class="mut">—</span>`;
  const sources = Array.isArray(x.sources) ? x.sources : [];
  $('devsources').innerHTML = sources.length
    ? sources.map(s => {
        const label = s.server_name || s.name || s.id || '';
        const state = s.connected ? '' : ` · ${t('offline')}`;
        return `<span class="devgroup" title="${esc(s.original_name || s.name || '')}">${esc(label)}${esc(state)}</span>`;
      }).join('')
    : `<span class="mut">—</span>`;
  $('devsave').style.display = remote ? 'none' : '';
  $('devsave').disabled = false;
  $('devraw').style.display = '';
  $('devforget').style.display = remote ? 'none' : '';
  $('devmodal').classList.add('show');
  setTimeout(() => { if(!remote) $('devname').focus(); }, 50);
}

function closeDevice(){ $('devmodal').classList.remove('show'); editingDevice = null; }

async function copyDeviceDetail(id, copiedKey){
  const el = $(id);
  const value = String((el && el.textContent) || '').trim();
  if(!value || value === '—') return;
  try{
    await navigator.clipboard.writeText(value);
    showToast(t(copiedKey));
  }catch(e){
    showToast(t('viewSaveFailed'), true);
  }
}

async function saveDevice(){
  const x = editingDevice;
  if(!x || x.remote) return;
  const addr = deviceRawId(x);
  const name = $('devname').value.trim();
  if(!name){ $('devname').focus(); return; }
  const res = await postJson('/api/devices/update',
    {address: addr, name, shared: $('devshare').checked,
     paused: !$('devmonitor').checked});
  if(res.ok && res.data && res.data.ok){
    closeDevice();
    await poll();
    select(x.id);
  } else {
    showToast(t('viewSaveFailed'), true);
  }
}

async function deleteChip(id){
  setMenu(false);
  closeAddMenu();
  const key = String(id);
  const item = (groups || []).find(g => String(g.id) === key)
            || (devices || []).find(d => String(d.id) === key);
  if(!item) return;
  const keep = sel;
  if(item.kind === 'group'){
    editing = item;
    await deleteGroup();
  } else {
    editingDevice = item;
    await deleteDevice();
  }
  // deleting an unselected chip must not drop the page the user was on
  if(keep && String(keep) !== key &&
     ((groups || []).some(g => String(g.id) === String(keep)) ||
      (devices || []).some(d => String(d.id) === String(keep)))){
    sel = keep;
    render();
  }
}


async function deleteDevice(){
  const x = editingDevice;
  if(!x) return;
  const local = (x.server || 'local') === 'local';
  const direct = (x.shared_direct === undefined) ? !!x.shared : !!x.shared_direct;
  const via = Array.isArray(x.shared_via) ? x.shared_via.filter(Boolean) : [];
  let answer;
  if(local){
    const stopLabel = x.paused ? '' : t('alsoStopMonitoring');
    const unshareLabel = direct ? t('alsoUnshare') : '';
    const text = via.length
      ? t('confirmHideGroupShared', {name:x.name, list: via.join(', ')})
      : (direct ? t('confirmHideSharedLocal', {name:x.name})
                : t('confirmHideLocal', {name:x.name}));
    if(stopLabel || unshareLabel){
      answer = await askConfirmExtra(t('confirmRemoveTitle'), text,
        t('remove'), unshareLabel, stopLabel);
    } else {
      answer = {ok: await askConfirm(t('confirmRemoveTitle'), text, t('remove')),
                extra: false, extra2: false};
    }
  } else {
    answer = {ok: await askConfirm(t('confirmRemoveTitle'),
      t('confirmRemoveRemote', {name:x.name}), t('remove')),
      extra: false, extra2: false};
  }
  if(!answer.ok) return;
  const sid = x.server || 'local';
  const addr = deviceRawId(x);
  const res = local
    ? await postJson('/api/devices/update',
        {address: addr, hidden: true, ...(answer.extra ? {shared: false} : {}),
         ...(answer.extra2 ? {paused: true} : {})})
    : await postJson('/api/servers/hide', {
        server: sid, kind: 'device', id: addr, hidden: true
      });
  if(res.ok && res.data && res.data.ok){
    forgetChartView(x.id);
    closeDevice();
    sel = null;
    await poll();
  } else {
    showToast(t('viewSaveFailed'), true);
  }
}

// ---- forget battery (permanent removal from the dashboard and Available) ----
async function forgetDevice(){
  const x = editingDevice;
  if(!x || x.remote || (x.server || 'local') !== 'local') return;
  const addr = deviceRawId(x);
  const name = x.name || addr;
  const answer = await askConfirmExtra(
    t('forgetBatteryTitle'),
    t('forgetBatteryText', {name}),
    t('forgetBatteryAction'),
    t('forgetDeleteHistory'),
    t('forgetDeleteRaw'));
  if(!answer || !answer.ok) return;
  const res = await postJson('/api/devices/forget', {
    address: addr,
    deleteHistory: !!answer.extra,
    deleteRaw: !!answer.extra2
  });
  if(res.ok && res.data && res.data.ok){
    forgetChartView(x.id);
    forgetChartView(addr);
    closeDevice();
    sel = null;
    await poll();
    showToast(t('batteryForgotten', {name}));
  } else {
    showToast(t('viewSaveFailed'), true);
  }
}

// ---- rebuild history from raw frames ----
function openRebuild(){
  if(!editingDevice) return;
  $('rebuildperiod').value = 'all';
  $('rebuildcustom').hidden = true;
  const now = Date.now() / 1000;
  $('rebuildfrom').value = toLocalInput(now - 86400);
  $('rebuildto').value = toLocalInput(now);
  $('rebuildmodal').classList.add('show');
}

function closeRebuild(){
  $('rebuildmodal').classList.remove('show');
}

function rebuildPeriod(){
  const value = $('rebuildperiod').value;
  if(value === 'custom'){
    return {from: fromLocalInput($('rebuildfrom').value),
            to: fromLocalInput($('rebuildto').value)};
  }
  if(value === 'all') return {from: null, to: null};
  const span = Number(value);
  const to = Date.now() / 1000;
  return {from: Number.isFinite(span) && span > 0 ? to - span : null, to};
}

async function applyRebuild(){
  const x = editingDevice;
  if(!x) return;
  const period = $('rebuildperiod').value;
  const {from, to} = rebuildPeriod();
  if(period === 'custom' && (from === null || to === null || from >= to)){
    showToast(t('rebuildInvalid'), true);
    return;
  }
  $('rebuildmodal').classList.remove('show');
  runStorageAction('rebuildTitle', async () => {
    const body = {address: x.id};
    if(from !== null) body.from = from;
    if(to !== null) body.to = to;
    const res = await postJson('/api/devices/rebuild', body);
    const data = res.data || {};
    if(res.ok && data.ok){
      showToast(t('rebuildDone', {n: data.rows, f: data.files}));
      if(sel === x.id) loadHistory(sel);
    } else if(data.reason === 'no_permission'){
      showToast(t('rebuildRemoteDenied'), true);
    } else if(/no raw|no decodable|no stored|no csv/i.test(data.error || '')){
      showToast(t('rebuildNoRaw'), true);
    } else {
      showToast(t('rebuildFailed', {err: apiError(res)}), true);
    }
    return res;
  }, true);
}

// ---- confirm dialog ----
let askResolve = null, askExtra = false;

function askConfirm(title, text, okLabel){
  return new Promise(resolve => {
    askResolve = resolve;
    askExtra = false;
    $('qtitle').textContent = title;
    $('qtext').textContent = text;
    $('qok').textContent = okLabel || t('ok');
    $('qextrarow').style.display = 'none';
    $('qextrarow2').style.display = 'none';
    $('qextra').onchange = null;
    $('qmodal').classList.add('show');
  });
}

function askConfirmExtra(title, text, okLabel, extraLabel, extra2Label, extraNote){
  return new Promise(resolve => {
    askResolve = resolve;
    askExtra = true;
    $('qtitle').textContent = title;
    $('qtext').textContent = text;
    $('qok').textContent = okLabel || t('ok');
    $('qextralabel').textContent = extraLabel || '';
    $('qextra').checked = false;
    $('qextrarow').style.display = extraLabel ? '' : 'none';
    const syncNote = () => {
      $('qtext').textContent = (extraNote && $('qextra').checked) ? extraNote : text;
    };
    $('qextra').onchange = extraNote ? syncNote : null;
    $('qextralabel2').textContent = extra2Label || '';
    $('qextra2').checked = false;
    $('qextrarow2').style.display = extra2Label ? '' : 'none';
    $('qmodal').classList.add('show');
  });
}

function closeAsk(result){
  $('qmodal').classList.remove('show');
  if(askResolve){
    const resolve = askResolve;
    const wasExtra = askExtra;
    const extra = wasExtra && $('qextra').checked;
    const extra2 = wasExtra && $('qextra2').checked;
    askResolve = null;
    askExtra = false;
    resolve(wasExtra ? {ok: result, extra, extra2} : result);
  }
}
