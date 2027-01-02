import { Button, Paper, Tab, Tabs, TableCell as Cell, TableRow as Row } from '@mui/material';
import { Download } from 'lucide-react';
import { Account, Amount, Empty, GridTable, Pager, Quantity } from './parts.jsx';
import { Fills, Side, Time } from './fills.jsx';
import { leverageLabel } from './format.js';
import { journals } from './snapshots.js';

function Events({ rows, kind }) {
  if (kind === 'fills') return <Fills rows={rows} />;
  if (kind === 'margins') return <GridTable title="Снимки маржи"
    columns={['Время UTC', 'Счёт и адрес', '>Позиция', '>Цена оценки', '>Плечо', 'Режим', '>Маржа биржи']}>
    {rows.map(r => <Row key={[r.wallet, r.time, r.coin].join('/')}>
      <Cell><Time value={r.time} /></Cell><Cell><Account name={r.wallet} /></Cell>
      <Cell align="right"><Quantity value={r.size} coin={r.coin} signed /></Cell>
      <Cell align="right"><Amount value={r.mark} digits={10} /></Cell>
      <Cell align="right">{leverageLabel(r.leverage)}</Cell>
      <Cell>{r.mode || '—'}</Cell>
      <Cell align="right"><Amount value={r.marginUsed} digits={8} /></Cell>
    </Row>)}
  </GridTable>;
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

export function Ledger({ data, url, kind, requestedKind, setKind, page, setPage, changed, disconnected }) {
  const { count, rows, amounts } = data;
  return <Paper variant="outlined" className="panel journal">
    <div className="journal-head">
      <Tabs variant="scrollable" scrollButtons="auto" value={requestedKind} aria-label="Вид истории" onChange={(_, key) => setKind(key)}>
        {Object.entries(journals).map(([key, title]) => <Tab key={key} value={key} label={title} />)}
      </Tabs>
      <div><small>Записей · {count}</small>
        <Button size="small" variant="outlined" startIcon={<Download size={15} />}
          disabled={changed || disconnected} href={url + '&export=true'} download>Скачать CSV</Button></div>
    </div>
    {kind === 'margins' && <div className="ticker-note">
      Фактическая маржа всей позиции по снимкам биржи. Один и тот же остаток может наблюдаться несколько раз.
    </div>}
    {kind === 'fills' && count > 0 && <div className="journal-sums">
      <span>Оборот <Amount value={amounts.volume} /></span>
      <span>Комиссии <Amount value={amounts.fee} /></span>
      <span>Из них builder fee <Amount value={amounts.builder} /></span>
    </div>}
    {kind === 'funding' && count > 0 && <div className="journal-sums">
      <span>Суммарный фандинг <Amount value={amounts.funding} signed digits={8} /></span>
    </div>}
    {count ? <Events rows={rows} kind={kind} /> : <Empty>За выбранный период записей нет</Empty>}
    <Pager count={count} page={page} setPage={setPage} disabled={changed} />
  </Paper>;
}
