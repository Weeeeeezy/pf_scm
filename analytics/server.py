"""Loopback HTTP routes. The collector runs independently of browser tabs."""
from contextlib import asynccontextmanager

from fastapi import FastAPI, Query
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles
from starlette.middleware.trustedhost import TrustedHostMiddleware

from . import calculator, database, deposits, expenses
from .calculator.history import KINDS, PAGE_SIZE, export_csv, history_page
from .config import ROOT
from .runtime import Runtime
from .session import since_start


def json_response(data):
    return Response(database.encode(data), media_type="application/json")


def create_app(path, cfg, offline=False, stream=True):
    runtime = Runtime(path, cfg, offline, stream)

    @asynccontextmanager
    async def lifespan(app):
        with runtime.running():
            yield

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

    @app.get("/api/status")
    def health():
        with database.connect(path) as db:
            asof = database.report_time(db, cfg)
        return json_response(dict(runtime.status, asof=asof, live=runtime.monitor.current(), scope=cfg.scope))

    @app.get("/api/report")
    def report(source: str = "", coin: str = "", since: int | None = None, until: int | None = None,
               bot_start: int | None = None):
        book = current()
        if book is None:
            return json_response(None)
        positions = runtime.monitor.current()
        if positions["fresh"]:
            for row in positions["rows"]:
                if row["coin"] in book["marks"]:
                    book["marks"][row["coin"]] = row["mark"]
        data = calculator.report(book, source, coin, since, until)
        if expenses.enabled(cfg) or deposits.enabled(cfg):
            with database.connect(path) as db:
                expenses.attach(db, cfg, data, source, coin, since, until)
                data["deposits"] = deposits.report(db, cfg, data["asof"])
        if bot_start is not None:
            data["session"] = since_start(book, bot_start, positions)
        return json_response(data)

    @app.get("/api/history")
    def history(kind: str = Query("fills", pattern=f"^({'|'.join(KINDS)}|margins)$"), wallet: str = "",
                coin: str = "", since: int | None = None, until: int | None = None,
                page: int = Query(1, ge=1), export: bool = False):
        if kind == "margins":
            with database.connect(path) as db:
                count, rows = database.margin_history(
                    db, cfg, wallet, coin, since, until,
                    limit=None if export else PAGE_SIZE, offset=(page - 1) * PAGE_SIZE,
                )
            if not export:
                return json_response(dict(count=count, rows=rows, amounts={}))
        else:
            book = current()
            rows = calculator.ledger(book, kind, wallet, coin, since, until) if book else []
            if not export:
                return json_response(history_page(rows, kind, page))
        return Response(export_csv(rows), media_type="text/csv",
                        headers={"Content-Disposition": f'attachment; filename="{kind}.csv"'})

    @app.get("/")
    def index():
        return FileResponse(ROOT / "static" / "index.html")

    app.mount("/static", StaticFiles(directory=ROOT / "static"))
    return app
