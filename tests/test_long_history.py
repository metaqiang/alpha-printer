"""Causal missing-data handling and ten-year snapshot checks."""

from datetime import date, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from engine import BARS, WARM
import long_history as history
import opening_flow as flow


class GridTests(unittest.TestCase):
    def tape(self, gap):
        days = [(date(2018, 1, 1) + timedelta(days=i)).isoformat() for i in range(45)]
        observed = (None, 10, 11, 9, 10, 100)
        data = {s: {day: [observed] * BARS for day in days} for s in flow.DEFAULT}
        data['TSLA'][days[WARM]][gap] = (None,) * 6
        return history.LongPanel(data, days)

    def test_opening_missing_invalidates_today_and_exactly_twenty_later_sessions(self):
        t = self.tape(5)
        self.assertEqual(t.skipped, set(t.days[WARM : 2 * WARM + 1]))
        self.assertEqual(t.refs(WARM), {})
        self.assertEqual(t.refs(2 * WARM), {})
        self.assertEqual(t.refs(2 * WARM + 1), dict.fromkeys(flow.DEFAULT, 600))

    def test_afternoon_gap_does_not_change_opening_decision(self):
        self.assertEqual(self.tape(56).skipped, set())
        t = self.tape(BARS - 1)
        self.assertEqual(t.skipped, {t.days[WARM + 1]})
        self.assertEqual(t.refs(WARM), dict.fromkeys(flow.DEFAULT, 600))

    def test_absent_or_damaged_prefix_never_enables_extension(self):
        with TemporaryDirectory() as folder, patch.object(history, 'PREFIX', Path(folder) / 'bars'):
            self.assertFalse(history.available())
            history.PREFIX.write_bytes(b'incomplete')
            self.assertFalse(history.available())


@unittest.skipUnless(history.available(), 'requires local pinned ten-year snapshot')
class SnapshotTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tape = history.panel()

    def test_join_once_with_unchanged_references(self):
        tape, recent = self.tape, flow.panel()
        self.assertIs(tape, history.panel())
        self.assertEqual(tape.symbols, flow.DEFAULT)
        self.assertEqual(len(tape.days) - WARM, 2491)
        self.assertEqual(tape.days[WARM], '2016-10-03')
        self.assertEqual(tape.days[-1], '2026-09-30')
        self.assertEqual(tape.days[-len(recent.days) :], recent.days)
        self.assertFalse(tape.excluded)
        self.assertIn('2018-12-05', tape.non_full_days)
        self.assertIn('2019-12-24', tape.non_full_days)
        seam = tape.days.index('2021-10-01')
        for s in flow.DEFAULT:
            self.assertIs(tape.data[s]['2021-09-30'], recent.data[s]['2021-09-30'])
            self.assertEqual(tape.fusion_for(seam, s), recent.fusion_for(WARM, s))

    def test_no_future_outage_filtering_or_imputation(self):
        tape = self.tape
        self.assertEqual(len(tape.skipped), 48)
        self.assertIn('2018-05-02', tape.skipped)
        self.assertIn('2020-04-14', tape.skipped)
        self.assertNotIn('2020-04-15', tape.skipped)
        self.assertNotIn('2018-08-07', tape.skipped)
        rows = tape.data['TSLA']['2018-08-07']
        self.assertEqual([i for i, r in enumerate(rows) if r[1] is None], list(range(56, 75)))
        self.assertEqual(rows[56][1:], (None,) * 5)
        self.assertEqual(rows[56][0].strftime('%H:%M'), '14:10')
