"""Manual links reference original fill keys, never display names."""
from itertools import groupby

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


def _uid(row, prefix, name):
    return fill_uid(name, row[prefix + "_time"], row["coin"], row[prefix + "_tid"],
                    row[prefix + "_oid"], row[prefix + "_side"])


def reconciliations(db, cfg):
    """A missing source excludes the entire plan, never just one offset."""
    names = {w.address: w.name for w in cfg.wallets if not w.hedge}
    rows = db.execute(
        "SELECT r.*, a.address AS first, b.address AS second FROM reconciliation_offsets r "
        "JOIN wallets h ON r.h_wallet=h.id JOIN wallets a ON r.a_wallet=a.id "
        "JOIN wallets b ON r.b_wallet=b.id WHERE h.network=? AND h.address=? "
        "ORDER BY h_time,coin,h_tid,h_oid,h_side,step", (cfg.network, cfg.wallets[0].address))
    plans = []
    for hedge, items in groupby(rows, lambda row: _uid(row, "h", cfg.hedge)):
        offsets = []
        for row in items:
            if row["first"] not in names or row["second"] not in names:
                break
            offsets.append([_uid(row, "a", names[row["first"]]), _uid(row, "b", names[row["second"]])])
        else:
            plans.append(dict(hedge=hedge, offsets=offsets))
    return plans


def insert_reconciliation(db, cfg, coin, hedge_tid, offsets):
    """Resolve each (name, tid) once. A second request may replay but never replace a plan."""
    hedge, uid = _fill_key(db, cfg, cfg.hedge, coin, hedge_tid)
    rows = []
    for i, (first, second) in enumerate(offsets):
        if cfg.hedge in (first[0], second[0]):
            raise ValueError("Для взаимозачёта нужны исполнения источников.")
        a, _ = _fill_key(db, cfg, first[0], coin, first[1])
        b, _ = _fill_key(db, cfg, second[0], coin, second[1])
        rows.append((coin, *hedge, i, *a, *b))
    if not rows:
        raise ValueError("Нужна хотя бы одна пара для сверки.")
    existing = db.execute(
        "SELECT * FROM reconciliation_offsets WHERE coin=? AND h_wallet=? AND h_time=? "
        "AND h_tid=? AND h_oid=? AND h_side=? ORDER BY step", (coin, *hedge)).fetchall()
    if not existing:
        db.executemany("INSERT INTO reconciliation_offsets VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", rows)
    elif rows != [tuple(r) for r in existing]:
        raise ValueError("Для этого исполнения хеджа уже сохранена другая сверка.")
    return uid
