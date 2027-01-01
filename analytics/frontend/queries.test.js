import test from 'node:test';
import assert from 'node:assert/strict';
import { params, requests } from './queries.js';

const filters = { source: 'source A', wallet: 'Hyper', coin: 'SOL', period: 'all' };
const options = { server: { asof: 100 }, filters, botStart: 50, kind: 'funding', page: 2 };

test('only reports carry the source and bot boundary', () => {
  const report = requests(options);
  assert.equal(report.reportUrl, '/api/report?coin=SOL&source=source+A&bot_start=50');
  assert.equal(report.historyUrl, null);
  const history = requests({ ...options, section: 'history' });
  assert.equal(history.reportUrl, '/api/report');
  assert.equal(history.historyUrl, '/api/history?coin=SOL&wallet=Hyper&kind=funding&page=2');
});

test('accounts ignore report filters, invalid dates and the bot boundary', () => {
  const dates = { ...filters, period: 'dates', first: '2026-12-27', last: '2026-12-26' };
  const accounts = requests({ ...options, filters: dates, section: 'accounts' });
  assert.equal(accounts.invalid, false);
  assert.equal(accounts.reportUrl, '/api/report');
  assert.equal(accounts.historyUrl, null);
  assert.equal(requests({ ...options, filters: dates, section: 'overview' }).invalid, true);
});

test('calls and tickers share the overview filters and live report', () => {
  const dates = { ...filters, period: 'dates', first: '2026-12-27', last: '2026-12-28' };
  const result = requests({ ...options, filters: dates, section: 'results' });
  assert.equal(result.reportUrl, requests({ ...options, filters: dates, section: 'overview' }).reportUrl);
  assert.equal(result.historyUrl, null);
});

test('fresh changes in price or position invalidate the overview and ticker report', () => {
  function version(mark, size, fresh = true, section = 'overview') {
    const live = { fresh, rows: [{ coin: 'SOL', mark, legs: [{ wallet: 'Hyper', size }] }] };
    return requests({ ...options, server: { asof: 100, live }, section }).version;
  }
  for (const section of ['overview', 'results']) {
    assert.notEqual(version(60, 2, true, section), version(61, 2, true, section));
    assert.notEqual(version(61, 1, true, section), version(61, 2, true, section));
    assert.equal(version(60, 2, false, section), version(61, 2, false, section));
  }
  for (const section of ['history', 'accounts']) {
    assert.equal(version(60, 2, true, section), version(61, 1, true, section));
  }
});

test('a deposit scan refreshes the account report between trade updates', () => {
  const version = expenseRevision => requests({ ...options, section: 'accounts',
    server: { asof: 100, expenseRevision } }).version;
  assert.notEqual(version(1), version(2));
});

test('invalid period suppresses both requests, same-day ranges are valid', () => {
  const dates = { period: 'dates', first: '2026-12-27', last: '2026-12-26' };
  assert.equal(requests({ ...options, filters: dates }).invalid, true);
  assert.equal(requests({ ...options, filters: { ...dates, last: dates.first } }).invalid, false);
});

test('the history account filter is independent of the source filter', () => {
  const values = { source: 'nika', wallet: 'Hyper', coin: 'SOL', period: 'all' };
  assert.deepEqual(Object.fromEntries(params(values, 0)), { source: 'nika', coin: 'SOL' });
  assert.deepEqual(Object.fromEntries(params(values, 0, true)), { wallet: 'Hyper', coin: 'SOL' });
});

test('entry time and inclusive day filters use exchange UTC', () => {
  const entry = Date.parse('2026-12-27T21:12:47.894Z');
  const range = params({ period: 'dates', first: '2026-12-27', last: '2026-12-27' }, entry);
  assert.equal(range.toString(), params({ period: '1' }, entry).toString());
  assert.equal(+range.get('until'), Date.parse('2026-12-28T00:00:00Z'));
});

test('live margin samples update just the margin history between syncs', () => {
  function query(kind, marginRevision) {
    return requests({ ...options, kind, section: 'history', server: { asof: 100, live: { marginRevision } } });
  }
  assert.notEqual(query('margins', 1).historyVersion, query('margins', 2).historyVersion);
  assert.equal(query('margins', 1).version, query('margins', 2).version);
  assert.equal(query('fills', 1).historyVersion, query('fills', 2).historyVersion);
});
