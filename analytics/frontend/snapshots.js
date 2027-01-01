import { day, stamp } from './format.js';
import { walletView } from './balances.js';

// A service restart may return HTTP 200 with a null report until the journal is ready.
// Check the address order used by Config.scope before accepting the next report.
export function validPayload(data, history, scope) {
  if (history) return Array.isArray(data?.rows) && Number.isInteger(data.count) && data.amounts != null;
  if (!data?.asof || !data.addresses || !data.hedge || !Array.isArray(data.sources)) return false;
  const addresses = [data.hedge, ...data.sources].map(name => data.addresses[name]);
  return addresses.every(Boolean) && (data.network + ':' + addresses.join(',')).toLowerCase() === scope?.toLowerCase();
}

export const journals = { fills: 'Исполнения', orders: 'Ордера', funding: 'Фандинг', margins: 'Маржа' };

// A response owns its filters. In particular a funding row cannot be rendered as an order.
export function displayedQuery(url) {
  const q = new URLSearchParams(url?.split('?')[1] || '');
  const source = q.get('source');
  const kind = q.get('kind');
  const page = Number(q.get('page')) || 1;
  const dates = [];
  if (q.has('since')) dates.push('с ' + day(+q.get('since')));
  if (q.has('until')) dates.push('по ' + day(+q.get('until') - 1));
  const label = [journals[kind], kind ? q.get('wallet') || 'Все счета' : source || 'Все источники',
    q.get('coin') || 'Все контракты', dates.join(' ') || 'Всё время',
    kind && 'стр. ' + page, q.has('bot_start') && 'запуск ' + stamp(+q.get('bot_start')) + ' UTC']
    .filter(Boolean).join(' · ');
  return { source, kind, page, label };
}

// The server caches successful Solana reads. Bridge a server restart in the open
// tab only for unchanged addresses, until the new process sees its first balance.
export function retainSolana(previous, next) {
  const rows = next.live?.accounts;
  if (!next.scope || previous?.scope !== next.scope || !previous.live?.accounts ||
      !rows?.some(row => row.solanaAddress && row.solanaBalance == null)) return next;
  const last = new Map(previous.live.accounts.map(row => [row.name, row]));
  const accounts = rows.map(row => {
    const old = last.get(row.name);
    if (!row.solanaAddress || row.solanaBalance != null || row.solanaAddress !== old?.solanaAddress ||
        old.solanaBalance == null) return row;
    return { ...row, solanaBalance: old.solanaBalance, solanaTime: old.solanaTime, solanaFresh: false };
  });
  return { ...next, live: { ...next.live, accounts } };
}

// Retain a whole table, not a sum of fresh rows and individual expired balances.
export function accountFrame(live, report) {
  if (!report) return null;
  const wallets = walletView(live, report.sources, report.hedge);
  // Solana has its own refresh cycle. A delayed token balance must not freeze the hedge.
  const complete = !!live?.fresh && wallets.total.trading != null && live.totalMargin != null &&
    wallets.total.margin != null && wallets.total.notional != null;
  const times = wallets.rows.flatMap(row => [row.balanceTime, row.marginTime]).filter(Boolean);
  if (live?.asof) times.push(live.asof);
  return { live, wallets, complete, time: times.length ? Math.min(...times) : null };
}

export function retainAccounts(previous, next) {
  if (!previous || next?.complete) return next;
  if (previous.complete || !next) return previous;
  // During the initial connection the first usable table may itself be partial.
  const losesData = previous.wallets.rows.some((row, i) =>
    ['positions', 'trading', 'margin', 'notional'].some(key => row[key] != null && next.wallets.rows[i]?.[key] == null));
  return losesData ? previous : next;
}

// A confirmed close or unsupported mode invalidates the previous liquidation estimate.
export function retainRisk(previous, next) {
  if (next?.status === 'ok' || next?.status === 'flat' || next?.status === 'unsupported') return next;
  if (previous?.status !== 'ok' || (next?.mode && previous.mode !== next.mode)) return next;
  return previous;
}
