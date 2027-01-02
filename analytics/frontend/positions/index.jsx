import { useState } from 'react';
import { Paper, TableCell as Cell, TableRow as Row, ToggleButton, ToggleButtonGroup } from '@mui/material';
import { ChevronRight } from 'lucide-react';
import { Account, Amount, Empty, GridTable, Pager, PanelHead, Quantity, useRowPage } from '../parts.jsx';
import { MarginAfter } from '../margin.jsx';
import { stamp } from '../format.js';
import { Direction, OpenSize, PositionState } from './state.jsx';
import { Details } from './details.jsx';
import { isReconciled, lastIncrease, positionView } from './view.js';

const title = 'Результат по тикерам';

function Position({ cycle: c, inspect }) {
  return <Row className="position" hover onClick={inspect}>
    <Cell className="instrument">
      <button type="button" onClick={event => { event.stopPropagation(); inspect(); }}
        aria-label={['Открыть позицию', c.source, c.coin, stamp(c.start)].join(' ')}>
        <ChevronRight className="caret" size={16} />
        <span><b>{c.coin}</b><Direction cycle={c} /></span>
      </button>
    </Cell>
    <Cell className="owner"><Account name={c.source} />
      {c.called && <small className="call-flag">По коллу</small>}</Cell>
    <Cell className="status-cell"><PositionState cycle={c} /></Cell>
    <Cell className="position-time">
      <span>{stamp(c.start)}</span><small>{stamp(c.sourceEnd ?? c.end)}</small>
    </Cell>
    <Cell align="right" data-label="Открыто сейчас" className="open-size">
      <OpenSize cycle={c} />
    </Cell>
    <Cell align="right" data-label="Объём входа"><Quantity value={c.size} coin={c.coin} /></Cell>
    <Cell align="right" data-label="Маржа после входа">
      <MarginAfter fill={lastIncrease(c)} />
    </Cell>
    <Cell align="right" className="gross" data-label="До затрат"><Amount value={c.gross} signed /></Cell>
    <Cell align="right" data-label="Комиссии"><Amount value={c.fees} /></Cell>
    <Cell align="right" className="net" data-label="Чистый PnL"><Amount value={c.net} signed />
      {c.estimated && <small className="share">Расчёт по доле</small>}</Cell>
  </Row>;
}

function ContractGroup({ coin, totals, rows, inspect, initial }) {
  const [expanded, setExpanded] = useState(initial);
  const { pageRows, pager } = useRowPage(expanded ? rows : []);
  const reconciled = rows.filter(isReconciled).length;
  return <section>
    <button className="ticker-head" type="button" onClick={() => setExpanded(!expanded)}
      aria-expanded={expanded} aria-label={'Позиции по ' + coin}>
      <span className="ticker-name"><ChevronRight size={17} /><span><b>{coin}</b>
        <small>Источников · {totals.sources} &nbsp; Позиции · {totals.cycles}</small>
        {reconciled > 0 && <small className="caution">Ручная сверка · {reconciled}</small>}</span></span>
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
      <GridTable title={title + ' · ' + coin} className="position-list"
        columns={['Контракт', 'Счёт и адрес', 'Статус', 'Вход / выход · UTC', '>Открыто сейчас',
          '>Объём входа', '>Маржа после входа', '>До затрат', '>Комиссии', '>Чистый PnL']}>
        {pageRows.map(c =>
          <Position key={c.id} cycle={c} inspect={() => inspect(c.id)} />)}
      </GridTable>
      <Pager {...pager} />
    </>}
  </section>;
}

export function Positions({ data, live, notice }) {
  const [filter, setFilter] = useState('open');
  const [selected, setSelected] = useState(null);
  const { groups, active } = positionView(data, 'overview', filter, selected, live);
  return <Paper variant="outlined" className="panel positions">
    <PanelHead title={title} count={groups.length}>
      <ToggleButtonGroup size="small" value={filter} exclusive aria-label="Статус позиции"
        onChange={(_, next) => { if (next) { setFilter(next); setSelected(null); } }}>
        <ToggleButton value="all">Все</ToggleButton>
        <ToggleButton value="open">Открытые</ToggleButton>
        <ToggleButton value="closed">Закрытые</ToggleButton>
      </ToggleButtonGroup>
    </PanelHead>
    {groups.length ? groups.map((group, i) => <ContractGroup key={filter + '/' + group.coin}
      {...group} initial={i === 0} inspect={setSelected} />) :
      <Empty>По выбранным условиям позиций нет</Empty>}
    {active && <Details cycle={active} hedge={data.hedge} close={() => setSelected(null)}
      notice={notice} asof={data.asof} />}
  </Paper>;
}
