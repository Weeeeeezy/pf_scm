import { useState } from 'react';
import { Alert, Button, Chip, Drawer, IconButton, Paper, Tab, Tabs, TableCell as Cell,
  TableRow as Row, ToggleButton, ToggleButtonGroup } from '@mui/material';
import { ArrowDownLeft, ArrowUpRight, Check, ChevronRight, Download, MoveRight, X } from 'lucide-react';
import { Account, Amount, Empty, GridTable, Pager, PanelHead, Quantity } from './parts.jsx';
import { number, stamp } from './format.js';

const labels = {
  MATCHED: 'Зеркало', UNHEDGED: 'Без хеджа', UNASSIGNED: 'Без связи',
  PARTIAL: 'Частично', AMBIGUOUS: 'Спорно', LATE: 'Позднее закрытие',
};
const titles = { overview: 'Результат по тикерам', mirrors: 'Зеркала по тикерам', other: 'Расхождения по тикерам' };
const journals = { fills: 'Исполнения', orders: 'Ордера', funding: 'Фандинг' };

function Time({ value, precise = true }) {
  const [date, time] = stamp(value, precise).split(' · ');
  return <time dateTime={new Date(value).toISOString()}>{time}<small>{date} · UTC</small></time>;
}

function Side({ buy }) {
  return <span className={buy ? 'gain' : 'loss'}>{buy ? 'Покупка' : 'Продажа'}</span>;
}

function Fills({ rows }) {
  return <GridTable title="Исполнения" columns={['Время UTC', 'Счёт и адрес', 'Сторона',
    '>Объём', '>Цена', '>Плечо ≈', '>Комиссия', '>Из неё builder', '>ID ордера']}>
    {rows.map((r, i) => <Row key={r.uid || i}>
      <Cell><Time value={r.time} /></Cell>
      <Cell><Account name={r.wallet} /></Cell><Cell><Side buy={+r.qty > 0} /></Cell>
      <Cell align="right"><Quantity value={Math.abs(+r.qty)} coin={r.coin} />
        {r.shared && <small className="share">из <Quantity value={Math.abs(+r.originalQty)} coin={r.coin} /></small>}
      </Cell>
      <Cell align="right"><Amount value={r.price} digits={10} /></Cell>
      <Cell align="right" title={r.leverageTime ? 'Снимок ' + stamp(r.leverageTime) + ' UTC' : ''}>
        {r.leverage ? r.leverage + '×' : '—'}</Cell>
      <Cell align="right"><Amount value={r.fee} unit={r.token} digits={8} /></Cell>
      <Cell align="right"><Amount value={r.builder} unit={r.token} digits={8} /></Cell>
      <Cell align="right"><code>{r.oid}</code></Cell>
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
        {p.late && <small className="share caution">Вне окна</small>}</Cell>
    </Row>)}
  </GridTable>;
}

function matchLabel(cycle) {
  if (cycle.status === 'PARTIAL' && +cycle.lateQty) return 'Частично · поздний выход';
  if (cycle.status !== 'MATCHED') return labels[cycle.status];
  if (cycle.offset) return cycle.pairs.length ? 'Хедж и взаимозачёт' : 'Взаимозачёт';
  return cycle.shared ? 'Общий хедж' : labels.MATCHED;
}

function PositionState({ cycle, showMatch = true }) {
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

function Direction({ cycle }) {
  if (cycle.status === 'UNASSIGNED') return null;
  return cycle.side === 'long' ? <small className="gain"><ArrowUpRight size={13} />Лонг</small>
    : <small className="loss"><ArrowDownLeft size={13} />Шорт</small>;
}

function Details({ cycle: c, hedge, close }) {
  const [view, setView] = useState(c.pairs.length ? 'pairs' : 'fills');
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
      <div className="detail-metrics">
        <div><small>Чистый PnL</small><Amount value={c.net} signed /></div>
        <div><small>Оборот</small><Amount value={c.volume} /></div>
        <div><small>Покрытие</small>{number(c.coverage * 100, 2)}%</div>
        <div><small>Комиссии Pump.fun</small><Amount value={c.pumpFees} /></div>
        <div><small>Комиссии хеджа</small><Amount value={c.hedgeFees} /></div>
        <div><small>Фандинг</small><Amount value={c.funding} signed digits={8} /></div>
        {c.source !== hedge && c.pumpMargin && <>
          <div><small>Маржа входов Pump.fun ≈</small><Amount value={c.pumpMargin.entry} /></div>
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
      {paired ? <Pairs cycle={c} /> : <Fills rows={c.legs} />}
    </div>
  </Drawer>;
}

function Position({ cycle: c, showMatch, inspect }) {
  return <Row className="position" hover onClick={inspect}>
    <Cell className="instrument">
      <button type="button" onClick={event => { event.stopPropagation(); inspect(); }}
        aria-label={['Открыть позицию', c.source, c.size, c.coin, stamp(c.start)].join(' ')}>
        <ChevronRight className="caret" size={16} />
        <span><b>{c.coin}</b><Direction cycle={c} /></span>
      </button>
    </Cell>
    <Cell className="owner"><Account name={c.source} /></Cell>
    <Cell className="status-cell"><PositionState cycle={c} showMatch={showMatch} /></Cell>
    <Cell className="position-time">
      <span>{stamp(c.start)}</span><small>{stamp(c.end ?? c.sourceEnd)}</small>
    </Cell>
    <Cell align="right" data-label="Объём"><Quantity value={c.size} coin={c.coin} /></Cell>
    <Cell align="right" className="gross" data-label="До затрат"><Amount value={c.gross} signed /></Cell>
    <Cell align="right" data-label="Комиссии"><Amount value={c.fees} /></Cell>
    <Cell align="right" className="net" data-label="Чистый PnL"><Amount value={c.net} signed />
      {c.estimated && <small className="share">Расчёт по доле</small>}</Cell>
  </Row>;
}

function ContractGroup({ coin, totals, rows, section, inspect, initial }) {
  const [expanded, setExpanded] = useState(initial);
  const [page, setPage] = useState(1);
  const current = Math.min(page, Math.ceil(rows.length / 50) || 1);
  return <section>
    <button className="ticker-head" type="button" onClick={() => setExpanded(!expanded)}
      aria-expanded={expanded} aria-label={'Позиции по ' + coin}>
      <span className="ticker-name"><ChevronRight size={17} /><span><b>{coin}</b>
        <small>Источников · {totals.sources} &nbsp; Позиции · {totals.cycles}</small></span></span>
      <span><small>Исполнений</small>{totals.count}</span>
      <span><small>Комиссии</small><Amount value={totals.fees} /></span>
      <span><small>Фандинг</small><Amount value={totals.funding} signed digits={8} /></span>
      <span><small>Чистый PnL</small><Amount value={totals.net} signed /></span>
    </button>
    {expanded && <>
      {totals.estimated && <div className="ticker-note">
        Доли общего результата по адресам рассчитаны по объёмам.
        {totals.offset && ' Взаимозачёт между счетами не увеличивает оборот.'}
      </div>}
      <GridTable title={titles[section] + ' · ' + coin} className="position-list"
        columns={['Контракт', 'Счёт и адрес', 'Статус', 'Вход / выход · UTC', '>Объём', '>До затрат', '>Комиссии', '>Чистый PnL']}>
        {rows.slice((current - 1) * 50, current * 50).map(c =>
          <Position key={c.id} cycle={c} showMatch={section !== 'mirrors'} inspect={() => inspect(c.id)} />)}
      </GridTable>
      <Pager page={current} count={rows.length} setPage={setPage} />
    </>}
  </section>;
}

export function Positions({ section, data }) {
  const [filter, setFilter] = useState('all');
  const [selected, setSelected] = useState(null);
  const rows = data.cycles.filter(c => section === 'overview' || (c.status === 'MATCHED') === (section === 'mirrors'));
  const visible = filter === 'all' ? rows : rows.filter(c =>
    c.status !== 'UNASSIGNED' && (c.end == null) === (filter === 'open'));
  const active = visible.find(c => c.id === selected);
  const contracts = data.contracts.filter(market => market[section][filter]);
  const byCoin = new Map(contracts.map(market => [market.coin, []]));
  for (const row of visible) byCoin.get(row.coin)?.push(row);
  return <Paper variant="outlined" className="panel positions">
    <PanelHead title={titles[section]} count={contracts.length}>
      <ToggleButtonGroup size="small" value={filter} exclusive aria-label="Статус позиции"
        onChange={(_, next) => { if (next) { setFilter(next); setSelected(null); } }}>
        <ToggleButton value="all">Все</ToggleButton>
        <ToggleButton value="open">Открытые</ToggleButton>
        <ToggleButton value="closed">Закрытые</ToggleButton>
      </ToggleButtonGroup>
    </PanelHead>
    {contracts.length ? contracts.map((market, i) => <ContractGroup key={filter + '/' + market.coin}
      coin={market.coin} section={section} totals={market[section][filter]} rows={byCoin.get(market.coin)}
      initial={i === 0} inspect={setSelected} />) : <Empty>По выбранным условиям позиций нет</Empty>}
    {active && <Details cycle={active} hedge={data.hedge} close={() => setSelected(null)} />}
  </Paper>;
}

export function Wallets({ data }) {
  const open = data.wallets.flatMap(w => Object.entries(w.positions).map(([coin, qty]) => ({ name: w.name, coin, qty })));
  return <>
    <Paper className="panel" variant="outlined">
      <PanelHead title="По счетам" count={data.wallets.length}><small>С учётом открытых позиций</small></PanelHead>
      <GridTable title="Итоги по счетам" className="wallet-list" columns={['Счёт и адрес', '>Исполнений',
        '>Оборот', '>Комиссии', '>Из них builder', '>Фандинг', '>До затрат', '>Чистый PnL']}>
        {data.wallets.map(w => <Row key={w.address}>
          <Cell><Account name={w.name} full role={w.hedge ? 'Хедж' : 'Pump.fun'} /></Cell>
          <Cell align="right" data-label="Исполнений">{w.count}</Cell>
          <Cell align="right" data-label="Оборот"><Amount value={w.volume} digits={2} min={2} /></Cell>
          <Cell align="right" data-label="Комиссии"><Amount value={w.fees} /></Cell>
          <Cell align="right" data-label="Из них builder"><Amount value={w.builder} /></Cell>
          <Cell align="right" data-label="Фандинг"><Amount value={w.funding} signed digits={8} /></Cell>
          <Cell align="right" data-label="До затрат"><Amount value={w.gross} signed /></Cell>
          <Cell align="right" data-label="Чистый PnL"><Amount value={w.net} signed /></Cell>
        </Row>)}
      </GridTable>
    </Paper>
    {!!data.comparison?.length && <Paper className="panel" variant="outlined">
      <PanelHead title="Сверка закрытых контрактов"><small>Только при нулевом остатке на каждом счёте</small></PanelHead>
      <GridTable title="Сверка закрытых контрактов" columns={['Контракт', '>Исполнений',
        '>PnL по сделкам', '>По полю closedPnl', '>Разница']}>
        {data.comparison.map(row => <Row key={row.coin}>
          <Cell><b>{row.coin}</b></Cell><Cell align="right">{row.count}</Cell>
          <Cell align="right"><Amount value={row.tradeNet} signed /></Cell>
          <Cell align="right"><Amount value={row.closedNet} signed /></Cell>
          <Cell align="right"><Amount value={row.difference} signed digits={8} /></Cell>
        </Row>)}
      </GridTable>
      <div className="ticker-note">В обоих расчётах учтены комиссии и фандинг. Основной итог берём по ценам исполнений.
        На сумму closedPnl может влиять округление средней цены входа.</div>
    </Paper>}
    <Paper className="panel" variant="outlined">
      <PanelHead title="Остатки по выбранным позициям"><small>Единая цена для обеих сторон</small></PanelHead>
      {open.length ? <GridTable title="Открытые остатки" columns={['Счёт и адрес', '>Остаток', '>Цена оценки']}>
        {open.map(r => <Row key={r.name + '/' + r.coin}>
          <Cell><Account name={r.name} /></Cell>
          <Cell align="right"><Quantity value={r.qty} coin={r.coin} signed /></Cell>
          <Cell align="right"><Amount value={data.marks[r.coin]} digits={10} /></Cell>
        </Row>)}
      </GridTable> : <Empty>Открытых позиций нет</Empty>}
    </Paper>
  </>;
}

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
