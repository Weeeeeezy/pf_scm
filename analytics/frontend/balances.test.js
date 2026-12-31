import assert from 'node:assert/strict';
import test from 'node:test';
import { walletView, usedPercent } from './balances.js';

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
