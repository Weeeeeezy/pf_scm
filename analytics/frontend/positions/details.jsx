import { useState } from 'react';
import { Alert, AlertTitle, Drawer, IconButton, Tab, Tabs, TableCell as Cell, TableRow as Row } from '@mui/material';
import { MoveRight, X } from 'lucide-react';
import { Account, Amount, GridTable, Quantity } from '../parts.jsx';
import { Fills, Time } from '../fills.jsx';
import { MarginAfter } from '../margin.jsx';
import { number, stamp } from '../format.js';
import { Direction, OpenSize, PositionState } from './state.jsx';
import { lastIncrease, lateCloseQty, lateEntries, pairLabel, reconciliation } from './view.js';

function Reconciliation({ cycle, review }) {
  const { received, forwarded, peers, trades } = review;
  const previous = cycle.previousCorrection;
  const quantity = value => <Quantity value={value} coin={cycle.coin} />;
  return <Alert severity="info">
    <AlertTitle>Ручная сверка после сбоя</AlertTitle>
    {cycle.status === 'RECONCILED' && 'Весь объём учтён. '}
    {cycle.status === 'PARTIAL' && 'Часть объёма осталась без хеджа. '}
    Хедж восстановили за пределами окна сопоставления.
    {received > 0 && <div><b>Перенос хеджа.</b> Из предыдущей позиции {cycle.source} сохранили долю {quantity(received)}.</div>}
    {previous && <div><b>Корректировка предыдущей позиции.</b>{' '}
      Hyper {+previous.qty < 0 ? 'продал' : 'купил'} {quantity(Math.abs(+previous.qty))} по цене{' '}
      <Amount value={previous.price} digits={10} /> · {stamp(previous.time)} UTC.
      Исполнение и комиссия учтены в предыдущей позиции.</div>}
    {forwarded > 0 && <div><b>Перенос хеджа.</b> В следующую позицию {cycle.source} перенесли долю {quantity(forwarded)}.</div>}
    {peers.map(([peer, qty]) => <div key={peer}><b>Взаимозачёт.</b> Встречные объёмы {cycle.source} и {peer} покрыли {quantity(qty)}.</div>)}
    {(received > 0 || forwarded > 0 || peers.length > 0) && <div>Это расчётные операции. Они не добавляют сделок, оборота или комиссий на Hyper.</div>}
    {trades.map((pair, i) => <div key={i}><b>Исполнение на Hyper.</b>{' '}
      {pair.side === 'buy' ? 'Продажа' : 'Покупка'} {quantity(pair.qty)} по цене <Amount value={pair.hedgePx} digits={10} />{' '}
      для выравнивания остатка · {stamp(pair.hedgeTime)} UTC.</div>)}
  </Alert>;
}

function Offsets({ cycle }) {
  const manual = cycle.offsets.some(offset => offset.manual);
  const columns = manual
    ? ['Время UTC', 'Операция', 'Счёт', '>Объём', '>Цена расчёта']
    : ['Время UTC', 'Встречный счёт', '>Взаимозачёт', '>Цена расчёта'];
  return <GridTable title={manual ? 'Распределение хеджа' : 'Взаимозачёт'} columns={columns}>
    {cycle.offsets.map((o, i) => <Row key={i}>
      <Cell><Time value={o.time} /></Cell>
      {manual && <Cell>{o.carry ? 'Перенос хеджа' : 'Взаимозачёт'}
        {o.manual && <small className="share caution">Ручная сверка</small>}</Cell>}
      <Cell><Account name={o.peer} /></Cell>
      <Cell align="right"><Quantity value={Math.abs(+o.qty)} coin={cycle.coin} /></Cell>
      <Cell align="right"><Amount value={o.price} digits={10} /></Cell>
    </Row>)}
  </GridTable>;
}

function Pairs({ cycle }) {
  return <GridTable title="Сопоставления" columns={['Время входа / выхода', '>Объём Pump.fun',
    '>Цена Pump.fun', '>Цена хеджа', '>Время хеджа', '>Задержка']}>
    {cycle.pairs.map((p, i) => <Row key={i}>
      <Cell><Time value={p.time} /></Cell>
      <Cell align="right"><Quantity value={(p.side === 'buy' ? 1 : -1) * p.qty} coin={cycle.coin} signed />
        {p.shared && <small className="share">Доля из <Quantity value={Math.abs(+p.originalQty)} coin={cycle.coin} /></small>}
      </Cell>
      <Cell align="right"><Amount value={p.sourcePx} digits={10} /></Cell>
      <Cell align="right"><Amount value={p.hedgePx} digits={10} /></Cell>
      <Cell align="right"><Time value={p.hedgeTime} /></Cell>
      <Cell align="right"><Amount value={p.lag / 1000} digits={3} unit="с" />
        {p.late && <small className="share caution">{pairLabel(p)}</small>}</Cell>
    </Row>)}
  </GridTable>;
}

export function Details({ cycle: c, hedge, close, notice, asof }) {
  const [view, setView] = useState(c.pairs.length ? 'pairs' : 'fills');
  const last = lastIncrease(c);
  const paired = view === 'pairs' && c.pairs.length > 0;
  const review = reconciliation(c);
  const entry = lateEntries(c);
  const exitQty = lateCloseQty(c);
  return <Drawer anchor="right" open onClose={close} className="details"
    slotProps={{ paper: { role: 'dialog', 'aria-label': 'Детали позиции' } }}>
    <div className="detail-title">
      <h2>{c.coin} <Direction cycle={c} /></h2>
      <PositionState cycle={c} detailed />
      <IconButton aria-label="Закрыть" onClick={close}><X size={20} /></IconButton>
    </div>
    {notice && <div className="position-notice" role="status">{notice} · Журнал на {stamp(asof)} UTC</div>}
    <div className="detail-content">
      <div className="detail-period">
        <span>Вход · {stamp(c.start, true)} UTC</span>
        {c.sourceEnd != null && <span>Выход источника · {stamp(c.sourceEnd, true)} UTC</span>}
        {c.end != null && c.end !== c.sourceEnd && <span>Закрытие пары · {stamp(c.end, true)} UTC</span>}
      </div>
      {c.status !== 'UNASSIGNED' && <div className="detail-metrics detail-sizes">
        <div><small>Открыто сейчас по цене оценки</small><OpenSize cycle={c} /></div>
        <div><small>Объём входа с доборами</small><Quantity value={c.size} coin={c.coin} /></div>
      </div>}
      {c.currentHedge?.delta != null && <Alert severity="warning">
        Остаток по всем счетам вместе · <Quantity value={c.currentHedge.delta} coin={c.coin} signed />.
        На Hyper одна общая позиция по тикеру.
      </Alert>}
      {c.sourceEnd != null && c.end == null && <Alert severity="info">
        Позиция источника закрыта. В истории на неё приходится доля хеджа{' '}
        <Quantity value={c.positions[c.coin]} coin={c.coin} signed />.
        Фактический остаток по тикеру показан в сверке открытых позиций.
      </Alert>}
      <div className="address-pair">
        <Account name={c.source} role={c.source === hedge ? 'Хедж' : 'Pump.fun'} full />
        {c.pairs.length > 0 && <><MoveRight size={20} className="subtle" /><Account name={hedge} role="Хедж" full /></>}
      </div>
      {review && <Reconciliation cycle={c} review={review} />}
      {entry && <Alert severity="warning">
        <AlertTitle>Поздний вход</AlertTitle>
        Hyper покрыл <Quantity value={entry.qty} coin={c.coin} /> за пределами окна сопоставления.
        Максимальная задержка · <Amount value={entry.lag / 1000} digits={3} unit="с" />.
        Исполнения и комиссии учтены.
      </Alert>}
      {+exitQty > 0 && <Alert severity="warning">
        <AlertTitle>Поздний выход</AlertTitle>
        Hyper закрыл остаток за пределами окна сопоставления. На эту позицию приходится{' '}
        <Quantity value={exitQty} coin={c.coin} /> по ранее открытому хеджу. Затраты вошли в общий итог.
      </Alert>}
      {c.estimated && <Alert severity="info">
        Результат по адресу расчётный. {c.shared && 'Объём и комиссия общего исполнения Hyper поделены пропорционально. '}
        {c.offset && !review && 'Встречные объёмы учтены по цене более позднего исполнения Pump.fun. '}
        {!c.shared && !c.offset && !+c.lateQty && 'Общий фандинг распределён по открытым объёмам. '}
        В истории сохранены исходные записи биржи.
      </Alert>}
      {c.offsets.length > 0 && <Offsets cycle={c} />}
      {last && <div className="margin-observation">
        <div>
          <b>Маржа позиции после последнего входа или добора</b>
          <small>{last.marginKind === 'actual'
            ? <>Снимок биржи · {stamp(last.marginTime, true)} UTC · {last.marginMode || '—'} · цена оценки <Amount value={last.marginMark} digits={10} /></>
            : last.marginKind === 'estimated' ? 'Снимка биржи нет. Расчёт по размеру позиции, цене исполнения и плечу.'
              : 'Нет подходящего снимка и данных о плече.'}</small>
        </div>
        <MarginAfter fill={last} detailed />
      </div>}
      <div className="detail-metrics">
        <div><small>Чистый PnL</small><Amount value={c.net} signed /></div>
        <div><small>Оборот</small><Amount value={c.volume} /></div>
        <div><small>Покрытие</small>{number(c.coverage * 100, 2)}%</div>
        <div><small>Комиссии Pump.fun</small><Amount value={c.pumpFees} /></div>
        <div><small>Комиссии хеджа</small><Amount value={c.hedgeFees} /></div>
        <div><small>Фандинг</small><Amount value={c.funding} signed digits={8} /></div>
        {c.source !== hedge && c.pumpMargin && <>
          <div><small>Входы по цене исполнения ≈</small><Amount value={c.pumpMargin.entry} /></div>
          <div><small>С выходами ≈</small><Amount value={c.pumpMargin.turnover} /></div>
          <div><small>Плечо Pump.fun ≈</small>
            {[...new Set(c.legs.filter(f => f.wallet === c.source && f.leverage).map(f => f.leverage + '×'))].join(', ') || '—'}
          </div>
        </>}
      </div>
      {!!c.pumpMargin?.historical && <Alert severity="info">
        Плечо для ранних исполнений взято из первого доступного снимка. Маржа рассчитана ориентировочно.
      </Alert>}
      {c.incomplete && <Alert severity="warning">Есть пробел в данных. Полный PnL пока недоступен.</Alert>}
      {c.status === 'AMBIGUOUS' && <Alert severity="warning">Не удалось однозначно связать хедж с этой позицией.</Alert>}
      <Tabs value={paired ? 'pairs' : 'fills'} onChange={(_, key) => setView(key)} aria-label="Подробности">
        {c.pairs.length > 0 && <Tab value="pairs" label={'Сопоставления · ' + c.pairs.length} />}
        <Tab value="fills" label={'Все исполнения · ' + c.legs.length} />
      </Tabs>
      {paired ? <Pairs cycle={c} /> : <>
        <small>Маржа после исполнения относится ко всей оставшейся позиции на счёте. Значения по строкам не суммируются.</small>
        <Fills rows={c.legs} />
      </>}
    </div>
  </Drawer>;
}
