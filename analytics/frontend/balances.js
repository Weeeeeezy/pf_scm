import { number } from './format.js';

// Keep one complete frame for the live panel, never a mixture of old rows and new totals.
export function positionFrame(live, report) {
  if (!live?.fresh || !report) return null;
  const { activeCallMargins, session, asof } = report;
  return { live, activeCallMargins, session, asof };
}

// Preserve the exchange's decimal strings on individual rows. Unknown amounts
// must not silently become zero through Number(null) or Number('').
function known(value) {
  const numeric = typeof value === 'number' || (typeof value === 'string' && value.trim() !== '');
  return numeric && Number.isFinite(+value) ? value : null;
}

function sumKnown(values) {
  if (values.some(v => v == null)) return null;
  return known(values.reduce((total, value) => total + Number(value), 0));
}

function funds(trading, margin, notional, solana, linked) {
  // An unlinked wallet has trading funds only. A linked but unread wallet has an unknown total.
  const balance = linked ? sumKnown([trading, solana]) : trading;
  const remaining = balance == null || margin == null ? null : known(balance - margin);
  return { balance, trading, solana, margin, remaining, notional };
}

function totals(rows) {
  const sum = key => sumKnown(rows.map(row => row[key]));
  const linked = rows.filter(row => row.solanaAddress);
  const solana = linked.length ? sumKnown(linked.map(row => row.solana)) : null;
  return funds(sum('trading'), sum('margin'), sum('notional'), solana, linked.length);
}

export function usedPercent(balance, margin) {
  if (known(balance) == null || known(margin) == null || +balance <= 0) return null;
  return known(100 * margin / balance);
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

function positionsByWallet(live, snapshots) {
  const result = new Map();
  if (!Array.isArray(live?.rows)) return result;
  for (const [name, account] of snapshots) {
    if (account.positionsFresh) result.set(name, []);
  }
  for (const contract of live.rows) {
    if (!Array.isArray(contract.legs)) return new Map();
    const hedge = hedgeStatus(contract, live.fresh);
    for (const leg of contract.legs) {
      const positions = result.get(leg.wallet);
      if (!positions) continue;
      // Margin and positions share a clearinghouse snapshot. The USDC balance has its own clock.
      const time = snapshots.get(leg.wallet).marginTime;
      if (time != null && leg.time != null && +time !== +leg.time) {
        result.delete(leg.wallet);
        continue;
      }
      positions.push({
        coin: contract.coin, size: known(leg.size), usd: known(leg.notionalUsd), hedge,
        margin: known(leg.marginUsed), leverage: known(leg.leverage),
      });
    }
  }
  return result;
}

export function walletView(live, sources, hedge) {
  const snapshots = new Map(live?.accounts?.map(a => [a.name, a]));
  const positions = positionsByWallet(live, snapshots);
  // Use one snapshot and one row per configured wallet. Hyper is shared across sources.
  const pumpNames = [...new Set(sources)].filter(name => name !== hedge);
  const rows = [...pumpNames, hedge].map(name => {
    const data = snapshots.get(name);
    const legs = positions.get(name) ?? null;
    const notional = legs && sumKnown(legs.map(p => p.usd == null ? null : Math.abs(+p.usd)));
    const trading = data?.balanceFresh ? known(data.balance) : null;
    const solanaAddress = data?.solanaAddress || null;
    const solana = solanaAddress ? known(data.solanaBalance) : null;
    const margin = data?.marginFresh ? known(data.marginUsed) : null;
    return {
      name, hedge: name === hedge, positions: legs, ...funds(trading, margin, notional, solana, solanaAddress),
      solanaAddress, solanaTime: solana != null ? known(data.solanaTime) : null,
      solanaFresh: solana != null && data.solanaFresh === true,
      balanceTime: trading != null ? known(data.balanceTime) : null,
      marginTime: margin != null ? known(data.marginTime) : null,
    };
  });
  const oldest = key => rows.every(a => a[key]) ? Math.min(...rows.map(a => a[key])) : null;
  const hyper = rows.at(-1);
  const linked = rows.filter(row => row.solanaAddress);
  const missing = linked.filter(row => row.solana == null);
  const stale = linked.filter(row => row.solana != null && !row.solanaFresh);
  return {
    rows, pump: totals(rows.slice(0, -1)), hyper, total: totals(rows), notional: hyper.notional,
    balanceTime: oldest('balanceTime'), marginTime: oldest('marginTime'),
    solana: {
      count: linked.length, missing: missing.map(row => row.name), stale: stale.map(row => row.name),
      time: linked.length && linked.every(row => row.solanaTime) ? Math.min(...linked.map(row => row.solanaTime)) : null,
    },
  };
}
