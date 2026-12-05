// Behavioral harness for the dashboard display precision (core.js).
// Desktop is the source of truth; Android ValueFormat.kt mirrors these values.
// Run: node tests/value_format_check.js   (wired into tests/test_ui.py)
const fs = require('fs');
const path = require('path');

const source = fs.readFileSync(
  path.join(__dirname, '..', 'assets', 'ui', 'core.js'), 'utf8');
const start = source.indexOf('const fmt =');
const marker = source.indexOf('const ValueFormat =');
const end = source.indexOf('\n};', marker);
if (start < 0 || marker < 0 || end < 0) throw new Error('ValueFormat not found');
const ValueFormat = new Function(
  source.slice(start, end + 3) + '\nreturn ValueFormat;')();

let fails = 0;
const eq = (label, got, want) => {
  if (got !== want) {
    fails++;
    console.log(`FAIL ${label}: ${JSON.stringify(got)} != ${JSON.stringify(want)}`);
  }
};

eq('voltage', ValueFormat.voltage(12.3456), '12.346');
eq('current', ValueFormat.current(99.65), '99.65');
eq('current negative', ValueFormat.current(-1.868), '-1.87');
eq('ampHours', ValueFormat.ampHours(99.65), '99.65');
eq('power', ValueFormat.power(1.25), '1.3');
eq('soc', ValueFormat.soc(99.65), '100');
eq('millivolts', ValueFormat.millivolts(3321.6), '3322');
eq('integer', ValueFormat.integer(99.65), '100');
eq('fixed one decimal', ValueFormat.fixed(99.65, 1), '99.7');
eq('null', ValueFormat.current(null), '--');
eq('undefined', ValueFormat.current(undefined), '--');
eq('NaN', ValueFormat.current(NaN), '--');

if (fails) {
  console.log(`${fails} VALUE FORMAT CHECK(S) FAILED`);
  process.exit(1);
}
console.log('ALL VALUE FORMAT CHECKS PASSED');
