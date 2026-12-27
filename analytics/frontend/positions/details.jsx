import { useState } from 'react';
import { Alert, Drawer, IconButton, Tab, Tabs, TableCell as Cell, TableRow as Row } from '@mui/material';
import { MoveRight, X } from 'lucide-react';
import { Account, Amount, GridTable, Quantity } from '../parts.jsx';
import { Fills, Time } from '../fills.jsx';
import { MarginAfter } from '../margin.jsx';
import { number, stamp } from '../format.js';
import { Direction, PositionState } from './state.jsx';
import { lastIncrease } from './view.js';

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
        {p.late && <small className="share caution">{p.manual ? 'Связано вручную · вне окна' : 'Вне окна'}</small>}</Cell>
    </Row>)}
  </GridTable>;
}

export function Details({ cycle: c, hedge, close }) {
  const [view, setView] = useState(c.pairs.length ? 'pairs' : 'fills');
  const last = lastIncrease(c);
  const paired = view === 'pairs' && c.pairs.length > 0;
  return <Drawer anchor="right" open onClose={close} className="details"
    slotProps={{ paper: { role: 'dialog', 'aria-label': 'Детали позиции' } }}>
    <div className="detail-title">
      <h2>{c.coin} <Direction cycle={c} /></h2>
      <PositionState cycle={c} />
      <IconButton aria-label="Закрыть" onClick={close}><X size={20} /></IconButton>
    </div>
    <div className="detail-content">
      <div className="detail-period">
        <span>Вход · {stamp(c.start, true)} UTC</span>
        {c.sourceEnd != null && <span>Выход источника · {stamp(c.sourceEnd, true)} UTC</span>}
        {c.end != null && c.end !== c.sourceEnd && <span>Закрытие пары · {stamp(c.end, true)} UTC</span>}
      </div>
      {c.sourceEnd && !c.end && <Alert severity="warning">
        Источник закрыл позицию. В сопоставленных исполнениях остался хедж{' '}
        <Quantity value={c.positions[c.coin]} coin={c.coin} signed />.
        Проверьте фактический остаток в сверке открытых позиций.
      </Alert>}
      <div className="address-pair">
        <Account name={c.source} role={c.source === hedge ? 'Хедж' : 'Pump.fun'} full />
        {c.pairs.length > 0 && <><MoveRight size={20} className="subtle" /><Account name={hedge} role="Хедж" full /></>}
      </div>
      {+c.lateQty > 0 && <Alert severity="warning">
        Hyper закрыл остаток за пределами окна сопоставления. На эту позицию приходится{' '}
        <Quantity value={c.lateQty} coin={c.coin} /> по ранее открытому хеджу. Затраты вошли в общий итог.
        Позиция исключена из своевременных зеркал.
      </Alert>}
      {c.estimated && <Alert severity="info">
        Результат по адресу расчётный. {c.shared && 'Объём и комиссия общего исполнения Hyper поделены пропорционально. '}
        {c.offset && 'Встречные объёмы учтены по цене более позднего исполнения Pump.fun. '}
        {!c.shared && !c.offset && !+c.lateQty && 'Общий фандинг распределён по открытым объёмам. '}
        В истории сохранены исходные записи биржи.
      </Alert>}
      {c.offsets.length > 0 && <GridTable title="Взаимозачёт" columns={['Время UTC', 'Встречный счёт', '>Взаимозачёт', '>Цена расчёта']}>
        {c.offsets.map((o, i) => <Row key={i}>
          <Cell><Time value={o.time} /></Cell><Cell><Account name={o.peer} /></Cell>
          <Cell align="right"><Quantity value={Math.abs(+o.qty)} coin={c.coin} /></Cell>
          <Cell align="right"><Amount value={o.price} digits={10} /></Cell>
        </Row>)}
      </GridTable>}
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
