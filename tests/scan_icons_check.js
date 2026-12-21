// Behavioral checks for the RSSI meter and encrypted-link lock icons.
// Run: node tests/scan_icons_check.js   (wired into tests/test_ui.py)
const fs = require('fs');
const path = require('path');
const assert = require('assert');

const core = fs.readFileSync(path.join(__dirname, '..', 'assets', 'ui', 'core.js'), 'utf8');
const signalMatch = core.match(/const SignalBars = \(\(\) => \{[\s\S]*?\n\}\)\(\);/);
const lockMatch = core.match(/function lockIcon\(encrypted\)\{[\s\S]*?\n\}/);
const addedMatch = core.match(/function addedIcon\(known, ignored\)\{[\s\S]*?\n\}/);
if(!signalMatch || !lockMatch || !addedMatch) throw new Error('icon helpers not found in core.js');

const labels = {
  encryptedHint: 'encrypted connection',
  rssiLast: 'last reading: a connected battery does not advertise',
  signalStrength: 'signal strength: {dbm} dBm',
  stAdded: 'added',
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
const { SignalBars, lockIcon, addedIcon } = new Function(
  't', 'esc',
  signalMatch[0] + '\n' + lockMatch[0] + '\n' + addedMatch[0] +
    '\nreturn { SignalBars, lockIcon, addedIcon };',
)(t, esc);

assert.deepStrictEqual(SignalBars.THRESHOLDS, [-60, -72, -84]);
assert.strictEqual(SignalBars.level(null), 0);
assert.strictEqual(SignalBars.level(-50), 4);
assert.strictEqual(SignalBars.level(-60), 4);
assert.strictEqual(SignalBars.level(-61), 3);
assert.strictEqual(SignalBars.level(-72), 3);
assert.strictEqual(SignalBars.level(-73), 2);
assert.strictEqual(SignalBars.level(-84), 2);
assert.strictEqual(SignalBars.level(-85), 1);
assert.strictEqual(SignalBars.level(-100), 1);

const strong = SignalBars.icon(-50, false);
assert.ok(strong.includes('class="sigbars l4"'));
assert.strictEqual((strong.match(/class="on"/g) || []).length, 4);
assert.ok(strong.includes('title="signal strength: -50 dBm"'));
const weak = SignalBars.icon(-95, false);
assert.strictEqual((weak.match(/class="on"/g) || []).length, 1);
const stale = SignalBars.icon(-61, true);
assert.ok(stale.includes('sigbars l3 stale'));
assert.ok(stale.includes('title="last reading: a connected battery does not advertise"'));
assert.strictEqual(SignalBars.icon(null, false), '—');
assert.ok(!SignalBars.icon(-50, false).includes('>-50 dBm<'), 'dBm is not visible text');

assert.strictEqual(lockIcon(false), '');
assert.strictEqual(lockIcon(null), '');
const lock = lockIcon(true);
assert.ok(lock.includes('class="lockicon"'));
assert.ok(lock.includes('<svg'));
assert.ok(lock.includes('aria-label="encrypted connection"'));
assert.ok(!lock.includes('>encrypted'), 'the lock is an icon, not visible text');

assert.strictEqual(addedIcon(false, false), '');
assert.strictEqual(addedIcon(true, true), '');
const added = addedIcon(true, false);
assert.ok(added.includes('class="addedicon"'));
assert.ok(added.includes('<svg'));
assert.ok(added.includes('aria-label="added"'));
assert.ok(!added.includes('>added<'), 'added is not visible text');

console.log('ALL SCAN ICON CHECKS PASSED');
