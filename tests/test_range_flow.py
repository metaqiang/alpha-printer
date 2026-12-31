"""Checks for the released signal, network buffer and drawdown tiers."""

import json
import unittest
from dataclasses import replace
from math import prod

import backtests
from engine import ROOT, WARM
import long_history
import opening_flow as flow
from test_relative_flow import engine, scan, session, up, down


def candidate(row, spread=1, dd=0):
    seed = engine({'AAPL': row})
    tape = seed.tape
    bars = tape.data['AAPL'][seed.day]
    stamp, op, _, low, close, v = bars[0]
    bars[0] = (stamp, op, low + spread, low, close, v)
    e = flow.make(flow.preset()['model'], tape, seed.cfg, WARM, WARM + 1)
    e.peak = e.nav / (1 - dd)
    return e


class RangeTests(unittest.TestCase):
    def test_range_pullback_and_short_direction(self):
        self.assertEqual(flow.MODEL, 'openingRangeFlow')
        self.assertIsNone(scan(candidate(up(), .899)))
        self.assertAlmostEqual(scan(candidate(up(), .9))['firstRange'], .009)
        self.assertEqual(scan(candidate(down()))['side'], -1)
        self.assertIsNone(scan(candidate(session(150, (100.2, 100.5, 101, 102, 103, 102)))))
        self.assertIsNone(scan(candidate(session(150, (99.8, 99, 98, 97, 96, 97)))))
        self.assertIsNotNone(scan(candidate(session(150, (100.2, 100.5, 101, 102, 103, 103*.995)))))

    def test_brakes_and_price_limit(self):
        for dd, scale in [(0, 1), (.04, .5), (.0599, .5), (.06, .25), (.10, .25)]:
            e = candidate(up(), dd=dd)
            p = scan(e)
            self.assertAlmostEqual(p['riskBudget'], 450 * scale)
            self.assertEqual(p['drawdownScale'], scale)
            self.assertEqual(p['due'], 7)
            self.assertTrue(e.step())
            self.assertFalse(e.events)
            bar = e.tape.data['AAPL'][e.day][7]
            e.tape.data['AAPL'][e.day][7] = (bar[0], 104, 105, 103, 104, 200)
            e.run()
            self.assertEqual(len(e.rejections), 1)
            self.assertFalse(e.trades)
        self.assertIsNone(scan(candidate(up(), dd=.11)))

    def test_buffer_and_missing_price(self):
        e = candidate(up())
        with self.assertRaisesRegex(ValueError, '至少 5 分钟'):
            flow.make(flow.MODEL, e.tape, replace(e.cfg, delay=0), WARM)
        self.assertIsNotNone(scan(e))
        bars = e.tape.data['AAPL'][e.day]
        bars[8] = (bars[8][0],) + (None,) * 5
        with self.assertRaisesRegex(ValueError, '行情缺失'):
            e.run()

    def test_full_publication(self):
        r = json.loads((ROOT / 'experiments/release9.json').read_text())
        d = json.loads((ROOT / 'experiments/latency9.json').read_text())
        self.assertEqual((r['config']['delay'], d['plannedEntryET']), (1, '10:05'))
        self.assertEqual((r['stats']['days'], d['days']), (2491, 2491))
        self.assertEqual(d['orders'], r['signals'])
        self.assertEqual(r['signals'], r['stats']['trades'] + r['rejected'])
        self.assertAlmostEqual(prod(1 + y['total'] for y in r['years']), r['ending'] / r['config']['capital'])
        self.assertLess(r['stats']['mdd'], .0689)
        self.assertEqual(d['steps'], r['steps'])
        for x in d['results']:
            self.assertTrue(x['complete'])
            self.assertEqual(sum(x[k] for k in ('filled','limitRejected','interrupted','noQuote','tooSmall')), d['orders'])

    @unittest.skipUnless(long_history.available(), 'requires local pinned ten-year snapshot')
    def test_network_study_requires_exact_plans_and_costs(self):
        row = backtests.run(dict(key=flow.KEY, stress=False))
        study = backtests._network(row)
        self.assertEqual(study['mixed']['complete'], 100)
        self.assertEqual(study['results'][0]['filled'], row['stats']['trades'])
        row['config']['slip'] += 1
        self.assertIsNone(backtests._network(row))
        row['config']['slip'] -= 1
        row['signals'][0]['limit'] += .01
        self.assertIsNone(backtests._network(row))
