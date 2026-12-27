import { useEffect, useState } from 'react';
import { createRoot } from 'react-dom/client';
import { Alert, AppBar, Button, CssBaseline, MenuItem, Select, StyledEngineProvider, Tab, Tabs,
  TextField, ThemeProvider, Tooltip, createTheme } from '@mui/material';
import { CalendarDays, ChevronDown, History, Layers, LayoutGrid, Link2, Unlink2, Wallet,
  WalletCards, RotateCcw, RefreshCw, ShieldCheck } from 'lucide-react';
import { AccountsProvider, Empty } from './parts.jsx';
import { Metrics, Chart, Costs } from './summary.jsx';
import { Positions, Wallets, Ledger } from './tables.jsx';
import { LivePositions } from './live.jsx';
import { addressLabel, day, params, sessionFor } from './format.js';

const theme = createTheme({
  palette: {
    mode: 'dark', primary: { main: '#b3a5ff' }, success: { main: '#54dfbd' },
    error: { main: '#ff8397' }, divider: '#29303e',
    background: { default: '#0b0e15', paper: '#131823' },
    text: { primary: '#f1f3fb', secondary: '#a2acc0' },
  },
  shape: { borderRadius: 10 },
  typography: { fontFamily: '"Roboto", "Segoe UI", sans-serif',
    button: { textTransform: 'none', fontSize: 13, fontWeight: 500 } },
  components: {
    MuiPaper: { defaultProps: { elevation: 0 } },
    MuiTableCell: { styleOverrides: { root: { fontVariantNumeric: 'tabular-nums' } } },
    MuiTab: { styleOverrides: { root: { textTransform: 'none' } } },
    MuiButton: { defaultProps: { disableElevation: true } },
    MuiTooltip: { defaultProps: { arrow: true, enterDelay: 320 } },
  },
});
const pages = {
  overview: ['Обзор', LayoutGrid], mirrors: ['Зеркала', Link2], other: ['Расхождения', Unlink2],
  wallets: ['Счета', WalletCards], history: ['История', History],
};
const periods = { all: 'Всё время', '1': 'Сегодня', '7': '7 дней', '30': '30 дней', dates: 'Выбрать даты' };
const initial = { source: '', wallet: '', coin: '', period: 'all', first: '', last: '' };
const route = () => Object.hasOwn(pages, location.hash.slice(1)) ? location.hash.slice(1) : 'overview';
const sessionKey = 'mirror.botStart';

async function request(path, signal) {
  const res = await fetch(path, { cache: 'no-store', signal });
  if (!res.ok) throw new Error('Сервер вернул HTTP ' + res.status);
  return res.json();
}

function useStatus() {
  const [status, setStatus] = useState({ syncing: true });
  useEffect(() => {
    const controller = new AbortController();
    let timer;
    async function check() {
      try {
        const next = await request('/api/status', controller.signal);
        setStatus(next);
      } catch {
        if (!controller.signal.aborted) setStatus(old => ({ ...old, disconnected: true, error: 'Сервер недоступен' }));
      }
      if (!controller.signal.aborted) timer = setTimeout(check, 1000);
    }
    check();
    return () => { controller.abort(); clearTimeout(timer); };
  }, []);
  return status;
}

// Do not replace good data if the local service is briefly restarting.
function useData(url, asof) {
  const [state, set] = useState({});
  useEffect(() => {
    if (!asof || !url) return;
    const controller = new AbortController();
    request(url, controller.signal).then(data => set({ url, data })).catch(e => {
      if (!controller.signal.aborted) set(old => ({ ...old, error: e.message }));
    });
    return () => controller.abort();
  }, [url, asof]);
  return state;
}

function Bar({ section, server, network }) {
  const offline = server.stream === 'Офлайн';
  const label = server.error ? 'Нет связи' : offline ? 'Офлайн' : !server.asof ? 'Загрузка' : 'В сети';
  return <AppBar position="static" color="transparent" className="top">
    <div className="wrap bar">
      <a className="brand" href="#overview"><img src="/static/mark.svg" width="32" height="32" alt="" />Mirror</a>
      <Tabs value={section} variant="scrollable" scrollButtons={false} aria-label="Разделы" className="navigation">
        {Object.entries(pages).map(([key, [title, Icon]]) =>
          <Tab key={key} value={key} href={'#' + key} icon={<Icon size={16} />}
            iconPosition="start" label={title} />)}
      </Tabs>
      <div className="status" role="status">
        <span className="exchange">Hyperliquid · {network || '…'}</span>
        <Tooltip title={server.error || (server.syncing ? 'Синхронизация' : server.stream || '')}>
          <span className={'online' + (server.error ? ' issue' : offline ? ' offline' : '')}>
            <i />{label}
          </span>
        </Tooltip>
      </div>
    </div>
  </AppBar>;
}

function Filter({ label, value, options, onChange, icon: Icon, addresses }) {
  const names = new Map(options);
  return <Select size="small" className="filter" displayEmpty value={names.has(value) ? value : ''}
    inputProps={{ 'aria-label': label }} IconComponent={ChevronDown}
    onChange={event => onChange(event.target.value)}
    renderValue={key => <span className="filter-label"><Icon size={16} />
      {addresses && key ? addressLabel(key, addresses[key]) : names.get(key)}</span>}>
    {options.map(([key, title]) =>
      <MenuItem key={key} value={key} className="choice">
        <span>{title}</span>{addresses?.[key] && <code>{addresses[key]}</code>}
      </MenuItem>)}
  </Select>;
}

function Filters({ data, history, filters, setFilters }) {
  const scope = history ? 'wallet' : 'source';
  const people = history ? [...data.sources, data.hedge] : data.sources;
  function change(name, value) {
    const next = { ...filters, [name]: value };
    if (name === 'period' && value === 'dates' && !next.first && !next.last) {
      next.first = day(data.asof - 6 * 86400000);
      next.last = day(data.asof);
    }
    setFilters(next);
  }
  return <div className="filters">
    <Filter label={history ? 'Счёт' : 'Источник'} value={filters[scope]} icon={Wallet}
      options={[[ '', history ? 'Все счета' : 'Все источники' ], ...people.map(name => [name, name])]}
      onChange={v => change(scope, v)} addresses={data.addresses} />
    <Filter label="Контракт" value={filters.coin} icon={Layers}
      options={[[ '', 'Все контракты' ], ...data.coins.map(name => [name, name])]}
      onChange={v => change('coin', v)} />
    <Filter label="Период" value={filters.period} icon={CalendarDays}
      options={['all', '1', '7', '30', 'dates'].map(key => [key, periods[key]])}
      onChange={v => change('period', v)} />
    {(filters[scope] || filters.coin || filters.period !== 'all') &&
      <Button size="small" startIcon={<RotateCcw size={14} />}
        onClick={() => setFilters(initial)}>Сбросить</Button>}
    {filters.period === 'dates' && <div className="dates">
      {['first', 'last'].map(key => <TextField key={key} type="date" size="small"
        label={key === 'first' ? 'С' : 'По'} value={filters[key]}
        slotProps={{ inputLabel: { shrink: true } }} onChange={e => change(key, e.target.value)} />)}
    </div>}
  </div>;
}

function App() {
  const server = useStatus();
  // Keep the last good report across disconnects, but never across wallet sets.
  return <Dashboard key={server.scope} server={server} />;
}

function Dashboard({ server }) {
  const [saved, setSaved] = useState(() => {
    try { return JSON.parse(localStorage.getItem(sessionKey)); } catch { return null; }
  });
  const botStart = sessionFor(saved, server.scope);
  function saveBoundary(start) {
    const value = start ? { start, scope: server.scope } : null;
    setSaved(value);
    try {
      if (value) localStorage.setItem(sessionKey, JSON.stringify(value));
      else localStorage.removeItem(sessionKey);
    } catch { /* The current tab still has the selected time. */ }
  }
  const [section, setSection] = useState(route);
  const [filters, setFilters] = useState(initial);
  const [kind, setKind] = useState('fills');
  const [page, setPage] = useState(1);
  useEffect(() => {
    function navigate() { setSection(route()); setPage(1); }
    window.addEventListener('hashchange', navigate);
    return () => window.removeEventListener('hashchange', navigate);
  }, []);
  const history = section === 'history';
  const invalid = filters.period === 'dates' && filters.first && filters.last && filters.first > filters.last;
  const query = params(filters, server.asof || 0, history);
  const reportParams = new URLSearchParams(query);
  if (botStart) reportParams.set('bot_start', botStart);
  const reportUrl = '/api/report' + (history ? '' : '?' + reportParams);
  const marks = !history && server.live?.fresh
    ? 'live/' + server.live.rows.map(row => row.coin + '=' + row.mark + '/' +
      row.legs.map(leg => leg.wallet + '=' + leg.size).join('/')).join(',') : '';
  const current = useData(invalid ? null : reportUrl, server.asof && server.asof + '/' + marks);
  const data = server.asof ? current.data : null;
  const emptyOffline = server.stream === 'Офлайн' && !server.asof;
  query.set('kind', kind);
  query.set('page', page);
  const historyUrl = '/api/history?' + query;
  const journal = useData(history && !invalid ? historyUrl : null, server.asof);
  const loading = !data || current.url !== reportUrl || (history && journal.url !== historyUrl);
  const messages = [server.error, current.error, history && journal.error,
    ...(data?.alerts || [])].filter(Boolean);
  return <>
    <Bar section={section} server={server} network={data?.network} />
    <main className="wrap">
      <div className="intro">
        <div>
          <h1>{pages[section][0]}</h1>
          <p className="timestamp"><RefreshCw size={13} className={server.syncing ? 'spinning' : ''} />
            {data ? 'Журнал · ' + new Date(data.asof).toLocaleString('ru-RU', { timeZone: 'UTC' }) + ' UTC'
              : emptyOffline ? 'Нет сохранённого отчёта' : 'Загружаю историю'}</p>
        </div>
        {data && <Filters data={data} history={history} filters={filters}
          setFilters={v => { setFilters(v); setPage(1); }} />}
      </div>
      {messages.length > 0 && <Alert severity="warning">{messages.join('\n')}</Alert>}
      {emptyOffline ? <Empty>Для этих счетов нет данных. Запустите аналитику без --offline для загрузки истории.</Empty>
        : invalid ? <Alert severity="info">Начало периода должно быть раньше окончания или совпадать с ним.</Alert>
        : loading ? <Empty>{messages.length ? 'Данные временно недоступны' : 'Загружаю данные…'}</Empty>
        : <AccountsProvider addresses={data.addresses}>
          {history ? <Ledger data={journal.data} url={historyUrl} kind={kind}
            setKind={v => { setKind(v); setPage(1); }} page={page} setPage={setPage} /> :
            <>
              <Metrics section={section} data={data} />
              {section === 'wallets' && data.all.offset ? <Alert severity="info">
                Сводка учитывает взаимозачёт. В таблице по счетам показаны только исполнения и фандинг.
                При фильтрации сумма строк может отличаться от расчётного итога.
              </Alert> : filters.source && data.all.estimated && <Alert severity="info">
                Суммы по этому источнику включают его расчётную долю общего результата.
              </Alert>}
              {section !== 'other' && <LivePositions live={server.live} disconnected={server.disconnected}
                session={data.session} asof={data.asof} saveBoundary={saveBoundary} />}
              {section === 'wallets' ? <Wallets data={data} /> : <>
                {section !== 'other' && <div className="analysis">
                  <Chart rows={section === 'mirrors' ? data.mirrorCurve : data.curve} addresses={data.addresses} />
                  <Costs costs={data.mirrored} />
                </div>}
                <Positions key={section + reportUrl} section={section} data={data} />
              </>}
            </>}
        </AccountsProvider>}
      <footer>
        <span>{history ? 'Время события в UTC · У ордера может быть несколько статусов'
          : 'Период по дате входа в UTC' + (data ? ' · Окно сопоставления ' + data.window + ' с' : '')}</span>
        <span><ShieldCheck size={15} />Только чтение</span>
      </footer>
    </main>
  </>;
}

createRoot(document.getElementById('root')).render(
  <StyledEngineProvider injectFirst><ThemeProvider theme={theme}>
    <CssBaseline /><App />
  </ThemeProvider></StyledEngineProvider>
);
