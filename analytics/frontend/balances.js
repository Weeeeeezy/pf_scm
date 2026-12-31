import { number } from './format.js';

// The journal can be filtered. Use the complete list of configured accounts for live balances.
function sumKnown(values) {
  if (!values.length || values.some(v => v == null)) return null;
  return values.reduce((total, value) => total + Number(value), 0);
}

export function usedPercent(balance, margin) {
  if (balance == null || margin == null || +balance <= 0) return null;
  return 100 * margin / balance;
}

// Hyper holds one net position per ticker. Never assign a shared residual to a wallet.
export function hedgeStatus(contract = {}, fresh = false) {
  const { status, delta, hedgeSize } = contract;
  if (!fresh || delta == null || status === 'STALE') return { label: 'Нет сверки', tone: 'subtle' };
  if (+delta === 0 && (status === 'BALANCED' || status === 'OFFSET')) {
    const label = status === 'BALANCED' ? 'Захеджировано' : +hedgeSize ? 'Хедж + зачёт' : 'Взаимозачёт';
    return { label, tone: 'gain' };
  }
  if (status === 'SHORTFALL' && +contract.sourceSize && hedgeSize != null) {
    // Keep an actual shortfall visible even if the display rounds to 100%.
    const pct = Math.abs(hedgeSize / contract.sourceSize) * 100;
    const coverage = pct >= 99.995 ? '<100' : number(pct, 2);
    return { label: 'Хедж ' + coverage + '%', tone: 'caution', delta };
  }
  const labels = {
    SHORTFALL: 'Хедж меньше', EXCESS: 'Хедж больше', MISSING: 'Нет хеджа Hyper',
    EXTRA: 'Лишний хедж', SAME_SIDE: 'В одну сторону',
  };
  return { label: labels[status] || 'Расхождение', tone: 'caution', delta };
}

function positionsByWallet(live) {
  const result = new Map();
  for (const contract of live?.rows || []) {
    const hedge = hedgeStatus(contract, live.fresh);
    for (const leg of contract.legs) {
      if (!result.has(leg.wallet)) result.set(leg.wallet, []);
      result.get(leg.wallet).push({ coin: contract.coin, size: leg.size, usd: leg.notionalUsd, hedge });
    }
  }
  return result;
}

export function walletView(live, sources, hedge) {
  const snapshots = new Map(live?.accounts?.map(a => [a.name, a]));
  const positions = positionsByWallet(live);
  const rows = [...sources, hedge].map(name => {
    const data = snapshots.get(name);
    return {
      name, hedge: name === hedge,
      positions: data?.positionsFresh && live.rows ? (positions.get(name) || []) : null,
      balance: data?.balanceFresh ? data.balance : null,
      margin: data?.marginFresh ? data.marginUsed : null,
      balanceTime: data?.balanceFresh ? data.balanceTime : null,
      marginTime: data?.marginFresh ? data.marginTime : null,
    };
  });
  const total = {
    balance: sumKnown(rows.map(a => a.balance)),
    margin: sumKnown(rows.map(a => a.margin)),
  };
  const oldest = key => rows.every(a => a[key]) ? Math.min(...rows.map(a => a[key])) : null;
  const hyper = rows.at(-1);
  const legs = live?.rows?.flatMap(row => row.legs.filter(leg => leg.hedge));
  const notional = hyper.marginTime && legs
    ? sumKnown([0, ...legs.map(leg => leg.notionalUsd)]) : null;
  return { rows, total, hyper, notional, balanceTime: oldest('balanceTime'), marginTime: oldest('marginTime') };
}
