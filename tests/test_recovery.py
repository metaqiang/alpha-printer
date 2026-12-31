"""Replay portfolio recovery on synthetic, complete New York sessions."""

from datetime import datetime, timedelta
import unittest

from engine import BARS, WARM
from marketdata import BAR, ET
from opening_flow import FlowSettings, OpeningFlow, OpeningPanel, risk_factor


def simulation(risk=0.20, *, depth=0.0001, side=1, volume=200, capital=50000):
    """Start just past a drawdown trigger. The sixth scan can first qualify."""
    start = datetime(2025, 3, 3, 9, 30, tzinfo=ET)
    days = {}
    for d in range(WARM + 14):
        day = start + timedelta(days=d + 2 * (d // 5))
        bars = days[day.date().isoformat()] = []
        v = 100 if d < WARM + 5 else volume if d == WARM + 5 else 250
        for i in range(BARS):
            o = 100 + side * min(i, 6) / 10
            c = 100 + side * min(i + 1, 6) / 10
            bars.append((day + i * BAR, o, max(o, c) + 0.01, min(o, c) - 0.01, c, v))
    cfg = FlowSettings(risk=risk, capital=capital, delay=1, short=True)
    e = OpeningFlow(OpeningPanel({'AAPL': days}), cfg, WARM)
    e.peak = e.nav / (1 - e.trigger - depth)
    return e


def rows(e, day=5):
    return e.tape.data['AAPL'][e.tape.days[WARM + day]]


def boost_open(e, day):
    bars = rows(e, day)
    for i in range(6):
        bars[i] = (*bars[i][:5], 200)


def advance(e, n):
    for _ in range(n):
        if not e.step():
            raise AssertionError((e.clock, e.note))


def at_scan(e, day=5):
    if e.index > day * BARS + 6:
        raise AssertionError('Scan already passed')
    advance(e, day * BARS + 6 - e.index)


def set_price(bars, i, price):
    stamp, *_, volume = bars[i]
    bars[i] = (stamp, price, price + 0.01, price - 0.01, price, volume)


class RecoveryTest(unittest.TestCase):
    def test_five_valid_entries_are_blocked_before_first_trial(self):
        e = simulation()
        for day in range(5):
            boost_open(e, day)
            at_scan(e, day)
            self.assertEqual(e.last['AAPL']['direction'], 1)
            self.assertGreaterEqual(e.last['AAPL']['rv'], 1.50)
            self.assertTrue(e.halted)
            self.assertIsNone(e.pending)
        at_scan(e)
        self.assertTrue(e.probing)
        self.assertFalse(e.events)

    def test_exact_dollar_thresholds_preserve_inclusive_brakes_and_probe_tiers(self):
        # Compare values a cent either side of each threshold. Binary floating
        # division of 44,500 by 50,000 otherwise gives a drawdown below 11%.
        for risk, levels in ((0.20, (48000, 47000, 46750, 46625)), (0.90, (46000, 44500, 44250, 44125))):
            brake, trigger, deep, severe = levels
            for level in levels:
                for offset in (0.01, 0, -0.01):
                    nav = level + offset
                    with self.subTest(risk=risk, nav=nav):
                        e = simulation(risk)
                        e.peak = 50000
                        e.nav = e.cash = nav
                        if nav > trigger:
                            boost_open(e, 0)
                            at_scan(e, 0)
                            scale = 1 if nav > brake else 0.5
                            self.assertFalse(e.halted)
                            self.assertIsNone(e.pending['probeScale'])
                        else:
                            advance(e, 1)
                            self.assertEqual((e.halted, e.cooldown), (True, 5))
                            at_scan(e)
                            scale = 0.02 if nav <= severe else 0.10 if nav <= deep else 0.25
                            self.assertEqual(e.pending['probeScale'], scale)
                            self.assertIn(f'{scale:.0%}', e.recovery()['message'])
                        self.assertAlmostEqual(e.pending['riskBudget'], nav * risk / 100 * scale)

    def test_exactly_five_scans_then_wait_for_new_qualifying_signal(self):
        for quotes in (False, True):
            with self.subTest(quotes=quotes):
                e = simulation(volume=149)
                e.quotes = quotes
                for remaining in range(5, 0, -1):
                    advance(e, 5)
                    self.assertEqual((e.halted, e.pauses, e.cooldown), (True, 1, remaining))
                    advance(e, 1)
                    self.assertTrue(e.clock.endswith('10:00'))
                    self.assertEqual(e.cooldown, remaining - 1)
                    advance(e, BARS - 6)
                    self.assertEqual(e.recovery()['cooldown'], remaining - 1)
                at_scan(e)
                self.assertEqual(e.last['AAPL']['direction'], 1)
                self.assertAlmostEqual(e.last['AAPL']['rv'], 1.49)
                self.assertTrue(e.halted)
                self.assertFalse(e.probing)
                self.assertIsNone(e.pending)
                at_scan(e, 6)
                self.assertTrue(e.probing)
                self.assertFalse(e.halted)
                self.assertFalse(e.events)
                self.assertTrue(e.pending['signal'].endswith('10:00'))

    def test_qualifying_volume_boundary_and_both_account_tiers(self):
        for risk, limits in ((0.20, (0.04, 0.06, 0.0075, 0.20)), (0.90, (0.08, 0.11, 0.0125, 0.65))):
            for depth, scale in ((0.0001, 0.25), (0.0051, 0.10)):
                with self.subTest(risk=risk, depth=depth):
                    e = simulation(risk, depth=depth, volume=150)
                    state = e.recovery()
                    self.assertEqual(tuple(state[k] for k in ('brake', 'trigger', 'daily', 'cap')), limits)
                    at_scan(e)
                    p = e.pending
                    self.assertEqual((p['rv'], p['probeScale']), (1.5, scale))
                    self.assertAlmostEqual(p['riskBudget'], e.nav * risk / 100 * scale * 0.75**0.5)
                    self.assertLessEqual(p['qty'] * p['limit'], e.nav * limits[3] * scale)
                    self.assertEqual(e.probes, 0)
                    advance(e, 1)
                    self.assertIsNone(e.position)
                    advance(e, 1)
                    self.assertTrue(e.position['opened'].endswith('10:05'))
                    self.assertEqual((e.probes, e.probing, e.exit_next), (1, True, None))
                    self.assertGreater(e.dd, e.trigger)

    def test_winning_long_or_short_restores_half_budget_without_resetting_peak(self):
        for risk in (0.20, 0.90):
            for side in (1, -1):
                with self.subTest(risk=risk, side=side):
                    e = simulation(risk, side=side)
                    peak = e.peak
                    set_price(rows(e), 8, 100 + 5 * side)
                    at_scan(e)
                    advance(e, 3)
                    self.assertEqual((e.trades[0]['side'], e.trades[0]['reason']), (side, '止盈'))
                    self.assertGreater(e.trades[0]['pnl'], 0)
                    self.assertEqual((e.probing, e.halted, e.cooldown, e.pauses), (False, False, 0, 1))
                    self.assertEqual(e.peak, peak)
                    self.assertGreater(e.maxdd, e.trigger)
                    self.assertLess(e.dd, e.trigger)
                    self.assertGreater(e.dd, e.brake)
                    at_scan(e, 6)
                    self.assertIsNone(e.pending['probeScale'])
                    self.assertAlmostEqual(e.pending['riskBudget'], e.nav * risk / 100 * 0.5)
                    self.assertEqual(e.probes, 1)

    def test_loss_or_insufficient_recovery_restarts_five_complete_scans(self):
        for exit_price, reason, next_scale in ((98, '跳空止损', 0.10), (105, '止盈', 0.25)):
            with self.subTest(reason=reason):
                e = simulation(0.90, depth=0.006)
                set_price(rows(e), 8, exit_price)
                at_scan(e)
                self.assertEqual(e.pending['probeScale'], 0.10)
                advance(e, 3)
                self.assertEqual(e.trades[0]['reason'], reason)
                self.assertGreater(e.dd, e.trigger)
                # A win can cross the probe sizing boundary before clearing the halt.
                self.assertEqual(e.dd >= e.trigger + 0.005, next_scale == 0.10)
                self.assertEqual((e.halted, e.probing, e.cooldown, e.pauses), (True, False, 5, 2))
                at_scan(e, 10)
                self.assertEqual((e.cooldown, e.probes), (0, 1))
                self.assertIsNone(e.pending)
                at_scan(e, 11)
                self.assertTrue(e.probing)
                self.assertEqual(e.pending['probeScale'], next_scale)

    def test_manual_skip_or_freeze_cancels_trial_immediately(self):
        for action in ('skip', 'freeze'):
            with self.subTest(action=action):
                e = simulation()
                e.manual = True
                at_scan(e)
                self.assertTrue(e.waiting)
                self.assertFalse(e.step())
                if action == 'skip':
                    e.decide(False)
                else:
                    e.decide(True)
                    e.pause_entries()
                self.assertIsNone(e.pending)
                self.assertEqual((e.halted, e.probing, e.probes, e.pauses), (True, False, 0, 1))
                self.assertEqual(e.cooldown, 0)
                e.frozen = False
                at_scan(e, 6)
                self.assertFalse(e.events)
                self.assertTrue(e.waiting)
                e.decide(True)
                advance(e, 2)
                self.assertEqual((e.probes, e.probing), (1, True))

    def test_freeze_does_not_consume_scans_or_disable_protection(self):
        e = simulation()
        e.pause_entries()
        advance(e, BARS)
        self.assertEqual(e.cooldown, 5)
        e.frozen = False
        at_scan(e, 6)
        advance(e, 2)
        self.assertTrue(e.position)
        e.pause_entries()
        set_price(rows(e, 6), 8, 98)
        advance(e, 1)
        self.assertIsNone(e.position)
        self.assertEqual(e.trades[0]['reason'], '跳空止损')
        self.assertEqual((e.halted, e.cooldown), (True, 5))
        at_scan(e, 7)
        self.assertEqual(e.cooldown, 5)

    def test_rejected_limit_never_counts_as_executed_trial(self):
        for side in (1, -1):
            with self.subTest(side=side):
                e = simulation(side=side)
                set_price(rows(e), 7, 100 + side * 4)
                at_scan(e)
                advance(e, 2)
                self.assertEqual(len(e.rejections), 1)
                self.assertEqual((e.halted, e.probing, e.cooldown, e.pauses), (True, False, 0, 1))
                self.assertEqual((e.probes, e.taken, e.nav), (0, 0, e.cfg.capital))
                self.assertFalse(e.events)
                at_scan(e, 6)
                self.assertEqual(e.pending['probeScale'], 0.25)

    def test_insufficient_budget_cannot_unlock_account(self):
        e = simulation(capital=1000)
        at_scan(e)
        self.assertEqual(e.last['AAPL']['direction'], 1)
        self.assertIsNone(e.pending)
        self.assertEqual((e.halted, e.probing, e.probes, e.cooldown), (True, False, 0, 0))

    def test_extreme_opening_volatility_blocks_even_a_high_volume_signal(self):
        e = simulation(volume=400)
        bars = rows(e)
        for i, c in enumerate((102, 98, 102, 98, 102, 100.6)):
            o = bars[i - 1][4] if i else 100
            bars[i] = (bars[i][0], o, max(o, c), min(o, c), c, 400)
        at_scan(e)
        self.assertEqual(e.last['AAPL']['direction'], 1)
        self.assertGreater(risk_factor(e.history['AAPL'], 4)[1], 0.025)
        self.assertTrue(e.halted)
        self.assertIsNone(e.pending)
        at_scan(e, 6)
        self.assertTrue(e.probing)

    def test_normal_position_crossing_trigger_exits_next_open(self):
        for risk in (0.20, 0.90):
            with self.subTest(risk=risk):
                e = simulation(risk, depth=-0.0002)
                bars = rows(e, 0)
                boost_open(e, 0)
                set_price(bars, 8, 99.7)
                set_price(bars, 9, 99.6)
                advance(e, 8)
                self.assertTrue(e.position)
                self.assertFalse(e.halted)
                advance(e, 1)
                self.assertEqual((e.halted, e.cooldown, e.exit_next), (True, 5, '风险熔断'))
                advance(e, 1)
                self.assertEqual(e.trades[0]['reason'], '风险熔断')
                self.assertEqual((e.pauses, e.probes, e.cooldown), (1, 0, 5))
                at_scan(e, 1)
                self.assertEqual(e.cooldown, 4)

    def test_gap_daily_brake_resets_without_a_portfolio_cooldown(self):
        for risk in (0.20, 0.90):
            with self.subTest(risk=risk):
                e = simulation(risk)
                e.peak = e.nav
                bars = rows(e, 0)
                boost_open(e, 0)
                set_price(bars, 8, 92)
                advance(e, 9)
                self.assertEqual(e.trades[0]['reason'], '跳空止损')
                self.assertGreater(e.dd, e.day_limit)
                self.assertLess(e.dd, e.trigger)
                self.assertTrue(e.daily_halt)
                self.assertEqual((e.halted, e.cooldown, e.pauses), (False, 0, 0))
                at_scan(e, 1)
                self.assertFalse(e.daily_halt)
                self.assertFalse(e.probing)
