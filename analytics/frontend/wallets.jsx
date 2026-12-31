import { Paper, TableCell as Cell, TableRow as Row, Tooltip } from '@mui/material';
import { CircleAlert, CircleCheck, Clock3, ShieldCheck } from 'lucide-react';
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

function CurrentPosition({ position }) {
  const { coin, size, usd, hedge } = position;
  const long = +size > 0;
  const Icon = hedge.tone === 'gain' ? CircleCheck : hedge.tone === 'caution' ? CircleAlert : Clock3;
  return <div className="wallet-position">
    <div>
      <b>{coin}</b> <span className={long ? 'gain' : 'loss'}>{long ? 'Лонг' : 'Шорт'}</span>
      <small>{number(Math.abs(+size), 10)} · <Usd value={usd} /></small>
    </div>
    <div className={'wallet-check ' + hedge.tone}>
      <Icon size={14} />
      <div>{hedge.label}
        {hedge.delta != null && <small>Остаток {number(hedge.delta, 10, true)} {coin}</small>}
      </div>
    </div>
  </div>;
}

function CurrentPositions({ positions }) {
  if (!positions) return <small>Нет свежих данных</small>;
  if (!positions.length) return <small>Нет открытых позиций</small>;
  return positions.map(position => <CurrentPosition key={position.coin} position={position} />);
}

function BalanceRow({ account, total = false }) {
  return <Row className={total ? 'balance-total' : account.hedge ? 'balance-hedge' : ''}>
    <Cell colSpan={total ? 2 : 1}>{total ? 'Итого' : <Account name={account.name} />}</Cell>
    {!total && <Cell className="wallet-positions"><CurrentPositions positions={account.positions} /></Cell>}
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
      <PanelHead title="Счета и позиции" count={rows.length}>
        <Tooltip title="Время самого раннего снимка по всем счетам. Фильтры отчёта на балансы и текущую маржу не влияют.">
          <small>Баланс · {timeLabel(balanceTime)} &nbsp; Маржа · {timeLabel(marginTime)} UTC</small>
        </Tooltip>
      </PanelHead>
      <GridTable title="Счета, позиции и хедж" className="funds-list"
        columns={['Счёт и адрес', 'Позиции и хедж по тикеру', '>Баланс', '>Маржа', '>Занято']}>
        {rows.map(account => <BalanceRow key={account.name} account={account} />)}
        <BalanceRow account={total} total />
      </GridTable>
      <div className="ticker-note">Хедж общий по тикеру. Разница показана по всем счетам вместе.
        Встречные позиции на Pump.fun учитываются в зачёте.</div>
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
