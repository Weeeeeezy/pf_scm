import assert from 'node:assert/strict';
import test from 'node:test';
import { walletView, usedPercent, hedgeStatus, positionFrame } from './balances.js';

const sources = ['source', 'empty'];
const account = (name, balance, marginUsed) => ({
  name, balance, marginUsed, balanceTime: 500, balanceFresh: true, marginTime: 800, marginFresh: true,
  positionsFresh: true,
});
const live = {
  accounts: [
    { ...account('H', '1800', '95'), hedge: true, marginTime: 790 },
    { ...account('source', '250', '200'), balanceTime: 490 },
    account('empty', '0', '0'),
    account('observer', '1000', '100'),
  ],
  rows: [
    { coin: 'PUMP', legs: [
      { wallet: 'source', hedge: false, notionalUsd: '230', marginUsed: '200', leverage: 3 },
      { wallet: 'H', hedge: true, notionalUsd: '150', marginUsed: '15', leverage: 10 },
    ] },
    { coin: 'SOL', legs: [{ wallet: 'H', hedge: true, notionalUsd: '800', marginUsed: '80' }] },
  ],
};

test('only a fresh position frame replaces the last one, including a confirmed close', () => {
  const report = { activeCallMargins: { margin: '250' }, asof: 5, session: { start: 3 } };
  const first = positionFrame({ ...live, fresh: true }, report);
  assert.equal(first.live.rows.length, 2);
  assert.equal(first.activeCallMargins.margin, '250');
  assert.equal(first.session.start, 3);
  assert.equal(positionFrame(null, report), null);
  assert.equal(positionFrame({ fresh: false, rows: [] }, report), null);
  assert.equal(positionFrame({ fresh: true, rows: [] }, null), null);
  const flat = positionFrame({ fresh: true, rows: [] }, { asof: 6, activeCallMargins: null });
  assert.deepEqual(flat.live.rows, []);
  assert.equal(flat.activeCallMargins, null);
});

test('all configured accounts, independent timestamps and only actual hedge legs', () => {
  const view = walletView(live, sources, 'H');
  assert.deepEqual(view.rows.map(r => r.name), ['source', 'empty', 'H']);
  assert.deepEqual(view.total, { balance: 2050, trading: 2050, solana: null, margin: 295, remaining: 1755, notional: 1180 });
  assert.deepEqual(view.pump, { balance: 250, trading: 250, solana: null, margin: 200, remaining: 50, notional: 230 });
  assert.equal(view.balanceTime, 490);
  assert.equal(view.marginTime, 790);
  assert.equal(view.hyper.margin, '95');
  assert.equal(view.notional, 950);
  assert.equal(view.hyper.notional, view.notional);
  assert.equal(view.hyper.remaining, 1705);
  assert.equal(view.rows[1].notional, 0);
  assert.equal(view.rows[1].remaining, 0);
  assert.deepEqual(view.hyper.positions.map(p => [p.margin, p.leverage]), [['15', 10], ['80', null]]);
  assert.equal(usedPercent('250', '200'), 80);
  assert.equal(usedPercent('0', '0'), null);
});

test('only linked USDC balances are added to their own trading accounts, never to margin', () => {
  const data = structuredClone(live);
  Object.assign(data.accounts[1], { solanaAddress: 'nika', solanaBalance: '3200.300173', solanaFresh: true, solanaTime: 740 });
  Object.assign(data.accounts[2], { solanaAddress: 'empty', solanaBalance: '0', solanaFresh: true, solanaTime: 730 });
  Object.assign(data.accounts[3], { solanaAddress: 'external', solanaBalance: '777' });
  const view = walletView(data, [...sources, 'source'], 'H');
  assert.equal(view.rows[0].trading, '250');
  assert.equal(view.rows[0].balance, 3450.300173);
  assert.equal(view.rows[0].remaining, 3250.300173);
  assert.equal(view.rows[1].balance, 0);
  assert.equal(view.hyper.solana, null);
  assert.equal(view.hyper.balance, '1800');
  assert.deepEqual(view.solana, { count: 2, time: 730, missing: [], stale: [] });
  assert.equal(view.pump.balance, 3450.300173);
  assert.equal(view.total.trading, 2050);
  assert.equal(view.total.solana, 3200.300173);
  assert.equal(view.total.balance, 5250.300173);
  assert.equal(view.total.remaining, 4955.300173);
  assert.equal(view.total.margin, 295);
  assert.equal(view.total.notional, 1180);
  assert.equal(usedPercent(view.total.balance, view.total.margin), 29500 / 5250.300173);
  assert.deepEqual(walletView(data, sources, 'H').total, view.total);
  // A transfer between chains changes the split but is not a second deposit.
  data.accounts[1].balance = '3450.300173';
  data.accounts[1].solanaBalance = '0';
  assert.equal(walletView(data, sources, 'H').total.balance, view.total.balance);
});

test('a late Solana poll is visible and a failed first read never reports a zero', () => {
  const data = structuredClone(live);
  Object.assign(data.accounts[1], { solanaAddress: 'owned', solanaBalance: null, solanaFresh: false });
  const loading = walletView(data, sources, 'H');
  assert.equal(loading.total.trading, 2050);
  assert.equal(loading.pump.balance, null);
  assert.equal(loading.total.remaining, null);
  assert.equal(loading.total.margin, 295);
  assert.deepEqual(loading.solana.missing, ['source']);
  data.accounts[1].solanaBalance = '101.5';
  data.accounts[1].solanaTime = 500;
  const stale = walletView(data, sources, 'H');
  assert.equal(stale.total.balance, 2151.5);
  assert.deepEqual(stale.solana.stale, ['source']);
  data.accounts[1].solanaFresh = true;
  Object.assign(data.accounts[0], { solanaAddress: 'owned hedge', solanaBalance: '10', solanaFresh: true, solanaTime: 550 });
  const next = walletView(data, sources, 'H');
  assert.deepEqual(next.solana.stale, []);
  assert.equal(next.pump.solana, 101.5);
  assert.equal(next.hyper.balance, 1810);
  assert.equal(next.hyper.trading, '1800');
  assert.equal(next.total.balance, 2161.5);
});

test('an expired or missing balance does not turn unknown amounts into zero', () => {
  const stale = structuredClone(live);
  stale.accounts[1].balanceFresh = false;
  const view = walletView(stale, sources, 'H');
  assert.deepEqual(view.total, { balance: null, trading: null, solana: null, margin: 295, remaining: null, notional: 1180 });
  assert.equal(view.rows[0].remaining, null);
  assert.equal(view.pump.remaining, null);
  assert.equal(view.balanceTime, null);
  assert.equal(view.rows[1].balance, '0');
  const offline = walletView(null, sources, 'H');
  assert.deepEqual(offline.total, { balance: null, trading: null, solana: null, margin: null, remaining: null, notional: null });
  assert.equal(offline.notional, null);
  assert.equal(usedPercent(null, '100'), null);
});

test('a stale hedge hides its size and margin but a fresh flat hedge shows zero', () => {
  const stale = structuredClone(live);
  stale.accounts[0].marginFresh = false;
  stale.accounts[0].positionsFresh = false;
  const view = walletView(stale, sources, 'H');
  assert.equal(view.hyper.balance, '1800');
  assert.equal(view.hyper.margin, null);
  assert.equal(view.total.margin, null);
  assert.equal(view.notional, null);
  assert.equal(view.total.notional, null);
  assert.equal(view.pump.notional, 230);
  stale.accounts[0] = account('H', '1800', '0');
  stale.rows = [];
  assert.equal(walletView(stale, sources, 'H').notional, 0);
});

test('one shared hedge is checked once per ticker and legs stay on the correct accounts', () => {
  const data = structuredClone(live);
  data.fresh = true;
  data.rows = [
    { coin: 'NEAR', status: 'SHORTFALL', delta: '-0.4', hedgeSize: '4.6', legs: [
      { wallet: 'source', size: '-5', notionalUsd: '12' },
      { wallet: 'H', hedge: true, size: '4.6', notionalUsd: '11.04' },
    ] },
    { coin: 'ZEC', status: 'OFFSET', delta: '0.00', hedgeSize: '-0.3', legs: [
      { wallet: 'source', size: '0.97', notionalUsd: '1000' },
      { wallet: 'second', size: '-0.67', notionalUsd: '690' },
      { wallet: 'H', hedge: true, size: '-0.3', notionalUsd: '310' },
    ] },
  ];
  data.accounts.push({ ...account('second', '700', null), marginFresh: false, positionsFresh: true });
  const { rows, hyper, pump, total } = walletView(data, [...sources, 'second'], 'H');
  assert.deepEqual(rows[0].positions.map(p => [p.coin, p.size, p.usd]), [['NEAR', '-5', '12'], ['ZEC', '0.97', '1000']]);
  assert.deepEqual(rows[1].positions, []);
  assert.equal(rows[2].positions[0].hedge.tone, 'gain');
  assert.equal(rows[2].positions[0].hedge, rows[0].positions[1].hedge);
  assert.equal(hyper.positions[0].hedge, rows[0].positions[0].hedge);
  assert.equal(hyper.positions[0].hedge.delta, '-0.4');
  assert.equal(hyper.positions[0].hedge.tone, 'caution');
  assert.equal(rows[0].notional, 1012);
  assert.equal(rows[2].positions[0].margin, null);
  assert.equal(rows[2].positions[0].leverage, null);
  assert.equal(rows[2].notional, 690);
  assert.deepEqual(pump, { balance: 950, trading: 950, solana: null, margin: null, remaining: null, notional: 1702 });
  assert.equal(total.notional, 2023.04);
  assert.equal(total.remaining, null);
  data.fresh = false;
  data.accounts[0].positionsFresh = false;
  const pending = walletView(data, sources, 'H');
  assert.equal(pending.hyper.positions, null);
  assert.equal(pending.rows[0].positions[1].hedge.tone, 'subtle');
  assert.equal(walletView(null, sources, 'H').rows[0].positions, null);
});

test('opposing positions add by absolute value while Hyper and duplicate names count only once', () => {
  const data = structuredClone(live);
  data.accounts.push(account('short', '50', '125'));
  data.rows[0].legs.push(
    { wallet: 'short', size: '-2', notionalUsd: '-80', marginUsed: '0', leverage: 1 },
    { wallet: 'observer', notionalUsd: '2500' },
  );
  const view = walletView(data, ['H', 'short', 'source', 'short', 'empty'], 'H');
  assert.deepEqual(view.rows.map(r => r.name), ['short', 'source', 'empty', 'H']);
  assert.equal(view.rows[0].notional, 80);
  assert.equal(view.rows[0].positions[0].margin, '0');
  assert.equal(view.rows[0].remaining, -75);
  assert.deepEqual(view.pump, { balance: 300, trading: 300, solana: null, margin: 325, remaining: -25, notional: 310 });
  assert.deepEqual(view.total, { balance: 2100, trading: 2100, solana: null, margin: 420, remaining: 1680, notional: 1260 });
});

test('missing position values never become zero or leak in from a different snapshot', () => {
  const data = structuredClone(live);
  const initial = walletView(data, sources, 'H');
  data.rows[0].legs[0].notionalUsd = null;
  data.rows[0].legs[0].marginUsed = 'not a number';
  data.rows[0].legs[0].leverage = '';
  data.accounts[1].balance = Infinity;
  const next = walletView(data, sources, 'H');
  assert.equal(initial.pump.notional, 230);
  assert.equal(next.pump.notional, null);
  assert.equal(next.total.notional, null);
  assert.equal(next.hyper.notional, 950);
  assert.equal(next.rows[0].positions[0].margin, null);
  assert.equal(next.rows[0].positions[0].leverage, null);
  assert.equal(next.rows[0].balance, null);
  assert.equal(next.total.balance, null);
  assert.equal(next.total.remaining, null);
  assert.equal(usedPercent('bad', '12'), null);
  assert.equal(usedPercent(100, NaN), null);
});

test('one out-of-date leg invalidates that wallet’s position list, keeping the separate USDC snapshot', () => {
  const data = structuredClone(live);
  data.rows[0].legs[1].time = 790;
  data.rows[1].legs[0].time = 700;
  const view = walletView(data, sources, 'H');
  assert.equal(view.hyper.positions, null);
  assert.equal(view.notional, null);
  assert.equal(view.total.notional, null);
  assert.equal(view.pump.notional, 230);
  assert.equal(view.hyper.balance, '1800');
  assert.equal(view.hyper.remaining, 1705);
});

test('full offset needs no Hyper leg, stale and imbalanced markets never show a confirmed hedge', () => {
  assert.equal(hedgeStatus({ status: 'OFFSET', delta: '0', hedgeSize: '0' }, true).label, 'Взаимозачёт');
  assert.equal(hedgeStatus({ status: 'BALANCED', delta: '0' }, true).tone, 'gain');
  for (const status of ['EXTRA', 'SAME_SIDE', 'MISSING', 'EXCESS', 'SHORTFALL']) {
    assert.equal(hedgeStatus({ status, delta: '0.01' }, true).tone, 'caution');
  }
  assert.equal(hedgeStatus({ status: 'STALE', delta: null }, true).tone, 'subtle');
  assert.equal(hedgeStatus({ status: 'BALANCED', delta: '0' }, false).tone, 'subtle');
});
