function capLabel(x){
  const d = x.data || {};
  if(x.kind !== 'group' || !d.cap_total_ah) return '';
  const tot = ValueFormat.ampHours(d.cap_total_ah);
  const on = ValueFormat.ampHours(d.cap_online_ah || 0);
  if(d.online === d.members_total) return `${tot} Ah`;
  if(d.online === 0) return `${tot} Ah`;
  if((d.cap_known || 0) === d.members_total) return `${on} / ${tot} Ah`;
  return `${on} Ah (${d.online}/${d.members_total})`;
}

function serverBadge(x){
  if(!x || !x.server || servers.length < 2) return '';
  const name = (x.server === 'local' && (!x.server_name || x.server_name === 'Local'))
    ? t('srvLocal') : (x.server_name || x.server);
  return ` <span class="badge srvbadge" title="${esc(name)}">${esc(name)}</span>`;
}

function scanServerName(x){
  if(!x || !x.server) return '';
  if(x.server === 'local') return t('srvLocal');
  return x.server_name || x.server;
}

function protoCell(x){
  if(!isBms(x)) return '';
  return `<span class="badge grp">${esc(x.protocol_label || 'BMS')}</span>`;
}

function serverCell(x){
  const name = scanServerName(x);
  if(!name) return '';
  const srv = (servers || []).find(s => s.id === (x.server || 'local'));
  const url = srv ? serverUrl(srv) : '';
  return `<span class="mut"${url ? ` title="${esc(url)}"` : ''}>${esc(name)}</span>`;
}

function serverDisplayName(s){
  if(!s) return '';
  if(s.id === 'local' && (!s.name || s.name === 'Local')) return t('srvLocal');
  return s.name || s.url || s.id;
}

function serverUrl(s){
  if(s && s.builtin){
    const host = s.host || '127.0.0.1';
    const port = s.port || 8791;
    return `http://${host}:${port}/`;
  }
  return (s && s.url) || '';
}

function scanReasonText(reason, srv){
  if(reason === 'no_permission') return t('scanNoPermission');
  if(reason === 'offline') return t('srvUnreachableShort');
  const b = srv && srv.bluetooth;
  if(b && b.ok === false){
    if(b.reason === 'bluetooth_disabled') return t('scanNoBluetoothDisabled');
    if(b.reason === 'off') return t('btOff');
    if(b.reason === 'no_adapter') return t('btNoAdapter');
    if(b.reason === 'denied') return t('btDenied');
    if(b.reason === 'unavailable') return t('btUnavailable');
    if(b.reason) return t('btError', {msg: cleanTooltipText(b.message || b.reason, 120)});
  }
  if(reason === 'bluetooth_disabled') return t('scanNoBluetoothDisabled');
  if(reason === 'off') return t('btOff');
  if(reason === 'no_adapter') return t('btNoAdapter');
  if(reason === 'denied') return t('btDenied');
  if(reason === 'unavailable' || reason === 'error') return t('btUnavailable');
  if(reason === 'no_bluetooth') return t('scanNoBluetooth');
  return t('srvUnreachableShort');
}

function serverCanScan(s){
  if(!s) return false;
  if(s.id === 'local'){
    const btOff = !!(s.bluetooth && s.bluetooth.ok === false);
    return s.scan_allowed !== false && !btOff;
  }
  return !!s.scan_allowed;
}

function serverScanReason(s){
  if(!s) return '';
  if(s.scan_reason) return s.scan_reason;
  const b = s.bluetooth;
  if(b && b.ok === false) return b.reason || 'no_bluetooth';
  if(s.id === 'local' && !serverCanScan(s)) return 'no_bluetooth';
  return '';
}

function canScanTarget(target){
  const srv = (servers || []).find(s => s.id === target);
  return target === 'all' ? (servers || []).some(serverCanScan) : serverCanScan(srv);
}

function fillServerSelect(el, value, withAll, scanOnly){
  if(!el) return;
  const sig = lang + '|' + servers.map(s =>
    [s.id, serverDisplayName(s), scanOnly ? (serverCanScan(s) ? 1 : 0) : 1,
     s.scan_reason || ''].join('\u0001')).join('\u0002');
  if(el.dataset.sig !== sig){
    el.innerHTML = (withAll ? `<option value="all">${esc(t('allServers'))}</option>` : '')
      + servers.map(s => {
        const ok = !scanOnly || serverCanScan(s);
        const title = ok ? '' : ` title="${esc(scanReasonText(serverScanReason(s), s))}"`;
        return `<option value="${esc(s.id)}"${ok ? '' : ' disabled'}${title}>${esc(serverDisplayName(s))}</option>`;
      }).join('');
    el.dataset.sig = sig;
  }
  const usable = [...el.options].filter(o => !o.disabled);
  if(value && usable.some(o => o.value === value)) el.value = value;
  else if(usable.length) el.value = usable[0].value;
}

function syncServerSelects(){
  // History is read-only and needs no radio; only the Scan button is gated.
  fillServerSelect($('sserver'), $('sserver') ? $('sserver').value : 'all', true, false);
  fillServerSelect($('bserver'), $('bserver') ? $('bserver').value : 'all', true, false);
  syncScanButtons();
}

function syncScanButtons(){
  const pick = (el) => {
    const target = (el && el.value) ? el.value : 'all';
    if(target === 'all'){
      const list = servers || [];
      const ok = list.some(serverCanScan);
      const bad = list.filter(s => !serverCanScan(s));
      const srv = bad.find(s => serverScanReason(s)) || bad[0] || null;
      return {ok, reason: ok ? '' : serverScanReason(srv), srv, target};
    }
    const srv = (servers || []).find(s => s.id === target);
    const ok = serverCanScan(srv);
    return {ok, reason: ok ? '' : serverScanReason(srv), srv, target};
  };
  const b = pick($('bserver')), s = pick($('sserver'));
  if($('bscan')){
    const btUnknown = !(b.srv && b.srv.bluetooth
                        && typeof b.srv.bluetooth.ok === 'boolean');
    const checking = battBtChecking
      && (b.target === 'local' || b.target === 'all') && btUnknown;
    $('bscan').disabled = $('bscan').classList.contains('busy')
      || checking || !b.ok;
    $('bscan').title = checking ? t('btChecking')
      : (b.ok ? '' : scanReasonText(b.reason || 'no_permission', b.srv));
  }
  if($('sscan')){
    $('sscan').disabled = $('sscan').classList.contains('busy') || !s.ok;
    $('sscan').title = s.ok ? '' : scanReasonText(s.reason || 'no_permission', s.srv);
  }
}

function scanStale(target){
  const now = Date.now() / 1000;
  const list = (servers || []).filter(s => target === 'all' || !target || s.id === target);
  if(!list.length) return !(scan.ts && now - scan.ts < 20);
  return list.some(s => !s.scan_ts || now - Number(s.scan_ts) > 20);
}

function serverSyncBadge(s){
  const job = s && s.archive && s.archive.job;
  if(!job || (job.state !== 'running' && job.state !== 'queued')) return '';
  return `<span class="badge" data-srvsyncbadge="${esc(s.id || '')}">${esc(t('syncRunning', {done: job.devices_done || 0, total: job.devices_total || 0}))}</span>`;
}

function serverIssueText(err){
  const text = String(err || '');
  if(/unauthor|token|401|403/i.test(text)) return t('srvAuthNeeded');
  if(/unreachable|timed out|refused|not responded/i.test(text))
    return t('srvUnreachableShort');
  if(/incompatible|unexpected \/api\/data/i.test(text))
    return t('srvIncompatible');
  return cleanTooltipText(text, 120);
}

function serverStatusBadge(s){
  const st = s && s.status;
  const cls = (st === 'online' || st === 'local') ? 'ok' : (st === 'offline' ? 'bad' : '');
  const label = (st === 'local' || st === 'online') ? t('online')
              : st === 'offline' ? t('offline') : t('connecting');
  const extra = tooltip(s && s.version ? `${t('srvVersion')} ${s.version}` : '',
                        serverIssueText(s && s.error));
  return `<span class="badge ${cls}" data-srvstatus="${esc(s && s.id || '')}" title="${esc(extra)}">${esc(label)}</span>`;
}

function syncServerDraft(){
  document.querySelectorAll('[data-srvname]').forEach(inp => {
    if(srvDraft[+inp.dataset.srvname]) srvDraft[+inp.dataset.srvname].name = inp.value;
  });
  document.querySelectorAll('[data-srvurl]').forEach(inp => {
    if(!inp.disabled && srvDraft[+inp.dataset.srvurl])
      srvDraft[+inp.dataset.srvurl].url = inp.value;
  });
}

function renderServerRows(){
  const list = $('srvlist'); if(!list) return;
  list.innerHTML = srvDraft.map((s, i) => `
    <div class="srvrow" data-i="${i}">
      <input class="srvname" data-srvname="${i}" value="${esc(s.name || '')}" placeholder="${esc(t('srvNamePh'))}">
      <input class="srvurl" data-srvurl="${i}" value="${esc(serverUrl(s))}" placeholder="${s.builtin ? '' : esc(t('srvUrlPh'))}" ${s.builtin ? 'disabled' : ''} title="${s.builtin ? esc(t('srvLocalHint')) : ''}">
      <div class="srvbadges">${s.id
        ? `${serverStatusBadge(s)}${serverBtBadge(s)}${serverSyncBadge(s)}`
        : `<span class="badge">${esc(t('srvUnsaved'))}</span>`}</div>
      <div class="srvacts">
        ${s.builtin || !s.id ? '' : `<button class="iconbtn mini" type="button" data-srvvis="${i}" title="${esc(t('srvChoose'))} ${s.devices ?? 0}/${s.devices_total ?? 0}">${esc(t('srvChoose'))}</button>`}
        ${s.builtin || !s.id ? '' : `<button class="iconbtn mini" type="button" data-srvsync="${i}" title="${esc(t('syncNow'))}" ${s.status === 'online' ? '' : 'disabled'}>⟳</button>`}
        <button class="iconbtn mini${s.has_token === false ? ' tokempty' : ''}" type="button" data-srvtoken="${i}"
                title="${esc(s.has_token === false ? t('tokMissing') : t('tokenTitle'))}" ${s.id ? '' : 'disabled'}>🔑</button>
        ${s.builtin ? '' : `<button class="iconbtn mini danger" type="button" data-srvdel="${i}" title="${esc(t('del'))}">−</button>`}
      </div>
    </div>`).join('');
  list.querySelectorAll('[data-srvname]').forEach(inp =>
    inp.oninput = () => { srvDraft[+inp.dataset.srvname].name = inp.value; });
  list.querySelectorAll('[data-srvurl]').forEach(inp =>
    inp.oninput = () => { srvDraft[+inp.dataset.srvurl].url = inp.value; });
  list.querySelectorAll('[data-srvdel]').forEach(btn =>
    btn.onclick = async () => {
      syncServerDraft();
      const srv = srvDraft[+btn.dataset.srvdel];
      if(!srv) return;
      const name = serverDisplayName(srv) || srv.url || t('srvUnsaved');
      const ok = await askConfirm(t('confirmDeleteServerTitle'),
        t('confirmDeleteServer', {name}), t('del'));
      if(!ok) return;
      const i = srvDraft.indexOf(srv);
      if(i < 0) return;
      srvDraft.splice(i, 1);
      renderServerRows();
    });
  list.querySelectorAll('[data-srvvis]').forEach(btn =>
    btn.onclick = () => {
      syncServerDraft();
      const srv = srvDraft[+btn.dataset.srvvis];
      if(srv && srv.id) openVisibility(srv.id);
    });
  list.querySelectorAll('[data-srvsync]').forEach(btn =>
    btn.onclick = () => { syncServerDraft(); openSyncDialog(+btn.dataset.srvsync); });
  list.querySelectorAll('[data-srvtoken]').forEach(btn =>
    btn.onclick = () => { syncServerDraft(); openToken(+btn.dataset.srvtoken); });
}

function refreshServerBadges(){
  const list = $('srvlist'); if(!list) return;
  list.querySelectorAll('.srvrow').forEach(row => {
    const draft = srvDraft[+row.dataset.i];
    if(!draft) return;
    const live = (servers || []).find(s => s.id === draft.id) || draft;
    const box = row.querySelector('.srvbadges');
    if(!box) return;
    const badge = box.querySelector('[data-srvstatus]');
    if(badge){
      const st = live.status;
      badge.className = 'badge ' + ((st === 'online' || st === 'local') ? 'ok'
                                    : (st === 'offline' ? 'bad' : ''));
      badge.textContent = (st === 'local' || st === 'online') ? t('online')
                        : st === 'offline' ? t('offline') : t('connecting');
      badge.title = [live.version ? `${t('srvVersion')} ${live.version}` : '',
                     live.error || ''].filter(Boolean).join(' · ');
    }
    const bt = box.querySelector('[data-srvbt]');
    const btHtml = serverBtBadge(live);
    if(bt){
      if(btHtml) bt.outerHTML = btHtml; else bt.remove();
    } else if(btHtml){
      box.insertAdjacentHTML('beforeend', btHtml);
    }
    const sync = box.querySelector('[data-srvsyncbadge]');
    const syncHtml = serverSyncBadge(live);
    if(sync){
      if(syncHtml) sync.outerHTML = syncHtml; else sync.remove();
    } else if(syncHtml){
      box.insertAdjacentHTML('beforeend', syncHtml);
    }
    const syncBtn = row.querySelector('[data-srvsync]');
    if(syncBtn) syncBtn.disabled = live.status !== 'online';
  });
}

let syncServerId = null, syncTimer = null, syncPollBusy = false;
let syncLogState = '', syncLogCurrent = '', syncLogErrors = 0;

function resetSyncLog(){
  syncLogState = '';
  syncLogCurrent = '';
  syncLogErrors = 0;
  logReset($('syncoplog'));
}

function syncDays(){
  return Number((cfg && cfg.servers && cfg.servers.backfillDays) || 30);
}

function syncPeriod(){
  const on = document.querySelector('#syncperiod button.on');
  return on ? on.dataset.p : 'last';
}

function toLocalInput(ts){
  const d = new Date(ts * 1000);
  const pad = n => String(n).padStart(2, '0');
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`
    + `T${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

function fromLocalInput(value){
  const ms = Date.parse(value || '');
  return Number.isFinite(ms) ? ms / 1000 : null;
}

function syncJobText(job){
  if(!job) return t('syncNoJob');
  const done = Number(job.devices_done || 0);
  const total = Number(job.devices_total || 0);
  if(job.state === 'done') return t('syncDone');
  if(job.state === 'error') return t('syncFailed');
  return t('syncRunning', {done, total});
}

function renderSyncJob(job){
  $('syncprogress').hidden = !job;
  if(!job) return;
  $('syncstate').textContent = syncJobText(job);
  const log = $('syncoplog');
  if(job.state !== syncLogState){
    syncLogState = job.state;
    syncLogCurrent = '';
    logAdd(log, syncJobText(job));
  }
  if(job.current && job.current !== syncLogCurrent){
    syncLogCurrent = job.current;
    logAdd(log, t('syncCurrent', {name: job.current}));
  }
  const errors = job.errors || [];
  for(const error of errors.slice(syncLogErrors))
    logAdd(log, t('logErrorMessage', {text: error}));
  syncLogErrors = errors.length;
  const done = Number(job.devices_done || 0);
  const total = Number(job.devices_total || 0);
  $('syncbar').style.width = total
    ? Math.round(Math.min(100, done / total * 100)) + '%' : '35%';
  const bits = [];
  if(job.current) bits.push(t('syncCurrent', {name: job.current}));
  if(job.rows) bits.push(t('syncRows', {n: job.rows}));
  $('synccurrent').textContent = bits.join(' · ');
  $('syncerrors').textContent = (job.errors || []).join(' · ');
  const running = job.state === 'running' || job.state === 'queued';
  $('syncstart').disabled = running;
  $('synccancel').disabled = !running;
}

function stopSyncPolling(){
  if(syncTimer){ clearInterval(syncTimer); syncTimer = null; }
}

function startSyncPolling(){
  stopSyncPolling();
  syncTimer = setInterval(() => { if(!ppHidden) pollSyncStatus(false); }, 1000);
}

async function pollSyncStatus(initial){
  if(!syncServerId || syncPollBusy) return;
  syncPollBusy = true;
  try{
    const r = await fetch('/api/servers/sync/status?server='
                          + encodeURIComponent(syncServerId), {cache:'no-store'});
    const d = await r.json().catch(() => ({}));
    const job = d && d.archive && d.archive.job;
    if(job){
      renderSyncJob(job);
      if(job.state === 'running' || job.state === 'queued'){
        if(!syncTimer) startSyncPolling();
      } else {
        stopSyncPolling();
      }
    } else if(initial && d && d.ok){
      renderSyncJob(null);
    }
  }catch(e){}
  syncPollBusy = false;
}

let syncToastJob = null, syncToastDismissed = false, syncToastSince = 0;

async function pollSyncToast(){
  if(ppHidden || document.visibilityState === 'hidden') return;
  const box = $('synctoast');
  if(!box) return;
  if($('syncmodal').classList.contains('show')
     || $('journalmodal').classList.contains('show')){
    box.classList.remove('show');
    return;
  }
  try{
    const r = await fetch('/api/servers/sync/status', {cache:'no-store'});
    const d = await r.json();
    const job = d && d.job;
    if(!job || (job.state !== 'running' && job.state !== 'queued')){
      box.classList.remove('show');
      syncToastJob = null;
      syncToastSince = 0;
      return;
    }
    const key = String(job.started || '') + '|' + job.server;
    if(syncToastJob !== key){
      syncToastJob = key;
      syncToastSince = Date.now();
      syncToastDismissed = false;
    }
    if(syncToastDismissed) return;
    const origin = job.origin || 'manual';
    const errors = Array.isArray(job.errors) ? job.errors.length : 0;
    const rows = Number(job.rows || 0);
    const long = Date.now() - syncToastSince >= 10000;
    if(origin === 'periodic' && !errors && !rows && !long){
      box.classList.remove('show');
      return;
    }
    const srv = (servers || []).find(s => s.id === job.server);
    const name = srv ? serverDisplayName(srv) : job.server;
    const done = Number(job.devices_done || 0);
    const total = Number(job.devices_total || 0);
    $('synctoasttext').textContent = `${t('syncTitle')} · ${name} · `
      + t('syncRunning', {done, total});
    $('synctoastbar').style.width = total
      ? Math.round(Math.min(100, done / total * 100)) + '%' : '35%';
    box.classList.add('show');
  }catch(e){}
}

function openSyncDialog(index){
  const srv = (srvDraft || [])[index];
  if(!srv || !srv.id) return;
  syncServerId = srv.id;
  $('synctitle').textContent = `${t('syncTitle')}: ${serverDisplayName(srv)}`;
  document.querySelectorAll('#syncperiod button').forEach(btn =>
    btn.classList.toggle('on', btn.dataset.p === 'last'));
  const last = document.querySelector('#syncperiod [data-p="last"]');
  if(last) last.textContent = t('syncPeriodLast', {n: syncDays()});
  $('synccustom').style.display = 'none';
  $('syncscan').checked = !!(cfg && cfg.servers && cfg.servers.autoScanHistory);
  $('syncstart').disabled = false;
  $('synccancel').disabled = true;
  $('syncprogress').hidden = true;
  $('syncerrors').textContent = '';
  $('synccurrent').textContent = '';
  $('syncbar').style.width = '0%';
  resetSyncLog();
  $('syncmodal').classList.add('show');
  syncPollBusy = false;
  pollSyncStatus(true);
}

async function startSync(){
  if(!syncServerId) return;
  const period = syncPeriod();
  const body = {server: syncServerId, scan: $('syncscan').checked};
  if(period === 'all') body.all = true;
  if(period === 'custom'){
    const from = fromLocalInput($('syncfrom').value);
    const to = fromLocalInput($('syncto').value);
    if(from === null || to === null || to <= from){
      showToast(t('syncPeriodCustom') + ': ' + t('syncFrom') + ' / ' + t('syncTo'), true);
      return;
    }
    body.from = from;
    body.to = to;
  }
  $('syncstart').disabled = true;
  $('synccancel').disabled = false;
  $('syncprogress').hidden = false;
  $('syncstate').textContent = t('syncRunning', {done: 0, total: 0});
  resetSyncLog();
  const res = await postJson('/api/servers/sync', body);
  const data = res.data || {};
  if(!res.ok || !data.ok){
    showToast(data.error === 'busy' ? t('syncBusy')
                                    : (data.error || t('syncFailed')), true);
    $('syncstart').disabled = false;
    $('synccancel').disabled = true;
    return;
  }
  startSyncPolling();
  pollSyncStatus(false);
}

async function cancelSync(){
  if(!syncServerId) return;
  $('synccancel').disabled = true;
  await postJson('/api/servers/sync/cancel', {server: syncServerId});
  pollSyncStatus(false);
}

function closeSyncDialog(){
  stopSyncPolling();
  $('syncmodal').classList.remove('show');
}

async function openServers(reason){
  setMenu(false);
  emptyPrompted = true;
  try{
    const r = await fetch('/api/servers', {cache:'no-store'});
    const d = await r.json();
    if(d && d.ok && Array.isArray(d.servers)) servers = d.servers;
  }catch(e){}
  srvDraft = (servers.length ? servers : [{id:'local', name:t('srvLocal'), url:'',
                                           builtin:true, status:'local'}]).map(s => ({...s}));
  const noBt = $('srvnobt');
  if(noBt){
    const btDisabled = reason === 'bluetooth-disabled';
    noBt.style.display = (reason === 'no-bluetooth' || btDisabled) ? '' : 'none';
    noBt.textContent = t(btDisabled ? 'noBluetoothDisabledHint' : 'noBluetoothHint');
  }
  $('srvNewName').value = '';
  $('srvNewUrl').value = '';
  $('srvNewToken').value = '';
  renderServerRows();
  $('srvmodal').classList.add('show');
}

function serverEntry(s){
  return {id: s.id || '', name: (s.name || '').trim(),
          url: s.builtin ? '' : (s.url || '').trim(),
          enabled: s.enabled !== false, token: s.token || '',
          visibleDevices: s.visibleDevices, visibleGroups: s.visibleGroups,
          hiddenDevices: s.hiddenDevices, hiddenGroups: s.hiddenGroups};
}

let addServerBusy = false;

function serverAddError(data, url){
  const target = (data && data.url) || url || '';
  if(data && data.error === 'invalid_url') return t('srvBadUrl', {url: target});
  if(data && data.error === 'duplicate') return t('srvDuplicate', {url: target});
  if(data && data.error === 'incompatible') return t('srvIncompatible', {url: target});
  if(data && data.error === 'limit') return t('srvLimit');
  return t('srvSaveFailed') + (data && data.error ? ': ' + data.error : '');
}

async function addServerNow(){
  if(addServerBusy) return;
  const name = ($('srvNewName').value || '').trim();
  const url = ($('srvNewUrl').value || '').trim();
  const token = ($('srvNewToken').value || '').trim();
  if(!url){
    showToast(t('srvUrlRequired', {name: name || '—'}), true);
    $('srvNewUrl').focus();
    return;
  }
  addServerBusy = true;
  const btn = $('srvAdd');
  const label = btn ? btn.textContent : '';
  if(btn){ btn.disabled = true; btn.textContent = t('srvChecking'); }
  try{
    const res = await postJson('/api/servers/add', {name, url, token});
    const data = res.data || {};
    if(res.ok && data.ok && data.server){
      const srv = data.server;
      syncServerDraft();
      servers = (servers || []).filter(s => s.id !== srv.id).concat(srv);
      srvDraft = (srvDraft || []).filter(s => s.id !== srv.id).concat({...srv});
      renderServerRows();
      $('srvNewName').value = '';
      $('srvNewUrl').value = '';
      $('srvNewToken').value = '';
      syncServerSelects();
      const display = serverDisplayName(srv);
      if(data.warning === 'unauthorized')
        showToast(t('srvAddedToken', {name: display}), true);
      else if(data.warning === 'unreachable')
        showToast(t('srvUnreachable', {list: srv.url || display}), true);
      else
        showToast(t('srvAdded', {name: display}));
      await poll();
    } else {
      showToast(serverAddError(data, url), true);
    }
  } finally {
    addServerBusy = false;
    if(btn){ btn.disabled = false; btn.textContent = label; }
  }
}

let saveServersBusy = false;

async function saveServers(){
  if(addServerBusy){ showToast(t('srvChecking'), true); return; }
  if(saveServersBusy) return;
  saveServersBusy = true;
  try{
    await saveServersOnce();
  } finally {
    saveServersBusy = false;
  }
}

async function saveServersOnce(){
  syncServerDraft();
  const blank = s => !(s.url || '').trim() && !(s.name || '').trim()
                      && !(s.token || '').trim();
  const missing = srvDraft.find(s => !s.builtin && !blank(s) && !(s.url || '').trim());
  if(missing){
    showToast(t('srvUrlRequired', {name: missing.name || missing.id || '—'}), true);
    $('srvmodal').classList.add('show');
    const inp = document.querySelector(`#srvlist .srvrow[data-i="${srvDraft.indexOf(missing)}"] [data-srvurl]`);
    if(inp) inp.focus();
    return;
  }
  const items = srvDraft
    .filter(s => s.builtin || !blank(s))
    .map(serverEntry);
  const res = await postJson('/api/servers', {servers: items});
  const data = res.data || {};
  if(res.ok && data.ok){
    servers = data.servers || servers;
    syncServerSelects();
    const dropped = Array.isArray(data.dropped) ? data.dropped : [];
    if(dropped.length){
      // keep the rejected rows in the dialog so the address can be fixed
      const retry = dropped.map(d => ({id:'', name: d.name || '', url: d.url || '',
                                       token:'', visibleDevices: [], visibleGroups: [],
                                       enabled:true}));
      srvDraft = servers.map(s => ({...s})).concat(retry);
      renderServerRows();
      $('srvmodal').classList.add('show');
      showToast(t('srvDropped',
        {list: dropped.map(d => d.name || d.url || '—').join(', ')}), true);
      await poll();
      return;
    }
    srvDraft = servers.map(s => ({...s}));
    renderServerRows();
    $('srvmodal').classList.remove('show');
    showToast(t('srvSaved'));
    if(data.warnings && data.warnings.length)
      showToast(t('srvUnreachable', {list: data.warnings.join(', ')}), true);
    if(data.auth && data.auth.length)
      showToast(t('srvAuthNeeded') + ': ' + data.auth.join(', '), true);
    await poll();
    render();
  } else {
    showToast(t('srvSaveFailed') + (data.error ? ': ' + data.error : ''), true);
  }
}

function renderVisList(target, items, selected, kind){
  const box = $(target); if(!box) return;
  if(!items.length){
    box.innerHTML = `<div class="brow mut">${t(kind === 'dev' ? 'visNoDevices' : 'visNoGroups')}</div>`;
    return;
  }
  box.innerHTML = items.map(x => {
    const checked = selected.has(x.id) ? 'checked' : '';
    const extra = kind === 'dev'
      ? [x.connected ? t('online') : t('offline'),
         x.bms_version ? `v${x.bms_version}` : ''].filter(Boolean).join(' · ')
      : `${x.online}/${x.members}`;
    return `<label><input type="checkbox" value="${esc(x.id)}" ${checked}>
      <span class="nm" title="${esc(x.name)}">${esc(x.name || x.id)}</span>
      <span class="st">${esc(extra)}</span></label>`;
  }).join('');
  box.querySelectorAll('input').forEach(x => x.onchange = visCounts);
}

function visCounts(){
  const dev = [...document.querySelectorAll('#visdevices input')];
  const grp = [...document.querySelectorAll('#visgroups input')];
  $('visdevcount').textContent = `${dev.filter(x => x.checked).length}/${dev.length}`;
  $('visgrpcount').textContent = `${grp.filter(x => x.checked).length}/${grp.length}`;
}

async function openVisibility(sid){
  syncServerDraft();
  const srv = (srvDraft || []).find(s => s.id === sid);
  if(!srv) return;
  visServer = sid;
  visData = null;
  $('visserver').textContent = `${serverDisplayName(srv)} · ${srv.url || ''}`;
  $('visdevices').innerHTML = '<div class="brow mut">…</div>';
  $('visgroups').innerHTML = '<div class="brow mut">…</div>';
  $('visdevcount').textContent = '';
  $('visgrpcount').textContent = '';
  $('vismodal').classList.add('show');
  try{
    const r = await fetch('/api/servers/catalog?server=' + encodeURIComponent(sid),
                          {cache:'no-store'});
    const d = await r.json();
    if(!d.ok) throw new Error(d.error || 'error');
    visData = d;
    const allD = d.devices.map(x => x.id);
    const allG = d.groups.map(x => x.id);
    const visD = (srv.visibleDevices === null || srv.visibleDevices === undefined)
      ? allD : allD.filter(id => srv.visibleDevices.includes(id));
    const visG = (srv.visibleGroups === null || srv.visibleGroups === undefined)
      ? allG : allG.filter(id => srv.visibleGroups.includes(id));
    const hidD = new Set(srv.hiddenDevices || []);
    const hidG = new Set(srv.hiddenGroups || []);
    const selD = new Set(visD.filter(id => !hidD.has(id)));
    const selG = new Set(visG.filter(id => !hidG.has(id)));
    renderVisList('visdevices', d.devices, selD, 'dev');
    renderVisList('visgroups', d.groups, selG, 'grp');
    visCounts();
  }catch(e){
    $('visdevices').innerHTML =
      `<div class="brow mut">${esc(t('visLoadFailed', {err: e.message || e}))}</div>`;
    $('visgroups').innerHTML = '';
  }
}

async function saveVisibility(){
  if(!visServer || !visData) return;
  const dev = [...document.querySelectorAll('#visdevices input:checked')].map(x => x.value);
  const grp = [...document.querySelectorAll('#visgroups input:checked')].map(x => x.value);
  const res = await postJson('/api/servers/visibility', {
    server: visServer, visibleDevices: dev, visibleGroups: grp
  });
  if(res.ok && res.data && res.data.ok){
    const srv = res.data.server;
    servers = (servers || []).map(s => s.id === visServer ? {...s, ...srv} : s);
    srvDraft = (srvDraft || []).map(s => s.id === visServer ? {...s, ...srv} : s);
    $('vismodal').classList.remove('show');
    showToast(t('viewSaved'));
    await poll();
    render();
  } else {
    showToast(t('viewSaveFailed'), true);
  }
}

function visCheckAll(on){
  document.querySelectorAll('#visdevices input, #visgroups input')
    .forEach(x => { x.checked = on; });
  visCounts();
}

function openToken(i){
  syncServerDraft();
  const srv = srvDraft[i];
  if(!srv) return;
  tokenIndex = i;
  $('tokenserver').textContent =
    `${serverDisplayName(srv)} · ${srv.url || t('srvLocal')}`;
  const locked = srv.token === undefined;
  $('tokeninput').value = srv.token || '';
  $('tokeninput').disabled = locked;
  $('tokensave').disabled = locked;
  $('tokengen').style.display = (srv.builtin && !locked) ? '' : 'none';
  $('tokenmodal').classList.add('show');
  setTimeout(() => { if(!locked) $('tokeninput').focus(); }, 50);
}

async function saveToken(){
  const srv = srvDraft[tokenIndex];
  if(!srv || srv.token === undefined) return;
  const token = ($('tokeninput').value || '').trim();
  const res = srv.builtin
    ? await postJson('/api/server/token', {token})
    : await postJson('/api/servers/token', {server: srv.id, token});
  if(res.ok && res.data && res.data.ok){
    const saved = res.data.token !== undefined ? res.data.token : token;
    srv.token = saved;
    srv.has_token = !!saved;
    srvDraft = (srvDraft || []).map(x => x.id === srv.id
      ? {...x, token: saved, has_token: !!saved} : x);
    servers = (servers || []).map(x => x.id === srv.id
      ? {...x, token: saved, has_token: !!saved} : x);
    if($('srvmodal').classList.contains('show')) renderServerRows();
    $('tokenmodal').classList.remove('show');
    showToast(t('viewSaved'));
    await poll();
    render();
  } else {
    showToast(t('viewSaveFailed'), true);
  }
}

async function generateToken(){
  const srv = srvDraft[tokenIndex];
  if(!srv || !srv.builtin) return;
  const res = await postJson('/api/server/token', {generate: true});
  if(res.ok && res.data && res.data.ok){
    const token = res.data.token || '';
    $('tokeninput').value = token;
    srv.token = token;
    srv.has_token = !!token;
    srvDraft = (srvDraft || []).map(x => x.id === srv.id
      ? {...x, token, has_token: !!token} : x);
    servers = (servers || []).map(x => x.id === srv.id
      ? {...x, token, has_token: !!token} : x);
    if($('srvmodal').classList.contains('show')) renderServerRows();
    showToast(t('viewSaved'));
  } else {
    showToast(t('viewSaveFailed'), true);
  }
}

async function copyToken(){
  const value = $('tokeninput').value || '';
  try{
    await navigator.clipboard.writeText(value);
    showToast(t('tokenCopied'));
  }catch(e){
    $('tokeninput').select();
    showToast(t('viewSaveFailed'), true);
  }
}

function btMessage(b){
  if(!b) return '';
  if(b.reason === 'bluetooth_disabled') return t('btDisabled');
  if(b.reason === 'off') return t('btOff');
  if(b.reason === 'no_adapter') return t('btNoAdapter');
  if(b.reason === 'denied') return t('btDenied');
  if(b.reason === 'unavailable') return t('btUnavailable');
  return t('btError', {msg: cleanTooltipText(b.message || 'unknown', 120)});
}

function deviceErrorText(x){
  const err = x && x.error;
  if(!err) return '';
  const code = String(err);
  if(code === 'bt_disabled') return t('btDisabled');
  if(code === 'bt_off') return t('btOff');
  if(code === 'bt_no_adapter') return t('btNoAdapter');
  if(code === 'bt_denied') return t('btDenied');
  if(code === 'bt_unavailable') return t('btUnavailable');
  if(code === 'stale_data') return t('staleData');
  // entries saved before the error codes: recognise the raw Bleak text
  if(/disabled in settings/i.test(code)) return t('btDisabled');
  if(/Bluetooth radio is not powered|powered off/i.test(code)) return t('btOff');
  if(/No Bluetooth adapter|no adapter/i.test(code)) return t('btNoAdapter');
  if(/denied/i.test(code)) return t('btDenied');
  if(/BleakBluetoothNotAvailableError/i.test(code)) return t('btUnavailable');
  return cleanTooltipText(err, 180);
}

function btShort(b){
  if(!b || b.ok !== false) return '';
  if(b.reason === 'bluetooth_disabled') return t('btShortDisabled');
  if(b.reason === 'off') return t('btShortOff');
  if(b.reason === 'no_adapter') return t('btShortNoAdapter');
  if(b.reason === 'denied') return t('btShortDenied');
  return t('btShortError');
}

function serverBtBadge(s){
  const b = (s && s.bluetooth) || {};
  if(b.ok === true) return `<span class="badge ok" data-srvbt>${esc(t('btOk'))}</span>`;
  if(b.ok === false && Number(b.checked || 0) > 0)
    return `<span class="badge bad" data-srvbt title="${esc(btMessage(b))}">${esc(btShort(b))}</span>`;
  return '';
}

function infoOtherOpen(){
  return [...document.querySelectorAll('.modal.show')]
    .some(m => m.id !== 'infomodal');
}

function closeInfo(dismiss){
  const modal = $('infomodal');
  if(!modal) return;
  modal.classList.remove('show');
  clearTimeout(infoTimer);
  infoTimer = null;
  if(dismiss){
    infoDismissed = infoSig;
    try{ localStorage.setItem('pp_info_dismissed', infoSig); }catch(e){}
  }
}

function resetInfo(){
  if($('infomodal') && $('infomodal').classList.contains('show')) closeInfo(false);
  infoSig = '';
  if(infoDismissed){
    infoDismissed = '';
    try{ localStorage.removeItem('pp_info_dismissed'); }catch(e){}
  }
}

function showInfoLines(lines){
  if(!lines.length){ resetInfo(); return; }
  if(!booted || infoOtherOpen()) return;
  const sig = lines.join('\n');
  if(sig === infoDismissed) return;
  const open = $('infomodal').classList.contains('show');
  if(open && sig === infoSig){
    // keep the running timeout; also work if timers are throttled in a background tab
    if(Date.now() - infoShownAt >= INFO_TIMEOUT_MS) closeInfo(true);
    return;
  }
  if(sig !== infoSig || !open){
    infoSig = sig;
    infoShownAt = Date.now();
    $('infotext').innerHTML = lines.map(l => `<div>${esc(l)}</div>`).join('');
    $('infotimer').innerHTML = '<i></i>';   // restart the countdown
  }
  $('infomodal').classList.add('show');
  clearTimeout(infoTimer);
  infoTimer = setTimeout(() => closeInfo(true), INFO_TIMEOUT_MS);
}

function renderServerWarnings(){
  const lines = [];
  for(const s of servers || []){
    if(s.id === 'local'){
      const b = s.bluetooth || {};
      // A pure hub without local batteries must not nag about its own adapter.
      const needsBle = s.ble_needed !== undefined
        ? !!s.ble_needed : (Number(s.devices_total ?? s.devices ?? 0) > 0);
      if(b.ok === false && Number(b.checked || 0) > 0 && needsBle){
        lines.push(btMessage(b));
      }
      continue;
    }
    if(s.status === 'offline'){
      lines.push(`${serverDisplayName(s)}: ${t('srvUnreachableShort')}`);
      continue;
    }
    const b = s.bluetooth || {};
    if(b.ok === false && Number(b.checked || 0) > 0)
      lines.push(`${serverDisplayName(s)}: ${btMessage(b)}`);
  }
  if(!lines.length){ resetInfo(); return; }
  showInfoLines(lines);
}
