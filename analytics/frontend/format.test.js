import test from 'node:test';
import assert from 'node:assert/strict';
import { addressLabel, number, params, parseStart, sessionFor, stamp } from './format.js';

test('bot boundary uses exchange UTC, rejects impossible and future dates', () => {
  const time = Date.parse('2026-12-27T22:32:37.222Z');
  assert.equal(parseStart('2026-12-27T22:32:37.222', time), time);
  assert.equal(parseStart('2026-12-27T22:32', time), time - 37222);
  assert.equal(parseStart('2026-12-27T22:33', time), null);
  assert.equal(parseStart('2026-02-31T22:35', time), null);
  assert.equal(parseStart('', time), null);
});

test('stored bot boundary applies only to the same network and accounts', () => {
  const saved = { scope: 'mainnet:A,B', start: 15 };
  assert.equal(sessionFor(saved, saved.scope), 15);
  assert.equal(sessionFor(saved, 'testnet:A,B'), null);
  assert.equal(sessionFor(saved, 'mainnet:A,C'), null);
  assert.equal(sessionFor(null, saved.scope), null);
});

test('quotes and signed USDC amounts retain significant decimals', () => {
  assert.equal(number('0.82', 10), '0,82');
  assert.equal(number('-0.068604', 6, true), '−0,068604');
  assert.equal(number('0.00000001', 8, true), '+0,00000001');
  assert.equal(number('0', 6, true), '0');
  assert.equal(number(null), '—');
});

test('compact wallet label retains both ends and letter case', () => {
  assert.equal(addressLabel('nika', '0xAb1234' + '0'.repeat(28) + '5678Ef'), 'nika · 0xAb1234…5678Ef');
});

test('the history account filter is independent of the source filter', () => {
  const values = { source: 'nika', wallet: 'Hyper', coin: 'SOL', period: 'all' };
  assert.deepEqual(Object.fromEntries(params(values, 0)), { source: 'nika', coin: 'SOL' });
  assert.deepEqual(Object.fromEntries(params(values, 0, true)), { wallet: 'Hyper', coin: 'SOL' });
});

test('entry time and inclusive day filters use exchange UTC', () => {
  const entry = Date.parse('2026-12-27T21:12:47.894Z');
  assert.equal(stamp(entry, true), '27.12 · 21:12:47.894');
  const range = params({ period: 'dates', first: '2026-12-27', last: '2026-12-27' }, entry);
  assert.equal(range.toString(), params({ period: '1' }, entry).toString());
  assert.equal(+range.get('until'), Date.parse('2026-12-28T00:00:00Z'));
});
