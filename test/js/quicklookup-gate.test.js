'use strict';

const assert = require('assert');
const QuickLookupRequestGate = require('../../spiderfoot/static/js/quicklookup-gate.js');

const gate = new QuickLookupRequestGate();

// A → B → A: stale A1 must not clear or render over current A3.
const a1 = gate.open('A');
assert.strictEqual(gate.begin(a1), true);
const b2 = gate.open('B');
assert.strictEqual(gate.begin(b2), true);
gate.finish(b2);
const a3 = gate.open('A');
assert.strictEqual(gate.begin(a3), true);
gate.finish(a1);
assert.deepStrictEqual(gate.inFlight, a3);
assert.strictEqual(gate.isCurrent(a1), false);
assert.strictEqual(gate.isCurrent(a3), true);

// The same generation still permits only one in-flight request per job.
const a4 = { ...a3 };
assert.strictEqual(gate.begin(a4), false);
gate.finish(a3);
assert.strictEqual(gate.begin(a4), true);
gate.finish(a4);
assert.strictEqual(gate.inFlight, null);

// Rapid form submissions invalidate every older submission token.
const submission1 = gate.invalidate();
const submission2 = gate.invalidate();
assert.strictEqual(gate.isCurrent(submission1), false);
assert.strictEqual(gate.isCurrent(submission2), true);

console.log('A_B_A_REQUEST_GATE_OK');
