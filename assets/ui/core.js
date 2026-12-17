const $ = id => document.getElementById(id);
// WebView2 keeps document.visibilityState === 'visible' when the host window
// is minimized or hidden by pywebview, so the desktop shell signals it
// explicitly and every poller checks this flag.
let ppHidden = false;
function ppSetHidden(v){
  v = !!v;
  if(v === ppHidden) return;
  ppHidden = v;
  if(v) return;
  if(typeof resetAxisAnimation === 'function') resetAxisAnimation();
  if(typeof poll === 'function') poll();
  try{ if(sel) loadHistory(sel); }catch(e){}
}
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const fmt = (v,d=2) => (v===null||v===undefined||Number.isNaN(v)) ? '--' : Number(v).toFixed(d);
// One place for dashboard display precision. Android mirrors these names in
// ValueFormat.kt; do not call toFixed()/String.format() for metric values.
const ValueFormat = {
  VOLTAGE_DECIMALS: 3,
  CURRENT_DECIMALS: 2,
  POWER_DECIMALS: 1,
  AMP_HOUR_DECIMALS: 2,
  SOC_DECIMALS: 0,
  MILLIVOLT_DECIMALS: 0,
  fixed: (v, digits) => fmt(v, digits),
  voltage: v => fmt(v, 3),
  current: v => fmt(v, 2),
  power: v => fmt(v, 1),
  ampHours: v => fmt(v, 2),
  soc: v => fmt(v, 0),
  millivolts: v => fmt(v, 0),
  integer: v => fmt(v, 0)
};
function cleanTooltipText(value, max = 160){
  let text = String(value ?? '')
    .replace(/[\u0000-\u0008\u000b\u000c\u000e-\u001f]+/g, ' ')
    .replace(/[ \t]+/g, ' ')
    .replace(/\s*\n\s*/g, '\n')
    .trim();
  if(max && text.length > max) text = text.slice(0, max - 1).trimEnd() + '…';
  return text;
}
function hardwareLabel(value){
  return String(value || '').replace(/(V[\d.]+)(?=T\d{4,}-)/g, '$1 · ').trim();
}
function tooltip(...parts){
  const lines = [];
  for(const part of parts){
    const text = cleanTooltipText(part, 240);
    if(!text) continue;
    for(const line of text.split('\n')){
      const item = line.trim();
      if(item && !lines.includes(item)) lines.push(item);
      if(lines.length >= 8) return lines.join('\n');
    }
  }
  return lines.join('\n');
}
const PALETTE_DEF = ['#58a6ff','#35d07f','#f2a33c','#c792ea','#ef5b5b','#4dd0e1','#f78fb3','#a3e635'];
// Shipped colour defaults. Values equal to these are left to CSS so the
// light/dark theme can supply its own variant; only real custom colours are
// written inline on the document root.
const COLOR_DEFAULTS = {
  cellMax: '#35d07f', cellMin: '#f2a33c', cellNormal: '#58a6ff',
  cellCritical: '#ef5b5b', chartNegative: '#4dd0e1', offline: '#ef5b5b',
  socCharge: '#35d07f', socDischarge: '#f2a33c', socIdle: '#8b94a7'
};
let PALETTE = PALETTE_DEF.slice();
let cfg = null;
let uiMeta = null;   // /api/meta: the offered windows, styles and metrics
const VIEW_METRICS = ['cells','pack','current','soc'];
const VIEW_STYLES = ['line','area','step','bars','dots'];
let viewSelected = '', viewCharts = {}, viewTimer = null, viewSaving = false, viewDirty = false;
const T = {critMv:3050, scaleMin:3.00, scaleMax:3.45, dOk:10, dWarn:30, pOk:60, pBad:200};
// protocol drivers report a generic "bms" flag; ffe0 is kept for old saved rows
const isBms = x => !!(x && (x.bms || x.ffe0));
// A recognised but recognition-only protocol (e.g. BLUETTI) has `supported: false`:
// it stays visible in Air but cannot be added or probed.
const supportsData = x => !!(x && x.protocol && x.supported !== false);
const verBadge = v => v ? ` <span class="badge ver" title="${esc(t('srvVersion'))} ${esc(v)}">v${esc(v)}</span>` : '';

function cfgGet(path, fallback){
  let o = cfg;
  for(const k of path.split('.')){
    if(!o || typeof o !== 'object' || !(k in o)) return fallback;
    o = o[k];
  }
  return (typeof o === 'number' && isFinite(o)) ? o : fallback;
}

function applyConfig(){
  const u = (cfg && cfg.ui) || {};
  const c = u.colors || {};
  const st = document.documentElement.style;
  const themeColor = (prop, key) => {
    const value = c[key];
    if(!value) return;
    if(String(value).trim().toLowerCase() === COLOR_DEFAULTS[key]){
      st.removeProperty(prop);   // let the active theme pick its own default
    } else {
      st.setProperty(prop, value);
    }
  };
  themeColor('--grn', 'cellMax');
  themeColor('--org', 'cellMin');
  themeColor('--blu', 'cellNormal');
  themeColor('--red', 'cellCritical');
  themeColor('--neg', 'chartNegative');
  themeColor('--offline', 'offline');
  themeColor('--soc-charge', 'socCharge');
  themeColor('--soc-discharge', 'socDischarge');
  themeColor('--soc-idle', 'socIdle');
  if(Array.isArray(c.chartPalette) && c.chartPalette.length) PALETTE = c.chartPalette.slice();
  T.critMv = cfgGet('ui.cells.criticalMv', 3050);
  T.scaleMin = cfgGet('ui.cells.scaleMinV', 3.00);
  T.scaleMax = cfgGet('ui.cells.scaleMaxV', 3.45);
  if(T.scaleMax <= T.scaleMin){ T.scaleMin = 3.00; T.scaleMax = 3.45; }
  T.dOk = cfgGet('ui.thresholds.cellDeltaOkMv', 10);
  T.dWarn = cfgGet('ui.thresholds.cellDeltaWarnMv', 30);
  T.pOk = cfgGet('ui.thresholds.packSpreadOkMv', 60);
  T.pBad = cfgGet('ui.thresholds.packSpreadBadMv', 200);
  const view = u.view || {};
  const defWin = cfgGet('ui.chart.defaultWindowSec', 600);
  const known = w => uiWindows().some(x => Number(x) === Number(w));
  const wanted = Number.isFinite(Number(view.windowSec)) ? Number(view.windowSec) : defWin;
  winSec = known(wanted) ? wanted : (known(defWin) ? defWin : 600);
  if(VIEW_METRICS.includes(view.metric)){ metric = view.metric; lastDeviceMetric = metric; }
  const style = VIEW_STYLES.includes(view.chartStyle) ? view.chartStyle
              : (localStorage.getItem('pq_style') || 'line');
  chartStyle = VIEW_STYLES.includes(style) ? style : 'line';
  syncWindowControls();
  syncStyleControls();
  viewSelected = typeof view.selected === 'string' ? view.selected : '';
  if(!viewDirty && !viewSaving) loadViewCharts(view);
}
