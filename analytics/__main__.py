import argparse
from datetime import datetime, timezone
from pathlib import Path
import sys

from .config import DEFAULT_DB, ROOT, load_config
from . import calculator, collector, database, deposits, expenses
from .sync import sync


def _call_summary(calls):
    result = {k: v for k, v in calls.items() if k != "rows"}
    if calls["comparison"]:
        result["comparison"] = {k: v for k, v in calls["comparison"].items() if k != "rows"}
    if "groups" in calls:
        result["groups"] = [_call_summary(group) for group in calls["groups"]]
    return result


def main():
    parser = argparse.ArgumentParser(description="Аналитика зеркальных сделок Hyperliquid")
    parser.add_argument("command", nargs="?", choices=("serve", "sync", "report"), default="serve")
    parser.add_argument("--db", type=Path, default=DEFAULT_DB)
    parser.add_argument("--config", type=Path, default=ROOT / "config.toml")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--offline", action="store_true", help="Панель без подключения к бирже")
    parser.add_argument("--no-stream", action="store_true", help="Только REST")
    args = parser.parse_args()
    if args.offline and args.command == "sync":
        parser.error("sync требует подключения к бирже")
    if not args.config.is_file():
        parser.error(f"Нет файла {args.config}. Скопируйте analytics/config.example.toml "
                     "и заполните публичные адреса счетов.")
    cfg = load_config(args.config)
    path = args.db.expanduser().resolve()
    database.initialize(path, backup=args.command != "report" and not args.offline)
    if args.command == "serve":
        import uvicorn
        from .server import create_app
        print(f"База {path}\nПанель http://127.0.0.1:{args.port}", flush=True)
        uvicorn.run(create_app(path, cfg, args.offline, not args.no_stream),
                    host="127.0.0.1", port=args.port, access_log=False, proxy_headers=False)
        return 0
    added = {}
    if args.command == "sync":
        api = collector.PublicAPI(cfg)
        synced, added = sync(path, cfg, api=api)
        expenses.refresh(path, cfg, api, synced["asof"])
        deposits.refresh(path, cfg, api, synced["asof"])
    with database.connect(path) as db:
        book = database.load_book(db, cfg)
    if not book:
        print("Нет данных. Выполни python -m analytics sync", file=sys.stderr)
        return 1
    r = calculator.report(book)
    with database.connect(path) as db:
        expenses.attach(db, cfg, r)
        contributions = deposits.report(db, cfg, r["asof"])
    calls = r["calls"]
    if calls:
        calls = _call_summary(calls)
    print(database.encode(dict(utc=datetime.fromtimestamp(book["asof"]/1000, timezone.utc).isoformat(),
        added=added, records={k: len(book[k]) for k in ("fills", "funding", "orders", "cycles")},
        calls=calls, rewards=r["rewards"], deposits=contributions,
        expenses={k: v for k, v in r["expenses"].items() if k != "rows"} if "expenses" in r else None,
        **{k: r[k] for k in ("callPositions", "all", "mirrored", "closed", "opened", "other", "alerts")})))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(130)
    except Exception as error:
        print(f"{type(error).__name__}: {error}", file=sys.stderr)
        sys.exit(1)
