"""Published selection, causal opening inputs and the five-year release record."""

from hashlib import sha256
import json
import unittest

import backtests
import opening_flow as flow
from engine import ROOT
from experiments.recovery6 import path_hash


def bars(side, move=2, volume=100, candle=1):
    first = (0, 100, 101, 99, 100 + side * candle * 0.5, volume)
    last = 100 + side * move
    return [first] + [(i, 100, max(100, last), min(100, last), last, 150) for i in range(1, 6)]


class ConfirmationTest(unittest.TestCase):
    def test_reference_excludes_today_and_uses_distinct_lookbacks(self):
        days = {}
        for i in range(25):
            rows = bars(1, 6 if i < 6 else 2, 10 + i)
            days[f'2024-01-{i+1:02d}'] = rows + [(6, 100, 108, 98, 103, 200)] * 72
        panel = flow.OpeningPanel({'MSFT': days})
        ref = panel.fusion_for(20, 'MSFT')
        self.assertAlmostEqual(ref.width, 0.02)
        self.assertEqual((ref.first_volume, ref.volume, ref.previous_close), (19.5, 769.5, 103))
        days['2024-01-21'][:] = bars(-1, 20, 9000)
        self.assertEqual(panel.fusion_for(20, 'MSFT'), ref)
        with self.assertRaises(ValueError):
            panel.fusion_for(19, 'MSFT')

    def test_strict_volume_direction_and_price_confirmation_both_sides(self):
        ref = flow.FusionReference(600, 100, 0.0075, 100)
        for side in (-1, 1):
            for volume, candle, move, ok, expected in [
                (101, 1, 2, True, 1),
                (100, 1, 2, False, 0.5),
                (101, -1, 2, False, 0.5),
                (101, 1, 1, False, 0.75),
                (100, 1, 0.5, False, 1),
            ]:
                item = flow.confirmation(bars(side, move, volume, candle), ref)
                self.assertIs(item['openingConfirmed'], ok)
                self.assertAlmostEqual(item['extensionFactor'], expected)
                self.assertAlmostEqual(item['openingBand'], 100 + side * 0.75)

    def test_gap_anchor_and_flat_price_history(self):
        for side in (-1, 1):
            for close, width, scale in [(100 + side * 2, 0.01, 1), (100, 0.02, 1), (100, 0, 0.5)]:
                ref = flow.FusionReference(600, 100, width, close)
                self.assertAlmostEqual(flow.confirmation(bars(side), ref)['extensionFactor'], scale)

    def test_incomplete_inputs_fail_closed(self):
        ref = flow.FusionReference(600, 100, 0.01, 100)
        for data, base in [(bars(1)[:-1], ref), (bars(-1), 600), (bars(1) * 2, ref)]:
            with self.assertRaises(ValueError):
                flow.confirmation(data, base)
        for values in [(600, 100, 0.01, 0), (600, 600, 0.01, 100), (600, 100, float('nan'), 100)]:
            with self.assertRaises(ValueError):
                flow.FusionReference(*values)
        for vols, prices in [
            ([[1] * 6] * 19, [1] * 14),
            ([[1] * 6] * 20, [1] * 13),
            ([[0] * 6] * 20, [1] * 14),
        ]:
            with self.assertRaises(ValueError):
                flow.fusion_reference(vols, prices, [1] * 14, 100)


class ReleaseTest(unittest.TestCase):
    report = json.loads((ROOT / 'experiments/release7.json').read_text())

    def test_paper_release_has_same_results_as_frozen_candidate(self):
        raw = (ROOT / 'experiments/confirm_transfer6.json').read_bytes()
        self.assertEqual(sha256(raw).hexdigest(), self.report['studySha256'])
        self.assertEqual(self.report['model'], flow.FUSION)
        self.assertEqual(self.report['model'], 'openingFlowFusion')
        self.assertFalse(self.report['liveApproved'])
        frozen = json.loads(raw)
        self.assertEqual(frozen['selected'], 'unconfirmed')
        for stage in ('full', 'confirmation', 'development', 'validation'):
            for case in ('base', 'double', 'adverse'):
                stored = self.report[stage][case]
                for key, value in frozen[stage][case].items():
                    self.assertEqual(stored[key], value)

    @unittest.skipUnless(
        (flow.DIRECTORY / 'AAPL.csv').exists()
        and sha256((flow.DIRECTORY / 'manifest.json').read_bytes()).hexdigest() == flow.SNAPSHOT,
        'requires authorized local snapshot',
    )
    def test_default_trades_and_review_example(self):
        row = backtests.replay_v7(dict(key=flow.KEY, stress=False))
        stored = self.report['full']['base']
        self.assertEqual(path_hash(row['trades']), stored['pathSha256'])
        for key in ('config', 'years', 'targets', 'stats', 'sides'):
            self.assertEqual(row[key], stored[key])
        self.assertEqual(sum(t['extensionFactor'] < 1 for t in row['trades']), 108)
        trade = next(t for t in row['trades'] if t['opened'] == '2025-12-15 10:05')
        self.assertEqual((trade['symbol'], trade['qty'], trade['openingConfirmed']), ('TSLA', 67, False))
        for key, value in [('openingBand', 474.87), ('riskBudget', 504.10), ('pnl', 334.95)]:
            self.assertAlmostEqual(trade[key], value, places=2)
