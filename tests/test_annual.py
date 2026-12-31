"""Continuity, partial years and independent checks of the published metrics."""

import json
from hashlib import sha256
from math import prod, sqrt
from statistics import mean, stdev
from types import SimpleNamespace
from unittest import TestCase

from engine import ROOT, BARS
from backtests import annual_performance
from opening_flow import ADAPTIVE


class Annual(TestCase):
    def test_carry_prior_close_not_prior_peak(self):
        # Recover before each close. An end-of-day-only drawdown would miss the losses.
        days = [
            ('2024-12-31', 100, 105, 140, 90),
            ('2025-01-02', 105, 99, 105, 84),
            ('2025-01-03', 99, 100, 104, 99),
        ]
        e = SimpleNamespace(cfg=SimpleNamespace(capital=100), daily=[], trades=[], curve=[])
        for day, opening, close, high, low in days:
            e.daily.append(dict(day=day, nav=close, ret=close / opening - 1))
            e.curve.extend((day, v, None) for v in [high, low] + [close] * (BARS - 2))
        e.trades.append(dict(exited='2025-01-02 15:50'))
        first, last = annual_performance(e)
        self.assertEqual(first['year'], 2024)
        self.assertIsNone(first['sharpe'])
        self.assertAlmostEqual(first['mdd'], 1 - 90 / 140)
        self.assertAlmostEqual(last['mdd'], 1 - 84 / 105)
        self.assertAlmostEqual(last['total'], 100 / 105 - 1)
        self.assertEqual(last['trades'], 1)
        returns = [99 / 105 - 1, 100 / 99 - 1]
        self.assertAlmostEqual(last['sharpe'], mean(returns) / stdev(returns) * sqrt(252))
        self.assertEqual(last['start'], '2025-01-02')
        self.assertEqual(last['end'], '2025-01-03')
        e.curve[0] = ('2025-01-01', 100, None)
        with self.assertRaises(ValueError):
            annual_performance(e)

    def test_published_results_match_independent_replay_and_locked_choice(self):
        here = ROOT / 'experiments'
        lock = (here / 'locked6.json').read_bytes()
        rules = json.loads(lock)
        results = json.loads((here / 'validated6.json').read_text())
        independent = json.loads((here / 'uncertainty6.json').read_text())
        early = json.loads((here / 'early6.json').read_text())
        self.assertEqual(rules['eligible'], ['volume_realized'])
        self.assertEqual(len(rules['candidates']), 20)
        self.assertEqual(ADAPTIVE, results['model'])
        for record in (results, independent, early):
            self.assertEqual(record['locked'], sha256(lock).hexdigest())
            self.assertFalse(record['liveApproved'])
        for stage in ('development', 'validation', 'confirmation', 'full'):
            for cost in ('base', 'double'):
                result = results[stage][cost]
                rows = result['years']
                self.assertEqual(sum(x['trades'] for x in rows), result['trades'])
                self.assertEqual(sum(x['days'] for x in rows), result['days'])
                self.assertAlmostEqual(sum(x['pnl'] for x in rows), result['pnl'])
                self.assertAlmostEqual(prod(1 + x['total'] for x in rows) - 1, result['total'])
                self.assertAlmostEqual(result['sharpe'], independent['periods'][stage][cost]['v6'])

    def test_delivery_matches_independent_proposal_and_breaker_exercise(self):
        here = ROOT / 'experiments'
        report = json.loads((here / 'recovery6.json').read_text())
        audit = (here / 'target_audit6.json').read_bytes()
        src = json.loads(audit)
        uncertainty = json.loads((here / 'target_uncertainty6.json').read_text())
        self.assertEqual(report['auditSha256'], sha256(audit).hexdigest())
        self.assertEqual(report['auditSha256'], uncertainty['targetAudit'])
        self.assertTrue(report['autoResume'])
        self.assertFalse(report['liveApproved'])
        for stage, cases in src['both'].items():
            for key, control in cases.items():
                row = report[stage][key]
                self.assertTrue(row['matched'])
                self.assertEqual(row['pathSha256'], control['pathSha256'])
                self.assertIsNone(control['haltedAt'])
                self.assertEqual(row['stats']['pauses'], 0)
                self.assertAlmostEqual(row['stats']['pnl'], sum(y['pnl'] for y in row['years']))
                self.assertAlmostEqual(
                    row['stats']['total'], prod(1 + y['total'] for y in row['years']) - 1
                )
        full = report['full']['base']
        self.assertAlmostEqual(full['stats']['cagr'], (1 + full['stats']['total']) ** 0.2 - 1)
        self.assertLess(full['targets']['rolling']['rate'], full['targets']['calendar']['rate'])
        exercise = report['failureTest']
        self.assertGreater(exercise['stats']['pauses'], 0)
        self.assertGreater(exercise['stats']['probes'], 0)
        self.assertGreaterEqual(exercise['trial']['minSkippedSessions'], 5)
        self.assertEqual(exercise['stats']['probes'], sum(exercise['trial']['scaleCounts'].values()))

    def test_archived_v6_matches_target_report(self):
        import backtests
        import opening_flow as flow

        path = flow.DIRECTORY / 'manifest.json'
        if (
            not (flow.DIRECTORY / 'AAPL.csv').exists()
            or not path.exists()
            or sha256(path.read_bytes()).hexdigest() != flow.SNAPSHOT
        ):
            self.skipTest('requires original market snapshot')
        got = backtests.replay_v6({'key': flow.KEY, 'stress': False})
        expected = json.loads((ROOT / 'experiments/recovery6.json').read_text())['full']['base']
        for key in ('config', 'targets', 'years', 'stats'):
            self.assertEqual(got[key], expected[key], key)

    def test_research_gate_and_exports(self):
        import csv
        import tempfile
        from pathlib import Path
        from experiments.export_annual6 import load, export

        review = load('confirm_transfer')
        lock = load('transfer')
        self.assertEqual(len(lock['variants']), 16)
        self.assertEqual(lock['selected'], review['selected'])
        self.assertFalse(review['replace'])
        self.assertFalse(review['gates']['finalYear'])
        self.assertTrue(review['gates']['sharpe'])
        here = ROOT / 'experiments'
        self.assertEqual(sha256((here / 'transfer6.json').read_bytes()).hexdigest(), review['locked'])
        for name, value in lock['prefixInputs'].items():
            self.assertEqual(sha256((here / (name + '.json')).read_bytes()).hexdigest(), value)
        independent = load('fusion_uncertainty')
        for stage in ('development', 'validation', 'confirmation', 'full'):
            for cost in ('base', 'double'):
                self.assertEqual(
                    independent['periods'][stage][cost]['fusion']['pathSha256'],
                    review[stage][cost]['pathSha256'],
                )
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'annual.csv'
            output = export(path)
            with path.open(encoding='utf-8-sig', newline='') as f:
                saved = list(csv.reader(f))
            self.assertEqual(len(output), 72)
            self.assertEqual(len(saved), len(output) + 1)
            self.assertTrue(all(len(row) == 13 for row in saved))
