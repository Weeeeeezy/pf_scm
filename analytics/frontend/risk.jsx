import { useState } from 'react';
import { Dialog, DialogContent, DialogTitle, IconButton, TableCell as Cell, TableRow as Row } from '@mui/material';
import { ChevronRight, X } from 'lucide-react';
import { Amount, GridTable, Usd } from './parts.jsx';
import { liquidationLabel, number, stamp } from './format.js';

const notices = {
  pending: 'Ждём данные Hyper',
  stale: 'Нет свежих данных Hyper',
  mismatch: 'Сверяем баланс и позиции',
  incomplete: 'Неполные данные рынков USDC',
  flat: 'Нет открытых кросс-позиций в USDC',
  unsupported: 'Режим счёта не поддерживается',
};

function Money({ value, signed }) {
  if (+value !== 0 && Math.abs(+value) < 0.005) return <Amount value={value} digits={6} signed={signed} />;
  return <Amount value={value} digits={2} min={2} signed={signed} />;
}

function Reserve({ value }) {
  return <b className={+value <= 0 ? 'loss' : 'gain'}><Money value={value} /></b>;
}

function Ratio({ risk }) {
  const ratio = risk.ratioPct;
  const breached = +risk.buffer <= 0;
  const text = ratio == null ? 'Порог достигнут' :
    !breached && +ratio >= 99.995 ? '< 100%' : number(ratio, 2, false, 2) + '%';
  return <b className={breached ? 'loss' : ''}>{text}</b>;
}

function Threshold({ value }) {
  if (value == null) return '—';
  const text = +value > 0 && +value < 0.01 ? '< 0,01' : number(value, 2, false, 2);
  return <b className={+value <= 1 ? 'loss' : +value <= 3 ? 'caution' : ''}>{text}%</b>;
}

function CrossPositions({ positions }) {
  return <>
    <h3>Открытые кросс-позиции</h3>
    <GridTable title="Ликвидация по позициям" columns={['Позиция', '>Объём', '>PnL', '>Маркировка, USD', '>Ликвидация, USD', '>До порога']}>
      {positions.map(p => {
        const distance = liquidationLabel(p.distancePct, p.size);
        return <Row key={p.coin}>
          <Cell><b>{p.coin}</b> <span className={+p.size > 0 ? 'gain' : 'loss'}>{+p.size > 0 ? 'Лонг' : 'Шорт'}</span></Cell>
          <Cell align="right" data-label="Объём"><Usd value={p.notional} /></Cell>
          <Cell align="right" data-label="PnL"><Money value={p.unrealizedPnl} signed /></Cell>
          <Cell align="right" data-label="Маркировка, USD">{number(p.mark, 10)}</Cell>
          <Cell align="right" data-label="Ликвидация, USD">{number(p.liquidationPx, 10)}</Cell>
          <Cell align="right" data-label="До порога"><span className={distance.tone}>{distance.text}</span></Cell>
        </Row>;
      })}
    </GridTable>
    <p>Hyper оценивает цену ликвидации каждой позиции при неизменных ценах остальных. Прочерк означает, что биржа не дала цену.</p>
  </>;
}

const directions = { adverse: 'Против позиций', up: 'Все растут', down: 'Все падают' };

function Stress({ scenarios, move, onMove }) {
  if (!scenarios) return <p>Стресс-тест недоступен. Не удалось подтвердить ставки поддерживающей маржи.</p>;
  return <>
    <div className="risk-heading">
      <h3>Стресс-тест</h3>
      <div className="risk-shocks" role="group" aria-label="Изменение цен">
        {scenarios.adverse.samples.map(({ movePct }) =>
          <button type="button" key={movePct} aria-pressed={move === movePct}
            onClick={() => onMove(movePct)}>{movePct}%</button>)}
      </div>
    </div>
    <GridTable title="Стресс-тест хеджа" columns={['Движение на ' + move + '%', '>Изменение PnL', '>Поддерж. маржа', '>Запас', '>Порог движения']}>
      {Object.entries(directions).map(([key, title]) => {
        const { thresholdPct, samples } = scenarios[key];
        const sample = samples.find(s => s.movePct === move);
        return <Row key={key} className={+sample.buffer <= 0 ? 'risk-deficit' : ''}>
          <Cell>{title}</Cell>
          <Cell align="right" data-label="Изменение PnL"><Money value={sample.pnl} signed /></Cell>
          <Cell align="right" data-label="Поддерж. маржа"><Money value={sample.maintenance} /></Cell>
          <Cell align="right" data-label="Запас"><Reserve value={sample.buffer} /></Cell>
          <Cell align="right" data-label="Порог движения"><Threshold value={thresholdPct} /></Cell>
        </Row>;
      })}
    </GridTable>
    <p>В первом сценарии цены падают по лонгам и растут по шортам. Порог показывает, при каком движении запас исчерпается.
      Прочерк означает, что до 100% движения порог не достигнут.</p>
    <p>Размеры позиций фиксированы. Отрицательный запас показывает расчётный дефицит без принудительного закрытия.
      Будущие сделки, переводы, комиссии и фандинг исключены.</p>
  </>;
}

function RiskDetails({ risk, move, onMove }) {
  const unified = risk.mode === 'unifiedAccount';
  return <>
    <div className="risk-heading risk-asof">
      <span>{unified ? 'Unified · Залог USDC · Рынков ' + risk.dexCount : 'Standard · основной рынок USDC'}</span>
      <span>{stamp(risk.time)} UTC</span>
    </div>
    <div className="risk-stats">
      <div><small>Капитал</small><Money value={risk.equity} /></div>
      <div><small>Поддерживающая маржа</small><Money value={risk.maintenance} /></div>
      <div><small>Запас до ликвидации</small><Reserve value={risk.buffer} /></div>
      <div><small>Объём позиций</small><Usd value={risk.notional} /></div>
      <div><small>Эффективное плечо</small>{risk.effectiveLeverage == null ? '—' : number(risk.effectiveLeverage, 2) + '×'}</div>
      <div><small>Нереализованный PnL</small><Money value={risk.unrealizedPnl} signed /></div>
    </div>
    <div className="risk-heading risk-level">
      <span>Поддерживающая маржа / капитал</span><Ratio risk={risk} />
    </div>
    <div className={'risk-meter' + (+risk.buffer <= 0 ? ' breached' : '')} aria-hidden="true">
      <i style={{ width: Math.min(100, risk.ratioPct ?? 100) + '%' }} />
    </div>
    <p>При 100% капитал покрывает только поддерживающую маржу. Этот показатель не оценивает вероятность ликвидации.
      Прибыль на Pump.fun не пополняет залог Hyper.</p>
    {unified && <p>Капитал уже включает PnL. Изолированная маржа вычтена из баланса
      {' '}(<Money value={risk.isolatedMargin} />).</p>}
    <CrossPositions positions={risk.positions} />
    <Stress scenarios={risk.scenarios} move={move} onMove={onMove} />
  </>;
}

export function HedgeRisk({ risk }) {
  const [open, setOpen] = useState(false);
  const [move, setMove] = useState(10);
  const ready = risk?.status === 'ok';
  const notice = notices[risk?.status] || 'Нет данных Hyper';
  const stale = risk?.staleSince && <span className="snapshot-note" role="status">
    Риск устарел · {stamp(risk.staleSince)} UTC · {notices[risk.reason] || 'Ждём данные Hyper'}
  </span>;
  return <>
    <button type="button" className="risk-link" aria-haspopup="dialog" disabled={!ready} onClick={() => setOpen(true)}>
      <span className="risk-heading"><b>Риск ликвидации</b><ChevronRight size={16} /></span>
      {stale}
      {ready ? <>
        <span className="risk-heading">Поддерж. маржа / капитал <Ratio risk={risk} /></span>
        <span className="risk-heading">{+risk.buffer <= 0 ? 'Порог достигнут' : 'Запас до ликвидации'} <Reserve value={risk.buffer} /></span>
        {risk.scenarios && <span className="risk-heading">Порог при движении против всех позиций
          <Threshold value={risk.scenarios.adverse.thresholdPct} />
        </span>}
      </> : <span>{notice}</span>}
    </button>
    <Dialog open={open} onClose={() => setOpen(false)} fullWidth maxWidth="md" aria-labelledby="hedge-risk-title" className="risk-dialog">
      <DialogTitle id="hedge-risk-title" className="risk-heading">
        Риск ликвидации · Hyper
        <IconButton aria-label="Закрыть" onClick={() => setOpen(false)}><X size={20} /></IconButton>
        {stale}
      </DialogTitle>
      <DialogContent className="risk-content">
        {ready ? <RiskDetails risk={risk} move={move} onMove={setMove} /> : <p>{notice}</p>}
      </DialogContent>
    </Dialog>
  </>;
}
