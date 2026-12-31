"""Offline unit tests for livefeed.py (CNBC real-time quote & 5-minute bar parser)."""

from datetime import date, datetime, timedelta
from unittest import TestCase
from unittest.mock import patch

import livefeed
from marketdata import BAR, ET


def _bar_dict(dt, o=100.0, h=101.0, low=99.0, c=100.5, v=200_000):
    return dict(
        tradeTime=dt.strftime('%Y%m%d%H%M%S'),
        tradeTimeinMills=int(dt.timestamp() * 1000),
        open=f'{o:.4f}',
        high=f'{h:.4f}',
        low=f'{low:.4f}',
        close=f'{c:.4f}',
        volume=v,
    )


def _session_bars(day: date, *, count: int = 78, base: float = 100.0, vol: int = 100_000):
    start = datetime(day.year, day.month, day.day, 9, 30, tzinfo=ET)
    return [_bar_dict(start + i * BAR, base, base + 1.0, base - 0.5, base + 0.2, vol) for i in range(count)]


class LiveFeedTests(TestCase):
    def setUp(self):
        livefeed.clear_caches()

    def tearDown(self):
        livefeed.clear_caches()

    def test_trading_day_calendar_handles_holidays_and_early_closes(self):
        self.assertTrue(livefeed.is_full_trading_day(date(2026, 12, 30)))
        self.assertFalse(livefeed.is_full_trading_day(date(2026, 12, 24)))  # Early close
        self.assertFalse(livefeed.is_full_trading_day(date(2026, 12, 25)))  # Holiday
        self.assertFalse(livefeed.is_full_trading_day(date(2026, 12, 26)))  # Weekend
        self.assertFalse(livefeed.is_full_trading_day(date(2026, 11, 27)))  # Black Friday early close
        prior = livefeed.recent_full_days(date(2026, 12, 30), 20)
        self.assertEqual(len(prior), 20)
        self.assertEqual(prior[-1], date(2026, 12, 29))
        self.assertNotIn(date(2026, 12, 24), prior)
        self.assertNotIn(date(2026, 12, 25), prior)
        self.assertEqual(livefeed.next_full_trading_day(date(2026, 12, 31)), date(2027, 1, 4))

    def test_parse_quotes_validates_fields_and_fails_closed_on_missing(self):
        payload = {
            'FormattedQuoteResult': {
                'FormattedQuote': [
                    {
                        'symbol': 'AAPL',
                        'last': '340.18',
                        'open': '342.28',
                        'high': '343.18',
                        'low': '339.79',
                        'previous_day_closing': '343.40',
                        'change': '-3.22',
                        'change_pct': '-0.94%',
                        'volume': '4,698,992',
                        'curmktstatus': 'REG_MKT',
                        'last_time': '2026-12-30T11:05:48.782-0500',
                        'exchange': 'NASDAQ',
                    },
                    {
                        'symbol': 'NVDA',
                        'last': '137.50',
                        'previous_day_closing': '140.11',
                        'volume': '47,015,747',
                        'curmktstatus': 'REG_MKT',
                        'last_time': '2026-12-30T11:05:48.790-0500',
                    },
                ]
            }
        }
        parsed = livefeed.parse_quotes(payload, ['AAPL', 'NVDA'])
        self.assertAlmostEqual(parsed['AAPL']['price'], 340.18)
        self.assertAlmostEqual(parsed['AAPL']['changePct'], -0.0094)
        self.assertEqual(parsed['AAPL']['volume'], 4698992.0)
        self.assertEqual(parsed['AAPL']['quoteTime'], '2026-12-30 11:05:48')
        self.assertAlmostEqual(parsed['NVDA']['changePct'], 137.50 / 140.11 - 1.0)
        with self.assertRaises(livefeed.LiveFeedError):
            livefeed.parse_quotes(payload, ['AAPL', 'TSLA'])

    def test_parse_bars_filters_extended_hours_and_separates_forming_bar(self):
        day = date(2026, 12, 30)
        now = datetime(2026, 12, 30, 10, 2, 15, tzinfo=ET)
        pre = datetime(2026, 12, 30, 9, 25, tzinfo=ET)
        start = datetime(2026, 12, 30, 9, 30, tzinfo=ET)
        raw = [
            _bar_dict(pre),
            *[_bar_dict(start + i * BAR, 100 + i * 0.1) for i in range(6)],
            _bar_dict(start + 6 * BAR, 100.8),  # 10:00-10:05 still forming at 10:02:15
            _bar_dict(start + 7 * BAR, 101.0),  # future bar ignored
            _bar_dict(start + 2 * BAR, 100.0, 99.0, 101.0, 100.0),  # invalid OHLC ignored
        ]
        sessions, forming = livefeed.parse_bars({'barData': {'priceBars': raw}}, now=now)
        self.assertEqual(len(sessions['2026-12-30']), 6)
        self.assertEqual(sessions['2026-12-30'][0][0].strftime('%H:%M'), '09:30')
        self.assertEqual(sessions['2026-12-30'][-1][0].strftime('%H:%M'), '09:55')
        self.assertIn('2026-12-30', forming)
        self.assertEqual(forming['2026-12-30'][0].strftime('%H:%M'), '10:00')

    def test_fetch_market_bundle_caches_history_and_loads_recent_panel(self):
        now = datetime(2026, 12, 30, 10, 3, 0, tzinfo=ET)
        prior25 = livefeed.recent_full_days(now.date(), 25)
        full_payload = {
            'barData': {
                'priceBars': [
                    b
                    for d in prior25
                    for b in _session_bars(d)
                ]
                + _session_bars(now.date(), count=6)
            }
        }
        quote_payload = {
            'FormattedQuoteResult': {
                'FormattedQuote': [
                    {
                        'symbol': s,
                        'last': '100.50',
                        'previous_day_closing': '100.00',
                        'volume': '500000',
                        'curmktstatus': 'REG_MKT',
                        'last_time': '2026-12-30T10:03:00-0500',
                    }
                    for s in ('AAPL', 'NVDA')
                ]
            }
        }
        calls = []

        def fake_http(url, timeout=15):
            calls.append(url)
            if 'quote.cnbc.com' in url:
                return quote_payload
            return full_payload

        with patch.object(livefeed, '_http_json', side_effect=fake_http):
            b1 = livefeed.fetch_market_bundle(('AAPL', 'NVDA'), now=now)
            self.assertEqual(len(b1['commonPriorDays']), 25)
            self.assertEqual(len(b1['todayBars']['AAPL']), 6)
            # Second refresh should fetch only today's window for bars, reusing cached 25-day history.
            calls.clear()
            b2 = livefeed.fetch_market_bundle(('AAPL', 'NVDA'), now=now + timedelta(seconds=30))
            self.assertEqual(len(b2['commonPriorDays']), 25)
            bar_calls = [u for u in calls if 'ts-api.cnbc.com' in u]
            self.assertTrue(all('20261229000000' in u for u in bar_calls))

            # Recent panel uses complete full sessions and passes OpeningPanel validation.
            panel = livefeed.load_recent_panel(('AAPL', 'NVDA'), now=now)
            self.assertEqual(len(panel.days), 25)
            self.assertEqual(panel.days[-1], '2026-12-29')
            self.assertTrue(panel.fingerprint)
