export const day = ms => new Date(ms).toISOString().slice(0, 10);
const DAY = 86_400_000;
const formats = new Map();

export function number(value, digits = 6, signed = false, min = 0) {
  if (value == null || !Number.isFinite(+value)) return '—';
  const key = [digits, min, signed].join('/');
  if (!formats.has(key)) {
    formats.set(key, new Intl.NumberFormat('ru-RU', {
      minimumFractionDigits: min, maximumFractionDigits: digits,
      signDisplay: signed ? 'exceptZero' : 'negative',
    }));
  }
  return formats.get(key).format(+value).replace('-', '−');
}

export function stamp(ms, precision = false) {
  if (ms == null) return '—';
  const iso = new Date(ms).toISOString();
  return iso.slice(8, 10) + '.' + iso.slice(5, 7) + ' · ' + iso.slice(11, precision ? 23 : 19);
}

export const shorten = address => address ? address.slice(0, 8) + '…' + address.slice(-6) : '';
export const addressLabel = (name, address) => [name, shorten(address)].filter(Boolean).join(' · ');
export const tone = value => value > 0 ? 'gain' : value < 0 ? 'loss' : '';

export function parseStart(text, asof) {
  const ms = Date.parse(text + 'Z');
  return ms > 0 && ms <= asof && new Date(ms).toISOString().startsWith(text) ? ms : null;
}

export function sessionFor(saved, scope) {
  return scope && saved?.scope === scope && Number.isSafeInteger(saved.start) && saved.start > 0
    ? saved.start : null;
}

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
