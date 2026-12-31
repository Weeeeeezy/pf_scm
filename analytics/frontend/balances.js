// The journal can be filtered. Use the complete list of configured accounts for live balances.
function sumKnown(values) {
  if (!values.length || values.some(v => v == null)) return null;
  return values.reduce((total, value) => total + Number(value), 0);
}

export function usedPercent(balance, margin) {
  if (balance == null || margin == null || +balance <= 0) return null;
  return 100 * margin / balance;
}

export function walletView(live, sources, hedge) {
  const snapshots = new Map(live?.accounts?.map(a => [a.name, a]));
  const rows = [...sources, hedge].map(name => {
    const data = snapshots.get(name);
    return {
      name, hedge: name === hedge,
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
