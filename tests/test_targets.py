"""Calendar-year and moving annual return goals on a continuous paper account."""

from datetime import date, timedelta
from unittest import TestCase
from unittest.mock import patch

import backtests as bt
from engine import BARS, Tape
from test_engine import bar


ONE_DAY = timedelta(days=1)
CLEAN = dict(excluded=[], unverified=[])


def sessions(start, end):
    day = date.fromisoformat(start)
    while day <= date.fromisoformat(end):
        if day.weekday() < 5 and day.strftime('%m%d') not in bt._NON_FULL[day.year]:
            yield day.isoformat()
        day += ONE_DAY


def account(start, end, changes=None, gaps=CLEAN):
    nav, rows = 100.0, []
    for day in sessions(start, end):
        if day in gaps['excluded'] or day in gaps['unverified']:
            continue
        before = nav
        nav = (changes or {}).get(day, nav)
        rows.append(dict(day=day, nav=nav, openNav=before))
    return bt.annual_targets(rows, start, end, gaps)


class Targets(TestCase):
    def test_inclusive_endpoints_and_geometric_anniversaries(self):
        self.assertAlmostEqual(bt._cagr(1.1**5 - 1, '2021-10-01', '2026-09-30', CLEAN), 0.10)
        self.assertAlmostEqual(bt._cagr(0.21, '2023-03-01', '2025-02-28', CLEAN), 0.10)
        self.assertIsNone(bt._cagr(0.24, '2023-03-01', '2024-02-28', CLEAN))
        self.assertAlmostEqual(bt._cagr(-0.20, '2023-03-01', '2024-02-29', CLEAN), -0.20)
        self.assertAlmostEqual(bt._cagr(0.05, '2024-02-29', '2025-02-27', CLEAN), 0.05)
        self.assertAlmostEqual(bt._cagr(0.21, '2023-01-01', '2024-07-01', CLEAN), 1.21 ** (1 / 1.5) - 1)
        self.assertIsNone(bt._cagr(-1.1, '2021-10-01', '2026-09-30', CLEAN))

    def test_rolling_includes_first_close_and_stops_before_anniversary(self):
        start, end = '2021-10-01', '2022-09-30'
        x = account(start, end, {start: 105, end: 110})
        self.assertEqual(x['calendar']['count'], 0)
        self.assertIsNone(x['calendar']['rate'])
        self.assertEqual(x['rolling']['count'], 1)
        self.assertEqual(x['rolling']['met'], 1)
        self.assertAlmostEqual(x['rolling']['worst'], 0.10)
        self.assertEqual(x['rolling']['worstStart'], start)
        self.assertEqual(x['rolling']['worstEnd'], end)
        y = account('2022-01-03', '2023-01-03', {'2022-01-03': 110, '2023-01-03': 99})
        self.assertEqual(y['rolling']['count'], 2)
        self.assertEqual(y['rolling']['met'], 1)
        self.assertEqual(y['rolling']['worstStart'], '2022-01-04')
        self.assertAlmostEqual(y['rolling']['worst'], -0.1)

    def test_complete_years_only_and_idle_sessions(self):
        start, end = '2021-10-01', '2026-09-30'
        x = account(
            start,
            end,
            {
                '2021-12-31': 130,
                '2022-01-03': 143,
                '2024-01-02': 170,
                '2025-01-02': 160,
                '2026-01-02': 220,
            },
        )
        self.assertEqual(x['calendar'], dict(count=4, excluded=0, met=2, rate=0.5))
        self.assertEqual(x['rolling']['count'], 1462)
        flat = account(start, end)
        self.assertEqual(flat['calendar']['count'], 4)
        self.assertEqual(flat['calendar']['met'], 0)
        self.assertEqual(flat['rolling']['rate'], 0)
        self.assertEqual(flat['rolling']['worst'], 0)
        self.assertEqual(flat['rolling']['worstStart'], start)

    def test_leap_day_uses_february_28_exclusive(self):
        self.assertEqual(bt._anniversary(date(2024, 2, 29)), date(2025, 2, 28))
        one = account('2024-02-29', '2025-02-27')
        self.assertEqual(one['rolling']['count'], 1)
        self.assertEqual(one['rolling']['worstEnd'], '2025-02-27')
        short = account('2023-03-01', '2024-02-28')
        self.assertEqual(short['rolling']['count'], 0)
        self.assertIsNone(short['rolling']['rate'])
        self.assertIsNone(short['rolling']['worst'])
        self.assertEqual(account('2023-03-01', '2024-02-29')['rolling']['count'], 1)

    def test_incomplete_windows_and_missing_data_are_excluded(self):
        start, end = '2022-01-01', '2023-12-31'
        gaps = dict(excluded=['2022-01-03'], unverified=['2023-12-29'])
        self.assertIsNone(bt._cagr(0.20, start, end, gaps))
        x = account(start, end, gaps=gaps)
        self.assertEqual(x['calendar'], dict(count=0, met=0, excluded=2, rate=None))
        self.assertEqual(x['rolling']['excluded'], 6)
        self.assertEqual(x['rolling']['count'], 360)
        self.assertEqual(x['rolling']['worstStart'], '2022-01-04')
        self.assertEqual(x['rolling']['worstEnd'], '2023-01-03')
        bad = account(start, '2022-12-31', gaps=gaps)
        self.assertEqual(bad['rolling']['excluded'], 1)
        self.assertIsNone(bad['rolling']['worst'])

    def test_cached_account_does_not_reuse_calendar_durations(self):
        # Saturday to Saturday covers a full year. Removing the final weekend
        # leaves identical bars and a shorter calendar span.
        tape = Tape(
            {'MU': {d: [bar(d, i) for i in range(BARS)] for d in sessions('2021-11-01', '2023-01-06')}}
        )
        self.addCleanup(bt._details.cache_clear)
        self.addCleanup(bt._stress.cache_clear)

        def report(end):
            return bt.run(dict(key='archive', model='baseline', start='2022-01-01', end=end))

        with patch.object(bt, 'panel', return_value=tape):
            full = report('2022-12-31')
            short = report('2022-12-30')
            again = report('2022-12-31')
        self.assertEqual(full['stats']['cagr'], 0)
        self.assertEqual(full['targets']['calendar']['count'], 1)
        self.assertEqual(full['targets']['rolling']['count'], 1)
        self.assertTrue(all(s['cagr'] == 0 for s in full['scenarios']))
        self.assertEqual(short['stats']['days'], full['stats']['days'])
        self.assertEqual(short['targets']['calendar']['count'], 0)
        self.assertTrue(all(s['cagr'] is None for s in short['scenarios']))
        self.assertIsNone(short['stats']['cagr'])
        self.assertEqual(again['stats'], full['stats'])
        self.assertEqual(again['targets'], full['targets'])
