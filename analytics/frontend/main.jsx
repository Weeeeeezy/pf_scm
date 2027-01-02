import { useEffect, useState } from 'react';
import { createRoot } from 'react-dom/client';
import { Alert, AppBar, CssBaseline, StyledEngineProvider, Tab, Tabs, ThemeProvider, Tooltip,
  createTheme } from '@mui/material';
import { ChartNoAxesCombined, History, LayoutGrid, RefreshCw, ShieldCheck, Wallet } from 'lucide-react';
import { AccountsProvider, Empty } from './parts.jsx';
import { Metrics, Costs, Results } from './summary.jsx';
import { Positions } from './positions/index.jsx';
import { HedgeCard, Wallets } from './wallets.jsx';
import { Calls } from './calls.jsx';
import { Ledger } from './ledger.jsx';
import { LivePositions } from './live.jsx';
import { useBotStart } from './session.jsx';
import { Filters, initialFilters } from './filters.jsx';
import { useSnapshots, useStatus, useReports } from './api.js';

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
  overview: ['Обзор', LayoutGrid],
  results: ['Коллы и тикеры', ChartNoAxesCombined],
  accounts: ['Счета и позиции', Wallet],
  history: ['История', History],
};
const route = () => Object.hasOwn(pages, location.hash.slice(1)) ? location.hash.slice(1) : 'overview';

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

function Overview({ live, snapshots, data, saveBoundary, ready }) {
  const { wallets, frame, risk, capital, staleSince, positionsStale } = snapshots;
  return <>
    {ready && <Metrics data={data} wallets={wallets} live={capital} />}
    {ready && <div className="funds-grid">
      <HedgeCard account={wallets.hyper} notional={wallets.notional} risk={risk} staleSince={staleSince} />
      <Costs costs={data.all} rewards={data.rewards} expenses={data.expenses} />
    </div>}
    <LivePositions live={live} frame={frame} saveBoundary={saveBoundary} stale={positionsStale} />
    {ready && <Results totals={data.all} mirrored={data.mirrored} />}
  </>;
}

function CallsAndTickers({ data, live, notice }) {
  return <>
    {data.calls?.bySignal && <Calls calls={data.calls} />}
    <Positions data={data} live={live} notice={notice} />
  </>;
}

function App() {
  const server = useStatus();
  // Keep the last good report across disconnects, but never across wallet sets.
  return <Dashboard key={server.scope} server={server} />;
}

function Dashboard({ server }) {
  const { botStart, saveBoundary } = useBotStart(server.scope);
  const [section, setSection] = useState(route);
  const [filters, setFilters] = useState(initialFilters);
  const [kind, setKind] = useState('fills');
  const [page, setPage] = useState(1);
  useEffect(() => {
    function navigate() {
      setSection(route());
      setPage(1);
      window.scrollTo(0, 0);
    }
    window.addEventListener('hashchange', navigate);
    return () => window.removeEventListener('hashchange', navigate);
  }, []);
  const history = section === 'history';
  const accounts = section === 'accounts';
  const overview = section === 'overview';
  const report = useReports({ server, filters, section, botStart, kind, page });
  const { data, journal, reportUrl, query, invalid, ready, stale, pending, changed, messages } = report;
  const emptyOffline = server.stream === 'Офлайн' && !server.asof && !data;
  const live = server.disconnected ? null : server.live;
  const snapshots = useSnapshots(live, data, report.liveReport);
  const timestamp = accounts ? snapshots.staleSince || live?.asof : report.timestamp;
  const updating = server.syncing || pending;
  const outdated = stale || (accounts ? !!snapshots.staleSince : !history && !live?.fresh);
  const notice = ready && (outdated ? 'Данные устарели' : changed || updating ? 'Обновляем данные…' : '');
  return <>
    <Bar section={section} server={server} network={data?.network} />
    <main className="wrap">
      <div className="intro">
        <div>
          <h1>{pages[section][0]}</h1>
          <p className="timestamp"><RefreshCw size={13} className={updating ? 'spinning' : ''} />
            {timestamp ? (accounts ? 'Сверка' : 'Журнал') + ' · ' +
              new Date(timestamp).toLocaleString('ru-RU', { timeZone: 'UTC' }) + ' UTC'
              : emptyOffline ? 'Нет сохранённого отчёта' : accounts ? 'Нет свежей сверки' : 'Загружаю историю'}
            {notice && <span className={outdated || changed ? 'snapshot-note' : 'refresh-note'}>{notice}</span>}
          </p>
        </div>
        {data && !accounts && <Filters data={data} history={history} filters={filters}
          setFilters={v => { setFilters(v); setPage(1); }} />}
      </div>
      {messages.length > 0 && <Alert severity="warning">{messages.join('\n')}</Alert>}
      {changed && <div className="previous-query" role="status">
        <b>{invalid ? 'Проверьте даты.' : stale ? 'Новые данные пока недоступны.' : 'Обновляем выборку.'}</b>{' '}
        Показаны предыдущие данные · {query.label}
      </div>}
      {emptyOffline ? <Empty>Для этих счетов нет данных. Запустите аналитику без --offline для загрузки истории.</Empty>
        : invalid ? <Alert severity="info">Начало периода должно быть раньше окончания или совпадать с ним.</Alert>
        : !ready && <Empty>{messages.length ? 'Данные временно недоступны' : 'Загружаю данные…'}</Empty>}
      {data && <AccountsProvider addresses={data.addresses}>
        {ready && (overview || section === 'results') && query.source && data.all.estimated && <Alert severity="info">
          Суммы по этому источнику включают его расчётную долю общего результата.
        </Alert>}
        {overview && <Overview live={live} snapshots={snapshots} data={data}
          saveBoundary={saveBoundary} ready={ready} />}
        {ready && section === 'results' && <CallsAndTickers key={reportUrl} data={data}
          live={live} notice={notice} />}
        {ready && accounts && <Wallets wallets={snapshots.wallets} staleSince={snapshots.staleSince}
          deposits={data.deposits} />}
        {ready && history && <Ledger data={journal} url={reportUrl} kind={query.kind} requestedKind={kind}
          setKind={v => { setKind(v); setPage(1); }} page={query.page} setPage={setPage}
          changed={changed} disconnected={server.disconnected || !server.asof} />}
      </AccountsProvider>}
      <footer>
        <span>{accounts ? 'Баланс и маржа в USDC · Стоимость позиций в USD'
          : history ? 'Время события в UTC · У ордера может быть несколько статусов'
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
