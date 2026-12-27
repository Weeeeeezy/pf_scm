import { Paper, Tooltip } from '@mui/material';
import { ArrowLeftRight, ChartNoAxesCombined, CircleCheck, CircleDashed, Clock3,
  Link2, RadioTower, ReceiptText, Unlink2, Wallet } from 'lucide-react';
import { Amount, PanelHead } from './parts.jsx';
import { CallTotal } from './margin.jsx';
import { number } from './format.js';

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

function FeesMetric({ totals }) {
  return <Metric icon={ReceiptText} title="Комиссии" value={<Amount value={totals.fees} />}>
    Из них builder fee · <Amount value={totals.builder} />
  </Metric>;
}

export function Metrics({ section, data, margin }) {
  const { all, mirrored, other, closed, opened, cycles } = data;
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
      <FeesMetric totals={other} />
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
      <FeesMetric totals={all} />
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
