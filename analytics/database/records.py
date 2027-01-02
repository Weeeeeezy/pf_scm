"""Write confirmed and provisional receipts. Read the source data for a full replay."""
import json

from ..events import event_id
from .core import encode, wallet_id
from .links import manual_closes, reconciliations
from .positions import observations, save_snapshots


def _save_events(db, wid, batch):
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
    return counts


def save_batch(db, cfg, w, batch, end):
    wid = wallet_id(db, cfg, w)
    old = db.execute("SELECT warnings FROM sync_state WHERE wallet=?", (wid,)).fetchone()
    alerts = set(json.loads(old[0]) if old else []) | set(batch["alerts"])
    counts = _save_events(db, wid, batch)
    save_snapshots(db, wid, batch, end)
    db.execute("INSERT INTO sync_state VALUES(?,?,?) ON CONFLICT(wallet) DO UPDATE SET "
               "through_ms=excluded.through_ms,warnings=excluded.warnings", (wid, end, encode(sorted(alerts))))
    return counts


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
        data.update(observations(db, wid))
        result[wallet.name] = data
    result[cfg.hedge]["manualCloses"] = manual_closes(db, cfg)
    result[cfg.hedge]["reconciliations"] = reconciliations(db, cfg)
    return result
