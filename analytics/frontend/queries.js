import { DAY, day } from './format.js';

export function params(filters, asof, history = false) {
  const q = new URLSearchParams();
  const { coin, source, wallet, period, first, last } = filters;
  if (coin) q.set('coin', coin);
  if (history && wallet) q.set('wallet', wallet);
  if (!history && source) q.set('source', source);
  if (period === 'dates') {
    if (first) q.set('since', Date.parse(first));
    if (last) q.set('until', Date.parse(last) + DAY);
  } else if (period !== 'all') {
    const end = Date.parse(day(asof)) + DAY;
    q.set('since', end - Number(period) * DAY);
    q.set('until', end);
  }
  return q;
}

// The journal is versioned by exchange time. Open PnL also depends on live marks and sizes.
function reportVersion(server, history) {
  const marks = !history && server.live?.fresh
    ? 'live/' + server.live.rows.map(row => row.coin + '=' + row.mark + '/' +
      row.legs.map(leg => leg.wallet + '=' + leg.size).join('/')).join(',') : '';
  return server.asof && server.asof + '/' + marks + '/' + (server.expenseRevision ?? 0);
}

export function requests({ server, filters, section = 'overview', botStart, kind, page }) {
  // Deposits update with the network journals, independently of trade and price ticks.
  if (section === 'accounts') {
    return { reportUrl: '/api/report', historyUrl: null, invalid: false, version: reportVersion(server, true) };
  }
  const history = section === 'history';
  const invalid = filters.period === 'dates' && !!filters.first && !!filters.last && filters.first > filters.last;
  const query = params(filters, server.asof || 0, history);
  if (history) {
    // The unfiltered report supplies the list of accounts and symbols for history.
    query.set('kind', kind);
    query.set('page', page);
  } else if (botStart) {
    query.set('bot_start', botStart);
  }
  return {
    invalid,
    reportUrl: history || !query.size ? '/api/report' : '/api/report?' + query,
    historyUrl: history ? '/api/history?' + query : null,
    version: reportVersion(server, history),
    historyVersion: kind === 'margins' && server.asof
      ? server.asof + '/' + (server.live?.marginRevision ?? 0) : server.asof,
  };
}
