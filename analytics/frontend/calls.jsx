import { useState } from 'react';
import { Alert, Paper, TableCell as Cell, TableRow as Row, ToggleButton, ToggleButtonGroup } from '@mui/material';
import { Calculator, CircleCheck, Layers, RadioTower } from 'lucide-react';
import { Account, Amount, Empty, GridTable, Pager, PAGE_SIZE, PanelHead, Quantity } from './parts.jsx';
import { Metric, Results } from './summary.jsx';
import { CallTotal, MarginValue } from './margin.jsx';
import { Time } from './fills.jsx';
import { stamp } from './format.js';
import { callView } from './call-view.js';

function CallEntries({ rows, title }) {
  const [page, setPage] = useState(1);
  const current = Math.min(page, Math.ceil(rows.length / PAGE_SIZE) || 1);
  return <>
    <GridTable title={title} columns={['Время UTC', 'Счёт и адрес', 'Коллер и позиция',
      'Действие', '>Объём', '>Цена', '>Плечо', '>Вклад в маржу']}>
      {rows.slice((current - 1) * PAGE_SIZE, current * PAGE_SIZE).map(r =>
        <Row key={r.id}>
          <Cell><Time value={r.time} /></Cell>
          <Cell><Account name={r.source} /></Cell>
          <Cell><b>{r.leader} · {r.coin}</b> <span className={+r.qty > 0 ? 'gain' : 'loss'}>{+r.qty > 0 ? 'Лонг' : 'Шорт'}</span>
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
        <h2>Сверка Tail Vol. · {calls.leader}</h2>
        <small>Счетов · {accountCount}</small>
      </div>
      <div className="tail-value">
        <small>Маржа группы</small>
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

function CallGroup({ group }) {
  return <Paper variant="outlined" className="panel call-group">
    <Account name={group.leader} full role="Коллер" />
    {group.followers.length > 0 && <div className="call-followers">
      <small>Тейлеры</small>
      {group.followers.map(name => <span key={name}>{name}</span>)}
    </div>}
    {group.wallets.length ? <div className="call-stats">
      <div><small>Маржа входов</small><b><CallTotal item={group} /></b></div>
      <div><small>Входы и доборы</small><b>{group.fills}</b></div>
      <div><small>Комиссии</small><b><Amount value={group.callPositions.fees} /></b></div>
      <div><small>Чистый PnL</small><b><Amount value={group.callPositions.net} signed /></b></div>
    </div> : <small>{group.followers.length
      ? 'Выбранный источник не входит в эту группу тейлеров.'
      : 'За коллером пока не закреплены тейлеры.'}</small>}
  </Paper>;
}

export function Calls({ calls, totals, leader, onLeaderChange }) {
  if (!calls?.groups.length) return <Empty>Задайте группы коллеров и тейлеров в настройках аналитики.</Empty>;
  const view = callView(calls, totals, leader);
  const { groups, summary, rows, wallets } = view;
  return <>
    <div className="call-info">
      {calls.groups.length > 1 && <ToggleButtonGroup exclusive size="small" aria-label="Коллер"
        value={summary === calls ? '' : summary.leader}
        onChange={(_, name) => { if (name !== null) onLeaderChange(name); }}>
        <ToggleButton value="">Все</ToggleButton>
        {calls.groups.map(group => <ToggleButton key={group.leader} value={group.leader}>
          {group.leader}
        </ToggleButton>)}
      </ToggleButtonGroup>}
      <p>Считаем входы и доборы тейлера по тому же тикеру и в ту же сторону,
        пока открыта позиция его коллера. В исполнениях нет метки колла.
        Комиссии и PnL учитывают позицию целиком с долей хеджа.</p>
    </div>
    <div className="call-groups">
      {groups.map(group => <CallGroup key={group.leader} group={group} />)}
    </div>
    <div className="metrics call-metrics">
      <Metric icon={RadioTower} title="Маржа тейлеров" value={<CallTotal item={summary} />}>
        Без выходов · Коллов с входами {summary.signals}
      </Metric>
      <Metric icon={Layers} title="Позиции" value={summary.positions}>
        Активных счетов · {wallets.filter(w => w.fills > 0).length} &nbsp; Исполнений · {summary.fills}
      </Metric>
      <Metric icon={CircleCheck} title="По снимкам биржи"
        value={<Amount value={summary.actual} digits={2} min={2} />}>Входов · {summary.actualCount}</Metric>
      <Metric icon={Calculator} title="По расчёту"
        value={<Amount value={summary.estimated} digits={2} min={2} />}>Исполнений · {summary.estimatedCount}</Metric>
    </div>
    {summary.missing > 0 && <Alert severity="warning">Для части исполнений нет плеча или снимка.
      Полная сумма недоступна. Пропущено · {summary.missing}</Alert>}
    {summary.fills > 0 && <Results totals={view.totals} calls />}
    {groups.map(group => <TailComparison key={group.leader} calls={group} />)}
    {wallets.length > 0 && <Paper variant="outlined" className="panel">
        <PanelHead title="Маржа по счетам" count={wallets.length} />
        <GridTable title="Вклад счетов в коллы" columns={['Тейлер и адрес', 'Коллер', '>Позиции', '>Исполнения',
          '>Факт', '>Расчёт', '>Маржа входов']}>
          {wallets.map(w => <Row key={w.name}>
            <Cell><Account name={w.name} full /></Cell><Cell>{w.leader}</Cell>
            <Cell align="right">{w.positions}</Cell>
            <Cell align="right">{w.fills}</Cell>
            <Cell align="right"><Amount value={w.actual} /></Cell>
            <Cell align="right"><Amount value={w.estimated} /></Cell>
            <Cell align="right"><b><CallTotal item={w} /></b></Cell>
          </Row>)}
        </GridTable>
        <div className="ticker-note">При открытии с нуля берём маржу из ближайшего подходящего снимка.
          Для доборов и входов без снимка считаем только прирост объёма по цене исполнения и плечу.
          Комиссии и PnL в обзоре включают все наши счета.</div>
      </Paper>}
    {!rows.length ? <Empty>По выбранным условиям у наших счетов нет входов по коллам.</Empty> :
      <Paper variant="outlined" className="panel">
        <PanelHead title="Входы и доборы" count={rows.length}><small>Время в UTC</small></PanelHead>
        <CallEntries key={leader} title="Исполнения по коллам" rows={rows} />
      </Paper>}
  </>;
}
