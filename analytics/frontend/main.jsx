import { useEffect, useState } from 'react';
import { createRoot } from 'react-dom/client';
import { Alert, AppBar, CssBaseline, StyledEngineProvider, Tab, Tabs, ThemeProvider, Tooltip,
  createTheme } from '@mui/material';
import { History, LayoutGrid, Link2, RadioTower, Unlink2, WalletCards, RefreshCw, ShieldCheck } from 'lucide-react';
import { AccountsProvider, Empty } from './parts.jsx';
import { Metrics, Costs, Results } from './summary.jsx';
import { Chart } from './chart.jsx';
import { Positions } from './positions/index.jsx';
import { Wallets } from './wallets.jsx';
import { Calls } from './calls.jsx';
import { Ledger } from './ledger.jsx';
import { LivePositions } from './live.jsx';
import { useBotStart } from './session.jsx';
import { Filters, initialFilters } from './filters.jsx';
import { useStatus, useReports } from './api.js';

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
  calls: ['Коллы', RadioTower], wallets: ['Счета', WalletCards], history: ['История', History],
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

function Report({ section, server, data, filters, reportUrl, saveBoundary }) {
  const mirrors = section === 'mirrors';
  const totals = mirrors ? data.mirrored : section === 'other' ? data.other : data.all;
  return <>
    <Metrics section={section} data={data} margin={totals.pumpMargin} />
    <Results totals={totals} />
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
        <Chart rows={mirrors ? data.mirrorCurve : data.curve} addresses={data.addresses} />
        <Costs costs={totals} mirrors={mirrors} />
      </div>}
      <Positions key={section + reportUrl} section={section} data={data} />
    </>}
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
  const [callLeader, setCallLeader] = useState('');
  const [kind, setKind] = useState('fills');
  const [page, setPage] = useState(1);
  useEffect(() => {
    function navigate() { setSection(route()); setPage(1); }
    window.addEventListener('hashchange', navigate);
    return () => window.removeEventListener('hashchange', navigate);
  }, []);
  const history = section === 'history';
  const { data, journal, reportUrl, historyUrl, invalid, loading, messages } =
    useReports({ server, filters, history, botStart, kind, page });
  const emptyOffline = server.stream === 'Офлайн' && !server.asof;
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
          {history ? <Ledger data={journal} url={historyUrl} kind={kind}
            setKind={v => { setKind(v); setPage(1); }} page={page} setPage={setPage} /> :
            section === 'calls' ? <Calls key={reportUrl} calls={data.calls} totals={data.callPositions}
              leader={callLeader} onLeaderChange={setCallLeader} /> :
            <Report section={section} server={server} data={data} filters={filters}
              reportUrl={reportUrl} saveBoundary={saveBoundary} />}
        </AccountsProvider>}
      <footer>
        <span>{history ? 'Время события в UTC · У ордера может быть несколько статусов'
          : section === 'calls' ? 'Период по времени входа или добора на Pump.fun в UTC'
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
