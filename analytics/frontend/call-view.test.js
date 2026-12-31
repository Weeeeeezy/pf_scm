import test from 'node:test';
import assert from 'node:assert/strict';
import { callView, leaderLabel } from './call-view.js';

const current = { leader: 'one', margin: '215', opposite: { margin: '15' } };
const archive = { leader: 'two', until: 100, margin: null };
const calls = {
  groups: [current, archive],
  bySignal: [
    { leader: 'one', signal: 'new', coin: 'SOL', margin: '215' },
    { leader: 'two', signal: 'archived', coin: 'SOL', margin: null },
    { leader: 'one', signal: 'first', coin: 'SOL', margin: '0' },
  ],
  rows: [
    { source: 'a', signal: 'new', opposite: true },
    { source: 'b', signal: 'new', opposite: false },
    { source: 'a', signal: 'archived', opposite: true },
  ],
  comparison: { rows: [{ source: 'outside', signal: 'new' }] },
};

test('separate calls on one ticker include both sides, zero rows and no outside fills', () => {
  const view = callView(calls, '');
  assert.equal(view.summary, calls);
  assert.equal(view.signals, calls.bySignal);
  assert.deepEqual(view.entries.get('new'), calls.rows.slice(0, 2));
  assert.deepEqual(view.entries.get('archived'), [calls.rows[2]]);
  assert.deepEqual(view.entries.get('first'), []);
  assert.equal(view.activeCount, 2);
});

test('filtering by leader retains the server totals, including unknown margins', () => {
  const view = callView(calls, 'two');
  assert.deepEqual(calls.groups.map(leaderLabel), ['one', 'two (архив)']);
  assert.equal(view.summary, archive);
  assert.equal(view.summary.margin, null);
  assert.equal(view.activeCount, 1);
  assert.deepEqual(view.signals, [calls.bySignal[1]]);
  assert.equal(view.entries.has('new'), false);
  assert.equal(callView(calls, 'one').summary.opposite.margin, '15');
});

test('refresh cannot restore removed followers or a hidden archived group', () => {
  const fresh = { groups: [current], rows: [calls.rows[1]], bySignal: [calls.bySignal[0]] };
  const view = callView(fresh, 'two');
  assert.equal(view.summary, fresh);
  assert.equal(view.leader, '');
  assert.deepEqual(view.entries.get('new'), fresh.rows);
  assert.equal(view.activeCount, 1);
});

test('a transferred follower contributes to two calls but counts once across callers', () => {
  const view = callView({ ...calls, rows: [calls.rows[0], calls.rows[2]] }, '');
  assert.equal(view.activeCount, 1);
  assert.deepEqual(view.entries.get('new'), [calls.rows[0]]);
  assert.deepEqual(view.entries.get('archived'), [calls.rows[2]]);
});
