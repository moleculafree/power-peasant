// Behavioural checks for the scan dialog filters and tab counts.
// Run: node tests/scan_filter_check.js   (wired into tests/test_ui.py)
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const assert = require('assert');

const ui = path.join(__dirname, '..', 'assets', 'ui');
const scanJs = fs.readFileSync(path.join(ui, 'scan.js'), 'utf8');
const bootJs = fs.readFileSync(path.join(ui, 'boot.js'), 'utf8');
const historyKeyFn = bootJs.match(/function historyKey\(\)\{[\s\S]*?\n\}/);
const loadHistoryFn = bootJs.match(/async function loadScanHistory\(\)\{[\s\S]*?\n\}/);
if (!historyKeyFn || !loadHistoryFn) {
  throw new Error('historyKey/loadScanHistory not found in boot.js');
}

const elements = {
  scanlist: { innerHTML: '', addEventListener() {} },
  chkOnlyBat: { checked: false },
  chkOnlySupported: { checked: false },
  clearhist: { style: {} },
  clientblock: { hidden: false },
  smodal: { classList: { contains: () => false } },
};
const tabAir = { textContent: '' };
const tabHist = { textContent: '' };
const apiHistory = [
  { uid: 'AA:01', address: 'AA:01', name: 'P-12100BNNA70-B01607', known: false,
    match: true, supported: true, last_seen: 30, count: 1 },
  { uid: 'AA:02', address: 'AA:02', name: 'AC3002309000291811', known: false,
    match: true, supported: false, last_seen: 20, count: 1 },
  { uid: 'AA:03', address: 'AA:03', name: 'TV', known: false,
    match: false, supported: false, last_seen: 10, count: 1 },
];

const sandbox = {
  console,
  setTimeout,
  clearTimeout,
  Date,
  Math,
  Number,
  String,
  Array,
  Map,
  Set,
  Object,
  JSON,
  encodeURIComponent,
  $: id => elements[id] || null,
  document: {
    querySelector: sel => {
      if (sel.includes('data-t="air"')) return tabAir;
      if (sel.includes('data-t="hist"')) return tabHist;
      return null;
    },
    querySelectorAll: () => [],
  },
  t: (key, vars) => {
    const text = { tabAir: 'Air ({n})', tabHist: 'History ({n})' }[key] || key;
    return text.replace(/\{(\w+)\}/g, (_, name) => String((vars || {})[name]));
  },
  esc: s => String(s == null ? '' : s),
  cfg: { ui: { scan: { onlyBatteries: true, onlySupported: false } } },
  scan: {
    ts: 100,
    items: [
      { address: 'AA:01', name: 'P-12100BNNA70-B01607', display_name: 'P-12100BNNA70-B01607',
        protocol: 'pq', protocol_label: 'PQ', bms: true, supported: true,
        rssi: -50, in_air: true },
      { address: 'AA:02', name: 'AC3002309000291811', display_name: 'AC3002309000291811',
        protocol: 'bluetti', protocol_label: 'BLUETTI', bms: true, supported: false,
        rssi: -60, in_air: true },
      { address: 'AA:03', name: 'TV', display_name: 'TV', rssi: -70, in_air: true },
    ],
    seen: [],
    seen_total: 99,
  },
  scanLive: [],
  devices: [],
  servers: [],
  scanMode: 'air',
  scanPage: {},
  scanSort: {},
  scanRenderedTs: -1,
  scanRenderedSig: '',
  histKey: '',
  histItems: [],
  histTotal: 0,
  histScanTs: -1,
  histBusy: false,
  histSeq: 0,
  clientsTs: 0,
  SCAN_PAGE: 50,
  scanHead: () => '',
  scanPager: () => '',
  sortScanRows: (mode, rows) => rows,
  wireScanTable: () => {},
  protoCell: () => '',
  serverCell: () => '',
  SignalBars: { icon: () => '' },
  lockIcon: () => '',
  verBadge: () => '',
  addedIcon: () => '',
  isBms: x => !!(x && (x.bms || x.ffe0)),
  supportsData: x => !!(x && x.protocol && x.supported !== false),
  isOnline: () => false,
  deviceRawId: d => d.address,
  loadClients: () => {},
  renderClients: () => {},
  fetch: async url => {
    const query = new URL('http://local' + url).searchParams;
    const only = query.get('only') === '1';
    const supported = query.get('supported') === '1';
    const offset = Number(query.get('offset') || 0);
    const limit = Number(query.get('limit') || 50);
    const rows = apiHistory.filter(r =>
      (!only || r.known || r.match) && (!supported || r.supported));
    return {
      ok: true,
      async json() {
        return { ok: true, total: rows.length, items: rows.slice(offset, offset + limit) };
      },
    };
  },
};
vm.createContext(sandbox);
vm.runInContext(scanJs + '\n' + historyKeyFn[0] + '\n' + loadHistoryFn[0], sandbox);

const tick = () => new Promise(resolve => setImmediate(resolve));

(async () => {
  const { renderScan } = sandbox;
  renderScan();
  await tick();
  assert.strictEqual(tabAir.textContent, 'Air (2)', 'Air hides non-batteries by default');
  assert.strictEqual(tabHist.textContent, 'History (2)', 'History count reflects the filter');
  assert.strictEqual(elements.chkOnlyBat.checked, true);
  assert.strictEqual(elements.chkOnlySupported.checked, false);

  // Toggling "show only batteries" updates both tab headings immediately.
  sandbox.cfg.ui.scan.onlyBatteries = false;
  sandbox.histKey = '';
  sandbox.scanRenderedTs = -1;
  renderScan();
  await tick();
  assert.strictEqual(tabAir.textContent, 'Air (3)');
  assert.strictEqual(tabHist.textContent, 'History (3)');

  // Toggling "show only supported batteries" narrows both counts.
  sandbox.cfg.ui.scan.onlySupported = true;
  sandbox.histKey = '';
  sandbox.scanRenderedTs = -1;
  renderScan();
  await tick();
  assert.strictEqual(tabAir.textContent, 'Air (1)');
  assert.strictEqual(tabHist.textContent, 'History (1)');
  assert.strictEqual(elements.chkOnlySupported.checked, true);

  // The Air rows no longer print the "not supported" badge.
  elements.smodal.classList.contains = () => true;
  sandbox.scanRenderedTs = -1;
  renderScan();
  await tick();
  assert.ok(!/Not supported/i.test(elements.scanlist.innerHTML),
    'unsupported rows must not render a visible text badge');
  assert.ok(elements.scanlist.innerHTML.includes('P-12100BNNA70-B01607'));

  console.log('ALL SCAN FILTER CHECKS PASSED');
})().catch(err => {
  console.error(err);
  process.exit(1);
});
