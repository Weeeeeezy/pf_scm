// The server filters wallets by source and keeps accounts with no fills in each group.
export function callView(calls, totals, leader) {
  const selected = calls.groups.find(group => group.leader === leader);
  const groups = selected ? [selected] : calls.groups;
  return {
    groups,
    summary: selected || calls,
    totals: selected ? selected.callPositions : totals,
    rows: selected ? calls.rows.filter(row => row.leader === leader) : calls.rows,
    wallets: groups.flatMap(group => group.wallets.map(wallet => ({ ...wallet, leader: group.leader }))),
  };
}
