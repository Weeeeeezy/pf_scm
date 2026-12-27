import argparse
import fcntl
import getpass
import logging
import sys
from datetime import datetime
from contextlib import contextmanager, nullcontext
from decimal import Decimal
from pathlib import Path
from queue import Queue

from .config import MODES, Config, agent_key, default_mode, load_config, setup
from .engine import Engine
from .hyper import Gateway, now_ms
from .logic import Book, Leverage, Position, Snapshot, Unsafe, fmt

log = logging.getLogger("hedge")


@contextmanager
def session_lock(config):
    directory = Path.home() / ".hedge"
    directory.mkdir(mode=0o700, exist_ok=True)
    path = directory / f"{config.network}-{config.hedge}.lock"
    with path.open("a") as f:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Unsafe("Для этого счёта на компьютере уже запущен бот") from None
        yield


def demo():
    print("Демо · вымышленные позиции, без сети и ключей", flush=True)

    def pair(size, leverage=5):
        setting = Leverage("isolated", leverage)
        positions = {"SOL": Position(Decimal(size), abs(Decimal(size)) * 100, setting)} if size else {}
        return Snapshot(now_ms(), positions), Snapshot(now_ms(), {})

    class Offline:
        config = Config("pump", "hedge", "demo", ("SOL",))
        markets = {"SOL": 2}
        dexes = [""]
        events = Queue()
        source_leverage = 5

        def pairs(self, _):
            return {"": pair(3)}

        def read_leverage(self, user, coin):
            return Leverage("cross", 3) if user == "hedge" else Leverage("isolated", self.source_leverage)

        def validate_leverage(self, coin, target):
            if target.value > 10:
                raise Unsafe("В демо допустимо плечо до 10×")

        def quote(self, coin):
            return Book(now_ms(), Decimal("99.99"), Decimal("100.01"))

    offline = Offline()
    engine = Engine(offline)
    engine.start()
    for label, size, leverage in [
        ("Старая позиция уменьшилась", 1, 5), ("Старая позиция закрыта", 0, 5),
        ("Новый лонг", 2, 5), ("Смена плеча без сделки", 2, 4),
        ("Добор", 3, 4), ("Частичный выход", "1.25", 4),
        ("Разворот в шорт", -2, 4), ("Полный выход", 0, 4),
    ]:
        offline.source_leverage = leverage
        log.info("— %s · A %s SOL", label, size)
        for _ in range(3):
            engine.update("", *pair(size, leverage))


def execute(mode):
    cfg = load_config()
    live = mode == "live"
    api = Gateway(cfg)
    sources = "\n".join(f"A{i} · источник  {user}" for i, user in enumerate(cfg.sources, 1))
    triggers = ("TP/SL на B не копируются · выход по изменению суммарной позиции A"
                if cfg.additional_sources else "Зеркала TP/SL · SL на A → TP на B, TP на A → SL на B")
    margin = ("B · при входе с нуля Cross · у открытой позиции сохраняются режим и плечо B"
              if cfg.margin_mode == "cross" else "B · синхронизация с A без сторонней позиции")
    print(f"Сеть {cfg.network} · {'ТОРГОВЛЯ' if live else 'БЕЗ ОРДЕРОВ'}\n"
          f"{sources}\nB · хедж      {cfg.hedge}\n"
          f"Контракты  {', '.join(cfg.coins) or 'все активные perps при старте'}\n"
          f"{margin}\n{triggers}\n"
          f"Хедж без потолка в USD · запас IOC {cfg.ioc_buffer_bps} б.п. от уровня стакана до округления",
          flush=True)
    try:
        engine = Engine(api, live=live)
        with session_lock(cfg) if live else nullcontext():
            api.prepare()
            print(f"Проверено контрактов · {len(api.markets)}", flush=True)
            if cfg.margin_mode == "cross" and getattr(api, "hot", ()):
                print("Прямой хедж WS при свежих данных · " + ", ".join(api.hot), flush=True)
            if not live:
                print("Плечо по контрактам · открытые позиции и " + ", ".join(engine.preview),
                      flush=True)
            if mode == "check":
                engine.start()
                for index, user in enumerate(cfg.sources, 1):
                    print(f"A{index} · {user}")
                    fills = api.info("userFills", user=user)
                    recent = sorted((f for f in fills if f["coin"] in api.markets),
                                    key=lambda x: x["time"], reverse=True)[:3]
                    if recent:
                        print("Сверь последние исполнения с историей счёта A (местное время)")
                        for fill in recent:
                            date = datetime.fromtimestamp(fill["time"] / 1000)
                            print(f'{date:%d.%m %H:%M:%S}  {fill["coin"]}  {fill["dir"]}  {fill["sz"]} @ {fill["px"]}')
                    else:
                        print("В выборке нет исполнений по выбранным контрактам. Проверь адрес источника.")
                print("Все счета доступны для чтения. Заявки не отправлялись.")
                return
            if live:
                if not sys.stdin.isatty():
                    raise Unsafe("Для live нужен локальный терминал с подтверждением")
                print("Бот пропустит исходный объём A. Новые входы и доборы хеджируются, при выходе сначала уменьшается добор.\n"
                      "Возможны закрытие и разворот B. При наличии сторонней позиции сохраняется плечо B.\n"
                      "Остановка программы оставит открытые позиции на бирже. Проверь все адреса.")
                if input(f"Для отправки ордеров в {cfg.network} введи LIVE > ").strip() != "LIVE":
                    print("Торговля отменена.")
                    return
                api.authorize(agent_key(cfg) or getpass.getpass(
                    "Приватный ключ отдельного API-кошелька хеджа (скрыт) > ").strip())
            else:
                print("СИМУЛЯЦИЯ · A и B факт — данные биржи. B виртуально — модель хеджа.\n"
                      "IOC считается исполненным полностью. Плечо, маржа и позиции на бирже не меняются.",
                      flush=True)
            engine.run()
    finally:
        api.close()
        if live and engine.ready:
            for coin, track in engine.tracks.items():
                if track.overlay or track.paused or coin in engine.pending:
                    log.warning("%s · последняя подтверждённая позиция B %s · проверь оба счёта",
                                coin, fmt(track.expected))
            log.warning("Бот остановлен. Позиции и выставленные TP/SL остаются на бирже.")


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s  %(message)s", datefmt="%H:%M:%S")
    logging.getLogger("websockets").setLevel(logging.CRITICAL)
    parser = argparse.ArgumentParser(description="Pump.fun Perps → отдельный счёт Hyperliquid")
    parser.add_argument("mode", choices=(*MODES, "setup"), nargs="?",
                        help="Режим на один запуск. Без аргументов используется MODE из .env")
    args = parser.parse_args()
    try:
        mode = args.mode or default_mode()
        if mode == "setup":
            setup()
        elif mode == "demo":
            demo()
        else:
            execute(mode)
    except (KeyboardInterrupt, EOFError):
        print("\nОстановлено.")
        return 130
    except Unsafe as error:
        log.error("%s", error)
        return 1
    except Exception as error:
        log.error("Ошибка %s. Проверь подключение, адреса и настройки.", type(error).__name__)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
