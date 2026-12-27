import { useState } from 'react';
import { Alert, Button, Dialog, DialogTitle, DialogContent, DialogActions, Paper, TextField, Tooltip } from '@mui/material';
import { ChevronDown, ChevronUp, CircleCheck, CircleAlert, Radio, Timer } from 'lucide-react';
import { Account, Amount, Quantity } from './parts.jsx';
import { liquidationLabel, parseStart, sessionFor, stamp } from './format.js';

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

const labels = {
  BALANCED: 'Объём совпадает', OFFSET: 'Баланс с взаимозачётом', EXTRA: 'Лишняя позиция хеджа',
  MISSING: 'Нет хеджа', SAME_SIDE: 'В одну сторону', SHORTFALL: 'Хедж меньше',
  EXCESS: 'Хедж больше', STALE: 'Нет свежей сверки',
};

function HedgeLiquidation({ row, standalone = false }) {
  if (!row.hedgeLiquidation) return null;
  const { mark, price, distancePct, time } = row.hedgeLiquidation;
  const { text, tone } = liquidationLabel(distancePct, row.hedgeSize);
  const hint = price == null ? 'Hyperliquid не передал цену ликвидации для этой позиции.' :
    'Движение от цены маркировки до текущей оценки Hyperliquid. Порог может меняться. ' +
    'Подсветка панели до 3 % включительно — оранжевая, до 1 % — красная.';
  return <Tooltip title={hint} describeChild>
    <div className="hedge-liquidation">
      {standalone && <b>{row.coin} · {stamp(time)} UTC</b>}
      <span className="liq-distance">До ликвидации Hyper <b className={tone}>{text}</b></span>
      <span>Цена маркировки <Amount value={mark} digits={10} /></span>
      {price != null && <span>Цена ликвидации <Amount value={price} digits={10} /></span>}
    </div>
  </Tooltip>;
}

function Contract({ row }) {
  const [expanded, setExpanded] = useState(false);
  const ok = ['BALANCED', 'OFFSET'].includes(row.status);
  const hedge = row.legs.find(leg => leg.hedge);
  const Icon = ok ? CircleCheck : CircleAlert;
  const Arrow = expanded ? ChevronUp : ChevronDown;
  return <div className={row.delta != null && +row.delta !== 0 ? 'delta-alert' : ''}>
    <button className="live-line" onClick={() => setExpanded(!expanded)} aria-expanded={expanded}>
      <span className="market"><b>{row.coin}</b>
        <span className={ok ? 'gain' : 'caution'}><Icon size={15} />{labels[row.status]}</span>
      </span>
      <span><small>Pump.fun · сумма</small><Quantity value={row.sourceSize} coin={row.coin} signed /></span>
      <span><small>Hyper · факт</small><Quantity value={row.hedgeSize} coin={row.coin} signed /></span>
      <span><small>Разница</small><Quantity value={row.delta} coin={row.coin} signed />
        {row.exposure != null && <> · <Amount value={row.exposure} /></>}</span>
      <span className="live-extra">
        {hedge?.leverage && <span>Hyper · {hedge.leverage}× {hedge.mode}</span>}
        <Arrow size={17} />
      </span>
    </button>
    <HedgeLiquidation row={row} />
    {expanded && <div className="live-legs">
      <div className="live-target">
        <span>Для полного баланса <Quantity value={row.target} coin={row.coin} signed /></span>
        {row.offset && <span>На источниках есть встречные позиции. Сверяем чистый объём.</span>}
      </div>
      {row.legs.map(leg => <div key={leg.wallet} className="live-leg">
        <Account name={leg.wallet} full role={leg.hedge ? 'Хедж' : 'Pump.fun'} />
        <span><small>Позиция</small><Quantity value={leg.size} coin={row.coin} signed /></span>
        <span><small>Плечо и режим</small>{leg.leverage ? leg.leverage + '×' : '—'} · {leg.mode || '—'}</span>
        <span><small>Занято</small><Amount value={leg.marginUsed} /></span>
      </div>)}
    </div>}
  </div>;
}

function Session({ session, asof, saveBoundary, valid }) {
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

export function LivePositions({ live, disconnected, session, asof, saveBoundary }) {
  if (!live) return null;
  const valid = live.fresh && !disconnected;
  return <Paper variant="outlined" className="panel">
    <div className="live-head">
      <div><h2><Radio size={18} className={valid ? 'gain' : 'subtle'} />Баланс открытых позиций</h2>
        <small>Все счета · Основной рынок · {live.asof ? stamp(live.asof) + ' UTC' : 'Ожидание данных'}</small>
      </div>
      {valid && <Tooltip title="Сумма marginUsed по открытым позициям. Фильтры истории к этой сверке не применяются.">
        <div className="live-totals">
          <span>Занято на Pump.fun <Amount value={live.pumpMargin} digits={4} /></span>
          <span>На Hyper <Amount value={live.hedgeMargin} digits={4} /></span>
        </div>
      </Tooltip>}
    </div>
    {!valid ? <>
      <Alert severity="warning">Нет одновременных свежих данных по всем счетам. Зеркальность не подтверждена.</Alert>
      {!disconnected && live.rows.map(row => <HedgeLiquidation key={row.coin} row={row} standalone />)}
    </> :
      live.rows.length ? live.rows.map(row => <Contract key={row.coin} row={row} />)
      : <div className="no-live">Сейчас нет открытых позиций.</div>}
    <Session session={session} asof={asof} saveBoundary={saveBoundary} valid={valid} />
  </Paper>;
}
