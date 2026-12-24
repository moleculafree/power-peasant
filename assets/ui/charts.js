function seriesFor(points, m){
  if(m === 'cells'){
    const nCells = points.reduce((n, p) => Math.max(n, p.length - 4), 0);
    if(!nCells) return [];
    const arr = [];
    for(let i=0;i<nCells;i++) arr.push({name:t('cellN',{n:i+1}), color:PALETTE[i%PALETTE.length],
      // a missing cell value stays null: it is a gap, not a made-up number
      vals: points.map(p => (p.length > 4+i && p[4+i] != null) ? p[4+i]*1000 : null),
      unit:'mV', dec:0});
    return arr;
  }
  if(m === 'pack') return [{name:t('pack'), color:'#58a6ff', vals:points.map(p=>p[1]), unit:'V', dec:3}];
  if(m === 'current') return [{name:t('currentS'), color:'#f2a33c', vals:points.map(p=>p[2]), unit:'A', dec:2}];
  return [{name:'SOC', color:'#35d07f', vals:points.map(p=>p[3]), unit:'%', dec:0}];
}

// ---- Y axis: nice ticks, hysteresis, smooth transitions -------------------
const AXIS_ANIM_MS = 280;      // how long a scale change glides for
const AXIS_SHRINK_AFTER = 5;   // roomy refreshes before the scale tightens
const AXIS_MODE_KEY = 'pq_axis_mode';
const AXIS_MODES = ['auto', 'grow', 'fixed'];
let axisMode = localStorage.getItem(AXIS_MODE_KEY) || 'auto';
if(!AXIS_MODES.includes(axisMode)) axisMode = 'auto';
let axisKey = null, axisTarget = null, axisCur = null, axisFit = 0;
let axisAnim = null, axisRaf = null, axisFrozen = false;
let lastAxisData = null;

function axisCfg(){
  return (cfg && cfg.ui && cfg.ui.chart && cfg.ui.chart.axis) || {};
}

function axisCellCount(){
  const count = d => (d && d.data && Array.isArray(d.data.cells_mv))
    ? d.data.cells_mv.length : 0;
  const x = cur();
  if(!x) return 16;
  let n = count(x);
  if(isGroup(x)){
    const ids = (x.members || []).map(String);
    ((x.data && x.data.members) || []).forEach(m => {
      if(m && m.id) ids.push(String(m.id));
    });
    ids.forEach(id => {
      const d = (devices || []).find(v => String(v.id) === id
        || String(v.address) === id || String(v.id).endsWith('/' + id));
      n = Math.max(n, count(d));
    });
  }
  return n || 16;
}

// Fixed Y ranges from Settings → Data.  Cells are plotted in mV; pack volts
// are the per-cell range times the battery's cell count.
function axisRangeFor(m = metric){
  const ax = axisCfg();
  const cellsMin = Number(ax.cellsMinV ?? 2.50);
  const cellsMax = Number(ax.cellsMaxV ?? 3.65);
  const pair = (lo, hi, dlo, dhi) =>
    (Number.isFinite(lo) && Number.isFinite(hi) && hi > lo)
      ? {lo, hi} : {lo: dlo, hi: dhi};
  if(m === 'cells')
    return pair(cellsMin * 1000, cellsMax * 1000, 2500, 3650);
  if(m === 'pack'){
    const n = axisCellCount();
    return pair(cellsMin * n, cellsMax * n, 2.5 * n, 3.65 * n);
  }
  if(m === 'current')
    return pair(Number(ax.currentMinA ?? -100),
                Number(ax.currentMaxA ?? 100), -100, 100);
  return pair(Number(ax.socMinPct ?? 0), Number(ax.socMaxPct ?? 100), 0, 100);
}

function axisFixedTarget(){
  const r = axisRangeFor();
  return {lo: r.lo, hi: r.hi, step: niceStep(r.hi - r.lo)};
}

function axisPatchFor(bounds){
  const n = axisCellCount();
  const r3 = v => Math.round(v * 1000) / 1000;
  const r2 = v => Math.round(v * 100) / 100;
  if(metric === 'cells')
    return {cellsMinV: r3(bounds.lo / 1000), cellsMaxV: r3(bounds.hi / 1000)};
  if(metric === 'pack')
    return {cellsMinV: r3(bounds.lo / n), cellsMaxV: r3(bounds.hi / n)};
  if(metric === 'current')
    return {currentMinA: r2(bounds.lo), currentMaxA: r2(bounds.hi)};
  return {socMinPct: Math.round(bounds.lo), socMaxPct: Math.round(bounds.hi)};
}

function axisReduced(){
  return !!(window.matchMedia
            && window.matchMedia('(prefers-reduced-motion: reduce)').matches);
}

// Smallest 1/2/5*10^n step that keeps the tick count between 4 and 8.
function niceStep(span){
  if(!(span > 0)) return 1;
  for(let e = -12; e <= 12; e++){
    const mag = Math.pow(10, e);
    for(const k of [1, 2, 5]){
      const s = k * mag, n = span / s;
      if(n >= 4 && n <= 8) return s;
    }
  }
  return span / 4;
}

// Round outward to the nice step with half a step of headroom, so a peak
// never touches the frame and the labels stay on round numbers.
function axisBounds(min, max){
  const step = niceStep(max - min);
  let lo = Math.floor(min / step) * step;
  let hi = Math.ceil(max / step) * step;
  if(!(hi > lo)) hi = lo + step;
  if(min - lo < step * 0.5) lo -= step;
  if(hi - max < step * 0.5) hi += step;
  if(metric === 'soc'){ lo = Math.max(0, lo); hi = Math.min(100, hi); }
  if(!(hi > lo)){ lo = 0; hi = 100; }
  return {lo, hi, step};
}

// Style and window scope the remembered scale; a live zoom keeps one key so
// the sliding window does not reset the axis on every refresh.
function axisKeyFor(){
  const zk = zoom ? (zoom.live ? 'live' : String(Math.round(zoom.from)))
                  : ('w' + winSec);
  const overlays = (typeof groupOverlaySignature === 'function')
    ? groupOverlaySignature(cur()) : '';
  return [sel, metric, chartStyle, zk, overlays].join('|');
}

// Glide to a new scale; hover redraws must not restart the transition.
// `step` rides along with the target on every path: ticks follow the scale
// rather than the animation, and a missing step would silently turn the Y
// grid loop's bounds into NaN and draw neither grid nor labels.
function resetAxisAnimation(){
  if(axisRaf != null) cancelAnimationFrame(axisRaf);
  axisRaf = null;
  axisAnim = null;
  axisCur = null;
}

function axisPaint(target){
  if(!axisCur){ axisCur = {lo: target.lo, hi: target.hi, step: target.step}; return axisCur; }
  axisCur.step = target.step;
  if(axisCur.lo === target.lo && axisCur.hi === target.hi){
    axisAnim = null;
    return axisCur;
  }
  if(axisReduced() || dragSel || panning){
    axisAnim = null;
    axisCur = {lo: target.lo, hi: target.hi, step: target.step};
    return axisCur;
  }
  if(!axisAnim || axisAnim.to.lo !== target.lo || axisAnim.to.hi !== target.hi){
    axisAnim = {from: {lo: axisCur.lo, hi: axisCur.hi},
                to: {lo: target.lo, hi: target.hi, step: target.step},
                t0: performance.now()};
    if(axisRaf == null && !ppHidden) axisRaf = requestAnimationFrame(axisTick);
  }
  return axisCur;
}

function axisTick(now){
  axisRaf = null;
  const a = axisAnim;
  if(!a) return;
  if(ppHidden){ resetAxisAnimation(); return; }
  const k = Math.min(1, (now - a.t0) / AXIS_ANIM_MS);
  const e = 1 - Math.pow(1 - k, 3);          // ease-out cubic
  axisCur = {lo: a.from.lo + (a.to.lo - a.from.lo) * e,
             hi: a.from.hi + (a.to.hi - a.from.hi) * e,
             step: a.to.step};
  if(k >= 1){
    axisAnim = null;
    axisCur = {lo: a.to.lo, hi: a.to.hi, step: a.to.step};
  }
  drawChart();
  if(axisAnim && axisRaf == null && !ppHidden) axisRaf = requestAnimationFrame(axisTick);
}

// Nice, hysteretic scale over what is actually painted: widen at once so
// nothing is clipped, tighten only after the data stayed comfortably inside.
function axisScale(dataLo, dataHi){
  const key = axisKeyFor();
  if(key !== axisKey){ axisKey = key; axisTarget = null; axisFit = 0; }
  lastAxisData = {lo: dataLo, hi: dataHi};
  if(axisMode === 'fixed'){
    if(!axisTarget) axisTarget = axisFixedTarget();
    return axisPaint(axisTarget);
  }
  if(metric === 'soc'){ dataLo = Math.max(0, dataLo); dataHi = Math.min(100, dataHi); }
  if(!axisTarget){
    // A range request is in flight: keep the current scale instead of sizing
    // the chart to the stale data of the previous range (double jump).
    if(axisCur && (axisFrozen || histLoading[sel] > 0)) return axisCur;
    axisTarget = axisBounds(dataLo, dataHi);
  } else {
    const t = axisTarget;
    if(dataLo < t.lo || dataHi > t.hi){
      axisTarget = axisBounds(Math.min(dataLo, t.lo), Math.max(dataHi, t.hi));
      axisFit = 0;
    } else if(axisMode !== 'grow'
              && (dataHi - dataLo) <= 0.8 * (t.hi - t.lo)){
      axisFit += 1;
      if(axisFit >= AXIS_SHRINK_AFTER){
        const tighter = axisBounds(dataLo, dataHi);
        if(tighter.hi - tighter.lo < t.hi - t.lo) axisTarget = tighter;
        axisFit = 0;
      }
    } else axisFit = 0;
  }
  return axisPaint(axisTarget);
}

function closeAxisMenu(){
  const menu = $('axismenu'), btn = $('axisbtn');
  if(menu) menu.classList.remove('show');
  if(btn) btn.setAttribute('aria-expanded', 'false');
}

function syncAxisMenu(){
  const menu = $('axismenu'), btn = $('axisbtn');
  if(!menu || !btn) return;
  const items = [['auto', 'axisAuto'], ['grow', 'axisGrow'],
                 ['fixed', 'axisFixed']];
  menu.innerHTML = items.map(([mode, key]) =>
    `<button type="button" role="menuitemradio"`
    + ` aria-checked="${String(axisMode === mode)}"`
    + ` data-axis-mode="${mode}" class="${axisMode === mode ? 'on' : ''}">`
    + `<span class="axischeck">${axisMode === mode ? '✓' : ''}</span>`
    + `<span>${esc(t(key))}</span></button>`).join('')
    + `<div class="axissep" role="separator"></div>`
    + `<button type="button" role="menuitem" data-axis-refit="1">`
    + `<span class="axischeck"></span><span>${esc(t('axisRefit'))}</span>`
    + `</button>`;
  const label = t('axisMode') + ': '
    + t(items.find(i => i[0] === axisMode)[1]);
  btn.title = label;
  btn.setAttribute('aria-label', label);
}

function setAxisMode(mode){
  if(!AXIS_MODES.includes(mode)) return;
  axisMode = mode;
  try{ localStorage.setItem(AXIS_MODE_KEY, mode); }catch(e){}
  axisKey = null; axisTarget = null; axisFit = 0; axisAnim = null;
  closeAxisMenu();
  syncAxisMenu();
  if(hist[sel]) drawChart();
}

async function refitAxis(){
  closeAxisMenu();
  const d = lastAxisData;
  if(!d || !Number.isFinite(d.lo) || !Number.isFinite(d.hi) || d.hi < d.lo)
    return;
  const bounds = axisBounds(d.lo, d.hi);
  if(axisMode !== 'fixed'){
    axisKey = null; axisTarget = null; axisFit = 0; axisAnim = null;
    if(hist[sel]) drawChart();
    return;
  }
  const patch = axisPatchFor(bounds);
  try{
    const r = await fetch('/api/config', {
      method:'POST', headers:{'Content-Type':'application/json'},
      body: JSON.stringify({ui: {chart: {axis: patch}}})});
    const data = await r.json().catch(() => null);
    if(r.ok && data && data.ok && data.config){
      cfg = data.config;
      axisKey = null; axisTarget = null; axisFit = 0; axisAnim = null;
      if(hist[sel]) drawChart();
    } else {
      showToast(t('axisRefitFailed'), true);
    }
  }catch(e){
    showToast(t('axisRefitFailed'), true);
  }
}

// The quiet tail refresh returns raw samples; fold them onto the bucket grid
// the window was served with, so a smooth head never meets a jagged tail and
// raw spikes stop driving the scale. Both sides anchor the grid at an epoch
// multiple of `step`, so the tail buckets land exactly on the head buckets.
function rebucketTail(points, step){
  // a non-finite step (e.g. 1e999 from a remote payload) would make the grid
  // origin NaN and every bucket timestamp with it
  if(!(step > 0) || !isFinite(step) || !Array.isArray(points) || !points.length){
    return points;
  }
  const first = Number(points[0][0]);
  if(!isFinite(first)) return points;
  const grid0 = Math.floor(first / step) * step;
  const buckets = new Map();
  for(const p of points){
    const ts = Number(p[0]);
    if(!isFinite(ts)) continue;
    const idx = Math.floor((ts - grid0) / step);
    let acc = buckets.get(idx);
    if(!acc){
      acc = {n: 0, len: 0, sums: new Array(p.length).fill(0)};
      buckets.set(idx, acc);
    }
    acc.n++;
    acc.len = Math.max(acc.len, p.length);
    for(let i = 1; i < p.length; i++){
      const v = p[i];
      if(v != null && isFinite(v)) acc.sums[i] += v;
    }
  }
  const out = [];
  for(const idx of [...buckets.keys()].sort((a, b) => a - b)){
    const acc = buckets.get(idx);
    const row = new Array(acc.len).fill(null);
    row[0] = Math.round(grid0 + (idx + 0.5) * step, 1);
    for(let i = 1; i < acc.len; i++){
      const sum = acc.sums[i];
      // a field no sample carried stays a gap, never a made-up zero
      if(!sum){ row[i] = null; continue; }
      const avg = sum / acc.n;
      row[i] = i === 3 ? Math.round(avg) : Math.round(avg * 1000) / 1000;
    }
    out.push(row);
  }
  return out.length ? out : points;
}

// Index of the series whose plotted value sits closest to the cursor; it
// drives the horizontal crosshair and the value pocket. Null when no series
// has a readable value there.
function hoverSeries(values, yOf, cursorY){
  let best = null, bestD = Infinity;
  values.forEach((v, i) => {
    if(v == null || !isFinite(v)) return;
    const d = Math.abs(yOf(v) - cursorY);
    if(d < bestD){ bestD = d; best = i; }
  });
  return best;
}

// Index of the bar bin a timestamp belongs to. Bars paint bin averages, so
// hover must read the bin, not the raw sample the point index points at.
function hoverBin(groups, ts){
  let best = -1, bestD = Infinity;
  groups.forEach((g, i) => {
    const d = Math.abs(g.t - ts);
    if(d < bestD){ bestD = d; best = i; }
  });
  return best;
}

// X window that is actually drawn. The requested window is clamped to the
// stored data: starting before the first sample would leave an empty strip
// that a drag can highlight, and the zoom then has to clamp that selection
// onto the first sample, landing on a different area. bounds.from is fixed,
// so the window still slides smoothly once the data covers it.
function xAxisRange(pts, meta, zoomRange, winSec){
  const finite = Number.isFinite;
  // a remote payload may carry a broken timestamp; never let it reach the
  // scale, or span becomes NaN and nothing can be plotted
  const first = pts.length && finite(pts[0][0]) ? pts[0][0] : null;
  const last = pts.length && finite(pts[pts.length - 1][0])
    ? pts[pts.length - 1][0] : null;
  if(zoomRange && finite(zoomRange.from) && finite(zoomRange.to)
     && zoomRange.to > zoomRange.from){
    return {t0: zoomRange.from, t1: zoomRange.to};
  }
  if(last == null) return {t0: 0, t1: 1};
  if(finite(winSec) && winSec > 0){
    let t0 = last - winSec;
    const stored = (meta && meta.bounds && finite(meta.bounds.from))
      ? meta.bounds.from : null;
    if(stored !== null && t0 < stored) t0 = Math.min(stored, last);
    if(t0 < last) return {t0, t1: last};
  }
  if(first != null && last > first) return {t0: first, t1: last};
  return {t0: first != null ? first : 0, t1: last};
}

function nearestChartIndex(points, ts){
  if(!points || !points.length) return -1;
  let best = 0, bd = Infinity;
  for(let index = 0; index < points.length; index++){
    const dd = Math.abs(points[index][0] - ts);
    if(dd < bd){ bd = dd; best = index; }
  }
  return best;
}

function nearestChartPoint(points, ts){
  const index = nearestChartIndex(points, ts);
  return index < 0 ? null : points[index];
}

async function selectChartPointAt(x){
  if(!geom || !sel) return false;
  const epoch = ++chartSelectEpoch;
  const {P, W, t0, t1, pts} = geom;
  if(!pts || !pts.length) return false;
  const px = Math.max(P.l, Math.min(W - P.r, x));
  const at = t0 + Math.max(0, Math.min(1,
    (px - P.l) / Math.max(1, W - P.l - P.r))) * (t1 - t0);
  const best = nearestChartPoint(pts, at);
  // A bucket can be much wider than one sample; ask for enough raw rows
  // around the tap and let the endpoint choose the exact nearest row.
  const radius = Math.max(60, (t1 - t0) / Math.max(20, pts.length));
  const fallback = () => {
    const cells = best.slice(4)
      .filter(value => typeof value === 'number' && isFinite(value))
      .map(value => value * 1000);
    selectedHistory = {
      id: sel,
      ts: best[0],
      data: {
        pack_mv: best[1] * 1000,
        current_a: best[2],
        power_w: best[1] * best[2],
        soc: best[3],
        cells_mv: cells,
        delta_mv: cells.length ? Math.max(...cells) - Math.min(...cells) : null,
      },
    };
    render();
    return true;
  };
  try{
    const url = `/api/history/point?id=${encodeURIComponent(sel)}`
      + `&ts=${encodeURIComponent(best[0])}`
      + `&radius=${encodeURIComponent(radius)}`;
    const r = await fetch(url, {cache:'no-store'});
    const payload = await r.json();
    if(epoch !== chartSelectEpoch) return false;
    if(payload && payload.ok && payload.data){
      selectedHistory = {id: sel, ts: payload.ts, data: payload.data};
      render();
      return true;
    }
  }catch(_err){ /* fall back to the plotted point below */ }
  if(epoch !== chartSelectEpoch) return false;
  return fallback();
}

function selectedLegendValues(series){
  const data = (selectedHistory && selectedHistory.id === sel)
    ? selectedHistory.data : null;
  if(!data) return null;
  if(metric === 'cells'){
    const cells = Array.isArray(data.cells_mv) ? data.cells_mv : [];
    return series.map((_s, i) => {
      const value = Number(cells[i]);
      return Number.isFinite(value) ? value : null;
    });
  }
  const raw = metric === 'pack' ? Number(data.pack_mv) / 1000
    : metric === 'current' ? Number(data.current_a)
    : metric === 'soc' ? Number(data.soc) : null;
  return [Number.isFinite(raw) ? raw : null];
}

function drawChart(){
  const cv = $('chart'), tip = $('tip'), empty = $('empty');
  // the server already returns exactly the requested window (anchored to the
  // newest measurement), so never trim or extend it on the client
  const pts = hist[sel] || [];
  const dpr = window.devicePixelRatio || 1;
  const W = cv.clientWidth, H = cv.clientHeight;
  if(!W || !H) return;
  if(cv.width !== Math.round(W*dpr) || cv.height !== Math.round(H*dpr)){
    cv.width = Math.round(W*dpr); cv.height = Math.round(H*dpr);
  }
  const ctx = cv.getContext('2d');
  ctx.setTransform(dpr,0,0,dpr,0,0);
  ctx.clearRect(0,0,W,H);
  const P = {l:52, r:14, t:14, b:26};

  // Even an empty range needs a time geometry: panning and zoom-out must work
  // after a zoom into a gap.
  const emptyGeometry = () => {
    const meta = histMeta[sel] || {};
    let t0 = zoom ? zoom.from : null;
    let t1 = zoom ? zoom.to : null;
    if(!(t1 > t0)){
      t0 = Number.isFinite(meta.from) ? meta.from : null;
      t1 = Number.isFinite(meta.to) ? meta.to : null;
    }
    if(!(t1 > t0) && meta.bounds && meta.bounds.to > meta.bounds.from){
      t0 = meta.bounds.from; t1 = meta.bounds.to;
    }
    if(!(t1 > t0)){
      t1 = Date.now() / 1000; t0 = t1 - 600;
    }
    geom = {P, W, H, t0, t1, pts: [], series: []};
  };

  if(pts.length < 2){
    emptyGeometry();
    empty.style.display='flex';
    empty.textContent = pts.length ? t('collecting') : t('noData');
    $('legend').innerHTML='';
    ctx.clearRect(0,0,W,H);
    return;
  }
  empty.style.display='none';

  const x = cur();
  const showAggregate = !isGroup(x) || groupAggregateVisible(x);
  const series = (showAggregate ? seriesFor(pts, metric) : []).concat(
    typeof groupOverlaySeries === 'function'
      ? groupOverlaySeries(pts, metric, x) : []);
  if(!series.length){
    emptyGeometry();
    empty.style.display='flex';
    empty.textContent = metric === 'cells' ? t('noCellData') : t('noData');
    $('legend').innerHTML='';
    ctx.clearRect(0,0,W,H);
    return;
  }

  const meta = histMeta[sel] || {};
  const stepSec = Number(meta.step) || 0;

  // a real pause in logging is a gap, never a straight line across it
  const deltas = [];
  for(let i=1;i<pts.length;i++){
    const dt = pts[i][0] - pts[i-1][0];
    if(dt > 0) deltas.push(dt);
  }
  deltas.sort((a,b) => a-b);
  const typical = deltas.length ? deltas[Math.floor(deltas.length/2)] : 0;
  const gapLimit = Math.max(5, stepSec * 2.5, typical * 3);
  const gapAt = i => i > 0 && (pts[i][0] - pts[i-1][0]) > gapLimit;
  const segmentsFor = vals => {
    const segs = []; let cur = [];
    vals.forEach((v,i) => {
      const ok = v != null && isFinite(v);
      if(!ok || gapAt(i)){ if(cur.length){ segs.push(cur); cur = []; } }
      if(ok) cur.push(i);
    });
    if(cur.length) segs.push(cur);
    return segs;
  };
  // bars need a few pixels per group; average real samples instead of
  // painting sub-pixel bars on top of each other (gaps start a new group)
  const binBars = () => {
    const per = pts.length / Math.max(1, Math.floor((W - P.l - P.r) / (series.length * 3 + 2)));
    const groups = []; let cur = null, next = per;
    for(let i=0;i<pts.length;i++){
      if(cur && (i >= next || gapAt(i))){ groups.push(cur); cur = null; }
      if(!cur){
        cur = {tSum:0, n:0, sums:new Array(series.length).fill(0), counts:new Array(series.length).fill(0)};
        next = i + per;
      }
      cur.tSum += pts[i][0]; cur.n++;
      series.forEach((s,si) => {
        const v = s.vals[i];
        if(v != null && isFinite(v)){ cur.sums[si] += v; cur.counts[si]++; }
      });
    }
    if(cur) groups.push(cur);
    return groups.map(g => ({
      t: g.tSum / g.n,
      vals: g.sums.map((sum,si) => g.counts[si] ? sum / g.counts[si] : null)
    }));
  };

  const barGroups = chartStyle === 'bars' ? binBars() : null;

  // Y axis: scale what is actually painted, then hold it steady. Bars are
  // averaged, so their scale must come from the bars and not from raw spikes.
  let dataLo = Infinity, dataHi = -Infinity;
  const eat = v => {
    if(v != null && isFinite(v)){ if(v < dataLo) dataLo = v; if(v > dataHi) dataHi = v; }
  };
  if(barGroups && barGroups.length) barGroups.forEach(g => g.vals.forEach(eat));
  else series.forEach(s => s.vals.forEach(eat));
  if(!isFinite(dataLo) || !isFinite(dataHi)){ dataLo = 0; dataHi = 1; }
  if(metric === 'current'){ dataLo = Math.min(dataLo, 0); dataHi = Math.max(dataHi, 0); }
  const axis = axisScale(dataLo, dataHi);
  const lo = axis.lo, hi = axis.hi;

  // x axis: the requested window itself, not the first/last point, so the plot
  // only slides as samples arrive instead of rescaling on every refresh
  const {t0, t1} = xAxisRange(pts, meta, zoom, winSec);
  const span = Math.max(1, t1 - t0);
  const X = t => P.l + (t - t0)/span * (W - P.l - P.r);
  const Y = v => H - P.b - (v - lo)/(hi - lo) * (H - P.t - P.b);

  const themeCss = getComputedStyle(document.documentElement);
  const cssVar = (name, fallback) => (themeCss.getPropertyValue(name) || '').trim() || fallback;
  const negColor = cssVar('--neg', '#4dd0e1');
  const colorFor = (color, v) => (v < 0 ? negColor : color);
  const hasNegative = vals => vals.some(v => v != null && isFinite(v) && v < 0);
  // bars, area fills and color splits grow from zero, not from the plot bottom
  // (clamped so metrics without negatives keep the full-height baseline)
  const y0 = Math.max(P.t, Math.min(H - P.b, Y(0)));

  ctx.strokeStyle = cssVar('--grid', '#222834'); ctx.fillStyle = cssVar('--mut', '#8b94a7');
  ctx.lineWidth = 1; ctx.font = '11px system-ui,Segoe UI,sans-serif';
  ctx.textAlign = 'right'; ctx.textBaseline = 'middle';
  // grid lines land on the nice step, so labels stay round and never flicker
  // between decimal places the way an arbitrary (hi-lo)/4 step used to
  // A missing or NaN step would make every bound below NaN, and `i <= NaN` is
  // false: the loop would silently draw no grid and no labels at all. Keep a
  // computed fallback so the axis can never vanish that way again.
  const tickStep = axis.step > 0 ? axis.step : niceStep(hi - lo);
  const dec = Math.max(0, Math.min(5, Math.ceil(-Math.log10(tickStep))));
  const firstTick = Math.ceil(lo / tickStep - 1e-9) * tickStep;
  const tickCount = Math.max(0, Math.floor((hi - firstTick) / tickStep + 1e-9));
  for(let i = 0; i <= tickCount; i++){
    const v = firstTick + i * tickStep;
    if(v < lo - 1e-9 || v > hi + 1e-9) continue;   // never draw past the scale
    const y = Y(v);
    ctx.beginPath(); ctx.moveTo(P.l, y); ctx.lineTo(W-P.r, y); ctx.stroke();
    ctx.fillText(ValueFormat.fixed(v, dec), P.l-8, y);
  }
  ctx.textBaseline = 'top';
  const ticks = 4;
  const axisLabel = ts => {
    if(span > 2*86400) return fmtDate(ts, span > 365*86400);
    if(span > 8*3600) return `${fmtDate(ts)} ${fmtClock(ts)}`;
    if(span > 3600) return fmtClock(ts);
    return fmtClock(ts, true);
  };
  for(let i=0;i<=ticks;i++){
    const tt = t0 + span*i/ticks;
    const lbl = axisLabel(tt);
    ctx.textAlign = i===0 ? 'left' : (i===ticks ? 'right' : 'center');
    ctx.fillText(lbl, X(tt), H - P.b + 7);
  }

  if(metric === 'current'){
    ctx.strokeStyle = cssVar('--axis', '#3a4250'); ctx.setLineDash([4,4]);
    ctx.beginPath(); ctx.moveTo(P.l, Y(0)); ctx.lineTo(W-P.r, Y(0)); ctx.stroke();
    ctx.setLineDash([]);
  }

  series.forEach((s, si) => {
    const segs = segmentsFor(s.vals);
    const buildPath = seg => {
      ctx.beginPath();
      seg.forEach((pi, k) => {
        const x = X(pts[pi][0]), y = Y(s.vals[pi]);
        if(k === 0){ ctx.moveTo(x, y); return; }
        if(chartStyle === 'step'){
          ctx.lineTo(x, Y(s.vals[seg[k-1]])); ctx.lineTo(x, y);
        } else ctx.lineTo(x, y);
      });
    };

    if(chartStyle === 'bars'){
      const slot = (W - P.l - P.r) / Math.max(1, barGroups.length - 1);
      const groupW = Math.max(1, slot * 0.78);
      const bw = Math.max(1, groupW / series.length);
      const barW = Math.max(1, bw - 1);
      ctx.globalAlpha = 0.85;
      barGroups.forEach(g => {
        const v = g.vals[si];
        if(v == null || !isFinite(v)) return;
        const y = Y(v);
        const x = X(g.t) - groupW/2 + si*bw;
        ctx.fillStyle = colorFor(s.color, v);
        // positives grow up from zero, negatives hang down from it
        ctx.fillRect(x, Math.min(y, y0), barW, Math.max(1, Math.abs(y0 - y)));
      });
      ctx.globalAlpha = 1;
      return;
    }

    if(chartStyle === 'dots'){
      pts.forEach((p,i) => {
        const v = s.vals[i];
        if(v == null || !isFinite(v)) return;
        ctx.fillStyle = colorFor(s.color, v);
        ctx.beginPath(); ctx.arc(X(p[0]), Y(v), 1.8, 0, Math.PI*2); ctx.fill();
      });
      return;
    }

    if(chartStyle === 'area'){
      // fill from zero in both directions, each side in its own color
      const fillSide = (color, top, bottom) => {
        ctx.save();
        ctx.beginPath(); ctx.rect(P.l, top, W - P.l - P.r, Math.max(0, bottom - top)); ctx.clip();
        ctx.fillStyle = color; ctx.globalAlpha = 0.14;
        segs.forEach(seg => {
          if(seg.length < 2) return;
          buildPath(seg);
          ctx.lineTo(X(pts[seg[seg.length-1]][0]), y0);
          ctx.lineTo(X(pts[seg[0]][0]), y0);
          ctx.closePath(); ctx.fill();
        });
        ctx.restore();
      };
      fillSide(s.color, P.t, y0);
      if(hasNegative(s.vals)) fillSide(negColor, y0, H - P.b);
    }

    const strokeSegs = color => {
      ctx.strokeStyle = color;
      ctx.lineWidth = s.overlay ? 1.35 : 1.8;
      ctx.lineJoin = 'round';
      segs.forEach(seg => {
        if(seg.length > 1){ buildPath(seg); ctx.stroke(); return; }
        // a lone real measurement must stay visible, not vanish between gaps
        ctx.fillStyle = color;
        ctx.beginPath();
        ctx.arc(X(pts[seg[0]][0]), Y(s.vals[seg[0]]), 1.8, 0, Math.PI*2); ctx.fill();
      });
    };
    if(hasNegative(s.vals)){
      // paint the same path twice, clipped above and below the zero line
      const strokeSide = (color, top, bottom) => {
        ctx.save();
        ctx.beginPath(); ctx.rect(P.l, top, W - P.l - P.r, Math.max(0, bottom - top)); ctx.clip();
        strokeSegs(color); ctx.restore();
      };
      strokeSide(s.color, P.t, y0);
      strokeSide(negColor, y0, H - P.b);
    } else strokeSegs(s.color);

    // marker on the last real measurement only
    let li = s.vals.length - 1;
    while(li >= 0 && (s.vals[li] == null || !isFinite(s.vals[li]))) li--;
    if(li >= 0){
      ctx.fillStyle = colorFor(s.color, s.vals[li]);
      ctx.beginPath(); ctx.arc(X(pts[li][0]), Y(s.vals[li]), 2.6, 0, Math.PI*2); ctx.fill();
    }
  });

  geom = {P, W, H, t0, t1, pts, series};

  if(dragSel){
    // selection rectangle for drag-to-zoom, clamped to the plot area
    const a = Math.max(P.l, Math.min(dragSel.x0, dragSel.x1));
    const b = Math.min(W - P.r, Math.max(dragSel.x0, dragSel.x1));
    ctx.save();
    ctx.fillStyle = cssVar('--blu', '#58a6ff'); ctx.globalAlpha = 0.14;
    ctx.fillRect(a, P.t, Math.max(0, b - a), H - P.t - P.b);
    ctx.globalAlpha = 0.8; ctx.lineWidth = 1;
    ctx.strokeStyle = cssVar('--blu', '#58a6ff');
    ctx.strokeRect(a + 0.5, P.t + 0.5, Math.max(0, b - a - 1), H - P.t - P.b - 1);
    ctx.restore();
  }

  let legendVals = null;
  if(hover !== null && hover >= 0 && hover < pts.length){
    const hx = X(pts[hover][0]);
    // For bars the painted value is the bin average, not the raw sample the
    // hover index points at; dots, lines and the crosshair must agree with
    // the bar that is actually on screen.
    const binIdx = (chartStyle === 'bars' && barGroups && barGroups.length)
      ? hoverBin(barGroups, pts[hover][0]) : -1;
    const hvals = series.map((s, si) =>
      binIdx >= 0 ? barGroups[binIdx].vals[si] : s.vals[hover]);
    legendVals = hvals;
    // the series whose point sits closest to the cursor drives the crosshair
    const cursorY = hoverY == null ? H / 2 : hoverY;
    const hov = hoverSeries(hvals, Y, cursorY);

    ctx.strokeStyle = cssVar('--hoverline', '#5a6678'); ctx.lineWidth = 1;
    ctx.beginPath(); ctx.moveTo(hx, P.t); ctx.lineTo(hx, H-P.b); ctx.stroke();
    series.forEach((s, si) => {
      const v = hvals[si];
      if(v == null || !isFinite(v)) return;
      ctx.fillStyle = colorFor(s.color, v);
      ctx.beginPath();
      ctx.arc(hx, Y(v), si === hov ? 4.5 : 3, 0, Math.PI*2);
      ctx.fill();
    });

    // Horizontal crosshair with a value pocket on the scale: reading a value
    // used to mean jumping from the cursor across to the Y labels.
    if(hov !== null){
      const s = series[hov], v = hvals[hov], hy = Y(v);
      ctx.save();
      ctx.strokeStyle = cssVar('--hoverline', '#5a6678');
      ctx.setLineDash([4, 4]);
      ctx.beginPath(); ctx.moveTo(P.l, hy); ctx.lineTo(W - P.r, hy); ctx.stroke();
      ctx.restore();
      const label = `${ValueFormat.fixed(v, s.dec)} ${s.unit}`;
      ctx.font = '11px system-ui,Segoe UI,sans-serif';
      const bw = Math.ceil(ctx.measureText(label).width) + 10, bh = 15;
      const bx = P.l + 4;
      const by = Math.max(P.t, Math.min(H - P.b - bh, hy - bh / 2));
      ctx.fillStyle = cssVar('--tip', '#1b2130');
      ctx.strokeStyle = cssVar('--line', '#2a3242');
      ctx.lineWidth = 1;
      ctx.beginPath();
      if(ctx.roundRect) ctx.roundRect(bx, by, bw, bh, 4);
      else ctx.rect(bx, by, bw, bh);
      ctx.fill(); ctx.stroke();
      ctx.fillStyle = colorFor(s.color, v);
      ctx.textAlign = 'left'; ctx.textBaseline = 'middle';
      ctx.fillText(label, bx + 5, by + bh / 2 + 0.5);
    }

    const dt = (span > 3600 ? fmtDate(pts[hover][0], span > 365*86400) + ' ' : '')
             + fmtClock(pts[hover][0], true);
    tip.innerHTML = `<b>${dt}</b>` + series.map((s, si) => {
      const v = hvals[si];
      const txt = (v == null || !isFinite(v)) ? '--' : `${ValueFormat.fixed(v, s.dec)} ${s.unit}`;
      return `<div${si === hov ? ' style="font-weight:700"' : ''}>`
           + `<span style="color:${colorFor(s.color, v)}">●</span> ${s.name}: `
           + `<b>${txt}</b></div>`;
    }).join('');
    // keep the tip next to the cursor but flip it at the edges so it never
    // covers the hovered point or the plot edge
    tip.style.display = 'block';
    const tw = tip.offsetWidth, th = tip.offsetHeight, gap = 12;
    const hy = (hoverY == null) ? H / 2 : Math.max(0, Math.min(H, hoverY));
    let tx = hx + gap;
    if(tx + tw > W - 2) tx = hx - tw - gap;
    tx = Math.max(2, Math.min(tx, Math.max(2, W - tw - 2)));
    let ty = hy - th - gap;
    if(ty < 2) ty = hy + gap;
    ty = Math.max(2, Math.min(ty, Math.max(2, H - th - 2)));
    tip.style.left = (cv.offsetLeft + tx) + 'px';
    tip.style.top = (cv.offsetTop + ty) + 'px';
  } else tip.style.display = 'none';

  const selectedVals = legendVals ? null : selectedLegendValues(series);
  $('legend').innerHTML = series.map((s, si) => {
    let value;
    if(legendVals) value = legendVals[si];
    else if(selectedVals) value = selectedVals[si];
    else{
      let li = s.vals.length - 1;
      while(li >= 0 && (s.vals[li] == null || !isFinite(s.vals[li]))) li--;
      value = li >= 0 ? s.vals[li] : null;
    }
    if(value != null && !isFinite(value)) value = null;
    const txt = value == null ? '--' : `${ValueFormat.fixed(value, s.dec)} ${s.unit}`;
    const col = colorFor(s.color, value == null ? 0 : value);
    return `<span><span style="color:${col}">■</span> ${s.name} ${txt}</span>`;
  }).join('');
}
