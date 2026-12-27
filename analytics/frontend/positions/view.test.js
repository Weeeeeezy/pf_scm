import test from 'node:test';
import assert from 'node:assert/strict';
import { lastIncrease, positionView } from './view.js';

const cycles = [
  { id: 1, coin: 'SOL', status: 'MATCHED', end: 100 },
  { id: 2, coin: 'ETH', status: 'UNASSIGNED', end: null },
  { id: 3, coin: 'SOL', status: 'LATE', sourceEnd: 50, end: null },
  { id: 4, coin: 'SOL', status: 'PARTIAL', end: 70 },
];
const contracts = [
  { coin: 'ETH', overview: { all: {} }, mirrors: {}, other: { all: {} } },
  { coin: 'SOL', overview: { all: {}, open: {}, closed: {} }, mirrors: { all: {}, closed: {} },
    other: { all: {}, open: {}, closed: {} } },
];
const data = { cycles, contracts };

test('group order and totals come from the report, row order from cycles', () => {
  const { groups, active } = positionView(data, 'overview', 'all', 3);
  assert.deepEqual(groups.map(group => group.coin), ['ETH', 'SOL']);
  assert.equal(groups[1].totals, contracts[1].overview.all);
  assert.deepEqual(groups[1].rows.map(row => row.id), [1, 3, 4]);
  assert.equal(active, cycles[2]);
});

test('open and closed use the end of the pair and exclude unassigned hedge fills', () => {
  const open = positionView(data, 'other', 'open', 2);
  assert.equal(open.active, undefined);
  assert.deepEqual(open.groups.map(group => group.rows), [[cycles[2]]]);
  const closed = positionView(data, 'other', 'closed', 3);
  assert.equal(closed.active, undefined);
  assert.deepEqual(closed.groups[0].rows, [cycles[3]]);
  assert.deepEqual(positionView(data, 'mirrors', 'closed').groups[0].rows, [cycles[0]]);
  assert.deepEqual(positionView(data, 'mirrors', 'open').groups, []);
});

test('the entry margin belongs to the last increase, not a later hedge or exit', () => {
  const legs = [{ uid: 'entry' }, { uid: 'addition' }, { uid: 'hedge' }];
  assert.equal(lastIncrease({ legs, lastIncrease: 'addition' }), legs[1]);
  assert.equal(lastIncrease({ legs, lastIncrease: null }), undefined);
});
