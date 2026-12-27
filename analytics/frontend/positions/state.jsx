import { Chip } from '@mui/material';
import { ArrowDownLeft, ArrowUpRight, Check } from 'lucide-react';

const labels = {
  MATCHED: 'Зеркало', UNHEDGED: 'Без хеджа', UNASSIGNED: 'Без связи',
  PARTIAL: 'Частично', AMBIGUOUS: 'Спорно', LATE: 'Позднее закрытие',
};

function matchLabel(cycle) {
  if (cycle.status === 'PARTIAL' && +cycle.lateQty) return 'Частично · поздний выход';
  if (cycle.status !== 'MATCHED') return labels[cycle.status];
  if (cycle.offset) return cycle.pairs.length ? 'Хедж и взаимозачёт' : 'Взаимозачёт';
  return cycle.shared ? 'Общий хедж' : labels.MATCHED;
}

export function PositionState({ cycle, showMatch = true }) {
  if (cycle.status === 'UNASSIGNED') return <span className="subtle">{labels.UNASSIGNED}</span>;
  if (cycle.sourceEnd && !cycle.end) return <div className="state">
    <span className="caution">Источник закрыт</span>
    <small>Хедж без пары</small>
  </div>;
  return <div className="state">
    {cycle.end == null ?
      <Chip size="small" className="live-chip" label={<><i />Открыта</>} /> :
      <Chip size="small" className="done-chip" label={<><Check size={13} />Закрыта</>} />}
    {(showMatch || cycle.shared || cycle.offset) &&
      <small className={'match ' + cycle.status}>{matchLabel(cycle)}</small>}
  </div>;
}

export function Direction({ cycle }) {
  if (cycle.status === 'UNASSIGNED') return null;
  return cycle.side === 'long' ? <small className="gain"><ArrowUpRight size={13} />Лонг</small>
    : <small className="loss"><ArrowDownLeft size={13} />Шорт</small>;
}
