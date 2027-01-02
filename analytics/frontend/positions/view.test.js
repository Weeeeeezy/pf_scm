import test from 'node:test';
import assert from 'node:assert/strict';
import { lastIncrease, lateCloseQty, lateEntries, pairLabel, positionView, reconciliation } from './view.js';

const cycles = [
  { id: 1, coin: 'SOL', status: 'MATCHED', sourceEnd: 90, end: 100 },
  { id: 2, coin: 'ETH', status: 'UNASSIGNED', end: null },
  { id: 3, coin: 'SOL', status: 'LATE', sourceEnd: 50, end: null },
  { id: 4, coin: 'SOL', status: 'PARTIAL', sourceEnd: null, end: null, source: 'a', side: 'short', openSize: '5' },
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

test('open and closed use the source exit even if its shared hedge continues', () => {
  const open = positionView(data, 'other', 'open', 2);
  assert.equal(open.active, undefined);
  assert.deepEqual(open.groups.map(group => group.rows.map(c => c.id)), [[4]]);
  const closed = positionView(data, 'other', 'closed', 4);
  assert.equal(closed.active, undefined);
  assert.deepEqual(closed.groups[0].rows, [cycles[2]]);
  assert.deepEqual(positionView(data, 'mirrors', 'closed').groups[0].rows, [cycles[0]]);
  assert.deepEqual(positionView(data, 'mirrors', 'open').groups, []);
});

test('live hedge uses the whole ticker and never confirms a stale or changed source size', () => {
  const market = { coin: 'SOL', status: 'OFFSET', sourceSize: '-2', hedgeSize: '2', delta: '0',
    legs: [{ wallet: 'a', size: '-5' }, { wallet: 'b', size: '3' }] };
  const live = { rows: [market], fresh: true };
  const active = () => positionView(data, 'overview', 'open', 4, live).active;
  assert.equal(active().currentHedge.tone, 'gain');
  assert.equal(active().status, 'PARTIAL');
  assert.equal(cycles[3].currentHedge, undefined);
  live.fresh = false;
  assert.equal(active().currentHedge.tone, 'subtle');
  live.fresh = true;
  market.legs[0].size = '5';
  assert.equal(active().currentHedge.tone, 'subtle');
  market.legs[0].size = '-5';
  Object.assign(market, { status: 'SHORTFALL', delta: '-0.4', hedgeSize: '1.6' });
  assert.equal(active().currentHedge.label, 'Хедж 80%');
});

test('the entry margin belongs to the last increase, not a later hedge or exit', () => {
  const legs = [{ uid: 'entry' }, { uid: 'addition' }, { uid: 'hedge' }];
  assert.equal(lastIncrease({ legs, lastIncrease: 'addition' }), legs[1]);
  assert.equal(lastIncrease({ legs, lastIncrease: null }), undefined);
});

test('manual recovery stays in discrepancies and overview for open and closed positions', () => {
  const recovered = [null, 100].map((end, id) => ({ id, coin: 'SOL', status: 'RECONCILED', sourceEnd: end, end }));
  const data = { cycles: recovered, contracts };
  assert.deepEqual(positionView(data, 'mirrors', 'all').groups[0].rows, []);
  assert.equal(positionView(data, 'other', 'open').groups[0].rows[0].id, recovered[0].id);
  assert.deepEqual(positionView(data, 'other', 'closed').groups[0].rows, [recovered[1]]);
  assert.deepEqual(positionView(data, 'overview', 'all').groups[1].rows.map(row => row.id), [0, 1]);
});

test('two carried portions of a long are counted separately from the other account', () => {
  const carry = qty => ({ manual: true, carry: true, qty, peer: 'raf_mobile' });
  const exit = { status: 'RECONCILED', side: 'long', pairs: [], offsets: [
    carry('0.01'), carry('8.13'), { manual: true, carry: false, peer: 'raf_safari', qty: '8.18' },
    { peer: 'other', qty: '4' },
  ] };
  assert.deepEqual(reconciliation(exit), {
    received: 0, forwarded: 8.14, peers: [['raf_safari', 8.18]], trades: [],
  });
  const entry = { ...exit, status: 'PARTIAL', reconciled: true, offsets: [carry('-0.01'), carry('-8.13')] };
  assert.equal(reconciliation(entry).received, 8.14);
  assert.equal(reconciliation({ ...entry, side: 'short' }).forwarded, 8.14);
});

test('the 0.22 Hyper fill is separate from the 8.18 internal offset and earlier manual closes', () => {
  const trade = { side: 'buy', qty: '0.22', manual: true, late: true, reconciliation: true };
  const cycle = { status: 'RECONCILED', side: 'short', pairs: [trade], lateQty: '0.22',
    offsets: [{ peer: 'raf_mobile', manual: true, qty: '-8.18' }] };
  assert.deepEqual(reconciliation(cycle), {
    received: 0, forwarded: 0, peers: [['raf_mobile', 8.18]], trades: [trade],
  });
  assert.equal(lateCloseQty(cycle), 0);
  assert.equal(pairLabel(trade), 'Выравнивание Hyper · вне окна');
  const manual = { qty: '1.6', late: true, manual: true };
  const lobster = { status: 'LATE', pairs: [manual], lateQty: '1.6' };
  assert.equal(reconciliation(lobster), null);
  assert.equal(lateCloseQty(lobster), '1.6');
  assert.equal(lateCloseQty({ ...cycle, pairs: [manual, trade] }), 1.6);
  assert.equal(pairLabel(manual), 'Связано вручную · вне окна');
  assert.equal(pairLabel({ late: true }), 'Вне окна');
});

test('a late opening hedge does not trigger a late exit notice', () => {
  for (const [coin, qty, lag] of [['NEAR', '37.4', 181482], ['ZEC', '0.09', 106578]]) {
    const pair = { lateEntry: true, late: true, qty, lag };
    const cycle = { status: 'LATE', coin, pairs: [pair], lateQty: qty };
    assert.equal(pairLabel(pair), 'Поздний вход');
    assert.deepEqual(lateEntries(cycle), { qty: +qty, lag });
    assert.equal(lateCloseQty(cycle), 0);
  }
});

test('split entry shares sum once, with the largest lag independent of exits and corrections', () => {
  const pairs = [
    { qty: '5', lag: 500, late: false },
    { qty: '30', lag: 181482, late: true, lateEntry: true },
    { qty: '7.4', lag: 181000, late: true, lateEntry: true },
    { qty: '1.6', lag: 200000, late: true, manual: true },
    { qty: '0.22', lag: 300000, late: true, reconciliation: true },
  ];
  for (const status of ['PARTIAL', 'RECONCILED', 'LATE']) {
    const cycle = { status, pairs, lateQty: '39.22' };
    assert.deepEqual(lateEntries(cycle), { qty: 37.4, lag: 181482 });
    assert.equal(lateCloseQty(cycle), 1.6);
  }
  assert.equal(lateEntries({ pairs: pairs.filter(p => !p.lateEntry) }), null);
});
