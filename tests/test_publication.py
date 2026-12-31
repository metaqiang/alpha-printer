"""Reconcile the shipped research tables without contacting market-data vendors."""

import json
import unittest
from datetime import date
from hashlib import sha256
from math import prod

from engine import ROOT
from experiments import fortnight
from experiments.legacy_report import benchmark
from strategies import MODELS


class PublicationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.data = benchmark()
        if not cls.data:
            raise AssertionError('The bundled fixed report is missing or unconfirmed')

    def test_input_and_selection(self):
        doc = self.data
        self.assertEqual(doc['code'], fortnight.digest())
        # The archived report predates the adaptive engine. Verify its actual source.
        files = [
            ROOT / f
            for f in (
                'experiments/archive/engine.py',
                'research.py',
                'marketdata.py',
                'data/recent/manifest.json',
            )
        ]
        self.assertEqual(doc['fingerprint'], sha256(b''.join(f.read_bytes() for f in files)).hexdigest())
        self.assertEqual(doc['key'], 'recent')
        self.assertEqual(doc['window'], 14)
        self.assertEqual(doc['delay'], 1)
        coverage = json.loads((ROOT / 'data/recent/coverage.json').read_text())
        self.assertEqual(coverage['research_sessions'], 1244)
        self.assertEqual(coverage['missing_research'], [])
        for group in (doc, doc['longOnly']):
            self.assertFalse(group['liveApproved'])
            self.assertEqual([r['model'] for r in group['models']], list(MODELS))
            self.assertEqual(group['selected'], fortnight.select(group['models'])['model'])

    def test_reconciled_confirmation(self):
        for group in (self.data, self.data['longOnly']):
            for r in group['models']:
                v, c = r['validation'], r['confirmation']
                self.assertLess(v['end'], c['start'])
                days = (date.fromisoformat(c['end']) - date.fromisoformat(c['start'])).days + 1
                for n, m in [(14, c), (30, c['month'])]:
                    self.assertEqual(m['count'], days - n + 1)
                    self.assertAlmostEqual(m['rate'], m['positive'] / m['count'])
                long, short = c['sides']
                self.assertEqual(short['count'], c['shorts'])
                self.assertEqual(long['count'] + short['count'], c['trades'])
                self.assertAlmostEqual(long['pnl'] + short['pnl'], c['pnl'], places=5)
                if not group['short']:
                    self.assertEqual(short['count'], 0)

    def test_annual_totals(self):
        for group in (self.data, self.data['longOnly']):
            for r in group['models']:
                full = r['full']
                years = full['years']
                self.assertEqual(sum(x['days'] for x in years), 1244)
                self.assertEqual(sum(x['trades'] for x in years), full['trades'])
                self.assertAlmostEqual(prod(1 + x['total'] for x in years) - 1, full['total'])
                self.assertAlmostEqual(sum(x['pnl'] for x in years), full['pnl'])

    def test_walk_forward_metadata(self):
        run = self.data['walk']
        self.assertNotIn('training', run)
        self.assertFalse(run['liveApproved'])
        self.assertEqual(run['trainDays'], 498)
        code = sha256(
            fortnight.digest().encode() + (ROOT / 'experiments/walkforward.py').read_bytes()
        ).hexdigest()
        self.assertEqual(run['code'], code)
        for group in (run, run['longOnly']):
            self.assertEqual(len(group['quarterly']), 12)
            self.assertAlmostEqual(
                prod(1 + q['total'] for q in group['quarterly']) - 1, group['summary']['total']
            )
