import { useState } from 'react';
import { Paper, TableCell as Cell, TableRow as Row, ToggleButton, ToggleButtonGroup } from '@mui/material';
import { ChevronRight } from 'lucide-react';
import { Account, Amount, Empty, GridTable, Pager, PanelHead, Quantity, useRowPage } from './parts.jsx';
import { CallTotal, MarginValue } from './margin.jsx';
import { Time } from './fills.jsx';
import { leverageLabel, stamp } from './format.js';
import { callView, leaderLabel } from './call-view.js';

const title = 'Маржа тейлеров по коллам';
const columns = ['Колл', 'Коллер', 'Период · UTC', '>Тейлеры', '>По направлению', '>Против колла', '>Всего'];

function CallEntries({ rows, title }) {
  const { pageRows, pager } = useRowPage(rows);
  return <>
    <GridTable title={title} columns={['Время UTC', 'Счёт и адрес', 'Направление',
      'Действие', '>Объём', '>Цена', '>Плечо', '>Вклад в маржу']}>
      {pageRows.map(r =>
        <Row key={r.id}>
          <Cell><Time value={r.time} /></Cell>
          <Cell><Account name={r.source} /></Cell>
          <Cell><span className={+r.qty > 0 ? 'gain' : 'loss'}>{+r.qty > 0 ? 'Лонг' : 'Шорт'}</span>
            <small className="share">{r.opposite ? 'Против колла' : 'По направлению'}</small>
          </Cell>
          <Cell>{r.addition ? 'Добор' : 'Вход'}</Cell>
          <Cell align="right"><Quantity value={Math.abs(+r.qty)} coin={r.coin} /></Cell>
          <Cell align="right"><Amount value={r.price} digits={10} /></Cell>
          <Cell align="right">{leverageLabel(r.leverage, r.historicalEstimate)}</Cell>
          <Cell align="right"><MarginValue value={r.margin} kind={r.basis} detailed
            hint={r.basis === 'actual' ? 'Снимок биржи · ' + stamp(r.marginTime, true) + ' UTC'
              : r.basis === 'estimated' ? 'Прирост объёма × цена исполнения / плечо' : 'Нет данных о плече'} /></Cell>
        </Row>)}
    </GridTable>
    <Pager {...pager} />
  </>;
}

function Volumes({ item }) {
  return <>
    <Cell align="right" data-label="По направлению"><CallTotal item={item.same} /></Cell>
    <Cell align="right" data-label="Против колла"><CallTotal item={item.opposite} /></Cell>
    <Cell align="right" data-label="Всего" className="signal-value">
      <CallTotal item={item} />
      {item.missing > 0 && <small className="share caution">Без плеча · {item.missing}</small>}
    </Cell>
  </>;
}

function Signal({ item, rows }) {
  const [expanded, setExpanded] = useState(false);
  const label = [item.coin, item.leader, stamp(item.start, true)].join(' · ');
  const long = item.side === 'long';
  const toggle = item.fills ? () => setExpanded(!expanded) : undefined;
  const contract = <span><b>{item.coin}</b>
    <small className={long ? 'gain' : 'loss'}>{long ? 'Лонг' : 'Шорт'}</small></span>;
  return <>
    <Row className={'signal-row' + (expanded ? ' expanded' : '')} hover={!!toggle} onClick={toggle}>
      <Cell>{toggle ? <button type="button" className="signal-toggle" aria-expanded={expanded}
        aria-label={'Тейлеры · ' + label} onClick={e => { e.stopPropagation(); toggle(); }}>
        <ChevronRight size={16} />{contract}
      </button> : <div className="signal-empty">{contract}</div>}</Cell>
      <Cell><Account name={item.leader} /></Cell>
      <Cell className="signal-time" title={stamp(item.start, true) + ' UTC'}>{stamp(item.start)}
        <small>{item.end == null ? 'Открыт' : stamp(item.end)}</small>
      </Cell>
      <Cell align="right" data-label="Тейлеры">{item.wallets.length}</Cell>
      <Volumes item={item} />
    </Row>
    {expanded && <>
      {item.wallets.map(wallet => <Row key={wallet.name} className="signal-wallet">
        <Cell colSpan={3}><Account name={wallet.name} /></Cell>
        <Cell align="right"><small>Исполнений · {wallet.fills}</small></Cell>
        <Volumes item={wallet} />
      </Row>)}
      <Row className="signal-details"><Cell colSpan={columns.length}>
        <details>
          <summary>Входы и доборы · {rows.length}</summary>
          <CallEntries title={'Исполнения · ' + label} rows={rows} />
        </details>
      </Cell></Row>
    </>}
  </>;
}

export function Calls({ calls }) {
  const [selected, setSelected] = useState('');
  const { summary, leader, signals, entries, activeCount } = callView(calls, selected);
  const { pageRows, pager } = useRowPage(signals);
  return <Paper variant="outlined" className="panel call-volumes" id="call-volumes" tabIndex={-1}>
    <PanelHead title={title} count={signals.length}>
      {calls.groups.length > 1 && <ToggleButtonGroup exclusive size="small" aria-label="Коллер"
        value={leader} onChange={(_, name) => {
          if (name != null) { setSelected(name); pager.setPage(1); }
        }}>
        <ToggleButton value="">Все</ToggleButton>
        {calls.groups.map(group => <ToggleButton key={group.leader} value={group.leader}>
          {leaderLabel(group)}
        </ToggleButton>)}
      </ToggleButtonGroup>}
    </PanelHead>
    {signals.length ? <>
      <GridTable title={title} className="signal-list" columns={columns}>
        {pageRows.map(item => <Signal key={item.signal} item={item} rows={entries.get(item.signal)} />)}
        <Row className="signal-total">
          <Cell colSpan={3}><b>Итого</b><small>Исполнений · {summary.fills}</small></Cell>
          <Cell align="right" data-label="Тейлеры">{activeCount}</Cell>
          <Volumes item={summary} />
        </Row>
      </GridTable>
      <Pager {...pager} />
      <div className="ticker-note">Суммируем входы и доборы своих тейлеров в обе стороны, пока открыт колл.
        Выходы исключены. Знак ≈ означает, что часть маржи рассчитана по плечу.</div>
    </> : <Empty>По выбранным условиям нет коллов с участием этих счетов.</Empty>}
  </Paper>;
}
