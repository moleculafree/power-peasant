// Behavioral checks for the dashboard chip/status-dot helpers in boot.js.
//
// Run: node tests/chip_check.js   (wired into tests/test_ui.py)
const fs = require('fs');
const path = require('path');

const source = fs.readFileSync(
  path.join(__dirname, '..', 'assets', 'ui', 'boot.js'), 'utf8');

function body(name){
  const match = source.match(
    new RegExp('function ' + name + '\\([^)]*\\)\\{[\\s\\S]*?\\n\\}'));
  if(!match) throw new Error(name + ' not found in boot.js');
  return match[0];
}

const hasData = x => !!(x && x.data
  && (x.data.pack_mv !== undefined || x.data.soc !== undefined));
const helpers = new Function(
  'hasData', body('isBalancingData') + '\n' + body('isBalancingSource') + '\n'
  + body('dotMotionClass') + '\n' + body('dotSpinStyle') + '\n'
  + body('socStateClass') + '\n'
  + '\nreturn {socStateClass, dotMotionClass, dotSpinStyle};')(hasData);

const assert = require('assert');
const live = current => ({data: {pack_mv: 13000, current_a: current}});
assert.strictEqual(helpers.socStateClass(live(1)), 'soc-charge');
assert.strictEqual(helpers.socStateClass(live(-1)), 'soc-discharge');
assert.strictEqual(helpers.socStateClass(live(0)), 'soc-idle');
assert.strictEqual(helpers.socStateClass({data: {}}), 'soc-idle');
assert.strictEqual(helpers.dotMotionClass(live(1), true), ' orbit-charge');
assert.strictEqual(helpers.dotMotionClass(live(-1), true), ' orbit-discharge');
assert.strictEqual(helpers.dotMotionClass(live(0), true), ' orbit-idle');
assert.strictEqual(helpers.dotMotionClass({data: {}}, true), ' orbit-idle');
assert.strictEqual(helpers.dotMotionClass(live(1), false), '');
assert.strictEqual(
  helpers.dotMotionClass({data: {pack_mv: 13000, current_a: 1, balancing: true}}, true),
  ' orbit-balance');
assert.strictEqual(
  helpers.dotMotionClass({data: {pack_mv: 13000, current_a: -1, balance_cells: [2]}}, true),
  ' orbit-balance');
assert.strictEqual(
  helpers.dotMotionClass({balancing: true}, true), ' orbit-balance');
assert.strictEqual(
  helpers.dotMotionClass({data: {pack_mv: 13000, current_a: 1, balancing: true}}, false), '');
assert.strictEqual(
  helpers.dotSpinStyle(' orbit-balance', 1500),
  ' style="--pp-spin-delay:-1.5s"');
assert.strictEqual(
  helpers.dotSpinStyle(' orbit-balance', 3900),
  ' style="--pp-spin-delay:-1.5s"');
assert.strictEqual(
  helpers.dotSpinStyle(' orbit-charge', 550),
  ' style="--pp-spin-delay:-0.55s"');
assert.strictEqual(helpers.dotSpinStyle(' orbit-idle', 550), '');
assert.strictEqual(helpers.dotSpinStyle('', 550), '');

// Group member rows carry current_a/balancing directly (no data wrapper).
const member = current => ({pack_v: 13.2, current_a: current});
assert.strictEqual(helpers.socStateClass(member(1)), 'soc-charge');
assert.strictEqual(helpers.socStateClass(member(-1)), 'soc-discharge');
assert.strictEqual(helpers.socStateClass(member(0)), 'soc-idle');
assert.strictEqual(helpers.socStateClass({}), 'soc-idle');
assert.strictEqual(helpers.dotMotionClass(member(1), true), ' orbit-charge');
assert.strictEqual(helpers.dotMotionClass(member(-1), true), ' orbit-discharge');
assert.strictEqual(
  helpers.dotMotionClass({...member(1), balancing: true}, true), ' orbit-balance');
assert.strictEqual(helpers.dotMotionClass(member(1), false), '');

console.log('chip helpers: ok');
