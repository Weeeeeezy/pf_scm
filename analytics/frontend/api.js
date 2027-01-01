import { useEffect, useMemo, useState } from 'react';
import { requests } from './queries.js';
import { positionFrame } from './balances.js';
import { accountFrame, displayedQuery, retainAccounts, retainRisk, retainSolana, validPayload } from './snapshots.js';

async function request(path, signal) {
  const res = await fetch(path, { cache: 'no-store', signal });
  if (!res.ok) throw new Error('Сервер вернул HTTP ' + res.status);
  return res.json();
}

export function useStatus() {
  const [status, setStatus] = useState({ syncing: true });
  useEffect(() => {
    let controller, timer, stopped = false;
    async function check() {
      controller = new AbortController();
      // A stalled response must not leave previous estimates marked as current.
      const timeout = setTimeout(() => controller.abort(), 5000);
      try {
        const next = await request('/api/status', controller.signal);
        if (!next?.scope) throw new Error('Нет данных о счетах');
        if (!stopped) setStatus(old => retainSolana(old, next));
      } catch {
        if (!stopped) setStatus(old => ({ ...old, disconnected: true, error: 'Сервер недоступен' }));
      } finally {
        clearTimeout(timeout);
      }
      if (!stopped) timer = setTimeout(check, 1000);
    }
    check();
    return () => { stopped = true; controller.abort(); clearTimeout(timer); };
  }, []);
  return status;
}

// Dashboard is keyed by network and addresses. No retained value crosses that boundary.
function useRetained(current, select) {
  const [last, setLast] = useState(null);
  const selected = select(last, current);
  useEffect(() => { setLast(selected); }, [selected]);
  return selected;
}

export function useSnapshots(live, data, report) {
  const positions = useMemo(() => positionFrame(live, report), [live, report]);
  const frame = useRetained(positions, (last, next) => next ?? last);
  const accounts = useMemo(() => accountFrame(live, data), [live, data]);
  const funds = useRetained(accounts, retainAccounts);
  const risk = useRetained(live?.hedgeRisk, retainRisk);
  const staleSince = funds !== accounts ? funds?.time : null;
  return {
    frame, positionsStale: !positions, wallets: funds?.wallets, staleSince,
    capital: staleSince ? { ...funds.live, staleSince } : funds?.live,
    risk: risk !== live?.hedgeRisk && risk?.status === 'ok'
      ? { ...risk, staleSince: risk.time, reason: live?.hedgeRisk?.status } : risk,
  };
}

// Coalesce new price revisions while a request runs. Only a different URL should
// cancel it, otherwise a slow report could be starved by one-second status polls.
function useData(url, version, server, history = false) {
  const [state, set] = useState({});
  const [running, setRunning] = useState(null);
  const active = version && !server.disconnected ? url : null;
  const job = running?.url === active ? running : null;
  const revision = job?.version ?? version;
  const asof = job?.asof ?? server.asof;
  const scope = server.scope;
  useEffect(() => {
    if (!active) {
      setRunning(null);
      return;
    }
    const target = { url: active, version: revision, asof };
    setRunning(target);
    let controller, retry, stopped = false;
    async function load() {
      controller = new AbortController();
      const timeout = setTimeout(() => controller.abort(), 15000);
      try {
        const data = await request(active, controller.signal);
        if (stopped) return;
        if (!validPayload(data, history, scope)) throw new Error('Ждём данные для текущих счетов');
        set({ ...target, data });
        setRunning(null);
      } catch (error) {
        if (stopped) return;
        const message = controller.signal.aborted ? 'Сервер долго не отвечает' : error.message;
        set(old => ({ ...old, failedUrl: active, error: message }));
        retry = setTimeout(load, 3000);
      } finally {
        clearTimeout(timeout);
      }
    }
    load();
    return () => {
      stopped = true;
      controller.abort();
      clearTimeout(retry);
    };
  }, [active, revision, asof, scope, history]);
  return { ...state, error: active && state.failedUrl === active ? state.error : null,
    pending: !!active && (!!job || state.url !== active || state.version !== version) };
}

export function useReports(options) {
  const { server, section } = options;
  const history = section === 'history';
  const directory = history || section === 'accounts';
  const { reportUrl, historyUrl, invalid, version, historyVersion } = requests(options);
  const report = useData(directory || invalid ? null : reportUrl, version, server);
  const metadata = useData(directory ? '/api/report' : null, version, server);
  const journal = useData(invalid ? null : historyUrl, historyVersion, server, true);
  const current = directory ? metadata : report;
  const data = current.data ?? (directory ? report.data : metadata.data);
  const shown = history ? journal : current.data ? current : metadata;
  const ready = !!data && (!history || !!journal.data);
  const changed = ready && section !== 'accounts' && (invalid || shown.url !== (history ? historyUrl : reportUrl));
  const pending = current.pending || (history && journal.pending);
  const failed = !!(server.error || current.error || (history && journal.error));
  const stale = failed || !server.asof || server.stream === 'Офлайн';
  const messages = [server.error, current.error, history && journal.error,
    ...(data?.alerts || [])].filter(Boolean);
  return {
    data, ready, changed, pending, stale, invalid, messages,
    reportUrl: shown.url, query: displayedQuery(shown.url),
    journal: journal.data, timestamp: history ? journal.asof : data?.asof,
    liveReport: !directory && !changed && !stale && report.data?.asof === server.asof ? report.data : null,
  };
}
