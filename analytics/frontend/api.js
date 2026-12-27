import { useEffect, useState } from 'react';
import { requests } from './queries.js';

async function request(path, signal) {
  const res = await fetch(path, { cache: 'no-store', signal });
  if (!res.ok) throw new Error('Сервер вернул HTTP ' + res.status);
  return res.json();
}

export function useStatus() {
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

export function useReports(options) {
  const { server, history } = options;
  const { reportUrl, historyUrl, invalid, version, historyVersion } = requests(options);
  const current = useData(invalid ? null : reportUrl, version);
  const journal = useData(invalid ? null : historyUrl, historyVersion);
  const data = server.asof ? current.data : null;
  const loading = !data || current.url !== reportUrl || (history && journal.url !== historyUrl);
  const messages = [server.error, current.error, history && journal.error,
    ...(data?.alerts || [])].filter(Boolean);
  return { data, journal: journal.data, reportUrl, historyUrl, invalid, loading, messages };
}
