"""Replay a user-supplied bot start boundary without reading the bot or its logs."""
from collections import defaultdict
from decimal import Decimal


def since_start(book, start, live):
    """Compare new A positions with post-start B fills on the dedicated account.

    An A cycle already open at the boundary stays excluded until flat. A
    reversal is two cycles, so the new side is eligible immediately.
    """
    result = dict(start=start, asof=book["asof"], rows=[])
    if start <= 0 or start > book["asof"]:
        return dict(result, error="Начало запуска за пределами журнала. Проверьте дату и время UTC.")
    if not live["fresh"]:
        return dict(result, error="Для сверки запуска нужны свежие данные по всем счетам.")

    hedge = book["hedge"]
    actual = defaultdict(Decimal)
    initial = defaultdict(Decimal)
    new = defaultdict(Decimal)
    ignored = defaultdict(Decimal)
    incomplete = {coin for _, coin in book["gaps"] if ":" not in coin}
    touched = set()
    for f in book["fills"]:
        name, coin, qty = f["wallet"], f["coin"], Decimal(f["qty"])
        if ":" in coin:  # The live monitor covers the main market only.
            continue
        actual[name, coin] += qty
        if f["time"] > start:
            touched.add(coin)
        elif name == hedge:
            initial[coin] += qty
    for c in book["cycles"]:
        if c["source"] == hedge or ":" in c["coin"]:
            continue
        group = new if c["start"] > start else ignored
        for f in c["legs"]:
            if f["wallet"] == c["source"]:
                group[c["coin"]] += Decimal(f["qty"])
    snapshot = {}
    for row in live["rows"]:
        coin = row["coin"]
        touched.add(coin)
        for p in row["legs"]:
            snapshot[p["wallet"], coin] = Decimal(p["size"])
    for key in actual.keys() | snapshot.keys():
        if actual.get(key, 0) != snapshot.get(key, 0):
            incomplete.add(key[1])
    for coin in sorted(touched | incomplete):
        overlay = actual[hedge, coin] - initial[coin]
        delta = new[coin] + overlay
        result["rows"].append(dict(coin=coin, sourceSize=new[coin], hedgeSize=overlay,
            ignored=ignored[coin], baseline=initial[coin], target=-new[coin],
            delta=None if coin in incomplete else delta))
    return result
