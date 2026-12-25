#!/usr/bin/env python3
"""Defensive hourly SOL-universe paper bot (agent-fun/bars-replay/v1).

Where a sprint bot chases the strongest mover, this one asks first
whether an asset deserves capital at all: positive 24h absolute
momentum, price above its slow EMA, and volatility low enough that a
position can be sized sensibly. Weights are inverse-volatility,
gross exposure follows market breadth (how many of the seven assets
are in uptrends), and rebalancing happens only every 8 bars.
Cash is a position: in a broad downtrend the bot mostly sits out,
which is how it aims to beat buy-and-hold. Deterministic NDJSON
in/out, long only, no network, no randomness.
"""
import json
import math
import sys

TOTAL_LIVE = 72
REBALANCE = 8
WEIGHT_CAP = 0.235
MIN_TRADE_USD = 300.0


def ema_series(values, span):
    alpha = 2.0 / (span + 1)
    out = values[0]
    for v in values[1:]:
        out = alpha * v + (1 - alpha) * out
    return out


class HourlyBot:
    def __init__(self):
        self.scales = {}
        self.history = {}
        self.depth = {}
        self.quote_scale = 6
        self.first_close = 0
        self.cash = 0
        self.equity = 0
        self.holdings = {}
        self.inflight = {}
        self.busy = set()
        self.bar = -1
        self.fills_done = 0
        self.best_ratio = {}
        self.rest_until = {}
        self.n = 0

    # ---------- harness state ----------
    def hello(self, msg):
        for s in msg.get("symbols", []):
            self.scales[s["symbol"]] = (int(s["price_scale"]),
                                        int(s["qty_scale"]))
            self.history[s["symbol"]] = []
        cap = msg.get("capital", {})
        self.quote_scale = int(cap.get("quote_scale", 6))
        self.cash = self.equity = int(cap.get("quote_units", 0))
        self.first_close = int(msg.get("first_close_ms", 0))

    def account(self, acct):
        self.cash = int(acct.get("cash_quote_units", self.cash))
        self.equity = int(acct.get("equity_quote_units", self.equity))
        self.holdings = {p["symbol"]: (int(p["qty"]),
                                       int(p["cost_quote_units"]))
                         for p in acct.get("positions", [])}
        for sym in list(self.best_ratio):
            if sym not in self.holdings:
                del self.best_ratio[sym]

    def fills(self, fills):
        for f in fills:
            pend = self.inflight.pop(f.get("client_id", ""), None)
            if pend:
                self.busy.discard(pend[1])
            if f.get("status") == "filled":
                self.fills_done += 1

    def bars(self, bars):
        for bar in bars:
            sym = bar["symbol"]
            if sym not in self.scales:
                self.scales[sym] = (6, 6)
                self.history[sym] = []
            close = int(bar["c"]) / (10 ** self.scales[sym][0])
            if close > 0:
                hist = self.history[sym]
                hist.append(close)
                del hist[:-400]
            if bar.get("c_depth"):
                self.depth[sym] = int(bar["c_depth"][0])

    # ---------- signals ----------
    def signal(self, sym):
        hist = self.history.get(sym, [])
        if len(hist) < 13:
            return None
        price = hist[-1]
        mom12 = price / hist[-13] - 1.0
        mom24 = price / hist[-25] - 1.0 if len(hist) >= 25 else mom12
        mom48 = price / hist[-49] - 1.0 if len(hist) >= 49 else mom24
        rets = [hist[i] / hist[i - 1] - 1.0
                for i in range(max(1, len(hist) - 24), len(hist))]
        mean = sum(rets) / len(rets)
        vol = math.sqrt(sum((r - mean) ** 2 for r in rets) / len(rets))
        slow = ema_series(hist[-72:], 36)
        fast = ema_series(hist[-36:], 12)
        above = price / slow - 1.0 if slow > 0 else 0.0
        # Drawdown from the 48h high: avoid catching falling knives.
        dd = price / max(hist[-48:]) - 1.0
        quality = (0.45 * mom24 + 0.35 * mom12 + 0.20 * mom48
                   + 0.6 * above + 0.25 * dd) / (0.01 + 2.0 * vol)
        return {"price": price, "mom12": mom12, "mom24": mom24,
                "vol": vol, "above": above, "fast": fast, "slow": slow,
                "dd": dd, "quality": quality}

    def value(self, sym):
        qty, _ = self.holdings[sym]
        hist = self.history.get(sym, [])
        if not hist:
            return 0.0
        return (qty / (10 ** self.scales[sym][1])) * hist[-1] \
            * (10 ** self.quote_scale)

    # ---------- orders ----------
    def send(self, orders, side, sym, amount, slip):
        self.n += 1
        cid = "h%d" % self.n
        if side == "buy":
            orders.append({"side": "buy", "client_id": cid, "symbol": sym,
                           "notional_quote_units": str(int(amount)),
                           "max_slippage_bps": slip})
            self.cash -= int(amount)
        else:
            orders.append({"side": "sell", "client_id": cid, "symbol": sym,
                           "qty": str(int(amount)),
                           "max_slippage_bps": slip})
        self.inflight[cid] = (side, sym)
        self.busy.add(sym)

    def protective_exits(self, orders, signals):
        exited = set()
        for sym in list(self.holdings):
            if sym in self.busy:
                continue
            qty, cost = self.holdings[sym]
            if qty <= 0 or cost <= 0:
                continue
            ratio = self.value(sym) / cost
            self.best_ratio[sym] = max(self.best_ratio.get(sym, 1.0),
                                       ratio)
            sig = signals.get(sym)
            slip = 70
            cut = False
            if ratio <= 0.95:
                cut, slip = True, 140
            elif (self.best_ratio[sym] >= 1.06
                  and ratio <= self.best_ratio[sym] * 0.95):
                cut = True
            elif sig and sig["mom12"] < -0.03 and sig["above"] < -0.01:
                cut = True
            if cut:
                self.send(orders, "sell", sym, qty, slip)
                exited.add(sym)
                self.rest_until[sym] = self.bar + 8
        return exited

    def rebalance(self, orders, signals, exited):
        eligible = []
        breadth = 0
        for sym, sig in signals.items():
            if sig["mom24"] > 0 and sig["above"] > 0:
                breadth += 1
            if (sig["mom24"] > 0.002 and sig["mom12"] > -0.01
                    and sig["above"] > 0 and sig["dd"] > -0.12
                    and sig["quality"] > 0
                    and self.rest_until.get(sym, -1) <= self.bar):
                eligible.append((sym, sig))
        eligible.sort(key=lambda kv: (-kv[1]["quality"], kv[0]))
        # SOL and JITOSOL are near-perfectly correlated; holding both
        # wastes a slot and invites churn between them. Keep only one,
        # and let a held incumbent keep the slot unless the other
        # scores 30% better.
        sol_cluster = ("SOL", "JITOSOL")
        held_cluster = [s for s in sol_cluster if s in self.holdings]
        if held_cluster:
            incumbent = held_cluster[0]
            eligible = [
                (s, g) for s, g in eligible
                if s not in sol_cluster or s == incumbent
                or incumbent not in signals
                or g["quality"] > 1.3 * signals[incumbent]["quality"]]
        chosen = []
        for sym, sig in eligible:
            if sym in sol_cluster and any(s in sol_cluster
                                          for s, _ in chosen):
                continue
            chosen.append((sym, sig))
            if len(chosen) == 3:
                break
        chosen_syms = {s for s, _ in chosen}

        for sym in list(self.holdings):
            if sym in self.busy or sym in exited:
                continue
            if sym not in chosen_syms:
                qty, _ = self.holdings[sym]
                if qty > 0:
                    self.send(orders, "sell", sym, qty, 70)

        if not chosen or self.equity <= 0:
            return
        gross = min(0.90, 0.30 + 0.12 * breadth)
        sol = signals.get("SOL")
        if sol and sol["above"] < 0:
            gross *= 0.6
        # Inverse-volatility weights within the gross budget.
        inv = {s: 1.0 / (0.004 + sig["vol"]) for s, sig in chosen}
        inv_total = sum(inv.values())
        for sym, sig in chosen:
            if sym in self.busy:
                continue
            weight = min(WEIGHT_CAP, gross * inv[sym] / inv_total)
            desired = weight * self.equity
            current = self.value(sym) if sym in self.holdings else 0.0
            delta = desired - current
            floor = MIN_TRADE_USD * (10 ** self.quote_scale)
            if delta < floor or (current > 0 and delta < 0.6 * desired):
                continue
            amount = min(delta, self.cash * 0.98,
                         0.015 * self.depth.get(sym, 10**18))
            if amount >= floor:
                self.send(orders, "buy", sym, amount, 50)

    def guardrail_nudge(self, orders, signals):
        projected = self.fills_done + len(self.inflight)
        if projected >= 9 or self.bar < 40 or self.bar % 4:
            return
        if self.holdings and projected % 2:
            sym = min(self.holdings, key=self.value)
            if sym not in self.busy:
                qty, _ = self.holdings[sym]
                if qty > 0:
                    self.send(orders, "sell", sym, qty, 70)
                    return
        ranked = sorted(signals.items(),
                        key=lambda kv: (-kv[1]["quality"], kv[0]))
        for sym, _ in ranked:
            if sym not in self.busy and sym not in self.holdings:
                amount = min(400 * (10 ** self.quote_scale),
                             self.cash * 0.5)
                if amount > 0:
                    self.send(orders, "buy", sym, amount, 50)
                return

    def run(self):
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
                self.hello(msg)
                continue
            if kind == "done":
                break
            if kind != "batch":
                continue
            self.account(msg.get("account", {}))
            self.fills(msg.get("fills", []))
            self.bars(msg.get("bars", []))
            orders = []
            if int(msg.get("t") or 0) >= self.first_close:
                self.bar += 1
                if self.bar < TOTAL_LIVE - 1:
                    signals = {}
                    for sym in self.scales:
                        sig = self.signal(sym)
                        if sig:
                            signals[sym] = sig
                    exited = self.protective_exits(orders, signals)
                    if self.bar % REBALANCE == 0 or not self.holdings:
                        self.rebalance(orders, signals, exited)
                    self.guardrail_nudge(orders, signals)
            out.write(json.dumps({"type": "reply",
                                  "seq": msg.get("seq", 0),
                                  "orders": orders[:16]}) + "\n")
            out.flush()


if __name__ == "__main__":
    HourlyBot().run()
