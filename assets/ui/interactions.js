// ---- interactions ----
function setMetric(m){
  metric = m;
  if(!isGroup(cur())) lastDeviceMetric = m;
  rememberChartView(sel);
  syncMetricButtons();
  renderGroupOverlayBar();
  hover = null; hoverY = null; drawChart();
  scheduleViewSave();
}
document.querySelectorAll('#metrics button').forEach(b => b.onclick = () => setMetric(b.dataset.m));
$('winquick').addEventListener('click', e => {
  const rm = e.target.closest('[data-remove-win]');
  if(rm){
    e.stopPropagation();
    removeWindowPill(Number(rm.dataset.removeWin));
    return;
  }
  const b = e.target.closest('button[data-win]');
  if(b) setWindow(b.dataset.win);
});
$('winmore').onclick = () => {
  const menu = $('winmenu');
  const open = !menu.classList.contains('show');
  menu.classList.toggle('show', open);
  $('winmore').setAttribute('aria-expanded', String(open));
};
$('winmenu').addEventListener('click', e => {
  const b = e.target.closest('button[data-win-add]');
  if(!b) return;
  const w = Number(b.dataset.winAdd);
  closeWindowMenu();
  if(!Number.isFinite(w)) return;
  if(!windowPills.includes(w)) windowPills.push(w);
  saveWindowPills();
  setWindow(w);
});
$('axisbtn').onclick = e => {
  e.stopPropagation();
  const menu = $('axismenu');
  const open = !menu.classList.contains('show');
  menu.classList.toggle('show', open);
  $('axisbtn').setAttribute('aria-expanded', String(open));
};
$('axismenu').addEventListener('click', e => {
  const mode = e.target.closest('[data-axis-mode]');
  if(mode){ setAxisMode(mode.dataset.axisMode); return; }
  if(e.target.closest('[data-axis-refit]')) refitAxis();
});
$('winall').onchange = e => setWindow(e.target.value);
function openEdit(x){
  if(!x) return;
  if(isGroup(x)) openModal(x);
  else openDevice(x);
}

$('edit').onclick = () => openEdit(cur());

function setMenu(open){
  const menu = $('scanmenu'), btn = $('menubtn');
  if(!menu || !btn) return;
  if(open) closeAddMenu();
  menu.classList.toggle('open', open);
  btn.setAttribute('aria-expanded', String(open));
  btn.textContent = open ? '✕' : '☰';
  const label = t(open ? 'close' : 'menu');
  btn.setAttribute('aria-label', label);
  btn.title = label;
}
$('menubtn').onclick = () => setMenu(!$('scanmenu').classList.contains('open'));
document.querySelectorAll('.block[data-block] .chev').forEach(btn => {
  btn.onclick = (e) => {
    e.preventDefault();
    const block = btn.closest('.block');
    if(block) toggleBlock(block.dataset.block);
  };
});
applyCollapse();
document.addEventListener('click', e => {
  if($('scanmenu').classList.contains('open') && !e.target.closest('.scanbar')) setMenu(false);
});
document.addEventListener('click', e => {
  if(!e.target.closest('.winadd')) closeWindowMenu();
  if(!e.target.closest('.axischip')) closeAxisMenu();
  if(e.target.closest('.addwrap')) return;
  closeAddMenu();
});
document.addEventListener('keydown', e => {
  if(e.key === 'Escape'){
    setMenu(false);
    closeAddMenu();
    closeWindowMenu();
    closeAxisMenu();
    if($('jclearmodal').classList.contains('show')) closeJournalClear();
    else if($('rawmodal').classList.contains('show')) closeRawViewer();
    else if($('rebuildmodal').classList.contains('show')) closeRebuild();
    else closeJournal();
  }
});
window.addEventListener('resize', () => { if(window.innerWidth > 640) setMenu(false); });

function openScan(){
  setMenu(false);
  emptyPrompted = true;
  $('smodal').classList.add('show');
  syncServerSelects();
  scanRenderedTs = -1;
  renderScan();
  btCheckOnPoll = true;
  poll();
  const target = $('sserver') ? $('sserver').value : 'all';
  const srv = (servers || []).find(s => s.id === target);
  const canScan = target === 'all' ? (servers || []).some(serverCanScan) : serverCanScan(srv);
  const liveServers = new Set((scanLive || []).map(x => x.server));
  const liveAge = sid => Date.now() / 1000 - Number(scanLiveTs[sid] || 0);
  const liveFresh = s => liveServers.has(s.id) && liveAge(s.id) <= 20;
  const remotes = (servers || []).filter(s => s.id !== 'local' && serverCanScan(s));
  const needLive = target === 'all'
    ? remotes.some(s => !liveFresh(s))
    : (target !== 'local' && serverCanScan(srv) && !liveFresh(srv));
  if(canScan && (scanStale(target) || needLive)) manualScan(null, target);
}

function scanButtonBusy(btn, busy){
  if(!btn || !btn.isConnected) return;
  if(busy){
    btn.disabled = true;
    btn.classList.add('busy');
    const spinner = document.createElement('span');
    spinner.className = 'spinner tiny';
    spinner.setAttribute('aria-hidden', 'true');
    btn.replaceChildren(spinner, document.createTextNode(' ' + t('scanning')));
  } else {
    btn.classList.remove('busy');
    btn.textContent = t('scanNow');
    syncScanButtons();
  }
}

async function manualScan(btn, target){
  if(btn && btn.disabled) return;
  target = target || 'all';
  scanButtonBusy(btn, true);
  const res = await postJson('/api/scan', {server: target});
  const data = res.data || {};
  if(res.ok && data.ok){
    if(target === 'all'){ scanLive = []; scanLiveTs = {}; }
    else { scanLive = (scanLive || []).filter(x => x.server !== target); delete scanLiveTs[target]; }
    const scannedAt = Number(data.ts) || (Date.now() / 1000);
    const results = data.servers || {};
    Object.entries(results).forEach(([sid, r]) => {
      if(!r || !r.ok || !Array.isArray(r.items)) return;
      scanLiveTs[sid] = scannedAt;
      const srv = (servers || []).find(s => s.id === sid) || {};
      const sname = serverDisplayName(srv) || sid;
      r.items.forEach(it => {
        const addr = String(it.address || it.id || '');
        if(!addr) return;
        const uid = sid === 'local' ? addr : sid + '/' + addr;
        // A remote scan reports devices added on *that* server. On the hub only
        // the batteries it actually shows count as added.
        scanLive.push({...it, uid, address: addr, server: sid,
          server_name: sname, in_air: true,
          known: (sid === 'local' && !!it.known)
                 || (devices || []).some(d => d.id === uid)});
      });
    });
    const n = data.count || 0;
    showToast(n ? t('scanDone', {n}) : t('nothingFound'));
    if(data.errors && data.errors.length)
      showToast(data.errors.join(' · '), true);
  } else if(data.reason){
    showToast(scanReasonText(data.reason), true);
  } else {
    showToast(t('scanFailed', {err: apiError(res)}), true);
  }
  await poll();
  battTs = -1; scanRenderedTs = -1;
  histKey = ''; histScanTs = -1;
  renderBatteryList(); renderScan();
  if($('bmodal').classList.contains('show')) loadBatteryCatalog();
  scanButtonBusy(btn, false);
}
$('sscan').onclick = () => manualScan($('sscan'), $('sserver').value || 'all');
$('bscan').onclick = () => manualScan($('bscan'), $('bserver').value || 'all');
$('sserver').onchange = () => { scanPage[scanMode] = 0; histKey = ''; syncScanButtons(); scanRenderedTs = -1; renderScan(); };
$('menusettings').onclick = () => { setMenu(false); openSettings(); };
$('menuservers').onclick = () => openServers();
$('menuair').onclick = () => openScan();
$('menujournal').onclick = () => openJournal();
$('menuraw').onclick = () => openRawViewer();
$('journalclose').onclick = closeJournal;
$('journalrefresh').onclick = () => refreshJournal(true);
$('journalfilters').addEventListener('click', e => {
  const x = e.target.closest('[data-jlevel]');
  if(!x) return;
  journalLevels.delete(x.dataset.jlevel);
  saveJournalLevels();
  renderJournalFilters();
  renderJournal(true);
});
$('journaladd').onchange = e => {
  const level = e.target.value;
  if(!level) return;
  journalLevels.add(level);
  saveJournalLevels();
  renderJournalFilters();
  renderJournal(true);
};
$('journalsearch').oninput = () => {
  journalQuery = $('journalsearch').value;
  renderJournal();
};
$('journalclear').onclick = openJournalClear;
$('jclearclose').onclick = closeJournalClear;
$('jclearcancel').onclick = closeJournalClear;
$('jclearok').onclick = submitJournalClear;
$('jclearperiod').onchange = () => {
  $('jclearcustom').hidden = $('jclearperiod').value !== 'custom';
};
$('jclearlevels').addEventListener('click', e => {
  const btn = e.target.closest('[data-cleve]');
  if(!btn) return;
  const level = btn.dataset.cleve;
  if(jclearLevels.has(level)) jclearLevels.delete(level);
  else jclearLevels.add(level);
  renderJClearLevels();
});
$('srvAdd').onclick = addServerNow;
$('srvClose').onclick = saveServers;
$('visall').onclick = () => visCheckAll(true);
$('visnone').onclick = () => visCheckAll(false);
$('vissave').onclick = saveVisibility;
$('visclose').onclick = () => $('vismodal').classList.remove('show');

$('tokengen').onclick = generateToken;
$('tokencopy').onclick = copyToken;
$('tokensave').onclick = saveToken;
$('tokenclose').onclick = () => $('tokenmodal').classList.remove('show');

$('bserver').onchange = () => {
  renderBatteryList();
  const target = $('bserver').value || 'all';
  if(ensureBatteryBluetooth(target)) return;
  battBtCheckSeq++;
  battBtChecking = false;
  syncScanButtons();
};
$('devsave').onclick = saveDevice;
$('devraw').onclick = openRawFromDevice;
$('devdel').onclick = deleteDevice;
$('devforget').onclick = forgetDevice;
$('devrebuild').onclick = openRebuild;
$('devcancel').onclick = closeDevice;
$('devclose').onclick = closeDevice;
$('devoriginrow').onclick = () => copyDeviceDetail('devorigin', 'originalNameCopied');
$('devmacrow').onclick = () => copyDeviceDetail('devmac', 'macCopied');

async function saveScanFilter(key, want){
  if(!cfg) return;
  cfg.ui = cfg.ui || {};
  cfg.ui.scan = cfg.ui.scan || {};
  const prev = !!cfg.ui.scan[key];
  cfg.ui.scan[key] = want;
  let ok = false;
  try{
    const patch = {scan: {}};
    patch.scan[key] = want;
    const r = await fetch('/api/config', {method:'POST', headers:{'Content-Type':'application/json'},
                                         body: JSON.stringify({ui: patch})});
    const data = await r.json().catch(() => null);
    if(r.ok && data && data.ok && data.verified && data.config && data.config.ui){
      cfg = data.config;
      ok = !!cfg.ui.scan[key] === want;
    }
  }catch(err){ ok = false; }
  if(ok){
    showToast(t('viewSaved'));
  } else {
    cfg.ui.scan[key] = prev;
    showToast(t('viewSaveFailed'), true);
  }
  scanRenderedTs = -1;
  scanPage[scanMode] = 0;
  histKey = '';
  renderScan();
}
$('chkOnlyBat').onchange = e => saveScanFilter('onlyBatteries', e.target.checked);
$('chkOnlySupported').onchange = e => saveScanFilter('onlySupported', e.target.checked);
$('sclose').onclick = () => $('smodal').classList.remove('show');
$('exportcsv').onclick = exportHistoryCsv;
document.querySelectorAll('#syncperiod button').forEach(btn => {
  btn.onclick = () => {
    document.querySelectorAll('#syncperiod button').forEach(x =>
      x.classList.toggle('on', x === btn));
    $('synccustom').style.display = btn.dataset.p === 'custom' ? '' : 'none';
  };
});
$('synctoast').onclick = (e) => {
  if(e.target.closest('#synctoastclose')) return;
  openJournal({query: 'sync', levels: ['misc', 'warning', 'error']});
};
$('synctoast').onkeydown = (e) => {
  if(e.target.closest('#synctoastclose')) return;
  if(e.key === 'Enter' || e.key === ' '){
    e.preventDefault();
    $('synctoast').click();
  }
};
$('synctoastclose').onclick = (e) => {
  e.stopPropagation();
  syncToastDismissed = true;
  $('synctoast').classList.remove('show');
};
setInterval(pollSyncToast, 3000);
$('syncclose').onclick = closeSyncDialog;
$('syncclosebtn').onclick = closeSyncDialog;
$('syncstart').onclick = startSync;
$('synccancel').onclick = cancelSync;

document.querySelectorAll('#scantabs button').forEach(b => b.onclick = () => {
  scanMode = b.dataset.t;
  scanPage[scanMode] = 0;
  document.querySelectorAll('#scantabs button').forEach(x => x.classList.toggle('on', x === b));
  scanRenderedTs = -1; renderScan();
});
$('clearhist').onclick = async () => {
  if(!(await askConfirm(t('confirmClearTitle'), t('confirmClear'), t('clearHistory')))) return;
  const res = await postJson('/api/scan/clear', {server: ($('sserver') && $('sserver').value) || 'all'});
  const data = res.data || {};
  if(!res.ok || data.ok === false){
    const errs = (data.errors && data.errors.length)
      ? data.errors.join(' · ') : apiError(res);
    showToast(t('scanClearFailed', {err: errs}), true);
  }
  await poll();
  scanRenderedTs = -1; histKey = ''; histScanTs = -1; scanPage.hist = 0;
  renderScan();
};
$('scanlist').addEventListener('click', ev => {
  const b = ev.target.closest('[data-add]');
  if(!b || b.disabled) return;
  addDeviceByAddr(b.dataset.add, b, b.dataset.server || 'local');
});
$('scanlist').addEventListener('click', ev => {
  if(ev.target.closest('[data-add]')) return;
  const row = ev.target.closest('.row[data-id][data-known="1"]');
  if(!row) return;
  select(row.dataset.id);
  $('smodal').classList.remove('show');
});
$('gcancel').onclick = closeModal;
$('mclose').onclick = closeModal;
$('gsave').onclick = saveModal;
$('gdel').onclick = deleteGroup;
$('bclose').onclick = () => $('bmodal').classList.remove('show');
$('bfilter').oninput = renderBatteryList;
$('qok').onclick = () => closeAsk(true);
$('qcancel').onclick = () => closeAsk(false);
$('qclose').onclick = () => closeAsk(false);
$('cfgAbout').onclick = openAbout;
function setThemePref(v){
  themePref = v;
  localStorage.setItem('pq_theme', v);
  onThemeChange();
}
function saveLanguage(v){
  // The tray lives in the desktop process and reads ui.language from config:
  // keep it in sync with the dashboard's per-browser language preference.
  if(cfg && cfg.ui) cfg.ui.language = v;
  fetch('/api/config', {method:'POST', headers:{'Content-Type':'application/json'},
                        body: JSON.stringify({ui: {language: v}})}).catch(() => {});
}
function setLangPref(v){
  lang = v;
  localStorage.setItem('pq_lang', lang);
  saveLanguage(lang);
  const keepWin = $('cfgWindow') ? $('cfgWindow').value : null;
  buildChartControls();
  if(keepWin !== null && $('cfgWindow')) $('cfgWindow').value = keepWin;
  applyStatic();
  setMenu($('scanmenu').classList.contains('open'));
  render();
  renderScan();
  renderUpdateStatus();
  renderUpdateBanner();
  if($('bmodal').classList.contains('show')) renderBatteryList();
  if(hist[sel]) drawChart();
}
document.querySelectorAll('input[name=theme]').forEach(r => r.onchange = () => setThemePref(r.value));
document.querySelectorAll('input[name=lang]').forEach(r => r.onchange = () => setLangPref(r.value));
$('aboutbtn').onclick = () => { setMenu(false); openAbout(); };
$('offlineretry').onclick = bootRetry;
$('offlineclose').onclick = bootCancel;
$('infoclose').onclick = () => closeInfo(true);
$('infoclosex').onclick = () => closeInfo(true);

$('aboutCheck').onclick = e => { e.preventDefault(); checkUpdates(true); };
$('updclose').onclick = () => {
  if(updateInfo && updateInfo.latest){
    localStorage.setItem('pq_update_dismissed', String(updateInfo.latest));
  }
  $('updbanner').style.display = 'none';
};
$('aclose').onclick = () => $('amodal').classList.remove('show');
$('cfgPalAdd').onclick = () => {
  if (paletteDraft.length >= 16) return;
  paletteDraft.push(PALETTE_DEF[paletteDraft.length % PALETTE_DEF.length]);
  renderPaletteEditor();
};
$('chartstyle').addEventListener('click', e => {
  const b = e.target.closest('button[data-style]');
  if(!b) return;
  chartStyle = VIEW_STYLES.includes(b.dataset.style) ? b.dataset.style : 'line';
  rememberChartView(sel);
  syncStyleControls();
  drawChart();
  scheduleViewSave();
});
$('cfgClose').onclick = closeSettings;
$('cfgRestart').onclick = openRestartDialog;
$('restartnow').onclick = restartNow;
$('restartlater').onclick = restartLater;
$('storageopclose').onclick = closeStorageOp;
$('storageopok').onclick = closeStorageOp;
$('storageopstart').onclick = startStorageAction;
$('storageoprestart').onclick = () =>
  restartApplication($('storageoprestart'), $('storageopstage'), $('storageoplog'));
$('cfgStorageApply').onclick = switchStorage;
$('cfgPurge').onclick = openPurge;
$('cfgVacuum').onclick = vacuumStorage;
$('cfgRawTransfer').onclick = transferRawStorage;
$('purgeapply').onclick = applyPurge;
$('purgeclose').onclick = () => $('purgemodal').classList.remove('show');
$('rebuildapply').onclick = applyRebuild;
$('rebuildcancel').onclick = closeRebuild;
$('rebuildclose').onclick = closeRebuild;
$('rebuildperiod').onchange = () => {
  $('rebuildcustom').hidden = $('rebuildperiod').value !== 'custom';
};

const chartEl = $('chart');
chartEl.addEventListener('mousemove', ev => {
  if(!geom) return;
  const rect = chartEl.getBoundingClientRect();
  const x = Math.max(0, Math.min(geom.W, ev.clientX - rect.left));
  if(dragSel){
    dragSel.x1 = x; drawChart(); return;
  }
  if(panning) return;
  chartEl.style.cursor = (ev.ctrlKey || ev.metaKey) ? 'crosshair' : '';
  const {P, W, t0, t1, pts} = geom;
  const tt = t0 + Math.max(0, Math.min(1, (x - P.l)/(W - P.l - P.r))) * (t1 - t0);
  hover = nearestChartIndex(pts, tt); hoverY = ev.clientY - rect.top; drawChart();
});
chartEl.addEventListener('mouseleave', () => {
  if(dragSel || panning) return;
  chartEl.style.cursor = '';
  hover = null; hoverY = null; drawChart();
});
chartEl.addEventListener('mousedown', ev => {
  if(ev.button !== 0 || !geom) return;
  const x = Math.max(0, ev.clientX - chartEl.getBoundingClientRect().left);
  if(!inPlot(x, geom)) return;
  hover = null; hoverY = null;
  if(ev.ctrlKey || ev.metaKey){
    // Ctrl+drag marks a region to zoom into
    dragSel = {x0: x, x1: x};
    chartEl.style.cursor = 'crosshair';
  } else {
    // plain drag pages through time; pan works from any preset and uses the
    // visible range itself when the chart is not zoomed yet
    panning = {x, from: zoom ? zoom.from : geom.t0, to: zoom ? zoom.to : geom.t1};
    chartEl.style.cursor = 'grabbing';
  }
  ev.preventDefault();
  drawChart();
});
window.addEventListener('mouseup', ev => {
  if(dragSel){
    const d = dragSel; dragSel = null;
    chartEl.style.cursor = '';
    if(geom && Math.abs(d.x1 - d.x0) > 8){
      setZoom(plotTime(Math.min(d.x0, d.x1), geom), plotTime(Math.max(d.x0, d.x1), geom));
    } else drawChart();
  }
  if(panning && geom){
    const p = panning; panning = null;
    chartEl.style.cursor = '';
    const x = Math.max(geom.P.l, Math.min(geom.W - geom.P.r,
              ev.clientX - chartEl.getBoundingClientRect().left));
    const dt = (x - p.x) / Math.max(1, geom.W - geom.P.l - geom.P.r) * (p.to - p.from);
    // A few pixels is a click, not a pan. Comparing seconds here made a normal
    // click on a long window pan the chart and never select a point.
    if(Math.abs(x - p.x) > 3) setZoom(p.from - dt, p.to - dt);
    else selectChartPointAt(x);
  }
});
chartEl.addEventListener('wheel', ev => {
  // a plain wheel keeps scrolling the page; Shift (or Ctrl) zooms the chart
  if(!(ev.shiftKey || ev.ctrlKey) || !geom) return;
  const x = ev.clientX - chartEl.getBoundingClientRect().left;
  if(!inPlot(x, geom)) return;
  ev.preventDefault();
  const span = geom.t1 - geom.t0;
  if(span <= 0) return;
  const anchor = plotTime(x, geom);
  const ratio = Math.max(0, Math.min(1, (anchor - geom.t0) / span));
  const delta = ev.deltaY || ev.deltaX;
  const factor = delta < 0 ? 0.8 : 1.25;
  const from = anchor - span * factor * ratio;
  setZoom(from, from + span * factor);
}, {passive: false});
chartEl.addEventListener('dblclick', () => {
  chartSelectEpoch++;
  selectedHistory = null;
  resetZoom();
  render();
});
$('zoomreset').onclick = () => resetZoom();
$('freshness').onclick = () => {
  if(!selectedHistory) return;
  chartSelectEpoch++;
  selectedHistory = null;
  render();
};
const chipResize = $('chipresize');
if(chipResize){
  chipResize.addEventListener('mousedown', ev => {
    if(ev.button !== 0) return;
    ev.preventDefault();
    const chips = $('chips');
    const startY = ev.clientY;
    const startHeight = chips.getBoundingClientRect().height;
    chipResizing = true;
    document.body.style.userSelect = 'none';
    const move = e => {
      const next = Math.max(40, Math.min(800, startHeight + (e.clientY - startY)));
      chips.style.setProperty('--chip-block-height', `${Math.round(next)}px`);
    };
    const up = () => {
      document.removeEventListener('mousemove', move);
      document.removeEventListener('mouseup', up);
      document.body.style.userSelect = '';
      const height = Math.round(chips.getBoundingClientRect().height);
      localStorage.setItem(CHIP_HEIGHT_KEY, String(height));
      chipResizing = false;
      renderChips();
    };
    document.addEventListener('mousemove', move);
    document.addEventListener('mouseup', up);
  });
}
window.addEventListener('resize', () => drawChart());

async function boot(){
  bootStartTs = performance.now();
  startBootTimer();
  const get = async path => {
    const ctl = new AbortController();
    const timer = setTimeout(() => ctl.abort(), 6000);
    try{
      const r = await fetch(path, {cache:'no-store', signal: ctl.signal});
      if(!r.ok) throw new Error('HTTP ' + r.status);
      return await r.json();
    }
    catch(e){ return null; }
    finally{ clearTimeout(timer); }
  };
  // config, meta and the first data snapshot in parallel: the boot mask goes
  // away as soon as the data is on screen, not after three sequential round-trips
  const [c, m, d] = await Promise.all([get('/api/config'), get('/api/meta'),
                                       get('/api/data'), loadTranslations(get)]);
  cfg = c; uiMeta = m;
  lang = localStorage.getItem('pq_lang') || (cfg && cfg.ui && cfg.ui.language) || 'en';
  // A browser may have saved its language before this preference was mirrored
  // into the config; align the tray language on the next boot.
  if(cfg && cfg.ui && cfg.ui.language !== lang) saveLanguage(lang);
  buildChartControls();
  applyConfig();
  applyStatic();
  applyTheme();
  openSettingsFromLocation();
  if(d){
    applyData(d);   // bootGate decides whether the mask stays up
  } else {
    poll();
  }
  setInterval(() => { if(!ppHidden && document.visibilityState !== 'hidden') poll(); }, 1000);
  setInterval(() => {
    if(!ppHidden && document.visibilityState !== 'hidden' && sel) loadHistory(sel, true);
  }, 2000);
  document.addEventListener('visibilitychange', async () => {
    if(document.visibilityState !== 'visible') return;
    if(!viewDirty && !viewSaving){
      try{
        const r = await fetch('/api/config', {cache:'no-store'});
        const fresh = r.ok ? await r.json() : null;
        if(fresh && fresh.ui){
          cfg = fresh;
          applyConfig();
          restoreChartView(sel);
          render();
          drawChart();
        }
      }catch(e){}
    }
    poll();
    if(sel) loadHistory(sel);
  });
  setTimeout(() => checkUpdates(false, true), 1500);
}
boot();
