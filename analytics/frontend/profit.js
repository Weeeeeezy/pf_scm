// Both panels use the server's signed total. A missing net is not a zero cost.
export function profitSummary(rewards, expenses) {
  const withNetwork = !!expenses?.accounts.length;
  const value = (withNetwork ? expenses : rewards).netWithRewardsUsd;
  const title = value > 0 ? 'Итоговая прибыль' : value < 0 ? 'Итоговый убыток' : 'Итог с наградами';
  const notice = value == null ? 'Недостаточно данных для расчёта' :
    !withNetwork ? 'Без сетевых расходов' :
    expenses.partial ? 'Сетевые расходы учтены частично' : '';
  return { value, title, notice };
}
