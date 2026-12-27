export const day = ms => new Date(ms).toISOString().slice(0, 10);
export const DAY = 86_400_000;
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

export function leverageLabel(value, estimated = false) {
  return value ? (estimated ? '≈ ' : '') + value + '×' : '—';
}

export function parseStart(text, asof) {
  const ms = Date.parse(text + 'Z');
  return ms > 0 && ms <= asof && new Date(ms).toISOString().startsWith(text) ? ms : null;
}

export function sessionFor(saved, scope) {
  return scope && saved?.scope === scope && Number.isSafeInteger(saved.start) && saved.start > 0
    ? saved.start : null;
}

export function liquidationLabel(distancePct, hedgeSize) {
  if (distancePct == null) return { text: 'Нет цены', tone: 'unavailable' };
  const distance = +distancePct;
  if (distance <= 0) return { text: 'Порог достигнут', tone: 'loss' };
  const move = hedgeSize > 0 ? 'Снижение' : 'Рост';
  const percent = distance < 0.01 ? '< 0,01' : number(distance, 2, false, 2);
  return {
    text: move + ' на ' + percent + ' %',
    tone: distance <= 1 ? 'loss' : distance <= 3 ? 'caution' : '',
  };
}
