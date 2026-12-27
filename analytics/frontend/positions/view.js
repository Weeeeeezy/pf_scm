export function lastIncrease(cycle) {
  return cycle.legs.find(leg => leg.uid === cycle.lastIncrease);
}

function visible(cycle, section, filter) {
  const mirrored = cycle.status === 'MATCHED';
  if (section !== 'overview' && mirrored !== (section === 'mirrors')) return false;
  if (filter === 'all') return true;
  return cycle.status !== 'UNASSIGNED' && (cycle.end == null) === (filter === 'open');
}

// Keep the report's order and amounts. Filtering rows must not recompute shared hedge totals.
export function positionView(data, section, filter, selected) {
  const groups = data.contracts
    .filter(market => market[section][filter])
    .map(market => ({ coin: market.coin, totals: market[section][filter], rows: [] }));
  const byCoin = new Map(groups.map(group => [group.coin, group.rows]));
  let active;
  for (const cycle of data.cycles) {
    if (!visible(cycle, section, filter)) continue;
    byCoin.get(cycle.coin)?.push(cycle);
    if (cycle.id === selected) active = cycle;
  }
  return { groups, active };
}
