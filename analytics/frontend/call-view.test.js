import test from 'node:test';
import assert from 'node:assert/strict';
import { callView, leaderLabel } from './call-view.js';

const first = {
  leader: 'one', followers: ['a', 'b'], margin: '10', callPositions: { net: '1' },
  wallets: [{ name: 'a', fills: 1 }, { name: 'b', fills: 0 }],
  comparison: { wallets: [{ name: 'observer' }], margin: '15' },
};
const second = {
  leader: 'two', followers: ['c'], margin: null, callPositions: { net: null },
  wallets: [{ name: 'c', fills: 1 }], comparison: null,
};
const calls = {
  groups: [first, second], rows: [{ leader: 'two', source: 'c' }, { leader: 'one', source: 'a' }],
  wallets: [{ name: 'a' }, { name: 'c' }],
};

test('all keeps ordered fills and every assigned wallet, excluding outside accounts', () => {
  const totals = { net: '1' };
  const view = callView(calls, totals, '');
  assert.equal(view.summary, calls);
  assert.equal(view.totals, totals);
  assert.equal(view.rows, calls.rows);
  assert.deepEqual(view.wallets.map(w => [w.name, w.leader]), [['a', 'one'], ['b', 'one'], ['c', 'two']]);
});

test('a leader selects its own totals, fills and comparison on every refresh', () => {
  const firstView = callView(calls, {}, 'one');
  assert.equal(firstView.summary.margin, '10');
  assert.equal(firstView.groups[0].comparison.margin, '15');
  const refreshed = structuredClone(calls);
  refreshed.groups.reverse();
  const view = callView(refreshed, { net: '1' }, 'two');
  assert.equal(view.summary.margin, null);
  assert.equal(view.totals.net, null);
  assert.deepEqual(view.groups, [second]);
  assert.deepEqual(view.rows, [calls.rows[0]]);
});

test('a source filter keeps its zero wallet without restoring other assigned accounts', () => {
  const filtered = { rows: [], groups: [
    { ...first, wallets: [first.wallets[1]], comparison: null },
    { ...second, wallets: [] },
  ] };
  assert.deepEqual(callView(filtered, {}, '').wallets, [{ name: 'b', fills: 0, leader: 'one' }]);
  assert.deepEqual(callView(filtered, {}, 'two').wallets, []);
});

test('a transferred follower keeps both ledgers but counts once across callers', () => {
  const archived = { ...second, until: 100, followers: ['a'], wallets: [{ name: 'a', fills: 1 }] };
  const rows = [{ leader: 'one', source: 'a', time: 100 }, { leader: 'two', source: 'a', time: 99 }];
  const report = { groups: [first, archived], rows };
  const totals = { net: '3' };
  const all = callView(report, totals, '');
  assert.deepEqual(all.groups.map(leaderLabel), ['one', 'two (архив)']);
  assert.equal(all.summary, report);
  assert.equal(all.totals, totals);
  assert.equal(all.rows, rows);
  assert.equal(all.accountCount, 2);
  assert.equal(all.activeCount, 1);
  assert.deepEqual(all.wallets.map(w => [w.name, w.leader]), [['a', 'one'], ['b', 'one'], ['a', 'two']]);

  const old = callView(report, totals, 'two');
  assert.equal(old.summary, archived);
  assert.deepEqual(old.rows, [rows[1]]);
  assert.equal(old.accountCount, 1);
  const recent = { groups: [first], rows: [rows[0]] };
  assert.equal(callView(recent, totals, 'two').summary, recent);
});
