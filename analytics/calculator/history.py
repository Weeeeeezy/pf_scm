"""History is filtered by individual event time, including on CSV export."""
import csv
from decimal import Decimal
import io

PAGE_SIZE = 50
KINDS = ("fills", "funding", "orders")


def during(t, since, until):
    return (since is None or t >= since) and (until is None or t < until)


def ledger(book, kind="fills", wallet=None, coin=None, since=None, until=None):
    if kind not in KINDS:
        raise ValueError("Неизвестный тип журнала")
    return sorted((r for r in book[kind] if (not wallet or r["wallet"] == wallet)
                   and (not coin or r["coin"] == coin) and during(r["time"], since, until)),
                  key=lambda r: r["time"], reverse=True)


def history_page(rows, kind, page):
    """Totals cover the full selection. Only the visible rows are paged."""
    amounts = {}
    if kind == "fills":
        amounts = {key: sum(Decimal(r[key]) for r in rows) for key in ("fee", "builder")}
        amounts["volume"] = sum(abs(Decimal(r["qty"])) * Decimal(r["price"]) for r in rows)
    elif kind == "funding":
        amounts["funding"] = sum(Decimal(r["amount"]) for r in rows)
    start = (page - 1) * PAGE_SIZE
    return dict(count=len(rows), rows=rows[start:start + PAGE_SIZE], amounts=amounts)


def csv_value(key, value):
    # Wallet aliases and exchange labels are text, even when they resemble formulas.
    if (key in {"wallet", "coin", "kind", "status", "mode", "marginMode"}
            and str(value).lstrip().startswith(("=", "+", "-", "@"))):
        return "'" + str(value)
    return value


def export_csv(rows):
    buf = io.StringIO(newline="")
    if rows:
        columns = [k for k in rows[0] if k != "uid"]
        writer = csv.DictWriter(buf, fieldnames=columns)
        writer.writeheader()
        for row in rows:
            writer.writerow({key: csv_value(key, row[key]) for key in columns})
    return buf.getvalue().encode("utf-8-sig")
