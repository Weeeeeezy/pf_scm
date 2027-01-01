"""Identify external deposit candidates before applying the current wallet list."""
from decimal import Decimal, InvalidOperation
import re

from ..events import number
from ..expenses import core, solana

MIN_USDC = Decimal("0.01")
TOKEN = "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA"
HELPERS = {
    "11111111111111111111111111111111",            # System
    "ComputeBudget111111111111111111111111111111",
    "ATokenGPvbdGVxr1b2hvZbsiqW5xWH25efTNsLJA8knL",  # Associated token account
    "MemoSq4gqABAXKb96qnH8TysNcWxMyWCqXgDLGmfcHr",
    "Memo1UhkJRfHyvLMcVucJwxXeuD728EqVDDwQDxFMNo",
}


def core_deposit(item, address):
    """Use actual USDC credited, including spot precision beyond the rounded usdcValue."""
    try:
        d = item["delta"]
        address = address.lower()
        if not re.fullmatch(r"0x[0-9a-f]{40}", address):
            return None
        if d["type"] == "send" and d["token"] == "USDC":
            if d["destination"].lower() != address:
                return None
            sender, amount = d["user"].lower(), number(d["amount"])
            if not re.fullmatch(r"0x[0-9a-f]{40}", sender):
                return None
        elif d["type"] == "deposit" and d.get("token", "USDC") == "USDC":
            # Native ledger deposits have no sender field.
            if d.get("destination", address).lower() != address:
                return None
            sender, amount = "", number(d["usdc"])
        else:
            return None
        if sender in (address, core.PUMP) or amount < MIN_USDC:
            return None
        return dict(amount=amount, sender=sender)
    except (AttributeError, KeyError, TypeError, ValueError, InvalidOperation):
        return None


def _raw(value):
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{1,20}", value) or int(value) >= 2**64:
        raise ValueError("Invalid SPL amount")
    return int(value)


def _balances(rows, keys):
    """Map each USDC token account to its owner and raw six-decimal balance."""
    balances = {}
    for row in rows:
        if row["mint"] != solana.USDC:
            continue
        index, owner = row["accountIndex"], row["owner"]
        if type(index) is not int or index < 0 or not isinstance(owner, str) or not owner:
            raise ValueError("Invalid SPL account")
        key = keys[index]["pubkey"]
        token = row["uiTokenAmount"]
        if not isinstance(key, str) or not key or key in balances or token.get("decimals", 6) != 6:
            raise ValueError("Invalid USDC balance")
        balances[key] = owner, _raw(token["amount"])
    return balances


def _direct_transfer(instructions):
    # Program payouts, swaps and the Pump bridge can all contain inner SPL transfers.
    # Only ordinary top-level transfers with optional setup instructions qualify.
    transfer = None
    for instruction in instructions:
        program = instruction["programId"]
        if program in HELPERS:
            continue
        if program != TOKEN or transfer is not None:
            return None
        parsed = instruction["parsed"]
        info = parsed["info"]
        if parsed["type"] == "transfer":
            raw = _raw(info["amount"])
        elif parsed["type"] == "transferChecked" and info["mint"] == solana.USDC:
            if info["tokenAmount"]["decimals"] != 6:
                return None
            raw = _raw(info["tokenAmount"]["amount"])
        else:
            return None
        transfer = info["source"], info["destination"], raw
    return transfer


def solana_deposit(tx, owner):
    """Require a single, balanced USDC debit and credit in a finalized jsonParsed transaction."""
    try:
        meta, msg = tx["meta"], tx["transaction"]["message"]
        if meta["err"] is not None:
            return None
        transfer = _direct_transfer(msg["instructions"])
        if not transfer:
            return None
        src, dst, raw = transfer
        before = _balances(meta["preTokenBalances"], msg["accountKeys"])
        after = _balances(meta["postTokenBalances"], msg["accountKeys"])
        # A fee sponsor or delegated authority need not own the debited tokens.
        sender = before[src][0]
        if sender in (owner, solana.VAULT, solana.PUMP) or after[dst][0] != owner:
            return None
        if any(before[k][0] != after[k][0] for k in before.keys() & after.keys()):
            return None
        changes = {k: after.get(k, (None, 0))[1] - before.get(k, (None, 0))[1]
                   for k in before.keys() | after.keys()}
        if {k: v for k, v in changes.items() if v} != {src: -raw, dst: raw}:
            return None
        amount = Decimal(changes[dst]) / 10**6
        return dict(amount=amount, sender=sender) if amount >= MIN_USDC else None
    except (AttributeError, IndexError, KeyError, TypeError, ValueError):
        return None
