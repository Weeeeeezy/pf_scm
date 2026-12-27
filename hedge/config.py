import re
import tomllib
from dataclasses import dataclass, replace
from decimal import Decimal
from pathlib import Path

from .logic import Unsafe

ROOT = Path(__file__).resolve().parent.parent
SETTINGS = ROOT / "settings.toml"
ENV_FILE = ROOT / ".env"
TEMPLATE = ROOT / ".env.example"
# MAX_TOTAL_USD remains readable in legacy .env files but is ignored.
FIELDS = {"IOC_BUFFER_BPS", "MODE", "HEDGE_MARGIN_MODE", "NETWORK", "SOURCE_ADDRESS", "HEDGE_ADDRESS", "COINS", "MAX_TOTAL_USD", "HL_API_PRIVATE_KEY"}
MODES = ("demo", "check", "watch", "live")


def address(value) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"0x[0-9a-fA-F]{40}", value) or not int(value, 16):
        raise Unsafe("Нужен публичный адрес Hyperliquid вида 0x и 40 символов. Проверь оба счёта")
    return value.lower()


@dataclass(frozen=True)
class Config:
    source: str
    hedge: str
    network: str
    coins: tuple[str, ...]

    additional_sources: tuple[str, ...] = ()
    margin_mode: str = "cross"
    ioc_buffer_bps: int = 5

    @property
    def sources(self):
        return (self.source, *self.additional_sources)

    @classmethod
    def parse(cls, data):
        # Accept configs saved by older releases, ignoring retired fields.
        if set(data) - {"slippage_bps", "max_total_usd"} != {"source", "hedge", "network", "coins"}:
            raise Unsafe("Проверь поля settings.toml по образцу settings.example.toml")
        if not isinstance(data["source"], str):
            raise Unsafe("Проверь SOURCE_ADDRESS")
        sources = tuple(address(item.strip()) for item in data["source"].split(","))
        if len(sources) > 9 or len(set(sources)) != len(sources):
            raise Unsafe("Укажи от 1 до 9 уникальных адресов A")
        hedge = address(data["hedge"])
        if hedge in sources:
            raise Unsafe("Источник и счёт хеджа должны быть разными")
        network = data["network"]
        if network not in ("mainnet", "testnet"):
            raise Unsafe("Сеть должна быть mainnet или testnet")
        coins = data["coins"]
        if not isinstance(coins, list) or not all(isinstance(s, str) and s and s.isprintable() for s in coins):
            raise Unsafe("Заполни список тикеров или оставь [] для всех рынков")
        return cls(sources[0], hedge, network, tuple(coins), sources[1:])


def read_env():
    """Parse a local KEY=value file, with no shell evaluation or interpolation."""
    values = {}
    try:
        lines = ENV_FILE.read_text(encoding="utf-8-sig").splitlines()
    except (OSError, UnicodeError):
        raise Unsafe("Не могу прочитать .env. Проверь права и кодировку UTF-8") from None
    for line_no, line in enumerate(lines, 1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        name, sep, value = line.partition("=")
        name = name.strip()
        if not sep or name not in FIELDS or name in values:
            raise Unsafe(f".env, строка {line_no} · неизвестное или повторное поле, проверь формат ИМЯ=значение")
        value = value.strip()
        if value.startswith(("'", '"')):
            value, end, tail = value[1:].partition(value[0])
            if not end or (tail.strip() and not tail.strip().startswith("#")):
                raise Unsafe(f".env, строка {line_no} · проверь кавычки")
        else:
            value = value.partition("#")[0].strip()
        values[name] = value
    return values


def default_mode():
    if not ENV_FILE.exists():
        return "demo"
    mode = read_env().get("MODE", "watch").lower()
    if mode not in MODES:
        raise Unsafe("Проверь MODE в .env. Варианты — demo, check, watch, live")
    return mode


def env_config(values):
    try:
        cfg = Config.parse({
            "network": values["NETWORK"].lower(),
            "source": values["SOURCE_ADDRESS"],
            "hedge": values["HEDGE_ADDRESS"],
            "coins": values.get("COINS", "").replace(",", " ").split(),
        })
        mode = values.get("HEDGE_MARGIN_MODE", "cross").lower()
        if mode != "cross" and (mode != "mirror" or cfg.additional_sources):
            raise Unsafe("HEDGE_MARGIN_MODE должен быть cross. mirror доступен только для одного A")
        buffer = values.get("IOC_BUFFER_BPS", "5")
        if not re.fullmatch(r"[0-9]{1,2}", buffer) or int(buffer) > 20:
            raise Unsafe("IOC_BUFFER_BPS должен быть целым числом от 0 до 20")
        return replace(cfg, margin_mode=mode, ioc_buffer_bps=int(buffer))
    except KeyError as error:
        raise Unsafe(f"В .env отсутствует поле {error.args[0]}") from None


def load_config():
    if ENV_FILE.exists():
        return env_config(read_env())
    if not SETTINGS.is_file():
        raise Unsafe("Запусти ./run setup и заполни .env")
    try:
        with SETTINGS.open("rb") as f:
            return Config.parse(tomllib.load(f, parse_float=Decimal))
    except tomllib.TOMLDecodeError:
        raise Unsafe("Ошибка формата settings.toml") from None


def agent_key(config):
    """Called only after interactive confirmation. Keep the key out of Config."""
    if not ENV_FILE.exists():
        return ""
    values = read_env()
    if env_config(values) != config:
        raise Unsafe("Настройки изменились во время запуска. Запусти бота заново")
    key = values.get("HL_API_PRIVATE_KEY", "")
    if key and ENV_FILE.stat().st_mode & 0o077:
        raise Unsafe("Ограничь доступ к файлу командой chmod 600 .env")
    return key


def setup():
    """Create once, preserving existing settings and never copying credentials."""
    if ENV_FILE.exists():
        print(f"Настройки уже есть. Открой {ENV_FILE}")
        return
    text = TEMPLATE.read_text(encoding="utf-8")
    if SETTINGS.exists():
        cfg = load_config()
        fields = {"NETWORK": cfg.network, "SOURCE_ADDRESS": ",".join(cfg.sources),
                  "HEDGE_ADDRESS": cfg.hedge, "COINS": ",".join(cfg.coins)}
        if any(re.search(r"""[\s#,'"]""", coin) for coin in cfg.coins):
            raise Unsafe("Проверь список контрактов перед переносом в .env")
        for name, value in fields.items():
            text = re.sub(rf"^{name}=.*$", lambda _: f"{name}={value}", text, flags=re.M)
    with ENV_FILE.open("x", encoding="utf-8") as file:
        ENV_FILE.chmod(0o600)
        file.write(text)
    print(f"Создан {ENV_FILE}. Запуск симуляции после настройки — ./run")
