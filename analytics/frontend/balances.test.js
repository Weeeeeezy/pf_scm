import assert from 'node:assert/strict';
import test from 'node:test';
import { walletView, usedPercent, hedgeStatus } from './balances.js';

const sources = ['source', 'empty'];
const account = (name, balance, marginUsed) => ({
  name, balance, marginUsed, balanceTime: 500, balanceFresh: true, marginTime: 800, marginFresh: true,
});
const live = {
  accounts: [
    { ...account('H', '1800', '95'), hedge: true, marginTime: 790 },
    { ...account('source', '250', '200'), balanceTime: 490 },
    account('empty', '0', '0'),
    account('observer', '1000', '100'),
  ],
  rows: [
    { coin: 'PUMP', legs: [{ hedge: false, notionalUsd: '230' }, { hedge: true, notionalUsd: '150' }] },
    { coin: 'SOL', legs: [{ hedge: true, notionalUsd: '800' }] },
  ],
};

test('all configured accounts, independent timestamps and only actual hedge legs', () => {
  const view = walletView(live, sources, 'H');
  assert.deepEqual(view.rows.map(r => r.name), ['source', 'empty', 'H']);
  assert.deepEqual(view.total, { balance: 2050, margin: 295 });
  assert.equal(view.balanceTime, 490);
  assert.equal(view.marginTime, 790);
  assert.equal(view.hyper.margin, '95');
  assert.equal(view.notional, 950);
  assert.equal(usedPercent('250', '200'), 80);
  assert.equal(usedPercent('0', '0'), null);
});

test('an expired or missing balance does not turn unknown amounts into zero', () => {
  const stale = structuredClone(live);
  stale.accounts[1].balanceFresh = false;
  const view = walletView(stale, sources, 'H');
  assert.deepEqual(view.total, { balance: null, margin: 295 });
  assert.equal(view.balanceTime, null);
  assert.equal(view.rows[1].balance, '0');
  const offline = walletView(null, sources, 'H');
  assert.deepEqual(offline.total, { balance: null, margin: null });
  assert.equal(offline.notional, null);
  assert.equal(usedPercent(null, '100'), null);
});

test('a stale hedge hides its size and margin but a fresh flat hedge shows zero', () => {
  const stale = structuredClone(live);
  stale.accounts[0].marginFresh = false;
  const view = walletView(stale, sources, 'H');
  assert.equal(view.hyper.balance, '1800');
  assert.equal(view.hyper.margin, null);
  assert.equal(view.total.margin, null);
  assert.equal(view.notional, null);
  stale.accounts[0] = account('H', '1800', '0');
  stale.rows = [];
  assert.equal(walletView(stale, sources, 'H').notional, 0);
});

test('one shared hedge is checked once per ticker and legs stay on the correct accounts', () => {
  const data = structuredClone(live);
  data.fresh = true;
  for (const a of data.accounts) a.positionsFresh = true;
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
  const { rows, hyper } = walletView(data, [...sources, 'second'], 'H');
  assert.deepEqual(rows[0].positions.map(p => [p.coin, p.size, p.usd]), [['NEAR', '-5', '12'], ['ZEC', '0.97', '1000']]);
  assert.deepEqual(rows[1].positions, []);
  assert.equal(rows[2].positions[0].hedge.tone, 'gain');
  assert.equal(rows[2].positions[0].hedge, rows[0].positions[1].hedge);
  assert.equal(hyper.positions[0].hedge, rows[0].positions[0].hedge);
  assert.equal(hyper.positions[0].hedge.delta, '-0.4');
  assert.equal(hyper.positions[0].hedge.tone, 'caution');
  data.fresh = false;
  data.accounts[0].positionsFresh = false;
  const pending = walletView(data, sources, 'H');
  assert.equal(pending.hyper.positions, null);
  assert.equal(pending.rows[0].positions[1].hedge.tone, 'subtle');
  assert.equal(walletView(null, sources, 'H').rows[0].positions, null);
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
