"""Public SQLite API. Keep cache publication and manual changes atomic with the journal."""
import json
from pathlib import Path

from ..matcher import book_settings, build
from .core import (backup_daily, connect, encode, known_dexes, missing_settings, wallet_id,
                   watermarks)
from .links import insert_link, insert_reconciliation, manual_closes, reconciliations
from .positions import (margin_history, margins_near_fills, record_live_margins, sample,
                        save_margins, saved_snapshots)
from .records import journal, save_batch

SCHEMA = Path(__file__).with_name("schema.sql").read_text(encoding="utf-8")


def initialize(path, backup=False):
    path = Path(path)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with connect(path) as db:
        db.execute("PRAGMA journal_mode=WAL")
        db.executescript(SCHEMA)
        if backup:
            backup_daily(db, path)
        # Keep the last genuine observation when an older database is opened.
        with db:
            for row in db.execute("SELECT * FROM position_snapshots"):
                save_margins(db, row["wallet"], row["dex"], row["time"], json.loads(row["positions"]))


def report_time(db, cfg):
    row = db.execute("SELECT time FROM reports WHERE scope=?", (cfg.scope,)).fetchone()
    return row[0] if row else None


def link_close(path, cfg, source, coin, source_tid, hedge_tid):
    """Record an explicit, one-to-one late exit. Roll back unless both receipts fit exactly."""
    with connect(path) as db, db:
        db.execute("BEGIN IMMEDIATE")
        source_uid, hedge_uid = insert_link(db, cfg, source, coin, source_tid, hedge_tid)
        book = build(cfg, journal(db, cfg))
        if not any(m.get("manual") and not m.get("reconciliation") and m["a"] == source_uid and m["b"] == hedge_uid
                   for c in book["cycles"] for m in c["matches"]):
            raise ValueError("Исполнения уже распределены или не закрывают одну долю хеджа.")
        _publish_manual(db, cfg, book)


def reconcile(path, cfg, coin, hedge_tid, offsets):
    """Confirm explicit pairs of ((source, tid), (source, tid)) and a real hedge correction."""
    with connect(path) as db, db:
        db.execute("BEGIN IMMEDIATE")
        uid = insert_reconciliation(db, cfg, coin, hedge_tid, offsets)
        book = build(cfg, journal(db, cfg))
        if not any(m.get("reconciliation") and m["b"] == uid
                   for c in book["cycles"] for m in c["matches"]):
            raise ValueError("Исполнения заняты или объёмы сверки не сходятся с хеджем.")
        _publish_manual(db, cfg, book)


def _publish_manual(db, cfg, book):
    # A running dashboard uses the report timestamp to detect changes between syncs.
    book["asof"] = max(book["asof"], report_time(db, cfg) or 0)
    cache(db, cfg, book)


def cache(db, cfg, book):
    # Rebuild from immutable events, including any late receipts. One atomic publication.
    scope = cfg.scope
    db.execute("DELETE FROM mirror_matches WHERE scope=?", (scope,))
    db.execute("DELETE FROM trade_cycles WHERE scope=?", (scope,))
    db.executemany("INSERT INTO trade_cycles VALUES(?,?,?)",
                   ((scope, c["id"], encode(c)) for c in book["cycles"]))
    db.executemany("INSERT INTO mirror_matches VALUES(?,?,?,?,?,?)",
                   ((scope, c["id"], m["a"], m["b"], str(m["qty"]), m["lag"])
                    for c in book["cycles"] for m in c["matches"]))
    metadata = {k: v for k, v in book.items() if k != "cycles"}
    db.execute("INSERT INTO reports VALUES(?,?,?) ON CONFLICT(scope) DO UPDATE SET "
               "time=excluded.time,data=excluded.data", (scope, book["asof"], encode(metadata)))


def load_book(db, cfg):
    # One snapshot even if a writer commits while the browser is loading.
    db.execute("BEGIN")
    try:
        row = db.execute("SELECT data FROM reports WHERE scope=?", (cfg.scope,)).fetchone()
        if not row:
            return None
        book = json.loads(row[0])
        expected = book_settings(cfg, manual_closes(db, cfg), reconciliations(db, cfg))
        if any(book.get(key) != value for key, value in expected.items()):
            # Rebuild legacy associations from original receipts, even offline.
            return build(cfg, journal(db, cfg))
        book["cycles"] = [json.loads(r[0]) for r in db.execute(
            "SELECT data FROM trade_cycles WHERE scope=? ORDER BY cycle", (cfg.scope,))]
        return book
    finally:
        db.rollback()
