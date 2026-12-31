export function leaderLabel({ leader, until }) {
  return until == null ? leader : leader + ' (архив)';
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
