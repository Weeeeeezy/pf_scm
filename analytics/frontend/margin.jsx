import { Tooltip } from '@mui/material';
import { Amount } from './parts.jsx';
import { stamp } from './format.js';

export function CallTotal({ item }) {
  return <>{item.estimatedCount > 0 && item.margin != null && '≈ '}
    <Amount value={item.margin} digits={2} min={2} /></>;
}

export function MarginValue({ value, kind, hint, leverage, detailed = false }) {
  if (kind === 'flat') return <small>Позиция закрыта</small>;
  if (kind === 'shared') return <Tooltip title="Снимок всего хеджа ищите в истории исполнений.">
    <small>Общий хедж</small>
  </Tooltip>;
  const known = value != null && (kind === 'actual' || kind === 'estimated');
  const label = !known ? 'Нет данных' : kind === 'actual' ? 'Факт' : 'Расчёт';
  return <Tooltip title={hint || ''}>
    <span className="margin-value">
      {known && <Amount value={value} digits={detailed ? 8 : 2} min={2} />}
      <small className={'margin-source ' + (known ? kind : '')}>
        {label}{leverage ? ' · ' + leverage + '×' : ''}
      </small>
    </span>
  </Tooltip>;
}

export function MarginAfter({ fill, detailed = false, showLeverage = true }) {
  if (!fill) return <small>—</small>;
  const actual = fill.marginKind === 'actual';
  const hint = actual
    ? 'Биржа · ' + stamp(fill.marginTime, true) + ' UTC · ' + (fill.marginMode || '—') +
      ' · цена оценки ' + fill.marginMark + ' USDC'
    : fill.marginKind === 'estimated'
      ? 'Остаток позиции × цена исполнения / плечо.' +
        (fill.historicalEstimate ? ' Плечо взято из первого доступного снимка.' : '')
      : 'Нет снимка и данных для расчёта.';
  return <MarginValue kind={fill.marginKind} value={fill.marginAfter} hint={hint}
    detailed={detailed} leverage={showLeverage ? fill.leverage : null} />;
}
