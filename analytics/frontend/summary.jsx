import { useId, useRef, useState, useLayoutEffect } from 'react';
import { Paper, Tooltip } from '@mui/material';
import { Activity, ArrowLeftRight, ChartNoAxesCombined, CircleCheck, CircleDashed, Clock3,
  Link2, RadioTower, ReceiptText, Unlink2, Wallet } from 'lucide-react';
import { Amount, Empty, PanelHead } from './parts.jsx';
import { CallTotal } from './margin.jsx';
import { addressLabel, number, stamp, day } from './format.js';

export function Metric({ icon: Icon, title, value, children }) {
  return <Paper variant="outlined" className="metric">
    <div className="metric-name"><Icon size={17} />{title}</div>
    <div className="metric-value">{value}</div>
    <div className="hint">{children}</div>
  </Paper>;
}

function CallMarginCard({ calls }) {
  const leaders = calls.groups.map(group => group.leader).join(', ');
  return <Tooltip describeChild title={'Входы и доборы закреплённых тейлеров по коллам ' + leaders +
    ' за выбранный период. Исключены сами коллеры, ' +
    (calls.excluded.length ? calls.excluded.join(', ') + ', ' : '') + 'внешние счета и хедж.'}>
    <a className="margin-card call-margin" href="#calls">
      <Metric icon={RadioTower} title="Маржа входов по коллам" value={<CallTotal item={calls} />}>
        {calls.missing ? 'Нет данных о плече' :
          <>{leaders} · Входы и доборы · {calls.fills}</>}
      </Metric>
    </a>
  </Tooltip>;
}

export function Metrics({ section, data }) {
  const { all, mirrored, other, closed, opened, cycles } = data;
  const margin = (section === 'mirrors' ? mirrored : section === 'other' ? other : all).pumpMargin;
  const sourceCount = cycles.filter(c => c.status !== 'UNASSIGNED').length;
  return <div className="metrics">
    {section === 'mirrors' ? <>
      <Metric icon={ChartNoAxesCombined} title="Чистый PnL зеркал" value={<Amount value={mirrored.net} signed />}>
        С учётом комиссий и фандинга
      </Metric>
      <Metric icon={CircleCheck} title="Закрытые позиции" value={<Amount value={closed.net} signed />}>
        Закрыто · {closed.cycles}
      </Metric>
      <Metric icon={CircleDashed} title="Открытые позиции" value={<Amount value={opened.net} signed />}>
        Открыто · {opened.cycles}
      </Metric>
      <Metric icon={Clock3} title="Средняя задержка"
        value={<Amount value={data.latency == null ? null : data.latency / 1000} unit="с" digits={3} />}>
        По ордерам полных зеркал
      </Metric>
    </> : section === 'other' ? <>
      <Metric icon={ChartNoAxesCombined} title="Чистый PnL" value={<Amount value={other.net} signed />}>
        С расхождениями и поздними выходами
      </Metric>
      <Metric icon={ReceiptText} title="Комиссии" value={<Amount value={other.fees} />}>
        Из них builder fee · <Amount value={other.builder} />
      </Metric>
      <Metric icon={ArrowLeftRight} title="Оборот" value={<Amount value={other.volume} digits={2} min={2} />}>
        Исполнений · {other.count}
      </Metric>
      <Metric icon={Unlink2} title="Без хеджа" value={cycles.filter(c => c.status === 'UNHEDGED').length}>
        Частичных и спорных · {cycles.filter(c => ['PARTIAL', 'AMBIGUOUS'].includes(c.status)).length}
        {' · Поздних · '}{cycles.filter(c => c.status === 'LATE').length}
      </Metric>
    </> : <>
      <Metric icon={ChartNoAxesCombined} title="Чистый PnL" value={<Amount value={all.net} signed />}>
        По зеркалам · <Amount value={mirrored.net} signed />
      </Metric>
      <Metric icon={ReceiptText} title="Комиссии" value={<Amount value={all.fees} />}>
        Из них builder fee · <Amount value={all.builder} />
      </Metric>
      <Metric icon={ArrowLeftRight} title="Оборот Pump.fun" value={<Amount value={all.pumpVolume} digits={2} min={2} />}>
        Обе стороны · <Amount value={all.volume} digits={2} min={2} />
      </Metric>
      <Metric icon={Link2} title="Зеркала в окне сверки"
        value={<>{mirrored.cycles}<span className="of"> / {sourceCount}</span></>}>
        {data.coverage == null ? 'Нет входов' : 'С учётом взаимозачёта · ' + number(data.coverage, 1) + '%'}
      </Metric>
    </>}
    {section === 'overview' && data.calls ? <CallMarginCard calls={data.calls} /> :
      margin && <Tooltip title={'Оценка по цене исполнения и плечу счёта. Входы включают доборы. Оборот включает также выходы. ' +
      (margin.missing ? 'Нет плеча для части исполнений.' :
        'Исполнений до первых данных о плече — ' + margin.historical + '. Для них использовано первое известное плечо.')}>
      <div className="margin-card">
        <Metric icon={Wallet} title="Маржа входов Pump.fun"
          value={<>{margin.entry != null && '≈ '}<Amount value={margin.entry} digits={2} min={2} /></>}>
          {margin.missing ? 'Нет данных о плече' :
            <>Оборот с выходами ≈ <Amount value={margin.turnover} digits={2} min={2} /></>}
        </Metric>
      </div>
    </Tooltip>}
  </div>;
}

export function Results({ totals, calls = false }) {
  const closed = totals?.closedBreakdown;
  if (!closed) return null;
  const loss = +totals.net < 0;
  const profit = +totals.net > 0;
  return <Paper variant="outlined" className="panel results">
    <div className="result-scope">
      <b>{calls ? 'Позиции с коллом' : 'Результат позиций'}</b>
      <small>Закрыто · {closed.count} &nbsp; С учётом комиссий и фандинга</small>
      {calls && <small>Комиссии · <Amount value={totals.fees} /></small>}
    </div>
    <div>
      <small>Сумма убытков{closed.losingCount != null && ' · ' + closed.losingCount}</small>
      <b className={+closed.losses > 0 ? 'loss' : ''}><Amount value={closed.losses} /></b>
    </div>
    <div>
      <small>Сумма прибылей{closed.winningCount != null && ' · ' + closed.winningCount}</small>
      <b className={+closed.gains > 0 ? 'gain' : ''}><Amount value={closed.gains} /></b>
    </div>
    <div className="result-net">
      <small>{loss ? 'Чистый убыток' : profit ? 'Чистая прибыль' : 'Чистый PnL'}</small>
      <b className={loss ? 'loss' : profit ? 'gain' : ''}><Amount value={loss ? totals.netLoss : totals.net} /></b>
    </div>
    {(calls || closed.count !== totals.cycles) && <small className="result-note">
      {calls && 'Позиции взяты целиком, включая сделки вне колла и долю хеджа. Награды Pump.fun в расчёт не входят. '}
      {closed.count !== totals.cycles && 'Убытки и прибыли показаны по закрытым позициям. Чистый итог учитывает также открытые позиции и отдельные исполнения.'}
    </small>}
  </Paper>;
}

export function Costs({ costs: m, mirrors }) {
  const share = +m.fees > 0 ? 100 * +m.pumpFees / +m.fees : null;
  const split = share !== null && share >= 0 && share <= 100;
  return <Paper className="panel costs" variant="outlined">
    <PanelHead title={mirrors ? 'Стоимость зеркал' : 'Доходы и расходы'}><ReceiptText size={17} className="subtle" /></PanelHead>
    <div className="fee-lines">
      <div><span>До затрат</span><Amount value={m.gross} signed /></div>
      <div><span><i className="swatch" />Комиссии Pump.fun</span><Amount value={m.pumpFees} /></div>
      <div><span><i className="swatch b" />Комиссии хеджа</span><Amount value={m.hedgeFees} /></div>
      {split && <Tooltip title={'Pump.fun ' + number(share, 1) + '% · Хедж ' + number(100 - share, 1) + '%'}>
        <div className="fee-meter"><i style={{ width: share + '%' }} /></div>
      </Tooltip>}
      <div><span>Фандинг</span><Amount value={m.funding} signed digits={8} /></div>
      <div className="fee-total"><b>Чистый PnL</b><Amount value={m.net} signed /></div>
      <div className="hint"><span>На 1 000 USDC оборота Pump.fun</span><Amount value={m.costPer1000} digits={3} /></div>
    </div>
  </Paper>;
}

function Plot({ rows, addresses }) {
  const box = useRef(null);
  const gradient = useId();
  const [width, setWidth] = useState(640);
  const [hover, setHover] = useState(null);
  useLayoutEffect(() => {
    const observer = new ResizeObserver(([entry]) => setWidth(Math.max(200, entry.contentRect.width)));
    observer.observe(box.current);
    return () => observer.disconnect();
  }, []);
  const values = [0, ...rows.map(row => +row[1])];
  const high = values.reduce((a, b) => Math.max(a, b), 0);
  const low = values.reduce((a, b) => Math.min(a, b), 0);
  const span = high - low || 1;
  const digits = Math.min(8, Math.max(2, 1 - Math.floor(Math.log10(span))));
  const left = Math.min(width / 3, 18 + 7 * Math.max(5, number(low, digits).length, number(high, digits).length));
  const right = width - 12;
  const x = index => left + index / rows.length * (right - left);
  const y = value => 12 + (high - value) * 156 / span;
  const line = values.map((value, i) => (i ? 'L' : 'M') + x(i) + ' ' + y(value)).join(' ');
  const singleDay = day(rows[0][0]) === day(rows.at(-1)[0]);
  const step = Math.max(1, Math.ceil(rows.length * 82 / (right - left)));
  const active = hover && rows[hover - 1];
  function point(event) {
    const mx = event.clientX - box.current.getBoundingClientRect().left;
    setHover(Math.max(1, Math.min(rows.length, Math.round((mx - left) / (right - left) * rows.length))));
  }
  return <div className="plot" ref={box} onPointerLeave={() => setHover(null)}>
    <svg viewBox={'0 0 ' + width + ' 204'} width="100%" height="204" role="img"
      aria-label="Накопленный PnL в USDC по порядку закрытия позиций" onPointerMove={point} onPointerDown={point}>
      <defs><linearGradient id={gradient} x1="0%" y1="0%" x2="0%" y2="100%">
        <stop stopColor="#9b87ff" stopOpacity=".32" /><stop offset="100%" stopColor="#8877fa" stopOpacity=".02" />
      </linearGradient></defs>
      {[0, 1, 2, 3, 4].map(i => {
        const value = high - span * i / 4;
        return <g key={i}>
          <line className="guide" x1={left} x2={right} y1={y(value)} y2={y(value)} />
          <text x={left - 12} y={y(value) + 4} textAnchor="end">{number(value, digits)}</text>
        </g>;
      })}
      <path d={line + ' L' + right + ' 175 L' + left + ' 175 Z'} fill={'url(#' + gradient + ')'} />
      <path d={line} fill="none" stroke="#ad9dff" strokeWidth="2.6" strokeLinejoin="round" />
      <text x={left} y="198">Старт</text>
      {rows.map(([time, total, name, coin], index) => {
        const n = index + 1;
        const last = n === rows.length;
        const tick = last || (n % step === 0 && rows.length - n >= step);
        if (!tick && n % Math.ceil(rows.length / 80)) return null;
        return <g key={index}>
          {tick && <text x={x(n)} y="198" textAnchor={last ? 'end' : 'middle'}>
            {singleDay ? stamp(time).slice(8) : stamp(time).slice(0, 5)}
          </text>}
          <circle tabIndex={0} aria-label={[stamp(time), name, coin, number(total), 'USDC'].join(' ')}
            onFocus={() => setHover(n)} onBlur={() => setHover(null)} cx={x(n)} cy={y(total)}
            r={last ? 4.8 : 3.8} fill="#b9acff" stroke="#171c26" strokeWidth="1.5" />
        </g>;
      })}
      {active && <g>
        <line x1={x(hover)} x2={x(hover)} y1="8" y2="174" stroke="#8378ab" strokeDasharray="4 4" />
        <circle cx={x(hover)} cy={y(active[1])} r="5" fill="#afa0ff" stroke="#fff" />
      </g>}
    </svg>
    {active && <div className="chart-tip" style={{ left: Math.max(0, Math.min(width - 245, x(hover) - 117)),
      top: y(active[1]) > 97 ? 0 : 90 }}>
      <b>{active[3]} · {stamp(active[0])} UTC</b>
      <small>{addressLabel(active[2], addresses[active[2]])}</small>
      <div>Позиция <Amount value={active[4]} signed /></div>
      <div>Накоплено <Amount value={active[1]} signed /></div>
    </div>}
  </div>;
}

export function Chart({ rows, addresses }) {
  return <Paper className="panel graph" variant="outlined">
    <PanelHead title="Накопленный PnL"><span className="legend"><Activity size={15} /> USDC</span></PanelHead>
    <div className="hint">По закрытым позициям · {rows.length} · UTC</div>
    {rows.length ? <Plot rows={rows} addresses={addresses} /> : <Empty>Нет закрытых позиций с полным расчётом</Empty>}
  </Paper>;
}
