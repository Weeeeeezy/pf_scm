import { useState } from 'react';
import { Paper, Tooltip } from '@mui/material';
import { ChevronDown, ChevronUp, CircleCheck, CircleAlert, Radio, RefreshCw } from 'lucide-react';
import { Account, Amount, Quantity, Usd } from './parts.jsx';
import { leverageLabel, liquidationLabel, stamp } from './format.js';
import { Session } from './session.jsx';
import { hedgeStatus } from './balances.js';
import { activeCallView } from './call-view.js';
import { CallTotal } from './margin.jsx';

const labels = {
  BALANCED: 'Объём совпадает', OFFSET: 'Баланс с взаимозачётом', EXTRA: 'Лишняя позиция хеджа',
  MISSING: 'Нет хеджа', SAME_SIDE: 'В одну сторону', SHORTFALL: 'Хедж меньше',
  EXCESS: 'Хедж больше', STALE: 'Нет свежей сверки',
};

function HedgeLiquidation({ row, standalone = false }) {
  if (!row.hedgeLiquidation) return null;
  const { mark, price, distancePct, time } = row.hedgeLiquidation;
  const { text, tone } = liquidationLabel(distancePct, row.hedgeSize);
  const hint = price == null ? 'Hyperliquid не передал цену ликвидации для этой позиции.' :
    'Движение от цены маркировки до текущей оценки Hyperliquid. Порог может меняться. ' +
    'Подсветка панели до 3 % включительно — оранжевая, до 1 % — красная.';
  return <Tooltip title={hint} describeChild>
    <div className="hedge-liquidation">
      {standalone && <b>{row.coin} · {stamp(time)} UTC</b>}
      <span className="liq-distance">До ликвидации Hyper <b className={tone}>{text}</b></span>
      <span>Цена маркировки <Amount value={mark} digits={10} /></span>
      {price != null && <span>Цена ликвидации <Amount value={price} digits={10} /></span>}
    </div>
  </Tooltip>;
}

function EntryMargin({ item, total = false }) {
  const hint = !item ? 'Нет подтверждённого действующего колла.' :
    item.missing ? 'Для части входов неизвестна маржа.' :
    'Входы и доборы тейлеров в обе стороны за всё время действующих коллов. Выходы сумму не уменьшают. Знак ≈ означает расчёт по плечу.';
  return <Tooltip title={hint} describeChild>
    <span className={total ? 'live-margin' : undefined}>
      {total ? 'Маржа входов ' : <small>Маржа входов</small>}
      {item ? <CallTotal item={item} /> : '—'}
    </span>
  </Tooltip>;
}

function Contract({ row, entries }) {
  const [expanded, setExpanded] = useState(false);
  const ok = ['BALANCED', 'OFFSET'].includes(row.status);
  const hedge = row.legs.find(leg => leg.hedge);
  const Icon = ok ? CircleCheck : CircleAlert;
  const Arrow = expanded ? ChevronUp : ChevronDown;
  return <div className={row.delta != null && +row.delta !== 0 ? 'delta-alert' : ''}>
    <button className="live-line" onClick={() => setExpanded(!expanded)} aria-expanded={expanded}>
      <span className="market"><b>{row.coin}</b>
        <span className={ok ? 'gain' : 'caution'}><Icon size={15} />
          {row.status === 'SHORTFALL' ? hedgeStatus(row, true).label : labels[row.status]}</span>
      </span>
      <span><small>Pump.fun · сумма</small><Quantity value={row.sourceSize} coin={row.coin} signed /></span>
      <span><small>Hyper · факт</small><Quantity value={row.hedgeSize} coin={row.coin} signed /></span>
      <span><small>Разница</small><Quantity value={row.delta} coin={row.coin} signed />
        {row.exposure != null && <> · <Amount value={row.exposure} /></>}</span>
      <EntryMargin item={entries} />
      <span className="live-extra">
        {hedge?.leverage && <span>Hyper · {hedge.leverage}× {hedge.mode}</span>}
        <Arrow size={17} />
      </span>
    </button>
    <HedgeLiquidation row={row} />
    {expanded && <div className="live-legs">
      <div className="live-target">
        <span>Для полного баланса <Quantity value={row.target} coin={row.coin} signed /></span>
        {row.offset && <span>На источниках есть встречные позиции. Сверяем чистый объём.</span>}
      </div>
      {row.legs.map(leg => <div key={leg.wallet} className="live-leg">
        <Account name={leg.wallet} full role={leg.hedge ? 'Хедж' : 'Pump.fun'} />
        <span><small>Позиция</small><Quantity value={leg.size} coin={row.coin} signed /></span>
        <span><small>Стоимость позиции</small><Usd value={leg.notionalUsd} /></span>
        <span><small>Плечо и режим</small>{leverageLabel(leg.leverage)} · {leg.mode || '—'}</span>
        <span><small>Занятая маржа</small><Amount value={leg.marginUsed} /></span>
      </div>)}
    </div>}
  </div>;
}

export function LivePositions({ live, frame, saveBoundary, stale }) {
  const snapshot = frame?.live;
  const pending = stale || !live?.fresh || !snapshot;
  const entries = activeCallView(frame?.activeCallMargins, snapshot);
  return <Paper variant="outlined" className="panel live-panel" aria-busy={pending}>
    <div className="live-head">
      <div><h2><Radio size={18} className={pending ? 'subtle' : 'gain'} />Баланс открытых позиций</h2>
        {pending ? <span className="live-loading" role="status">
          <RefreshCw className="spinning" size={14} />{snapshot ? 'Последняя сверка' : 'Загрузка…'}
          {snapshot && <span>{stamp(snapshot.asof)} UTC · данные устарели</span>}
        </span> : <small>Все счета · Основной рынок · {stamp(snapshot.asof)} UTC</small>}
      </div>
      {snapshot && <div className="live-totals">
        <EntryMargin item={entries.total} total />
        <span>Занято на Pump.fun <Amount value={snapshot.pumpMargin} digits={4} min={2} /></span>
        <span>На Hyper <Amount value={snapshot.hedgeMargin} digits={4} min={2} /></span>
      </div>}
    </div>
    {snapshot ? <>
      {snapshot.rows.length ? snapshot.rows.map(row =>
        <Contract key={row.coin} row={row} entries={entries.byCoin.get(row.coin)} />)
        : <div className="no-live">Нет открытых позиций.</div>}
      <Session session={frame.session} asof={frame.asof} saveBoundary={saveBoundary} valid />
    </> : <>
      <div className="no-live">Ждём первую полную сверку всех счетов.</div>
      {live?.rows.map(row => <HedgeLiquidation key={row.coin} row={row} standalone />)}
    </>}
  </Paper>;
}
