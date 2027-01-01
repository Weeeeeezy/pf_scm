import { useState } from 'react';
import { Dialog, DialogContent, DialogTitle, IconButton, TableCell as Cell, TableRow as Row } from '@mui/material';
import { ChevronRight, X } from 'lucide-react';
import { Account, Amount, GridTable, Pager, useRowPage } from './parts.jsx';
import { number, shorten, stamp } from './format.js';

function Receipt({ row }) {
  const hash = row.tx.split('/')[0];
  const name = row.kind === 'gas' ? 'Газ · ' + row.symbol :
    row.kind === 'transfer' ? 'Перевод' : row.kind === 'withdraw' ? 'Вывод' :
    row.outgoing ? 'Hyper → SOL' : 'SOL → Hyper';
  return <Row>
    <Cell>{stamp(row.time)}</Cell>
    <Cell>{row.name}</Cell>
    <Cell>{name}
      {row.kind === 'gas' && <small>{number(row.amount, 12)} {row.symbol}</small>}
    </Cell>
    <Cell align="right">{number(row.sent)}</Cell>
    <Cell align="right">{number(row.received)}</Cell>
    <Cell align="right">{row.usdc == null ? <span className="caution">{row.kind === 'pending' ? 'Нет пары' : 'Нет курса'}</span> :
      <>{row.price && '≈ '}{number(row.usdc, 8)}{+row.activation > 0 && <small>из них {number(row.activation)} за активацию</small>}</>}
    </Cell>
    <Cell>
      <code title={hash}>{row.chain === 'solana' ? 'SOL' : row.chain === 'evm' ? 'EVM' : 'HL'} {shorten(hash)}</code>
      {row.signature && <code title={row.signature}>SOL {shorten(row.signature)}</code>}
    </Cell>
  </Row>;
}

function Receipts({ rows }) {
  const { pageRows, pager } = useRowPage(rows);
  if (!rows.length) return <p>За этот период записей нет.</p>;
  return <>
    <GridTable title="Операции сети" columns={['Время UTC', 'Счёт', 'Операция', '>Ушло', '>Пришло', '>Затраты', 'Транзакции']}>
      {pageRows.map(r => <Receipt key={[r.chain, r.tx, r.kind, r.name].join('/')} row={r} />)}
    </GridTable>
    <Pager {...pager} />
  </>;
}

function NetworkDetails({ expenses: e, totals }) {
  const [picked, setPicked] = useState('');
  const wallet = e.accounts.some(a => a.name === picked) ? picked : '';
  const rows = wallet ? e.rows.filter(r => r.name === wallet) : e.rows;
  return <>
    <div className="risk-heading risk-asof">
      <span>Сбор с {stamp(e.start).slice(0, 5)} · Суммы в USDC</span>
      <span>{e.through ? 'Сверка по ' + stamp(e.through) + ' UTC' : 'Сверяем расходы'}</span>
    </div>
    <div className="risk-stats">
      <div><small>Торговые комиссии</small><Amount value={totals.fees} /></div>
      <div><small>Бридж, газ и переводы</small><Amount value={e.total} /></div>
      <div><small>Все комиссии</small><Amount value={e.totalFees} /></div>
    </div>
    {e.partial && <div className="caution">Данные неполные. В итог вошли только подтверждённые расходы.
      {e.pending > 0 && ' Без пары или курса · ' + e.pending}</div>}
    <p>Сверено переводов через Pump Bridge · {e.matched}. Разница между списанием и зачислением уже включает
      активацию на <Amount value={e.activation} />. Газ учитывается только у плательщика.
      Пересчёт SOL и HYPE в USDC приблизительный.</p>
    <p>Торговые комиссии уже включают builder fee <Amount value={totals.builder} />. Фандинг считается отдельно.
      Сетевые затраты отбираются по дате операции, без привязки к тикеру.</p>
    {e.skipped.length > 0 && <p>Сетевые расходы отключены для {e.skipped.join(', ')}.</p>}
    <h3>Сетевые расходы по счетам</h3>
    <GridTable title="Сетевые расходы по счетам" columns={['Счёт', '>Сверено', '>Бридж', '>Газ', '>Переводы', '>Выводы', '>Итого']}>
      {e.accounts.map(a => <Row key={a.name} selected={a.name === wallet}>
        <Cell><Account name={a.name} />
          {a.solana && <code title={a.solana}>SOL {shorten(a.solana)}</code>}
          {a.issues.map(issue => <small key={issue} className="caution">{issue}</small>)}
        </Cell>
        <Cell align="right">{a.matched}{a.pending > 0 && <small className="caution">Ожидают · {a.pending}</small>}</Cell>
        {['bridge','gas','transfer','withdraw','total'].map(k =>
          <Cell key={k} align="right">{number(a[k], 8)}</Cell>)}
      </Row>)}
    </GridTable>
    <div className="risk-heading expense-filter">
      <h3>Операции · {rows.length}</h3>
      <select aria-label="Сеть по счёту" value={wallet} onChange={event => setPicked(event.target.value)}>
        <option value="">Все счета</option>
        {e.accounts.map(a => <option key={a.name}>{a.name}</option>)}
      </select>
    </div>
    <Receipts key={wallet} rows={rows} />
  </>;
}

export function NetworkCosts({ expenses, totals, children }) {
  const [open, setOpen] = useState(false);
  return <>
    <div className="fees-card network-costs">
      {children}
      <button type="button" aria-haspopup="dialog" aria-label="Бридж, газ и переводы" onClick={() => setOpen(true)}>
        <ChevronRight size={17} />
      </button>
    </div>
    <Dialog open={open} onClose={() => setOpen(false)} fullWidth maxWidth="md" className="risk-dialog"
      aria-labelledby="expenses-title">
      <DialogTitle className="risk-heading" id="expenses-title">
        Бридж, газ и переводы
        <IconButton aria-label="Закрыть" onClick={() => setOpen(false)}><X size={20} /></IconButton>
      </DialogTitle>
      <DialogContent className="risk-content expense-detail">
        <NetworkDetails expenses={expenses} totals={totals} />
      </DialogContent>
    </Dialog>
  </>;
}
