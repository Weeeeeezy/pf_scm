import test from 'node:test';
import assert from 'node:assert/strict';
import { profitSummary } from './profit.js';

const rewards = { totalUsd: '100', netWithRewardsUsd: '15.40' };
const expenses = { accounts: [{}], netWithRewardsUsd: '12.30', partial: false };

test('overview uses the reported result after network costs and rewards exactly once', () => {
  assert.deepEqual(profitSummary(rewards, expenses), {
    value: '12.30', title: 'Итоговая прибыль', notice: '',
  });
  assert.deepEqual(profitSummary(rewards, { ...expenses, partial: true, netWithRewardsUsd: '-0.50' }), {
    value: '-0.50', title: 'Итоговый убыток', notice: 'Сетевые расходы учтены частично',
  });
});

test('ticker filters and accounts without network tracking use the trading result with rewards', () => {
  for (const costs of [undefined, { accounts: [], partial: true }]) {
    assert.deepEqual(profitSummary(rewards, costs), {
      value: '15.40', title: 'Итоговая прибыль', notice: 'Без сетевых расходов',
    });
  }
});

test('a zero result is distinct from an unknown one and a missing net never falls back to gross rewards', () => {
  assert.deepEqual(profitSummary(rewards, { ...expenses, netWithRewardsUsd: '0' }), {
    value: '0', title: 'Итог с наградами', notice: '',
  });
  assert.deepEqual(profitSummary(rewards, { ...expenses, netWithRewardsUsd: null }), {
    value: null, title: 'Итог с наградами', notice: 'Недостаточно данных для расчёта',
  });
});
