function renderHistory(){
  const head = `<div class="row seen head">` +
    scanHead('hist', 'name', t('thDevice')) +
    scanHead('hist', 'addr', t('thAddr')) +
    scanHead('hist', 'proto', t('thProto')) +
    scanHead('hist', 'server', t('thServer')) +
    scanHead('hist', 'last', t('thLast'), 'num') +
    scanHead('hist', 'count', t('thCount'), 'num') +
    scanHead('hist', 'rssi', 'RSSI', 'num') + `</div>`;
  const body = histBusy && !histItems.length
    ? `<div class="row seen"><div class="mut">…</div></div>`
    : histItems.length ? histItems.map(r => {
        const nm = r.display_name || r.name || r.label || t('unnamed');
        const when = r.in_air ? `<span class="badge ok">${t('inAir')}</span>` : ago(r.last_seen);
        const badges = [
          r.connected ? `<span class="badge ok">${t('stConnected')}</span>` : '',
          r.known ? `<span class="badge ok">${t('stAdded')}</span>` : '',
          r.ignored ? `<span class="badge">${t('stRemoved')}</span>` : ''
        ].filter(Boolean).join(' ');
        const addBtn = (supportsData(r) && (r.server || 'local') === 'local'
                        && (!r.known || r.ignored))
          ? ` <button class="iconbtn mini" data-add="${r.address}" data-server="local">${t('addDo')}</button>` : '';
        return `<div class="row seen ${r.known?'lnk':''}" data-id="${r.uid || r.address}" data-known="${r.known?1:0}">
          <div>${nm}${verBadge(r.bms_version)}${badges ? ' ' + badges : ''}${addBtn}</div>
          <div class="mut">${r.address}</div>
          <div>${protoCell(r)}</div>
          <div>${serverCell(r)}</div>
          <div class="num">${when}</div>
          <div class="num">${r.count}</div>
          <div class="num">${r.last_rssi === null || r.last_rssi === undefined ? '—' : r.last_rssi + ' dBm'}</div></div>`;
      }).join('') : `<div class="row seen"><div class="mut">${t('emptyHistory')}</div></div>`;
  if(histTotal > 0){
    const pages = Math.max(1, Math.ceil(histTotal / SCAN_PAGE));
    if((scanPage.hist || 0) >= pages) scanPage.hist = pages - 1;
  }
  $('scanlist').innerHTML = head + body + scanPager('hist', histTotal);
  wireScanTable();
}

function renderScan(){
  const filter = $('sserver') ? $('sserver').value : 'all';
  const keep = x => !filter || filter === 'all' || x.server === filter;
  const byUid = new Map();
  const seenByUid = new Map();
  (scan.seen || []).forEach(r => {
    const key = r.uid || r.address;
    if(key) seenByUid.set(key, r);
  });
  (scan.items || []).forEach(i => byUid.set(i.uid || i.address, i));
  (scanLive || []).forEach(i => {
    const key = i.uid || i.address;
    byUid.set(key, {...(byUid.get(key) || {}), ...i, in_air: true});
  });
  // A connected battery does not advertise, so merge online configured devices
  // into "In air" and reuse the RSSI of their last advertisement (if known).
  (devices || []).forEach(d => {
    const key = d.id;
    const row = byUid.get(key);
    if(row){
      byUid.set(key, {...row, known: true,
                      connected: !!row.connected || isOnline(d),
                      label: row.label || d.name});
      return;
    }
    if(!isOnline(d)) return;
    const last = seenByUid.get(key) || {};
    const rssi = (last.last_rssi === null || last.last_rssi === undefined)
      ? null : last.last_rssi;
    byUid.set(key, {
      uid: key, address: deviceRawId(d), name: d.name || key, label: d.name || '',
      server: d.server || 'local', server_name: d.server_name || '',
      connected: true, known: true, in_air: true, bms: true,
      rssi, rssi_stale: rssi !== null, last_seen: last.last_seen ?? null,
      ignored: false
    });
  });
  const items = [...byUid.values()].filter(keep);
  const onlyBat = !!(cfg && cfg.ui && cfg.ui.scan && cfg.ui.scan.onlyBatteries);
  const chk = $('chkOnlyBat');
  if(chk) chk.checked = onlyBat;
  const air = onlyBat ? items.filter(i => i.known || isBms(i)) : items;
  const tabAir = document.querySelector('#scantabs [data-t="air"]');
  const tabHist = document.querySelector('#scantabs [data-t="hist"]');
  if(tabAir) tabAir.textContent = t('tabAir', {n: air.length});
  if(tabHist) tabHist.textContent = t('tabHist', {n: histKey ? histTotal : Number(scan.seen_total || 0)});
  $('clearhist').style.display = (scanMode === 'hist') ? '' : 'none';
  if(!$('smodal').classList.contains('show')) return;

  if(scanMode === 'air'){
    if(Date.now() / 1000 - clientsTs >= 5) loadClients();
    renderClients();
  } else {
    const block = $('clientblock');
    if(block) block.hidden = true;
  }

  if(scanMode === 'hist'){
    const key = historyKey();
    if(key !== histKey && !histBusy){ histItems = []; }
    if((key !== histKey || scan.ts !== histScanTs) && !histBusy) loadScanHistory();
    renderHistory();
    return;
  }

  const onlineSig = (devices || []).filter(isOnline).map(d => d.id).join(',');
  if(scan.ts === scanRenderedTs && onlineSig === scanRenderedSig) return;
  scanRenderedTs = scan.ts;
  scanRenderedSig = onlineSig;
  const mode = 'air';
  const rows = sortScanRows(mode, air);
  const total = rows.length;
  const pages = Math.max(1, Math.ceil(total / SCAN_PAGE));
  if((scanPage[mode] || 0) >= pages) scanPage[mode] = pages - 1;
  const page = Math.max(0, scanPage[mode] || 0);
  const pageRows = rows.slice(page * SCAN_PAGE, (page + 1) * SCAN_PAGE);
  const head = `<div class="row scan head">` +
    scanHead('air', 'name', t('thDevice')) +
    scanHead('air', 'addr', t('thAddr')) +
    scanHead('air', 'proto', t('thProto')) +
    scanHead('air', 'server', t('thServer')) +
    scanHead('air', 'rssi', 'RSSI', 'num') + `</div>`;
  const body = pageRows.length ? pageRows.map(i => {
    const status = i.connected ? `<span class="badge ok">${t('stConnected')}</span>`
      : i.known ? `<span class="badge bad">${t('stOffline')}</span>`
      : i.ignored ? `<span class="badge">${t('stRemoved')}</span>`
      : (isBms(i) && !supportsData(i) ? `<span class="badge">${t('notSupported')}</span>`
      : (isBms(i) ? `<span class="badge warn">${t('stNew')}</span>` : ''));
    const action = (supportsData(i) && (i.server || 'local') === 'local'
                    && (!i.known || i.ignored))
      ? `<button class="iconbtn mini" data-add="${i.address}" data-server="local">${t('connect')}</button>`
      : status;
    const nm = i.display_name || i.name || i.label || t('unnamed');
    const rssiEmpty = i.rssi === null || i.rssi === undefined;
    const rssi = rssiEmpty ? '—' : `${i.rssi} dBm${i.rssi_stale ? '*' : ''}`;
    const rssiTitle = i.rssi_stale ? ` title="${esc(t('rssiLast'))}"` : '';
    return `<div class="row scan ${i.known?'lnk':''}" data-id="${i.uid || i.address}" data-known="${i.known?1:0}">
      <div>${nm}${verBadge(i.bms_version)}${i.known?` <span class="badge ok">${t('stAdded')}</span>`:''}${i.ignored?' <span class="badge">'+t('stRemoved')+'</span>':''}${action ? ' ' + action : ''}</div>
      <div class="mut">${i.address}</div>
      <div>${protoCell(i)}</div>
      <div>${serverCell(i)}</div>
      <div class="num${i.rssi_stale ? ' mut' : ''}"${rssiTitle}>${rssi}</div></div>`;
  }).join('') : `<div class="row scan"><div class="mut">${t('nothingFound')}</div></div>`;
  $('scanlist').innerHTML = head + body + scanPager(mode, total);
  wireScanTable();
}

function select(id){
  rememberChartView(sel);
  clearZoom();
  chartSelectEpoch++;
  selectedHistory = null;
  sel = id; hover = null; hoverY = null; viewSelected = id; histError = false;
  const x = cur();
  if(!restoreChartView(id)){
    // groups have no per-cell series; switching back restores the battery tab
    if(isGroup(x) && metric === 'cells') setMetric('pack');
    else if(!isGroup(x) && lastDeviceMetric && metric !== lastDeviceMetric) setMetric(lastDeviceMetric);
  }
  rememberChartView(id);
  scheduleViewSave();
  render();
  loadHistory(sel);
}

function cellRow(i, mv, min, max, role, meta){
  const v = mv/1000;
  const pct = Math.max(2, Math.min(100, (v-T.scaleMin)/(T.scaleMax-T.scaleMin)*100));
  const col = mv < T.critMv ? 'var(--red)'
            : (min !== max && mv === min) ? 'var(--org)'
            : (mv >= max ? 'var(--grn)' : 'var(--blu)');
  const balancing = !!role;
  const m = meta || {};
  const stripe = m.stripe || 'var(--soc-idle)';
  const dirClass = balancing ? ' ' + (m.dir || 'idle') : '';
  const barStyle = balancing ? ` style="--bal-stripe:${stripe}"` : '';
  const roleClass = role === 'source' ? ' source' : (role === 'sink' ? ' sink' : '');
  const tipKey = role === 'source' ? 'balancingSourceTip'
    : (role === 'sink' ? 'balancingSinkTip' : 'balancingCellTip');
  const barTitle = balancing ? ` title="${esc(t(tipKey, {
    n:i+1, from:m.hi, to:m.lo,
    vmax:ValueFormat.voltage(max/1000), vmin:ValueFormat.voltage(min/1000),
    delta:m.dmv}))}"` : '';
  return `<div class="row cellrow">
    <div>${t('cellN', {n:i+1})}</div>
    <div class="bar${balancing ? ' balancing' + roleClass + dirClass : ''}"${barStyle}${barTitle}><i style="width:${pct}%;background-color:${col}"></i></div>
    <div class="num" title="${ValueFormat.millivolts(mv)} mV">${ValueFormat.voltage(v)} V</div>
  </div>`;
}

const BMS_STATE_LABELS = {idle:'bmsIdle', charging:'bmsCharging',
                          discharging:'bmsDischarging', full:'bmsFull'};

function bmsStateBadge(d){
  if(!d) return '';
  let sw = '';
  if(typeof d.discharge_switch_off === 'boolean'){
    const off = d.discharge_switch_off;
    const swTip = t(off ? 'switchOffTip' : 'switchOnTip', {raw: d.status_raw || '--'});
    sw = ` <span class="badge ${off ? 'warn' : 'grp'}" title="${esc(swTip)}">${esc(t(off ? 'switchOff' : 'switchOn'))}</span>`;
  }
  const st = d.full_charge ? 'full' : d.bms_state;
  let state = '';
  if(st){
    const label = BMS_STATE_LABELS[st] ? t(BMS_STATE_LABELS[st]) : String(st);
    const tip = t('bmsStateTip', {state: label, raw: d.status_raw || '--'});
    const cls = st === 'full' ? 'warn' : 'grp';
    state = ` <span class="badge ${cls}" title="${esc(tip)}">${esc(label)}</span>`;
  }
  return sw + state;
}

function renderGroupAlerts(d){
  const box = $('groupalert');
  if(!box) return;
  const list = Array.isArray(d && d.alerts) ? d.alerts : [];
  const row = text => `<div class="alertrow"><span class="alerticon">⚠</span><span>${esc(text)}</span></div>`;
  const seen = new Set();
  const html = list.map(a => {
    if(!a || !a.code || seen.has(a.code === 'series_current_mismatch' ? a.code : a)) return '';
    if(a.code === 'series_current_mismatch') seen.add(a.code);
    if(a.code === 'member_not_discharging'){
      return row(t('groupNotDischarging', {
        name: a.name || a.member, cur: ValueFormat.current(a.current_a),
        pack: ValueFormat.voltage(a.pack_v), other: ValueFormat.voltage(a.other_v)}));
    }
    if(a.code === 'member_protection'){
      const parts = [];
      if(a.protect && !BmsFlags.isClearMask(String(a.protect))) parts.push('P:' + a.protect);
      if(a.failure && !BmsFlags.isClearMask(String(a.failure))) parts.push('F:' + a.failure);
      return row(t('groupProtection', {name: a.name || a.member,
        flags: parts.join(' ') || '--'}));
    }
    if(a.code === 'member_offline'){
      return row(t('groupMemberOffline', {name: a.name || a.member}));
    }
    if(a.code === 'series_current_mismatch'){
      return row(t('groupSeriesCurrents'));
    }
    return '';
  }).join('');
  box.innerHTML = html;
  box.hidden = !html;
}

async function focusGroupMember(member){
  const id = String(member && member.id || '');
  if(!id){
    showToast(t('addFailed', {err: t('noDevices')}), true);
    return;
  }
  if((devices || []).some(d => String(d.id) === id)){
    select(id);
    return;
  }
  let sid = String(member.server || 'local');
  let raw = sid !== 'local' && id.startsWith(sid + '/')
    ? id.slice(sid.length + 1) : id;
  if(sid === 'local' && id.includes('/')){
    const prefix = id.split('/', 1)[0];
    if((servers || []).some(s => s.id === prefix)){
      sid = prefix;
      raw = id.slice(prefix.length + 1);
    }
  }
  const res = sid === 'local'
    ? await postJson('/api/devices/update', {address: raw, hidden: false})
    : await postJson('/api/servers/show',
                     {server: sid, kind: 'device', id: raw});
  if(!(res.ok && res.data && res.data.ok)){
    showToast(t('addFailed', {err: apiError(res)}), true);
    return;
  }
  await poll();
  if(!(devices || []).some(d => String(d.id) === id)){
    showToast(t('addFailed', {err: t('srvUnreachableShort')}), true);
    return;
  }
  select(id);
}

function memberRow(m){
  const on = m.connected && m.pack_v !== undefined;
  const has = m.pack_v !== undefined;
  const temp = m.cell_temp_c === null || m.cell_temp_c === undefined ? '--' : m.cell_temp_c+'°C';
  const known = m.id && devices.some(d => d.id === m.id);
  const paused = !!m.paused;
  const meta = [m.protocol_label, m.bms_version ? `v${m.bms_version}` : '']
    .filter(Boolean).join(' · ');
  const merge = mergeTitle(m);
  const mergeBadge = (m.sources && m.sources.length > 1)
    ? `<span class="badge grp" title="${esc(merge)}">⧉ ${m.sources.length}</span>` : '';
  const dotMotion = dotMotionClass(m, on);
  return `<div class="row mem ${has && !on ? 'stale' : ''}" data-dev="${esc(m.id || '')}"
       data-known="${known ? 1 : 0}" data-server="${esc(m.server || 'local')}"
       data-name="${esc(m.name || '')}"
       title="${has && !on ? esc(archiveTitle(m)) : ''}">
    <div class="memcell"><span class="dot ${paused ? 'paused' : (on ? 'on' : 'off')}${dotMotion}"></span><span class="memname" title="${esc(m.name || '')}">${esc(m.name || '')}</span>${meta ? `<span class="memver" title="${esc(t('srvVersion'))} ${esc(m.bms_version || '')}">${esc(meta)}</span>` : ''}${serverBadge(m)}${mergeBadge}</div>
    <div class="num">${has ? ValueFormat.voltage(m.pack_v)+' V' : '--'}</div>
    <div class="num">${has ? ValueFormat.current(m.current_a)+' A' : '--'}</div>
    <div class="num">${has ? ValueFormat.soc(m.soc)+' %' : '--'}</div>
    <div class="num">${has ? t('deltaVal',{v:m.delta_mv}) : '--'}</div>
    <div class="num mut">${has ? temp : '--'}</div>
  </div>`;
}

async function openAbout(){
  let a = {};
  try { a = await (await fetch('/api/about', {cache:'no-store'})).json(); } catch(e){}
  $('aboutVersion').textContent = a.version || 'dev';
  const repo = $('aboutRepo'), repoRow = $('aboutRepoRow');
  if(a.repo){
    repo.href = a.repo;
    repo.textContent = a.repo;
    repoRow.style.display = '';
  } else repoRow.style.display = 'none';
  const links = Array.isArray(a.funding) ? a.funding
              : (a.donate ? [{label: t('aboutDonate'), url: a.donate}] : []);
  const box = $('aboutFunding'), list = $('aboutDonors');
  if(links.length){
    list.innerHTML = links.map(l =>
      `<a class="fundlink" href="${esc(l.url)}" target="_blank" rel="noopener">♥ ${esc(l.label || l.url)}</a>`).join('');
    box.style.display = '';
  } else {
    list.innerHTML = '';
    box.style.display = 'none';
  }
  renderUpdateStatus();
  $('amodal').classList.add('show');
}
