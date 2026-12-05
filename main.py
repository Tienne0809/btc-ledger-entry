#!/usr/bin/env python3
"""BTC Ledger bot (make.fun btc-ledger/v1): one-shot 12-hour momentum rider.

Decision summary (full reasoning in STRATEGY.md):
  * Track the house ledger exactly (integer pBTC, same floors as the grader),
    so every balance, position and pending fill in this file matches the
    replay bit for bit. A decision is only ever written for the asset of
    the line being answered.
  * Flat: once 49 closes exist, on the first line of a step, rank the three
    assets by their 48-candle (12-hour) return; if the leader's return is
    above +0.3% and its close is above its 48-candle EMA, buy it all-in
    (100% of total holdings). One position at a time.
  * Holding: ride it. Sell everything only if the position falls 5% below
    its own peak close (trailing stop) or total equity falls 5% below its
    peak (drawdown governor). After any exit, never re-enter: one shot per
    window, so a choppy market can cost at most one round trip.
  * No trade on the last step (it could never fill); otherwise hold.

Standard library only. Deterministic: no randomness, no time, no I/O
besides the protocol lines. Reads JSON lines on stdin until EOF, writes
exactly one decision line per input line, then exits.
"""

import json
import sys

UNIVERSE = ("ETH", "SOL", "RAY")
STEP_MS = 15 * 60_000
PBTC = 10 ** 12
START_PBTC = PBTC
FEE_BPS = 30
BPS = 10_000

MOM_N = 48            # 48 candles = 12 hours
MOM_THR = 0.003       # leader's 48-candle return must beat +0.3%
EMA_N = 48            # leader's close must sit above its 48-candle EMA
TRAIL = 0.05          # sell when the held asset falls 5% below its peak close
GOV = 0.05            # sell when equity falls 5% below its peak
EXIT_STEP = 288       # never (the window is 288 steps, 0..287)

HOLD = '{"action":"hold"}\n'


def after_fee(x):
    return x * (BPS - FEE_BPS) // BPS


def value(qty, price):
    return qty * price // PBTC


class Bot:
    def __init__(self):
        self.btc = START_PBTC
        self.qty = {a: 0 for a in UNIVERSE}
        self.latest = {}
        self.closes = {a: [] for a in UNIVERSE}
        self.pending = []  # (asset, side, amount, decide_t), in decision order
        self.step = -1
        self.last_t = None
        self.peak = START_PBTC
        self.entry_peak = {}
        self.exited = False
        self.entry_set = None
        self.entry_bought = set()

    # -- exact ledger bookkeeping (mirrors the house LedgerEngine) --
    def equity(self):
        e = self.btc
        for a in UNIVERSE:
            if self.qty[a] > 0 and a in self.latest:
                e += value(self.qty[a], self.latest[a])
        return e

    def _equity_pct(self, pct):
        return self.equity() * pct // 100

    def _pending_for(self, asset):
        return [x for x in self.pending if x[0] == asset]

    def _apply_fill(self, cd):
        for x in list(self.pending):
            if x[0] != cd["asset"]:
                continue
            _, side, amount, _t = x
            op = cd["o"]
            if side == "buy":
                q = after_fee(amount) * PBTC // op
                if q == 0:  # rejected zero_qty: takes no BTC
                    self.pending.remove(x)
                    continue
                self.btc -= amount
                self.qty[cd["asset"]] += q
            else:
                self.btc += after_fee(value(amount, op))
                self.qty[cd["asset"]] -= amount
            self.pending.remove(x)

    def _drop_stale_pending(self, t):
        for x in list(self.pending):
            if t > x[3] + STEP_MS:  # asset had no candle at the next step
                self.pending.remove(x)

    def _buy(self, asset, pct):
        want = self._equity_pct(pct)
        waiting = sum(x[2] for x in self.pending if x[1] == "buy")
        if want > self.btc - waiting:  # the replay would reject: insufficient_btc
            return HOLD
        self.pending.append((asset, "buy", want, self.last_t))
        return '{"action":"buy","pct":%d}\n' % pct

    def _sell(self, asset, pct=100):
        want = self._equity_pct(pct)
        selling = sum(x[2] for x in self.pending
                      if x[1] == "sell" and x[0] == asset)
        left = self.qty[asset] - selling
        if left <= 0:
            return HOLD
        q = want * PBTC // self.latest[asset]
        if q == 0:
            return HOLD
        self.pending.append((asset, "sell", min(q, left), self.last_t))
        return '{"action":"sell","pct":%d}\n' % pct

    # -- signals (floats, deterministic: same input lines, same outputs) --
    def _ret(self, asset, n):
        cs = self.closes[asset]
        if len(cs) <= n:
            return None
        return cs[-1] / cs[-1 - n] - 1.0

    def _ema(self, asset, n):
        cs = self.closes[asset]
        if len(cs) < n:
            return None
        k = 2.0 / (n + 1)
        e = cs[0]
        for c in cs[1:]:
            e = c * k + e * (1 - k)
        return e

    def _held(self, a):
        # A real position; the ~1 pBTC dust a sell can leave behind is not one.
        return (self.qty[a] > 0 and a in self.latest
                and value(self.qty[a], self.latest[a]) > self.equity() // 1000)

    def _invested(self):
        return (any(self._held(a) for a in UNIVERSE)
                or any(x[1] == "buy" for x in self.pending))

    def decide(self, cd):
        a = cd["asset"]
        new_step = self.last_t is None or cd["t"] != self.last_t
        if self.last_t is None:
            self.step = 0
        elif new_step:
            self.step += 1
        self.last_t = cd["t"]
        if new_step:
            self.entry_set = None
            self.entry_bought = set()
        self._drop_stale_pending(cd["t"])
        self._apply_fill(cd)
        self.latest[a] = cd["c"]
        self.closes[a].append(cd["c"])
        if self._held(a):
            self.entry_peak[a] = max(self.entry_peak.get(a, 0), cd["c"])
        if not self.pending:
            e = self.equity()
            if e > self.peak:
                self.peak = e
        e = self.equity()
        # Exits, on the held asset's own line only: a decision answers the
        # line it is written on, so it can only trade that line's asset.
        if self._held(a) and not self._pending_for(a) \
                and not any(x[1] == "buy" for x in self.pending):
            if e < self.peak * (1 - GOV):
                self.exited = True
                return self._sell(a)
            pk = self.entry_peak.get(a, 0)
            if pk and cd["c"] < pk * (1 - TRAIL):
                self.exited = True
                return self._sell(a)
            if self.step >= EXIT_STEP:
                self.exited = True
                return self._sell(a)
        # Entry: freeze the leader on the step's first line, buy it on its line.
        if new_step and not self._invested() and not self.exited:
            best, best_r = None, None
            for x in UNIVERSE:
                r = self._ret(x, MOM_N)
                if r is None:
                    continue
                if best_r is None or r > best_r:
                    best, best_r = x, r
            if best is not None and best_r > MOM_THR:
                em = self._ema(best, EMA_N)
                if em is not None and self.latest[best] > em:
                    self.entry_set = {best}
        if (self.entry_set is not None and a in self.entry_set
                and a not in self.entry_bought and not self._pending_for(a)
                and not any(x[1] == "sell" for x in self.pending)):
            self.entry_bought.add(a)
            return self._buy(a, 100)
        return HOLD


def parse_line(raw):
    try:
        line = raw.decode("utf-8")
    except UnicodeDecodeError:
        return None
    try:
        c = json.loads(line)
    except ValueError:
        return None
    if not isinstance(c, dict):
        return None
    asset, t = c.get("asset"), c.get("t")
    if not isinstance(asset, str) or asset not in UNIVERSE:
        return None
    if type(t) is not int:
        return None
    prices = {}
    for k in ("open", "close"):
        v = c.get(k)
        if not (isinstance(v, str) and v.isascii() and v.isdigit()
                and 0 < len(v) <= 20):
            return None
        prices[k] = int(v)
    if prices["open"] <= 0 or prices["close"] <= 0:
        return None
    return {"asset": asset, "t": t, "o": prices["open"], "c": prices["close"]}


def main():
    bot = Bot()
    src = sys.stdin.buffer
    out = sys.stdout
    while True:
        raw = src.readline()
        if not raw:
            return
        line = raw.rstrip(b"\n")
        if line.endswith(b"\r"):
            line = line[:-1]
        cd = parse_line(line)
        out.write(bot.decide(cd) if cd is not None else HOLD)
        out.flush()


if __name__ == "__main__":
    main()
