import { Paper, Tooltip } from '@mui/material';
import { ArrowRight, ChartNoAxesCombined, RadioTower, ReceiptText, Wallet } from 'lucide-react';
import { Amount, PanelHead } from './parts.jsx';
import { CallTotal } from './margin.jsx';
import { leaderLabel } from './call-view.js';
import { usedPercent } from './balances.js';
import { number, stamp } from './format.js';
import { NetworkCosts } from './expenses.jsx';
import { profitSummary } from './profit.js';

export function Metric({ icon: Icon, title, value, children }) {
  return <Paper variant="outlined" className="metric">
    <div className="metric-name"><Icon size={17} />{title}</div>
    <div className="metric-value">{value}</div>
    <div className="hint">{children}</div>
  </Paper>;
}

function CallMarginCard({ calls }) {
  const leaders = calls.groups.map(leaderLabel).join(', ');
  return <Tooltip describeChild title={'Входы и доборы тейлеров в обе стороны по коллам ' + leaders +
    ' за выбранный период. Исключены выходы, собственные сделки коллера, ' +
    (calls.excluded.length ? calls.excluded.join(', ') + ', ' : '') + 'внешние счета и хедж.'}>
    <div className="margin-card call-margin">
      <Metric icon={RadioTower} title="Маржа входов по коллам" value={<CallTotal item={calls} />}>
        {calls.missing ? 'Нет данных о плече' : <>Входы и доборы · {calls.fills}</>}
        {calls.bySignal && <a className="call-jump" href="#results">
          По каждому коллу <ArrowRight size={13} />
        </a>}
      </Metric>
    </div>
  </Tooltip>;
}

function FeesMetric({ totals, expenses }) {
  if (expenses?.accounts.length) {
    return <NetworkCosts expenses={expenses} totals={totals}>
      <Metric icon={ReceiptText} title={expenses.partial ? 'Комиссии · неполные данные' : 'Все комиссии'}
        value={<Amount value={expenses.totalFees} />}>
        Торги {number(totals.fees, 2)} · Бридж и сеть {number(expenses.total, 2)} USDC
      </Metric>
    </NetworkCosts>;
  }
  return <Tooltip describeChild title="Комиссии исполненных сделок Pump.fun и Hyper. Builder fee уже включён. Бридж, газ, переводы и вывод средств сюда не входят.">
    <div className="fees-card">
      <Metric icon={ReceiptText} title="Торговые комиссии" value={<Amount value={totals.fees} />}>
        Из них builder fee · <Amount value={totals.builder} />
      </Metric>
    </div>
  </Tooltip>;
}

function CapitalMetric({ live, wallets }) {
  const { total, solana } = wallets;
  const used = live?.fresh ? live.totalMargin : null;
  const percent = usedPercent(total.balance, used);
  return <Tooltip describeChild title="Доля занятой маржи от общего баланса всех своих счетов, включая USDC на Solana. Средства на Solana не обеспечивают позиции на бирже. Фильтры отчёта здесь не действуют.">
    <div className="capital-card">
      <Metric icon={Wallet} title="Всего задействовано" value={<Amount value={used} digits={2} min={2} />}>
        {used == null ? 'Ждём свежих данных по всем счетам' : <>
          <div className="capital-split">
            <span>Pump.fun <Amount value={live.pumpMargin} digits={2} min={2} /></span>
            <span>Hyper <Amount value={live.hedgeMargin} digits={2} min={2} /></span>
          </div>
          {total.balance == null ? 'Баланс уточняется' :
            <>Баланс <Amount value={total.balance} digits={2} min={2} />
              {percent != null && <> · Занято {number(percent, 1)}%</>}</>}
          {solana.count > 0 && <div>
            {solana.missing.length ? 'Ждём баланс Solana' :
              <>Из них на Solana <Amount value={total.solana} digits={2} min={2} /></>}
            {solana.stale.length > 0 && <span className="caution"> · Устарело</span>}
          </div>}
        </>}
        {live?.staleSince && <span className="snapshot-note">Устарело · {stamp(live.staleSince)} UTC</span>}
      </Metric>
    </div>
  </Tooltip>;
}

function ProfitMetric({ data }) {
  const { all, rewards, expenses } = data;
  const { value, title, notice } = profitSummary(rewards, expenses);
  const beforeRewards = expenses?.accounts.length ? expenses.net : all.net;
  return <Metric icon={ChartNoAxesCombined} title={title}
    value={<Amount value={value} signed unit="USD" digits={2} min={2} />}>
    <div className="profit-line">До наград <Amount value={beforeRewards} signed digits={2} min={2} /></div>
    <div className="profit-line">Награды за коллы <Amount value={rewards.totalUsd} signed unit="USD" digits={2} min={2} /></div>
    {notice && <span className="snapshot-note">{notice}</span>}
  </Metric>;
}

export function Metrics({ data, live, wallets }) {
  const { all } = data;
  const margin = all.pumpMargin;
  return <div className="metrics">
    <ProfitMetric data={data} />
    <FeesMetric totals={all} expenses={data.expenses} />
    <CapitalMetric live={live} wallets={wallets} />

    {data.calls ? <CallMarginCard calls={data.calls} /> :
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

export function Results({ totals, mirrored, calls = false }) {
  const closed = totals?.closedBreakdown;
  if (!closed) return null;
  const loss = +totals.net < 0;
  const profit = +totals.net > 0;
  return <Paper variant="outlined" className="panel results">
    <div className="result-scope">
      <b>{calls ? 'Позиции с коллом' : 'Результат позиций'}</b>
      <small>Закрыто · {closed.count} &nbsp; С учётом комиссий и фандинга</small>
      {mirrored && <small>По зеркалам · <Amount value={mirrored.net} signed /></small>}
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

function Rewards({ rewards, expenses }) {
  return <div className="rewards">
    <div className="reward-total">
      <b>Награды за коллы</b>
      <Amount value={rewards.totalUsd} signed unit="USD" digits={2} min={2} />
    </div>
    {rewards.rows.map(row => <div className="reward-line" key={[row.leader, row.coin, row.start].join('/')}>
      <span title={stamp(row.start, true) + ' UTC'}>{row.leader} · {row.coin} · {stamp(row.start).slice(0, 5)}</span>
      <span>{row.amountsUsd.map(v => number(v, 2, false, 2)).join(' + ')} USD</span>
    </div>)}
    <div className="reward-net">
      <b>Итог с наградами</b>
      <Amount value={profitSummary(rewards, expenses).value} signed unit="USD" digits={2} min={2} />
    </div>
    <small>{expenses ? 'Учтены подтверждённые сетевые затраты. ' : ''}Награды внесены вручную. 1 USDC = 1 USD.</small>
  </div>;
}

export function Costs({ costs: m, rewards, expenses }) {
  const extra = expenses?.accounts.length ? expenses : null;
  const share = +m.fees > 0 ? 100 * +m.pumpFees / +m.fees : null;
  const split = share !== null && share >= 0 && share <= 100;
  return <Paper className="panel costs" variant="outlined">
    <PanelHead title="Доходы и расходы"><ReceiptText size={17} className="subtle" /></PanelHead>
    <div className="fee-lines">
      <div><span>До затрат</span><Amount value={m.gross} signed /></div>
      <div><span><i className="swatch" />Комиссии Pump.fun</span><Amount value={m.pumpFees} /></div>
      <div><span><i className="swatch b" />Комиссии хеджа</span><Amount value={m.hedgeFees} /></div>
      {!extra && split && <Tooltip title={'Pump.fun ' + number(share, 1) + '% · Хедж ' + number(100 - share, 1) + '%'}>
        <div className="fee-meter"><i style={{ width: share + '%' }} /></div>
      </Tooltip>}
      {extra && <>
        <div><span>Бридж с активацией</span><Amount value={extra.bridge} /></div>
        <div><span>Газ и переводы</span><Amount value={extra.other} /></div>
      </>}
      <div><span>Фандинг</span><Amount value={m.funding} signed digits={8} /></div>
      {extra && <div><span>Затраты с фандингом</span><Amount value={extra.totalCosts} /></div>}
      <div className="fee-total"><b>{extra ? 'После затрат' : 'Торговый PnL'}</b><Amount value={extra ? extra.net : m.net} signed /></div>
      <div className="hint"><span>На 1 000 USDC оборота Pump.fun</span><Amount value={extra ? extra.costPer1000 : m.costPer1000} digits={3} /></div>
      {extra?.partial && <small className="caution">Сетевые расходы учтены частично</small>}
      {!extra && expenses?.skipped.length > 0 && <small>Сетевые затраты для этого счёта отключены.</small>}
    </div>
    {rewards && <Rewards rewards={rewards} expenses={extra} />}
  </Paper>;
}
