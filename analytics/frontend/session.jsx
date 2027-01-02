import { useState } from 'react';
import { Alert, Button, Dialog, DialogTitle, DialogContent, DialogActions, TextField } from '@mui/material';
import { Timer } from 'lucide-react';
import { Quantity } from './parts.jsx';
import { parseStart, sessionFor, stamp } from './format.js';

const sessionKey = 'mirror.botStart';

export function useBotStart(scope) {
  const [saved, setSaved] = useState(() => {
    try { return JSON.parse(localStorage.getItem(sessionKey)); } catch { return null; }
  });
  const botStart = sessionFor(saved, scope);
  function saveBoundary(start) {
    const value = start ? { start, scope } : null;
    setSaved(value);
    try {
      if (value) localStorage.setItem(sessionKey, JSON.stringify(value));
      else localStorage.removeItem(sessionKey);
    } catch { /* The current tab still has the selected time. */ }
  }
  return { botStart, saveBoundary };
}

export function Session({ session, asof, saveBoundary, valid }) {
  const [open, setOpen] = useState(false);
  const [input, setInput] = useState('');
  const parsed = parseStart(input, asof);
  const show = () => {
    setInput(session ? new Date(session.start).toISOString().slice(0, -1) : '');
    setOpen(true);
  };
  function apply(value) {
    setOpen(false);
    saveBoundary(value);
  }
  return <div className="session">
    <div className="session-head">
      <span><Timer size={15} />{session
        ? 'С запуска бота · ' + stamp(session.start, true) + ' UTC'
        : 'Сверка с запуска бота'}</span>
      {session && <small>Оценка по журналу · все счета</small>}
      <Button size="small" onClick={show}>{session ? 'Изменить время' : 'Указать время запуска'}</Button>
    </div>
    {session && valid && (session.error ? <Alert severity="info">{session.error}</Alert> :
      session.rows.length ? session.rows.map(r => <div key={r.coin} className="session-line">
        <span><b>{r.coin}</b> <small>На старте Hyper <Quantity value={r.baseline} coin={r.coin} signed /></small></span>
        <span><small>Новые позиции</small><Quantity value={r.sourceSize} coin={r.coin} signed /></span>
        <span><small>Изменение Hyper</small><Quantity value={r.hedgeSize} coin={r.coin} signed /></span>
        <span><small>Разница с запуска</small>{r.delta == null ? 'Ждём сверки' :
          <Quantity value={r.delta} coin={r.coin} signed />}</span>
        <span><small>Исключено Pump.fun</small><Quantity value={r.ignored} coin={r.coin} signed /></span>
      </div>) : <div className="no-live">С момента запуска позиций и исполнений нет.</div>)}
    <Dialog open={open} onClose={() => setOpen(false)} maxWidth="xs" fullWidth>
      <DialogTitle>Начало работы торгового бота</DialogTitle>
      <DialogContent>
        <p>Укажите время начальной сверки бота в UTC. Открытые тогда позиции Pump.fun исключаются до выхода
          или разворота. По Hyper считаем изменение с указанного момента.</p>
        <TextField type="datetime-local" fullWidth margin="normal" label="Дата и время UTC"
          value={input} onChange={e => setInput(e.target.value)}
          slotProps={{ inputLabel: { shrink: true }, htmlInput: { step: '0.001' } }}
          error={!!input && !parsed}
          helperText={input && !parsed ? 'Укажите время не позже последней записи журнала.' :
            'Время сохраняется в этом браузере. Обновите его при следующем запуске бота.'} />
      </DialogContent>
      <DialogActions>
        {session && <Button onClick={() => apply(null)}>Сбросить</Button>}
        <Button onClick={() => setOpen(false)}>Отмена</Button>
        <Button variant="contained" disabled={!parsed} onClick={() => apply(parsed)}>Применить</Button>
      </DialogActions>
    </Dialog>
  </div>;
}
