import { hedgeStatus } from '../balances.js';

export function lastIncrease(cycle) {
  return cycle.legs.find(leg => leg.uid === cycle.lastIncrease);
}

export function isReconciled(cycle) {
  return cycle.status === 'RECONCILED' || !!cycle.reconciled;
}

export function pairLabel(pair) {
  if (pair.reconciliation) return 'Выравнивание Hyper · вне окна';
  if (!pair.late) return '';
  if (pair.lateEntry) return 'Поздний вход';
  return pair.manual ? 'Связано вручную · вне окна' : 'Вне окна';
}

// Offset quantities are opposite to the source fill. Keep incoming and outgoing
// shares separate so a hedge carried through two positions is never added twice.
export function reconciliation(cycle) {
  if (!isReconciled(cycle)) return null;
  const peers = new Map();
  let received = 0, forwarded = 0;
  for (const offset of cycle.offsets) {
    if (!offset.manual) continue;
    const qty = Math.abs(+offset.qty);
    if (!offset.carry) peers.set(offset.peer, (peers.get(offset.peer) || 0) + qty);
    else if ((+offset.qty < 0) === (cycle.side === 'long')) received += qty;
    else forwarded += qty;
  }
  const trades = cycle.pairs.filter(pair => pair.reconciliation);
  return { received, forwarded, peers: [...peers], trades };
}

// Each pair carries its allocated share. A split order was fully covered only
// after its last fill, so show the maximum delay rather than adding delays.
export function lateEntries(cycle) {
  let qty = 0, lag = 0;
  for (const pair of cycle.pairs) {
    if (!pair.late || !pair.lateEntry || pair.reconciliation) continue;
    qty += +pair.qty;
    lag = Math.max(lag, pair.lag);
  }
  return qty ? { qty, lag } : null;
}

export function lateCloseQty(cycle) {
  if (!cycle.pairs.some(pair => pair.reconciliation || pair.lateEntry)) return cycle.lateQty;
  return cycle.pairs.reduce((sum, pair) =>
    pair.late && !pair.reconciliation && !pair.lateEntry ? sum + +pair.qty : sum, 0);
}

function visible(cycle, section, filter) {
  const mirrored = cycle.status === 'MATCHED';
  if (section !== 'overview' && mirrored !== (section === 'mirrors')) return false;
  if (filter === 'all') return true;
  return cycle.status !== 'UNASSIGNED' && (cycle.sourceEnd == null) === (filter === 'open');
}

function withCurrentHedge(cycle, contracts, fresh) {
  if (cycle.status === 'UNASSIGNED' || cycle.sourceEnd != null) return cycle;
  const market = contracts.get(cycle.coin);
  const leg = market?.legs.find(l => l.wallet === cycle.source);
  const signedSize = (cycle.side === 'long' ? 1 : -1) * cycle.openSize;
  // New exchange events can reach the live view just before the journal.
  const confirmed = fresh && leg && cycle.openSize != null && +leg.size === signedSize;
  return { ...cycle, currentHedge: hedgeStatus(market, confirmed) };
}

// Keep the report's order and amounts. Filtering rows must not recompute shared hedge totals.
export function positionView(data, section, filter, selected, live) {
  const contracts = new Map(live?.rows.map(row => [row.coin, row]));
  const groups = data.contracts
    .filter(market => market[section][filter])
    .map(market => ({ coin: market.coin, totals: market[section][filter], rows: [] }));
  const byCoin = new Map(groups.map(group => [group.coin, group.rows]));
  let active;
  for (const cycle of data.cycles) {
    if (!visible(cycle, section, filter)) continue;
    const row = withCurrentHedge(cycle, contracts, live?.fresh);
    byCoin.get(cycle.coin)?.push(row);
    if (cycle.id === selected) active = row;
  }
  return { groups, active };
}
