"""Reconcile Pump USDC with HyperCore and add only attributable costs, once."""
from collections import Counter
from decimal import Decimal as D

from ..calculator.history import during
from ..events import ZERO
from . import storage


def _candidate(transfer, receipt, address):
    outgoing = transfer["outgoing"]
    elapsed = receipt["time"] - transfer["time"]
    # Solana timestamps have second precision. Keep the matching window short
    # so two deposits for the same amount a few seconds apart stay independent.
    if not -3_000 <= (elapsed if outgoing else -elapsed) <= 10_000:
        return False
    amount = D(transfer["amount"])
    delta, vault = D(receipt["usdc"]), D(receipt["vault"])
    if outgoing:
        # AdminDebit can split the payout into the user credit and several fees.
        return 0 < delta <= amount and -vault == amount
    if receipt["destination"] != address or vault != -delta or amount <= 0:
        return False
    # A ceiling to reject unrelated deposits. Never charge a percentage estimate.
    return ZERO <= vault - amount <= D(transfer["fee"]) + vault / 20


def pairs(core, solana, address):
    """Require a unique match in both directions. Never pick the closest of two."""
    credits = [r for r in solana if r.get("primary")]
    candidates = {c["tx"]: [r for r in credits if _candidate(c, r, address)]
                  for c in core if c["kind"] == "pump"}
    counts = Counter(r["tx"] for options in candidates.values() for r in options)
    return {tx: options[0] for tx, options in candidates.items()
            if len(options) == 1 and counts[options[0]["tx"]] == 1}


def charges(wallet, core, solana, evm):
    linked = pairs(core, solana, wallet.address)
    for c in core:
        fee = D(c["fee"])
        # A fee on an incoming send is paid by the sender. Only a paired
        # deposit can prove that the bridge passed this cost to our wallet.
        if c["outgoing"] and fee:
            yield dict(time=c["time"], kind="withdraw" if c["kind"] == "withdraw" else "transfer",
                       amount=fee, symbol=c["symbol"], chain="core", tx=c["tx"])
        if c["kind"] != "pump":
            continue
        s = linked.get(c["tx"])
        row = dict(time=c["time"], chain="core", tx=c["tx"], symbol="USDC", outgoing=c["outgoing"])
        if s is None:
            yield dict(row, kind="pending", amount=None)
            continue
        sent, received = ((D(c["amount"]), D(s["usdc"])) if c["outgoing"]
                          else (-D(s["usdc"]), D(c["amount"])))
        difference = sent - received
        activation = fee if not c["outgoing"] and c["symbol"] == "USDC" and fee <= difference else ZERO
        yield dict(row, kind="bridge", amount=difference, sent=sent, received=received,
                   activation=activation, signature=s["tx"])
    for chain, token, items in (("solana", "SOL", solana), ("evm", "HYPE", evm)):
        for item in items:
            if D(item["gas"]):
                yield dict(time=item["time"], chain=chain, tx=item["tx"],
                           kind="gas", symbol=token, amount=D(item["gas"]), price=item.get("price"))


def _wallet(db, cfg, w, since, until):
    collections = {}
    checks = []
    issues = []
    for chain, address in (("core", w.address), ("evm", w.address), ("solana", w.solana)):
        if not address:
            collections[chain] = []
            continue
        key = cfg.network, chain, address
        collections[chain] = list(storage.receipts(db, *key, cfg.expenses_from))
        check = db.execute("SELECT start, through_ms, warning FROM expense_checks "
                           "WHERE network=? AND chain=? AND address=?", key).fetchone()
        if not check or not check["through_ms"] or check["start"] > cfg.expenses_from:
            issues.append(chain + " · нет полной загрузки")
        else:
            checks.append(check["through_ms"])
        if check and check["warning"]:
            issues.append(chain + " · " + check["warning"])
    rows = []
    for r in charges(w, **collections):
        if not during(r["time"], since, until):
            continue
        rate = 1 if r["symbol"] == "USDC" else r.get("price")
        usdc = r["amount"] * D(rate) if rate and r["amount"] is not None else None
        rows.append(dict(r, name=w.name, usdc=usdc))
    totals = {kind: sum((r["usdc"] for r in rows if r["kind"] == kind and r["usdc"] is not None), ZERO)
              for kind in ("bridge", "gas", "transfer", "withdraw")}
    return dict(name=w.name, solana=w.solana, rows=rows, issues=issues, through=min(checks, default=None),
                matched=sum(r["kind"] == "bridge" for r in rows), pending=sum(r["usdc"] is None for r in rows),
                activation=sum((r.get("activation", ZERO) for r in rows), ZERO),
                total=sum(totals.values(), ZERO), **totals)


def attach(db, cfg, report, source=None, coin=None, since=None, until=None):
    """Trading PnL stays comparable. Costs without a ticker do not belong to one."""
    if cfg.expenses_from is None or coin or cfg.network != "mainnet":
        return
    selected = [w for w in cfg.wallets if not source or w.name == source]
    with db:
        db.execute("BEGIN")
        accounts = [_wallet(db, cfg, w, since, until) for w in selected if w.network_expenses]
    rows = sorted((r for a in accounts for r in a.pop("rows")), key=lambda r: r["time"], reverse=True)
    sums = {field: sum(a[field] for a in accounts) for field in
            ("total", "bridge", "activation", "transfer", "withdraw", "gas", "matched", "pending")}
    skipped = [w.name for w in selected if not w.network_expenses]
    through = min((a["through"] for a in accounts if a["through"]), default=None)
    stale = not through or report["asof"] - through > 900_000
    partial = bool(sums["pending"] or any(a["issues"] for a in accounts) or stale)
    totals = report["all"]
    fees = totals["fees"] + sums["total"]
    net = None if totals["net"] is None else totals["net"] - sums["total"]
    report["expenses"] = dict(**sums, accounts=accounts, rows=rows, skipped=skipped, start=cfg.expenses_from,
        through=through, partial=partial, totalFees=fees, other=sums["total"] - sums["bridge"],
        totalCosts=fees - totals["funding"],
        net=net, netWithRewardsUsd=None if net is None else net + report["rewards"]["totalUsd"],
        costPer1000=None if net is None or not totals["pumpVolume"] else -net * 1000 / totals["pumpVolume"])
