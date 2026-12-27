import { Paper, TableCell as Cell, TableRow as Row } from '@mui/material';
import { Account, Amount, Empty, GridTable, PanelHead, Quantity } from './parts.jsx';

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
