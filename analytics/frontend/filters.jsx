import { Button, MenuItem, Select, TextField } from '@mui/material';
import { CalendarDays, ChevronDown, Layers, RotateCcw, Wallet } from 'lucide-react';
import { addressLabel, DAY, day } from './format.js';

const periods = { all: 'Всё время', '1': 'Сегодня', '7': '7 дней', '30': '30 дней', dates: 'Выбрать даты' };
export const initialFilters = { source: '', wallet: '', coin: '', period: 'all', first: '', last: '' };

function Filter({ label, value, options, onChange, icon: Icon, addresses }) {
  const names = new Map(options);
  return <Select size="small" className="filter" displayEmpty value={names.has(value) ? value : ''}
    inputProps={{ 'aria-label': label }} IconComponent={ChevronDown}
    onChange={event => onChange(event.target.value)}
    renderValue={key => <span className="filter-label"><Icon size={16} />
      {addresses && key ? addressLabel(key, addresses[key]) : names.get(key)}</span>}>
    {options.map(([key, title]) =>
      <MenuItem key={key} value={key} className="choice">
        <span>{title}</span>{addresses?.[key] && <code>{addresses[key]}</code>}
      </MenuItem>)}
  </Select>;
}

export function Filters({ data, history, filters, setFilters }) {
  const scope = history ? 'wallet' : 'source';
  const people = history ? [...data.sources, data.hedge] : data.sources;
  function change(name, value) {
    const next = { ...filters, [name]: value };
    if (name === 'period' && value === 'dates' && !next.first && !next.last) {
      next.first = day(data.asof - 6 * DAY);
      next.last = day(data.asof);
    }
    setFilters(next);
  }
  return <div className="filters">
    <Filter label={history ? 'Счёт' : 'Источник'} value={filters[scope]} icon={Wallet}
      options={[[ '', history ? 'Все счета' : 'Все источники' ], ...people.map(name => [name, name])]}
      onChange={v => change(scope, v)} addresses={data.addresses} />
    <Filter label="Контракт" value={filters.coin} icon={Layers}
      options={[[ '', 'Все контракты' ], ...data.coins.map(name => [name, name])]}
      onChange={v => change('coin', v)} />
    <Filter label="Период" value={filters.period} icon={CalendarDays}
      options={['all', '1', '7', '30', 'dates'].map(key => [key, periods[key]])}
      onChange={v => change('period', v)} />
    {(filters[scope] || filters.coin || filters.period !== 'all') &&
      <Button size="small" startIcon={<RotateCcw size={14} />}
        onClick={() => setFilters(initialFilters)}>Сбросить</Button>}
    {filters.period === 'dates' && <div className="dates">
      {['first', 'last'].map(key => <TextField key={key} type="date" size="small"
        label={key === 'first' ? 'С' : 'По'} value={filters[key]}
        slotProps={{ inputLabel: { shrink: true } }} onChange={e => change(key, e.target.value)} />)}
    </div>}
  </div>;
}
