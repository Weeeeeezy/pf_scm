"""SQLite connection lifecycle and durable wallet identity (network, address)."""
from contextlib import closing, contextmanager
from datetime import datetime, timezone
import json
import sqlite3


def encode(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=str)


@contextmanager
def connect(path):
    with closing(sqlite3.connect(path, timeout=15)) as db:
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("PRAGMA synchronous=FULL")
        db.row_factory = sqlite3.Row
        yield db


def backup_daily(db, path):
    if not db.execute("SELECT 1 FROM sync_state LIMIT 1").fetchone():
        return
    date = datetime.now(timezone.utc).date().isoformat()
    dest = path.parent / "backups" / f"{path.stem}-{date}.db"
    if dest.exists():
        return
    dest.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    tmp = dest.with_suffix(".tmp")
    with closing(sqlite3.connect(tmp)) as copy:
        db.backup(copy)
    tmp.replace(dest)


def wallet_id(db, cfg, w):
    role = "observer" if w in cfg.observers else "hedge" if w.hedge else "source"
    db.execute("INSERT INTO wallets(network,address,name,role) VALUES(?,?,?,?) "
               "ON CONFLICT(network,address) DO UPDATE SET name=excluded.name,role=excluded.role "
               "WHERE wallets.name<>excluded.name OR wallets.role<>excluded.role",
               (cfg.network, w.address, w.name, role))
    return db.execute("SELECT id FROM wallets WHERE network=? AND address=?",
                      (cfg.network, w.address)).fetchone()[0]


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
