// ---- settings modal ----
let paletteDraft = [];
let settingsSaving = false;
const RESTART_PENDING_KEY = 'pq_restart_pending';
const RESTART_FIELDS = {
  pollIntervalSec: 2,
  logIntervalSec: 10,
  historyHours: 2,
};

function restartSnapshot(source){
  const srv = (source && source.server) || {};
  const out = {};
  for(const key of Object.keys(RESTART_FIELDS))
    out[key] = Number(srv[key] ?? RESTART_FIELDS[key]);
  return out;
}

function restartFieldsChanged(before, after){
  const next = restartSnapshot(after);
  return Object.keys(RESTART_FIELDS).some(
    key => Number(before[key]) !== Number(next[key]));
}

function restartPending(){
  try{ return sessionStorage.getItem(RESTART_PENDING_KEY) === '1'; }catch(e){ return false; }
}

function setRestartPending(on){
  try{
    if(on) sessionStorage.setItem(RESTART_PENDING_KEY, '1');
    else sessionStorage.removeItem(RESTART_PENDING_KEY);
  }catch(e){}
  const btn = $('cfgRestart');
  if(btn) btn.hidden = !on;
}

function renderPaletteEditor(){
  const box = $('cfgPaletteList');
  box.innerHTML = paletteDraft.map((col, i) => `
    <div class="palrow">
      <input type="color" data-pal="${i}" value="${col}">
      <button class="iconbtn mini" type="button" data-paldel="${i}" title="${t('del')}">−</button>
    </div>`).join('');
  box.querySelectorAll('[data-pal]').forEach(inp =>
    inp.addEventListener('input', e => { paletteDraft[+e.target.dataset.pal] = e.target.value; }));
  box.querySelectorAll('[data-paldel]').forEach(btn =>
    btn.addEventListener('click', () => {
      if (paletteDraft.length > 1) {
        paletteDraft.splice(+btn.dataset.paldel, 1);
        renderPaletteEditor();
      }
    }));
  $('cfgPalAdd').style.display = paletteDraft.length >= 16 ? 'none' : '';
}

let cfgTab = 'server';
function setCfgTab(name){
  cfgTab = name || 'server';
  if(!document.querySelector(`#cfgnav .cfg-tab[data-tab="${cfgTab}"]`)) cfgTab = 'server';
  document.querySelectorAll('#cfgnav .cfg-tab').forEach(b =>
    b.classList.toggle('on', b.dataset.tab === cfgTab));
  document.querySelectorAll('#cfgmodal .cfgpanel').forEach(p =>
    p.classList.toggle('on', p.dataset.panel === cfgTab));
}
document.querySelectorAll('#cfgnav .cfg-tab').forEach(b => {
  b.onclick = () => setCfgTab(b.dataset.tab);
});

function syncRawControls(){
  const on = $('cfgRawLog').checked;
  $('cfgRawDays').disabled = !on;
  $('cfgRawArchive').disabled = !on;
  $('cfgRawDaysField').classList.toggle('disabled', !on);
  $('cfgRawArchiveRow').classList.toggle('disabled', !on);
}
$('cfgRawLog').onchange = syncRawControls;

function syncArchiveControls(){
  const on = $('cfgAutoSync') ? $('cfgAutoSync').checked : true;
  if($('cfgBackfillDays')) $('cfgBackfillDays').disabled = !on;
  if($('cfgSyncInterval')) $('cfgSyncInterval').disabled = !on;
}
$('cfgAutoSync').onchange = syncArchiveControls;

// Tray "Settings" opens this dashboard with #settings; the classic in-process
// window instead evaluates openSettings() directly after showing itself.
function openSettingsFromLocation(){
  const want = (location.hash || '').replace(/^#/, '').toLowerCase();
  if(want !== 'settings' || !cfg) return false;
  openSettings();
  try{ history.replaceState(null, '', location.pathname + location.search); }catch(e){}
  return true;
}
window.addEventListener('hashchange', openSettingsFromLocation);

function openSettings(){
  const u = (cfg && cfg.ui) || {}, c = u.colors || {}, cells = u.cells || {},
        th = u.thresholds || {}, ch = u.chart || {}, srv = (cfg && cfg.server) || {},
        tray = u.tray || {};
  $('cfgMaxColor').value = c.cellMax || '#35d07f';
  $('cfgMinColor').value = c.cellMin || '#f2a33c';
  $('cfgNormColor').value = c.cellNormal || '#58a6ff';
  $('cfgCritColor').value = c.cellCritical || '#ef5b5b';
  $('cfgNegColor').value = c.chartNegative || '#4dd0e1';
  $('cfgOfflineColor').value = c.offline || '#ef5b5b';
  $('cfgSocChargeColor').value = c.socCharge || '#35d07f';
  $('cfgSocDischargeColor').value = c.socDischarge || '#f2a33c';
  $('cfgSocIdleColor').value = c.socIdle || '#8b94a7';
  paletteDraft = (c.chartPalette && c.chartPalette.length) ? c.chartPalette.slice() : PALETTE_DEF.slice();
  renderPaletteEditor();
  $('cfgScaleMin').value = cells.scaleMinV ?? 3.00;
  $('cfgScaleMax').value = cells.scaleMaxV ?? 3.45;
  $('cfgCritMv').value = cells.criticalMv ?? 3050;
  $('cfgDOk').value = th.cellDeltaOkMv ?? 10;
  $('cfgDWarn').value = th.cellDeltaWarnMv ?? 30;
  $('cfgPOk').value = th.packSpreadOkMv ?? 60;
  $('cfgPBad').value = th.packSpreadBadMv ?? 200;
  $('cfgWindow').value = String(ch.defaultWindowSec ?? 600);
  const ax = ch.axis || {};
  $('cfgAxisCellsMin').value = ax.cellsMinV ?? 2.50;
  $('cfgAxisCellsMax').value = ax.cellsMaxV ?? 3.65;
  $('cfgAxisCurrentMin').value = ax.currentMinA ?? -100;
  $('cfgAxisCurrentMax').value = ax.currentMaxA ?? 100;
  $('cfgAxisSocMin').value = ax.socMinPct ?? 0;
  $('cfgAxisSocMax').value = ax.socMaxPct ?? 100;
  $('cfgUseBluetooth').checked = srv.useBluetooth !== false;
  syncUseBluetoothControls();
  $('cfgPoll').value = srv.pollIntervalSec ?? 2;
  $('cfgLog').value = srv.logIntervalSec ?? 10;
  $('cfgScanDur').value = srv.scanDurationSec ?? 10;
  syncScanDurLabel();
  $('cfgHist').value = srv.historyHours ?? 2;
  $('cfgRemotePoll').value = (cfg && cfg.servers && cfg.servers.pollIntervalSec) ?? 2;
  const net = (cfg && cfg.servers) || {};
  $('cfgSyncInterval').value = net.syncIntervalSec ?? 300;
  $('cfgAutoSync').checked = net.autoSyncHistory !== false;
  $('cfgBackfillDays').value = net.backfillDays ?? 30;
  $('cfgAutoScan').checked = !!net.autoScanHistory;
  syncArchiveControls();
  $('cfgAllowScan').checked = !!srv.allowRemoteScan;
  $('cfgAllowRebuild').checked = !!srv.allowRemoteRebuild;
  $('cfgTraySoc').checked = !!tray.showSoc;
  $('cfgTrayState').checked = !!tray.showState;
  $('cfgCloseToTray').checked = tray.closeToTray !== false;
  $('cfgLazyWindow').checked = tray.lazyWindow !== false;
  $('cfgRawLog').checked = !!srv.rawLog;
  $('cfgRawDays').value = srv.rawLogDays ?? 7;
  $('cfgRawArchive').checked = srv.rawMode !== 'delete';
  $('cfgStorage').value = (cfg && cfg.storage && cfg.storage.backend) || 'csv';
  $('cfgRawStorage').value = (cfg && cfg.storage && cfg.storage.raw
                              && cfg.storage.raw.backend) || 'files';
  $('cfgMerge').checked = !!(cfg && cfg.data && cfg.data.mergeSameDevice);
  syncRawControls();
  setRestartPending(restartPending());
  setCfgTab(cfgTab);
  $('cfgmodal').classList.add('show');
}

function syncUseBluetoothControls(){
  const box = $('cfgUseBluetooth');
  if(!box) return;
  const on = !!box.checked;
  for(const id of ['cfgPoll', 'cfgLog', 'cfgScanDur', 'cfgAllowScan']){
    const el = $(id);
    if(!el) continue;
    el.disabled = !on;
    const row = el.closest('.field, .switchrow');
    if(row) row.classList.toggle('disabled', !on);
  }
}
if($('cfgUseBluetooth')) $('cfgUseBluetooth').addEventListener('change', syncUseBluetoothControls);

function syncScanDurLabel(){
  const el = $('cfgScanDur'), out = $('cfgScanDurVal');
  if(el && out) out.textContent = `${el.value} ${t('secShort')}`;
}
if($('cfgScanDur')) $('cfgScanDur').addEventListener('input', syncScanDurLabel);

function numv(id, fallback){
  const v = parseFloat($(id).value);
  return Number.isFinite(v) ? v : fallback;
}

function settingsBody(){
  return {
    ui: {
      colors: {
        cellMax: $('cfgMaxColor').value,
        cellMin: $('cfgMinColor').value,
        cellNormal: $('cfgNormColor').value,
        cellCritical: $('cfgCritColor').value,
        chartNegative: $('cfgNegColor').value,
        offline: $('cfgOfflineColor').value,
        socCharge: $('cfgSocChargeColor').value,
        socDischarge: $('cfgSocDischargeColor').value,
        socIdle: $('cfgSocIdleColor').value,
        chartPalette: paletteDraft.slice()
      },
      cells: { scaleMinV: numv('cfgScaleMin', 3.00),
               scaleMaxV: numv('cfgScaleMax', 3.45),
               criticalMv: numv('cfgCritMv', 3050) },
      thresholds: { cellDeltaOkMv: numv('cfgDOk', 10),
                    cellDeltaWarnMv: numv('cfgDWarn', 30),
                    packSpreadOkMv: numv('cfgPOk', 60),
                    packSpreadBadMv: numv('cfgPBad', 200) },
      chart: { defaultWindowSec: parseInt($('cfgWindow').value, 10) || 0,
               axis: { cellsMinV: numv('cfgAxisCellsMin', 2.50),
                       cellsMaxV: numv('cfgAxisCellsMax', 3.65),
                       currentMinA: numv('cfgAxisCurrentMin', -100),
                       currentMaxA: numv('cfgAxisCurrentMax', 100),
                       socMinPct: numv('cfgAxisSocMin', 0),
                       socMaxPct: numv('cfgAxisSocMax', 100) } },
      tray: { showSoc: $('cfgTraySoc').checked,
              showState: $('cfgTrayState').checked,
              closeToTray: $('cfgCloseToTray').checked,
              lazyWindow: $('cfgLazyWindow').checked }
    },
    server: { pollIntervalSec: numv('cfgPoll', 2),
              logIntervalSec: numv('cfgLog', 10),
              scanDurationSec: numv('cfgScanDur', 10),
              useBluetooth: $('cfgUseBluetooth').checked,
              historyHours: numv('cfgHist', 2),
              allowRemoteScan: $('cfgAllowScan').checked,
              allowRemoteRebuild: $('cfgAllowRebuild').checked,
              rawLog: $('cfgRawLog').checked,
              rawLogDays: numv('cfgRawDays', 7),
              rawMode: $('cfgRawArchive').checked ? 'archive' : 'delete' },
    servers: { pollIntervalSec: numv('cfgRemotePoll', 2),
               syncIntervalSec: numv('cfgSyncInterval', 300),
               autoSyncHistory: $('cfgAutoSync').checked,
               backfillDays: numv('cfgBackfillDays', 30),
               autoScanHistory: $('cfgAutoScan').checked },
    storage: { raw: { backend: $('cfgRawStorage').value } },
    data: { mergeSameDevice: $('cfgMerge').checked }
  };
}

async function applySettings(){
  const oldDefault = cfgGet('ui.chart.defaultWindowSec', 600);
  const beforeRestart = restartSnapshot(cfg);
  const body = settingsBody();
  let result = {ok: false, restartRequired: false};
  try{
    const r = await fetch('/api/config', {method:'POST', headers:{'Content-Type':'application/json'},
                                         body: JSON.stringify(body)});
    const data = await r.json().catch(() => null);
    const saved = data && data.config;
    if(r.ok && data && data.ok && data.verified && saved && saved.ui && saved.ui.view){
      cfg = saved;
      applyConfig();
      axisKey = null; axisTarget = null; axisFit = 0; axisAnim = null;
      const newDefault = cfgGet('ui.chart.defaultWindowSec', 600);
      if(Number(newDefault) !== Number(oldDefault)){
        // apply a changed default right away instead of waiting for a reset
        winSec = Number(newDefault);
        syncWindowControls();
        scheduleViewSave();
      }
      render();
      if(sel) loadHistory(sel);
      drawChart();
      result = {ok: true,
                restartRequired: restartFieldsChanged(beforeRestart, saved)};
    }
  }catch(e){ result = {ok: false, restartRequired: false}; }
  if(!result.ok) showToast(t('viewSaveFailed'), true);
  return result;
}

let storageOpTimer = null, storageOpBusy = false, storageOpStarted = 0;
let storageOpLogStage = '', storageOpLogCurrent = '';
let storageOpRequest = null;

function storageOpBits(source){
  const bits = [];
  if(source.total) bits.push(`${Number(source.done || 0)} / ${Number(source.total)}`);
  if(source.current) bits.push(String(source.current));
  if(source.frames) bits.push(t('storageFrames', {n: source.frames}));
  if(source.skipped) bits.push(t('storageSkipped', {n: source.skipped}));
  if(source.rows) bits.push(t('storageRows', {n: source.rows}));
  if(source.files) bits.push(t('storageFiles', {n: source.files}));
  if(source.imported) bits.push(t('storageRows', {n: source.imported}));
  return bits;
}

function storageOpResultLines(source){
  const lines = [];
  const bits = storageOpBits(source);
  if(bits.length) lines.push(bits.join(' · '));
  if(source.backup) lines.push(String(source.backup));
  return lines;
}

function renderStorageOp(job){
  if(!job) return;
  const stageText = t('storageStage_' + job.stage) || t('storageOpWorking');
  $('storageopstage').textContent = stageText;
  const done = Number(job.done || 0), total = Number(job.total || 0);
  $('storageopbar').style.width = total
    ? Math.round(Math.min(100, done / total * 100)) + '%' : '35%';
  $('storageopdetail').textContent = storageOpBits(job).join(' · ');
  $('storageoperror').textContent = job.error || '';
  const log = $('storageoplog');
  if(job.stage && job.stage !== 'done' && job.stage !== 'error'
     && job.stage !== storageOpLogStage){
    storageOpLogStage = job.stage;
    storageOpLogCurrent = '';
    logAdd(log, stageText);
  }
  if(job.current && job.current !== storageOpLogCurrent){
    storageOpLogCurrent = job.current;
    logAdd(log, `${stageText} · ${job.current}`
                + (job.total ? ` (${done}/${total})` : ''));
  }
}

function openStorageOp(titleKey, request){
  storageOpRequest = request;
  storageOpBusy = false;
  storageOpLogStage = '';
  storageOpLogCurrent = '';
  logReset($('storageoplog'));
  logAdd($('storageoplog'), t('storageOpReady'));
  $('storageoptitle').textContent = t(titleKey);
  $('storageopstage').textContent = t('storageOpReady');
  $('storageopbar').style.width = '0%';
  $('storageopdetail').textContent = '';
  $('storageoperror').textContent = '';
  $('storageopstart').hidden = false;
  $('storageopstart').disabled = false;
  $('storageoprestart').hidden = true;
  $('storageopclose').disabled = false;
  $('storageopok').disabled = false;
  $('storageop').classList.add('show');
}

function closeStorageOp(){
  if(storageOpBusy) return;
  storageOpRequest = null;
  $('storageop').classList.remove('show');
}

function stopStorageOpPolling(){
  if(storageOpTimer){ clearInterval(storageOpTimer); storageOpTimer = null; }
}

async function pollStorageOp(){
  try{
    const r = await fetch('/api/storage/progress', {cache:'no-store'});
    const d = await r.json().catch(() => ({}));
    const job = d && d.job;
    if(job && (job.state === 'running'
               || Number(job.finished || 0) >= storageOpStarted)){
      renderStorageOp(job);
    }
  }catch(e){}
}

function startStorageOpPolling(){
  stopStorageOpPolling();
  storageOpTimer = setInterval(() => { if(!ppHidden) pollStorageOp(); }, 400);
}

async function startStorageAction(){
  if(storageOpBusy || !storageOpRequest) return;
  const request = storageOpRequest;
  storageOpRequest = null;
  storageOpBusy = true;
  storageOpStarted = Date.now() / 1000 - 1;
  $('storageopstart').hidden = true;
  $('storageopclose').disabled = true;
  $('storageopok').disabled = true;
  $('storageopstage').textContent = t('storageOpWorking');
  logAdd($('storageoplog'), t('storageOpWorking'));
  startStorageOpPolling();
  let res;
  try{
    res = await request();
  }catch(e){
    res = {ok:false, status:0, data:{error:String(e || '')}};
  }
  stopStorageOpPolling();
  await pollStorageOp();
  const data = (res && res.data) || {};
  const ok = !!(res && res.ok && data.ok !== false);
  if(ok){
    const lines = storageOpResultLines(data);
    const head = lines.shift() || '';
    $('storageopbar').style.width = '100%';
    $('storageopstage').textContent = t('storageOpDone');
    $('storageopdetail').textContent = [head, ...lines]
      .filter(Boolean).join('\n');
    $('storageoperror').textContent = '';
    logAdd($('storageoplog'), t('storageOpDone')
           + (head ? ': ' + head : ''));
    lines.forEach(line => logAdd($('storageoplog'), line));
    if(data.restart) $('storageoprestart').hidden = false;
  } else {
    const error = data.error || t('storageOpFailed');
    $('storageopbar').style.width = '0%';
    $('storageopstage').textContent = t('storageOpFailed');
    $('storageoperror').textContent = error;
    logAdd($('storageoplog'), t('storageOpFailed') + ': ' + error);
  }
  $('storageopclose').disabled = false;
  $('storageopok').disabled = false;
  storageOpBusy = false;
}

function runStorageAction(titleKey, request, autostart){
  if(storageOpBusy){
    showToast(t('storageOpBusy'), true);
    return false;
  }
  openStorageOp(titleKey, request);
  if(autostart) startStorageAction();
  return true;
}

function switchStorage(){
  const backend = $('cfgStorage').value;
  runStorageAction('storageSwitch', async () => {
    const res = await postJson('/api/storage/switch', {backend});
    const data = res.data || {};
    if(res.ok && data.ok){
      if(cfg && cfg.storage) cfg.storage.backend = data.backend;
      showToast(data.restart ? t('storageRestart') : t('storageSwitched'));
    } else {
      showToast(data.error || t('storageSwitchFailed'), true);
    }
    return res;
  });
}

function transferRawStorage(){
  const backend = $('cfgRawStorage').value;
  runStorageAction('rawTransfer', async () => {
    const res = await postJson('/api/storage/raw-transfer', {backend});
    const data = res.data || {};
    if(res.ok && data.ok){
      let message = t('rawTransferDone', {n: data.frames || 0});
      if(data.skipped)
        message += ' · ' + t('rawTransferSkipped', {n: data.skipped});
      showToast(message);
    } else {
      showToast(data.error || t('rawTransferFailed'), true);
    }
    return res;
  });
}

function vacuumStorage(){
  runStorageAction('vacuumDb', async () => {
    const res = await postJson('/api/storage/vacuum');
    const data = res.data || {};
    showToast(res.ok && data.ok ? t('vacuumDone')
                                : (data.error || t('vacuumFailed')),
              !(res.ok && data.ok));
    return res;
  });
}

async function restartApplication(btn, stage, log){
  btn = btn || $('storageoprestart');
  stage = stage === undefined ? $('storageopstage') : stage;
  log = log === undefined ? $('storageoplog') : log;
  const original = btn ? btn.innerHTML : '';
  const stageBefore = stage ? stage.textContent : '';
  const restore = () => {
    if(btn){ btn.disabled = false; btn.innerHTML = original; }
    if(stage) stage.textContent = stageBefore;
  };
  if(btn){ btn.disabled = true; btn.textContent = t('restarting'); }
  if(stage) stage.textContent = t('restarting');
  if(log) logAdd(log, t('restarting'));
  const res = await postJson('/api/app/restart');
  const data = res.data || {};
  if(!(res.ok && data.ok)){
    restore();
    showToast(data.error || t('restartFailed'), true);
    return false;
  }
  for(let attempt = 0; attempt < 20; attempt++){
    await new Promise(resolve => setTimeout(resolve, 1000));
    try{
      const r = await fetch('/api/about', {cache:'no-store'});
      if(r.ok){ location.reload(); return true; }
    }catch(e){}
  }
  restore();
  showToast(t('restartFailed'), true);
  return false;
}

function openRestartDialog(){
  $('restartmodal').classList.add('show');
}

function closeRestartDialog(){
  $('restartmodal').classList.remove('show');
}

async function restartNow(){
  if($('cfgmodal').classList.contains('show')){
    const res = await applySettings();
    if(!res.ok){ closeRestartDialog(); return; }
    $('cfgmodal').classList.remove('show');
  }
  setRestartPending(false);
  closeRestartDialog();
  const ok = await restartApplication($('cfgRestart'), null, null);
  if(!ok) setRestartPending(true);
}

function restartLater(){
  setRestartPending(true);
  closeRestartDialog();
}

function openPurge(){
  const now = Date.now() / 1000;
  $('purgefrom').value = toLocalInput(now - 86400);
  $('purgeto').value = toLocalInput(now);
  $('purgemodal').classList.add('show');
}

async function applyPurge(){
  const from = fromLocalInput($('purgefrom').value);
  const to = fromLocalInput($('purgeto').value);
  if(from === null || to === null || to <= from){
    showToast(t('purgeBadRange'), true);
    return;
  }
  const ok = await askConfirm(t('purgeTitle'),
    t('purgeConfirm', {rows: ''}), t('purgeApply'));
  if(!ok) return;
  runStorageAction('purgeTitle', async () => {
    const res = await postJson('/api/storage/purge', {
      from, to,
      local: $('purgelocal').checked,
      remote: $('purgeremote').checked,
      scan: $('purgescan').checked,
      raw: $('purgeraw').checked,
      allow_resync: $('purgeresync').checked
    });
    const data = res.data || {};
    if(res.ok && data.ok){
      showToast(t('purgeDone'));
      $('purgemodal').classList.remove('show');
      if(sel) loadHistory(sel);
    } else {
      showToast(data.error || t('purgeFailed'), true);
    }
    return res;
  });
}

async function closeSettings(){
  if(!$('cfgmodal').classList.contains('show') || settingsSaving) return;
  $('cfgmodal').classList.remove('show');
  settingsSaving = true;
  try{
    const result = await applySettings();
    if(result.ok && result.restartRequired) openRestartDialog();
  }finally{
    settingsSaving = false;
  }
}
