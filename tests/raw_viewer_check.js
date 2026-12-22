// Behavioral checks for the raw-frame viewer render helpers.
// Run: node tests/raw_viewer_check.js   (wired into tests/test_ui.py)
const fs = require('fs');
const path = require('path');
const assert = require('assert');

const source = fs.readFileSync(
  path.join(__dirname, '..', 'assets', 'ui', 'rawviewer.js'), 'utf8');

function body(name){
  const match = source.match(
    new RegExp('((?:async )?function ' + name + '\\([^)]*\\)\\{[\\s\\S]*?\\n\\})'));
  if(!match) throw new Error(name + ' not found');
  return match[1];
}

const names = ['rawHexBytes', 'rawBytesSpaced', 'rawLeHex', 'rawPhaseName',
  'rawPhaseLabel', 'rawStateName', 'rawStateLabel', 'rawFieldValue',
  'rawStatusSummary', 'rawStatusFlags', 'rawMeta', 'rawStatusCard',
  'rawByteStrip', 'rawFieldsTable', 'rawFullHex', 'rawDetailHtml',
  'rawPeriodRange', 'rawBusyStart', 'rawBusyEnd', 'rawWithBusy'];
const labels = {
  rawDischargeOff: 'discharge path reported OFF',
  rawPhaseFullName: 'full charge', rawPhaseCodeName: 'code {n}',
  rawPhaseFull: '{n} = full charge', rawStateIdle: 'idle',
  rawStateCharging: 'charging', rawStateDischarging: 'discharging',
  rawStateFull: 'full', rawStateUnknown: 'state {n}',
  rawChargePhaseSummary: 'charge phase {n} ({label})',
  rawStatusTitle: 'Status block [{from}..{to}]',
  rawStatusFlags: 'protection {protect} failure {failure} state {state}',
  rawMetaSource: 'Battery: {source}', rawMetaTime: 'Time: {time}',
  rawMetaFrame: 'Frame: {n} bytes', rawMetaProtocol: 'Protocol ID: "{id}"',
  rawBytesTitle: 'Bytes [{from}..{to}]',
  rawHighlighted: 'Highlighted bytes [{from}..{to}] = {raw}',
  rawDecodedFields: 'Decoded fields', rawColOffset: 'Offset',
  rawColRaw: 'Raw bytes', rawColField: 'Field',
  rawColValue: 'Decoded value', rawFullFrame: 'Full {n}-byte frame (hex)',
  rawUnsupported: 'No field layout', rawInvalidFrame: 'Invalid frame',
  rawPasteSource: 'pasted hex', rawField_status_block: 'Status block',
  rawField_pack_voltage: 'Pack voltage', rawField_current: 'Current',
  rawField_charge_phase: 'Charge phase', rawField_bms_state: 'BMS state',
  rawField_protection: 'Protection', rawField_failure: 'Failure',
  rawField_soc: 'SOC', rawByteTip: 'Byte [{offset}] = {hex}',
  rawStatusTip: 'Raw status-block bytes',
};
const t = (key, vars) => {
  let text = labels[key] || key;
  if(vars) for(const k of Object.keys(vars))
    text = text.split('{' + k + '}').join(vars[k]);
  return text;
};
const esc = s => String(s == null ? '' : s)
  .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
  .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
const ValueFormat = {
  voltage: v => Number(v).toFixed(3),
  current: v => Number(v).toFixed(2),
  ampHours: v => Number(v).toFixed(2),
  soc: v => Number(v).toFixed(0),
};
const fromLocalInput = value => {
  const ms = Date.parse(value || '');
  return Number.isFinite(ms) ? ms / 1000 : null;
};
const busyEls = {
  rawbusy: {hidden: true},
  rawbusytext: {textContent: ''},
  rawframes: {attrs: {}, setAttribute(k, v){ this.attrs[k] = v; }},
  rawdetail: {attrs: {}, setAttribute(k, v){ this.attrs[k] = v; }},
};
const $stub = id => busyEls[id] || null;
const stateKeys = source.match(/const RAW_STATE_KEYS = \{[\s\S]*?\};/);
if(!stateKeys) throw new Error('RAW_STATE_KEYS not found');
const periodSec = source.match(/const RAW_PERIOD_SEC = \{[\s\S]*?\};/);
if(!periodSec) throw new Error('RAW_PERIOD_SEC not found');
const helpers = new Function('t', 'esc', 'ValueFormat', 'fromLocalInput', '$',
  periodSec[0] + '\n' + stateKeys[0] + '\nlet rawBusyCount = 0;\n'
  + names.map(body).join('\n')
  + '\nreturn {' + names.join(',') + '};'
)(t, esc, ValueFormat, fromLocalInput, $stub);

assert.strictEqual(helpers.rawBytesSpaced('48000000'), '48 00 00 00');
assert.strictEqual(helpers.rawLeHex('48000000'), '00000048');
assert.strictEqual(helpers.rawPhaseName(4), 'full charge');
assert.strictEqual(helpers.rawStateLabel(0), '0 = idle');
assert.deepStrictEqual(helpers.rawPeriodRange('all', 1000, '', ''),
  {from: null, to: null});
assert.deepStrictEqual(helpers.rawPeriodRange('hour', 1000, '', ''),
  {from: -2600, to: null});
assert.deepStrictEqual(helpers.rawPeriodRange('week', 1000, '', ''),
  {from: 1000 - 604800, to: null});
assert.deepStrictEqual(helpers.rawPeriodRange(
  'custom', 1000, '1970-01-01T00:01:00Z', '1970-01-01T00:02:00Z'),
  {from: 60, to: 120});
assert.strictEqual(helpers.rawPeriodRange('custom', 1000, '', ''), null);
assert.strictEqual(helpers.rawPeriodRange(
  'custom', 1000, '1970-01-01T00:02:00Z', '1970-01-01T00:01:00Z'), null);

const fields = [
  {key: 'pack_voltage', offset: 12, length: 4, raw: 'E0370000',
   value: 14.304, kind: 'voltage'},
  {key: 'current', offset: 48, length: 4, raw: '00000000',
   value: 0, kind: 'current'},
  {key: 'status_block', offset: 68, length: 4, raw: '48000000',
   value: '48000000', kind: 'status',
   flags: {discharge_switch_off: true}},
  {key: 'charge_phase', offset: 72, length: 2, raw: '0400',
   value: 4, kind: 'code'},
  {key: 'protection', offset: 76, length: 4, raw: '00000000',
   value: '00000000', kind: 'hex'},
  {key: 'failure', offset: 80, length: 3, raw: '000000',
   value: '000000', kind: 'hex'},
  {key: 'bms_state', offset: 88, length: 2, raw: '0000',
   value: 0, kind: 'state'},
  {key: 'soc', offset: 90, length: 1, raw: '64', value: 100,
   kind: 'percent'},
];
const detail = {
  ok: true, protocol: 'pq', protocol_label: 'PQ', length: 105,
  hex: '00'.repeat(105), ts: 1766153345.006, base: 'B02556',
  source: null, valid: true, unsupported: false, fields,
  focus: {key: 'status_block', offset: 68, length: 4, raw: '48000000'},
};
const map = {};
fields.forEach(f => { map[f.key] = f; });
assert.strictEqual(helpers.rawFieldValue(map.pack_voltage), '14.304 V');
assert.strictEqual(helpers.rawFieldValue(map.current), '0.00 A');
assert.strictEqual(helpers.rawFieldValue(map.soc), '100 %');
assert.strictEqual(helpers.rawFieldValue(map.charge_phase), '4 = full charge');
assert.strictEqual(helpers.rawFieldValue(map.bms_state), '0 = idle');
assert.strictEqual(helpers.rawFieldValue(map.status_block),
  '0x00000048 (discharge path reported OFF)');
assert.strictEqual(helpers.rawStatusSummary(map),
  '0.00 A | 100 % SOC | idle | charge phase 4 (full charge)');
assert.strictEqual(helpers.rawStatusFlags(map),
  'protection 00000000 failure 000000 state 00 00');
const html = helpers.rawDetailHtml(detail);
assert.ok(html.includes('Status block [68..71]'), html);
assert.ok(html.includes('48 00 00 00'), html);
assert.ok(html.includes('Highlighted bytes [68..71] = 48 00 00 00'), html);
assert.ok(html.includes('Bytes [64..75]'), html);
assert.ok(html.includes('[64]') && html.includes('[75]'), html);
assert.ok(html.includes('Status block'), html);
assert.ok(html.includes('0x00000048'), html);
assert.ok(html.includes('Full 105-byte frame (hex)'), html);
assert.ok(html.includes('Battery: B02556'), html);
assert.ok(html.includes('title="Raw status-block bytes"'), html);
assert.ok(html.includes('title="Byte [68] = 00"'), html);
const unsupported = helpers.rawDetailHtml({
  ok: true, protocol: 'jbd', length: 2, hex: 'AABB', ts: null,
  valid: null, unsupported: true, fields: [], focus: null,
});
assert.ok(unsupported.includes('No field layout'), unsupported);
assert.ok(unsupported.includes('pasted hex'), unsupported);
const invalid = helpers.rawDetailHtml({
  ok: true, protocol: 'pq', length: 2, hex: '0000', ts: null,
  valid: false, unsupported: false, fields: [], focus: null,
});
assert.ok(invalid.includes('Invalid frame'), invalid);
assert.ok(!html.includes('<script'), html);

(async () => {
  await helpers.rawWithBusy('outer', async () => {
    assert.strictEqual(busyEls.rawbusy.hidden, false);
    assert.strictEqual(busyEls.rawframes.attrs['aria-busy'], 'true');
    await helpers.rawWithBusy('inner', async () => {
      assert.strictEqual(busyEls.rawbusy.hidden, false);
    });
    assert.strictEqual(busyEls.rawbusy.hidden, false);
  });
  assert.strictEqual(busyEls.rawbusy.hidden, true);
  assert.strictEqual(busyEls.rawframes.attrs['aria-busy'], 'false');
  console.log('RAW VIEWER CHECKS PASSED');
})().catch(err => { console.error(err); process.exit(1); });
