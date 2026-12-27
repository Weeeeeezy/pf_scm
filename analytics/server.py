"""Local read-only HTTP API. The collector runs independently of browser tabs."""
from contextlib import asynccontextmanager
from collections import deque
import csv
from decimal import Decimal
import io
import logging
import threading
import time

from fastapi import FastAPI, Query
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles
from starlette.middleware.trustedhost import TrustedHostMiddleware

from . import calculator, collector, database
from .config import ROOT
from .live import Monitor
from .session import since_start
from .sync import refresh_events, sync

log = logging.getLogger("uvicorn.error")


def worker(path, cfg, wake, stop, status, monitor, api):
    next_full = 0
    queries = deque()
    while not stop.is_set():
        wake.wait(max(0, next_full - time.monotonic()))
        if stop.is_set():
            return
        full = time.monotonic() >= next_full
        if not full and stop.wait(0.35):
            return
        events = monitor.drain()
        if not full and any(kind == "retry" for _, kind in events):
            if all(kind == "retry" for _, kind in events) and stop.wait(1.0):
                return
            events = {(name, "fills" if kind == "retry" else kind) for name, kind in events}
        now = time.monotonic()
        while queries and now - queries[0] >= 60:
            queries.popleft()
        if not full:
            # Cap expensive lookups, even in a burst. Full REST sync covers the rest.
            if not events or len(queries) + len(events) > 15:
                continue
            queries.extend([now] * len(events))
        status["syncing"] = True
        try:
            if full:
                _, added = sync(path, cfg, api=api, monitor=monitor)
                status["error"] = None
            else:
                added = refresh_events(path, cfg, api, events, monitor)
            status.update(added=added)
        except Exception as exc:
            status["error"] = f"{type(exc).__name__} · {exc}"[:240]
            log.warning("Сохранён предыдущий отчёт. %s", status["error"])
        finally:
            if full:
                next_full = time.monotonic() + (min(20, cfg.refresh_seconds) if status.get("error")
                                                else cfg.refresh_seconds)
            status["syncing"] = False


def create_app(path, cfg, offline=False, stream=True):
    wake, stop = threading.Event(), threading.Event()
    monitor = Monitor(path, cfg, wake)
    status = dict(syncing=not offline, error=None, stream="Офлайн" if offline else "REST")

    @asynccontextmanager
    async def lifespan(app):
        threads = []
        if not offline:
            api = collector.PublicAPI(cfg)
            threads.append(threading.Thread(target=worker,
                args=(path, cfg, wake, stop, status, monitor, api), daemon=True))
            threads.append(threading.Thread(target=monitor.backup, args=(api, stop), daemon=True))
            if stream:
                threads.append(threading.Thread(target=collector.listen, args=(cfg, monitor, stop, status), daemon=True))
            for t in threads:
                t.start()
        yield
        stop.set()
        wake.set()
        for t in threads:
            t.join(timeout=2)

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"])

    @app.middleware("http")
    async def headers(request, call_next):
        result = await call_next(request)
        result.headers["Cache-Control"] = "no-store"
        result.headers["Content-Security-Policy"] = (
            "default-src 'self'; style-src 'self' 'unsafe-inline'; frame-ancestors 'none'; "
            "base-uri 'none'; form-action 'none'; object-src 'none'")
        result.headers["X-Content-Type-Options"] = "nosniff"
        return result

    def current():
        with database.connect(path) as db:
            return database.load_book(db, cfg)

    def json_response(data):
        return Response(database.encode(data), media_type="application/json")

    @app.get("/api/status")
    def health():
        with database.connect(path) as db:
            t = db.execute("SELECT time FROM reports WHERE scope=?", (cfg.scope,)).fetchone()
        return json_response(dict(status, asof=t[0] if t else None, live=monitor.current(), scope=cfg.scope))

    @app.get("/api/report")
    def report(source: str = "", coin: str = "", since: int | None = None, until: int | None = None,
               bot_start: int | None = None):
        book = current()
        if book is None:
            return json_response(None)
        positions = monitor.current()
        if positions["fresh"]:
            for row in positions["rows"]:
                if row["coin"] in book["marks"]:
                    book["marks"][row["coin"]] = row["mark"]
        data = calculator.report(book, source, coin, since, until)
        if bot_start is not None:
            data["session"] = since_start(book, bot_start, positions)
        return json_response(data)

    @app.get("/api/history")
    def history(kind: str = Query("fills", pattern="^(fills|orders|funding)$"), wallet: str = "",
                coin: str = "", since: int | None = None, until: int | None = None,
                page: int = Query(1, ge=1), export: bool = False):
        book = current()
        rows = calculator.ledger(book, kind, wallet, coin, since, until) if book else []
        if not export:
            amounts = {}
            if kind == "fills":
                amounts = {key: sum(Decimal(r[key]) for r in rows) for key in ("fee", "builder")}
                amounts["volume"] = sum(abs(Decimal(r["qty"])) * Decimal(r["price"]) for r in rows)
            elif kind == "funding":
                amounts["funding"] = sum(Decimal(r["amount"]) for r in rows)
            return json_response(dict(count=len(rows), rows=rows[(page-1)*50:page*50], amounts=amounts))
        buf = io.StringIO(newline="")
        if rows:
            cols = [k for k in rows[0] if k != "uid"]
            writer = csv.DictWriter(buf, fieldnames=cols)
            writer.writeheader()
            for row in rows:
                # Do not let a wallet alias or token name become a spreadsheet formula.
                writer.writerow({k: "'" + v if k in {"wallet", "coin", "kind", "status"}
                                 and str(v).lstrip().startswith(("=", "+", "-", "@")) else v
                                 for k, v in row.items() if k != "uid"})
        return Response(buf.getvalue().encode("utf-8-sig"), media_type="text/csv",
                        headers={"Content-Disposition": f'attachment; filename="{kind}.csv"'})

    @app.get("/")
    def index():
        return FileResponse(ROOT / "static" / "index.html")

    app.mount("/static", StaticFiles(directory=ROOT / "static"))
    return app
