from datetime import datetime, timedelta, timezone
from threading import Event
import unittest
from unittest.mock import patch

import opening_reference as ref
from marketdata import ET
import schwab


# Cross-year holiday closures, two early closes and the Jan 9 special closure.
DAYS = """2024-12-10 2024-12-11 2024-12-12 2024-12-13 2024-12-16
2024-12-17 2024-12-18 2024-12-19 2024-12-20 2024-12-23
2024-12-26 2024-12-27 2024-12-30 2024-12-31 2025-01-02
2025-01-03 2025-01-06 2025-01-07 2025-01-08 2025-01-10""".split()


def candles(days):
    rows = []
    for idx, day in enumerate(days):
        start = datetime.fromisoformat(day + 'T09:30').replace(tzinfo=ET)
        for slot in range(7):  # Include a seventh bar to detect shifting or filling.
            stamp = start + timedelta(minutes=5 * slot)
            rows.append(
                dict(
                    datetime=int(stamp.timestamp() * 1000),
                    open=10,
                    high=12,
                    low=9,
                    close=11,
                    volume=100 + 10 * idx + slot,
                )
            )
    return rows


def fusion_candles(days):
    rows = candles(days)
    for i in range(len(days)):
        opening = 100 + i
        rows[i * 7].update(open=opening, high=150)
        rows[i * 7 + 5].update(close=opening + (2 if i % 2 else -3), high=150)
    # Neither a neighbouring price nor a previous day's close can replace 15:55.
    for day, stamp, close in (
        (days[-2], '15:55', 60),
        (days[-1], '15:50', 70),
        (days[-1], '15:55', 120.5),
        (days[-1], '16:00', 80),
    ):
        dt = datetime.fromisoformat(day + 'T' + stamp).replace(tzinfo=ET)
        rows.append(
            dict(datetime=int(dt.timestamp() * 1000), open=95, high=150, low=55, close=close, volume=1000)
        )
    return rows


class OpeningReferenceTests(unittest.TestCase):
    def setUp(self):
        self.rows = candles(DAYS + ['2024-12-24', '2025-01-09', '2025-01-13', '2024-12-09'])
        self.enter_mock('_credentials', return_value=('mock', 'no-account'))
        self.enter_mock('HTTPSConnection', side_effect=AssertionError('network disabled'))
        self.get = self.enter_mock('_get', side_effect=self.feed)

    def enter_mock(self, name, **kwargs):
        mock = patch.object(schwab, name, **kwargs)
        self.addCleanup(mock.stop)
        return mock.start()

    def feed(self, token, path, params):
        return dict(symbol='AAPL', candles=list(reversed(self.rows)))

    def test_order_dates_and_market_only_requests(self):
        actual = ref.history('AAPL', '2025-01-13')
        self.assertEqual(actual, [[100 + 10 * i + j for j in range(6)] for i in range(20)])
        self.assertTrue(all(type(v) is float for day in actual for v in day))
        self.assertEqual(self.get.call_count, 2)
        for i, call in enumerate(self.get.call_args_list):
            token, path, params = call.args
            self.assertEqual((token, path), ('mock', '/marketdata/v1/pricehistory'))
            self.assertEqual(params['symbol'], 'AAPL')
            self.assertEqual((params['frequencyType'], params['frequency']), ('minute', 5))
            self.assertEqual(params['needExtendedHoursData'], 'false')
            self.assertEqual(
                datetime.fromtimestamp(params['startDate'] / 1000, ET).strftime('%F %R'),
                DAYS[10 * i] + ' 09:30',
            )
            self.assertEqual(
                datetime.fromtimestamp(params['endDate'] / 1000, ET).strftime('%F %R'),
                DAYS[10 * i + 9] + ' 10:00',
            )

    def test_fusion_passes_exact_twenty_and_fourteen_day_inputs_in_two_reads(self):
        self.rows = fusion_candles(DAYS) + candles(['2024-12-09', '2025-01-09', '2025-01-13'])
        volumes = [[float(100 + 10 * i + j) for j in range(6)] for i in range(20)]
        opens = [float(100 + i) for i in range(6, 20)]
        closes = [float(100 + i + (2 if i % 2 else -3)) for i in range(6, 20)]
        with patch.object(ref.flow, 'fusion_reference', wraps=ref.flow.fusion_reference) as build:
            result = ref.fusion('AAPL', '2025-01-13')
            build.assert_called_once_with(volumes, opens, closes, 120.5)
        self.assertIsInstance(result, ref.flow.FusionReference)
        self.assertEqual(result.volume, sum(map(sum, volumes)) / 20)
        self.assertEqual(result.first_volume, sum(v[0] for v in volumes) / 20)
        self.assertAlmostEqual(result.width, sum(abs(c / o - 1) for o, c in zip(opens, closes)) / 14)
        self.assertEqual(result.previous_close, 120.5)
        self.assertEqual(self.get.call_count, 2)
        for i, call in enumerate(self.get.call_args_list):
            token, path, params = call.args
            self.assertEqual((token, path), ('mock', '/marketdata/v1/pricehistory'))
            self.assertEqual((params['symbol'], params['needExtendedHoursData']), ('AAPL', 'false'))
            self.assertEqual(params['needPreviousClose'], 'false')
            first = datetime.fromtimestamp(params['startDate'] / 1000, ET)
            end = datetime.fromtimestamp(params['endDate'] / 1000, ET)
            self.assertEqual(first.strftime('%F %R'), DAYS[i * 10] + ' 09:30')
            self.assertEqual(end.strftime('%F %R'), DAYS[i * 10 + 9] + (' 16:00' if i else ' 10:00'))

    def test_fusion_no_fallback_for_missing_or_misaligned_bars(self):
        for idx, stamp in (
            (0, DAYS[0] + ' 09:30'),
            (6 * 7, DAYS[6] + ' 09:30'),
            (19 * 7 + 5, DAYS[-1] + ' 09:55'),
            (-2, DAYS[-1] + ' 15:55'),
        ):
            with self.subTest(stamp=stamp):
                self.rows = fusion_candles(DAYS)
                self.rows.pop(idx)
                with self.assertRaisesRegex(schwab.SchwabError, stamp):
                    ref.fusion('AAPL', '2025-01-13')
        for offset in (-1000, 1000):
            with self.subTest(offset=offset):
                self.rows = fusion_candles(DAYS)
                self.rows[-2]['datetime'] += offset
                with self.assertRaises(schwab.SchwabError):
                    ref.fusion('AAPL', '2025-01-13')

    def test_fusion_rejects_nonpositive_invalid_or_duplicate_observations(self):
        for i, field in (
            (0, 'volume'),
            (6 * 7, 'open'),
            (19 * 7 + 5, 'close'),
            (-2, 'close'),
            (-2, 'volume'),
        ):
            for bad in (0, -1, True, float('nan'), float('inf')):
                with self.subTest(i=i, field=field, bad=bad):
                    self.rows = fusion_candles(DAYS)
                    self.rows[i][field] = bad
                    with self.assertRaises(schwab.SchwabError):
                        ref.fusion('AAPL', '2025-01-13')
        self.rows = fusion_candles(DAYS)
        self.rows.append(self.rows[-2].copy())
        with self.assertRaises(schwab.SchwabError):
            ref.fusion('AAPL', '2025-01-13')

    def test_fusion_uses_last_full_close_across_dst_and_short_sessions(self):
        for target, prior, utc_hour in (('2026-03-10', '2026-03-09', 20), ('2026-11-30', '2026-11-25', 21)):
            with self.subTest(target=target):
                days = [d.isoformat() for d in ref._sessions(target)]
                self.rows = fusion_candles(days)
                self.assertEqual(ref.fusion('AAPL', target).previous_close, 120.5)
                end = self.get.call_args.args[2]['endDate'] / 1000
                self.assertEqual(datetime.fromtimestamp(end, ET).strftime('%F %R'), prior + ' 16:00')
                self.assertEqual(datetime.fromtimestamp(end, timezone.utc).hour, utc_hour)

    def test_dst_and_2026_calendar(self):
        days = [d.isoformat() for d in ref._sessions('2026-03-10')]
        self.assertEqual((days[0], days[-1]), ('2026-02-09', '2026-03-09'))
        self.assertNotIn('2026-02-16', days)
        self.rows = candles(days)
        self.assertEqual(ref.history('AAPL', '2026-03-10')[-1], list(range(290, 296)))
        end = self.get.call_args.args[2]['endDate']
        self.assertEqual(datetime.fromtimestamp(end / 1000, timezone.utc).hour, 14)
        self.assertEqual(ref._sessions('2026-11-30')[-1].isoformat(), '2026-11-25')

    def test_reject_missing_day_and_single_missing_slot(self):
        self.rows = self.rows[:70] + self.rows[77:]
        with self.assertRaisesRegex(schwab.SchwabError, '2024-12-26 09:30'):
            ref.history('AAPL', '2025-01-13')
        self.rows.pop(4)
        with self.assertRaisesRegex(schwab.SchwabError, '2024-12-10 09:50'):
            ref.history('AAPL', '2025-01-13')
        self.assertEqual(self.get.call_count, 3)

    def test_bad_volume_duplicate_and_symbol(self):
        for bad in (0, -1, True, float('nan'), float('inf')):
            with self.subTest(value=bad), self.assertRaises(schwab.SchwabError):
                self.rows[0]['volume'] = bad
                ref.history('AAPL', '2025-01-13')
        self.rows[0]['volume'] = 100
        self.rows.append(self.rows[0])
        with self.assertRaises(schwab.SchwabError):
            ref.history('AAPL', '2025-01-13')
        self.rows.pop()
        with self.assertRaises(schwab.SchwabError):
            ref.history('NVDA', '2025-01-13')

    def test_invalid_target_or_calendar_fails_before_requests(self):
        for reader in (ref.history, ref.fusion):
            for day in ('2025-01-09', '2026-11-27', '2025-01-12', '2024-01-02', '2099-01-01', '20250113'):
                with self.subTest(day=day, reader=reader.__name__), self.assertRaises(ValueError):
                    reader('AAPL', day)
            with self.assertRaises(ValueError):
                reader('XYZ/ABC', '2025-01-13')
        self.get.assert_not_called()

    def test_fusion_failure_in_second_batch_does_not_fallback_or_retry(self):
        self.get.side_effect = [self.feed(None, None, None), TimeoutError('sensitive')]
        with self.assertRaises(schwab.SchwabError) as caught:
            ref.fusion('AAPL', '2025-01-13')
        self.assertNotIn('sensitive', str(caught.exception))
        self.assertEqual(self.get.call_count, 2)

    def test_no_error_body_or_retry(self):
        self.get.side_effect = TimeoutError('sensitive')
        with self.assertRaises(schwab.SchwabError) as caught:
            ref.history('AAPL', '2025-01-13')
        self.assertNotIn('sensitive', str(caught.exception))
        self.get.assert_called_once()

    def test_timeout_holds_shared_lock_and_stops_next_batch(self):
        finish = Event()

        def slow_feed(*args):
            finish.wait(2)
            return self.feed(*args)

        self.get.side_effect = slow_feed
        try:
            with patch.object(schwab, '_TIMEOUT', 0.05):
                with self.assertRaisesRegex(schwab.SchwabError, '超时'):
                    ref.history('AAPL', '2025-01-13')
                with self.assertRaisesRegex(schwab.SchwabError, '仍在查询'):
                    schwab.read_bars('AAPL', '2025-01-10')
        finally:
            finish.set()
            self.assertTrue(schwab._BUSY.acquire(timeout=2))
            schwab._BUSY.release()
        self.get.assert_called_once()
