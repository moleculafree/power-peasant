// Behavioral harness for the dashboard chart helpers in assets/ui/charts.js.
//
// Static checks in test_ui.py only prove that a string exists; this file
// actually executes the extracted functions, so it catches helpers that
// return NaN bounds (which once made the Y grid loop draw nothing at all).
//
// Run: node tests/chart_axis_check.js   (wired into tests/test_ui.py)
const fs = require('fs');
const path = require('path');

const html = ['core.js', 'app.js', 'charts.js'].map(name => fs.readFileSync(
  path.join(__dirname, '..', 'assets', 'ui', name), 'utf8')).join('\n');

function body(name){
  const m = html.match(new RegExp('(?:async )?function ' + name + '\\([^)]*\\)\\{([\\s\\S]*?)\\n\\}'));
  if(!m) throw new Error(name + ' not found in charts.js');
  return m[0];
}

// globals the helpers read
let metric = 'current', sel = 'b1', zoom = null, winSec = 3600;
let chartStyle = 'line';
let histLoading = {}, dragSel = null, panning = null;
let axisKey = null, axisTarget = null, axisCur = null, axisFit = 0;
let axisAnim = null, axisRaf = null, axisFrozen = false;
let axisMode = 'auto', lastAxisData = null;
let ppHidden = false;
const AXIS_ANIM_MS = 280, AXIS_SHRINK_AFTER = 5;
let devices = [];
const ValueFormat = {
  fixed: (value, digits) => Number(value).toFixed(digits),
  voltage: value => Number(value).toFixed(3),
  current: value => Number(value).toFixed(2),
  power: value => Number(value).toFixed(1),
  ampHours: value => Number(value).toFixed(2),
  soc: value => Number(value).toFixed(0),
  millivolts: value => Number(value).toFixed(0),
  integer: value => Number(value).toFixed(0),
};
function cur(){ return {data: {cells_mv: [1, 2, 3, 4]}}; }
function isGroup(){ return false; }
let cfg = {ui: {chart: {axis: {
  cellsMinV: 2.5, cellsMaxV: 3.65,
  currentMinA: -100, currentMaxA: 100,
  socMinPct: 0, socMaxPct: 100}}}};
const rafQueue = [];
global.requestAnimationFrame = fn => { rafQueue.push(fn); return rafQueue.length; };
global.cancelAnimationFrame = () => {};
global.performance = { now: () => Date.now() };
global.window = { matchMedia: () => ({ matches: false }) };
const drawChart = () => {};

for (const fn of ['niceStep', 'axisBounds', 'axisKeyFor', 'axisReduced',
                  'resetAxisAnimation',
                  'axisPaint', 'axisTick', 'axisScale', 'axisCfg',
                  'axisCellCount', 'axisRangeFor', 'axisFixedTarget',
                  'axisPatchFor', 'rebucketTail', 'hoverSeries', 'hoverBin',
                  'nearestChartIndex', 'nearestChartPoint',
                  'selectedLegendValues']){
  eval(body(fn));
}

let fails = 0;
const ok = (cond, msg) => { if(!cond){ fails++; console.log('FAIL: ' + msg); } };

// 1. niceStep always yields a readable tick count
for(const span of [0.001, 0.02, 0.5, 1, 3, 7, 13, 45, 100, 999, 3600, 86400, 3.2e6]){
  const s = niceStep(span);
  const n = span / s;
  ok(n >= 4 && n <= 8, `niceStep(${span}) = ${s} gives ${n} ticks`);
}

// 2. axisBounds brackets the data with headroom and round labels
for(const [mn, mx] of [[0, 100], [13.1, 13.2], [-5, 5], [3280, 3320], [0, 0]]){
  const b = axisBounds(mn, mx);
  ok(b.hi > b.lo, `bounds(${mn},${mx}) empty: ${JSON.stringify(b)}`);
  ok(mn >= b.lo && mx <= b.hi, `bounds(${mn},${mx}) does not cover data`);
  ok(mn - b.lo >= b.step * 0.5 || b.lo === 0,
     `bounds(${mn},${mx}) left headroom too small`);
  ok(b.hi - mx >= b.step * 0.5 || b.hi === 100,
     `bounds(${mn},${mx}) right headroom too small`);
  const k = (b.hi - b.lo) / b.step;
  ok(Math.abs(k - Math.round(k)) < 1e-6, `bounds(${mn},${mx}) not on the step`);
}

// 3. SOC stays inside 0..100
metric = 'soc';
const soc = axisBounds(95, 100);
ok(soc.lo >= 0 && soc.hi <= 100, `soc bounds escaped: ${JSON.stringify(soc)}`);

// 4. hysteresis: widen at once, tighten only after enough roomy refreshes
metric = 'current';
axisKey = axisTarget = axisCur = null; axisFit = 0; axisAnim = null;
const first = axisScale(-1, 1);
const stable = axisScale(-0.9, 0.9);
ok(stable.lo === first.lo && stable.hi === first.hi,
   'in-range data moved the scale');

// 3b. an archive point drives the legend values, not the last live sample
sel = 'b1';
metric = 'current';
selectedHistory = {id: 'b1', data: {pack_mv: 13000, current_a: -2.5, soc: 55,
  cells_mv: [3300, 3301]}};
const legendSeries = [{vals: [-1]}];
ok(selectedLegendValues(legendSeries)[0] === -2.5,
   'archive current did not reach the legend');
metric = 'pack';
ok(selectedLegendValues(legendSeries)[0] === 13,
   'archive pack voltage did not reach the legend');
metric = 'cells';
ok(selectedLegendValues([{vals: [1]}, {vals: [2]}])[1] === 3301,
   'archive cell values did not reach the legend');
selectedHistory = null;
ok(selectedLegendValues(legendSeries) === null,
   'live legend fell back to a stale archive point');
axisScale(-1, 6);
ok(axisTarget.hi >= 6 && axisTarget.lo <= -1,
   'a new extreme was clipped: ' + JSON.stringify(axisTarget));
axisKey = axisTarget = null; axisFit = 0; axisCur = null;
const wide = axisScale(-6, 6);
let tightened = null;
for(let i = 0; i < 20; i++){
  axisScale(-1, 1);
  if(axisTarget.hi - axisTarget.lo < wide.hi - wide.lo){
    tightened = axisTarget;
    break;
  }
}
ok(tightened !== null, 'the scale never tightened after 20 roomy refreshes');

// 5. a range request in flight keeps the previous scale
axisKey = axisTarget = null; axisCur = {lo: -6, hi: 6}; axisFrozen = true;
histLoading = {};
const frozen = axisScale(-1, 1);
ok(frozen.lo === -6 && frozen.hi === 6, 'frozen axis moved during load');
axisFrozen = false;

// 6. the transition glides to the target instead of snapping
axisKey = axisTarget = axisCur = null; axisFit = 0; axisAnim = null;
axisScale(0, 1);
const start = {lo: axisCur.lo, hi: axisCur.hi};
axisTarget = null;
axisScale(0, 10);
ok(axisCur.lo === start.lo && axisCur.hi === start.hi,
   'axis snapped instead of animating');
ok(rafQueue.length > 0, 'no animation frame was scheduled');
const tick = rafQueue.shift();
tick(performance.now() + AXIS_ANIM_MS / 4);
ok(axisCur.hi > start.hi && axisCur.hi < axisTarget.hi,
   'mid-animation value is not between: ' + JSON.stringify(axisCur));
while(rafQueue.length) rafQueue.shift()(performance.now() + AXIS_ANIM_MS * 4);
ok(axisCur.hi === axisTarget.hi,
   'animation did not settle on the target: ' + JSON.stringify(axisCur));

// 6b. a hidden host pauses the animation (WebView2 visibility workaround)
ppHidden = true;
rafQueue.length = 0;
axisKey = axisTarget = axisCur = null; axisAnim = null;
axisScale(0, 1);
axisScale(0, 10);
ok(rafQueue.length === 0, 'hidden axis scheduled an animation frame');
axisAnim = {from: {lo: 0, hi: 10}, to: {lo: 1, hi: 11, step: 1},
            t0: performance.now()};
axisCur = {lo: 0, hi: 10, step: 1};
axisTick(performance.now());
ok(axisAnim === null && axisCur === null,
   'hidden tick did not reset the axis animation');
ppHidden = false;

// 7. rebucketTail folds raw samples onto the head grid (epoch anchored)
const step = 60;
const headBuckets = [];
for(let i = 2160; i < 2400; i += step) headBuckets.push(i + step * 0.5);
const anchor = headBuckets[headBuckets.length - 1];
const raw = [];
for(let t = anchor - 150; t <= anchor + 150; t += 2) raw.push([t, 13.1, 1, 50]);
const folded = rebucketTail(raw, step);
ok(folded.length <= 6, `tail kept ${folded.length} points, expected ~6`);
for(const row of folded){
  // an epoch grid puts every bucket midpoint at (k + 0.5) * step
  const off = (row[0] % step + step) % step;
  ok(Math.abs(off - step * 0.5) < 1e-6,
     `bucket ${row[0]} is off the head grid (phase ${off})`);
  ok(headBuckets.some(h => Math.abs(h - row[0]) < 1e-6) ||
     row[0] > headBuckets[headBuckets.length - 1],
     `bucket ${row[0]} matches no head bucket`);
}
ok(folded.every(r => r.length === 4), 'bucket rows lost their shape');
ok(folded.every(r => Math.abs(r[1] - 13.1) < 1e-6), 'pack average is wrong');
// no step means raw points pass through untouched
const passthrough = rebucketTail(raw, 0);
ok(passthrough === raw, 'raw tail was rewritten without a step');

// 8. the painted scale always carries a usable tick step
axisKey = axisTarget = axisCur = null; axisFit = 0; axisAnim = null;
const painted = axisScale(-1, 1);
ok(Number.isFinite(painted.step) && painted.step > 0,
   'axisScale lost the tick step: ' + JSON.stringify(painted));

// 9. the Y grid loop gets numbers, never NaN (NaN bounds drew no labels at all)
function tickCountOf(scale){
  const tickStep = scale.step > 0 ? scale.step : niceStep(scale.hi - scale.lo);
  const firstTick = Math.ceil(scale.lo / tickStep - 1e-9) * tickStep;
  return Math.max(0, Math.floor((scale.hi - firstTick) / tickStep + 1e-9));
}
const count = tickCountOf(painted);
ok(Number.isFinite(count) && count >= 1,
   'tick count is not a usable number: ' + count);
// the frozen path returns axisCur as-is, so it must keep the step too
axisKey = axisTarget = null; axisCur = {lo: -6, hi: 6, step: 2}; axisFrozen = true;
const frozenStep = axisScale(-1, 1);
ok(frozenStep.step === 2, 'the frozen path dropped the step');
axisFrozen = false;
// and so must the animation, frame by frame
axisKey = axisTarget = axisCur = null; axisFit = 0; axisAnim = null;
rafQueue.length = 0;
axisScale(0, 1);
axisTarget = null;
axisScale(0, 10);
while(rafQueue.length) rafQueue.shift()(performance.now() + AXIS_ANIM_MS * 4);
ok(Number.isFinite(axisCur.step) && axisCur.step > 0,
   'the animation dropped the step: ' + JSON.stringify(axisCur));
ok(tickCountOf(axisCur) >= 1, 'no ticks after the animation settled');

// 10. hover picks the series closest to the cursor, skipping gaps
const yFor = {10: 10, 20: 50, 30: 90};
const yOf = v => yFor[v];
ok(hoverSeries([10, 20, 30], yOf, 55) === 1, 'nearest series not picked');
ok(hoverSeries([10, 20, 30], yOf, 5) === 0, 'nearest series not picked (top)');
ok(hoverSeries([10, 20, 30], yOf, 200) === 2, 'nearest series not picked (bottom)');
ok(hoverSeries([null, NaN, Infinity, 30], yOf, 999) === 3,
   'unreadable values must be skipped');
ok(hoverSeries([null, NaN], yOf, 50) === null, 'no readable value means no crosshair');

// 11. hover reads the bar bin, so a dot/line agrees with the painted bar
const bins = [{t: 0}, {t: 10}, {t: 20}];
ok(hoverBin(bins, 9) === 1, 'nearest bin not picked');
ok(hoverBin(bins, -50) === 0, 'bin below range not clamped to the first');
ok(hoverBin(bins, 999) === 2, 'bin above range not clamped to the last');
ok(hoverBin([], 5) === -1, 'no bins means no bin index');

// 12. broken or hostile payloads pass through untouched
ok(rebucketTail(raw, Infinity) === raw, 'an infinite step rewrote the tail');
ok(rebucketTail(raw, NaN) === raw, 'a NaN step rewrote the tail');
ok(rebucketTail(raw, -1) === raw, 'a negative step rewrote the tail');
ok(rebucketTail([], 60).length === 0, 'an empty tail was rewritten');
ok(rebucketTail(null, 60) === null, 'a null payload was rewritten');
ok(rebucketTail('x', 60) === 'x', 'a non-array payload was rewritten');

// 13. grow-only mode never tightens but still expands to a new peak
axisMode = 'grow';
axisKey = axisTarget = axisCur = null; axisFit = 0; axisAnim = null;
rafQueue.length = 0;
metric = 'current';
axisScale(-6, 6);
const grown = {lo: axisTarget.lo, hi: axisTarget.hi};
for(let i = 0; i < 20; i++) axisScale(-1, 1);
ok(axisTarget.lo === grown.lo && axisTarget.hi === grown.hi,
   'grow-only scale tightened: ' + JSON.stringify(axisTarget));
axisScale(-1, 9);
ok(axisTarget.hi >= 9, 'grow-only scale did not expand to a peak');

// 14. fixed mode ignores the data and uses the configured metric range
axisMode = 'fixed';
metric = 'cells';
axisKey = axisTarget = axisCur = null; axisFit = 0; axisAnim = null;
rafQueue.length = 0;
axisScale(-99999, 99999);
ok(axisTarget.lo === 2500 && axisTarget.hi === 3650,
   'fixed cells range is wrong: ' + JSON.stringify(axisTarget));
metric = 'pack';
axisKey = axisTarget = axisCur = null; axisAnim = null;
axisScale(-99999, 99999);
ok(Math.abs(axisTarget.lo - 10) < 1e-9 &&
   Math.abs(axisTarget.hi - 14.6) < 1e-9,
   'fixed pack range did not use the cell count: ' + JSON.stringify(axisTarget));
metric = 'current';
axisKey = axisTarget = axisCur = null; axisAnim = null;
axisScale(-99999, 99999);
ok(axisTarget.lo === -100 && axisTarget.hi === 100,
   'fixed current range is wrong: ' + JSON.stringify(axisTarget));
metric = 'soc';
axisKey = axisTarget = axisCur = null; axisAnim = null;
axisScale(-99999, 99999);
ok(axisTarget.lo === 0 && axisTarget.hi === 100,
   'fixed soc range is wrong: ' + JSON.stringify(axisTarget));

// 15. refit maps the visible bounds back into the per-metric config units
metric = 'cells';
let patch = axisPatchFor({lo: 2800, hi: 3400});
ok(patch.cellsMinV === 2.8 && patch.cellsMaxV === 3.4,
   'cells refit patch is wrong: ' + JSON.stringify(patch));
metric = 'pack';
patch = axisPatchFor({lo: 10, hi: 14});
ok(Math.abs(patch.cellsMinV - 2.5) < 1e-9 &&
   Math.abs(patch.cellsMaxV - 3.5) < 1e-9,
   'pack refit patch is wrong: ' + JSON.stringify(patch));
metric = 'current';
patch = axisPatchFor({lo: -50, hi: 75});
ok(patch.currentMinA === -50 && patch.currentMaxA === 75,
   'current refit patch is wrong: ' + JSON.stringify(patch));
metric = 'soc';
patch = axisPatchFor({lo: 5, hi: 95});
ok(patch.socMinPct === 5 && patch.socMaxPct === 95,
   'soc refit patch is wrong: ' + JSON.stringify(patch));
axisMode = 'auto';

// 16. a chart tap picks the closest timestamp, not the first/last point
const tapPoints = [[100, 13.0], [200, 13.1], [300, 13.2]];
ok(nearestChartIndex(tapPoints, 240) === 1, 'nearest index below midpoint');
ok(nearestChartIndex(tapPoints, 260) === 2, 'nearest index above midpoint');
ok(nearestChartPoint(tapPoints, 240)[0] === 200, 'nearest point below midpoint');
ok(nearestChartPoint(tapPoints, 260)[0] === 300, 'nearest point above midpoint');
ok(nearestChartPoint([], 100) === null, 'empty chart has no point');

console.log(fails ? `${fails} FAILURE(S)` : 'ALL AXIS CHECKS PASSED');
process.exit(fails ? 1 : 0);
