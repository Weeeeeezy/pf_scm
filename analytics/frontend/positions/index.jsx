import { useState } from 'react';
import { Paper, TableCell as Cell, TableRow as Row, ToggleButton, ToggleButtonGroup } from '@mui/material';
import { ChevronRight } from 'lucide-react';
import { Account, Amount, Empty, GridTable, Pager, PanelHead, Quantity, useRowPage } from '../parts.jsx';
import { MarginAfter } from '../margin.jsx';
import { stamp } from '../format.js';
import { Direction, PositionState } from './state.jsx';
import { Details } from './details.jsx';
import { lastIncrease, positionView } from './view.js';

const titles = { overview: 'Результат по тикерам', mirrors: 'Зеркала по тикерам', other: 'Расхождения по тикерам' };

function Position({ cycle: c, showMatch, inspect }) {
  return <Row className="position" hover onClick={inspect}>
    <Cell className="instrument">
      <button type="button" onClick={event => { event.stopPropagation(); inspect(); }}
        aria-label={['Открыть позицию', c.source, c.size, c.coin, stamp(c.start)].join(' ')}>
        <ChevronRight className="caret" size={16} />
        <span><b>{c.coin}</b><Direction cycle={c} /></span>
      </button>
    </Cell>
    <Cell className="owner"><Account name={c.source} />
      {c.called && <small className="call-flag">По коллу</small>}</Cell>
    <Cell className="status-cell"><PositionState cycle={c} showMatch={showMatch} /></Cell>
    <Cell className="position-time">
      <span>{stamp(c.start)}</span><small>{stamp(c.end ?? c.sourceEnd)}</small>
    </Cell>
    <Cell align="right" data-label="Объём"><Quantity value={c.size} coin={c.coin} /></Cell>
    <Cell align="right" data-label="Маржа после входа">
      <MarginAfter fill={lastIncrease(c)} />
    </Cell>
    <Cell align="right" className="gross" data-label="До затрат"><Amount value={c.gross} signed /></Cell>
    <Cell align="right" data-label="Комиссии"><Amount value={c.fees} /></Cell>
    <Cell align="right" className="net" data-label="Чистый PnL"><Amount value={c.net} signed />
      {c.estimated && <small className="share">Расчёт по доле</small>}</Cell>
  </Row>;
}

function ContractGroup({ coin, totals, rows, section, inspect, initial }) {
  const [expanded, setExpanded] = useState(initial);
  const { pageRows, pager } = useRowPage(expanded ? rows : []);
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
        columns={['Контракт', 'Счёт и адрес', 'Статус', 'Вход / выход · UTC', '>Объём', '>Маржа после входа', '>До затрат', '>Комиссии', '>Чистый PnL']}>
        {pageRows.map(c =>
          <Position key={c.id} cycle={c} showMatch={section !== 'mirrors'} inspect={() => inspect(c.id)} />)}
      </GridTable>
      <Pager {...pager} />
    </>}
  </section>;
}

export function Positions({ section, data }) {
  const [filter, setFilter] = useState('all');
  const [selected, setSelected] = useState(null);
  const { groups, active } = positionView(data, section, filter, selected);
  return <Paper variant="outlined" className="panel positions">
    <PanelHead title={titles[section]} count={groups.length}>
      <ToggleButtonGroup size="small" value={filter} exclusive aria-label="Статус позиции"
        onChange={(_, next) => { if (next) { setFilter(next); setSelected(null); } }}>
        <ToggleButton value="all">Все</ToggleButton>
        <ToggleButton value="open">Открытые</ToggleButton>
        <ToggleButton value="closed">Закрытые</ToggleButton>
      </ToggleButtonGroup>
    </PanelHead>
    {groups.length ? groups.map((group, i) => <ContractGroup key={filter + '/' + group.coin}
      {...group} section={section} initial={i === 0} inspect={setSelected} />) :
      <Empty>По выбранным условиям позиций нет</Empty>}
    {active && <Details cycle={active} hedge={data.hedge} close={() => setSelected(null)} />}
  </Paper>;
}
