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

-- An ordered set of offset pairs, anchored by the real hedge correction.
CREATE TABLE IF NOT EXISTS reconciliation_offsets(
 coin TEXT NOT NULL,
 h_wallet INTEGER NOT NULL, h_time INTEGER NOT NULL, h_tid TEXT NOT NULL, h_oid TEXT NOT NULL, h_side TEXT NOT NULL,
 step INTEGER NOT NULL,
 a_wallet INTEGER NOT NULL, a_time INTEGER NOT NULL, a_tid TEXT NOT NULL, a_oid TEXT NOT NULL, a_side TEXT NOT NULL,
 b_wallet INTEGER NOT NULL, b_time INTEGER NOT NULL, b_tid TEXT NOT NULL, b_oid TEXT NOT NULL, b_side TEXT NOT NULL,
 PRIMARY KEY(h_wallet,h_time,coin,h_tid,h_oid,h_side,step),
 FOREIGN KEY(h_wallet,h_time,coin,h_tid,h_oid,h_side) REFERENCES fills(wallet,time,coin,tid,oid,side),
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

-- Network receipts have their own publication cycle and never advance trade cursors.
CREATE TABLE IF NOT EXISTS expense_receipts(
 network TEXT NOT NULL, chain TEXT NOT NULL, address TEXT NOT NULL,
 tx TEXT NOT NULL, time INTEGER NOT NULL, data TEXT NOT NULL,
 PRIMARY KEY(network,chain,address,tx)) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS expense_checks(
 network TEXT NOT NULL, chain TEXT NOT NULL, address TEXT NOT NULL,
 start INTEGER NOT NULL, through_ms INTEGER NOT NULL, warning TEXT,
 PRIMARY KEY(network,chain,address)) WITHOUT ROWID;
