export function leaderLabel({ leader, until }) {
  return until == null ? leader : leader + ' (архив)';
}

// The server filters wallets by source and keeps accounts with no fills in each group.
export function callView(calls, totals, leader) {
  const selected = calls.groups.find(group => group.leader === leader);
  const groups = selected ? [selected] : calls.groups;
  const rows = selected ? calls.rows.filter(row => row.leader === leader) : calls.rows;
  const wallets = groups.flatMap(group => group.wallets.map(wallet => ({ ...wallet, leader: group.leader })));
  return {
    groups,
    summary: selected || calls,
    totals: selected ? selected.callPositions : totals,
    rows,
    wallets,
    // A follower can occur under both the current caller and an archived caller.
    accountCount: new Set(wallets.map(w => w.name)).size,
    activeCount: new Set(rows.map(r => r.source)).size,
  };
}
