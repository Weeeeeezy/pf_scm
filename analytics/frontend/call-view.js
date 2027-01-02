export function leaderLabel({ leader, until }) {
  return until == null ? leader : leader + ' (архив)';
}

// A close or flip can reach the live stream before the journal. Only callers must still
// hold their side: followers' past entries count even when their positions are flat.
export function activeCallView(active, live) {
  const byCoin = new Map();
  if (!active || !live?.fresh) return { byCoin, total: null };
  for (const { coin, legs } of live.rows) {
    const item = active.byCoin[coin];
    if (item && Object.entries(item.leaders).every(([leader, side]) =>
      legs.some(leg => leg.wallet === leader && (side === 'long' ? +leg.size > 0 : +leg.size < 0)))) {
      byCoin.set(coin, item);
    }
  }
  return { byCoin, total: byCoin.size === Object.keys(active.byCoin).length ? active : null };
}

// Keep the report's amounts intact. A ticker can have several calls by the same leader.
export function callView(calls, leader) {
  const selected = calls.groups.find(group => group.leader === leader);
  const signals = selected ? calls.bySignal.filter(item => item.leader === leader) : calls.bySignal;
  const entries = new Map(signals.map(item => [item.signal, []]));
  const followers = new Set();
  for (const row of calls.rows) {
    const rows = entries.get(row.signal);
    if (rows) {
      rows.push(row);
      followers.add(row.source);
    }
  }
  return { summary: selected || calls, leader: selected?.leader || '', signals, entries, activeCount: followers.size };
}
