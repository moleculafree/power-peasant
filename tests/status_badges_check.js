// Behavioral checks for the discharge-switch badge and group alert rows.
// Run: node tests/status_badges_check.js   (wired into tests/test_ui.py)
const fs = require('fs');
const path = require('path');
const assert = require('assert');

const scan = fs.readFileSync(path.join(__dirname, '..', 'assets', 'ui', 'scan.js'), 'utf8');
const body = name => {
  const match = scan.match(new RegExp('function ' + name + '\\([^)]*\\)\\{[\\s\\S]*?\\n\\}'));
  if(!match) throw new Error(name + ' not found in scan.js');
  return match[0];
};

const labels = {
  bmsIdle: 'idle', bmsCharging: 'charging', bmsDischarging: 'discharging',
  bmsFull: 'full charge', switchOn: 'discharge switch ON',
  switchOff: 'discharge switch OFF', switchOnTip: 'on raw {raw}',
  switchOffTip: 'off raw {raw}', bmsStateTip: 'state {state} raw {raw}',
  groupNotDischarging: 'not taking {name} {cur} {pack} {other}',
  groupProtection: 'protection {name} {flags}',
  groupMemberOffline: 'offline {name}',
  groupSeriesCurrents: 'series currents',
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
const BMS_STATE_LABELS = {
  idle: 'bmsIdle', charging: 'bmsCharging',
  discharging: 'bmsDischarging', full: 'bmsFull',
};
const BmsFlags = { isClearMask: text => text !== '' && /^0+$/.test(text) };
const ValueFormat = {
  current: v => Number(v).toFixed(2),
  voltage: v => Number(v).toFixed(3),
};
const box = { innerHTML: '', hidden: true };
const $ = id => id === 'groupalert' ? box : null;
const bmsStateBadge = new Function(
  't', 'esc', 'BMS_STATE_LABELS', body('bmsStateBadge') + '\nreturn bmsStateBadge;',
)(t, esc, BMS_STATE_LABELS);
const renderGroupAlerts = new Function(
  't', 'esc', '$', 'BmsFlags', 'ValueFormat',
  body('renderGroupAlerts') + '\nreturn renderGroupAlerts;',
)(t, esc, $, BmsFlags, ValueFormat);

assert.strictEqual(bmsStateBadge(null), '');
const idle = bmsStateBadge({
  bms_state: 'idle', full_charge: false, discharge_switch_off: false,
  status_raw: '00000000',
});
assert.ok(idle.includes('badge grp'));
assert.ok(idle.includes('>idle<'));
assert.ok(idle.includes('>discharge switch ON<'));
assert.ok(idle.includes('on raw 00000000'));
assert.ok(!idle.includes('discharge switch OFF'));

const off = bmsStateBadge({
  bms_state: 'idle', full_charge: true, discharge_switch_off: true,
  status_raw: '48000000',
});
assert.ok(off.includes('badge warn'));
assert.ok(off.includes('>discharge switch OFF<'));
assert.ok(off.includes('off raw 48000000'));
assert.ok(off.includes('>full charge<'));
assert.ok(!off.includes('badge bad'));
const unknown = bmsStateBadge({ bms_state: 'idle', status_raw: '80000000' });
assert.ok(!unknown.includes('discharge switch'));
assert.ok(!unknown.includes('badge bad'));

// A switch-off member no longer produces a repeating group banner.
renderGroupAlerts({ alerts: [
  { code: 'member_discharge_switch_off', member: 'a', name: 'A' },
] });
assert.strictEqual(box.hidden, true);
assert.strictEqual(box.innerHTML, '');

renderGroupAlerts({ alerts: [
  { code: 'member_protection', member: 'b', name: 'B',
    protect: '04000000', failure: '000000' },
  { code: 'member_offline', member: 'c', name: 'C' },
  { code: 'member_not_discharging', member: 'd', name: 'D',
    current_a: 0, pack_v: 13.5, other_v: 13.04 },
  { code: 'series_current_mismatch' },
  { code: 'series_current_mismatch' },
] });
assert.strictEqual(box.hidden, false);
assert.ok(box.innerHTML.includes('protection B P:04000000'));
assert.ok(!box.innerHTML.includes('F:000000'));
assert.ok(box.innerHTML.includes('offline C'));
assert.ok(box.innerHTML.includes('not taking D 0.00 13.500 13.040'));
assert.strictEqual((box.innerHTML.match(/series currents/g) || []).length, 1);

renderGroupAlerts({ alerts: [] });
assert.strictEqual(box.hidden, true);
assert.strictEqual(box.innerHTML, '');
renderGroupAlerts(null);
assert.strictEqual(box.hidden, true);

console.log('ALL STATUS BADGE CHECKS PASSED');
