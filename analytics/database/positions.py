"""Margin and leverage observations. Live samples never advance history cursors."""
import json

from ..margins import SNAPSHOT_WINDOW_MS
from .core import connect, encode, wallet_id


def saved_snapshots(db, cfg):
    """Only snapshots of the configured accounts on the main DEX are shown live."""
    names = {w.address: w.name for w in cfg.wallets}
    rows = db.execute(
        "SELECT address,time,positions FROM position_snapshots p JOIN wallets w "
        "ON w.id=p.wallet WHERE w.network=? AND dex=''", (cfg.network,))
    return {names[r["address"]]: (r["time"], json.loads(r["positions"]))
            for r in rows if r["address"] in names}


def sample(db, wid, coin, stamp, factor, mode):
    if type(factor) is not int or factor < 1:
        return
    old = db.execute("SELECT factor,mode,time FROM leverage_samples WHERE wallet=? AND coin=? "
                     "ORDER BY time DESC LIMIT 1", (wid, coin)).fetchone()
    if old and (old["time"] >= stamp or (old["factor"], old["mode"]) == (factor, mode)):
        return
    db.execute("INSERT INTO leverage_samples VALUES(?,?,?,?,?)", (wid, coin, stamp, factor, mode))


def save_margins(db, wid, dex, stamp, positions):
    """The exchange timestamp identifies a sample across REST and WebSocket."""
    db.executemany(
        "INSERT INTO margin_snapshots(wallet,coin,time,dex,size,mark,margin_used,leverage,mode) "
        "VALUES(?,?,?,?,?,?,?,?,?) ON CONFLICT(wallet,coin,time,dex) DO NOTHING",
        ((wid, coin, stamp, dex, p["size"], p["mark"], p["marginUsed"], p.get("leverage"), p.get("mode"))
         for coin, p in positions.items() if p.get("marginUsed") is not None))


def _record_positions(db, wid, dex, stamp, positions):
    save_margins(db, wid, dex, stamp, positions)
    for coin, position in positions.items():
        sample(db, wid, coin, stamp, position.get("leverage"), position.get("mode"))


def record_live_margins(path, cfg, wallet, stamp, positions):
    """Persist short-lived positions even if the next REST pass already sees a flat wallet."""
    with connect(path) as db, db:
        # Only a complete sync can promote an external account and its cursor.
        existing = db.execute("SELECT id FROM wallets WHERE network=? AND address=?",
                              (cfg.network, wallet.address)).fetchone()
        wid = existing[0] if existing else wallet_id(db, cfg, wallet)
        _record_positions(db, wid, "", stamp, positions)


def save_snapshots(db, wid, batch, end):
    db.executemany("INSERT INTO leverage_changes VALUES(?,?,?,?,?) ON CONFLICT DO NOTHING",
                   ((wid, *change) for change in batch.get("changes", ())))
    for coin, lev in batch.get("settings", {}).items():
        sample(db, wid, coin, end, lev.get("value"), lev.get("type"))
    for dex, (stamp, positions) in batch["states"].items():
        _record_positions(db, wid, dex, stamp, positions)
        db.execute("INSERT INTO position_snapshots VALUES(?,?,?,?) ON CONFLICT(wallet,dex) "
                   "DO UPDATE SET time=excluded.time,positions=excluded.positions "
                   "WHERE excluded.time>=position_snapshots.time",
                   (wid, dex, stamp, encode(positions)))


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


def observations(db, wid):
    """Position state and the time series used to infer each fill's margin."""
    states = {r["dex"]: (r["time"], json.loads(r["positions"])) for r in db.execute(
        "SELECT * FROM position_snapshots WHERE wallet=?", (wid,))}

    def factors(table):
        result = {}
        for row in db.execute(f"SELECT coin,time,factor FROM {table} WHERE wallet=? ORDER BY coin,time", (wid,)):
            result.setdefault(row["coin"], []).append((row["time"], row["factor"]))
        return result

    return dict(states=states, margins=margins_near_fills(db, wid),
                leverage=factors("leverage_samples"), changes=factors("leverage_changes"))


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
