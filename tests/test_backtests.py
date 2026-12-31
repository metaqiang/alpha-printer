"""Synthetic fixtures check historical ranges without network or broker access."""

import json
from datetime import date, timedelta
from unittest import TestCase
from unittest.mock import patch

import backtests
from engine import Tape, WARM
from test_engine import DAYS, panel, trigger, bar


class RangeTests(TestCase):
    def setUp(self):
        self.days = DAYS[WARM:]
        self.data = panel('MU', 'NVDA', count=len(DAYS))
        self.tape = Tape(self.data)
        self.lookup = self.enterContext(patch.object(backtests, 'panel', return_value=self.tape))
        self.addCleanup(backtests._details.cache_clear)
        self.addCleanup(backtests._stress.cache_clear)
        self.request = dict(
            key='archive', model='baseline', start=self.days[0], end=self.days[-1], stress=False
        )

    def case(self, **opts):
        return backtests.run({**self.request, **opts})

    def signal(self, day, side=1, symbol='MU'):
        for s in self.data:
            trigger(self.data, day=day, symbol=s, side=side, volume=2500 if s == symbol else 1000)

    def test_calendar_options_bars_and_inclusive_single_session(self):
        opt = backtests.options('archive')
        self.assertEqual(opt['days'], self.days)
        self.assertEqual(opt['start'], opt['split'])
        self.assertEqual(opt['split'], self.days[4])
        self.assertEqual(opt['confirm'], self.days[8])
        self.assertIn('volume15', opt['models'])
        bars = backtests.bars('archive', 'NVDA', self.days[1])
        self.assertEqual(len(bars), 78)
        self.assertEqual(bars[0][0], self.days[1] + ' 09:30')
        self.assertEqual(bars[-1][0], self.days[1] + ' 15:55')
        self.signal(self.days[0])
        self.signal(self.days[2])
        one = self.case(start=self.days[1], end=self.days[1])
        self.assertEqual(one['points'][0], [self.days[1] + ' 09:30', 50000.0, 0.0])
        self.assertEqual(one['points'][-1][0], self.days[1] + ' 16:00')
        self.assertEqual(len(one['points']), 79)
        self.assertEqual(one['days'][0]['ret'], 0.0)
        self.assertEqual(one['signals'], [])
        self.assertIsNone(one['weekly']['rate'])
        self.assertEqual(one['weekly']['count'], 0)
        self.assertEqual(one['days'][0]['openNav'], one['config']['capital'])
        self.assertEqual([r['symbol'] for r in one['days'][0]['symbols']], ['MU', 'NVDA'])
        self.assertIsNone(one['symbols'][1]['win'])
        self.assertEqual(one['days'][0]['symbols'][0]['peakQty'], 0)
        json.dumps(one, allow_nan=False)

    def extend_calendar(self):
        # Ten more weekday sessions, including the second weekend.
        for i in range(1, 15):
            d = date.fromisoformat(DAYS[-1]) + timedelta(days=i)
            if d.weekday() < 5:
                for ticker in self.data.values():
                    ticker[d.isoformat()] = [bar(d.isoformat(), j) for j in range(78)]
        self.lookup.return_value = Tape(self.data)
        self.request['end'] = self.lookup.return_value.days[-1]

    def test_exact_fourteen_calendar_days_starting_or_ending_on_weekend(self):
        self.extend_calendar()
        # 2026-05-09 (Sat) through 2026-05-22 (Fri)
        self.signal('2026-05-19')
        setup = dict(start='2026-05-09', end='2026-05-22', stress=True)
        r = self.case(**setup)
        self.assertEqual(r['start'], '2026-05-11')
        self.assertEqual(r['requestedStart'], '2026-05-09')
        self.assertEqual(r['stats']['days'], 10)
        self.assertEqual(r['coverage']['weekends'], 4)
        self.assertEqual(r['weekly']['count'], 1)
        self.assertEqual(r['weekly']['nonoverlap']['count'], 1)
        self.assertEqual(r['windows'][0]['start'], '2026-05-09')
        self.assertEqual(r['windows'][0]['end'], '2026-05-22')
        self.assertEqual(r['windows'][0]['days'], 10)
        self.assertEqual(r['windows'][0]['trades'], 1)
        self.assertAlmostEqual(r['windows'][0]['pnl'], r['stats']['pnl'])
        self.assertAlmostEqual(r['windows'][0]['ret'], r['stats']['total'])
        self.assertEqual(len(r['scenarios']), 4)
        self.assertTrue(all(s['weekly']['count'] == 1 for s in r['scenarios']))
        shorter = self.case(start='2026-05-11', end='2026-05-22', stress=True)
        self.assertEqual(shorter['stats'], r['stats'])
        self.assertTrue(all(s['weekly']['count'] == 0 for s in shorter['scenarios']))
        flat = self.case(start='2026-05-04', end='2026-05-17')
        self.assertEqual(flat['end'], '2026-05-15')
        self.assertEqual(flat['weekly']['flat'], 1)
        self.assertEqual(flat['weekly']['rate'], 0.0)
        self.assertEqual(flat['coverage']['cleanWindows'], 1)
        self.assertEqual(flat['coverage']['cleanRate'], 0.0)

    def test_inventory_same_bar_long_then_short_and_no_trade_days(self):
        self.extend_calendar()
        self.signal(self.days[0])
        self.data['MU'][self.days[0]][7] = bar(self.days[0], 7, 101, 99)
        self.signal(self.days[2], -1, 'NVDA')
        r = self.case(config=dict(short=True, slip=5, commission=0.49))
        first, empty, later = r['days'][:3]
        self.assertEqual(r['stats']['trades'], 2)
        self.assertEqual(r['events'][0]['at'], r['events'][1]['at'])
        mu = first['symbols'][0]
        self.assertEqual(mu['first'], mu['last'])
        self.assertEqual(mu['peakQty'], r['trades'][0]['qty'])
        self.assertEqual(mu['long'], mu['peakQty'])
        self.assertGreater(mu['peakQty'], 0)
        self.assertEqual(mu['bought'], mu['sold'])
        self.assertEqual(mu['closeQty'], 0)
        self.assertEqual(empty['peakQty'], 0)
        self.assertEqual(empty['pnl'], 0)
        self.assertGreater(later['symbols'][1]['short'], 0)
        self.assertEqual(later['symbols'][1]['closeQty'], 0)
        self.assertEqual([e['action'] for e in r['events']], ['买入', '卖出', '卖空', '回补'])
        for name in ('fees', 'pnl', 'trades', 'impact'):
            self.assertAlmostEqual(sum(d[name] for d in r['days']), r['stats'][name])
            if name != 'impact':
                self.assertAlmostEqual(sum(d[name] for d in r['symbols']), r['stats'][name])
        self.assertAlmostEqual(sum(s['contribution'] for s in r['symbols']), r['stats']['total'])
        self.assertEqual(len(r['windows']), 13)
        self.assertEqual([s['trades'] for s in r['sides']], [1, 1])
        self.assertEqual(r['month']['count'], 0)
        self.assertEqual(r['windows'][0]['trades'], 2)
        self.assertEqual(r['windows'][-1]['trades'], 0)
        self.assertEqual(r['windows'][-1]['ret'], 0.0)

    def test_rejected_signal_is_not_an_execution(self):
        self.signal(self.days[0])
        self.data['MU'][self.days[0]][7] = bar(self.days[0], 7, 104)
        r = self.case(config={'symbols': ['MU']})
        self.assertEqual(r['signals'][0]['at'], self.days[0] + ' 10:05')
        self.assertEqual(len(r['rejections']), 1)
        self.assertEqual(len(r['events']), 0)
        self.assertEqual(r['days'][0]['peakQty'], 0)
        self.assertEqual(len(r['symbols']), 1)

    def test_partial_and_unknown_missing_days_affect_windows(self):
        self.extend_calendar()
        del self.data['MU'][self.days[2]]
        for ticker in self.data.values():
            del ticker[self.days[3]]
        self.lookup.return_value = Tape(self.data)
        r = self.case()
        c = r['coverage']
        self.assertEqual(c['excluded'], [self.days[2]])
        self.assertEqual(c['unverified'], [self.days[3]])
        self.assertGreater(c['affectedWindows'], 0)
        self.assertGreater(c['cleanWindows'], 0)
        self.assertEqual(r['windows'][0]['gaps'], 2)
        self.assertEqual(c['cleanWindows'] + c['affectedWindows'], r['weekly']['count'])
        self.assertEqual(len(r['days']), 18)
        self.assertEqual(r['weekly']['count'], 13)
        observed = backtests._coverage(self.tape, '2022-06-18', '2022-06-20')
        self.assertEqual(observed['nonFullDays'], ['2022-06-20'])
        self.assertEqual(observed['unverified'], [])

    def test_validation_and_unsupported_symbols(self):
        for bad in (
            dict(model='bad'),
            dict(model=[]),
            dict(key='../../foo'),
            dict(start='20260504'),
            dict(start='2026-02-29'),
            dict(start=None),
            dict(stress=1),
            dict(config={'short': 1}),
            dict(start=self.days[3], end=self.days[1]),
            dict(start='2026-05-09', end='2026-05-10'),
            dict(start=DAYS[WARM - 1]),
            dict(end='2040-08-21'),
            dict(config={'risk': 0.9}),
            dict(config={'symbols': ['GOOG']}),
            dict(config={'symbols': ['SOLX']}),
            dict(config={'symbols': ['NVDA', 'NVDA']}),
            dict(config={'symbols': 'MU'}),
            dict(config={'symbols': [[]]}),
            dict(config={'slip': float('nan')}),
            dict(config={'capital': 10**600}),
            dict(order='submit'),
        ):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.case(**bad)
        for symbol, day in [('ABC', self.days[1]), ('MU', DAYS[0]), ('MU', '2026-05-09')]:
            with self.assertRaises(ValueError):
                backtests.bars('archive', symbol, day)

    def test_cache_isolation_and_custom_model(self):
        self.signal(self.days[0])
        # One elevated bar must exceed 2.5x the prior mean.
        trigger(self.data, self.days[0], 'MU', volume=2700)
        with patch.object(
            backtests.strategies, 'make_engine', wraps=backtests.strategies.make_engine
        ) as make:
            r = self.case(model='volume15')
            self.assertTrue(r['trades'])
            r['days'][0]['symbols'].clear()
            r['trades'][0]['pnl'] = 1000000
            r['points'].clear()
            again = self.case(model='volume15')
            self.assertTrue(again['points'])
            self.assertEqual(len(again['days'][0]['symbols']), 2)
            self.assertLess(again['trades'][0]['pnl'], 1000000)
            self.assertEqual(make.call_count, 1)
            delayed = self.case(model='volume15', config={'delay': 2})
            self.assertNotEqual(again['trades'][0]['opened'], delayed['trades'][0]['opened'])
            self.assertEqual(make.call_count, 2)

    def test_zero_cost_and_max_delay_do_not_fake_additional_scenarios(self):
        r = self.case(config=dict(slip=0, commission=0, delay=2), stress=True)
        self.assertEqual(len(r['scenarios']), 1)
