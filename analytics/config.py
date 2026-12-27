from dataclasses import dataclass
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


@dataclass(frozen=True)
class CallGroup:
    leader: str
    followers: tuple[str, ...]
    observers: tuple[str, ...] = ()


@dataclass(frozen=True)
class Config:
    network: str
    wallets: tuple[Wallet, ...]  # hedge first
    match_seconds: int = 30
    refresh_seconds: int = 60
    call_leader: str | None = None
    observers: tuple[Wallet, ...] = ()  # Never take part in PnL, hedging or live positions.
    call_groups: tuple[CallGroup, ...] = ()

    def __post_init__(self):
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


def _wallet(row, role):
    fields = {"address", "name"}
    allowed = fields | {"exclude_from_calls"} if role == "source" else fields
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
    return Wallet(name=name, address=addr, hedge=role == "hedge", display_address=row["address"],
                  exclude_from_calls=excluded)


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
    if (len({w.address for w in accounts}) != len(accounts)
            or len({w.name.casefold() for w in accounts}) != len(accounts)):
        raise ValueError("Адреса и имена должны быть уникальными.")
    return wallets, observers


def load_config(path=ROOT / "config.toml"):
    with Path(path).open("rb") as f:
        raw = tomllib.load(f)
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
                  call_leader=leader, observers=observers, call_groups=groups)
