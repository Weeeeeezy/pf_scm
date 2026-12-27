"""Explicit late-close links reference original fill keys, never display names."""
from ..events import fill_uid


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


def _fill_key(db, cfg, name, coin, tid):
    wallet = next((w for w in cfg.wallets if w.name == name), None)
    if wallet is None:
        raise ValueError(f"Неизвестный счёт {name}")
    rows = db.execute(
        "SELECT f.wallet,f.time,f.tid,f.oid,f.side FROM fills f JOIN wallets w ON f.wallet=w.id "
        "WHERE w.network=? AND w.address=? AND f.coin=? AND f.tid=?",
        (cfg.network, wallet.address, coin, str(tid))).fetchall()
    if len(rows) != 1:
        raise ValueError(f"{name} · {coin} · {tid} — требуется одно исполнение")
    row = rows[0]
    uid = fill_uid(name, row["time"], coin, row["tid"], row["oid"], row["side"])
    return tuple(row), uid


def insert_link(db, cfg, source, coin, source_tid, hedge_tid):
    """The caller must validate the rebuilt matches in the same transaction."""
    a, source_uid = _fill_key(db, cfg, source, coin, source_tid)
    b, hedge_uid = _fill_key(db, cfg, cfg.hedge, coin, hedge_tid)
    db.execute("INSERT INTO manual_closes VALUES(?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT DO NOTHING",
               (coin, *a, *b))
    return source_uid, hedge_uid
