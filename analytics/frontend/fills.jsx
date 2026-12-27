import { TableCell as Cell, TableRow as Row } from '@mui/material';
import { Account, Amount, GridTable, Quantity } from './parts.jsx';
import { MarginAfter } from './margin.jsx';
import { stamp } from './format.js';

export function Time({ value, precise = true }) {
  const [date, time] = stamp(value, precise).split(' · ');
  return <time dateTime={new Date(value).toISOString()}>{time}<small>{date} · UTC</small></time>;
}

export function Side({ buy }) {
  return <span className={buy ? 'gain' : 'loss'}>{buy ? 'Покупка' : 'Продажа'}</span>;
}

export function Fills({ rows }) {
  return <GridTable title="Исполнения" columns={['Время UTC', 'Счёт и адрес', 'Сторона',
    '>Объём', '>Цена', '>Плечо', '>Маржа после', '>Комиссия', '>Из неё builder', '>ID ордера']}>
    {rows.map((r, i) => <Row key={r.uid || i}>
      <Cell><Time value={r.time} /></Cell>
      <Cell><Account name={r.wallet} /></Cell><Cell><Side buy={+r.qty > 0} /></Cell>
      <Cell align="right"><Quantity value={Math.abs(+r.qty)} coin={r.coin} />
        {r.shared && <small className="share">из <Quantity value={Math.abs(+r.originalQty)} coin={r.coin} /></small>}
      </Cell>
      <Cell align="right"><Amount value={r.price} digits={10} /></Cell>
      <Cell align="right" title={r.leverageTime
        ? (r.leverageFromAction ? 'Смена плеча ' : 'Снимок ') + stamp(r.leverageTime, true) + ' UTC' : ''}>
        {r.leverage ? (r.historicalEstimate ? '≈ ' : '') + r.leverage + '×' : '—'}</Cell>
      <Cell align="right"><MarginAfter fill={r} detailed showLeverage={false} /></Cell>
      <Cell align="right"><Amount value={r.fee} unit={r.token} digits={8} /></Cell>
      <Cell align="right"><Amount value={r.builder} unit={r.token} digits={8} /></Cell>
      <Cell align="right"><code>{r.oid}</code></Cell>
    </Row>)}
  </GridTable>;
}
