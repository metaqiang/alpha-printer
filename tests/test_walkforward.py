"""Causal schedule, eligibility, position limits, and continuous accounting."""

from datetime import date, datetime, timedelta
from math import prod
import json
from pathlib import Path
import unittest
from unittest.mock import patch

from engine import Settings, Tape, WARM
from experiments.walkforward import Account, CAPITAL, TRAIN, choose, periods, quarter, train
from strategies import make_engine


def candidate(model='volume15', short=False, total=0.01, stress=0.01, rate=0.5):
    values = dict(total=total, mdd=0.01, rate=rate, sharpe=1, halted=False, trades=50)
    return dict(
        model=model,
        short=short,
        tier=2,
        score=1,
        validation=values,
        validationStress=dict(values, total=stress),
    )


def tape():
    days = {}
    for n in range(120):
        day = date(2025, 2, 1) + timedelta(days=n)
        if day.weekday() > 4:
            continue
        op = datetime.combine(day, datetime.min.time()).replace(hour=9, minute=30)
        bars = [(op + timedelta(minutes=i * 5), 100.0, 100.1, 99.9, 100.0, 1000.0) for i in range(78)]
        bars[6] = (bars[6][0], 100.0, 101.1, 99.9, 101.0, 2500.0)
        bars[7] = (bars[7][0], 101.0, 101.1, 100.9, 101.0, 1000.0)
        bars[8] = (bars[8][0], 101.0, 101.1, 98.0, 99.0, 1000.0)
        days[day.isoformat()] = bars
    return Tape({'MU': days})


class WalkTests(unittest.TestCase):
    def test_next_quarter_and_past_only(self):
        days = [(date(2021, 9, 1) + timedelta(days=n)).isoformat() for n in range(1300)]
        splits = list(periods(days))
        self.assertGreater(len(splits), 4)
        for left, start, end in splits:
            self.assertEqual(start - left, 498)
            self.assertGreaterEqual(left, WARM)
            self.assertNotEqual(quarter(days[start - 1]), quarter(days[start]))
            self.assertEqual(quarter(days[start]), quarter(days[end - 1]))
        self.assertTrue(all(a[2] == b[1] for a, b in zip(splits, splits[1:])))
        with patch('experiments.walkforward.batch', return_value=[]) as mock:
            train(None, WARM, WARM + TRAIN)
            self.assertEqual(mock.call_count, 2)
            for call in mock.call_args_list:
                self.assertEqual(call.args[-1]['validation'], (WARM, WARM + TRAIN, 3, 0))
                self.assertEqual(call.args[-1]['validationStress'], (WARM, WARM + TRAIN, 6, 0))

    def test_cash_when_everyone_ineligible(self):
        self.assertIsNone(choose([candidate(total=0), candidate(total=-1, short=True)]))
        choices = [candidate(stress=-0.01, rate=0.9), candidate(short=True, rate=0.2)]
        self.assertIs(choose(choices), choices[1])
        self.assertIs(choose(choices, False), choices[0])

    def test_idle_window_and_halt_survive_switch(self):
        t = tape()
        a = Account()
        a.execute(t, 0, WARM, WARM + 25, None)
        self.assertGreater(a.report()['summary']['month']['count'], 0)
        self.assertEqual(a.report()['summary']['rate'], 0)
        self.assertEqual(a.cash, CAPITAL)
        a.halted = True
        a.peak = CAPITAL / 0.93
        a.mdd = 0.07
        a.execute(t, 0, WARM + 25, len(t.days), candidate())
        self.assertTrue(a.halted)
        self.assertFalse(a.trades)
        self.assertEqual(a.cash, CAPITAL)
        self.assertAlmostEqual(a.mdd, 0.07)

    def test_matches_one_continuous_run_through_halt(self):
        t = tape()
        a = Account()
        for start, end in [
            (WARM, WARM + 9),
            (WARM + 9, WARM + 20),
            (WARM + 20, WARM + 50),
            (WARM + 50, len(t.days)),
        ]:
            a.execute(t, 0, start, end, candidate())
        continuous = make_engine('volume15', t, Settings(delay=1), WARM, len(t.days)).run()
        self.assertEqual(a.daily, continuous.daily)
        self.assertEqual(a.cash, continuous.nav)
        self.assertEqual(a.mdd, continuous.maxdd)
        self.assertEqual(a.peak, continuous.peak)
        self.assertTrue(continuous.halted)
        self.assertTrue(a.quarterly[-1]["priorHalt"])
        self.assertEqual(a.quarterly[-1]["trades"], 0)
        self.assertEqual(a.halted, continuous.halted)
        self.assertEqual(a.trades[0]['opened'][-5:], '10:10')
        self.assertAlmostEqual(a.fees, continuous.fees)
        self.assertAlmostEqual(a.impact, continuous.slippage)
        self.assertAlmostEqual(prod(q['total'] + 1 for q in a.quarterly), a.cash / CAPITAL)
        self.assertAlmostEqual(sum(q['pnl'] for q in a.quarterly), a.report()['summary']['pnl'])

    def test_published_report_reconciles_and_decisions_reproduce(self):
        path = Path(__file__).resolve().parents[1] / 'experiments' / 'walkforward.json'
        report = json.loads(path.read_text())
        self.assertFalse(report['liveApproved'])
        for allow, group in [(True, report), (False, report['longOnly'])]:
            summary = group['summary']
            rows = group['quarterly']
            self.assertEqual(len(rows), len(report['training']))
            self.assertEqual(sum(q['days'] for q in rows), summary['days'])
            self.assertEqual(sum(q['trades'] for q in rows), summary['trades'])
            self.assertAlmostEqual(sum(q['pnl'] for q in rows), summary['pnl'])
            self.assertAlmostEqual(prod(1 + q['total'] for q in rows), summary['nav'] / CAPITAL)
            self.assertAlmostEqual(sum(s['pnl'] for s in summary['sides']), summary['pnl'])
            for p, q in zip(rows, rows[1:]):
                self.assertEqual(p['nav'], q['openNav'])
                self.assertEqual(p['endPeak'], q['startPeak'])
                self.assertEqual(p['halted'], q['priorHalt'])
            for q, t in zip(rows, report['training']):
                self.assertEqual(len(t['candidates']), 26)
                self.assertEqual(t['quarter'], q['quarter'])
                self.assertLess(q['trainEnd'], q['start'])
                selected = choose(t['candidates'], allow_short=allow)
                self.assertEqual(q['model'], selected and selected['model'])
                self.assertEqual(q['short'], bool(selected and selected['short']))
                if not selected:
                    self.assertEqual(q['trades'], 0)
                    self.assertEqual(q['total'], 0)
