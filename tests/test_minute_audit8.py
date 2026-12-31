"""Minute audit edge cases, executable without the parquet dependencies."""

import unittest
from unittest.mock import patch
from experiments import minute_audit8 as audit


class MinuteAuditTests(unittest.TestCase):
    def setUp(self):
        self.rows = [[100.0, 100.0, 100.0, 100.0] for _ in range(390)]
        self.order = dict(
            symbol='AAA',
            opened='2025-02-03 10:05',
            exited='2025-02-03 10:05',
            entry=100.0,
            entry_fee=0.0,
            exit=99.0,
            exit_fee=0.02,
            reason='止损',
            side=1,
            qty=1,
            stop=99.0,
            target=105.0,
            pnl=-1.02,
        )
        self.sessions = {('2025-02-03', 'AAA'): self.rows}

    def audit(self):
        with patch.object(audit, 'source_days', return_value=(self.sessions, {})):
            return audit.audit('unused', [self.order], slip=0.0)

    def test_target_first_resolves_five_minute_tie(self):
        self.rows[35] = [100.0, 106.0, 100.0, 102.0]
        self.rows[36] = [102.0, 102.0, 98.0, 99.0]
        r = self.audit()
        self.assertTrue(r['originalMatched'])
        self.assertEqual(r['ties5m'], 1)
        self.assertEqual(r['ties1m'], 0)
        self.assertEqual(r['differentFirstBarrier'], 1)
        self.assertAlmostEqual(r['equityDifference'], 6.0)

    def test_one_minute_tie_goes_against_position(self):
        self.rows[35] = [100.0, 106.0, 98.0, 102.0]
        r = self.audit()
        self.assertTrue(r['originalMatched'])
        self.assertEqual(r['ties1m'], 1)
        self.assertEqual(r['differentFirstBarrier'], 0)
        self.assertEqual(r['equityDifference'], 0.0)

    def test_unseen_gap_increases_loss(self):
        self.rows[36] = [98.0, 99.0, 98.0, 99.0]
        r = self.audit()
        self.assertTrue(r['originalMatched'])
        self.assertEqual(r['additionalStopGaps'], 1)
        self.assertEqual(r['differentFirstBarrier'], 0)
        self.assertAlmostEqual(r['equityDifference'], -1.0)

    def test_invalid_original_fill(self):
        self.rows[35] = [100.0, 101.0, 98.0, 99.0]
        self.order['entry'] = 100.5
        r = self.audit()
        self.assertFalse(r['originalMatched'])
        self.assertEqual(r['originalMismatches']['entry'], 1)

    def test_incomplete_day(self):
        self.rows[35] = None
        r = self.audit()
        self.assertFalse(r['complete'])
        self.assertEqual(r['missingFromEntryToCutoff'], 1)
        self.assertNotIn('oneMinute', r)

    def test_short_gap_and_tie(self):
        self.assertEqual(audit.hit(-1, 102.0, 95.0, (105.0, 106.0, 94.0, 96.0)), (105.0, '跳空止损', False))
        self.assertEqual(audit.hit(-1, 102.0, 95.0, (100.0, 106.0, 94.0, 96.0)), (102.0, '止损', True))


if __name__ == '__main__':
    unittest.main()
