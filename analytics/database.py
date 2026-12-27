"""SQLite is the journal. Nothing in hedge/ or its config is imported."""
from contextlib import contextmanager, closing
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3

from .events import event_id, fill_uid
from .matcher import REPORT_VERSION, build
from .margins import SNAPSHOT_WINDOW_MS

SCHEMA = """
CREATE TABLE IF NOT EXISTS wallets(
 id INTEGER PRIMARY KEY, network TEXT NOT NULL, address TEXT NOT NULL,
 name TEXT NOT NULL, role TEXT NOT NULL, UNIQUE(network,address));
CREATE TABLE IF NOT EXISTS fills(
 wallet INTEGER NOT NULL REFERENCES wallets(id), time INTEGER NOT NULL, coin TEXT NOT NULL,
 tid TEXT NOT NULL, oid TEXT NOT NULL, side TEXT NOT NULL, raw TEXT NOT NULL,
 PRIMARY KEY(wallet,time,coin,tid,oid,side)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS manual_closes(
 coin TEXT NOT NULL,
 a_wallet INTEGER NOT NULL, a_time INTEGER NOT NULL, a_tid TEXT NOT NULL, a_oid TEXT NOT NULL, a_side TEXT NOT NULL,
 b_wallet INTEGER NOT NULL, b_time INTEGER NOT NULL, b_tid TEXT NOT NULL, b_oid TEXT NOT NULL, b_side TEXT NOT NULL,
 PRIMARY KEY(a_wallet,a_time,coin,a_tid,a_oid,a_side),
 UNIQUE(b_wallet,b_time,coin,b_tid,b_oid,b_side),
 FOREIGN KEY(a_wallet,a_time,coin,a_tid,a_oid,a_side) REFERENCES fills(wallet,time,coin,tid,oid,side),
 FOREIGN KEY(b_wallet,b_time,coin,b_tid,b_oid,b_side) REFERENCES fills(wallet,time,coin,tid,oid,side));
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
CREATE TABLE IF NOT EXISTS margin_snapshots(
 wallet INTEGER NOT NULL REFERENCES wallets(id), coin TEXT NOT NULL, time INTEGER NOT NULL,
 dex TEXT NOT NULL, size TEXT NOT NULL, mark TEXT NOT NULL, margin_used TEXT NOT NULL,
 leverage INTEGER, mode TEXT,
 PRIMARY KEY(wallet,coin,time,dex)) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS margin_time ON margin_snapshots(time DESC,wallet,coin,dex);
CREATE TABLE IF NOT EXISTS leverage_samples(
 wallet INTEGER NOT NULL REFERENCES wallets(id), coin TEXT NOT NULL,
 time INTEGER NOT NULL, factor INTEGER NOT NULL, mode TEXT,
 PRIMARY KEY(wallet,coin,time)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS leverage_changes(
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
        # Keep the last genuine observation when an older database is opened.
        with db:
            for row in db.execute("SELECT * FROM position_snapshots"):
                save_margins(db, row["wallet"], row["dex"], row["time"], json.loads(row["positions"]))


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
    # Observers only fetch fills. Promoting one to a source needs a full first sync.
    observers = {w.address for w in cfg.observers}
    return {r["address"]: r["through_ms"] for r in db.execute(
        "SELECT address,role,through_ms FROM sync_state s JOIN wallets w ON w.id=s.wallet WHERE network=?",
        (cfg.network,)) if r["role"] != "observer" or r["address"] in observers}


def known_dexes(db, cfg):
    return {r[0].split(":")[0] for r in db.execute(
        "SELECT DISTINCT coin FROM fills f JOIN wallets w ON w.id=f.wallet "
        "WHERE network=? AND role<>'observer' AND instr(coin,':')>0", (cfg.network,))}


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


def wallet_id(db, cfg, w):
    role = "observer" if w in cfg.observers else "hedge" if w.hedge else "source"
    db.execute("INSERT INTO wallets(network,address,name,role) VALUES(?,?,?,?) "
               "ON CONFLICT(network,address) DO UPDATE SET name=excluded.name,role=excluded.role "
               "WHERE wallets.name<>excluded.name OR wallets.role<>excluded.role",
               (cfg.network, w.address, w.name, role))
    return db.execute("SELECT id FROM wallets WHERE network=? AND address=?",
                      (cfg.network, w.address)).fetchone()[0]


def save_margins(db, wid, dex, stamp, positions):
    """The exchange timestamp identifies a sample across REST and WebSocket."""
    db.executemany(
        "INSERT INTO margin_snapshots(wallet,coin,time,dex,size,mark,margin_used,leverage,mode) "
        "VALUES(?,?,?,?,?,?,?,?,?) ON CONFLICT(wallet,coin,time,dex) DO NOTHING",
        ((wid, coin, stamp, dex, p["size"], p["mark"], p["marginUsed"], p.get("leverage"), p.get("mode"))
         for coin, p in positions.items() if p.get("marginUsed") is not None))


def record_live_margins(path, cfg, wallet, stamp, positions):
    """Persist short-lived positions even if the next REST pass already sees a flat wallet."""
    with connect(path) as db, db:
        # Only a complete sync can promote an external account and its cursor.
        existing = db.execute("SELECT id FROM wallets WHERE network=? AND address=?",
                              (cfg.network, wallet.address)).fetchone()
        wid = existing[0] if existing else wallet_id(db, cfg, wallet)
        save_margins(db, wid, "", stamp, positions)
        for coin, p in positions.items():
            sample(db, wid, coin, stamp, p.get("leverage"), p.get("mode"))


def margins_near_fills(db, wid):
    # CROSS JOIN keeps fills as the outer loop in SQLite. Each fill probes a
    # short indexed window even after months of position observations.
    rows = db.execute(
        "SELECT DISTINCT m.coin, m.time, m.size, m.mark, m.margin_used AS marginUsed, m.leverage, m.mode "
        "FROM fills f CROSS JOIN margin_snapshots m ON m.wallet=f.wallet AND m.coin=f.coin "
        "AND m.time BETWEEN f.time AND f.time+? "
        "AND m.dex=CASE WHEN instr(f.coin, ':')>0 THEN substr(f.coin, 1, instr(f.coin, ':')-1) ELSE '' END "
        "WHERE f.wallet=? ORDER BY m.coin,m.time", (SNAPSHOT_WINDOW_MS, wid))
    samples = {}
    for row in rows:
        samples.setdefault(row["coin"], []).append(dict(row))
    return samples


def margin_history(db, cfg, wallet, coin, since, until, *, limit=None, offset=0):
    """Paginate the independent observation log, including samples between executions."""
    names = {w.address: w.name for w in cfg.wallets if not wallet or w.name == wallet}
    if not names:
        return 0, []
    params = [cfg.network, *names]
    clauses = ["w.network=?", "w.address IN (" + ",".join("?" for _ in names) + ")"]
    for clause, value in (("m.coin=?", coin or None), ("m.time>=?", since), ("m.time<?", until)):
        if value is not None:
            clauses.append(clause)
            params.append(value)
    where = " WHERE " + " AND ".join(clauses)
    with db:
        db.execute("BEGIN")
        count = db.execute("SELECT COUNT(*) FROM margin_snapshots m JOIN wallets w ON w.id=m.wallet"
                           + where, params).fetchone()[0]
        if offset >= count:
            return count, []
        # Read the newest samples first via margin_time for the unfiltered feed.
        # With a specific account or contract, let SQLite use the primary key.
        join = "CROSS JOIN" if limit is not None and not wallet and not coin else "JOIN"
        select = ("SELECT w.address,m.time,m.coin,m.size,m.mark,m.margin_used AS marginUsed,m.leverage,m.mode "
                  f"FROM margin_snapshots m {join} wallets w ON w.id=m.wallet"
                  + where + " ORDER BY m.time DESC,m.wallet,m.coin,m.dex")
        if limit is not None:
            select += " LIMIT ? OFFSET ?"
            params.extend([limit, offset])
        rows = [dict(r) for r in db.execute(select, params)]
    for row in rows:
        row["wallet"] = names[row.pop("address")]
    return count, rows


def save_batch(db, cfg, w, batch, end):
    wid = wallet_id(db, cfg, w)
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
    db.executemany("INSERT INTO leverage_changes VALUES(?,?,?,?,?) ON CONFLICT DO NOTHING",
                   ((wid, *change) for change in batch.get("changes", ())))
    for coin, lev in batch.get("settings", {}).items():
        sample(db, wid, coin, end, lev.get("value"), lev.get("type"))
    for dex, (stamp, positions) in batch["states"].items():
        save_margins(db, wid, dex, stamp, positions)
        for coin, p in positions.items():
            sample(db, wid, coin, stamp, p.get("leverage"), p.get("mode"))
        db.execute("INSERT INTO position_snapshots VALUES(?,?,?,?) ON CONFLICT(wallet,dex) "
                   "DO UPDATE SET time=excluded.time,positions=excluded.positions "
                   "WHERE excluded.time>=position_snapshots.time",
                   (wid, dex, stamp, encode(positions)))
    db.execute("INSERT INTO sync_state VALUES(?,?,?) ON CONFLICT(wallet) DO UPDATE SET "
               "through_ms=excluded.through_ms,warnings=excluded.warnings", (wid, end, encode(sorted(alerts))))
    return counts


def manual_closes(db, cfg):
    """Resolve immutable fill keys against current wallet names, including offline renames."""
    sources = {w.address: w.name for w in cfg.wallets if not w.hedge}
    rows = db.execute(
        "SELECT a.address,m.* FROM manual_closes m JOIN wallets a ON a.id=m.a_wallet "
        "JOIN wallets b ON b.id=m.b_wallet WHERE a.network=? AND b.network=? AND b.address=?",
        (cfg.network, cfg.network, cfg.wallets[0].address))
    links = {}
    for r in rows:
        if r["address"] in sources:
            a = fill_uid(sources[r["address"]], r["a_time"], r["coin"], r["a_tid"], r["a_oid"], r["a_side"])
            b = fill_uid(cfg.hedge, r["b_time"], r["coin"], r["b_tid"], r["b_oid"], r["b_side"])
            links[b] = a
    return links


def link_close(path, cfg, source, coin, source_tid, hedge_tid):
    """Record an explicit, one-to-one late exit. Roll back unless both receipts fit exactly."""
    with connect(path) as db, db:
        db.execute("BEGIN IMMEDIATE")

        def key(name, tid):
            wallet = next((w for w in cfg.wallets if w.name == name), None)
            if wallet is None:
                raise ValueError(f"Неизвестный счёт {name}")
            rows = db.execute(
                "SELECT f.wallet,f.time,f.tid,f.oid,f.side FROM fills f JOIN wallets w ON f.wallet=w.id "
                "WHERE w.network=? AND w.address=? AND f.coin=? AND f.tid=?",
                (cfg.network, wallet.address, coin, str(tid))).fetchall()
            if len(rows) != 1:
                raise ValueError(f"{name} · {coin} · {tid} — требуется одно исполнение")
            return tuple(rows[0])

        a, b = key(source, source_tid), key(cfg.hedge, hedge_tid)
        db.execute("INSERT INTO manual_closes VALUES(?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT DO NOTHING",
                   (coin, *a, *b))
        book = build(cfg, journal(db, cfg))
        source_uid = fill_uid(source, a[1], coin, *a[2:])
        hedge_uid = fill_uid(cfg.hedge, b[1], coin, *b[2:])
        if not any(m.get("manual") and m["a"] == source_uid and m["b"] == hedge_uid
                   for c in book["cycles"] for m in c["matches"]):
            raise ValueError("Исполнения уже распределены или не закрывают одну долю хеджа.")
        book["asof"] = max(book["asof"], report_time(db, cfg) or 0)
        cache(db, cfg, book)


def journal(db, cfg):
    result = {}
    for wallet in cfg.wallets + cfg.observers:
        row = db.execute("SELECT w.id,s.through_ms,s.warnings FROM wallets w "
                         "JOIN sync_state s ON w.id=s.wallet WHERE network=? AND address=?",
                         (cfg.network, wallet.address)).fetchone()
        if not row:
            if wallet in cfg.observers:
                continue
            raise ValueError(f"{wallet.name}: нет синхронизации")
        wid = row["id"]
        data = {"through": row["through_ms"], "alerts": json.loads(row["warnings"])}
        for table in ("fills", "funding", "orders"):
            data[table] = [json.loads(r[0]) for r in db.execute(
                f"SELECT raw FROM {table} WHERE wallet=? ORDER BY time", (wid,))]
        data["states"] = {r["dex"]: (r["time"], json.loads(r["positions"])) for r in db.execute(
            "SELECT * FROM position_snapshots WHERE wallet=?", (wid,))}
        data["margins"] = margins_near_fills(db, wid)
        data["leverage"] = {}
        for r in db.execute("SELECT * FROM leverage_samples WHERE wallet=? ORDER BY coin,time", (wid,)):
            data["leverage"].setdefault(r["coin"], []).append((r["time"], r["factor"]))
        data["changes"] = {}
        for r in db.execute("SELECT * FROM leverage_changes WHERE wallet=? ORDER BY coin,time", (wid,)):
            data["changes"].setdefault(r["coin"], []).append((r["time"], r["factor"]))
        result[wallet.name] = data
    result[cfg.hedge]["manualCloses"] = manual_closes(db, cfg)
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
                or book.get("window") != cfg.match_seconds or book.get("callGroups") != cfg.groups
                or book.get("manualCloses") != manual_closes(db, cfg)
                or book.get("callExcluded") != cfg.call_excluded
                or book.get("observerAddresses") != cfg.observer_addresses):
            # Rebuild legacy associations from original receipts, even offline.
            return build(cfg, journal(db, cfg))
        book["cycles"] = [json.loads(r[0]) for r in db.execute(
            "SELECT data FROM trade_cycles WHERE scope=? ORDER BY cycle", (cfg.scope,))]
        return book
    finally:
        db.rollback()
