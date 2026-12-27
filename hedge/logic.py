"""Position sizes are signed base units. All price and quantity math is decimal."""

from dataclasses import dataclass
from decimal import Decimal, ROUND_CEILING, ROUND_FLOOR

ZERO = Decimal(0)
MIN_USD = Decimal(10)


class Unsafe(Exception):
    """The current data or the user's limits do not allow a trade."""


def number(value) -> Decimal:
    if isinstance(value, bool) or not isinstance(value, (str, int, Decimal)):
        raise Unsafe("Неверный формат числа")
    try:
        result = Decimal(value)
    except ArithmeticError:
        raise Unsafe("Неверное число") from None
    if not result.is_finite() or abs(result) >= 10**20:
        raise Unsafe("Число вне допустимого диапазона")
    return result


def fmt(value: Decimal) -> str:
    return format(value.normalize(), "f") if value else "0"


@dataclass(frozen=True)
class Leverage:
    """Per-contract setting, not the position's effective leverage or collateral."""
    mode: str
    value: int

    def __post_init__(self):
        if self.mode not in ("cross", "isolated") or type(self.value) is not int or self.value < 1:
            raise Unsafe("Некорректное плечо или режим маржи")

    def __str__(self):
        return f"{self.value}× {self.mode.capitalize()}"


@dataclass(frozen=True)
class Position:
    size: Decimal = ZERO
    value: Decimal = ZERO
    leverage: Leverage | None = None

    @property
    def mark(self):
        return self.value / abs(self.size) if self.size else ZERO


FLAT = Position()


@dataclass(frozen=True)
class Snapshot:
    time: int
    positions: dict[str, Position]

    def get(self, coin: str) -> Position:
        return self.positions.get(coin, FLAT)


@dataclass(frozen=True)
class Book:
    time: int
    bid: Decimal
    ask: Decimal
    bids: tuple[tuple[Decimal, Decimal], ...] = ()
    asks: tuple[tuple[Decimal, Decimal], ...] = ()

    def price_for(self, change: Decimal) -> Decimal:
        """Select the marginal level for this IOC, or the last visible level."""
        buy = change > 0
        levels = self.asks if buy else self.bids
        if not levels:  # Top-only quote used by the offline demo.
            return self.ask if buy else self.bid
        remaining = abs(change)
        for price, size in levels:
            remaining -= size
            if remaining <= ZERO:
                return price
        return levels[-1][0]


@dataclass(frozen=True)
class Order:
    coin: str
    change: Decimal
    price: Decimal
    reduce_only: bool

    def __str__(self):
        mode = " reduceOnly" if self.reduce_only else ""
        side = "BUY" if self.change > 0 else "SELL"
        return f"{side} {fmt(abs(self.change))} {self.coin} · цена IOC {fmt(self.price)}{mode}"


def adjustment(source: Decimal, hedge: Decimal, overlay: Decimal) -> Decimal:
    """Never flip a hedge in one order. Observe the close before reopening."""
    # The total B position constrains reduceOnly, not the copied quantity.
    change = -source - overlay
    target = hedge + change
    if target * hedge < 0:
        return -hedge
    return change


def limit_price(raw: Decimal, decimals: int, buy: bool) -> Decimal:
    # Hyperliquid allows integers or 5 significant digits, at most 6-szDecimals
    # fractional digits. Round outward to include the selected book level.
    places = min(6 - decimals, max(0, 4 - raw.adjusted()))
    return raw.quantize(Decimal(1).scaleb(-places), rounding=ROUND_CEILING if buy else ROUND_FLOOR)


def plan(coin: str, decimals: int, source: Position, hedge: Position, book: Book,
         overlay: Decimal, *, buffer_bps: int = 0) -> Order | None:
    change = adjustment(source.size, hedge.size, overlay)
    if not change:
        return None
    if change != change.quantize(Decimal(1).scaleb(-decimals)):
        raise Unsafe("Размер не соответствует шагу лота")
    reduce = change * hedge.size < 0
    if book.bid <= 0 or book.ask <= book.bid:
        raise Unsafe("Неверный или пустой стакан")
    mark = source.mark or hedge.mark
    if mark <= 0 and not (overlay and not source.size and not hedge.size):
        raise Unsafe("Нет цены маркировки")
    # Hyperliquid requires a price for IOC. Use executable depth, without a
    # percentage band around the midpoint, mark or entry price.
    level = book.price_for(change)
    extra = level * buffer_bps / 10000
    price = limit_price(level + extra if change > 0 else level - extra, decimals, change > 0)
    if price <= ZERO:
        raise Unsafe("Неверная цена заявки")
    if not reduce and abs(change) * price < MIN_USD:
        raise Unsafe("Остаток меньше минимума $10. Объём не округлён вверх")
    return Order(coin, change, price, reduce)


@dataclass
class Track:
    """One independent state machine per contract, never per fill notification."""

    old_source: Decimal
    overlay: Decimal = ZERO  # net signed fills attributed to this session
    expected: Decimal = ZERO
    paused: str = ""

    @classmethod
    def at_start(cls, source: Decimal):
        return cls(source)

    @property
    def outside(self):
        return self.expected - self.overlay

    def record_fill(self, change):
        self.overlay += change
        self.expected += change

    @property
    def mirror_size(self):
        # Only an addition on the same side can be unwound by a standalone
        # reduce-only trigger without trading into the original position.
        return self.overlay if self.outside * self.overlay >= 0 else ZERO

    def observe(self, source: Decimal, hedge: Decimal) -> bool:
        if self.paused:
            return False
        if not self.overlay:
            self.expected = hedge
        elif hedge != self.expected:
            self.paused = "Второй счёт изменился вне бота. Проверь позицию вручную"
            return False
        if self.old_source:
            if self.old_source * source > 0:
                return False
            self.old_source = ZERO
        return True
