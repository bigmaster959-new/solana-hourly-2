#!/usr/bin/env python3
"""Breakout-and-breadth bot for the Solana hourly replay (Sprint II).

The contest is 72 scored hourly bars across seven Solana assets, long
only, at most 25% of equity in one name, ranked on net PnL after a
10 bps fee plus 5 bps slippage per fill, with guardrails of at least
8 trades and at most 25% drawdown.  A prize also needs beating the
equal-weight buy-and-hold baseline, so sitting in cash through a
broad rally is as costly as holding through a broad fall.

Design, in plain terms:

* Breadth sets the throttle.  Each bar we look at the median 24h
  return across the whole basket.  When most assets are rising we
  run close to fully invested; when the median is deeply negative we
  cut exposure to about a third, because in that regime buy-and-hold
  is losing money and merely losing less already beats it.
* Breakouts pick the names.  Within the basket we rank by how close
  each close sits to its own recent high, blended with its 12h and
  36h returns, all divided by realised volatility so a calm grind
  upward outranks a single vertical candle.
* Incumbents get a small ranking bonus (hysteresis), so a holding is
  not swapped for a near-identical challenger every few bars; each
  round trip costs roughly 30 bps and churn is a slow leak.
* Exits are faster than entries: a position that falls 5.5% from
  its best close since entry, or closes under its slow average
  with a negative 6h return, is sold at the next open without
  waiting for the scheduled rebalance.  Only four names are held
  at once and a fresh name must clear a stricter score bar, so the
  book concentrates in breakouts that are actually working.
* A quiet book still has to clear the 8-trade guardrail, so late in
  the window small scout positions rotate through unheld names if
  fills are short.  Scouts are 3% of equity: cheap insurance.

Orders decided on a batch fill at the next bar's open (one bar of
latency), so nothing here assumes trading at a close already seen.
Standard library only, no network, fully deterministic: the same
bars always produce the same orders, which the harness requires
because it runs every entry twice and compares the action logs.
"""

import json
import math
import sys

# --- tunables ------------------------------------------------------------
# Tuned on the kit's dev window (a falling tape, where the baseline
# loses money): four concentrated slots, a four-bar rebalance rhythm
# and a stricter entry bar all beat the first draft there, while the
# breadth throttle below still runs near-full in a broad rally so a
# rising tape is not missed.
SLOTS = 4                 # names held at once (cap is 25% each)
CAP = 0.245               # per-name weight ceiling, under the 2500 bps cap
REBAL_EVERY = 4           # bars between scheduled rebalances
DRIFT = 0.04              # ignore target moves under 4% of equity
TRAIL = 0.055             # hard exit: 5.5% below best close since entry
KEEP_BONUS = 0.12         # hysteresis added to a held name's rank score
ENTRY_BAR = 0.2           # minimum rank score for a fresh position
SCOUT = 0.03              # guardrail scout position, fraction of equity
SCOUT_FROM = 26           # scored bar from which scouts may rotate
TRADES_WANTED = 11        # guardrail is 8; aim comfortably above it
SLIP = 90                 # max_slippage_bps we are willing to accept
LAST_ENTRY_BAR = 68       # no fresh buys in the final scored bars


def mean(xs):
    return sum(xs) / len(xs) if xs else 0.0


def median(xs):
    if not xs:
        return 0.0
    ys = sorted(xs)
    mid = len(ys) // 2
    if len(ys) % 2:
        return ys[mid]
    return 0.5 * (ys[mid - 1] + ys[mid])


def sd(xs):
    if len(xs) < 2:
        return 0.0
    m = mean(xs)
    return math.sqrt(sum((x - m) ** 2 for x in xs) / (len(xs) - 1))


def ema_last(xs, span):
    if not xs:
        return 0.0
    k = 2.0 / (span + 1.0)
    acc = xs[0]
    for x in xs[1:]:
        acc += k * (x - acc)
    return acc


class Series:
    """One symbol's rolling hourly bars plus entry bookkeeping."""

    def __init__(self, symbol, price_scale, qty_scale):
        self.symbol = symbol
        self.price_scale = price_scale
        self.qty_scale = qty_scale
        self.closes = []
        self.highs = []
        self.lows = []
        self.best_since_entry = None

    def add(self, bar):
        unit = 10 ** self.price_scale
        close = int(bar["c"]) / unit
        if close <= 0:
            return
        self.closes.append(close)
        self.highs.append(int(bar["h"]) / unit)
        self.lows.append(int(bar["l"]) / unit)
        if len(self.closes) > 300:
            self.closes = self.closes[-300:]
            self.highs = self.highs[-300:]
            self.lows = self.lows[-300:]

    @property
    def last(self):
        return self.closes[-1] if self.closes else 0.0

    def ret(self, bars_back):
        if len(self.closes) < 2:
            return 0.0
        back = min(bars_back, len(self.closes) - 1)
        start = self.closes[-1 - back]
        return self.last / start - 1.0 if start > 0 else 0.0

    def vol(self):
        rets = [math.log(self.closes[i] / self.closes[i - 1])
                for i in range(max(1, len(self.closes) - 30),
                               len(self.closes))
                if self.closes[i - 1] > 0]
        return max(sd(rets), 0.002)

    def breakout(self):
        """0 at the bottom of the recent range, 1 at a fresh high."""
        window = self.highs[-49:-1]
        if not window:
            return 0.5
        peak = max(window)
        floor = min(self.lows[-49:-1]) if len(self.lows) > 1 else peak
        if peak <= floor:
            return 0.5
        return max(0.0, min(1.0, (self.last - floor) / (peak - floor)))

    def rank_score(self):
        """Blend of risk-adjusted drift, breakout position, trend side.

        The drift term divides the average of the 12h and 36h returns
        by realised hourly volatility, so two assets that rose the
        same amount rank by how calmly they did it.  The breakout
        term rewards closes near the top of the 48h range and
        penalises closes near the bottom, which is where falling
        knives live.  Sitting above the slow (34h) average adds a
        fixed bonus; sitting below it subtracts more, because
        counter-trend longs are how a 72h book bleeds.
        """
        v = self.vol()
        drift = (0.5 * self.ret(12) + 0.5 * self.ret(36)) / (v * 5.0)
        near_high = (self.breakout() - 0.55) * 1.4
        above_slow = 0.25 if self.last > ema_last(self.closes, 34) else -0.35
        return drift + near_high + above_slow

    def broken(self):
        """True when the trend case for holding has clearly failed."""
        if len(self.closes) < 8:
            return False
        under_slow = self.last < ema_last(self.closes, 34)
        return under_slow and self.ret(6) < -0.015


class Bot:
    def __init__(self, hello):
        self.series = {}
        for info in hello["symbols"]:
            self.series[info["symbol"]] = Series(
                info["symbol"], info["price_scale"], info["qty_scale"])
        self.warmup = int(hello.get("warmup_bars", 0))
        self.min_notional = int(hello["fees"]["min_notional_quote_units"])
        self.max_orders = int(hello["caps"]["max_orders_per_bar"])
        self.capital = int(hello["capital"]["quote_units"])
        self.fills = 0
        self.counter = 0
        self.last_rebal = -10 ** 9
        self.scout_cursor = 0

    def _id(self, tag):
        self.counter += 1
        return "%s%d" % (tag, self.counter)

    def buy(self, symbol, notional):
        return {"side": "buy", "client_id": self._id("b"),
                "symbol": symbol,
                "notional_quote_units": str(int(notional)),
                "max_slippage_bps": SLIP}

    def sell(self, symbol, qty):
        return {"side": "sell", "client_id": self._id("s"),
                "symbol": symbol, "qty": str(int(qty)),
                "max_slippage_bps": SLIP}

    def exposure(self):
        """Total invested fraction, throttled by basket breadth.

        The median 24h return is the regime gauge: it ignores one
        mooning memecoin and asks what the typical asset is doing.
        A broad rise (median above +2% with most names up) runs at
        98% invested, because buy-and-hold is making money then and
        cash is the losing position.  A flat-to-mildly-down tape
        keeps a majority invested in only the strongest names.  A
        broad fall (median under -3%) cuts to a third: the baseline
        is underwater there, so losing less already beats it, and
        the kept third stays in whatever is still breaking out in
        case the fall is about to reverse.
        """
        med24 = median([s.ret(24) for s in self.series.values()])
        risers = mean([1.0 if s.ret(24) > 0 else 0.0
                       for s in self.series.values()])
        if med24 > 0.02 and risers >= 0.55:
            return 0.98
        if med24 > 0.0:
            return 0.88
        if med24 > -0.03:
            return 0.62
        return 0.34

    def targets(self, held, scored):
        """Desired weight per symbol for this rebalance.

        Every name is rank-scored; held names get the hysteresis
        bonus so a challenger must be clearly better, not merely a
        hair better, to force a swap that pays two fills of costs.
        Only names clearing ENTRY_BAR are bought at all -- on the
        dev window, letting marginal names in was the single most
        expensive habit of the first draft.  Survivors are weighted
        by inverse volatility with a mild rank tilt, clipped at the
        per-name cap, and any clipped weight is handed once to
        names that still have room under the cap.
        """
        scored_names = []
        for name, s in self.series.items():
            score = s.rank_score()
            if name in held:
                score += KEEP_BONUS
            scored_names.append((score, name))
        scored_names.sort(reverse=True)
        budget = self.exposure()
        picks = [(score, name) for score, name in scored_names
                 if score > ENTRY_BAR][:SLOTS]
        if not picks:
            return {}
        raw = {}
        for rank, (_score, name) in enumerate(picks):
            raw[name] = (1.0 / self.series[name].vol()) * (1.0 - 0.09 * rank)
        total = sum(raw.values())
        weights = {name: min(CAP, budget * w / total)
                   for name, w in raw.items()}
        spare = budget - sum(weights.values())
        for name in weights:
            if spare <= 0:
                break
            add = min(spare, CAP - weights[name])
            weights[name] += add
            spare -= add
        return weights

    def on_batch(self, msg):
        seq = int(msg["seq"])
        for bar in msg["bars"]:
            s = self.series.get(bar["symbol"])
            if s is not None:
                s.add(bar)
        for fill in msg.get("fills", []):
            if fill.get("status") == "filled":
                self.fills += 1
        scored = seq - self.warmup
        if scored < 0:
            return []
        account = msg["account"]
        equity = int(account["equity_quote_units"]) or self.capital
        cash = int(account["cash_quote_units"])
        held = {}
        for pos in account["positions"]:
            qty = int(pos["qty"])
            if qty <= 0:
                continue
            s = self.series[pos["symbol"]]
            held[pos["symbol"]] = (qty, qty / (10 ** s.qty_scale)
                                   * s.last * 1e6)
        for name, s in self.series.items():
            if name in held:
                s.best_since_entry = max(s.best_since_entry or s.last, s.last)
            else:
                s.best_since_entry = None
        orders = []
        leaving = set()
        for name, (qty, _value) in sorted(held.items()):
            s = self.series[name]
            peak = s.best_since_entry or s.last
            if (peak > 0 and s.last < peak * (1.0 - TRAIL)) or s.broken():
                orders.append(self.sell(name, qty))
                leaving.add(name)
        history = max((len(s.closes) for s in self.series.values()),
                      default=0)
        due = seq - self.last_rebal >= REBAL_EVERY or not held
        if due and history >= 12 and scored <= LAST_ENTRY_BAR:
            want = self.targets(set(held) - leaving, scored)
            orders.extend(self.trade_toward(want, held, leaving,
                                            equity, cash))
            if orders:
                self.last_rebal = seq
        orders.extend(self.scouts(held, orders, equity, cash, scored))
        return orders[:self.max_orders]

    def trade_toward(self, want, held, leaving, equity, cash):
        orders = []
        freed = 0.0
        for name, (qty, value) in sorted(held.items()):
            if name in leaving:
                freed += value
                continue
            goal = want.get(name, 0.0) * equity
            excess = value - goal
            if name not in want or excess > DRIFT * equity:
                sell_value = value if name not in want else excess
                qty_out = int(qty * min(1.0, sell_value / value)) \
                    if value > 0 else qty
                if qty_out > 0:
                    orders.append(self.sell(name, qty_out))
                    freed += sell_value
        budget = cash + 0.98 * freed
        for name, weight in sorted(want.items(), key=lambda kv: -kv[1]):
            if name in leaving:
                continue
            have = held.get(name, (0, 0.0))[1]
            gap = weight * equity - have
            if gap < DRIFT * equity:
                continue
            notional = min(gap, budget)
            if notional < max(self.min_notional, 0.012 * equity):
                continue
            orders.append(self.buy(name, notional))
            budget -= notional
        return orders

    def scouts(self, held, orders, equity, cash, scored):
        """Rotate 3% scouts so a quiet book clears the trade guardrail."""
        if scored < SCOUT_FROM or scored % 4 != 2:
            return []
        if self.fills + len(orders) >= TRADES_WANTED:
            return []
        busy = {o["symbol"] for o in orders}
        small = [(name, qty) for name, (qty, value) in held.items()
                 if value <= 0.045 * equity and name not in busy]
        if small:
            return [self.sell(name, qty) for name, qty in sorted(small)[:2]]
        names = sorted(self.series,
                       key=lambda n: self.series[n].rank_score(),
                       reverse=True)
        out = []
        spent = 0.0
        for name in names:
            if len(out) >= 2:
                break
            if name in held or name in busy:
                continue
            notional = SCOUT * equity
            if notional >= self.min_notional and \
                    spent + notional <= cash:
                out.append(self.buy(name, notional))
                spent += notional
        return out


def main():
    bot = None
    out = sys.stdout
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            continue
        kind = msg.get("type")
        if kind == "hello":
            bot = Bot(msg)
        elif kind == "batch":
            orders = []
            if bot is not None:
                try:
                    orders = bot.on_batch(msg)
                except Exception:
                    orders = []
            out.write(json.dumps({"type": "reply", "seq": msg["seq"],
                                  "orders": orders}) + "\n")
            out.flush()
        elif kind == "done":
            break


if __name__ == "__main__":
    main()
