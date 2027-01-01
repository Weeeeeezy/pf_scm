"""Incremental, independent network journals. No writes to fills or trade cursors."""
import json

from ..database import encode


def cursor(db, network, chain, address, start):
    row = db.execute("SELECT start, through_ms FROM expense_checks WHERE network=? AND chain=? AND address=?",
                     (network, chain, address)).fetchone()
    if not row or row["start"] > start:
        return start
    return max(start, row["through_ms"] - 900_000)


def check(db, network, chain, address, start, end, warning=None):
    with db:
        if warning:
            db.execute("INSERT INTO expense_checks VALUES(?,?,?,?,?,?) ON CONFLICT(network,chain,address) "
                       "DO UPDATE SET warning=excluded.warning",
                       (network, chain, address, start, 0, warning))
        else:
            db.execute("INSERT INTO expense_checks VALUES(?,?,?,?,?,NULL) ON CONFLICT(network,chain,address) "
                       "DO UPDATE SET start=MIN(start,excluded.start), through_ms=MAX(through_ms,excluded.through_ms),"
                       " warning=NULL", (network, chain, address, start, end))


def put(db, network, chain, address, tx, stamp, data):
    with db:
        db.execute("INSERT OR IGNORE INTO expense_receipts VALUES(?,?,?,?,?,?)",
                   (network, chain, address, tx, stamp, encode(data)))


def receipts(db, network, chain, address, start):
    for row in db.execute("SELECT tx,time,data FROM expense_receipts WHERE network=? AND chain=? "
                          "AND address=? AND time>=? ORDER BY time,tx", (network, chain, address, start)):
        yield dict(json.loads(row["data"]), tx=row["tx"], time=row["time"])
