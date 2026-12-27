import { useState } from 'react';
import { Alert, Paper, TableCell as Cell, TableRow as Row } from '@mui/material';
import { Calculator, CircleCheck, Layers, RadioTower } from 'lucide-react';
import { Account, Amount, Empty, GridTable, Pager, PAGE_SIZE, PanelHead, Quantity } from './parts.jsx';
import { Metric, Results } from './summary.jsx';
import { CallTotal, MarginValue } from './margin.jsx';
import { Time } from './fills.jsx';
import { stamp } from './format.js';

function CallEntries({ rows, title }) {
  const [page, setPage] = useState(1);
  const current = Math.min(page, Math.ceil(rows.length / PAGE_SIZE) || 1);
  return <>
    <GridTable title={title} columns={['Время UTC', 'Счёт и адрес', 'Позиция лидера',
      'Действие', '>Объём', '>Цена', '>Плечо', '>Вклад в маржу']}>
      {rows.slice((current - 1) * PAGE_SIZE, current * PAGE_SIZE).map(r =>
        <Row key={r.id}>
          <Cell><Time value={r.time} /></Cell>
          <Cell><Account name={r.source} /></Cell>
          <Cell><b>{r.coin}</b> <span className={+r.qty > 0 ? 'gain' : 'loss'}>{+r.qty > 0 ? 'Лонг' : 'Шорт'}</span>
            <small className="share">{stamp(r.leaderStart)} — {r.leaderEnd ? stamp(r.leaderEnd) : 'открыта'}</small>
          </Cell>
          <Cell>{r.addition ? 'Добор' : 'Вход'}</Cell>
          <Cell align="right"><Quantity value={Math.abs(+r.qty)} coin={r.coin} /></Cell>
          <Cell align="right"><Amount value={r.price} digits={10} /></Cell>
          <Cell align="right">{r.leverage ? (r.historicalEstimate ? '≈ ' : '') + r.leverage + '×' : '—'}</Cell>
          <Cell align="right"><MarginValue value={r.margin} kind={r.basis} detailed
            hint={r.basis === 'actual' ? 'Снимок биржи · ' + stamp(r.marginTime, true) + ' UTC'
              : r.basis === 'estimated' ? 'Прирост объёма × цена исполнения / плечо' : 'Нет данных о плече'} /></Cell>
        </Row>)}
    </GridTable>
    <Pager page={current} count={rows.length} setPage={setPage} />
  </>;
}

function TailComparison({ calls }) {
  const comparison = calls.comparison;
  if (!comparison) return null;
  const { wallets, rows, accountCount, stale, missing } = comparison;
  return <Paper variant="outlined" className="panel">
    <div className="tail-summary">
      <div className="tail-heading">
        <h2>Сверка Tail Vol.</h2>
        <small>Счетов · {accountCount}</small>
      </div>
      <div className="tail-value">
        <small>Наша маржа</small>
        <b><CallTotal item={calls} /></b>
      </div>
      <div className="tail-wallets">
        {wallets.map(w => <div key={w.name}>
          <Account name={w.name} full role="Внешний счёт" />
          <div className="tail-value">
            <small>Вклад в сверку</small>
            <b>{stale.includes(w.name) ? '—' : <CallTotal item={w} />}</b>
          </div>
        </div>)}
      </div>
      <div className="tail-value tail-total">
        <small>Итого для сверки</small>
        <b>{stale.length || missing ? '—' : <CallTotal item={comparison} />}</b>
      </div>
    </div>
    {(stale.length > 0 || missing > 0) && <Alert severity="warning">
      {stale.length > 0 && <>Нет актуальных данных по счетам {stale.join(', ')}. </>}
      {missing > 0 && <>Исполнений без данных для расчёта маржи · {missing}. </>}
      Полный итог сверки недоступен.
    </Alert>}
    <div className="ticker-note">
      Внешние счета участвуют только в сверке Tail Vol. Их сделки не влияют на нашу маржу, PnL, комиссии и хедж.
    </div>
    {rows.length > 0 && <details className="tail-details">
      <summary>Внешние исполнения · {rows.length}</summary>
      <CallEntries title="Внешние исполнения для сверки Tail Vol." rows={rows} />
    </details>}
  </Paper>;
}

export function Calls({ calls, totals, sources }) {
  if (!calls) return <Empty>Для отчёта по коллам задайте call_leader в настройках аналитики.</Empty>;
  const followers = sources.filter(name => name !== calls.leader && !calls.excluded.includes(name));
  return <>
    <div className="call-info">
      <Account name={calls.leader} full role="Лидер" />
      <p>Учитываем входы и доборы {followers.join(', ') || 'выбранных счетов'} по тому же тикеру
        и в ту же сторону, пока открыта позиция лидера. В исполнениях нет метки колла.
        Показатель Tail Vol. в Pump.fun может включать других участников.</p>
    </div>
    <div className="metrics call-metrics">
      <Metric icon={RadioTower} title="Маржа наших входов" value={<CallTotal item={calls} />}>
        Без выходов · Коллов с входами {calls.signals}
      </Metric>
      <Metric icon={Layers} title="Позиции" value={calls.positions}>
        Счетов · {calls.wallets.length} &nbsp; Исполнений · {calls.fills}
      </Metric>
      <Metric icon={CircleCheck} title="По снимкам биржи"
        value={<Amount value={calls.actual} digits={2} min={2} />}>Входов · {calls.actualCount}</Metric>
      <Metric icon={Calculator} title="По расчёту"
        value={<Amount value={calls.estimated} digits={2} min={2} />}>Исполнений · {calls.estimatedCount}</Metric>
    </div>
    {calls.missing > 0 && <Alert severity="warning">Для части исполнений нет плеча или снимка.
      Полная сумма недоступна. Пропущено · {calls.missing}</Alert>}
    {calls.fills > 0 && <Results totals={totals} calls />}
    <TailComparison calls={calls} />
    {!calls.fills ? <Empty>По выбранным условиям у наших счетов нет входов по коллу.</Empty> : <>
      <Paper variant="outlined" className="panel">
        <PanelHead title="Маржа по счетам" count={calls.wallets.length} />
        <GridTable title="Вклад счетов в коллы" columns={['Счёт и адрес', '>Позиции', '>Исполнения',
          '>Факт', '>Расчёт', '>Маржа входов']}>
          {calls.wallets.map(w => <Row key={w.name}>
            <Cell><Account name={w.name} full /></Cell><Cell align="right">{w.positions}</Cell>
            <Cell align="right">{w.fills}</Cell>
            <Cell align="right"><Amount value={w.actual} /></Cell>
            <Cell align="right"><Amount value={w.estimated} /></Cell>
            <Cell align="right"><b><CallTotal item={w} /></b></Cell>
          </Row>)}
        </GridTable>
        <div className="ticker-note">При открытии с нуля берём маржу из ближайшего подходящего снимка.
          Для доборов и входов без снимка считаем только прирост объёма по цене исполнения и плечу.
          Комиссии и PnL в обзоре включают все наши счета.</div>
      </Paper>
      <Paper variant="outlined" className="panel">
        <PanelHead title="Входы и доборы" count={calls.rows.length}><small>Время в UTC</small></PanelHead>
        <CallEntries title="Исполнения по коллам" rows={calls.rows} />
      </Paper>
    </>}
  </>;
}
