from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
import re
import tomllib

ROOT = Path(__file__).resolve().parent
DEFAULT_DB = Path.home() / ".pf-analytics" / "analytics.db"


@dataclass(frozen=True)
class Wallet:
    name: str
    address: str
    hedge: bool = False
    display_address: str = ""
    exclude_from_calls: bool = False
    solana: str = ""
    network_expenses: bool = True
    exclude_from_deposits: bool = False


@dataclass(frozen=True)
class CallGroup:
    leader: str
    followers: tuple[str, ...]
    observers: tuple[str, ...] = ()


@dataclass(frozen=True)
class ArchivedGroup:
    leader: str
    followers: tuple[str, ...]
    until: int  # First millisecond of the new assignment, UTC.


@dataclass(frozen=True)
class CallReward:
    leader: str
    coin: str
    start: int  # Opening of this caller's position, in UTC milliseconds.
    amounts_usd: tuple[Decimal, ...]


@dataclass(frozen=True)
class Config:
    network: str
    wallets: tuple[Wallet, ...]  # hedge first
    match_seconds: int = 30
    refresh_seconds: int = 60
    call_leader: str | None = None
    observers: tuple[Wallet, ...] = ()  # Never take part in PnL, hedging or live positions.
    call_groups: tuple[CallGroup, ...] = ()
    call_history: tuple[ArchivedGroup, ...] = ()
    call_rewards: tuple[CallReward, ...] = ()
    expenses_from: int | None = None
    deposits_from: int | None = None

    def __post_init__(self):
        if self.call_history:
            self._validate_history()
        if self.call_rewards:
            self._validate_rewards()
        if not self.call_groups:
            return
        if self.call_leader is not None:
            raise ValueError("Используйте либо call_leader, либо [[call_groups]].")
        sources = {w.name for w in self.wallets if not w.hedge and not w.exclude_from_calls}
        observers = {w.name for w in self.observers}
        assigned = set()
        for group in self.call_groups:
            for name in (group.leader, *group.followers):
                if name not in sources:
                    raise ValueError(f"{name} не входит в список источников для коллов.")
                if name in assigned:
                    raise ValueError(f"{name} уже участвует в группе коллов.")
                assigned.add(name)
            for name in group.observers:
                if name not in observers:
                    raise ValueError(f"Внешний счёт {name} не найден или уже закреплён.")
                observers.remove(name)
        if observers:
            raise ValueError("Укажите группу для внешних счетов " + ", ".join(sorted(observers)))

    def _validate_history(self):
        # A previous leader and their followers now belong to current groups as followers.
        eligible = {name for group in self.groups for name in group["followers"]}
        for group in self.call_history:
            if type(group.until) is not int or group.until <= 0:
                raise ValueError("Для архивной группы укажите дату перехода.")
            for name in (group.leader, *group.followers):
                if name not in eligible:
                    raise ValueError(f"{name} должен быть текущим тейлером и встречаться в архиве один раз.")
                eligible.remove(name)

    def _validate_rewards(self):
        active = {group["leader"] for group in self.groups}
        archived = {group.leader: group.until for group in self.call_history}
        seen = set()
        for reward in self.call_rewards:
            if type(reward.start) is not int or reward.start <= 0:
                raise ValueError("Укажите дату открытия позиции в [[call_rewards]].")
            if reward.leader not in active and reward.start >= archived.get(reward.leader, 0):
                raise ValueError(f"{reward.leader} не был коллером на дату награды в [[call_rewards]].")
            if not reward.coin or not reward.coin.isprintable() or any(ch.isspace() for ch in reward.coin):
                raise ValueError("Укажите тикер без пробелов в [[call_rewards]].")
            if not reward.amounts_usd or any(not x.is_finite() or x <= 0 for x in reward.amounts_usd):
                raise ValueError("В amounts_usd нужны положительные суммы наград.")
            key = reward.leader, reward.coin, reward.start
            if key in seen:
                raise ValueError("Повтор колла в [[call_rewards]]. Объедините его выплаты в одном amounts_usd.")
            seen.add(key)

    @property
    def groups(self):
        """One JSON representation for explicit groups and old single-leader configs."""
        groups = self.call_groups
        if self.call_leader:
            followers = tuple(w.name for w in self.wallets if not w.hedge
                              and w.name != self.call_leader and not w.exclude_from_calls)
            groups = (CallGroup(self.call_leader, followers, tuple(self.observer_addresses)),)
        return [dict(leader=g.leader, followers=list(g.followers), observers=list(g.observers))
                for g in groups]

    @property
    def history(self):
        return [dict(leader=g.leader, followers=list(g.followers), until=g.until, observers=[])
                for g in self.call_history]

    @property
    def rewards(self):
        # Match the JSON representation in the cached book without converting through float.
        return [dict(leader=r.leader, coin=r.coin, start=r.start, amountsUsd=list(map(str, r.amounts_usd)))
                for r in self.call_rewards]

    @property
    def observer_addresses(self):
        return {w.name: w.display_address or w.address for w in self.observers}

    @property
    def host(self):
        return "api.hyperliquid.xyz" if self.network == "mainnet" else "api.hyperliquid-testnet.xyz"

    @property
    def hedge(self):
        return self.wallets[0].name

    @property
    def call_excluded(self):
        return [w.name for w in self.wallets if w.exclude_from_calls]

    @property
    def scope(self):
        return self.network + ":" + ",".join(w.address for w in self.wallets)

    @property
    def accounts(self):
        # Preserve the user's casing in the UI. API requests and database IDs stay lowercase.
        return [dict(name=w.name, address=w.display_address or w.address, hedge=w.hedge)
                for w in self.wallets]


def _call_groups(raw):
    if not isinstance(raw, list) or not raw:
        raise ValueError("Укажите хотя бы одну группу в [[call_groups]].")
    groups = []
    for row in raw:
        if (not isinstance(row, dict) or set(row) - {"leader", "followers", "observers"}
                or not isinstance(row.get("leader"), str)):
            raise ValueError("Проверьте поля [[call_groups]] и имя лидера.")
        followers, observers = row.get("followers"), row.get("observers", [])
        for names in (followers, observers):
            if not isinstance(names, list) or not all(isinstance(n, str) for n in names):
                raise ValueError("В followers и observers ожидаются списки имён счетов.")
        groups.append(CallGroup(row["leader"], tuple(followers), tuple(observers)))
    return tuple(groups)


def _utc_ms(value, field):
    if not isinstance(value, datetime) or value.tzinfo is None or value.microsecond % 1000:
        raise ValueError(f"Для {field} укажите время с часовым поясом до миллисекунд, например 2026-12-29T16:53:24.584Z.")
    delta = value - datetime(1970, 1, 1, tzinfo=timezone.utc)
    return delta // timedelta(milliseconds=1)


def _call_history(raw):
    if not isinstance(raw, list):
        raise ValueError("Ожидается список [[call_history]].")
    history = []
    for row in raw:
        if (not isinstance(row, dict) or set(row) != {"leader", "followers", "until"}
                or not isinstance(row["leader"], str) or not isinstance(row["followers"], list)
                or not all(isinstance(name, str) for name in row["followers"])):
            raise ValueError("В [[call_history]] укажите leader, followers и until.")
        history.append(ArchivedGroup(row["leader"], tuple(row["followers"]), _utc_ms(row["until"], "until")))
    return tuple(history)


def _call_rewards(raw):
    if not isinstance(raw, list):
        raise ValueError("Ожидается список [[call_rewards]].")
    rewards = []
    for row in raw:
        if (not isinstance(row, dict) or set(row) != {"leader", "coin", "start", "amounts_usd"}
                or not isinstance(row["leader"], str) or not isinstance(row["coin"], str)):
            raise ValueError("В [[call_rewards]] укажите leader, coin, start и amounts_usd.")
        values = row["amounts_usd"]
        if not isinstance(values, list) or not all(type(x) in (int, Decimal) for x in values):
            raise ValueError("В amounts_usd ожидается список чисел.")
        rewards.append(CallReward(row["leader"], row["coin"], _utc_ms(row["start"], "start"),
                                  tuple(Decimal(x) for x in values)))
    return tuple(rewards)


def _wallet(row, role):
    fields = {"address", "name"}
    allowed = fields.copy()
    if role != "observer":
        allowed.update({"solana", "network_expenses", "exclude_from_deposits"})
    if role == "source":
        allowed.add("exclude_from_calls")
    if not isinstance(row, dict) or not fields <= row.keys() <= allowed:
        raise ValueError("Проверь поля счёта в config.toml. Обязательны name и address.")
    excluded = row.get("exclude_from_calls", False)
    if not isinstance(excluded, bool):
        raise ValueError("Для exclude_from_calls укажи true или false.")
    addr, name = str(row["address"]).lower(), str(row["name"]).strip()
    if not re.fullmatch("0x[0-9a-f]{40}", addr) or not int(addr, 16):
        raise ValueError("Нужен публичный адрес 0x и 40 шестнадцатеричных цифр.")
    if not name or len(name) > 40 or not name.isprintable():
        raise ValueError("Некорректное имя счёта.")
    solana = row.get("solana", "")
    enabled = row.get("network_expenses", True)
    if not isinstance(enabled, bool):
        raise ValueError("Для network_expenses укажи true или false.")
    exclude_from_deposits = row.get("exclude_from_deposits", False)
    if not isinstance(exclude_from_deposits, bool):
        raise ValueError("Для exclude_from_deposits укажи true или false.")
    if not isinstance(solana, str) or (solana and not re.fullmatch("[1-9A-HJ-NP-Za-km-z]{32,44}", solana)):
        raise ValueError("Проверьте публичный адрес Solana.")
    return Wallet(name=name, address=addr, hedge=role == "hedge", display_address=row["address"], solana=solana,
                  exclude_from_calls=excluded, network_expenses=enabled,
                  exclude_from_deposits=exclude_from_deposits)


def _accounts(raw):
    sources = raw.get("sources")
    if not isinstance(sources, list) or not sources:
        raise ValueError("Нужен хотя бы один источник.")
    external = raw.get("call_observers", [])
    if not isinstance(external, list):
        raise ValueError("Для каждого внешнего адреса нужен блок [[call_observers]].")
    hedge = _wallet(raw.get("hedge"), "hedge")
    wallets = (hedge, *(_wallet(row, "source") for row in sources))
    observers = tuple(_wallet(row, "observer") for row in external)
    accounts = wallets + observers
    solana = [w.solana for w in wallets if w.solana]
    if len(set(solana)) != len(solana):
        raise ValueError("Укажите каждый адрес Solana только один раз.")
    if (len({w.address for w in accounts}) != len(accounts)
            or len({w.name.casefold() for w in accounts}) != len(accounts)):
        raise ValueError("Адреса и имена должны быть уникальными.")
    return wallets, observers


def load_config(path=ROOT / "config.toml"):
    with Path(path).open("rb") as f:
        raw = tomllib.load(f, parse_float=Decimal)
    if raw.get("network") not in ("mainnet", "testnet"):
        raise ValueError("Укажи сеть mainnet или testnet.")
    wallets, observers = _accounts(raw)
    match, refresh = raw.get("match_seconds", 30), raw.get("refresh_seconds", 60)
    if type(match) is not int or not 1 <= match <= 300:
        raise ValueError("match_seconds должен быть от 1 до 300.")
    if type(refresh) is not int or refresh < 30:
        raise ValueError("refresh_seconds должен быть не меньше 30.")
    leader = raw.get("call_leader")
    if leader is not None and leader not in [w.name for w in wallets if not w.hedge]:
        raise ValueError("call_leader должен совпадать с именем одного из источников Pump.fun.")
    groups = _call_groups(raw["call_groups"]) if "call_groups" in raw else ()
    if observers and not (leader or groups):
        raise ValueError("Для сверки с внешними адресами укажите коллера.")
    return Config(network=raw["network"], wallets=wallets, match_seconds=match, refresh_seconds=refresh,
                  expenses_from=_utc_ms(raw["expenses_from"], "expenses_from") if "expenses_from" in raw else None,
                  deposits_from=_utc_ms(raw["deposits_from"], "deposits_from") if "deposits_from" in raw else None,
                  call_leader=leader, observers=observers, call_groups=groups,
                  call_history=_call_history(raw.get("call_history", [])),
                  call_rewards=_call_rewards(raw.get("call_rewards", [])))
