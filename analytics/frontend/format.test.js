import test from 'node:test';
import assert from 'node:assert/strict';
import { addressLabel, leverageLabel, liquidationLabel, number, parseStart, sessionFor, stamp } from './format.js';

test('only an estimated leverage with a known value gets an approximation sign', () => {
  assert.equal(leverageLabel(10), '10×');
  assert.equal(leverageLabel('10', true), '≈ 10×');
  assert.equal(leverageLabel(null, true), '—');
});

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

test('precise timestamps use UTC', () => {
  assert.equal(stamp(Date.parse('2026-12-27T21:12:47.894Z'), true), '27.12 · 21:12:47.894');
});

test('hedge distance shows the adverse direction and distinguishes missing and reached thresholds', () => {
  assert.deepEqual(liquidationLabel('118.645', '-25.58'), { text: 'Рост на 118,65 %', tone: '' });
  assert.deepEqual(liquidationLabel('3', '5'), { text: 'Снижение на 3,00 %', tone: 'caution' });
  assert.equal(liquidationLabel('1', '-1').tone, 'loss');
  assert.equal(liquidationLabel('0.001', '1').text, 'Снижение на < 0,01 %');
  assert.deepEqual(liquidationLabel('0', '1'), { text: 'Порог достигнут', tone: 'loss' });
  assert.deepEqual(liquidationLabel(null, '1'), { text: 'Нет цены', tone: 'unavailable' });
});
