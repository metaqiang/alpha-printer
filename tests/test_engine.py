"""Small synthetic NY sessions only. No CSVs, network, broker or random values."""
from datetime import date, datetime, time, timedelta
from math import ceil, floor
from unittest import TestCase
from zoneinfo import ZoneInfo

from engine import BARS, WARM, Engine, Settings, Tape, hit, metrics


NY = ZoneInfo("America/New_York")
DAYS = [d.isoformat() for i in range(40)
        if (d := date(2026, 4, 6) + timedelta(days=i)).weekday() < 5]
D0, D1 = DAYS[WARM:WARM+2]


def bar(day, i, op=100, close=None, volume=1000):
    ts = datetime.combine(date.fromisoformat(day), time(9, 30), NY) + timedelta(minutes=5*i)
    if close is None:
        close = op
    return ts, op, max(close, op) + .1, min(close, op) - .1, close, volume


def panel(*symbols, count=WARM+6):
    # Flat twenty-session history makes the trailing two-bar volume median exactly 2,000.
    flat = {d: [bar(d, i) for i in range(BARS)] for d in DAYS[:count]}
    return {s: {d: list(rows) for d, rows in flat.items()} for s in symbols or ("MU",)}


def trigger(data, day=D0, symbol="MU", side=1, i=6, volume=2000):
    rows = data[symbol][day]
    rows[i] = bar(day, i, 100, 100+side, volume)
    rows[i+1:] = [bar(day, j, 100+side) for j in range(i+1, BARS)]


def replay(data, days=1, **kwargs):
    return Engine(Tape(data), Settings(**kwargs), start=WARM, end=WARM+days)


def advance(engine, n):
    for _ in range(n):
        if not engine.step():
            raise AssertionError("unexpected pause")


class CausalityTests(TestCase):
    def test_scanner_cannot_require_the_rest_of_the_session(self):
        data = panel()
        trigger(data)
        complete = replay(data)
        advance(complete, 7)
        # If the scanner reaches for a future bar, even to normalize volume, this fails.
        data["MU"][D0] = data["MU"][D0][:7]
        prefix = replay(data)
        advance(prefix, 7)
        self.assertEqual(prefix.pending, complete.pending)
        self.assertEqual(prefix.last, complete.last)
        self.assertEqual(prefix.events, [])
        self.assertEqual(prefix.pending["signal"], D0 + " 10:05")
        self.assertEqual(prefix.pending["rv"], 1.5)
        self.assertEqual(prefix.pending["due"], 7)

    def test_appending_days_leaves_fixed_start_prefix_unchanged(self):
        short = panel(count=WARM+5)
        long = panel(count=WARM+6)
        for day in DAYS[WARM:WARM+5]:
            trigger(short, day)
            trigger(long, day)
        trigger(long, DAYS[WARM+5], side=-1, volume=10**9)
        a, b = replay(short, 5).run(), replay(long, 6).run()
        self.assertEqual(len(a.trades), 5)
        for name in ("events", "daily", "curve", "trades"):
            prefix = getattr(a, name)
            self.assertEqual(prefix, getattr(b, name)[:len(prefix)])

    def test_delay_uses_only_the_due_open_not_that_candles_close(self):
        for delay in (0, 1, 2):
            with self.subTest(delay=delay):
                data = panel()
                trigger(data)
                due = 7 + delay
                data["MU"][D0][due] = bar(D0, due, 101.3, 99)
                engine = replay(data, delay=delay, slip=0)
                advance(engine, due)
                self.assertEqual(engine.events, [])
                engine.step()
                self.assertEqual(engine.events[0]["bar"], due)
                self.assertEqual(engine.events[0]["price"], 101.3)
                self.assertEqual(engine.trades[0]["reason"], "止损")

    def test_low_volume_and_large_chase_gap_both_skip_trade(self):
        data = panel()
        trigger(data, volume=1399)  # 2399 / 2000 must not be rounded up to 1.2.
        self.assertEqual(replay(data).run().events, [])
        trigger(data, volume=1400)
        self.assertEqual(len(replay(data).run().trades), 1)
        data["MU"][D0][7] = bar(D0, 7, 102)
        self.assertEqual(replay(data).run().events, [])

    def test_one_sided_limit_committed_before_open_includes_cost(self):
        for side in (-1,1):
            data=panel()
            trigger(data,side=side)
            e=replay(data,short=True,slip=3)
            advance(e,7)
            p=e.pending.copy()
            self.assertAlmostEqual(p['limit'],(100+side)*(1+side*.005))
            data["MU"][D0][7]=bar(D0,7,100-5*side)
            e.step()
            self.assertEqual(e.events[0]['qty'],p['qty'])
            data["MU"][D0][7]=bar(D0,7,p['limit'])
            rejected=replay(data,short=True,slip=3).run()
            self.assertEqual(rejected.events,[])
            self.assertEqual(len(rejected.rejections),1)

    def test_flat_symbol_does_not_count_as_bearish_breadth(self):
        data = panel("MU", "AAPL")
        trigger(data, side=-1)
        engine = replay(data, short=True)
        advance(engine, 7)
        self.assertIsNone(engine.pending)
        self.assertEqual(engine.last["MU"]["msg"], "广度不足")

    def test_cross_sectional_ranking_and_explicit_universe(self):
        data = panel("MU", "AAPL")
        trigger(data, symbol="AAPL")
        trigger(data, symbol="MU", volume=4000)
        auto = replay(data)
        selected = replay(data, symbols=("AAPL",))
        for e in (auto, selected):
            advance(e, 7)
        self.assertEqual(auto.pending["symbol"], "MU")
        self.assertEqual(selected.pending["symbol"], "AAPL")


class FillTests(TestCase):
    def test_round_trip_fees_slippage_and_end_of_session_liquidation(self):
        data = panel()
        trigger(data)
        engine = replay(data, slip=10, commission=1.25)
        advance(engine, 8)
        entry, exit_px = 101*1.001, 101*.999
        qty = floor(.2 * engine.cfg.capital / entry)
        self.assertEqual(engine.position["qty"], qty)
        self.assertAlmostEqual(engine.cash, 50000 - qty*entry - 1.25)
        self.assertAlmostEqual(engine.nav, engine.cash + qty*101)
        self.assertAlmostEqual(engine.fees, 1.25)
        engine.run()
        self.assertEqual(len(engine.trades), 1)
        t = engine.trades[0]
        self.assertEqual(t["exited"], D0 + " 15:50")
        self.assertEqual(t["reason"], "尾盘清仓")
        self.assertIsNone(engine.position)
        self.assertAlmostEqual(t["exit"], exit_px)
        sell_fees = (ceil(exit_px*qty*.0000206*100) + ceil(qty*.000195*100))/100
        self.assertAlmostEqual(t["exit_fee"], 1.25 + sell_fees)
        self.assertAlmostEqual(engine.slippage, (entry-exit_px)*qty)
        net = (exit_px-entry)*qty - 2.5 - sell_fees
        self.assertAlmostEqual(t["pnl"], net)
        self.assertAlmostEqual(engine.cash, 50000 + net)
        self.assertAlmostEqual(metrics(engine)["pnl"], net)

    def test_short_is_opt_in_and_charges_sell_side_and_borrow_once(self):
        data = panel()
        trigger(data, side=-1)
        self.assertEqual(replay(data).run().events, [])
        engine = replay(data, short=True, slip=10, commission=1.25, borrow=36).run()
        self.assertEqual([e["action"] for e in engine.events], ["卖空", "回补"])
        t = engine.trades[0]
        qty = t["qty"]
        sale = 99*.999*qty
        sell_fees = (ceil(sale*.0000206*100) + ceil(qty*.000195*100))/100
        self.assertAlmostEqual(t["entry_fee"], 1.25 + sell_fees + sale*.36/360)
        self.assertAlmostEqual(t["exit_fee"], 1.25)
        self.assertAlmostEqual(t["exit"], 99*1.001)
        self.assertAlmostEqual(engine.nav, 50000 + sale - 99*1.001*qty - engine.fees)
        self.assertAlmostEqual(engine.slippage, 2*.001*99*qty)

    def test_stop_gaps_fill_at_open_and_intrabar_ties_go_against_us(self):
        for side in (1, -1):
            stop, target = 100-side, 100+2*side
            gap = 100-5*side
            self.assertEqual(hit(side, stop, target, bar(D0, 9, gap)), (gap, "跳空止损"))
            tie = (None, 100, 103, 97, 100, 1000)
            self.assertEqual(hit(side, stop, target, tie), (stop, "止损"))
            self.assertEqual(hit(side, stop, target, bar(D0, 9, 100+5*side)), (target, "止盈"))


class RiskAndManualTests(TestCase):
    def test_invalid_settings_rejected_before_replay(self):
        for invalid in (dict(delay=True), dict(delay=1.0), dict(short="yes"),
                        dict(risk=.26), dict(slip=float("nan")), dict(commission=-1),
                        dict(symbols=([],)), dict(symbols=("UNKNOWN",))):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                Settings(**invalid)

    def test_cash_only_run_has_no_invented_ratios(self):
        e = replay(panel(), days=2).run()
        result = metrics(e)
        self.assertEqual(result["trades"], 0)
        self.assertEqual(result["pnl"], 0)
        for name in ("sharpe", "win", "payoff", "pf", "expectancy"):
            self.assertIsNone(result[name])

    def test_manual_freezes_clock_accept_skip_and_pause(self):
        data = panel()
        trigger(data)
        for action in ("accept", "skip", "pause"):
            with self.subTest(action=action):
                e = replay(data)
                e.manual = True
                e.run()
                self.assertTrue(e.waiting)
                self.assertFalse(e.step())
                self.assertEqual(e.index, 7)
                self.assertEqual(e.events, [])
                if action == "pause":
                    e.pause_entries()
                else:
                    e.decide(action == "accept")
                with self.assertRaises(ValueError):
                    e.decide(True)
                self.assertTrue(e.run().done)
                self.assertEqual(len(e.trades), int(action == "accept"))

    def test_pause_does_not_disable_protective_exit(self):
        data = panel()
        trigger(data)
        data["MU"][D0][8] = bar(D0, 8, 97)
        e = replay(data, slip=3)
        advance(e, 8)
        self.assertIsNotNone(e.position)
        e.pause_entries()
        e.run()
        self.assertEqual(e.trades[0]["reason"], "跳空止损")
        self.assertAlmostEqual(e.trades[0]["exit"], 97*.9997)

    def test_daily_brake_blocks_later_candidate_then_resets(self):
        data = panel("MU", "AAPL")
        trigger(data)
        data["AAPL"][D0][6] = bar(D0, 6, 100, 100.05)
        trigger(data, symbol="AAPL", i=10)
        trigger(data, day=D1)
        data["AAPL"][D1][6] = bar(D1, 6, 100, 100.05)
        data["MU"][D0][8] = bar(D0, 8, 100)
        control = replay(data, slip=0).run()
        self.assertEqual([t["symbol"] for t in control.trades], ["MU", "AAPL"])
        data["MU"][D0][8] = bar(D0, 8, 96)
        e = replay(data, days=2, slip=0)
        advance(e, BARS)
        self.assertTrue(e.daily_halt)
        self.assertFalse(e.halted)
        self.assertEqual(len(e.trades), 1)
        e.run()
        self.assertFalse(e.daily_halt)
        self.assertEqual(e.trades[-1]["opened"], D1 + " 10:05")

    def test_drawdown_reduces_size_and_extreme_gap_can_breach_target(self):
        data = panel()
        trigger(data)
        trigger(data, day=D1)
        data["MU"][D0][8] = bar(D0, 8, 78)
        reduced = replay(data, 2, slip=0).run()
        self.assertGreater(reduced.maxdd, .04)
        self.assertLessEqual(reduced.trades[1]["qty"], reduced.trades[0]["qty"] // 2)
        data["MU"][D0][8] = bar(D0, 8, 40)
        breached = replay(data, 2, slip=0).run()
        self.assertTrue(breached.halted)
        self.assertGreater(breached.maxdd, .10)
        self.assertEqual(len(breached.trades), 1)
        self.assertEqual(breached.daily[-1]["ret"], 0)
