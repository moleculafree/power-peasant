// Behavioral checks for the dashboard tooltip helpers.
//
// Run: node tests/tooltip_check.js   (wired into tests/test_ui.py)
const fs = require('fs');
const path = require('path');
const assert = require('assert');

function load(name){
  return fs.readFileSync(
    path.join(__dirname, '..', 'assets', 'ui', name), 'utf8');
}

function body(source, name){
  const match = source.match(
    new RegExp('function ' + name + '\\([^)]*\\)\\{[\\s\\S]*?\\n\\}'));
  if(!match) throw new Error(name + ' not found');
  return match[0];
}

const core = load('core.js');
const servers = load('servers.js');
const app = load('app.js');
const labels = {
  btOff: 'Bluetooth is off', btNoAdapter: 'No adapter',
  btDenied: 'Denied', btUnavailable: 'Unavailable', btError: 'BT error: {msg}',
  srvVersion: 'Version', originalName: 'Original name',
  monitorPaused: 'monitoring stopped', bleRtt: 'RTT {rtt} ms / {n}',
  srvAuthNeeded: 'token required', srvUnreachableShort: 'server unreachable',
  srvIncompatible: 'incompatible server',
};
const t = (key, vars) => {
  let text = labels[key] || key;
  if(vars) for(const k of Object.keys(vars)) text = text.split('{' + k + '}')
    .join(vars[k]);
  return text;
};
const fmt = (v, d = 2) => Number(v).toFixed(d);
const helpers = new Function(
  't', 'fmt',
  [body(core, 'cleanTooltipText'), body(core, 'hardwareLabel'),
   body(core, 'tooltip'), body(servers, 'deviceErrorText'),
   body(app, 'deviceMeta')].join('\n')
  + '\nreturn {cleanTooltipText, hardwareLabel, tooltip, deviceErrorText, deviceMeta};'
)(t, fmt);

assert.strictEqual(helpers.cleanTooltipText('  a\n\n  b  '), 'a\nb');
assert.strictEqual(helpers.hardwareLabel('T12100-V1.5T12100-V2.0'),
  'T12100-V1.5 · T12100-V2.0');
assert.strictEqual(helpers.tooltip('a', 'a', '', 'b'), 'a\nb');

const meta = helpers.deviceMeta({
  error: 'bt_off',
  error_detail: "BleakBluetoothNotAvailableError: ('radio off', "
    + '<BleakBluetoothNotAvailableReason.POWERED_OFF: 3>)',
  bms_version: '2.0.0',
  bms_hardware: 'T12100-V1.5T12100-V2.0',
  original_name: '12100BNNA70-B02556', name: 'B02556',
});
assert.ok(meta.includes('Bluetooth is off'), meta);
assert.ok(!meta.includes('BleakBluetoothNotAvailableError'), meta);
assert.ok(!meta.includes('POWERED_OFF'), meta);
assert.ok(meta.includes('Version 2.0.0'), meta);
assert.ok(meta.includes('T12100-V1.5 · T12100-V2.0'), meta);

console.log('tooltip helpers: ok');
