import { Chip } from '@mui/material';
import { ArrowDownLeft, ArrowUpRight, Check } from 'lucide-react';
import { number } from '../format.js';
import { Quantity, Usd } from '../parts.jsx';
import { isReconciled, lateCloseQty, lateEntries } from './view.js';

const labels = {
  MATCHED: 'Зеркало', UNHEDGED: 'Без хеджа', UNASSIGNED: 'Без связи',
  PARTIAL: 'Частично', AMBIGUOUS: 'Спорно',
  RECONCILED: 'Ручная сверка',
};

function matchLabel(cycle) {
  if (isReconciled(cycle)) {
    if (cycle.status === 'PARTIAL') return 'Частично · вручную';
    if (cycle.status === 'AMBIGUOUS') return 'Спорно · вручную';
    return labels.RECONCILED;
  }
  if (cycle.status !== 'MATCHED') return labels[cycle.status];
  if (cycle.offset) return cycle.pairs.length ? 'Хедж и взаимозачёт' : 'Взаимозачёт';
  return cycle.shared ? 'Общий хедж' : labels.MATCHED;
}

export function PositionState({ cycle, detailed = false }) {
  if (cycle.status === 'UNASSIGNED') return <span className="subtle">{labels.UNASSIGNED}</span>;
  const orphan = cycle.sourceEnd != null && cycle.end == null;
  const current = cycle.currentHedge;
  const showLabel = (!current || detailed) && (isReconciled(cycle) || !orphan);
  const label = showLabel && matchLabel(cycle);
  const entry = lateEntries(cycle);
  const exit = +lateCloseQty(cycle) > 0;
  return <div className="state">
    {orphan ? <>
      <span className="caution">Источник закрыт</span>
      <small>Хедж учтён отдельно</small>
    </> : cycle.sourceEnd == null ?
      <Chip size="small" className="live-chip" label={<><i />Открыта</>} /> :
      <Chip size="small" className="done-chip" label={<><Check size={13} />Закрыта</>} />}
    {current && <small className={current.tone}>{current.label}</small>}
    {(label || entry || exit) && <span>
      {label && <small className={'match ' + cycle.status}>{current && 'История · '}{label}</small>}
      {entry && <small className="match share">Поздний вход · {number(entry.lag / 1000, 3)} с</small>}
      {exit && <small className="match share">Поздний выход</small>}
    </span>}
  </div>;
}

export function Direction({ cycle }) {
  if (cycle.status === 'UNASSIGNED') return null;
  return cycle.side === 'long' ? <small className="gain"><ArrowUpRight size={13} />Лонг</small>
    : <small className="loss"><ArrowDownLeft size={13} />Шорт</small>;
}

export function OpenSize({ cycle }) {
  const { openSize, openNotionalUsd, coin } = cycle;
  if (openSize == null) return '—';
  return <span className="open-notional" title="Стоимость остатка на Pump.fun по цене оценки">
    <Usd value={openNotionalUsd} />
    <span className="open-tokens"><Quantity value={openSize} coin={coin} /></span>
  </span>;
}
