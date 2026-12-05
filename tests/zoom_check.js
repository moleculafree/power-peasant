// Drag-zoom simulation: extracts plotTime/setZoom from the dashboard scripts
// and checks that the zoomed range equals the highlighted one.
const fs = require('fs');
const path = require('path');
const html = ['core.js', 'app.js', 'charts.js'].map(name => fs.readFileSync(
  path.join(__dirname, '..', 'assets', 'ui', name), 'utf8')).join('\n');

function body(name){
  const m = html.match(new RegExp('(?:async )?function ' + name + '\\([^)]*\\)\\{([\\s\\S]*?)\\n\\}'));
  if(!m) throw new Error(name + ' not found');
  return m[0];
}

// globals the helpers read
let geom = null, histMeta = {}, sel = 'b1', zoom = null, zoomBase = null;
let hover = null, hoverY = null, axisFrozen = false;
const events = [];
const drawChart = () => events.push('draw');
const syncZoomButton = () => events.push('sync');
const scheduleZoomLoad = () => events.push('load');
const resetZoom = () => events.push('reset');
const clearZoom = () => { zoom = null; zoomBase = null; };

for (const fn of ['plotTime', 'inPlot', 'setZoom', 'xAxisRange']) eval(body(fn));

let fails = 0;
const ok = (cond, msg) => { if(!cond){ fails++; console.log('FAIL: ' + msg); } };

function setup({dataFrom, dataTo, winSec, step = 2}){
  // stored points spanning the range, one every `step` minutes
  const pts = [];
  for(let t = dataFrom; t <= dataTo; t += step * 60) pts.push([t]);
  if(!pts.length || pts[pts.length - 1][0] < dataTo) pts.push([dataTo]);
  histMeta = {[sel]: {bounds: {from: dataFrom, to: dataTo}, step}};
  const {t0, t1} = xAxisRange(pts, histMeta[sel], null, winSec);
  geom = {P: {l: 52, r: 14, t: 14, b: 26}, W: 800, H: 270, t0, t1,
          pts, series: []};
  zoom = null; zoomBase = null; events.length = 0;
  return {minX: geom.P.l, maxX: geom.W - geom.P.r};
}

// A drag from px x0..x1 must zoom exactly that slice of what is on screen.
function drag(x0, x1){
  const a = plotTime(Math.min(x0, x1), geom);
  const b = plotTime(Math.max(x0, x1), geom);
  setZoom(a, b);
  return {want: [a, b], got: zoom ? [zoom.from, zoom.to] : null};
}

// Ctrl+wheel around px x, exactly as the wheel handler does it.
function wheel(x, deltaY){
  const span = geom.t1 - geom.t0;
  const anchor = plotTime(x, geom);
  const ratio = Math.max(0, Math.min(1, (anchor - geom.t0) / span));
  const factor = deltaY < 0 ? 0.8 : 1.25;
  const from = anchor - span * factor * ratio;
  setZoom(from, from + span * factor);
  return {want: [from, from + span * factor],
          got: zoom ? [zoom.from, zoom.to] : null};
}

function report(label, {want, got}, tol = 1){
  ok(got !== null, `${label}: no zoom applied (reset instead)`);
  if(!got) return;
  ok(Math.abs(got[0] - want[0]) < tol && Math.abs(got[1] - want[1]) < tol,
     `${label}: zoomed [${got}] but highlighted [${want}]`);
}

// A. data fills the window: the classic case, must zoom the highlight
{
  const {minX, maxX} = setup({dataFrom: 0, dataTo: 3600, winSec: 3600});
  const x0 = minX + (maxX - minX) * 0.25, x1 = minX + (maxX - minX) * 0.5;
  report('A drag', drag(x0, x1));
  report('A wheel', wheel((x0 + x1) / 2, -1), 120);
}

// B. stored data is shorter than the window. The plot must not start before
// the first sample: an empty strip would let a drag highlight a range the
// zoom then clamps onto the first sample, landing elsewhere.
{
  const {minX, maxX} = setup({dataFrom: 1800, dataTo: 3600, winSec: 3600});
  ok(geom.t0 >= 1800, `B: plot starts before the stored data: ${geom.t0}`);
  const x0 = minX + (maxX - minX) * 0.1, x1 = minX + (maxX - minX) * 0.4;
  report('B drag', drag(x0, x1));
  report('B wheel', wheel((x0 + x1) / 2, -1), 120);
}

// C. a partial drag zooms; selecting the whole visible range leaves the view
// as-is, because it already shows exactly that range
{
  const {minX, maxX} = setup({dataFrom: 0, dataTo: 3600, winSec: 3600});
  report('C drag part', drag(minX, minX + (maxX - minX) * 0.7));
  ok(zoom !== null, 'C: a partial drag did not zoom');

  setup({dataFrom: 0, dataTo: 3600, winSec: 3600});
  events.length = 0;
  drag(minX, maxX);
  ok(zoom === null, 'C: selecting everything must not invent a zoom range');
  ok(!events.includes('reset'), 'C: nothing to reset when no zoom was set');
}

// D. dragging into the right-hand edge still follows the newest sample
{
  const {minX, maxX} = setup({dataFrom: 0, dataTo: 3600, winSec: 3600});
  const x0 = minX + (maxX - minX) * 0.8;
  const {want, got} = drag(x0, maxX);
  ok(got !== null, 'D: no zoom applied at the right edge');
  if(got){
    ok(got[1] >= 3600 - 15, `D: right edge should reach the newest sample: ${got[1]}`);
    ok(got[0] >= want[0] - 15, `D: left edge slid too far: ${got[0]} vs ${want[0]}`);
  }
}

// E. a small drag still zooms, but keeps its own position (min zoom width)
{
  const {minX, maxX} = setup({dataFrom: 0, dataTo: 3600, winSec: 3600});
  const cx = minX + (maxX - minX) * 0.6;
  const {want, got} = drag(cx - 4, cx + 4);
  ok(got !== null, 'E: a tiny drag did not zoom');
  if(got){
    const mid = (want[0] + want[1]) / 2;
    ok(Math.abs((got[0] + got[1]) / 2 - mid) < 120,
       `E: minimum zoom slid away from the highlight: mid ${mid} vs ${got}`);
  }
}

// F. "All history" (winSec = 0) keeps the stored range and zooms it
{
  const {minX, maxX} = setup({dataFrom: 1800, dataTo: 3600, winSec: 0});
  ok(geom.t0 === 1800, `F: all-history must start at the first sample: ${geom.t0}`);
  report('F drag', drag(minX + 40, minX + 300));
}

// G. xAxisRange never starts before the stored data, for any window
{
  for(const winSec of [0, 60, 600, 3600, 86400, 604800]){
    const pts = [[1800], [3600]];
    const meta = {bounds: {from: 1800, to: 3600}};
    const {t0, t1} = xAxisRange(pts, meta, null, winSec);
    ok(t0 >= 1800, `G: winSec=${winSec} starts before the data: ${t0}`);
    ok(t1 === 3600, `G: winSec=${winSec} ends at the last sample: ${t1}`);
    ok(t1 > t0, `G: winSec=${winSec} produced an empty range`);
  }
  // a zoom range passes through untouched
  const z = xAxisRange([[1800], [3600]], {bounds: {from: 1800, to: 3600}},
                       {from: 2000, to: 2400}, 3600);
  ok(z.t0 === 2000 && z.t1 === 2400, 'G: the zoom range was not kept as-is');
}

// H. broken payloads never produce a NaN scale (span NaN draws nothing)
{
  const meta = {bounds: {from: 1800, to: 3600}};
  const cases = [
    ['NaN first timestamp', xAxisRange([[NaN], [3600]], meta, null, 3600)],
    ['NaN last timestamp', xAxisRange([[1800], [NaN]], meta, null, 3600)],
    ['infinite window', xAxisRange([[1800], [3600]], meta, null, Infinity)],
    ['NaN window', xAxisRange([[1800], [3600]], meta, null, NaN)],
    ['broken zoom', xAxisRange([[1800], [3600]], meta, {from: NaN, to: 3600}, 3600)],
    ['inverted zoom', xAxisRange([[1800], [3600]], meta, {from: 3600, to: 1800}, 3600)],
    ['empty series', xAxisRange([], null, null, 3600)],
    ['no meta', xAxisRange([[1800], [3600]], null, null, 3600)],
    ['inverted bounds', xAxisRange([[1800], [3600]],
                                   {bounds: {from: 3600, to: 1800}}, null, 3600)],
  ];
  for(const [label, range] of cases){
    ok(Number.isFinite(range.t0) && Number.isFinite(range.t1)
       && range.t1 > range.t0,
       `${label} produced a broken scale: ${JSON.stringify(range)}`);
  }
}

console.log(fails ? `${fails} FAILURE(S)` : 'ALL ZOOM CHECKS PASSED');
process.exit(fails ? 1 : 0);
