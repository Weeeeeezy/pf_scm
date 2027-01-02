import { createContext, useContext, useState } from 'react';
import { Alert, Button, Dialog, DialogContent, DialogTitle, DialogActions, IconButton,
  Pagination, Snackbar, Table, TableBody, TableCell, TableContainer, TableHead, TableRow,
  Tooltip } from '@mui/material';
import { Check, Copy, Inbox } from 'lucide-react';
import { number, shorten, tone } from './format.js';

const Accounts = createContext(null);

export function AccountsProvider({ addresses, children }) {
  const [notice, setNotice] = useState('');
  const [manual, setManual] = useState('');
  async function copy(name) {
    const address = addresses[name];
    try {
      await navigator.clipboard.writeText(address);
      setNotice(name);
    } catch {
      setManual(address);
    }
  }
  return <Accounts.Provider value={{ addresses, copy }}>
    {children}
    <Snackbar key={notice} open={!!notice} autoHideDuration={2200}
      onClose={() => setNotice('')} anchorOrigin={{ vertical: 'bottom', horizontal: 'center' }}>
      <Alert severity="success" icon={<Check size={18} />}>Адрес {notice} скопирован</Alert>
    </Snackbar>
    <Dialog open={!!manual} onClose={() => setManual('')}>
      <DialogTitle>Скопируйте адрес вручную</DialogTitle>
      <DialogContent><code className="manual-address">{manual}</code></DialogContent>
      <DialogActions><Button onClick={() => setManual('')}>Закрыть</Button></DialogActions>
    </Dialog>
  </Accounts.Provider>;
}

export function Account({ name, full = false, role }) {
  const { addresses, copy } = useContext(Accounts);
  const address = addresses[name];
  return <div className={'account' + (full ? ' full' : '')}>
    <div className="identity"><b>{name}</b>
      {address && <Tooltip arrow title={'Скопировать ' + address}>
        <IconButton size="small" aria-label={'Скопировать адрес ' + name}
          onClick={e => { e.stopPropagation(); copy(name); }}><Copy size={13} /></IconButton>
      </Tooltip>}
      {role && <span className="role">{role}</span>}
    </div>
    {address && <code title={address}>
      <span className="long-address">{address}</span>
      {!full && <span className="short-address">{shorten(address)}</span>}
    </code>}
  </div>;
}

// The collector admits only USDC perpetuals. Quantities must specify the base token.
export function Amount({ value, unit = 'USDC', signed = false, digits = 6, min = 0 }) {
  const text = number(value, digits, signed, min);
  return <span className="amount"><span className={signed ? tone(value) : ''}>{text}</span>
    {text !== '—' && unit && <span className="unit"> {unit}</span>}
  </span>;
}

export function Quantity({ value, coin, signed = false }) {
  return <Amount value={value} digits={10} unit={coin} signed={signed} />;
}

export function Usd({ value }) {
  if (+value > 0 && +value < 0.01) return <span className="amount">&lt; 0,01<span className="unit"> USD</span></span>;
  return <Amount value={value} unit="USD" digits={2} min={2} />;
}

export function Empty({ children = 'За этот период данных нет' }) {
  return <div className="empty"><Inbox size={24} strokeWidth={1.6} />{children}</div>;
}

export function PanelHead({ title, count, children }) {
  return <div className="panel-head"><h2>{title}{count != null &&
    <span className="count">{count}</span>}</h2>{children}</div>;
}

export function GridTable({ title, columns, children, className = '' }) {
  return <TableContainer className={'table-scroll ' + className}>
    <Table size="small" aria-label={title}>
      <TableHead><TableRow>{columns.map(col => <TableCell key={col.replace(/^>/, '')}
        align={col.startsWith('>') ? 'right' : 'left'}>{col.replace(/^>/, '')}</TableCell>)}</TableRow></TableHead>
      <TableBody>{children}</TableBody>
    </Table>
  </TableContainer>;
}

const PAGE_SIZE = 50;

// Local tables receive all rows. The ledger gets one page at a time from the server.
export function useRowPage(rows) {
  const [requested, setPage] = useState(1);
  const page = Math.min(requested, Math.ceil(rows.length / PAGE_SIZE) || 1);
  return {
    pageRows: rows.slice((page - 1) * PAGE_SIZE, page * PAGE_SIZE),
    pager: { page, count: rows.length, setPage },
  };
}

export function Pager({ count, page, setPage, disabled = false }) {
  if (count <= PAGE_SIZE) return null;
  return <div className="pager">
    <Pagination size="small" color="primary" page={page} disabled={disabled} count={Math.ceil(count / PAGE_SIZE)}
      onChange={(_, value) => setPage(value)} />
  </div>;
}
