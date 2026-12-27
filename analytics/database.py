"""SQLite is the journal. Nothing in hedge/ or its config is imported."""
from contextlib import contextmanager, closing
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3

from .events import event_id
from .matcher import REPORT_VERSION, build

SCHEMA = """
CREATE TABLE IF NOT EXISTS wallets(
 id INTEGER PRIMARY KEY, network TEXT NOT NULL, address TEXT NOT NULL,
 name TEXT NOT NULL, role TEXT NOT NULL, UNIQUE(network,address));
CREATE TABLE IF NOT EXISTS fills(
 wallet INTEGER NOT NULL REFERENCES wallets(id), time INTEGER NOT NULL, coin TEXT NOT NULL,
 tid TEXT NOT NULL, oid TEXT NOT NULL, side TEXT NOT NULL, raw TEXT NOT NULL,
 PRIMARY KEY(wallet,time,coin,tid,oid,side)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS funding(
 wallet INTEGER NOT NULL REFERENCES wallets(id), time INTEGER NOT NULL, coin TEXT NOT NULL,
 hash TEXT NOT NULL, raw TEXT NOT NULL, PRIMARY KEY(wallet,time,coin,hash)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS orders(
 wallet INTEGER NOT NULL REFERENCES wallets(id), time INTEGER NOT NULL, oid TEXT NOT NULL,
 status TEXT NOT NULL, raw TEXT NOT NULL, PRIMARY KEY(wallet,time,oid,status)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS sync_state(
 wallet INTEGER PRIMARY KEY REFERENCES wallets(id), through_ms INTEGER NOT NULL, warnings TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS position_snapshots(
 wallet INTEGER NOT NULL REFERENCES wallets(id), dex TEXT NOT NULL,
 time INTEGER NOT NULL, positions TEXT NOT NULL, PRIMARY KEY(wallet,dex));
CREATE TABLE IF NOT EXISTS leverage_samples(
 wallet INTEGER NOT NULL REFERENCES wallets(id), coin TEXT NOT NULL,
 time INTEGER NOT NULL, factor INTEGER NOT NULL, mode TEXT,
 PRIMARY KEY(wallet,coin,time)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS trade_cycles(
 scope TEXT NOT NULL, cycle TEXT NOT NULL, data TEXT NOT NULL, PRIMARY KEY(scope,cycle));
CREATE TABLE IF NOT EXISTS mirror_matches(
 scope TEXT NOT NULL, cycle TEXT NOT NULL, source_leg TEXT NOT NULL, hedge_leg TEXT NOT NULL,
 qty TEXT NOT NULL, lag_ms INTEGER NOT NULL, PRIMARY KEY(scope,cycle,source_leg,hedge_leg));
CREATE TABLE IF NOT EXISTS reports(
 scope TEXT PRIMARY KEY, time INTEGER NOT NULL, data TEXT NOT NULL);
"""


def encode(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=str)


@contextmanager
def connect(path):
    with closing(sqlite3.connect(path, timeout=15)) as db:
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("PRAGMA synchronous=FULL")
        db.row_factory = sqlite3.Row
        yield db


def initialize(path, backup=False):
    path = Path(path)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with connect(path) as db:
        db.execute("PRAGMA journal_mode=WAL")
        db.executescript(SCHEMA)
        if backup and db.execute("SELECT 1 FROM sync_state LIMIT 1").fetchone():
            date = datetime.now(timezone.utc).date().isoformat()
            folder = path.parent / "backups"
            folder.mkdir(mode=0o700, exist_ok=True)
            dest = folder / f"{path.stem}-{date}.db"
            if not dest.exists():
                tmp = dest.with_suffix(".tmp")
                with closing(sqlite3.connect(tmp)) as copy:
                    db.backup(copy)
                tmp.replace(dest)


def report_time(db, cfg):
    row = db.execute("SELECT time FROM reports WHERE scope=?", (cfg.scope,)).fetchone()
    return row[0] if row else None


def saved_snapshots(db, cfg):
    """Only snapshots of the configured accounts on the main DEX are shown live."""
    names = {w.address: w.name for w in cfg.wallets}
    rows = db.execute(
        "SELECT address,time,positions FROM position_snapshots p JOIN wallets w "
        "ON w.id=p.wallet WHERE w.network=? AND dex=''", (cfg.network,))
    return {names[r["address"]]: (r["time"], json.loads(r["positions"]))
            for r in rows if r["address"] in names}


def watermarks(db, cfg):
    return {r["address"]: r["through_ms"] for r in db.execute(
        "SELECT address,through_ms FROM sync_state s JOIN wallets w ON w.id=s.wallet WHERE network=?",
        (cfg.network,))}


def known_dexes(db, cfg):
    return {r[0].split(":")[0] for r in db.execute(
        "SELECT DISTINCT coin FROM fills f JOIN wallets w ON w.id=f.wallet "
        "WHERE network=? AND instr(coin,':')>0", (cfg.network,))}


def missing_settings(db, cfg):
    return list(db.execute(
        "SELECT DISTINCT w.address,f.coin FROM fills f JOIN wallets w ON f.wallet=w.id "
        "WHERE w.network=? AND f.coin NOT LIKE '@%' AND f.coin NOT LIKE '#%' AND instr(f.coin,'/')=0 "
        "AND NOT EXISTS (SELECT 1 FROM leverage_samples l WHERE l.wallet=f.wallet AND l.coin=f.coin)",
        (cfg.network,)))


def sample(db, wid, coin, stamp, factor, mode):
    if type(factor) is not int or factor < 1:
        return
    old = db.execute("SELECT factor,mode,time FROM leverage_samples WHERE wallet=? AND coin=? "
                     "ORDER BY time DESC LIMIT 1", (wid, coin)).fetchone()
    if old and (old["time"] >= stamp or (old["factor"], old["mode"]) == (factor, mode)):
        return
    db.execute("INSERT INTO leverage_samples VALUES(?,?,?,?,?)", (wid, coin, stamp, factor, mode))


def save_batch(db, cfg, w, batch, end):
    db.execute("INSERT INTO wallets(network,address,name,role) VALUES(?,?,?,?) "
               "ON CONFLICT(network,address) DO UPDATE SET name=excluded.name,role=excluded.role",
               (cfg.network, w.address, w.name, "hedge" if w.hedge else "source"))
    wid = db.execute("SELECT id FROM wallets WHERE network=? AND address=?",
                     (cfg.network, w.address)).fetchone()[0]
    old = db.execute("SELECT warnings FROM sync_state WHERE wallet=?", (wid,)).fetchone()
    alerts = set(json.loads(old[0]) if old else []) | set(batch["alerts"])
    counts = {}
    for table, sql, rows in (
        ("fills", "INSERT INTO fills VALUES(?,?,?,?,?,?,?) ON CONFLICT DO NOTHING",
         ((wid, *event_id("userFillsByTime", r), encode(r)) for r in batch["fills"])),
        ("funding", "INSERT INTO funding VALUES(?,?,?,?,?) ON CONFLICT DO NOTHING",
         ((wid, *event_id("userFunding", r), encode(r)) for r in batch["funding"])),
        ("orders", "INSERT INTO orders VALUES(?,?,?,?,?) ON CONFLICT DO NOTHING",
         ((wid, r["statusTimestamp"], str(r["order"]["oid"]), r["status"], encode(r))
          for r in batch["orders"])),
    ):
        counts[table] = db.executemany(sql, rows).rowcount
    # REST is authoritative once its index has caught up. A confirmation may
    # add fields (e.g. builderFee), but must never count as a second fill.
    if batch["fills"]:
        db.executemany("UPDATE fills SET raw=? WHERE wallet=? AND time=? AND coin=? AND tid=? AND oid=? "
                       "AND side=? AND json_extract(raw,'$._streamed')=1",
                       ((encode(r), wid, *event_id("userFillsByTime", r)) for r in batch["fills"]))
    if batch.get("receipts"):
        counts["fills"] += db.executemany(
            "INSERT INTO fills VALUES(?,?,?,?,?,?,?) ON CONFLICT DO NOTHING",
            ((wid, *event_id("userFills", r), encode(dict(r, _streamed=True)))
             for r in batch["receipts"])).rowcount
    for coin, lev in batch.get("settings", {}).items():
        sample(db, wid, coin, end, lev.get("value"), lev.get("type"))
    for dex, (stamp, positions) in batch["states"].items():
        for coin, p in positions.items():
            sample(db, wid, coin, stamp, p.get("leverage"), p.get("mode"))
        db.execute("INSERT INTO position_snapshots VALUES(?,?,?,?) ON CONFLICT(wallet,dex) "
                   "DO UPDATE SET time=excluded.time,positions=excluded.positions "
                   "WHERE excluded.time>=position_snapshots.time",
                   (wid, dex, stamp, encode(positions)))
    db.execute("INSERT INTO sync_state VALUES(?,?,?) ON CONFLICT(wallet) DO UPDATE SET "
               "through_ms=excluded.through_ms,warnings=excluded.warnings", (wid, end, encode(sorted(alerts))))
    return counts


def journal(db, cfg):
    result = {}
    for wallet in cfg.wallets:
        row = db.execute("SELECT w.id,s.through_ms,s.warnings FROM wallets w "
                         "JOIN sync_state s ON w.id=s.wallet WHERE network=? AND address=?",
                         (cfg.network, wallet.address)).fetchone()
        if not row:
            raise ValueError(f"{wallet.name}: нет синхронизации")
        wid = row["id"]
        data = {"through": row["through_ms"], "alerts": json.loads(row["warnings"])}
        for table in ("fills", "funding", "orders"):
            data[table] = [json.loads(r[0]) for r in db.execute(
                f"SELECT raw FROM {table} WHERE wallet=? ORDER BY time", (wid,))]
        data["states"] = {r["dex"]: (r["time"], json.loads(r["positions"])) for r in db.execute(
            "SELECT * FROM position_snapshots WHERE wallet=?", (wid,))}
        data["leverage"] = {}
        for r in db.execute("SELECT * FROM leverage_samples WHERE wallet=? ORDER BY coin,time", (wid,)):
            data["leverage"].setdefault(r["coin"], []).append((r["time"], r["factor"]))
        result[wallet.name] = data
    return result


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
        if (book.get("version") != REPORT_VERSION or book["wallets"] != cfg.accounts
                or book.get("window") != cfg.match_seconds):
            # Rebuild legacy associations from original receipts, even offline.
            return build(cfg, journal(db, cfg))
        book["cycles"] = [json.loads(r[0]) for r in db.execute(
            "SELECT data FROM trade_cycles WHERE scope=? ORDER BY cycle", (cfg.scope,))]
        return book
    finally:
        db.rollback()
