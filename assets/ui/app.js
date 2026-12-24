// ---- chart controls (built from /api/meta, one source of truth) ----
const QUICK_WINDOWS = [600, 1800, 3600, 21600, 86400, 0];
const DEFAULT_PERIOD_FALLBACK = 604800;   // 7 days when every pill was removed
// safety net only when /api/meta is unreachable; normally the server list wins
const FALLBACK_WINDOWS = [0, 300, 600, 1800, 3600, 21600, 86400, 604800,
                          2592000, 7776000, 15552000, 31536000, 63072000];
const STYLE_ICONS = {
  line:'<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"><path d="M2 12l4-6 4 3 4-6"/></svg>',
  area:'<svg viewBox="0 0 16 16" fill="currentColor"><path d="M2 12l4-6 4 3 4-6v11H2z"/></svg>',
  step:'<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"><path d="M2 11h4V7h4v3h4"/></svg>',
  bars:'<svg viewBox="0 0 16 16" fill="currentColor"><rect x="3" y="8" width="2.4" height="6" rx=".6"/><rect x="6.8" y="4" width="2.4" height="10" rx=".6"/><rect x="10.6" y="6" width="2.4" height="8" rx=".6"/></svg>',
  dots:'<svg viewBox="0 0 16 16" fill="currentColor"><circle cx="3" cy="11" r="1.6"/><circle cx="7" cy="6" r="1.6"/><circle cx="12.5" cy="10" r="1.6"/></svg>'
};

function uiWindows(){
  const list = (uiMeta && Array.isArray(uiMeta.windows) && uiMeta.windows.length)
    ? uiMeta.windows : FALLBACK_WINDOWS;
  return list.map(Number);
}

function uiStyles(){
  return (uiMeta && Array.isArray(uiMeta.styles) && uiMeta.styles.length)
    ? uiMeta.styles : VIEW_STYLES;
}

function windowPillsFromStore(){
  try{
    const raw = JSON.parse(localStorage.getItem('pq_window_pills') || 'null');
    if(Array.isArray(raw)){
      const kept = raw.map(Number).filter(w => Number.isFinite(w));
      if(kept.length) return kept;
    }
  }catch(e){}
  return null;
}
let windowPills = windowPillsFromStore() || QUICK_WINDOWS.slice();
let windowPillsLoaded = !!windowPillsFromStore();

function saveWindowPills(){
  try{ localStorage.setItem('pq_window_pills', JSON.stringify(windowPills)); }catch(e){}
}

function removeWindowPill(w){
  const wasActive = Number(winSec) === w;
  windowPills = windowPills.filter(x => Number(x) !== w);
  saveWindowPills();
  if(!wasActive){ syncWindowControls(); return; }
  if(!windowPills.length){
    // nothing left at all: bring back a useful default and select it
    windowPills = [DEFAULT_PERIOD_FALLBACK];
    saveWindowPills();
    setWindow(DEFAULT_PERIOD_FALLBACK);
    return;
  }
  // the active pill is gone: slide to the closest remaining period
  const pool = [...windowPills]
    .sort((a, b) => (Number(a) || Infinity) - (Number(b) || Infinity));
  const nearest = pool.reduce((best, x) =>
    Math.abs(Number(x) - w) < Math.abs(Number(best) - w) ? x : best, pool[0]);
  setWindow(nearest);
}

function renderWindowPills(){
  const current = Number(winSec);
  const list = [...new Set(windowPills.concat([current]))]
    .sort((a, b) => (a || Infinity) - (b || Infinity));
  $('winquick').innerHTML = list.map(w => {
    const on = Number(w) === current;
    return `<button type="button" class="pill-filter${on ? ' on' : ''}"`
      + ` data-win="${w}" aria-pressed="${String(on)}">`
      + `<span>${esc(windowLabel(w))}</span>`
      + `<span class="pillx" data-remove-win="${w}" role="button"`
      + ` aria-hidden="true">×</span>`
      + `</button>`;
  }).join('');
}

function closeWindowMenu(){
  const menu = $('winmenu'), btn = $('winmore');
  if(menu) menu.classList.remove('show');
  if(btn) btn.setAttribute('aria-expanded', 'false');
}

function syncWindowControls(){
  renderWindowPills();
  const all = $('winall'); if(all) all.value = String(winSec);
  const menu = $('winmenu');
  if(!menu) return;
  const rest = uiWindows().filter(w => !windowPills.includes(Number(w)))
    .sort((a, b) => (a || Infinity) - (b || Infinity));
  menu.innerHTML = rest.map(w =>
    `<button type="button" role="menuitem" data-win-add="${w}">`
    + `${esc(windowFullLabel(w))}</button>`).join('');
  const add = $('winadd');
  if(add) add.style.display = rest.length ? '' : 'none';
  if(!rest.length) closeWindowMenu();
}

function syncStyleControls(){
  document.querySelectorAll('#chartstyle button').forEach(b => {
    const on = b.dataset.style === chartStyle;
    b.classList.toggle('on', on);
    b.setAttribute('aria-pressed', String(on));
  });
}

function syncMetricButtons(){
  document.querySelectorAll('#metrics button').forEach(b => {
    const on = b.dataset.m === metric;
    b.classList.toggle('on', on);
    b.setAttribute('aria-pressed', String(on));
  });
}

function buildChartControls(){
  const windows = uiWindows().slice().sort((a, b) => (a || Infinity) - (b || Infinity));
  if(!windowPillsLoaded){
    const quick = QUICK_WINDOWS.filter(w => windows.includes(w));
    if(quick.length) windowPills = quick.slice();
    windowPillsLoaded = true;
  }
  $('cfgWindow').innerHTML = windows.map(w =>
    `<option value="${w}">${windowLabel(w)}</option>`).join('');
  $('winall').innerHTML = windows.map(w =>
    `<option value="${w}">${windowLabel(w)}</option>`).join('');
  $('winmore').title = t('addPeriod');
  $('winmore').setAttribute('aria-label', t('addPeriod'));
  syncAxisMenu();
  $('chartstyle').innerHTML = uiStyles().map(st => {
    const name = t('st' + st[0].toUpperCase() + st.slice(1));
    return `<button type="button" data-style="${st}" title="${name}" aria-label="${name}">${STYLE_ICONS[st] || ''}</button>`;
  }).join('');
  syncWindowControls();
  syncStyleControls();
}

function setWindow(w){
  clearZoom();
  winSec = Number(w) || 0;
  hover = null; hoverY = null; histError = false;
  rememberChartView(sel);
  syncWindowControls();
  if(sel) loadHistory(sel);
  drawChart();
  scheduleViewSave();
}

const STR = { uk:{}, en:{}, de:{} };
const LANG_CODES = ['uk', 'en', 'de'];
// Translations live in i18n/<code>.json next to this page.
async function loadTranslations(load){
  await Promise.all(LANG_CODES.map(async code => {
    const table = await load('i18n/' + code + '.json');
    if(table && typeof table === 'object') Object.assign(STR[code], table);
    else console.warn('i18n ' + code + ' is unavailable');
  }));
}

let lang = localStorage.getItem('pq_lang') || 'en';
function t(k, vars){
  const table = STR[lang] || STR.uk;
  let s = table[k] !== undefined ? table[k] : (STR.uk[k] !== undefined ? STR.uk[k] : k);
  if(vars) for(const key in vars) s = s.split('{'+key+'}').join(vars[key]);
  return s;
}
function logReset(el){
  if(!el) return;
  el.innerHTML = '';
  el.scrollTop = 0;
}

function logAdd(el, text){
  if(!el || !text) return;
  const last = el.lastElementChild;
  if(last && last.textContent === text) return;
  const line = document.createElement('div');
  line.className = 'line';
  line.textContent = text;
  el.appendChild(line);
  while(el.childElementCount > 200) el.firstElementChild.remove();
  el.scrollTop = el.scrollHeight;
}

function applyStatic(){
  document.querySelectorAll('[data-i18n]').forEach(el => { el.textContent = t(el.dataset.i18n); });
  document.querySelectorAll('[data-i18n-ph]').forEach(el => { el.placeholder = t(el.dataset.i18nPh); });
  document.querySelectorAll('[data-i18n-title]').forEach(el => { el.title = t(el.dataset.i18nTitle); });
  document.querySelectorAll('[data-i18n-aria]').forEach(el => { el.setAttribute('aria-label', t(el.dataset.i18nAria)); });
  document.querySelectorAll('[data-i18n-html]').forEach(el => { el.innerHTML = t(el.dataset.i18nHtml); });
  document.documentElement.lang = lang;
  document.querySelectorAll('input[name=lang]').forEach(r => { r.checked = r.value === lang; });
  applyCollapse();
}

let themePref = localStorage.getItem('pq_theme') || 'auto';
const themeMq = window.matchMedia ? window.matchMedia('(prefers-color-scheme: light)') : null;
function resolvedTheme(){
  if(themePref === 'light' || themePref === 'dark') return themePref;
  return themeMq && themeMq.matches ? 'light' : 'dark';
}
function applyTheme(){
  document.documentElement.setAttribute('data-theme', resolvedTheme());
  document.querySelectorAll('input[name=theme]').forEach(r => { r.checked = r.value === themePref; });
}
function onThemeChange(){
  applyTheme();
  if(sel && hist[sel]) drawChart();
}
if(themeMq){
  const onChange = () => { if(themePref === 'auto') onThemeChange(); };
  if(themeMq.addEventListener) themeMq.addEventListener('change', onChange);
  else if(themeMq.addListener) themeMq.addListener(onChange);
}

let devices = [], groups = [], sel = null, metric = 'cells', winSec = 600;
let servers = [], emptyPrompted = false, srvDraft = [], hiddenGroups = [];
let visServer = null, visData = null;
let tokenIndex = null;
let infoTimer = null, infoSig = '', infoShownAt = 0;
let infoDismissed = (() => {
  try{ return localStorage.getItem('pp_info_dismissed') || ''; }catch(e){ return ''; }
})();
const INFO_TIMEOUT_MS = 12000;
let lastDeviceMetric = 'cells';   // remember the tab used for batteries, not groups
let chartStyle = 'line';
let hist = {}, histMeta = {}, hover = null, hoverY = null, geom = null, editing = null;
// A chart tap pins one raw archive row; render() shows it until Live is clicked.
let selectedHistory = null;
let chartSelectEpoch = 0;
let histError = false;
let histLoading = {};          // id -> number of in-flight history requests
let histPending = {};          // id -> a history request is still running
let zoom = null, zoomBase = null, dragSel = null, panning = null, zoomTimer = null;
const histReq = {}, histAbort = {};   // id -> request generation / AbortController

// ---- chart zoom: server-side time range --------------------------------
function syncZoomButton(){ $('zoomreset').hidden = !zoom; }

function clearZoom(){
  clearTimeout(zoomTimer);
  zoom = null; zoomBase = null; dragSel = null; panning = null;
  if($('chart')) $('chart').style.cursor = '';
  syncZoomButton();
}

function exportHistoryCsv(){
  if(!sel){ showToast(t('noData'), true); return; }
  const meta = histMeta[sel] || {};
  let from, to;
  if(zoom){ from = zoom.from; to = zoom.to; }
  else if(meta.from && meta.to){ from = meta.from; to = meta.to; }
  else if(meta.bounds){ from = meta.bounds.from; to = meta.bounds.to; }
  if(!Number.isFinite(from) || !Number.isFinite(to) || to <= from){
    showToast(t('noData'), true);
    return;
  }
  const url = `/api/history/export?id=${encodeURIComponent(sel)}`
    + `&from=${Math.round(from)}&to=${Math.round(to)}`;
  const link = document.createElement('a');
  link.href = url;
  link.download = '';
  document.body.appendChild(link);
  link.click();
  link.remove();
}

function resetZoom(){
  if(!zoom) return;
  clearZoom();
  hover = null; hoverY = null;
  if(sel) loadHistory(sel);
  drawChart();
}

function scheduleZoomLoad(){
  clearTimeout(zoomTimer);
  zoomTimer = setTimeout(() => { if(sel) loadHistory(sel); }, 150);
}

function plotTime(x, g){
  const left = g.P.l, right = g.W - g.P.r;
  const k = Math.max(0, Math.min(1, (x - left) / Math.max(1, right - left)));
  return g.t0 + k * (g.t1 - g.t0);
}

function inPlot(x, g){ return x >= g.P.l && x <= g.W - g.P.r; }

function setZoom(a, b){
  if(!geom || !(b > a)) return;
  if(!zoomBase){
    // pan and zoom-out may roam the whole stored history when it is known,
    // otherwise they stay inside the range that is currently on screen
    const known = histMeta[sel] && histMeta[sel].bounds;
    zoomBase = (known && Number.isFinite(known.from) && Number.isFinite(known.to)
                && known.to > known.from)
      ? {from: known.from, to: known.to}
      : {from: geom.t0, to: geom.t1};
  }
  const full = zoomBase.to - zoomBase.from;
  if(full <= 0) return;
  const step = (histMeta[sel] && histMeta[sel].step) || 0;
  const span = Math.min(Math.max(b - a, Math.max(60, step * 3)), full);
  let from = a, to = a + span;
  // a window that reaches the newest sample follows incoming data instead of
  // freezing; windows over older history stay fixed
  const bounds = histMeta[sel] && histMeta[sel].bounds;
  const newest = (bounds && Number.isFinite(bounds.to)) ? bounds.to : null;
  const live = newest !== null && to >= newest - Math.max(10, step);
  if(live){
    zoomBase.to = Math.max(zoomBase.to, newest);
    from = newest - span; to = newest;
  }
  if(to > zoomBase.to){ to = zoomBase.to; from = to - span; }
  if(from < zoomBase.from){ from = zoomBase.from; to = from + span; }
  if(!zoom && Math.abs(from - geom.t0) < 1 && Math.abs(to - geom.t1) < 1){
    drawChart(); return;      // already showing this range, nothing to zoom
  }
  if(span >= full - 1e-6){ resetZoom(); return; }
  zoom = {from, to, live};
  syncZoomButton();
  hover = null; hoverY = null;
  if(sel) axisFrozen = true;  // new range: keep the scale until its data lands
  drawChart();
  scheduleZoomLoad();
}
let booted = false, bootCancelled = false, bootTimer = null, serverDown = false;
let bootWaiting = false, bootWaitTimer = null, bootStartTs = 0;
let scan = {ts:0, items:[], seen:[]}, scanRenderedTs = -1, scanRenderedSig = '', scanMode = 'air';

const COLLAPSE_KEY = 'pq_collapsed';
let collapsedBlocks = new Set();
try { collapsedBlocks = new Set(JSON.parse(localStorage.getItem(COLLAPSE_KEY) || '[]')); } catch(e) { collapsedBlocks = new Set(); }

function applyCollapse(){
  document.querySelectorAll('.block[data-block]').forEach(el => {
    const min = collapsedBlocks.has(el.dataset.block);
    el.classList.toggle('min', min);
    const btn = el.querySelector('.chev');
    if(!btn) return;
    btn.setAttribute('aria-expanded', String(!min));
    const label = t(min ? 'expand' : 'collapse');
    btn.title = label;
    btn.setAttribute('aria-label', label);
  });
}

function toggleBlock(id){
  if(collapsedBlocks.has(id)) collapsedBlocks.delete(id);
  else collapsedBlocks.add(id);
  try { localStorage.setItem(COLLAPSE_KEY, JSON.stringify([...collapsedBlocks])); } catch(e) {}
  applyCollapse();
  if(id === 'chart') drawChart();
}
let scanLive = [], scanLiveTs = {};
let histItems = [], histTotal = 0, histKey = '', histScanTs = -1, histBusy = false, histSeq = 0;
let clientsItems = [], clientsTs = 0, clientsBusy = false, clientsAllowed = true;
let scanSort = { air: {key:'rssi', dir:-1}, hist: {key:'last', dir:-1} };
let scanPage = { air: 0, hist: 0 };
const SCAN_PAGE = 50;
let battTs = -1;
let battBtChecking = false, battBtCheckSeq = 0;
let btCheckOnPoll = false;
let histMembers = {};

const GROUP_OVERLAY_KEY = 'pq_group_overlays';
const GROUP_OVERLAY_MAX = 3;
const GROUP_OVERLAY_GROUP_KEY = '__group__';

function loadGroupOverlays(){
  try{
    const raw = JSON.parse(localStorage.getItem(GROUP_OVERLAY_KEY) || '{}');
    if(raw && typeof raw === 'object' && !Array.isArray(raw)){
      const out = {};
      Object.entries(raw).forEach(([id, value]) => {
        const source = Array.isArray(value) ? {group: true, members: value}
          : (value && typeof value === 'object' ? value : null);
        if(!source) return;
        const clean = [];
        (Array.isArray(source.members) ? source.members : []).forEach(k => {
          const key = String(k || '').trim().toUpperCase();
          if(key && key !== GROUP_OVERLAY_GROUP_KEY
             && !clean.includes(key) && clean.length < GROUP_OVERLAY_MAX)
            clean.push(key);
        });
        const group = source.group !== false;
        if(clean.length || !group)
          out[String(id)] = {group, members: clean};
      });
      return out;
    }
  }catch(e){}
  return {};
}
let groupOverlays = loadGroupOverlays();

function saveGroupOverlays(){
  try{ localStorage.setItem(GROUP_OVERLAY_KEY, JSON.stringify(groupOverlays)); }
  catch(e){}
}

function saveGroupOverlayState(x, state){
  if(!x) return;
  const members = (state.members || []).slice(0, GROUP_OVERLAY_MAX);
  const group = state.group !== false;
  if(members.length || !group)
    groupOverlays[x.id] = {group, members};
  else delete groupOverlays[x.id];
  saveGroupOverlays();
}

function memberCanonicalKey(id){
  return String(id || '').split('/').pop().trim().toUpperCase();
}

function groupOverlayMembers(x){
  if(!isGroup(x)) return [];
  const raw = (x.data && Array.isArray(x.data.members) && x.data.members.length)
    ? x.data.members
    : (Array.isArray(x.members) ? x.members.map(m => ({id:m, name:m})) : []);
  const out = [], seen = new Set();
  raw.forEach(m => {
    if(!m || m.missing) return;
    const rawId = String(m.id || m.name || '');
    const key = memberCanonicalKey(rawId);
    if(!key || seen.has(key)) return;
    seen.add(key);
    out.push({key, id: rawId, name: m.name || rawId,
              connected: !!m.connected, server: m.server || 'local'});
  });
  return out;
}

function groupOverlayMode(x){
  return (x && x.data && x.data.mode) || (x && x.mode) || 'parallel';
}

function groupOverlayAllowed(x){
  return !(metric === 'pack' && groupOverlayMode(x) === 'series');
}

function groupOverlayState(x){
  if(!isGroup(x)) return {group: true, members: []};
  const saved = groupOverlays[x.id];
  const rawMembers = saved && Array.isArray(saved.members) ? saved.members : [];
  const allowed = new Set(groupOverlayMembers(x).map(m => m.key));
  const members = rawMembers.filter(k => allowed.has(k)).slice(0, GROUP_OVERLAY_MAX);
  const group = saved ? saved.group !== false : true;
  if(saved && members.length !== rawMembers.length)
    saveGroupOverlayState(x, {group, members});
  return {group, members};
}

function selectedGroupOverlayKeys(x){
  return groupOverlayState(x).members;
}

function groupAggregateVisible(x){
  return !isGroup(x) || groupOverlayState(x).group;
}

function groupOverlaySignature(x){
  if(!isGroup(x)) return '';
  const state = groupOverlayState(x);
  return (state.group ? 'g' : '') + ':' + state.members.join(',');
}

function groupAggregateColor(){
  if(metric === 'current') return '#f2a33c';
  if(metric === 'soc') return '#35d07f';
  return '#58a6ff';
}

function overlayMemberColor(x, key){
  const members = groupOverlayMembers(x);
  const idx = Math.max(0, members.findIndex(m => m.key === key));
  const pal = (typeof PALETTE !== 'undefined' && PALETTE.length)
    ? PALETTE : ['#c792ea', '#4dd0e1', '#f78fb3', '#a3e635'];
  return pal[(idx + 3) % pal.length];
}

function groupOverlaySeries(pts, m, x){
  if(!isGroup(x) || m === 'cells' || !groupOverlayAllowed(x)) return [];
  const keys = selectedGroupOverlayKeys(x);
  if(!keys.length) return [];
  const byKey = new Map((histMembers[x.id] || []).map(item =>
    [String(item.id || '').toUpperCase(), item]));
  const out = [];
  keys.forEach(key => {
    const item = byKey.get(key);
    if(!item) return;
    const byTs = new Map((item.points || []).map(p => [Number(p[0]), p]));
    const valueAt = col => pts.map(p => {
      const row = byTs.get(Number(p[0]));
      return row && row[col] != null && isFinite(row[col]) ? row[col] : null;
    });
    const unit = m === 'pack' ? 'V' : (m === 'current' ? 'A' : '%');
    const dec = m === 'pack' ? 3 : (m === 'current' ? 2 : 0);
    const col = m === 'pack' ? 1 : (m === 'current' ? 2 : 3);
    const vals = valueAt(col);
    if(!vals.some(v => v != null && isFinite(v))) return;
    out.push({name: item.name || key, color: overlayMemberColor(x, key),
              vals, unit, dec, overlay: true});
  });
  return out;
}

function renderGroupOverlayBar(){
  const bar = $('overlaybar');
  if(!bar) return;
  const x = cur();
  const members = groupOverlayMembers(x);
  if(!isGroup(x) || !members.length){ bar.hidden = true; return; }
  bar.hidden = false;
  const state = groupOverlayState(x);
  const selected = state.members;
  const allowed = groupOverlayAllowed(x);
  const list = $('overlaylist');
  const groupBtn = `<button type="button" class="overlaybtn${state.group ? ' on' : ''}"`
    + ` data-overlay="${GROUP_OVERLAY_GROUP_KEY}"`
    + ` aria-pressed="${String(state.group)}" title="${esc(t('addGroup'))}">`
    + `<span class="ovdot" style="background:${groupAggregateColor()}"></span>`
    + `<span class="ovname">${esc(t('addGroup'))}</span></button>`;
  list.innerHTML = groupBtn + members.map(m => {
    const on = selected.includes(m.key);
    const color = overlayMemberColor(x, m.key);
    const title = m.connected ? m.name : `${m.name} · ${t('offline')}`;
    return `<button type="button" class="overlaybtn${on ? ' on' : ''}"`
      + ` data-overlay="${esc(m.key)}" aria-pressed="${String(on)}"`
      + ` title="${esc(title)}"${allowed ? '' : ' disabled'}>`
      + `<span class="ovdot" style="background:${color}"></span>`
      + `<span class="ovname">${esc(m.name)}</span></button>`;
  }).join('');
  list.querySelectorAll('[data-overlay]').forEach(btn =>
    btn.onclick = () => toggleGroupOverlay(btn.dataset.overlay));
  const hint = $('overlayhint');
  if(hint){
    hint.textContent = allowed ? '' : t('overlaySeriesPackHint');
    hint.hidden = allowed;
  }
}

function toggleGroupOverlay(key){
  const x = cur();
  if(!isGroup(x)) return;
  const state = groupOverlayState(x);
  if(key === GROUP_OVERLAY_GROUP_KEY){
    state.group = !state.group;
    saveGroupOverlayState(x, state);
    renderGroupOverlayBar();
    if(hist[sel]) drawChart();
    return;
  }
  if(!groupOverlayAllowed(x)) return;
  if(!groupOverlayMembers(x).some(m => m.key === key)) return;
  const keys = state.members;
  const pos = keys.indexOf(key);
  if(pos >= 0) keys.splice(pos, 1);
  else {
    if(keys.length >= GROUP_OVERLAY_MAX){
      showToast(t('overlayLimit', {n: GROUP_OVERLAY_MAX}), true);
      return;
    }
    keys.push(key);
  }
  saveGroupOverlayState(x, state);
  renderGroupOverlayBar();
  if(hist[sel]) drawChart();
  if(sel === x.id) loadHistory(sel);
}

function items(){ return groups.concat(devices); }
function cur(){ return items().find(x => x.id === sel); }
function isGroup(x){ return !!x && x.kind === 'group'; }

// single source of truth for live/connecting/offline states
function hasData(x){
  return !!(x && x.data &&
            (x.data.pack_mv !== undefined || x.data.soc !== undefined));
}
function isOnline(x){
  if(serverDown) return false;
  return !!(x && x.connected && hasData(x));
}
function connState(x){
  if(!x) return 'none';
  if(serverDown) return 'offline';
  if(x.paused) return 'paused';
  if(isOnline(x)) return 'live';
  if(x.kind === 'group' && x.data && x.data.members_total > 0 && !x.data.online) return 'offline';
  const err = x.error;
  if(err && !/^(starting|scanning|connecting)/.test(String(err))) return 'offline';
  return 'connecting';
}
function archiveText(x, err){
  if(!x || !x.updated) return err || t('noLink');
  const age = ago(x.updated);
  return err ? t('archiveStatus', {err, ago:age}) : t('archiveOnly', {ago:age});
}
function deviceMeta(x){
  if(!x) return '';
  const original = (x.original_name && x.original_name !== x.name)
    ? `${t('originalName')}: ${x.original_name}` : '';
  const code = String(x.error || '');
  const reason = (x.paused || /^(starting|scanning|connecting|paused)$/.test(code))
    ? '' : cleanTooltipText(deviceErrorText(x), 180);
  return tooltip(
    x.paused ? t('monitorPaused') : '',
    reason,
    original,
    (x.rtt_ms !== null && x.rtt_ms !== undefined)
      ? t('bleRtt', {rtt: ValueFormat.integer(x.rtt_ms), n: x.misses || 0}) : '',
    x.protocol_label ? `BMS ${x.protocol_label}` : '',
    x.bms_version ? `${t('srvVersion')} ${x.bms_version}` : '',
    hardwareLabel(x.bms_hardware));
}
function archiveTitle(x){
  if(!x || !x.updated) return '';
  const time = new Date(x.updated * 1000).toLocaleString();
  return tooltip(t('staleTitle', {time}), deviceMeta(x));
}
function lastStamp(){
  const m = histMeta[sel];
  const to = (m && m.to) || (hist[sel] && hist[sel].length ? hist[sel][hist[sel].length-1][0] : null);
  return to ? `${fmtDate(to)} ${fmtClock(to)}` : '--';
}
function updateBusy(){
  const x = cur(), st = connState(x);
  const card = $('chartcard'), busy = $('chartbusy'), text = $('chartbusytext');
  const pin = $('statuspin');
  if(pin) pin.hidden = st !== 'connecting';
  if(!card || !busy || !text) return;
  const has = !!(hist[sel] && hist[sel].length);
  const loading = !!histLoading[sel];
  let msg = '';
  const archived = hasData(x) && !isOnline(x);
  if(!x) msg = '';
  else if(st === 'offline' || st === 'paused') msg = has ? t('lastHistory', {to: lastStamp()}) : t('noData');
  else if(loading) msg = t('histLoading');
  else if(histError) msg = t('histError');
  else if(st === 'connecting') msg = (archived && has) ? t('lastHistory', {to: lastStamp()}) : t('connecting');
  else if(!has) msg = zoom ? t('noData') : t('waitingData');
  const show = !!msg;
  const waiting = !has && !zoom && !histError;
  const spinning = st !== 'offline' && st !== 'paused' && !archived
    && (loading || st === 'connecting' || waiting);
  busy.classList.toggle('show', show);
  // with data on screen the message sits in the corner instead of covering it
  busy.classList.toggle('chip', has);
  // the spinner only runs while something is actually being fetched
  busy.classList.toggle('static', !spinning);
  card.classList.toggle('stale', st !== 'live' && has);
  card.setAttribute('aria-busy', String(spinning));
  text.textContent = msg;
  if(show) $('empty').style.display = 'none';
}

function applyData(s){
  const prev = sel;
  devices = s.devices || [];
  const allGroups = (s.groups || []).map(g => ({...g, kind:'group'}));
  hiddenGroups = allGroups.filter(g => g.hidden && (g.server || 'local') === 'local');
  groups = allGroups.filter(g => !(g.hidden && (g.server || 'local') === 'local'));
  servers = s.servers || [];
  if(s.scan) scan = s.scan;
  syncServerSelects();
  if(!sel || !items().some(x => x.id === sel)){
    const all = items();
    const next = (viewSelected && all.some(x => x.id === viewSelected)) ? viewSelected
        : (groups.length ? groups[0].id : (devices[0] && devices[0].id));
    if(next !== sel){
      sel = next;
      restoreChartView(sel);
    }
  }
  pruneChartViews();
  render();
  if(sel && sel !== prev){ clearZoom(); loadHistory(sel); }
  if($('bmodal').classList.contains('show') && scan.ts !== battTs){
    battTs = scan.ts; renderBatteryList();
  }
  if($('smodal').classList.contains('show')) renderScan();
  if($('bmodal').classList.contains('show')) renderBatteryList();
  if($('bmodal').classList.contains('show') || $('smodal').classList.contains('show'))
    syncScanButtons();
  if($('srvmodal').classList.contains('show')) refreshServerBadges();
  bootGate(s);
  maybePromptEmpty();
}

async function poll(){
  if(document.visibilityState === 'hidden') return;
  const ctl = new AbortController();
  const timer = setTimeout(() => ctl.abort(), 5000);
  try{
    const scanWanted = $('smodal').classList.contains('show')
    || $('bmodal').classList.contains('show');
    const btWanted = btCheckOnPoll;
    btCheckOnPoll = false;
    const query = [];
    if(scanWanted) query.push('scan=1');
    if(btWanted) query.push('bt=1');
  const r = await fetch('/api/data' + (query.length ? '?' + query.join('&') : ''),
                        {cache:'no-store', signal: ctl.signal});
    if(!r.ok) throw new Error('HTTP ' + r.status);
    const s = await r.json();
    const wasDown = serverDown;
    serverDown = false;
    if(wasDown) histError = false;
    applyData(s);
    if(wasDown){
      if(sel) loadHistory(sel);
      if(viewDirty) scheduleViewSave();
    }
    if(!booted) startBootTimer();
    const dlg = $('offlinemodal');
    if(dlg && dlg.classList.contains('show')) dlg.classList.remove('show');
  }catch(e){
    if(!serverDown){
      serverDown = true;
      render();
    }
  }finally{
    clearTimeout(timer);
  }
}

function hideBoot(){
  const mask = $('bootmask'); if(!mask) return;
  mask.classList.add('hide');
  setTimeout(() => mask.classList.add('done'), 260);
}

// ---- chart / filter state ----
function cleanChartView(entry){
  if(!entry || typeof entry !== 'object') return null;
  const saved = {};
  if(VIEW_METRICS.includes(entry.metric)) saved.metric = entry.metric;
  if(VIEW_STYLES.includes(entry.chartStyle)) saved.chartStyle = entry.chartStyle;
  if(Number.isFinite(Number(entry.windowSec))) saved.windowSec = Number(entry.windowSec);
  return Object.keys(saved).length ? saved : null;
}

function loadViewCharts(view){
  const out = {};
  const source = view && view.charts;
  if(source && typeof source === 'object'){
    Object.entries(source).forEach(([id, entry]) => {
      const saved = cleanChartView(entry);
      if(id && saved) out[String(id)] = saved;
    });
  }
  viewCharts = out;
}

function rememberChartView(id = sel){
  if(!id) return;
  viewCharts[String(id)] = {metric, chartStyle, windowSec: winSec};
}

function forgetChartView(id){
  if(!id) return;
  if(viewCharts[String(id)]){
    delete viewCharts[String(id)];
    scheduleViewSave();
  }
}

function restoreChartView(id){
  const saved = viewCharts[String(id || '')];
  if(!saved) return false;
  const group = isGroup(cur());
  if(saved.metric && VIEW_METRICS.includes(saved.metric)
     && !(group && saved.metric === 'cells')){
    metric = saved.metric;
    if(!group) lastDeviceMetric = metric;
  }
  if(saved.chartStyle && VIEW_STYLES.includes(saved.chartStyle))
    chartStyle = saved.chartStyle;
  if(group && metric === 'cells') metric = 'pack';
  if(Number.isFinite(Number(saved.windowSec))
     && uiWindows().some(w => Number(w) === Number(saved.windowSec))){
    winSec = Number(saved.windowSec);
  }
  syncMetricButtons();
  syncWindowControls();
  syncStyleControls();
  return true;
}

function pruneChartViews(){
  const hidden = new Set((cfg && cfg.ui && cfg.ui.hiddenDevices || []).map(String));
  (hiddenGroups || []).forEach(g => hidden.add(String(g.id)));
  let changed = false;
  Object.keys(viewCharts).forEach(id => {
    if(hidden.has(id)){ delete viewCharts[id]; changed = true; }
  });
  if(changed) scheduleViewSave();
}

function currentView(){
  // never persist the auto-switched group tab; keep what the batteries use
  return {metric: isGroup(cur()) ? (lastDeviceMetric || metric) : metric,
          chartStyle, windowSec: winSec, selected: sel || '',
          charts: Object.fromEntries(Object.entries(viewCharts)
            .map(([id, entry]) => [id, {...entry}]))};
}

function sameView(a, b){
  const chartKey = view => JSON.stringify(
    Object.keys(view && view.charts || {}).sort().map(id => [id, view.charts[id]]));
  return !!a && a.metric === b.metric && a.chartStyle === b.chartStyle
    && Number(a.windowSec) === Number(b.windowSec)
    && String(a.selected || '') === String(b.selected || '')
    && chartKey(a) === chartKey(b);
}

let toastTimer = null;
function showToast(msg, bad){
  const el = $('toast');
  if(!el) return;
  el.textContent = msg;
  el.className = 'toast show ' + (bad ? 'bad' : 'ok');
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { el.className = 'toast'; }, bad ? 3200 : 1500);
}

// POST JSON, never throws: {ok, status, data}
async function postJson(url, payload){
  try{
    const init = {method:'POST', headers:{'Content-Type':'application/json'}};
    if(payload !== undefined) init.body = JSON.stringify(payload);
    const r = await fetch(url, init);
    return {ok: r.ok, status: r.status, data: await r.json().catch(() => null)};
  }catch(e){ return {ok: false, status: 0, data: null}; }
}

function apiError(res){
  return (res.data && res.data.error) || (res.status ? 'HTTP ' + res.status : t('noLink'));
}

function scheduleViewSave(){
  if(!cfg) return;
  viewDirty = true;
  clearTimeout(viewTimer);
  viewTimer = setTimeout(saveView, 600);
}

async function saveView(){
  if(!cfg) return;
  if(serverDown){ viewDirty = true; return; }
  if(viewSaving){ viewDirty = true; return; }
  const patch = currentView();
  if(sameView(cfg.ui && cfg.ui.view, patch)){ viewDirty = false; return; }
  viewSaving = true; viewDirty = false;
  let ok = false, saved = null;
  try{
    const r = await fetch('/api/view', {method:'POST', headers:{'Content-Type':'application/json'},
                                        body: JSON.stringify(patch)});
    const data = await r.json().catch(() => null);
    saved = data && data.view;
    ok = r.ok && !!(data && data.ok && data.verified) && sameView(saved, patch);
  }catch(e){ ok = false; }
  viewSaving = false;
  if(ok){
    cfg.ui = cfg.ui || {};
    cfg.ui.view = saved;
    showToast(t('viewSaved'));
  } else {
    showToast(t('viewSaveFailed'), true);
  }
  if(viewDirty) scheduleViewSave();
}
