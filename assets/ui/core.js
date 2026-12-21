const $ = id => document.getElementById(id);
// WebView2 keeps document.visibilityState === 'visible' when the host window
// is minimized or hidden by pywebview, so the desktop shell signals it
// explicitly and every poller checks this flag.
let ppHidden = false;
function ppSetHidden(v){
  v = !!v;
  if(v === ppHidden) return;
  ppHidden = v;
  if(typeof ppSyncMotion === 'function') ppSyncMotion();
  if(v) return;
  if(typeof resetAxisAnimation === 'function') resetAxisAnimation();
  if(typeof poll === 'function') poll();
  try{ if(sel) loadHistory(sel); }catch(e){}
}

// One low-frequency motion driver for every looped UI animation (status-dot
// rings, the live-freshness pulse and balancing stripes).  An infinite CSS
// animation keeps WebView2's compositor awake at display refresh rate even for
// an 8 px bar; a single ~15 fps timer stops completely when nothing is visible
// or moving and otherwise publishes phase through a few root CSS variables.
let ppMotionTimer = null;
function ppReducedMotion(){
  return !!(window.matchMedia &&
    window.matchMedia('(prefers-reduced-motion: reduce)').matches);
}
function ppMotionActive(){
  if(ppHidden || document.visibilityState === 'hidden' || ppReducedMotion()) return false;
  return !!document.querySelector(
    '.dot.orbit-charge,.dot.orbit-discharge,.dot.orbit-balance,.bar.balancing,.freshness.live i');
}
function ppMotionTick(now){
  if(!ppMotionActive()){ ppSyncMotion(); return; }
  const t = Number.isFinite(now) ? now : performance.now();
  const root = document.documentElement.style;
  const spin = ((t % 1100) / 1100) * 360;
  const bal = ((t % 2400) / 2400) * 360;
  const shift = ((t % 1050) / 1050) * 15.45;
  const pulse = Math.sin(Math.PI * ((t % 1900) / 1900));
  root.setProperty('--pp-angle-charge', spin.toFixed(1) + 'deg');
  root.setProperty('--pp-angle-balance', bal.toFixed(1) + 'deg');
  root.setProperty('--pp-bal-charge', shift.toFixed(2) + 'px');
  root.setProperty('--pp-bal-discharge', (-shift).toFixed(2) + 'px');
  root.setProperty('--pp-pulse-scale', (1 + 0.22 * Math.max(0, pulse)).toFixed(3));
}
function ppSyncMotion(){
  const need = ppMotionActive();
  if(need && ppMotionTimer === null){
    ppMotionTick(performance.now());
    ppMotionTimer = setInterval(() => ppMotionTick(performance.now()), 66);
  } else if(!need && ppMotionTimer !== null){
    clearInterval(ppMotionTimer);
    ppMotionTimer = null;
  }
}
document.addEventListener('visibilitychange', () => {
  if(typeof ppSyncMotion === 'function') ppSyncMotion();
});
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
// BMS protection/failure masks arrive as raw hex strings. Only the PQ layout
// has an observed community bit map; other protocols stay raw (but still use
// the warn/bad split between protection and failure). Android mirrors this in
// ui/BmsFlags.kt; change both together and keep the parity vectors in sync.
const BmsFlags = (() => {
  const PQ_PROTECTION = Object.freeze([
    [0x00000004, 'protectOvercharge'],
    [0x00000020, 'protectOverdischarge'],
    [0x00000040, 'protectChargeOvercurrent'],
    [0x00000080, 'protectDischargeOvercurrent'],
    [0x00000100, 'protectHighTemp1'],
    [0x00000200, 'protectHighTemp2'],
    [0x00000400, 'protectLowTemp1'],
    [0x00000800, 'protectLowTemp2'],
    [0x00004000, 'protectShortCircuit']
  ]);
  const PQ_KNOWN = PQ_PROTECTION.reduce((mask, [bit]) => mask | bit, 0);
  const cleanText = value => value === undefined || value === null
    ? '' : String(value).trim();
  const isClearMask = text => text !== '' && /^0+$/.test(text);
  // PQ stores the u32 little-endian: "04000000" is byte 0 = 0x04, mask 0x04.
  function parseLeMask(text){
    if(!/^[0-9a-fA-F]{8}$/.test(text)) return null;
    let value = 0;
    for(let i = 3; i >= 0; i--){
      value = value * 256 + parseInt(text.slice(i * 2, i * 2 + 2), 16);
    }
    return value;
  }
  function decode(protocol, protect, failure){
    const p = cleanText(protect);
    const f = cleanText(failure);
    const mask = protocol === 'pq' ? parseLeMask(p) : null;
    const keys = mask ? PQ_PROTECTION.filter(([bit]) => (mask & bit) !== 0)
      .map(([, key]) => key) : [];
    return {
      available: p !== '' || f !== '',
      protect: p,
      failure: f,
      keys,
      unknown: mask ? (mask & ~PQ_KNOWN) >>> 0 : 0,
      hasProtection: p !== '' && (mask !== null ? mask !== 0 : !isClearMask(p)),
      hasFault: f !== '' && !isClearMask(f)
    };
  }
  function label(flags, translate){
    const parts = flags.keys.map(key => translate(key));
    if(flags.unknown){
      parts.push(translate('protectUnknown')
        .replace('{mask}', flags.unknown.toString(16).toUpperCase()));
    }
    return parts.length ? parts.join(', ') : `P:${flags.protect}`;
  }
  return {PQ_PROTECTION, decode, label, isClearMask, parseLeMask};
})();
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
// RSSI is rendered as a four-bar strength meter instead of raw dBm text.
// Android mirrors these thresholds in ui/SignalStrength.kt (SignalStrengthTest).
const SignalBars = (() => {
  const THRESHOLDS = [-60, -72, -84];
  function level(rssi){
    if(rssi === null || rssi === undefined || Number.isNaN(Number(rssi))) return 0;
    const value = Number(rssi);
    if(value >= THRESHOLDS[0]) return 4;
    if(value >= THRESHOLDS[1]) return 3;
    if(value >= THRESHOLDS[2]) return 2;
    return 1;
  }
  function icon(rssi, stale){
    if(rssi === null || rssi === undefined) return '—';
    const lvl = level(rssi);
    const label = stale ? t('rssiLast') : t('signalStrength', {dbm: rssi});
    const bars = [1, 2, 3, 4].map(n => `<i${n <= lvl ? ' class="on"' : ''}></i>`).join('');
    return `<span class="sigbars l${lvl}${stale ? ' stale' : ''}" role="img" aria-label="${esc(label)}" title="${esc(label)}">${bars}</span>`;
  }
  return {THRESHOLDS, level, icon};
})();
function lockIcon(encrypted){
  if(!encrypted) return '';
  const label = esc(t('encryptedHint'));
  return `<span class="lockicon" role="img" aria-label="${label}" title="${label}"><svg viewBox="0 0 24 24" aria-hidden="true"><path fill="currentColor" d="M18 8h-1V6c0-2.76-2.24-5-5-5S7 3.24 7 6v2H6c-1.1 0-2 .9-2 2v10c0 1.1.9 2 2 2h12c1.1 0 2-.9 2-2V10c0-1.1-.9-2-2-2zm-6 9c-1.1 0-2-.9-2-2s.9-2 2-2 2 .9 2 2-.9 2-2 2zm3.1-9H8.9V6c0-1.71 1.39-3.1 3.1-3.1s3.1 1.39 3.1 3.1v2z"/></svg></span>`;
}
// Already-added devices replace the add/connect button with a checkmark.
function addedIcon(known, ignored){
  if(!known || ignored) return '';
  const label = esc(t('stAdded'));
  return `<span class="addedicon" role="img" aria-label="${label}" title="${label}"><svg viewBox="0 0 24 24" aria-hidden="true"><path fill="currentColor" d="M9 16.17 4.83 12l-1.42 1.41L9 19 21 7l-1.41-1.41z"/></svg></span>`;
}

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
