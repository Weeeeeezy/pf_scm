import { useState } from 'react';
import { Button, Dialog, DialogContent, DialogTitle, IconButton, Paper,
  TableCell as Cell, TableRow as Row } from '@mui/material';
import { ArrowDownToLine, ChevronRight, ExternalLink, X } from 'lucide-react';
import { Amount, GridTable, Pager, useRowPage } from './parts.jsx';
import { number, shorten, stamp } from './format.js';

const utcDate = time => new Date(time).toLocaleDateString('ru-RU', { timeZone: 'UTC' });

function Checked({ data }) {
  if (!data.through) return <small className="caution">Ждём сверку</small>;
  return <small className={data.partial ? 'caution' : ''}>
    {data.partial ? 'Данные устарели' : 'Проверено'} · {stamp(data.through)} UTC
  </small>;
}

export function DepositSummary({ deposits, onOpen }) {
  const { amount, start, accounts, count } = deposits;
  return <Paper variant="outlined" className="panel deposit-summary">
    <div>
      <h2><ArrowDownToLine size={17} />Внешние депозиты</h2>
      <Amount value={amount} digits={2} min={2} />
    </div>
    <div className="deposit-period">
      <span>С {utcDate(start)} · Счетов {accounts.length}{count != null && ' · Пополнений ' + count}</span>
      <Checked data={deposits} />
    </div>
    <Button size="small" endIcon={<ChevronRight size={16} />} onClick={() => onOpen('')}
      aria-haspopup="dialog">Все пополнения</Button>
  </Paper>;
}

export function DepositCell({ account, onOpen }) {
  return <Cell className="wallet-deposit" align="right" data-label="Депозиты, USDC">
    {!account ? <small>Не учтён</small> : account.netAmount == null ? <small>Сверяем…</small> :
      <button type="button" className={account.partial ? 'caution' : ''}
        aria-label={'Депозиты ' + account.name} aria-haspopup="dialog"
        title={'Внешние депозиты · ' + number(account.amount, 8, false, 2) + ' USDC'}
        onClick={e => { e.stopPropagation(); onOpen(account.name); }}>
        <span>{number(account.netAmount, 2, false, 2)}</span>
        {+account.transferDelta !== 0 && <small>Переводы {number(account.transferDelta, 2, true)}</small>}
      </button>}
  </Cell>;
}

function Transfers({ rows, internal = false, account }) {
  const { pageRows, pager } = useRowPage(rows);
  const label = internal ? 'Откуда → куда' : 'Счёт';
  const title = internal ? 'Внутренние переводы' : 'Внешние депозиты';
  if (!rows.length) return <p>Подтверждённых пополнений пока нет.</p>;
  return <>
    <h3>{title}</h3>
    <GridTable title={title} columns={['Время UTC', label, 'Сеть', '>Сумма, USDC', 'Транзакция']}>
      {pageRows.map(({ name, time, tx, chain, amount, sender, recipient }) => {
        const solana = chain === 'solana';
        const url = solana ? 'https://solscan.io/tx/' : 'https://app.hyperliquid.xyz/explorer/tx/';
        const signed = internal && !!account;
        const value = signed && sender === account.name ? -amount : amount;
        return <Row key={[recipient || name, chain, tx, time].join('/')}>
          <Cell data-label="Время UTC">{utcDate(time)} · {stamp(time).slice(-8)}</Cell>
          <Cell data-label={label}>{internal ? sender + ' → ' + recipient : name}</Cell>
          <Cell data-label="Сеть">{solana ? 'Solana' : 'Hyperliquid'}</Cell>
          <Cell data-label="Сумма, USDC" align="right">{number(value, 8, signed, 2)}</Cell>
          <Cell data-label="Транзакция">
            <a className="deposit-link" href={url + encodeURIComponent(tx)} title={tx} target="_blank" rel="noreferrer">
              {shorten(tx)} <ExternalLink size={13} />
            </a>
          </Cell>
        </Row>;
      })}
    </GridTable>
    <Pager {...pager} />
  </>;
}

export function DepositDialog({ deposits, picked, onClose }) {
  const [name, setName] = useState(picked);
  const account = deposits.accounts.find(a => a.name === name);
  const data = account || deposits;
  const transfers = (deposits.transfers || []).filter(t => !account || t.sender === name || t.recipient === name);
  const external = (account ? [account] : deposits.accounts)
    .flatMap(a => a.rows.map(row => ({ ...row, name: a.name }))).sort((a, b) => b.time - a.time);
  return <Dialog open onClose={onClose} fullWidth maxWidth="md" className="risk-dialog"
    aria-labelledby="deposits-title">
    <DialogTitle className="risk-heading" id="deposits-title">
      Депозиты и переводы
      <IconButton aria-label="Закрыть" onClick={onClose}><X size={20} /></IconButton>
    </DialogTitle>
    <DialogContent className="risk-content">
      <div className="risk-heading expense-filter">
        <h3 className="deposit-total"><Amount value={account ? account.netAmount : data.amount} digits={8} min={2} />
          {account && transfers.length > 0 && <small>С учётом переводов</small>}
          {data.count != null && <small>Пополнений {data.count}</small>}
        </h3>
        <select aria-label="Депозиты по счёту" value={account?.name || ''} onChange={e => setName(e.target.value)}>
          <option value="">Все учтённые счета</option>
          {deposits.accounts.map(a => <option key={a.name}>{a.name}</option>)}
        </select>
      </div>
      <div className="risk-heading risk-asof">
        <span>Начало учёта · {utcDate(deposits.start)} · {stamp(deposits.start).slice(-8)} UTC</span>
        <Checked data={data} />
      </div>
      {account && transfers.length > 0 && <p>Внешние депозиты <Amount value={account.amount} digits={8} min={2} />
        {' · '}Переводы <Amount value={account.transferDelta} digits={8} min={2} signed /></p>}
      <p>Переводы между учтёнными счетами меняют сумму по каждому счёту. Общий итог включает только
        внешние пополнения от 0,01 USDC без вычета выводов. Комиссии учитываются в расходах.</p>
      {transfers.length > 0 && <Transfers key={'moves/' + name} rows={transfers} internal account={account} />}
      <Transfers key={'external/' + name} rows={external} />
    </DialogContent>
  </Dialog>;
}
