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
class Config:
    network: str
    wallets: tuple[Wallet, ...]  # hedge first
    match_seconds: int = 30
    refresh_seconds: int = 60
    call_leader: str | None = None
    observers: tuple[Wallet, ...] = ()  # Never take part in PnL, hedging or live positions.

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


def load_config(path=ROOT / "config.toml"):
    with Path(path).open("rb") as f:
        raw = tomllib.load(f)
    if raw.get("network") not in ("mainnet", "testnet"):
        raise ValueError("Укажи сеть mainnet или testnet.")
    if not isinstance(raw.get("sources"), list) or not raw["sources"]:
        raise ValueError("Нужен хотя бы один источник.")
    observers = raw.get("call_observers", [])
    if not isinstance(observers, list):
        raise ValueError("Для каждого внешнего адреса нужен блок [[call_observers]].")
    own_count = 1 + len(raw["sources"])
    wallets = []
    for i, row in enumerate([raw.get("hedge"), *raw["sources"], *observers]):
        fields = {"address", "name"}
        allowed = fields | ({"exclude_from_calls"} if 0 < i < own_count else set())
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
        if any(w.address == addr or w.name.casefold() == name.casefold() for w in wallets):
            raise ValueError("Адреса и имена должны быть уникальными.")
        wallets.append(Wallet(name, addr, i == 0, row["address"], excluded))
    match, refresh = raw.get("match_seconds", 30), raw.get("refresh_seconds", 60)
    if type(match) is not int or not 1 <= match <= 300:
        raise ValueError("match_seconds должен быть от 1 до 300.")
    if type(refresh) is not int or refresh < 30:
        raise ValueError("refresh_seconds должен быть не меньше 30.")
    wallets, observers = tuple(wallets[:own_count]), tuple(wallets[own_count:])
    leader = raw.get("call_leader")
    if leader is not None and leader not in [w.name for w in wallets if not w.hedge]:
        raise ValueError("call_leader должен совпадать с именем одного из источников Pump.fun.")
    if observers and not leader:
        raise ValueError("Для сверки с внешними адресами нужен call_leader.")
    return Config(raw["network"], wallets, match, refresh, leader, observers)
