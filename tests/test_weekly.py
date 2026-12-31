"""Fourteen-day score, causal signals, rank and execution tests on synthetic stock bars."""

from datetime import date, datetime, timedelta
from math import prod
import unittest
from zoneinfo import ZoneInfo

from engine import Settings, Tape, WARM
from strategies import MODELS, make_engine, weekly_stats, weekly_windows
from experiments.fortnight import select, summary

ET = ZoneInfo('America/New_York')


def make_tape(*codes):
    ds = [date(2025, 5, 1) + timedelta(days=k) for k in range(72)]
    days = [d.isoformat() for d in ds if d.weekday() < 5]
    data = {
        code: {
            d: [
                (
                    datetime.fromisoformat(d + 'T09:30').replace(tzinfo=ET) + timedelta(minutes=i * 5),
                    100,
                    100.1,
                    99.9,
                    100,
                    1000,
                )
                for i in range(78)
            ]
            for d in days
        }
        for code in codes
    }
    return Tape(data)


def edit(t, i, code='MU', px=101.0, volume=2500, op=100.0, low=None, high=None):
    b = t.data[code][t.days[WARM]]
    b[i] = (b[i][0], op, high or max(px, op) + 0.05, low or min(px, op) - 0.05, px, volume)


def advance(model, t, n, **kw):
    e = make_engine(model, t, Settings(**kw), WARM, WARM + 1)
    for k in range(n):
        assert e.step()
    return e


class CalendarTests(unittest.TestCase):
    def test_calendar_windows_compound_and_include_idle_intervals(self):
        dates = ['2025-05-02', '2025-05-05', '2025-05-08', '2025-05-12', '2025-05-15']
        rows = [dict(day=d, ret=r) for d, r in zip(dates, [0.10, 0, -0.1, 0, 0])]
        a = weekly_windows(rows, window=7)
        self.assertEqual(len(a), 8)
        self.assertEqual((a[0]['start'], a[0]['end']), (dates[0], dates[2]))
        self.assertAlmostEqual(a[0]['ret'], -0.01)
        self.assertAlmostEqual(a[1]['ret'], -0.10)
        self.assertEqual(weekly_stats(rows, window=7)['flat'], 1)
        self.assertEqual(weekly_stats(rows, window=7)['rate'], 0)
        with self.assertRaises(ValueError):
            weekly_windows(rows[::-1])
        self.assertIsNone(weekly_stats(rows[:2])['rate'])

    def test_default_full_14_day_windows_and_bad_arguments(self):
        rows = [dict(day='2025-06-01', ret=0.1), dict(day='2025-06-13', ret=-0.1)]
        self.assertEqual(weekly_windows(rows), [])
        self.assertIsNone(weekly_stats(rows)['rate'])
        rows.append(dict(day='2025-06-14', ret=0))
        self.assertEqual(weekly_stats(rows)['count'], 1)
        rows.append(dict(day='2025-06-15', ret=0.2))
        values = weekly_windows(rows)
        self.assertEqual(len(values), 2)
        self.assertEqual(values[1]['start'], '2025-06-02')
        self.assertEqual(values[1]['end'], '2025-06-15')
        self.assertAlmostEqual(values[0]['ret'], -0.01)
        self.assertAlmostEqual(values[1]['ret'], 0.08)
        self.assertAlmostEqual(weekly_stats(rows)['rate'], 0.5)
        self.assertEqual(weekly_stats(rows)['window'], 14)
        for invalid in [True, -1, 0, 1.2]:
            with self.assertRaises(ValueError):
                weekly_windows(rows, window=invalid)

    def test_nonoverlapping_partitions_reconcile(self):
        t = make_tape('NVDA')
        scores = summary('volume15', t, WARM, len(t.days), short=True)
        self.assertEqual([g['offset'] for g in scores['phases']], list(range(14)))
        self.assertEqual(sorted(g['weekday'] for g in scores['phases']), sorted(list(range(1, 8)) * 2))
        self.assertEqual(scores['nonoverlap']['count'], scores['phases'][0]['count'])
        self.assertEqual(scores['nonoverlap']['rate'], 0)
        self.assertEqual(sum(g['count'] for g in scores['phases']), scores['count'])
        self.assertEqual(sum(g['positive'] for g in scores['phases']), scores['positive'])

    def test_annual_stats_use_continuous_account_and_delay(self):
        t = make_tape('MU')
        edit(t, 6)
        edit(t, 8, op=101, px=101)
        result = summary('volume15', t, WARM, len(t.days), short=True, years=True)
        self.assertEqual(result['delay'], 1)
        self.assertEqual(result['years'][0]['year'], 2025)
        self.assertEqual(result['trades'], 1)
        self.assertEqual(sum(y['trades'] for y in result['years']), result['trades'])
        self.assertAlmostEqual(prod(1 + y['total'] for y in result['years']), 1 + result['total'])
        self.assertAlmostEqual(sum(y['pnl'] for y in result['years']), result['pnl'])
        self.assertAlmostEqual(result['years'][0]['mdd'], result['mdd'])

    def test_selection_ignores_confirmation(self):
        def model(name, ratio, trades=100, stress=0.001):
            return dict(
                model=name,
                validation=dict(rate=ratio, total=0.01, mdd=0.03, halted=False, trades=trades, sharpe=1.0),
                validationStress=dict(
                    total=stress, rate=0.52, mdd=0.04, trades=trades, halted=False, sharpe=0.4
                ),
                confirmation=dict(rate=1 - ratio),
            )

        candidates = [
            model('a', 0.55),
            model('b', 0.6),
            model('c', 0.7, trades=1),
            model('d', 0.66, stress=-0.001),
        ]
        self.assertEqual(select(candidates)['model'], 'b')
        candidates[0]['confirmation']['rate'] = 1.0
        self.assertEqual(select(candidates)['model'], 'b')
        candidates[1]['validationStress']['mdd'] = 0.059
        self.assertEqual(select(candidates)['model'], 'a')
        candidates[1]['validationStress']['mdd'] = 0.04
        candidates[1]['validation']['sharpe'] = 0.2
        self.assertEqual(select(candidates)['model'], 'a')


class SignalTests(unittest.TestCase):
    def test_completed_15min_boundary_and_volume_prior_six_exact_threshold(self):
        t = make_tape('MU')
        edit(t, 6, volume=2499)
        self.assertIsNone(advance('volume15', t, 7).pending)
        edit(t, 6)
        edit(t, 2, px=100, volume=1000, high=105)
        e = advance('volume15', t, 7)
        self.assertEqual(e.pending['rv'], 2.5)
        self.assertEqual(e.pending['signal'][-5:], '10:05')
        self.assertFalse(e.events)
        edit(t, 4, px=100, volume=1000, high=102)
        self.assertIsNone(advance('volume15', t, 7).pending)

    def test_breadth_requires_majority_even_when_symbol_is_selected(self):
        t = make_tape('MU', 'NVDA')
        edit(t, 6)
        cfg = {'symbols': ('MU',)}
        self.assertIsNone(advance('volume15', t, 7, **cfg).pending)
        edit(t, 6, 'NVDA', px=100.01, volume=1000)
        self.assertEqual(advance('volume15', t, 7, **cfg).pending['symbol'], 'MU')

    def test_bidirectional_stop_target_fill_and_mark(self):
        for side in (1, -1):
            t = make_tape('MU')
            px = 100 + side
            edit(t, 6, px=px)
            if side < 0:
                self.assertIsNone(advance('volume15', t, 7).pending)
            edit(t, 7, px=px, op=px)
            e = advance('volume15', t, 8, short=True)
            p = e.position
            self.assertEqual(p['side'], side)
            self.assertAlmostEqual(p['stop'] / p['entry'], 1 - side * 0.015)
            self.assertAlmostEqual(p['target'] / p['entry'], 1 + side * 0.025)
            self.assertEqual(e.events[0]['reason'], MODELS['volume15'])
            edit(t, 8, px=px, op=px, high=106, low=95)
            e.step()
            self.assertEqual(e.trades[0]['reason'], '止损')
            self.assertAlmostEqual(e.cash, e.cfg.capital + e.trades[0]['pnl'])

    def test_all_models_work_on_truncated_session_prefix(self):
        t = make_tape('MU', 'NVDA')
        edit(t, 6)
        edit(t, 11)
        edit(t, 29)
        edit(t, 53, px=102.0)
        for code in MODELS:
            with self.subTest(code=code):
                full = advance(code, t, 54)
                original = t.data['MU'][t.days[WARM]]
                t.data['MU'][t.days[WARM]] = original[:54]
                short = advance(code, t, 54)
                self.assertEqual(full.pending, short.pending)
                self.assertEqual(full.events, short.events)
                self.assertEqual(full.last, short.last)
                self.assertEqual(full.curve, short.curve)
                t.data['MU'][t.days[WARM]] = original

    def test_streaming_tape_only_one_completed_bar_at_a_time(self):
        full = make_tape('MU', 'NVDA')
        for i in [2, 5, 6, 11, 29, 53]:
            edit(full, i, px=100 + i / 20)
            edit(full, i, 'NVDA', px=100 - i / 20)
        for code in MODELS:
            with self.subTest(code=code):
                live = make_tape(*full.symbols)
                day = full.days[WARM]
                for s in full.symbols:
                    live.data[s][day] = []
                cfg = Settings(short=True)
                a, b = (make_engine(code, t, cfg, WARM, WARM + 1) for t in (full, live))
                for i in range(78):
                    for s in full.symbols:
                        live.data[s][day].append(full.data[s][day][i])
                    self.assertTrue(a.step())
                    self.assertTrue(b.step())
                    self.assertEqual(a.pending, b.pending)
                    self.assertEqual(a.events, b.events)
                    self.assertEqual(a.position, b.position)
                    self.assertEqual(a.nav, b.nav)

    def test_trend_requires_same_side_session_weighted_mean(self):
        t = make_tape('MU')
        edit(t, 6)
        self.assertTrue(advance('trend15', t, 7).pending)
        edit(t, 0, px=120, volume=1000, op=120)
        self.assertTrue(advance('volume15', t, 7).pending)
        self.assertFalse(advance('trend15', t, 7).pending)

    def test_protected_breakeven_cannot_act_before_bar_closes(self):
        for side in [1, -1]:
            t = make_tape('MU')
            px = 100 + side
            edit(t, 6, px=px)
            edit(
                t,
                7,
                op=px,
                px=px + side * 1.7,
                low=px - 0.5 if side == 1 else None,
                high=px + 0.5 if side == -1 else None,
            )
            e = advance('protected15', t, 8, short=True)
            self.assertTrue(e.position)
            self.assertEqual(e.position['stop'], e.position['entry'])
            self.assertFalse(e.trades)
            e.step()
            self.assertEqual(e.trades[0]['reason'], '跳空止损')

    def test_protected_scale_and_blend_fallback(self):
        t = make_tape('MU')
        edit(t, 6)
        sizes = []
        for dd in [0.0, 0.01, 0.02]:
            e = advance('protected15', t, 6)
            e.peak = e.nav / (1 - dd)
            e.step()
            sizes.append(e.pending['qty'])
        self.assertAlmostEqual(sizes[0] / 2, sizes[1], delta=1)
        self.assertAlmostEqual(sizes[0] / 4, sizes[2], delta=1)
        edit(t, 6, px=100.0, volume=1000)
        edit(t, 29, px=100.5, volume=1000)
        edit(t, 53, px=101, volume=1000)
        self.assertFalse(advance('blend15', t, 53).pending)
        self.assertEqual(advance('blend15', t, 54).pending['signal'][-5:], '14:00')

    def test_batch_skipping_display_features_does_not_change_fills(self):
        t = make_tape('MU', 'NVDA')
        for i in [2, 5, 6, 11, 29, 53]:
            edit(t, i, px=100 + i / 20)
            edit(t, i, 'NVDA', px=100 - i / 20)
        for code in MODELS:
            with self.subTest(code=code):
                cfg = Settings(short=True, delay=1)
                a, b = [make_engine(code, t, cfg, WARM, WARM + 2) for _ in range(2)]
                b.quotes = False
                a.run()
                b.run()
                self.assertEqual(a.events, b.events)
                self.assertEqual(a.trades, b.trades)
                self.assertEqual(a.curve, b.curve)
                self.assertEqual(a.daily, b.daily)

    def test_manual_approval_and_timed_flatten(self):
        t = make_tape('MU')
        edit(t, 2, px=99)
        edit(t, 3, px=99, op=99)
        e = make_engine('openfade', t, Settings(), WARM, WARM + 1)
        e.manual = True
        e.run()
        self.assertTrue(e.waiting)
        self.assertEqual(e.index, 3)
        e.decide(True)
        e.run()
        self.assertEqual(e.trades[0]['opened'][-5:], '09:45')
        self.assertEqual(e.trades[0]['exited'][-5:], '10:45')
        self.assertFalse(e.position)
        self.assertTrue(e.done)

    def test_volume15_delay_limit_and_no_resubmission(self):
        t = make_tape('MU')
        edit(t, 6)
        edit(t, 7, px=101, op=101)
        edit(t, 8, px=103, op=103)
        e = advance('volume15', t, 9, delay=1)
        self.assertEqual(len(e.rejections), 1)
        self.assertFalse(e.events)
        self.assertIsNone(e.pending)
        self.assertFalse(e.run().events)
