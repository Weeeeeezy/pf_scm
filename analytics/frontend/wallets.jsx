import { Paper, TableCell as Cell, TableRow as Row, Tooltip } from '@mui/material';
import { ShieldCheck } from 'lucide-react';
import { Account, Amount, GridTable, PanelHead, Usd } from './parts.jsx';
import { number, stamp } from './format.js';
import { usedPercent, walletView } from './balances.js';

function Funds({ value }) {
  return <Amount value={value} digits={2} min={2} />;
}

function Usage({ account }) {
  const ratio = usedPercent(account.balance, account.margin);
  if (ratio == null) return <span className="subtle">—</span>;
  return <span className="balance-usage">
    <span className="usage-track" aria-hidden="true"><i style={{ width: Math.min(100, ratio) + '%' }} /></span>
    {number(ratio, 1)}%
  </span>;
}

function HedgeCard({ account, notional }) {
  return <Paper variant="outlined" className="panel hedge-funds">
    <div className="hedge-title">
      <h2><ShieldCheck size={19} />Хедж на {account.name}</h2>
      <Usage account={account} />
    </div>
    <div className="hedge-money">
      <div><small>Весь баланс</small><Funds value={account.balance} /></div>
      <div><small>Маржа в хедже</small><Funds value={account.margin} /></div>
    </div>
    <div className="hedge-notional">
      <span>Стоимость открытых позиций</span><Usd value={notional} />
    </div>
  </Paper>;
}

function BalanceRow({ account, total = false }) {
  return <Row className={total ? 'balance-total' : account.hedge ? 'balance-hedge' : ''}>
    <Cell>{total ? 'Итого' : <Account name={account.name} />}</Cell>
    <Cell align="right" data-label="Баланс"><Funds value={account.balance} /></Cell>
    <Cell align="right" data-label="Маржа"><Funds value={account.margin} /></Cell>
    <Cell align="right" data-label="Занято"><Usage account={account} /></Cell>
  </Row>;
}

const timeLabel = time => time ? stamp(time).slice(-8) : '—';

export function Wallets({ live, sources, hedge, children }) {
  const { rows, total, hyper, notional, balanceTime, marginTime } = walletView(live, sources, hedge);
  return <div className="funds-grid">
    <Paper className="panel funds" variant="outlined">
      <PanelHead title="Балансы счетов" count={rows.length}>
        <Tooltip title="Время самого раннего снимка по всем счетам. Фильтры отчёта на балансы и текущую маржу не влияют.">
          <small>Баланс · {timeLabel(balanceTime)} &nbsp; Маржа · {timeLabel(marginTime)} UTC</small>
        </Tooltip>
      </PanelHead>
      <GridTable title="Балансы и занятая маржа" className="funds-list"
        columns={['Счёт и адрес', '>Баланс', '>Маржа в позициях', '>Доля баланса']}>
        {rows.map(account => <BalanceRow key={account.name} account={account} />)}
        <BalanceRow account={total} total />
      </GridTable>
      {(total.balance == null || total.margin == null) && <div className="ticker-note">
        Прочерк означает, что свежих данных пока нет. Итог по каждой колонке появится, когда данные будут по всем счетам.
      </div>}
    </Paper>
    <div className="funds-side">
      <HedgeCard account={hyper} notional={notional} />
      {children}
    </div>
  </div>;
}
