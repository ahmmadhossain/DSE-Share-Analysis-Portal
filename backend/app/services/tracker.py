"""Watchlists and the portfolio tracker (buy/sell journal -> holdings with profit and loss).

Holdings use the average-cost method: a buy adds its quantity and cost (price x quantity + fees); a sell realises
(price x quantity - fees) - average cost x quantity. Each trade is first restated into today's adjusted terms with the
recorded corporate actions (price_adjustments), because stored prices are back-adjusted: 100 shares bought at 100 before
a 1:1 bonus become 200 shares at 50, so the comparison with today's close stays fair."""

from __future__ import annotations

import sqlite3
from datetime import date

import pandas as pd

from dse_core.db import repository as repo

from . import adjustments, market


class TrackerError(ValueError):
    pass


def _require_symbol(conn: sqlite3.Connection, symbol: str) -> None:
    if not conn.execute("SELECT 1 FROM tickers WHERE symbol=?", (symbol,)).fetchone():
        raise LookupError(f"unknown symbol {symbol}")


def _quotes(conn: sqlite3.Connection, symbols: list[str]) -> dict[str, dict]:
    """Latest close, the close before it and the date, for any symbols (active or not)."""
    out = {}
    for sym in symbols:
        rows = conn.execute(
            "SELECT datetime, close FROM ohlcv WHERE symbol=? AND timeframe='D' ORDER BY datetime DESC LIMIT 2", (sym,)
        ).fetchall()
        if rows:
            out[sym] = {"last_date": rows[0][0][:10], "close": rows[0][1], "prev_close": rows[1][1] if len(rows) > 1 else None}
    return out


# --------------------------------------------------------------------------------------------- watchlists
def watchlist(conn: sqlite3.Connection, list_name: str = "default") -> dict:
    rows = [
        dict(r)
        for r in conn.execute(
            "SELECT symbol, note, added_at FROM watchlist WHERE list_name=? ORDER BY added_at, rowid", (list_name,)
        ).fetchall()
    ]
    snap_rows = {}
    as_of = None
    if rows:
        try:
            as_of, snap = market.snapshot(conn)
            snap_rows = {r["symbol"]: r for r in market.records(snap[snap["symbol"].isin([x["symbol"] for x in rows])])}
        except market.NoMarketData:
            pass
    quotes = _quotes(conn, [r["symbol"] for r in rows if r["symbol"] not in snap_rows])
    items = []
    for r in rows:
        q = snap_rows.get(r["symbol"]) or quotes.get(r["symbol"]) or {}
        items.append({**{k: v for k, v in q.items() if k != "symbol"}, **r})
    lists = [x[0] for x in conn.execute("SELECT DISTINCT list_name FROM watchlist ORDER BY list_name")]
    return {"list_name": list_name, "as_of": as_of, "items": items, "lists": lists}


def watch(conn: sqlite3.Connection, symbol: str, list_name: str = "default", note: str | None = None) -> None:
    _require_symbol(conn, symbol)
    conn.execute(
        """INSERT INTO watchlist (list_name, symbol, note) VALUES (?,?,?)
           ON CONFLICT(list_name, symbol) DO UPDATE SET note=COALESCE(excluded.note, note)""",
        (list_name, symbol, note),
    )
    repo.log_audit(conn, "watchlist_add", symbol, {"list": list_name}, actor="user", commit=False)
    conn.commit()


def unwatch(conn: sqlite3.Connection, symbol: str, list_name: str = "default") -> bool:
    n = conn.execute("DELETE FROM watchlist WHERE list_name=? AND symbol=?", (list_name, symbol)).rowcount
    conn.commit()
    return bool(n)


# --------------------------------------------------------------------------------------------- trade journal
def _position(conn: sqlite3.Connection, portfolio: str, symbol: str) -> dict:
    """Average-cost position from the journal, in today's adjusted terms."""
    adjs = adjustments.load(conn, symbol)
    qty = cost = realized = fees = 0.0
    first = None
    for t in conn.execute(
        "SELECT side, quantity, price, fees, trade_date FROM trades WHERE portfolio_name=? AND symbol=? ORDER BY trade_date, id",
        (portfolio, symbol),
    ).fetchall():
        f = adjustments.factor_at(adjs, t["trade_date"])
        q, p = t["quantity"] / f, t["price"] * f
        fees += t["fees"]
        if t["side"] == "buy":
            first = first or t["trade_date"]
            qty += q
            cost += q * p + t["fees"]
        else:
            avg = cost / qty if qty else 0.0
            realized += q * p - t["fees"] - avg * q
            qty -= q
            cost -= avg * q
            if qty < 1e-6:
                qty = cost = 0.0
                first = None
    return {"quantity": qty, "cost": cost, "realized_pl": realized, "fees": fees, "opened": first}


def add_trade(
    conn: sqlite3.Connection,
    portfolio: str,
    symbol: str,
    side: str,
    quantity: float,
    price: float,
    trade_date: date | str | None = None,
    fees: float = 0.0,
    note: str | None = None,
) -> int:
    _require_symbol(conn, symbol)
    day = str(trade_date or date.today())[:10]
    if side == "sell":
        held = _position(conn, portfolio, symbol)["quantity"]
        f = adjustments.factor_at(adjustments.load(conn, symbol), day)
        if quantity / f > held + 1e-6:
            raise TrackerError(f"cannot sell {quantity:g} {symbol}: only {held * f:g} held on {day}")
    cur = conn.execute(
        "INSERT INTO trades (portfolio_name, symbol, side, quantity, price, fees, trade_date, note) VALUES (?,?,?,?,?,?,?,?)",
        (portfolio, symbol, side, quantity, price, fees, day, note),
    )
    repo.log_audit(
        conn,
        "trade_recorded",
        symbol,
        {"portfolio": portfolio, "side": side, "quantity": quantity, "price": price},
        actor="user",
        commit=False,
    )
    conn.commit()
    return int(cur.lastrowid)


def trades(conn: sqlite3.Connection, portfolio: str = "default") -> list[dict]:
    return [
        dict(r)
        for r in conn.execute(
            "SELECT id, symbol, side, quantity, price, fees, trade_date, note FROM trades WHERE portfolio_name=? ORDER BY trade_date DESC, id DESC",
            (portfolio,),
        ).fetchall()
    ]


def delete_trade(conn: sqlite3.Connection, trade_id: int) -> bool:
    n = conn.execute("DELETE FROM trades WHERE id=?", (trade_id,)).rowcount
    conn.commit()
    return bool(n)


def holdings(conn: sqlite3.Connection, portfolio: str = "default") -> dict:
    symbols = [r[0] for r in conn.execute("SELECT DISTINCT symbol FROM trades WHERE portfolio_name=? ORDER BY symbol", (portfolio,))]
    quotes = _quotes(conn, symbols)
    positions, closed = [], []
    for sym in symbols:
        p = _position(conn, portfolio, sym)
        q = quotes.get(sym, {})
        if p["quantity"] <= 0:
            closed.append({"symbol": sym, "realized_pl": round(p["realized_pl"], 2), "fees": round(p["fees"], 2)})
            continue
        close, prev = q.get("close"), q.get("prev_close")
        value = p["quantity"] * close if close else None
        unreal = value - p["cost"] if value is not None else None
        positions.append(
            {
                "symbol": sym,
                "sector": repo.get_sector(conn, sym),
                "quantity": round(p["quantity"], 4),
                "avg_cost": round(p["cost"] / p["quantity"], 4),
                "cost_basis": round(p["cost"], 2),
                "last_close": close,
                "last_date": q.get("last_date"),
                "market_value": round(value, 2) if value is not None else None,
                "unrealized_pl": round(unreal, 2) if unreal is not None else None,
                "unrealized_pl_pct": round(unreal / p["cost"] * 100, 2) if unreal is not None and p["cost"] else None,
                "day_change": round(p["quantity"] * (close - prev), 2) if close and prev else None,
                "realized_pl": round(p["realized_pl"], 2),
                "opened": p["opened"],
            }
        )
    df = pd.DataFrame(positions)
    cost = float(df["cost_basis"].sum()) if len(df) else 0.0
    value = float(df["market_value"].fillna(0).sum()) if len(df) else 0.0
    for pos in positions:
        pos["weight_pct"] = round(pos["market_value"] / value * 100, 2) if value and pos["market_value"] else None
    realized = sum(x["realized_pl"] for x in positions) + sum(x["realized_pl"] for x in closed)
    portfolios = [x[0] for x in conn.execute("SELECT DISTINCT portfolio_name FROM trades ORDER BY portfolio_name")]
    return {
        "portfolio_name": portfolio,
        "positions": positions,
        "closed": closed,
        "totals": {
            "cost_basis": round(cost, 2),
            "market_value": round(value, 2),
            "unrealized_pl": round(value - cost, 2),
            "unrealized_pl_pct": round((value - cost) / cost * 100, 2) if cost else None,
            "realized_pl": round(realized, 2),
            "day_change": round(float(df["day_change"].fillna(0).sum()), 2) if len(df) else 0.0,
        },
        "portfolios": portfolios,
    }
