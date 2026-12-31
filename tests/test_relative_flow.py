"""Opening peer comparisons, causality and the two verified release records."""

from datetime import datetime, timedelta
from hashlib import sha256
import json
import unittest

import backtests
from engine import BARS, ROOT, WARM
from experiments.recovery6 import path_hash
from marketdata import BAR, ET
import opening_flow as flow


def session(volume=100, prices=(100,) * 6):
    return volume, prices


def up(volume=115, early=101):
    return session(volume, (100.2, 100.6, early, 101.4, 101.8, 102))


def down(volume=125):
    return session(volume, (99.8, 99.4, 99, 98.6, 98.2, 98))


def engine(spec, *, symbols=None, short=True):
    base = datetime(2025, 1, 2, 9, 30, tzinfo=ET)
    data = {}
    for s, (v, prices) in spec.items():
        days = data[s] = {}
        for i in range(WARM + 5):
            start = base + timedelta(days=i)
            rows = days[start.date().isoformat()] = []
            op = 100
            for k in range(BARS):
                close = prices[min(k, 5)] if i == WARM else 100
                rows.append(
                    (
                        start + k * BAR,
                        op,
                        max(close, op) + 0.01,
                        min(close, op) - 0.01,
                        close,
                        v if i == WARM else 100,
                    )
                )
                op = close
    cfg = flow.FlowSettings(short=short, delay=1, symbols=symbols or tuple(spec))
    return flow.make(flow.RELATIVE, flow.OpeningPanel(data), cfg, WARM, WARM + 1)


def scan(e):
    for _ in range(5):
        assert e.step() and not e.pending
    assert e.step()
    return e.pending


class RelativeTests(unittest.TestCase):
    def test_single_stock_and_two_minimum_volumes(self):
        for side, bars, minimum in [(1, up, 115), (-1, down, 125)]:
            e = engine({'AAPL': bars(minimum)})
            order = scan(e)
            self.assertEqual(order['side'], side)
            self.assertFalse(order['relativePriority'])
            self.assertIsNone(order['peerMeanVolume'])
            self.assertEqual(order['riskFactor'], 1)
            self.assertEqual(order['riskBudget'], 450)
            self.assertAlmostEqual(order['target'], order['reference'] * (1 + side * 0.05))
            self.assertTrue(e.step() and not e.position)
            self.assertTrue(e.step() and e.position)
            self.assertAlmostEqual(e.position['target'], e.position['entry'] * (1 + side * 0.05))
            self.assertAlmostEqual(e.position['stop'], e.position['entry'] * (1 - side * 0.015))
            self.assertIsNone(scan(engine({'AAPL': bars(minimum - 1)})))
        self.assertIsNone(scan(engine({'AAPL': down()}, short=False)))

    def test_short_dispersion_is_population_sd_of_closing_prices_only(self):
        quiet = session(200, (99.9, 99.8, 99.7, 99.6, 99.5, 99.4))
        e = engine({'AAPL': quiet})
        self.assertIsNone(scan(e))
        self.assertEqual(e.last['AAPL']['msg'], '空头波动不足')
        exact = session(200, (100, 100, 100, 99, 99, 99))
        self.assertEqual(scan(engine({'AAPL': exact}))['priceDispersion'], 0.005)

    def test_others_include_flat_and_ineligible_stocks_but_exclude_observation_only(self):
        for volume in (124, 125):
            e = engine(
                {'AMD': up(), 'AAPL': session(volume), 'MSFT': session(300)}, symbols=('AMD', 'AAPL')
            )
            p = scan(e)
            if volume == 125:
                self.assertIsNone(p)
            else:
                self.assertEqual(p['peerMeanVolume'], 1.24)
                self.assertEqual(p['peerMaxVolume'], 1.24)
        for volume in (199, 200):
            e = engine({'AMD': up(), 'AAPL': session(volume), 'MSFT': session(40)})
            self.assertEqual(scan(e) is None, volume == 200)
        self.assertIsNone(scan(engine({'AAPL': up(), 'AMD': down(200)}, short=False)))

    def test_relative_rank_before_volume_then_alphabetical(self):
        for spec, name in [
            ({'AMD': up(115), 'AAPL': up(124, 99)}, 'AMD'),
            ({'AMD': up(115), 'AAPL': up(124)}, 'AAPL'),
            ({'AMD': up(115), 'AAPL': up(115)}, 'AAPL'),
            ({'AMD': down(125), 'AAPL': up(120, 98), 'MSFT': session(80)}, 'AMD'),
        ]:
            p = scan(engine(spec))
            self.assertEqual(p['symbol'], name)
        p = scan(engine({'AMD': down(125), 'AAPL': session(80)}))
        self.assertTrue(p['relativePriority'])
        self.assertLess(p['earlyReturn'], p['peerMedianReturn'])

    def test_known_prefix_only_and_no_replacement_after_rejection(self):
        spec = {'AMD': up(115), 'AAPL': up(124, 99)}
        a, b = engine(spec), engine(spec)
        for s in b.tape.symbols:
            bars = b.tape.data[s][b.day]
            for i in range(6, BARS):
                bars[i] = (bars[i][0], 130, 132, 129, 131, 9_000_000)
        self.assertEqual(scan(a), scan(b))
        self.assertEqual(b.pending['symbol'], 'AMD')
        b.run()
        self.assertEqual(len(b.rejections), 1)
        self.assertFalse(b.trades)

    def test_brake_and_band_discount_apply_together(self):
        e = engine({'AAPL': session(150, (99.9, 100.2, 100.5, 101.5, 101.8, 102))})
        e.peak = e.nav / 0.92
        p = scan(e)
        self.assertEqual(p['extensionFactor'], 0.5)
        self.assertEqual(p['riskBudget'], 112.5)


class ReleaseTests(unittest.TestCase):
    @staticmethod
    def record(name):
        return json.loads((ROOT / 'experiments' / (name + '.json')).read_text())

    def test_published_comparisons(self):
        v8 = self.record('release8')
        v7 = self.record('release7')
        self.assertFalse(v8['liveApproved'])
        self.assertEqual(v8['model'], flow.RELATIVE)
        self.assertEqual(v8['name'], flow.NAMES_BY_MODEL[flow.RELATIVE])
        self.assertEqual(v8['data'], v7['data'])
        minutes = self.record('minute_audit8')
        self.assertTrue(all(row['originalMatched'] for row in minutes.values()))
        self.assertLess(minutes['v8']['oneMinute']['mdd'], minutes['v7']['oneMinute']['mdd'])
        comparisons = self.record('sensitivity8')['variants']
        for case, row in v8['full'].items():
            prev = v7['full'][case]
            self.assertEqual(row['config'], prev['config'])
            self.assertLess(row['stats']['mdd'], v7['full']['base']['stats']['mdd'])
            self.assertGreater(row['stats']['cagr'], prev['stats']['cagr'])
            for model, item in [('v8', row), ('v7', prev)]:
                self.assertEqual(item['pathSha256'], comparisons[model][case]['pathSha256'])
        self.assertEqual(
            self.record('jitter8')['results'][5]['equity'], minutes['v8']['oneMinute']['equity']
        )

    @unittest.skipUnless(
        (flow.DIRECTORY / 'AAPL.csv').exists()
        and sha256((flow.DIRECTORY / 'manifest.json').read_bytes()).hexdigest() == flow.SNAPSHOT,
        'requires authorized local snapshot',
    )
    def test_default_matches_report_and_review_examples(self):
        row = backtests.replay_v8(dict(key=flow.KEY, stress=False))
        report = self.record('release8')['full']['base']
        self.assertEqual(row['model'], flow.RELATIVE)
        self.assertEqual(report['pathSha256'], path_hash(row['trades']))
        for k in ('config', 'targets', 'years', 'stats', 'sides'):
            self.assertEqual(row[k], report[k])
        self.assertEqual(len(row['signals']), 529)
        self.assertEqual(len(row['rejections']), 86)
        self.assertEqual(len(row['trades']), 443)
        self.assertAlmostEqual(row['trades'][0]['pnl'], -435.48, places=2)
        t = next(t for t in row['trades'] if t['opened'] == '2026-06-29 10:05')
        self.assertEqual((t['symbol'], t['qty'], t['extensionFactor']), ('TSLA', 112, 0.5))
        self.assertTrue(t['relativePriority'])
        self.assertAlmostEqual(t['pnl'], 2180.77, places=2)
