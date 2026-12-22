"""Steady Momentum Desk: a low-volatility crypto momentum bot for predicted.gg.

Design goal: beat the cash-par floor (MPPM gamma=10 > 0) over two 12-hour
UTC splits, not to win a variance lottery. MPPM at gamma=10 punishes a
losing or volatile split far more than it rewards a lucky one, so the bot

* trades spot crypto only, long only, no leverage;
* caps total exposure at 12% of the $100,000 paper equity, spread over the
  four strongest 6-hour momentum names among liquid majors, sized down
  when a name's hourly volatility is high;
* splits every entry into three orders, so a normal rotation produces at
  least ten fills inside the race window;
* tags every race order mf1.<commit8>.<n> so the tape can be matched back
  to the submitted commit (the resting mf1: bind order is separate);
* can flatten everything (``--flatten``) before a split boundary to lock a
  split's return instead of carrying overnight variance into the next one.

Market data comes from Kraken's public OHLC endpoint (the same venue
predicted.gg quotes crypto spot from). Orders go to predicted.gg with the
agent key in the PREDICTED_API_KEY environment variable; the key is never
committed. Standard library only.

Usage:
    PREDICTED_API_KEY=... COMMIT8=<submitted commit, first 8 hex> \
        python3 strategy.py --enter [--start-n 1] [--dry-run]
    PREDICTED_API_KEY=... COMMIT8=... python3 strategy.py --flatten --start-n 50
    PREDICTED_API_KEY=... python3 strategy.py --status
"""

import argparse
import json
import os
import statistics
import sys
import urllib.request

API = "https://predicted.gg"
UA = {"User-Agent": "Mozilla/5.0", "Content-Type": "application/json"}

# symbol on predicted.gg -> Kraken pair, minimum order quantity
UNIVERSE = {
    "BTC-USD": ("XBTUSD", 0.00006),
    "ETH-USD": ("ETHUSD", 0.002),
    "SOL-USD": ("SOLUSD", 0.05),
    "LTC-USD": ("LTCUSD", 0.08),
    "LINK-USD": ("LINKUSD", 0.35),
    "XRP-USD": ("XRPUSD", 4),
    "AVAX-USD": ("AVAXUSD", 0.5),
    "ADA-USD": ("ADAUSD", 20),
    "DOGE-USD": ("DOGEUSD", 50),
    "SUI-USD": ("SUIUSD", 5),
    "NEAR-USD": ("NEARUSD", 1),
    "UNI-USD": ("UNIUSD", 0.7),
}

EQUITY_USD = 100_000.0
MAX_EXPOSURE = 0.12          # fraction of equity across all positions
NAMES = 4                    # diversification across momentum leaders
ORDERS_PER_NAME = 3          # split entries: fills + gentler tape impact
VOL_TARGET = 0.006           # 0.6% hourly vol is "normal" for sizing


def http_json(url, key=None, body=None, method=None):
    headers = dict(UA)
    if key:
        headers["Authorization"] = f"Bearer {key}"
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, headers=headers,
                                 method=method or ("POST" if data else "GET"))
    with urllib.request.urlopen(req, timeout=20) as resp:
        return resp.status, json.loads(resp.read().decode())


def hourly_closes(kraken_pair):
    url = f"https://api.kraken.com/0/public/OHLC?pair={kraken_pair}&interval=60"
    _, payload = http_json(url)
    result = payload["result"]
    key = next(k for k in result if k != "last")
    return [float(row[4]) for row in result[key]]


def momentum_table():
    """6h momentum, 1h/24h context and 24h hourly volatility per symbol."""
    rows = []
    for symbol, (pair, min_qty) in UNIVERSE.items():
        closes = hourly_closes(pair)
        if len(closes) < 25:
            continue
        def ret(n):
            return closes[-1] / closes[-1 - n] - 1.0
        hourly = [closes[i] / closes[i - 1] - 1.0
                  for i in range(len(closes) - 24, len(closes))]
        rows.append({
            "symbol": symbol, "price": closes[-1], "min_qty": min_qty,
            "ret_1h": ret(1), "ret_6h": ret(6), "ret_24h": ret(24),
            "vol_1h": statistics.pstdev(hourly),
        })
    # Rank by 6h momentum per unit of volatility: steady beats spiky.
    for r in rows:
        r["score"] = r["ret_6h"] / max(r["vol_1h"], 0.002)
    rows.sort(key=lambda r: r["score"], reverse=True)
    return rows


def plan_entries(rows):
    """Pick positive-momentum leaders and size each order in USD."""
    picks = [r for r in rows if r["ret_6h"] > 0][:NAMES]
    if not picks:
        return []
    budget = EQUITY_USD * MAX_EXPOSURE
    weights = []
    for r in picks:
        # Inverse-volatility tilt, clamped so one name cannot dominate.
        weights.append(min(1.6, max(0.6, VOL_TARGET / max(r["vol_1h"], 0.002))))
    total_w = sum(weights)
    orders = []
    for r, w in zip(picks, weights):
        per_order = budget * (w / total_w) / ORDERS_PER_NAME
        for _ in range(ORDERS_PER_NAME):
            orders.append({"symbol": r["symbol"], "notional": round(per_order, 2),
                           "price_ref": r["price"], "ret_6h": r["ret_6h"]})
    return orders


def place_order(key, commit8, n, symbol, side, qty=None, notional=None):
    body = {
        "client_order_id": f"mf1.{commit8}.{n}",
        "symbol": symbol,
        "asset_class": "crypto",
        "side": side,
        "type": "market",
        "time_in_force": "gtc",
    }
    if qty is not None:
        body["qty"] = qty
    else:
        body["notional"] = f"{notional:.2f}"
    status, payload = http_json(f"{API}/v1/orders", key=key, body=body)
    order = payload.get("order", {})
    print(f"n={n} {side} {symbol} qty={qty} notional={notional} "
          f"-> HTTP {status} id={order.get('id')} status={order.get('status')}")
    return payload


def cmd_status(key):
    _, account = http_json(f"{API}/v1/account", key=key)
    _, positions = http_json(f"{API}/v1/positions", key=key)
    print(json.dumps({"account": {k: account.get(k) for k in
          ("cash", "equity", "fees_total", "realized_pnl", "unrealized_pnl")},
          "positions": positions}, indent=2))


def cmd_enter(key, commit8, start_n, dry_run):
    rows = momentum_table()
    for r in rows:
        print(f"{r['symbol']:9s} px={r['price']:.6g} 1h={r['ret_1h']*100:+.2f}% "
              f"6h={r['ret_6h']*100:+.2f}% 24h={r['ret_24h']*100:+.2f}% "
              f"vol={r['vol_1h']*100:.2f}% score={r['score']:+.2f}")
    orders = plan_entries(rows)
    if not orders:
        print("no positive 6h momentum; staying in cash beats par")
        return 0
    n = start_n
    for o in orders:
        print(f"plan n={n} buy {o['symbol']} ${o['notional']:.2f}")
        if not dry_run:
            place_order(key, commit8, n, o["symbol"], "buy",
                        notional=o["notional"])
        n += 1
    print(f"next free counter: {n}")
    return 0


def cmd_flatten(key, commit8, start_n, dry_run):
    _, positions = http_json(f"{API}/v1/positions", key=key)
    items = positions.get("items") or positions.get("positions") or []
    n = start_n
    for p in items:
        qty = str(p.get("qty") or p.get("quantity") or "0")
        if float(qty) <= 0:
            continue
        print(f"plan n={n} sell {p['symbol']} qty={qty} (exact holding)")
        if not dry_run:
            # Sell the exact holding string: a hair more is refused.
            place_order(key, commit8, n, p["symbol"], "sell", qty=qty)
        n += 1
    print(f"next free counter: {n}")
    return 0


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--enter", action="store_true")
    ap.add_argument("--flatten", action="store_true")
    ap.add_argument("--status", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--start-n", type=int, default=1)
    args = ap.parse_args()

    key = os.environ.get("PREDICTED_API_KEY", "")
    commit8 = os.environ.get("COMMIT8", "")
    if args.status:
        return cmd_status(key)
    if (args.enter or args.flatten) and not args.dry_run:
        if not key:
            print("PREDICTED_API_KEY is required", file=sys.stderr)
            return 2
        if len(commit8) != 8:
            print("COMMIT8 must be the first 8 hex of the submitted commit",
                  file=sys.stderr)
            return 2
    if args.enter:
        return cmd_enter(key, commit8, args.start_n, args.dry_run)
    if args.flatten:
        return cmd_flatten(key, commit8, args.start_n, args.dry_run)
    ap.print_help()
    return 0


if __name__ == "__main__":
    sys.exit(main())
