import test from 'node:test';
import assert from 'node:assert/strict';
import { accountFrame, displayedQuery, retainAccounts, retainRisk, retainSolana, validPayload } from './snapshots.js';

const report = {
  network: 'mainnet', asof: 42, sources: ['pump'], hedge: 'hyper',
  addresses: { hyper: '0xABC', pump: '0xDEF', observer: '0x123' },
};

function snapshot() {
  return {
    fresh: true, asof: 22, totalMargin: '55',
    accounts: ['hyper', 'pump'].map((name, i) => ({
      name, positionsFresh: true, balanceFresh: true, marginFresh: true,
      marginTime: 22, balanceTime: 12 + i, balance: '250', marginUsed: i ? '30' : '25',
    })),
    rows: [{ coin: 'SOL', status: 'BALANCED', delta: '0', legs: [
      { wallet: 'pump', size: '2', notionalUsd: '120' },
      { wallet: 'hyper', hedge: true, size: '-2', notionalUsd: '120' },
    ] }],
  };
}

test('a null report during restart or another network, wallet set or order cannot replace the report', () => {
  const scope = 'mainnet:0xabc,0xdef';
  assert.equal(validPayload(report, false, scope), true);
  assert.equal(validPayload(null, false, scope), false);
  assert.equal(validPayload(report, false, 'testnet:0xabc,0xdef'), false);
  assert.equal(validPayload(report, false, 'mainnet:0xabc,0xfff'), false);
  assert.equal(validPayload(report, false, 'mainnet:0xdef,0xabc'), false);
  assert.equal(validPayload(null, true, scope), false);
  assert.equal(validPayload({ rows: [], count: 0, amounts: {} }, true, scope), true);
});

test('history retains its own event type, page, wallet and dates while new filters load', () => {
  const since = Date.parse('2026-12-27');
  const until = Date.parse('2026-12-28');
  const url = '/api/history?kind=funding&wallet=source+A&page=3&coin=SOL&since=' + since + '&until=' + until;
  assert.deepEqual(displayedQuery(url), {
    source: null, kind: 'funding', page: 3,
    label: 'Фандинг · source A · SOL · с 2026-12-27 по 2026-12-27 · стр. 3',
  });
  assert.equal(displayedQuery('/api/report?source=pump').source, 'pump');
  assert.equal(displayedQuery('/api/report').label, 'Все источники · Все контракты · Всё время');
});

test('a disconnected, skewed or incomplete wallet snapshot never replaces the last complete table', () => {
  const prior = accountFrame(snapshot(), report);
  assert.equal(prior.complete, true);
  assert.equal(prior.time, 12);
  assert.equal(prior.wallets.total.balance, 500);
  assert.equal(retainAccounts(prior, accountFrame(null, report)), prior);
  assert.equal(retainAccounts(prior, accountFrame({ ...snapshot(), fresh: false }, report)), prior);
  for (const key of ['balanceFresh', 'marginFresh', 'positionsFresh']) {
    const live = snapshot();
    live.accounts[0].balance = '700';
    live.accounts[1][key] = false;
    const partial = accountFrame(live, report);
    assert.equal(retainAccounts(prior, partial), prior);
    assert.equal(retainAccounts(null, partial), partial);
    assert.equal(retainAccounts(partial, accountFrame(null, report)), partial);
  }
});

test('a missing position value keeps the previous account rows and the matching totals together', () => {
  const previous = accountFrame(snapshot(), report);
  const live = snapshot();
  live.accounts[1].balance = '700';
  delete live.rows[0].legs[0].notionalUsd;
  const partial = accountFrame(live, report);
  assert.equal(partial.complete, false);
  assert.equal(partial.wallets.pump.notional, null);
  assert.equal(retainAccounts(previous, partial), previous);
  live.rows[0].legs[0].notionalUsd = '180';
  const next = retainAccounts(previous, accountFrame(live, report));
  assert.equal(next.wallets.pump.balance, 700);
  assert.equal(next.wallets.pump.notional, 180);
  assert.equal(next.wallets.total.notional, 300);
});

test('Solana survives a process restart for the same owner without freezing trading updates', () => {
  const prev = { scope: 'a', live: snapshot() };
  Object.assign(prev.live.accounts[1], { solanaAddress: 'owner', solanaBalance: '50', solanaTime: 123, solanaFresh: true });
  const next = { scope: 'a', live: snapshot() };
  Object.assign(next.live.accounts[1], { solanaAddress: 'owner', solanaBalance: null, solanaTime: null, balance: '500' });
  const frame = accountFrame(retainSolana(prev, next).live, report);
  assert.equal(frame.complete, true);
  assert.equal(frame.wallets.total.balance, 800);
  assert.equal(frame.wallets.solana.time, 123);
  assert.deepEqual(frame.wallets.solana.stale, ['pump']);
  assert.equal(retainSolana(prev, { ...next, scope: 'b' }).live.accounts[1].solanaBalance, null);
  next.live.accounts[1].solanaAddress = 'different';
  assert.equal(retainSolana(prev, next).live.accounts[1].solanaBalance, null);
  next.live.accounts[1].solanaAddress = 'owner';
  next.live.accounts[1].solanaBalance = '0';
  assert.equal(retainSolana(prev, next).live.accounts[1].solanaBalance, '0');
});

test('the first confirmed flat snapshot after reconnection replaces all old amounts, including zeroes', () => {
  const prior = accountFrame(snapshot(), report);
  const flat = snapshot();
  flat.rows = [];
  flat.totalMargin = '0';
  for (const account of flat.accounts) {
    account.marginUsed = '0';
    account.balance = '0';
  }
  const next = retainAccounts(prior, accountFrame(flat, report));
  assert.deepEqual(next.wallets.total, { balance: 0, trading: 0, solana: null, margin: 0, remaining: 0, notional: 0 });
  assert.deepEqual(next.wallets.hyper.positions, []);
  assert.equal(next.wallets.notional, 0);
});

test('risk retains its own positions and stress scenarios, clearing on a confirmed close or mode change', () => {
  const risk = { status: 'ok', time: 23, mode: 'unifiedAccount', scenarios: { adverse: {} } };
  for (const status of ['stale', 'pending', 'mismatch', 'incomplete']) {
    assert.equal(retainRisk(risk, { status }), risk);
  }
  assert.equal(retainRisk(risk, null), risk);
  for (const next of [{ status: 'ok', time: 26, scenarios: null }, { status: 'flat' },
    { status: 'unsupported' }, { status: 'incomplete', mode: 'standard' }]) {
    assert.equal(retainRisk(risk, next), next);
  }
});
