// Behavioral checks for BMS protection/failure badge decoding.
// Desktop is the source of truth; Android ui/BmsFlags.kt mirrors these vectors.
// Run: node tests/flags_check.js   (wired into tests/test_ui.py)
const fs = require('fs');
const path = require('path');
const assert = require('assert');

const ui = path.join(__dirname, '..', 'assets', 'ui');
const core = fs.readFileSync(path.join(ui, 'core.js'), 'utf8');
const render = fs.readFileSync(path.join(ui, 'render.js'), 'utf8');

const start = core.indexOf('const BmsFlags =');
const marker = '})();';
const end = core.indexOf(marker, start);
if(start < 0 || end < 0) throw new Error('BmsFlags not found in core.js');
const BmsFlags = new Function(
  core.slice(start, end + marker.length) + '\nreturn BmsFlags;')();

const labels = {
  none: 'none',
  protectOvercharge: 'overcharge',
  protectOverdischarge: 'over-discharge',
  protectChargeOvercurrent: 'charge overcurrent',
  protectDischargeOvercurrent: 'discharge overcurrent',
  protectHighTemp1: 'high temp 1',
  protectHighTemp2: 'high temp 2',
  protectLowTemp1: 'low temp 1',
  protectLowTemp2: 'low temp 2',
  protectShortCircuit: 'short circuit',
  protectUnknown: 'other bits 0x{mask}',
  protectTip: 'PROTECT {names}.',
  faultTip: 'FAULT {failure}.',
  flagsRawTip: 'RAW P:{protect} F:{failure}.',
};
const t = (key, vars) => {
  let text = labels[key] || key;
  if(vars) for(const name of Object.keys(vars)) {
    text = text.split('{' + name + '}').join(vars[name]);
  }
  return text;
};
const esc = s => String(s ?? '').replace(/[&<>"']/g,
  c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));
const body = render.match(/function flagsHtml\([^)]*\)\{[\s\S]*?\n\}/);
if(!body) throw new Error('flagsHtml not found in render.js');
const flagsHtml = new Function(
  'BmsFlags', 't', 'esc', body[0] + '\nreturn flagsHtml;')(BmsFlags, t, esc);

// PQ mask "04000000" is little-endian bytes 04 00 00 00 -> bit 0x04.
const over = BmsFlags.decode('pq', '04000000', '000000');
assert.deepStrictEqual(over, {
  available: true, protect: '04000000', failure: '000000',
  keys: ['protectOvercharge'], unknown: 0,
  hasProtection: true, hasFault: false,
});
assert.strictEqual(BmsFlags.label(over, t), 'overcharge');

const clear = BmsFlags.decode('pq', '00000000', '000000');
assert.strictEqual(clear.hasProtection, false);
assert.strictEqual(clear.hasFault, false);

const multi = BmsFlags.decode('pq', 'A4010000', '000000');
assert.deepStrictEqual(multi.keys, [
  'protectOvercharge', 'protectOverdischarge',
  'protectDischargeOvercurrent', 'protectHighTemp1',
]);
assert.strictEqual(multi.unknown, 0);

const shortCircuit = BmsFlags.decode('pq', '00400000', '000000');
assert.deepStrictEqual(shortCircuit.keys, ['protectShortCircuit']);

const unknown = BmsFlags.decode('pq', '01000000', '000000');
assert.deepStrictEqual(unknown.keys, []);
assert.strictEqual(unknown.unknown, 1);
assert.strictEqual(BmsFlags.label(unknown, t), 'other bits 0x1');

const faultOnly = BmsFlags.decode('pq', '00000000', '000001');
assert.strictEqual(faultOnly.hasProtection, false);
assert.strictEqual(faultOnly.hasFault, true);

const both = BmsFlags.decode('pq', '04000000', '010000');
assert.strictEqual(both.hasProtection, true);
assert.strictEqual(both.hasFault, true);

const other = BmsFlags.decode('jbd', '00000004', '000001');
assert.deepStrictEqual(other.keys, []);
assert.strictEqual(other.unknown, 0);
assert.strictEqual(other.hasProtection, true);
assert.strictEqual(other.hasFault, true);
assert.strictEqual(BmsFlags.label(other, t), 'P:00000004');

assert.strictEqual(BmsFlags.decode('pq', '', '').available, false);
assert.strictEqual(BmsFlags.decode('pq', undefined, undefined).available, false);
assert.strictEqual(BmsFlags.isClearMask('000000'), true);
assert.strictEqual(BmsFlags.isClearMask('00000000'), true);
assert.strictEqual(BmsFlags.isClearMask(''), false);
assert.strictEqual(BmsFlags.isClearMask('000100'), false);

assert.strictEqual(flagsHtml('pq', {protect: '04000000', failure: '000000'}),
  '<span class="badge warn" title="PROTECT overcharge. RAW P:04000000 F:000000.">overcharge</span>');
assert.strictEqual(flagsHtml('pq', {protect: '00000000', failure: '000000'}),
  '<span class="badge ok">none</span>');
assert.strictEqual(flagsHtml('pq', {protect: '00000000', failure: '000001'}),
  '<span class="badge bad" title="FAULT 000001. RAW P:00000000 F:000001.">F:000001</span>');
assert.strictEqual(flagsHtml('pq', {protect: '04000000', failure: '000001'}),
  '<span class="badge warn" title="PROTECT overcharge. RAW P:04000000 F:000001.">overcharge</span> '
  + '<span class="badge bad" title="FAULT 000001. RAW P:04000000 F:000001.">F:000001</span>');
assert.strictEqual(flagsHtml('jbd', {protect: '00000004', failure: '000000'}),
  '<span class="badge warn" title="PROTECT P:00000004. RAW P:00000004 F:000000.">P:00000004</span>');
assert.strictEqual(flagsHtml('pq', {}), '<span class="mut">--</span>');
assert.strictEqual(flagsHtml('pq', {protect: '', failure: ''}), '<span class="mut">--</span>');

console.log('BMS flags: ok');
