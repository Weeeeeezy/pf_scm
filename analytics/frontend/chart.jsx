import { useId, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { Paper } from '@mui/material';
import { Activity } from 'lucide-react';
import { Amount, Empty, PanelHead } from './parts.jsx';
import { addressLabel, number, stamp, day } from './format.js';

function plotGeometry(rows, width) {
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
  const guides = [0, 1, 2, 3, 4].map(i => {
    const value = high - span * i / 4;
    return { top: y(value), label: number(value, digits) };
  });

  // Keep the full curve, sampling only its visible markers and time labels.
  const singleDay = day(rows[0][0]) === day(rows.at(-1)[0]);
  const step = Math.max(1, Math.ceil(rows.length * 82 / (right - left)));
  const stride = Math.ceil(rows.length / 80);
  const markers = [];
  rows.forEach(([time, total, name, coin], index) => {
    const n = index + 1;
    const last = n === rows.length;
    const tick = last || (n % step === 0 && rows.length - n >= step);
    if (!tick && n % stride) return;
    const timestamp = stamp(time);
    const label = [timestamp, name, coin, number(total), 'USDC'].join(' ');
    const caption = tick && (singleDay ? timestamp.slice(8) : timestamp.slice(0, 5));
    markers.push({ n, last, label, caption, cx: x(n), cy: y(total) });
  });
  return { left, right, x, y, line, guides, markers };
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
  const { left, right, x, y, line, guides, markers } =
    useMemo(() => plotGeometry(rows, width), [rows, width]);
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
      {guides.map(({ top, label }, i) => <g key={i}>
        <line className="guide" x1={left} x2={right} y1={top} y2={top} />
        <text x={left - 12} y={top + 4} textAnchor="end">{label}</text>
      </g>)}
      <path d={line + ' L' + right + ' 175 L' + left + ' 175 Z'} fill={'url(#' + gradient + ')'} />
      <path d={line} fill="none" stroke="#ad9dff" strokeWidth="2.6" strokeLinejoin="round" />
      <text x={left} y="198">Старт</text>
      {markers.map(({ n, last, label, caption, cx, cy }) => <g key={n}>
        {caption && <text x={cx} y="198" textAnchor={last ? 'end' : 'middle'}>{caption}</text>}
        <circle tabIndex={0} aria-label={label} onFocus={() => setHover(n)} onBlur={() => setHover(null)}
          cx={cx} cy={cy} r={last ? 4.8 : 3.8} fill="#b9acff" stroke="#171c26" strokeWidth="1.5" />
      </g>)}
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
