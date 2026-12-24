// ---- boot gate: keep the mask up while there is still nothing to show -----
function bootContent(s){
  const all = ((s && s.devices) || []).concat((s && s.groups) || []);
  return {
    any: all.length > 0,
    live: all.some(x => x && x.data &&
      (x.data.pack_mv !== undefined || x.data.soc !== undefined))
  };
}

function finishBoot(){
  if(booted) return;
  booted = true;
  bootCancelled = false;
  bootWaiting = false;
  clearTimeout(bootTimer);
  clearTimeout(bootWaitTimer);
  // show the mask at least for a moment, so a cached page cannot flash
  const wait = Math.max(0, 300 - (performance.now() - bootStartTs));
  if(wait) setTimeout(hideBoot, wait); else hideBoot();
  maybePromptEmpty();
}

let emptyProbeTried = false, emptyProbeRunning = false;
function emptyModalOpen(){
  return $('bmodal').classList.contains('show') || $('smodal').classList.contains('show')
    || $('srvmodal').classList.contains('show') || $('devmodal').classList.contains('show')
    || $('cfgmodal').classList.contains('show');
}
async function maybePromptEmpty(){
  if(emptyPrompted || !booted || serverDown || emptyProbeRunning) return;
  if((servers || []).some(s => s.id !== 'local' && (!s.status || s.status === 'starting'))) return;
  if(devices.length || groups.length) return;
  if(emptyModalOpen()) return;
  const remotes = (servers || []).filter(s => s.id !== 'local');
  const local = (servers || []).find(s => s.id === 'local') || {};
  let bt = local.bluetooth || {};
  // A hub with configured remote servers never needs the local adapter just
  // because the dashboard is still empty.
  if(!remotes.length && !bt.checked && !emptyProbeTried){
    emptyProbeTried = true;
    emptyProbeRunning = true;
    try{
      const res = await postJson('/api/bluetooth/check');
      if(res.ok && res.data) bt = res.data;
    }catch(e){}
    emptyProbeRunning = false;
    if(emptyPrompted) return;
  }
  emptyPrompted = true;
  setTimeout(() => {
    if(emptyModalOpen()) return;
    if(remotes.length) openServers();
    else if(bt.ok === false) openServers(bt.reason === 'bluetooth_disabled'
      ? 'bluetooth-disabled' : 'no-bluetooth');
    else openBatteryModal();
  }, 220);
}

function waitForBootData(){
  if(bootWaiting || booted) return;
  bootWaiting = true;
  const text = $('boottext');
  if(text) text.textContent = t('bootWaiting');
  // never trap the user behind the mask: after this the dashboard shows anyway
  clearTimeout(bootWaitTimer);
  bootWaitTimer = setTimeout(finishBoot, 30000);
}

// The server answered: keep waiting while the first radio scan runs or the first
// frame of live data is on its way; reveal the dashboard once there is nothing
// left to wait for (no batteries at all, or the first values arrived).
function bootGate(s){
  if(booted) return;
  const c = bootContent(s);
  // `starting` covers the first radio scan; a cold server also gets a grace
  // window for the first BLE connection, but a later page reload shows the
  // dashboard immediately even if every battery is currently offline.
  const coldStart = Number(s.uptime) < 90;
  if(s.starting || (coldStart && c.any && !c.live)) waitForBootData();
  else finishBoot();
}

function showBootError(){
  const mask = $('bootmask');
  if(mask){ mask.classList.add('hide','done'); }
  const dlg = $('offlinemodal'); if(dlg) dlg.classList.add('show');
}

function startBootTimer(){
  clearTimeout(bootTimer);
  bootTimer = setTimeout(() => { if(!booted) showBootError(); }, 10000);
}

function bootRetry(){
  const dlg = $('offlinemodal'); if(dlg) dlg.classList.remove('show');
  const mask = $('bootmask');
  if(mask) mask.classList.remove('hide','done');
  const text = $('boottext'); if(text) text.textContent = t('bootStarting');
  bootCancelled = false;
  bootWaiting = false;
  clearTimeout(bootWaitTimer);
  startBootTimer();
  poll();
}

function bootCancel(){
  bootCancelled = true;
  bootWaiting = false;
  clearTimeout(bootTimer);
  clearTimeout(bootWaitTimer);
  const dlg = $('offlinemodal'); if(dlg) dlg.classList.remove('show');
}

async function loadHistory(id, silent){
  if(!id) return;
  // Periodic refresh must not abort and restart itself: a full group chart
  // can take longer than the 2 s tick, so every new tick would otherwise send
  // another full window and discard the previous answer (an endless loop).
  if(silent && histPending[id]) return;
  const gen = histReq[id] = (histReq[id] || 0) + 1;
  if(histAbort[id]) histAbort[id].abort();
  const ctl = histAbort[id] = new AbortController();
  const timer = setTimeout(() => ctl.abort(), 8000);
  const z = zoom;
  if(z && z.live){
    // slide the window with the newest sample so the chart keeps moving
    const last = histMeta[id] && histMeta[id].bounds;
    if(last && Number.isFinite(last.to) && last.to > z.to + 0.5){
      const span = z.to - z.from;
      z.from = last.to - span; z.to = last.to;
      if(zoomBase) zoomBase.to = Math.max(zoomBase.to, last.to);
    }
  }
  let quietFrom = null;
  const entity = items().find(x => x.id === id);
  const overlayKeys = (typeof isGroup === 'function' && isGroup(entity)
    && typeof selectedGroupOverlayKeys === 'function')
    ? selectedGroupOverlayKeys(entity) : [];
  const range = (() => {
    if(z) return `from=${Math.round(z.from)}&to=${Math.round(z.to)}`;
    const prev = Array.isArray(hist[id]) ? hist[id] : [];
    const lastTs = prev.length ? Number(prev[prev.length - 1][0]) : null;
    if(silent && winSec > 0 && lastTs){
      const step = Number(histMeta[id] && histMeta[id].step) || 2;
      quietFrom = lastTs - Math.max(10, step * 3);
      return `from=${Math.round(quietFrom)}`;
    }
    return `window=${winSec}`;
  })();
  const memberQuery = overlayKeys.map(k =>
    `&member=${encodeURIComponent(k)}`).join('');
  const prevPoints = Array.isArray(hist[id]) ? hist[id] : [];
  const prevMeta = histMeta[id] || {};
  const incremental = !z && silent && winSec > 0 && prevPoints.length > 0;
  if(!silent){
    histLoading[id] = (histLoading[id] || 0) + 1;
    // hold the current scale while the new range loads: painting the old data
    // on the new axis first is what made a zoom or window change jump twice
    axisFrozen = true;
    if(id === sel) updateBusy();
  }
  histPending[id] = true;
  try{
    const r = await fetch(`/api/history?id=${encodeURIComponent(id)}&${range}${memberQuery}`,
                          {cache:'no-store', signal: ctl.signal});
    const h = await r.json();
    if(gen !== histReq[id]) return;          // a newer range/selection won
    if(incremental){
      const headStep = Number(prevMeta.step) || 0;
      const tail = rebucketTail(h.points || [], headStep);
      const merged = new Map(prevPoints.map(p => [Number(p[0]), p]));
      tail.forEach(p => {
        const ts = Number(p[0]);
        // a head bucket the tail only partially covers keeps its own average
        if(headStep > 0 && merged.has(ts) && ts - headStep * 0.5 < quietFrom) return;
        merged.set(ts, p);
      });
      let points = [...merged.values()].sort((a, b) => Number(a[0]) - Number(b[0]));
      const newest = points.length ? Number(points[points.length - 1][0])
                                   : Number(prevPoints[prevPoints.length - 1][0]);
      points = points.filter(p => Number(p[0]) >= newest - winSec);
      hist[id] = points;
    } else {
      hist[id] = h.points || [];
    }
    const tailMembers = Array.isArray(h.members) ? h.members : [];
    if(incremental){
      const prevMembers = Array.isArray(histMembers[id]) ? histMembers[id] : [];
      const byId = new Map(prevMembers.map(m =>
        [String(m.id || '').toUpperCase(), m]));
      const headStep = Number(prevMeta.step) || 0;
      tailMembers.forEach(m => {
        const key = String(m.id || '').toUpperCase();
        const prev = byId.get(key);
        if(!prev){ byId.set(key, m); return; }
        const tail = rebucketTail(m.points || [], headStep);
        const merged = new Map((prev.points || []).map(p => [Number(p[0]), p]));
        tail.forEach(p => {
          const ts = Number(p[0]);
          if(headStep > 0 && merged.has(ts)
             && ts - headStep * 0.5 < quietFrom) return;
          merged.set(ts, p);
        });
        let pts = [...merged.values()].sort((a, b) => Number(a[0]) - Number(b[0]));
        const newest = pts.length ? Number(pts[pts.length - 1][0])
          : Number((prev.points || []).length
                   ? prev.points[prev.points.length - 1][0] : 0);
        pts = pts.filter(p => Number(p[0]) >= newest - winSec);
        byId.set(key, {...prev, ...m, points: pts});
      });
      histMembers[id] = [...byId.values()];
    } else {
      histMembers[id] = tailMembers;
    }
    const points = hist[id];
    const newBounds = (h.bounds && Number.isFinite(h.bounds.from)
                       && Number.isFinite(h.bounds.to)) ? h.bounds : null;
    const bounds = incremental && prevMeta.bounds && newBounds
      ? {from: Math.min(prevMeta.bounds.from, newBounds.from),
         to: Math.max(prevMeta.bounds.to, newBounds.to)}
      : (newBounds || (incremental ? prevMeta.bounds : null));
    histMeta[id] = {
      from: points.length ? points[0][0] : (h.from || null),
      to: points.length ? points[points.length - 1][0] : (h.to || null),
      step: Number(h.step) || Number(prevMeta.step) || 0,
      zoomed: !!zoom, bounds: bounds};
    if(id === sel){ histError = false; renderRange(); drawChart(); updateBusy(); }
  }catch(e){
    if(!silent && id === sel && gen === histReq[id]){ histError = true; renderRange(); }
  }finally{
    clearTimeout(timer);
    if(gen === histReq[id]){
      if(histAbort[id] === ctl) histAbort[id] = null;
      histPending[id] = false;
    }
    if(!silent){
      histLoading[id] = Math.max(0, (histLoading[id] || 1) - 1);
      axisFrozen = false;
      if(id === sel) updateBusy();
    }
  }
}

// single source of truth for timestamps shown in the chart and range labels
function fmtDate(ts, forceYear){
  const d = new Date(ts * 1000), now = new Date();
  const p = n => String(n).padStart(2, '0');
  const date = `${p(d.getDate())}.${p(d.getMonth() + 1)}`;
  return (forceYear || d.getFullYear() !== now.getFullYear())
    ? `${date}.${d.getFullYear()}` : date;
}

function fmtClock(ts, seconds){
  const d = new Date(ts * 1000);
  const p = n => String(n).padStart(2, '0');
  return `${p(d.getHours())}:${p(d.getMinutes())}` + (seconds ? `:${p(d.getSeconds())}` : '');
}

function fmtRangeMoment(ts, span, sameDay){
  const time = fmtClock(ts);
  if(sameDay && span <= 86400) return time;
  return span <= 7 * 86400 ? `${fmtDate(ts)} ${time}` : fmtDate(ts);
}

function fmtStep(sec){
  if(sec < 60) return `${Math.max(1, Math.round(sec))} ${t('secShort')}`;
  if(sec < 3600) return `${Math.max(1, Math.round(sec / 60))} ${t('minShort')}`;
  const num = v => v >= 10 ? String(Math.round(v))
                          : (Math.abs(v - Math.round(v)) < 0.05 ? String(Math.round(v)) : ValueFormat.fixed(v, 1));
  if(sec < 86400) return `${num(sec / 3600)} ${t('hourShort')}`;
  return `${num(sec / 86400)} ${t('dayShort')}`;
}

function windowLabel(sec){
  if(!sec) return t('wAll');
  if(sec < 31536000) return fmtStep(sec);
  return `${Math.round(sec / 31536000)} ${t('yearShort')}`;
}

// Full unit names for the "add period" menu (plural-aware).
function pluralUnit(key, n){
  const forms = String(t(key) || '').split('|');
  if(forms.length < 2) return forms[0] || '';
  const n10 = n % 10, n100 = n % 100;
  if(lang === 'uk'){
    if(n10 === 1 && n100 !== 11) return forms[0];
    if(n10 >= 2 && n10 <= 4 && (n100 < 12 || n100 > 14))
      return forms[1] || forms[0];
    return forms[2] || forms[1] || forms[0];
  }
  return n === 1 ? forms[0] : (forms[1] || forms[0]);
}

function windowFullLabel(sec){
  const value = Number(sec) || 0;
  if(!value) return t('wAll');
  const pick = (size, key) => {
    const n = Math.max(1, Math.round(value / size));
    return `${n} ${pluralUnit(key, n)}`;
  };
  if(value >= 31536000) return pick(31536000, 'unitYear');
  if(value >= 86400) return pick(86400, 'unitDay');
  if(value >= 3600) return pick(3600, 'unitHour');
  if(value >= 60) return pick(60, 'unitMin');
  return pick(1, 'unitSec');
}

function renderRange(){
  const el = $('rangeinfo'), fresh = $('freshness');
  const clearFresh = () => {
    if(!fresh) return;
    fresh.className = 'freshness';
    fresh.textContent = '';
    fresh.title = '';
    fresh.setAttribute('aria-label', '');
  };
  if(!el){ clearFresh(); return; }
  if(serverDown){ el.textContent = t('monitorOffline'); clearFresh(); return; }
  if(histError){ el.textContent = t('histError'); clearFresh(); return; }
  const m = histMeta[sel];
  if(!m || !m.from || !m.to){ el.textContent = ''; clearFresh(); return; }
  const parts = [];
  if(m.zoomed || !winSec){
    const span = m.to - m.from;
    const sameDay = new Date(m.from * 1000).toDateString() === new Date(m.to * 1000).toDateString();
    parts.push(t(m.zoomed ? 'rangeZoom' : 'rangeAll', {
      from: fmtRangeMoment(m.from, span, sameDay),
      to: fmtRangeMoment(m.to, span, sameDay)
    }));
  } else {
    parts.push(windowLabel(winSec));
    // the window ends at the newest measurement; say so when a gap follows
    const expected = m.to - winSec;
    if(m.from > expected + Math.max(60, winSec * 0.02)){
      const sameDay = new Date(m.from * 1000).toDateString() === new Date(m.to * 1000).toDateString();
      parts.push(t('rangeDataFrom', {from: fmtRangeMoment(m.from, winSec, sameDay)}));
    }
    if(Date.now() / 1000 - m.to > Math.max(120, winSec * 0.05)){
      const sameDay = new Date(m.to * 1000).toDateString() === new Date().toDateString();
      parts.push(t('rangeDataTo', {to: fmtRangeMoment(m.to, winSec, sameDay)}));
    }
  }
  if(m.step > 0) parts.push(t('rangeStep', {step: fmtStep(m.step)}));
  el.textContent = parts.join(' · ');
  if(fresh){
    const st = connState(cur());
    const tol = m.zoomed ? 120 : Math.max(120, winSec * 0.05);
    const recent = Date.now() / 1000 - m.to <= tol;
    const selectedArchive = !!(selectedHistory && selectedHistory.id === sel);
    const live = !selectedArchive && st === 'live' && recent;
    const archived = selectedArchive
      || (!live && hasData(cur()) && !isOnline(cur()));
    const label = selectedArchive ? t('freshArchive')
      : (live ? t('freshLive')
        : t((archived || st !== 'connecting') ? 'freshArchive' : 'freshWait'));
    fresh.className = 'freshness' + (live ? ' live' : '')
      + (selectedArchive ? ' clickable' : '');
    fresh.innerHTML = `<i></i>${label}`;
    fresh.title = selectedArchive ? t('backToLive') : '';
    fresh.setAttribute('aria-label', selectedArchive ? t('backToLive') : label);
  }
}

let updateInfo = null, updateChecking = false;

function renderUpdateBanner(){
  const el = $('updbanner'), text = $('updtext'), link = $('updlink');
  if(!el) return;
  const u = updateInfo;
  if(!u || !u.ok || !u.update || !u.url){
    el.style.display = 'none';
    return;
  }
  if(localStorage.getItem('pq_update_dismissed') === String(u.latest)){
    el.style.display = 'none';
    return;
  }
  text.textContent = t('updBanner', {v: 'v' + u.latest});
  link.href = u.url;
  el.style.display = '';
}

function renderUpdateStatus(loading){
  const status = $('aboutUpdateStatus'), link = $('aboutUpdateLink'), check = $('aboutCheck');
  if(!status || !link) return;
  if(check) check.style.display = '';
  link.style.display = 'none';
  if(loading){ status.textContent = t('updChecking'); return; }
  const u = updateInfo;
  if(!u){ status.textContent = ''; return; }
  if(u.disabled){ status.textContent = t('updDev'); return; }
  if(!u.ok){ status.textContent = t('updError'); return; }
  if(u.update){
    status.textContent = t('updAvailable', {v: 'v' + u.latest});
    if(check) check.style.display = 'none';
    link.href = u.url;
    link.style.display = '';
  } else {
    status.textContent = t('updUpToDate');
  }
}

async function checkUpdates(force, silent){
  if(updateChecking) return;
  updateChecking = true;
  renderUpdateStatus(true);
  try{
    const r = await fetch('/api/update' + (force ? '?force=1' : ''), {cache:'no-store'});
    const data = await r.json();
    updateInfo = (silent && !data.ok) ? null : data;
  }catch(e){
    updateInfo = silent ? null : {ok: false, error: String(e)};
  }
  updateChecking = false;
  renderUpdateStatus();
  renderUpdateBanner();
}

function mergeSources(x){
  return (x && Array.isArray(x.sources) ? x.sources : [])
    .map(s => s && (s.server_name || s.name || s.id))
    .filter(Boolean);
}

function deviceCanonical(d){
  const id = String((d && (d.address || d.id)) || '');
  return id.split('/').pop().toUpperCase();
}

function mergeTitle(x){
  const list = mergeSources(x);
  return list.length > 1 ? t('mergedSources', {list: list.join(' + ')}) : '';
}

function socStateClass(x){
  // Group member rows carry current_a directly; devices wrap it in data.
  const data = x && x.data ? x.data : x;
  const current = Number(data && data.current_a);
  if(!data || !Number.isFinite(current)) return 'soc-idle';
  if(current > 0.05) return 'soc-charge';
  if(current < -0.05) return 'soc-discharge';
  return 'soc-idle';
}

function isBalancingData(data){
  if(!data) return false;
  if(data.balancing === true) return true;
  return Array.isArray(data.balance_cells) && data.balance_cells.length > 0;
}

function isBalancingSource(x){
  if(!x) return false;
  return x.data ? isBalancingData(x.data) : isBalancingData(x);
}

function dotMotionClass(x, active){
  if(!active) return '';
  if(isBalancingSource(x)) return ' orbit-balance';
  const state = socStateClass(x);
  return state === 'soc-charge' ? ' orbit-charge'
    : (state === 'soc-discharge' ? ' orbit-discharge' : ' orbit-idle');
}

function chip(x){
  const st = connState(x);
  const on = st === 'live';
  const has = hasData(x);
  const name = x.name || '';
  const short = name;
  const cap = capLabel(x);
  const original = (x.original_name && x.original_name !== name)
    ? `\n${t('originalName')}: ${x.original_name}` : '';
  const merge = mergeTitle(x);
  const title = (has && !on)
    ? tooltip(archiveTitle(x), merge)
    : tooltip(name, original, merge);
  const delTitle = x.kind === 'group' ? t('delGroup') : t('delBattery');
  const srvName = scanServerName(x);
  const dotState = on ? 'on' : (st === 'offline' ? 'off' : (st === 'paused' ? 'paused' : 'wait'));
  const pack = has ? `${ValueFormat.voltage(x.data.pack_mv / 1000)} V` : '-- V';
  const current = has
    ? `${ValueFormat.current(x.data.current_a)} A`
    : '-- A';
  const power = has ? `${ValueFormat.power(x.data.power_w)} W` : '-- W';
  const te = has
    ? (x.kind === 'group'
      ? (groupTimeEstimate(x.data) || timeEstimate(x.data))
      : timeEstimate(x.data))
    : null;
  const time = te ? fmtDuration(te.sec) : '--';
  const socState = socStateClass(x);
  const dotMotion = dotMotionClass(x, on);
  return `<div class="chip ${x.kind==='group'?'grp':''} ${x.id===sel?'sel':''} ${has&&!on?'stale':''} ${socState}" data-id="${x.id}" aria-busy="${st==='connecting'}" title="${esc(title)}">
    <span class="dot ${dotState}${dotMotion}"></span>
    <span class="nm" title="${esc(name)}">${short}${cap ? ' <span class="cap">'+cap+'</span>' : ''}</span>${serverBadge(x)}
    <span class="cardmetrics"><span>${pack}</span><span>${current}</span><span>${power}</span></span>
    <span class="cardstate"><span class="soc">${has ? ValueFormat.soc(x.data.soc)+'%' : '--'}</span><span class="cardtime">${time}</span></span>
    ${srvName ? `<span class="srvline" title="${esc(srvName)}">${esc(srvName)}</span>` : ''}
    <span class="chipacts">${x.shared ? `<span class="chipshare" title="${esc(t('share'))}">⇄</span>` : ''}${x.merged ? `<span class="chipmerge" title="${esc(merge)}">⧉</span>` : ''}<button type="button" class="chipdel" title="${esc(delTitle)}" aria-label="${esc(delTitle)}">×</button></span>
  </div>`;
}

function fmtDuration(sec){
  if(sec === null || sec === undefined || !isFinite(sec)) return '--';
  const totalMin = Math.max(0, Math.round(sec / 60));
  const days = Math.floor(totalMin / 1440);
  const hours = Math.floor((totalMin % 1440) / 60);
  const mins = totalMin % 60;
  const hh = String(hours).padStart(2, '0');
  const mm = String(mins).padStart(2, '0');
  return days > 0 ? `${days}d ${hh}:${mm}` : `${hh}:${mm}`;
}

function remainingFromSoc(d){
  // true when the raw counter is unusable and the SOC is a valid fallback
  const rem = Number(d && d.remaining_ah);
  const fcc = Number(d && d.fcc_ah);
  if(!(isFinite(rem) && isFinite(fcc) && fcc > 0 && rem > fcc)) return false;
  const soc = d && d.soc !== null && d.soc !== undefined ? Number(d.soc) : NaN;
  return isFinite(soc) && soc >= 0 && soc <= 100;
}

function saneRemaining(d){
  const rem = Number(d && d.remaining_ah);
  const fcc = Number(d && d.fcc_ah);
  if(!isFinite(rem)) return rem;
  // a BMS coulomb counter above FCC is not usable: fall back to the SOC the
  // battery reports (it matches the brand app), or to FCC when SOC is absent
  if(remainingFromSoc(d)) return Number(d.soc) / 100 * fcc;
  if(isFinite(fcc) && fcc > 0 && rem > fcc) return fcc;
  return rem;
}

function remOverCapText(d, rem, fcc){
  return t(remainingFromSoc(d) ? 'remOverCapSoc' : 'remOverCapFcc',
           {rem:ValueFormat.ampHours(rem), fcc:ValueFormat.ampHours(fcc),
            shown:ValueFormat.ampHours(saneRemaining(d))});
}

function remOverCapacity(d){
  const rem = Number(d && d.remaining_ah);
  const fcc = Number(d && d.fcc_ah);
  return isFinite(rem) && isFinite(fcc) && fcc > 0 && rem > fcc;
}

function anomaliesFor(d){
  const out = [];
  if(!d) return out;
  const rem = Number(d.remaining_ah);
  const fcc = Number(d.fcc_ah);
  if(isFinite(rem) && isFinite(fcc) && fcc > 0 && rem > fcc + 0.05)
    out.push({code:'rem_gt_fcc', text:remOverCapText(d, rem, fcc)});
  const soc = Number(d.soc);
  if(d.soc !== null && d.soc !== undefined && isFinite(soc) && (soc < 0 || soc > 100))
    out.push({code:'soc_range', text:t('warnSocRange', {soc})});
  const cells = Array.isArray(d.cells_mv) ? d.cells_mv : [];
  const pack = Number(d.pack_mv);
  if(cells.length && isFinite(pack) && pack > 0){
    const sum = cells.reduce((a, b) => a + (Number(b) || 0), 0);
    if(Math.abs(sum - pack) > Math.max(250, sum * 0.03))
      out.push({code:'pack_mismatch',
                text:t('warnPackMismatch', {cells:sum, pack})});
  }
  return out;
}

function setWarn(el, anomaly){
  if(!el) return;
  el.hidden = !anomaly;
  el.title = anomaly ? anomaly.text : '';
  el.setAttribute('aria-label', anomaly ? anomaly.text : '');
}

function timeEstimate(d){
  if(!d || typeof d.current_a !== 'number') return null;
  const cur = Math.abs(d.current_a);
  if(cur < 0.1) return null;
  const rem = saneRemaining(d) || 0;
  const fcc = Number(d.fcc_ah) || 0;
  if(d.current_a < 0){
    if(rem <= 0) return null;
    return {sec: rem / cur * 3600, mode: 'discharge'};
  }
  const need = fcc - rem;
  if(need <= 0) return {sec: 0, mode: 'charge'};
  return {sec: need / cur * 3600, mode: 'charge'};
}

function groupTimeEstimate(d){
  if(!d) return null;
  if(d.time_empty_sec !== null && d.time_empty_sec !== undefined){
    return {sec: Number(d.time_empty_sec), mode: 'discharge'};
  }
  if(d.time_full_sec !== null && d.time_full_sec !== undefined){
    return {sec: Number(d.time_full_sec), mode: 'charge'};
  }
  return null;
}

const CHIP_STYLE_KEY = 'pp_chip_style';
const CHIP_HEIGHT_KEY = 'pp_chip_height';
const CHIP_STYLE_ICONS = {
  cards: '<svg class="jicon" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" aria-hidden="true"><rect x="2" y="2.5" width="5" height="4.5" rx="1"/><rect x="9" y="2.5" width="5" height="4.5" rx="1"/><rect x="2" y="9" width="5" height="4.5" rx="1"/><rect x="9" y="9" width="5" height="4.5" rx="1"/></svg>',
  chips: '<svg class="jicon" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" aria-hidden="true"><rect x="1.5" y="2.5" width="13" height="3" rx="1.5"/><rect x="1.5" y="7" width="13" height="3" rx="1.5"/><rect x="1.5" y="11.5" width="13" height="2" rx="1"/></svg>'
};
let chipResizing = false;

function renderChips(){
  if(!$('chipitems')){
    $('chips').innerHTML = '<div id="chipitems"></div>';
    wireAddMenu();
  }
  const style = localStorage.getItem(CHIP_STYLE_KEY) === 'cards' ? 'cards' : 'chips';
  $('chips').className = `chips style-${style}`;
  if(!chipResizing){
    const defaultHeight = style === 'cards' ? 112 : 58;
    const storedHeight = Number(localStorage.getItem(CHIP_HEIGHT_KEY));
    const height = Number.isFinite(storedHeight) && storedHeight >= 40
      ? Math.min(800, Math.round(storedHeight)) : defaultHeight;
    $('chips').style.setProperty('--chip-block-height', `${height}px`);
  }
  const modeLabel = t(style === 'cards' ? 'chipModeCards' : 'chipModeChips');
  const modeHint = t('chipSwitchHint', {mode: modeLabel});
  $('chipmenu').innerHTML = CHIP_STYLE_ICONS[style];
  $('chipmenu').title = modeHint;
  $('chipmenu').setAttribute('aria-label', modeHint);
  $('chipmenu').onclick = (event) => {
    event.stopPropagation();
    localStorage.setItem(CHIP_STYLE_KEY, style === 'cards' ? 'chips' : 'cards');
    renderChips();
  };
  $('addmenu').title = t('addMenu');
  $('addmenu').setAttribute('aria-label', t('addMenu'));
  $('addbat').textContent = t('addBat');
  $('addgrp').textContent = t('addGroup');
  $('chipitems').innerHTML = groups.map(chip).join('') + devices.map(chip).join('');
  document.querySelectorAll('.chip[data-id]').forEach(el => {
    el.onclick = () => select(el.dataset.id);
    const del = el.querySelector('.chipdel');
    if(del) del.onclick = (e) => {
      e.preventDefault();
      e.stopPropagation();
      deleteChip(el.dataset.id);
    };
  });
}

function wireAddMenu(){
  const btn = $('addmenu'), list = $('addmenu-list');
  if(!btn || !list) return;
  btn.onclick = (e) => {
    e.stopPropagation();
    const open = !list.classList.contains('open');
    setMenu(false);
    list.classList.toggle('open', open);
    btn.setAttribute('aria-expanded', String(open));
  };
  $('addbat').onclick = (e) => { e.stopPropagation(); closeAddMenu(); openBatteryModal(); };
  $('addgrp').onclick = (e) => { e.stopPropagation(); closeAddMenu(); openModal(null); };
}

function closeAddMenu(){
  const list = $('addmenu-list'), btn = $('addmenu');
  if(list) list.classList.remove('open');
  if(btn) btn.setAttribute('aria-expanded', 'false');
}

function ago(ts){
  const s = Math.max(0, Date.now()/1000 - ts);
  if(s < 60) return t('agoS', {n: Math.round(s)});
  if(s < 3600) return t('agoM', {n: Math.round(s/60)});
  if(s < 86400) return t('agoH', {n: Math.round(s/3600)});
  return t('agoD', {n: Math.round(s/86400)});
}

function scanSortValue(mode, key, r){
  if(key === 'name') return String(r.display_name || r.name || r.label || '').toLowerCase();
  if(key === 'addr') return String(r.address || r.uid || '').toLowerCase();
  if(key === 'proto') return String(r.protocol_label || '').toLowerCase();
  if(key === 'server') return scanServerName(r).toLowerCase();
  if(key === 'rssi') return Number(mode === 'hist' ? r.last_rssi : r.rssi) || -999;
  if(key === 'last') return Number(r.last_seen) || 0;
  if(key === 'count') return Number(r.count) || 0;
  if(key === 'status'){
    if(r.connected) return 0;
    if(isBms(r)) return 1;
    if(r.known) return 2;
    if(r.ignored) return 3;
    return 4;
  }
  return '';
}

function sortScanRows(mode, rows){
  const s = scanSort[mode] || {key:'name', dir:1};
  const dir = s.dir < 0 ? -1 : 1;
  return rows.slice().sort((a, b) => {
    const av = scanSortValue(mode, s.key, a);
    const bv = scanSortValue(mode, s.key, b);
    if(av < bv) return -1 * dir;
    if(av > bv) return 1 * dir;
    return String(a.address || a.uid || '')
      .localeCompare(String(b.address || b.uid || ''));
  });
}

function scanHead(mode, key, label, cls){
  const s = scanSort[mode] || {};
  const arrow = s.key === key ? (s.dir < 0 ? ' ▼' : ' ▲') : '';
  return `<div class="${cls || ''}"><button type="button" class="scansort"
    data-sort="${key}">${esc(label)}${arrow}</button></div>`;
}

function scanPager(mode, total){
  const pages = Math.max(1, Math.ceil(total / SCAN_PAGE));
  if(pages <= 1) return '';
  const page = Math.min(scanPage[mode] || 0, pages - 1);
  return `<div class="scanpage">
    <button class="iconbtn mini" type="button" data-page="-1" ${page ? '' : 'disabled'}
      title="${esc(t('prevPage'))}">‹</button>
    <span class="mut">${page + 1} / ${pages}</span>
    <button class="iconbtn mini" type="button" data-page="1" ${page < pages - 1 ? '' : 'disabled'}
      title="${esc(t('nextPage'))}">›</button>
  </div>`;
}

function setScanSort(key){
  const mode = scanMode;
  const cur = scanSort[mode] || {key, dir:-1};
  const natural = (key === 'name' || key === 'addr' || key === 'status'
                   || key === 'proto' || key === 'server') ? 1 : -1;
  scanSort[mode] = {key, dir: cur.key === key ? -cur.dir : natural};
  scanPage[mode] = 0;
  scanRenderedTs = -1;
  renderScan();
}

function setScanPage(delta){
  const mode = scanMode;
  scanPage[mode] = Math.max(0, (scanPage[mode] || 0) + delta);
  scanRenderedTs = -1;
  renderScan();
}

function historyKey(){
  const server = $('sserver') ? $('sserver').value : 'all';
  const page = Math.max(0, scanPage.hist || 0);
  const sort = (scanSort.hist && scanSort.hist.key) || 'last';
  const dir = (scanSort.hist && scanSort.hist.dir) < 0 ? 'desc' : 'asc';
  const only = (cfg && cfg.ui && cfg.ui.scan && cfg.ui.scan.onlyBatteries) ? 1 : 0;
  const supported = (cfg && cfg.ui && cfg.ui.scan && cfg.ui.scan.onlySupported) ? 1 : 0;
  return [server, page, sort, dir, only, supported].join('|');
}

async function loadScanHistory(){
  if(histBusy) return;
  const server = $('sserver') ? $('sserver').value : 'all';
  const page = Math.max(0, scanPage.hist || 0);
  const sort = (scanSort.hist && scanSort.hist.key) || 'last';
  const dir = (scanSort.hist && scanSort.hist.dir) < 0 ? 'desc' : 'asc';
  const only = (cfg && cfg.ui && cfg.ui.scan && cfg.ui.scan.onlyBatteries) ? 1 : 0;
  const supported = (cfg && cfg.ui && cfg.ui.scan && cfg.ui.scan.onlySupported) ? 1 : 0;
  const key = [server, page, sort, dir, only, supported].join('|');
  const seq = ++histSeq;
  const scanTs = scan.ts;
  histBusy = true;
  histKey = key;
  try{
    const url = '/api/scan/history?server=' + encodeURIComponent(server)
      + '&offset=' + (page * SCAN_PAGE) + '&limit=' + SCAN_PAGE
      + '&sort=' + encodeURIComponent(sort) + '&dir=' + dir + '&only=' + only
      + '&supported=' + supported;
    const r = await fetch(url, {cache:'no-store'});
    const d = await r.json();
    if(seq !== histSeq) return;
    if(d && d.ok){
      histItems = Array.isArray(d.items) ? d.items : [];
      histTotal = Number(d.total || 0);
    } else {
      histItems = []; histTotal = 0;
    }
    histScanTs = scanTs;
  }catch(e){
    if(seq === histSeq){ histItems = []; histTotal = 0; histScanTs = scanTs; }
  }
  histBusy = false;
  if(seq === histSeq) renderScan();
}

function wireScanTable(){
  document.querySelectorAll('#scanlist [data-sort]').forEach(b =>
    b.onclick = () => setScanSort(b.dataset.sort));
  document.querySelectorAll('#scanlist [data-page]').forEach(b =>
    b.onclick = () => setScanPage(+b.dataset.page));
}

function clientTypeLabel(type){
  if(type === 'hub') return t('clientTypeHub');
  if(type === 'web') return t('clientTypeWeb');
  if(type === 'api') return t('clientTypeApi');
  return t('clientTypeUnknown');
}

async function loadClients(force){
  if(clientsBusy) return;
  const now = Date.now() / 1000;
  if(!force && now - clientsTs < 5) return;
  clientsBusy = true;
  try{
    const r = await fetch('/api/clients', {cache:'no-store'});
    const d = await r.json();
    if(r.ok && d && d.ok){
      clientsItems = Array.isArray(d.clients) ? d.clients : [];
      clientsAllowed = true;
    } else if(r.status === 403){
      clientsAllowed = false;
      clientsItems = [];
    }
  }catch(e){}
  clientsBusy = false;
  clientsTs = Date.now() / 1000;
  renderClients();
}

function renderClients(){
  const block = $('clientblock'); if(!block) return;
  if(scanMode !== 'air' || !clientsAllowed){ block.hidden = true; return; }
  block.hidden = false;
  const count = $('clientcount');
  if(count) count.textContent = clientsItems.length ? `(${clientsItems.length})` : '';
  const list = $('clientlist'); if(!list) return;
  const head = `<div class="row client head">`
    + `<div>${esc(t('clientAddress'))}</div>`
    + `<div>${esc(t('clientType'))}</div>`
    + `<div>${esc(t('clientName'))}</div>`
    + `<div>${esc(t('clientVersion'))}</div>`
    + `<div class="num">${esc(t('clientSession'))}</div>`
    + `<div class="num">${esc(t('clientLastSeen'))}</div></div>`;
  const body = clientsItems.length ? clientsItems.map(c => {
    const label = c.active ? t('clientActive') : t('clientIdle');
    const badge = `<span class="badge ${c.active ? 'ok' : ''}">${esc(label)}</span>`;
    const name = c.name || clientTypeLabel(c.type);
    return `<div class="row client">
      <div class="mut">${esc(c.address || '')}</div>
      <div>${esc(clientTypeLabel(c.type))} ${badge}</div>
      <div>${esc(name)}</div>
      <div>${c.version ? esc(c.version) : '—'}</div>
      <div class="num">${fmtDuration(c.duration)}</div>
      <div class="num">${c.last_seen ? ago(c.last_seen) : '—'}</div>
    </div>`;
  }).join('') : `<div class="row client"><div class="mut">${esc(t('noClients'))}</div></div>`;
  list.innerHTML = head + body;
}
