import { Button, Paper, Tab, Tabs, TableCell as Cell, TableRow as Row } from '@mui/material';
import { Download } from 'lucide-react';
import { Account, Amount, Empty, GridTable, Pager, Quantity } from './parts.jsx';
import { Fills, Side, Time } from './fills.jsx';

const journals = { fills: 'Исполнения', orders: 'Ордера', funding: 'Фандинг' };

function Events({ rows, kind }) {
  if (kind === 'fills') return <Fills rows={rows} />;
  if (kind === 'funding') return <GridTable title="Фандинг"
    columns={['Время UTC', 'Счёт и адрес', '>Позиция', '>Фандинг']}>
    {rows.map((r, i) => <Row key={i}>
      <Cell><Time value={r.time} precise={false} /></Cell><Cell><Account name={r.wallet} /></Cell>
      <Cell align="right"><Quantity value={r.size} coin={r.coin} signed /></Cell>
      <Cell align="right"><Amount value={r.amount} signed digits={8} /></Cell>
    </Row>)}
  </GridTable>;
  return <GridTable title="Статусы ордеров"
    columns={['Время UTC', 'Счёт и адрес', 'ID ордера', 'Тип', 'Сторона', '>Объём', 'Статус']}>
    {rows.map((r, i) => <Row key={i}>
      <Cell><Time value={r.time} /></Cell><Cell><Account name={r.wallet} /></Cell>
      <Cell><code>{r.oid}</code></Cell><Cell>{r.kind}</Cell>
      <Cell><Side buy={r.side === 'B'} /></Cell><Cell align="right"><Quantity value={r.size} coin={r.coin} /></Cell>
      <Cell>{r.status}</Cell>
    </Row>)}
  </GridTable>;
}

export function Ledger({ data, url, kind, setKind, page, setPage }) {
  const { count, rows, amounts } = data;
  return <Paper variant="outlined" className="panel journal">
    <div className="journal-head">
      <Tabs value={kind} aria-label="Вид истории" onChange={(_, key) => setKind(key)}>
        {Object.entries(journals).map(([key, title]) => <Tab key={key} value={key} label={title} />)}
      </Tabs>
      <div><small>Записей · {count}</small>
        <Button size="small" variant="outlined" startIcon={<Download size={15} />}
          href={url + '&export=true'} download>Скачать CSV</Button></div>
    </div>
    {kind === 'fills' && count > 0 && <div className="journal-sums">
      <span>Оборот <Amount value={amounts.volume} /></span>
      <span>Комиссии <Amount value={amounts.fee} /></span>
      <span>Из них builder fee <Amount value={amounts.builder} /></span>
    </div>}
    {kind === 'funding' && count > 0 && <div className="journal-sums">
      <span>Суммарный фандинг <Amount value={amounts.funding} signed digits={8} /></span>
    </div>}
    {count ? <Events rows={rows} kind={kind} /> : <Empty>За выбранный период записей нет</Empty>}
    <Pager count={count} page={page} setPage={setPage} />
  </Paper>;
}
