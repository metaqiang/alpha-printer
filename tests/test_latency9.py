"""Deterministic fills, costs, data gaps and drawdown controls without Parquet."""

import unittest
from unittest.mock import patch

from experiments import latency9


class LatencyTests(unittest.TestCase):
    def setUp(self):
        self.day = '2025-01-02'
        self.rows = [[100.0] * 4 for _ in range(390)]
        self.sessions = {(self.day, 'MSFT'): self.rows}
        self.signal = dict(
            signal=self.day + ' 10:00',
            symbol='MSFT',
            side=1,
            reference=100,
            limit=100.5,
            riskFactor=1,
            fraction=0.015,
            qty=1,
            target=1000,
        )
        self.plans = dict(
            days=[self.day, '2025-12-31'],
            signals=[self.signal],
            start='2025-01-01',
            target=0.05,
            risk=0.9,
            delay=1,
            slip=0,
            commission=0,
        )

    def replay(self, **kwargs):
        return latency9.simulate(self.plans, self.sessions, **kwargs)

    def test_ignores_saved_quantity_target_and_presignal_quotes(self):
        self.rows[34] = [110, 120, 90, 110]
        self.rows[35] = [100, 106, 100, 102]
        self.rows[36] = [102, 102, 98, 99]
        result = self.replay()
        # 297 shares with 450 USD risk and buffered per-share cost of 1.51071.
        self.assertAlmostEqual(result['equity'], 50000 + 297 * 5 - 0.71)
        self.assertAlmostEqual(result['cagr'], result['total'])
        self.assertEqual(result['observedExitReasons'], {'止盈': 1})
        self.assertEqual(result['marks'], 1)
        self.assertEqual(self.replay(extra=1)['limitRejected'], 1)
        self.assertEqual(self.replay(extra=2)['filled'], 1)

    def test_slippage_before_limit_and_repricing(self):
        self.plans.update(slip=3)
        self.rows[35] = [100.49] * 4
        self.assertEqual(self.replay()['limitRejected'], 1)
        self.rows[36] = [99, 104, 98, 103]
        self.assertEqual(self.replay(extra=1)['observedExitReasons'], {'止盈': 1})

    def test_short_borrow_and_tie(self):
        self.signal.update(side=-1, limit=99.5)
        self.plans.update(commission=1)
        self.rows[35] = [100, 102, 94, 96]
        result = self.replay()
        self.assertEqual(result['ties'], 1)
        self.assertEqual(result['observedExitReasons'], {'止损': 1})
        # 293 shares, two commissions, one rounded sale fee and one day of borrow.
        self.assertAlmostEqual(result['fees'], 2 + 0.61 + 0.06 + 29300 * 5 / 36000)
        self.assertAlmostEqual(result['equity'], 50000 - 293 * 1.5 - result['fees'])

    def test_delayed_flatten_keeps_protection_active(self):
        self.rows[380] = [100, 101, 97, 99]
        self.rows[381] = [104] * 4
        self.assertEqual(self.replay()['observedExitReasons'], {'尾盘清仓': 1})
        self.assertEqual(self.replay(close_delay=1)['observedExitReasons'], {'止损': 1})
        self.rows[380] = [100] * 4
        self.assertGreater(self.replay(close_delay=1)['total'], 0.02)

    def test_missing_minutes(self):
        self.rows[36] = None
        self.assertEqual(self.replay(extra=1)['noQuote'], 1)
        self.assertEqual(self.replay()['missingHeldMinutes'], 1)
        self.rows[380] = None
        result = self.replay()
        self.assertFalse(result['complete'])
        self.assertNotIn('cagr', result)
        self.assertIn('15:50', result['missingExit'])

    def test_network_and_study(self):
        with patch.object(latency9, 'source_days', return_value=(self.sessions, {})):
            result = latency9.study('unused', self.plans)
        self.assertEqual(result['plannedEntryET'], '10:05')
        self.assertEqual(len(result['results']), 7)
        self.assertEqual(result['results'][4], self.replay(extra=None))
        self.assertEqual(result['results'][6], self.replay(extra=None, outage_only=True))
        with patch.object(latency9, 'NETWORK', {None: 100}):
            result = self.replay(extra=None)
        self.assertEqual(result['interrupted'], 1)
        self.assertEqual(result['filled'], 0)
        self.assertEqual(result['total'], 0)

    def test_size_halved_then_pause_no_extrapolation(self):
        days = [f'2025-01-{d:02}' for d in range(2, 29)]
        self.plans.update(days=days, signals=[dict(self.signal, signal=d + ' 10:00') for d in days])
        self.rows[35] = [100, 100, 98, 99]
        self.sessions = {(d, 'MSFT'): self.rows for d in days}
        result = self.replay()
        self.assertFalse(result['complete'])
        self.assertGreater(result['reduced'], 0)
        self.assertLess(result['filled'], len(days))
        self.assertGreaterEqual(result['mdd'], 0.11)
        self.assertIn('pausedAt', result)
        self.assertNotIn('cagr', result)

    def test_custom_drawdown_steps_are_absolute(self):
        steps = [[0.04, 0.5], [0.06, 0.25]]
        self.plans.update(steps=steps)
        cfg, _, _ = latency9._validate(self.plans)
        ledger = latency9.Ledger(50000)
        for cash, expected in [(50000, 1.0), (48000, 0.5), (47000, 0.25), (45000, 0.25)]:
            ledger.cash = cash
            qty, scale = latency9._quantity(self.signal, cfg, ledger, steps)
            self.assertEqual(scale, expected)
            self.assertEqual(qty, int((cash * 0.009 * expected - 0.02) / 1.51071))
        self.plans['steps'] = steps[::-1]
        with self.assertRaises(ValueError):
            self.replay()

    def test_unrepresentable_plan(self):
        self.plans['signals'].append(self.signal)
        with self.assertRaises(ValueError):
            self.replay()
        self.plans['signals'].pop()
        self.plans.update(pauses=1)
        with self.assertRaises(ValueError):
            self.replay()


if __name__ == '__main__':
    unittest.main()
