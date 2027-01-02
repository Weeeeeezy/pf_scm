import { useState } from 'react';
import { Button, IconButton, Paper, TableCell as Cell, TableRow as Row, Tooltip } from '@mui/material';
import { ArrowDown, ArrowRight, ArrowUp, ChevronDown, ChevronRight, ChevronsDownUp, ChevronsUpDown,
  CircleAlert, CircleCheck, Clock3, Layers, ShieldCheck, Wallet } from 'lucide-react';
import { Account, Amount, GridTable, PanelHead, Quantity, Usd } from './parts.jsx';
import { leverageLabel, number, stamp } from './format.js';
import { usedPercent } from './balances.js';
import { HedgeRisk } from './risk.jsx';
import { DepositCell, DepositDialog, DepositSummary } from './deposits.jsx';

function Funds({ value }) {
  return <Amount value={value} digits={2} min={2} />;
}

function Usage({ account, compact = false }) {
  const ratio = usedPercent(compact ? account.trading : account.balance, account.margin);
  if (ratio == null) return <span className="subtle">—</span>;
  const digits = compact ? 1 : 2;
  const rounded = number(ratio, digits, false, compact ? 0 : digits);
  const nearFull = ratio < 100 && ratio >= 100 - 0.5 * 10 ** -digits;
  return <span className={compact ? 'balance-usage' : 'wallet-share'}>
    <span className="usage-track" aria-hidden="true"><i style={{ width: Math.max(0, Math.min(100, ratio)) + '%' }} /></span>
    <span>{compact && 'Занято '}{nearFull ? '<100' : rounded}%</span>
  </span>;
}

export function HedgeCard({ account, notional, risk, staleSince }) {
  return <Paper variant="outlined" className="panel hedge-funds">
    <div className="hedge-title">
      <h2><ShieldCheck size={19} />Хедж на {account.name}</h2>
      <Usage account={account} compact />
    </div>
    <div className="hedge-money">
      <div><small>Торговый баланс</small><Funds value={account.trading} /></div>
      <div><small>Маржа в хедже</small><Funds value={account.margin} /></div>
      {staleSince && <small className="snapshot-note">Баланс и позиции устарели · {stamp(staleSince)} UTC</small>}
    </div>
    <div className="hedge-notional">
      <span>Стоимость открытых позиций</span><Usd value={notional} />
    </div>
    <HedgeRisk risk={risk} />
    <a className="accounts-link" href="#accounts">Все счета и позиции <ArrowRight size={15} /></a>
  </Paper>;
}

function Summary({ title, icon: Icon, account, variant, hasSolana }) {
  return <Paper variant="outlined" className={'panel wallet-summary ' + variant}>
    <h2><Icon size={18} />{title}</h2>
    <div className="wallet-used"><Funds value={account.margin} /></div>
    <Usage account={account} />
    <div className="wallet-breakdown">
      <div><small>Общий баланс</small><Funds value={account.balance} /></div>
      <div className={account.remaining < 0 ? 'loss' : ''}><small>Остаток</small><Funds value={account.remaining} /></div>
    </div>
    <div className="wallet-split">
      <span>Торговый <Funds value={account.trading} /></span>
      <span>Solana {hasSolana ? <Funds value={account.solana} /> : '· Нет адреса'}</span>
    </div>
  </Paper>;
}

function PositionTag({ position }) {
  const { coin, size, usd, hedge } = position;
  const long = +size > 0;
  const Direction = long ? ArrowUp : ArrowDown;
  const Status = hedge.tone === 'gain' ? CircleCheck : hedge.tone === 'caution' ? CircleAlert : Clock3;
  const side = size == null ? 'Сторона неизвестна' : long ? 'Лонг' : 'Шорт';
  return <Tooltip arrow title={<>{side} {coin} · <Usd value={usd} /> · {hedge.label} по тикеру</>}>
    <span className="wallet-tag">
      {size != null && <Direction size={14} className={long ? 'gain' : 'loss'} aria-label={side} />}
      {coin}<Status size={13} className={hedge.tone} aria-label={hedge.label} />
    </span>
  </Tooltip>;
}

function PositionDetails({ positions, columns }) {
  return <Row className="wallet-details"><Cell colSpan={columns}>
    {positions.map(({ coin, size, usd, margin, leverage, hedge }) => <div key={coin} className="wallet-leg">
      <div><b>{coin}</b> {size != null && <span className={+size > 0 ? 'gain' : 'loss'}>{+size > 0 ? 'Лонг' : 'Шорт'}</span>}</div>
      <div><small>Количество</small><Quantity value={size == null ? null : Math.abs(+size)} coin={coin} /></div>
      <div><small>Стоимость</small><Usd value={usd} /></div>
      <div><small>Маржа</small><Funds value={margin} /></div>
      <div><small>Плечо</small>{leverageLabel(leverage)}</div>
      <div className={hedge.tone}><small>Общий хедж по {coin}</small>
        {hedge.label}{hedge.delta != null && <> · Разница <Quantity value={hedge.delta} coin={coin} signed /></>}
      </div>
    </div>)}
  </Cell></Row>;
}

function SolanaBalance({ account }) {
  const { solanaAddress, solanaTime, solana, solanaFresh } = account;
  if (!solanaAddress) return <small>Нет адреса</small>;
  const time = solanaTime ? stamp(solanaTime) + ' UTC' : 'Ждём данные';
  return <Tooltip arrow title={<>{solanaAddress}<br />{time}</>}>
    <span className={solanaFresh ? '' : 'caution'}>
      {solana == null ? '—' : number(solana, 2, false, 2)}
      {solana != null && !solanaFresh && <Clock3 size={13} aria-label="Устарело" />}
    </span>
  </Tooltip>;
}

function BalanceRow({ account, open, onToggle, columns, deposits, onDeposit }) {
  const { name, positions, hedge, balance, margin, remaining, notional } = account;
  const expandable = !!positions?.length;
  return <>
    <Row className={'wallet-row ' + (hedge ? 'hyper' : 'pump')} hover={expandable}
      onClick={expandable ? onToggle : undefined}>
      <Cell><div className="wallet-id">
        <IconButton size="small" disabled={!expandable} aria-expanded={expandable ? open : undefined}
          aria-label={(open ? 'Свернуть позиции ' : 'Показать позиции ') + name}>
          {open ? <ChevronDown size={18} /> : <ChevronRight size={18} />}
        </IconButton>
        <Account name={name} />
      </div></Cell>
      {deposits && <DepositCell account={deposits.accounts.find(a => a.name === name)} onOpen={onDeposit} />}
      <Cell align="right" data-label="Общий баланс, USDC" className="wallet-balance">{number(balance, 2, false, 2)}</Cell>
      <Cell align="right" data-label="Торговый, USDC" className="wallet-trading">{number(account.trading, 2, false, 2)}</Cell>
      <Cell align="right" data-label="Solana, USDC" className="wallet-solana"><SolanaBalance account={account} /></Cell>
      <Cell align="right" data-label="Занято, USDC" className="wallet-margin">{number(margin, 2, false, 2)}</Cell>
      <Cell align="right" data-label="Доля баланса" className="wallet-ratio"><Usage account={account} /></Cell>
      <Cell align="right" data-label="Остаток, USDC">
        <span className={remaining < 0 ? 'loss' : ''}>{number(remaining, 2, false, 2)}</span>
      </Cell>
      <Cell align="right" data-label="Позиции, USD" className="wallet-value">{number(notional, 2, false, 2)}</Cell>
      <Cell className="wallet-instruments">
        {expandable ? <div className="wallet-tags">
          {positions.map(p => <PositionTag key={p.coin} position={p} />)}
        </div> : <small>{positions ? 'Нет открытых позиций' : 'Нет свежих данных'}</small>}
      </Cell>
    </Row>
    {open && expandable && <PositionDetails positions={positions} columns={columns} />}
  </>;
}

const timeLabel = time => time ? stamp(time).slice(-8) : '—';

export function Wallets({ wallets, staleSince, deposits }) {
  const { rows, pump, hyper, total, solana, balanceTime, marginTime } = wallets;
  const [expanded, setExpanded] = useState([]);
  const [picked, setPicked] = useState(null);
  const columns = ['Счёт и адрес', ...(deposits ? ['>Депозиты'] : []), '>Всего, USDC', '>Торговый',
    '>Solana', '>Занято', '>Доля', '>Остаток', '>Позиции, USD', 'Тикеры и хедж'];
  const active = rows.filter(row => row.positions?.length).map(row => row.name);
  const allOpen = active.length > 0 && active.every(name => expanded.includes(name));
  const toggle = name => setExpanded(prev => prev.includes(name) ? prev.filter(n => n !== name) : [...prev, name]);
  return <>
    {staleSince && <div className="previous-query" role="status">
      Последний снимок счетов · {stamp(staleSince)} UTC. Балансы и сверка хеджа устарели.
    </div>}
    {(solana.missing.length > 0 || solana.stale.length > 0) && <div className="previous-query" role="status">
      {!!solana.missing.length && <>Ждём баланс Solana для {solana.missing.join(', ')}. </>}
      {!!solana.stale.length && <>В итогах последние известные остатки Solana для {solana.stale.join(', ')}. Данные устарели.</>}
    </div>}
    <div className="wallet-summaries">
      <Summary title="Занято на Pump.fun" icon={Wallet} account={pump} variant="pump"
        hasSolana={rows.some(row => !row.hedge && row.solanaAddress)} />
      <Summary title={'Занято на ' + hyper.name} icon={ShieldCheck} account={hyper} variant="hyper" hasSolana={!!hyper.solanaAddress} />
      <Summary title="Всего занято" icon={Layers} account={total} variant="combined" hasSolana={solana.count > 0} />
    </div>
    {deposits && <DepositSummary deposits={deposits} onOpen={setPicked} />}
    {deposits && picked != null && <DepositDialog deposits={deposits} picked={picked} onClose={() => setPicked(null)} />}
    <Paper className="panel wallet-panel" variant="outlined">
      <PanelHead title="По счетам" count={rows.length}>
        <Tooltip title="Время самой ранней проверки по каждому показателю. Балансы и маржа в USDC, стоимость позиций в USD.">
          <small>Торговый · {timeLabel(balanceTime)} &nbsp; Solana · {timeLabel(solana.time)} &nbsp; Маржа · {timeLabel(marginTime)} UTC</small>
        </Tooltip>
        <Button size="small" disabled={!active.length} onClick={() => setExpanded(allOpen ? [] : active)}
          startIcon={allOpen ? <ChevronsDownUp size={16} /> : <ChevronsUpDown size={16} />}>
          {allOpen ? 'Свернуть все' : 'Раскрыть все'}
        </Button>
      </PanelHead>
      <GridTable title="Счета, позиции и хедж" className="wallet-table" columns={columns}>
        {rows.map(account => <BalanceRow key={account.name} account={account} columns={columns.length}
          deposits={deposits} onDeposit={setPicked}
          open={expanded.includes(account.name)} onToggle={() => toggle(account.name)} />)}
      </GridTable>
      <div className="ticker-note">
        Общий баланс складывается из торгового баланса и USDC на Solana. Без привязанного адреса учитывается только торговый баланс.
        Остаток равен общему балансу за вычетом маржи. USDC на Solana не обеспечивают позиции до перевода на биржу.
        Хедж общий по тикеру с учётом встречных позиций Pump.fun.
      </div>
      {(total.balance == null || total.margin == null || total.notional == null) && <div className="ticker-note">
        Прочерк означает, что данных пока нет. Итоги появятся, когда значения будут по всем счетам группы.
      </div>}
    </Paper>
  </>;
}
