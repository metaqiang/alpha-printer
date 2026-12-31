"""Offline integration checks for the opening rule on the Schwab paper clock."""

from datetime import datetime, timedelta
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Lock
from time import monotonic, sleep
import unittest
from unittest.mock import patch

import forward
from marketdata import BAR, ET


DAY = '2026-12-29'
NEXT = '2026-12-30'


def opening(day):
    return datetime.fromisoformat(day + 'T09:30').replace(tzinfo=ET)


def reference(volume):
    return [[float(volume)] * 6 for _ in range(20)]


def candles(day, length):
    rows = []
    for i in range(length):
        o = 100 + min(i, 6) / 10
        c = 100 + min(i + 1, 6) / 10
        high = 105 if i == 8 else c + (1.0 if i == 0 else 0.01)
        rows.append([forward._stamp(opening(day) + BAR * i, False), o, high, o - 0.01, c, 200_000])
    return rows


class ForwardReferenceTests(unittest.TestCase):
    def setUp(self):
        self.now = opening(DAY) + timedelta(minutes=21)
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.enterContext(patch('forward._now', side_effect=lambda: self.now))
        self.enterContext(patch('forward.schwab.configured', return_value=True))
        for path in ('forward.schwab._credentials', 'forward.schwab.read_day', 'forward.flow.panel'):
            mock = self.enterContext(patch(path, side_effect=AssertionError(path)))
            self.addCleanup(mock.assert_not_called)
        self.history = self.enterContext(
            patch('forward.opening_reference.history', return_value=reference(100_000))
        )
        self.fusion = self.enterContext(
            patch(
                'forward.opening_reference.fusion',
                return_value=forward.flow.FusionReference(600_000, 100_000, 0.008, 100),
            )
        )
        self.bars = self.enterContext(patch('forward.schwab.read_bars', return_value=[]))
        self.mutex = Lock()
        self.boot()
        self.reset()

    def boot(self):
        self.rt = forward.ForwardRuntime(self.root, self.mutex)
        self.addCleanup(self.rt.close)

    def action(self, action, **kwargs):
        self.rt.command(dict(action=action, session=self.rt.session, **kwargs))

    def reset(self, symbols=('AAPL',)):
        self.action(
            'reset', source='schwab', model='openingFlowAdaptive', config=dict(symbols=list(symbols))
        )

    def feed(self, n, day=DAY, custom=None):
        """Caller holds the runtime lock, driving exactly one clock read."""
        self.now = opening(day) + BAR * n + timedelta(seconds=15)
        self.bars.return_value = candles(day, n) if custom is None else custom
        rows = self.rt._read(day, self.rt.cfg.symbols, self.rt._generation)
        self.rt._received(day, rows, self.now)

    def wait_stopped(self):
        start = monotonic()
        while self.rt.snapshot()['running'] and monotonic() - start < 2:
            sleep(0.01)
        self.assertFalse(self.rt.snapshot()['running'])

    def test_manual_range_order_leaves_a_network_buffer(self):
        self.action('reset', source='schwab', manual=True, config={'symbols': ['AAPL']})
        with self.rt.lock:
            self.action('play')
            self.feed(6)
            p = self.rt.engine.pending
            self.assertEqual(p['scheduled'], DAY + ' 10:05')
            self.assertEqual(p['confirmBy'], DAY + ' 10:04:30')
            self.now = opening(DAY) + timedelta(minutes=34, seconds=30)
            with self.assertRaisesRegex(ValueError, '确认截止'):
                self.action('accept', signal=p['signal'])
            self.assertFalse(self.rt.events)
            self.action('skip', signal=p['signal'])
            self.action('pause')

    def test_range_order_rejects_stale_feed(self):
        self.action('reset', source='schwab', config={'symbols': ['AAPL']})
        with self.rt.lock:
            self.action('play')
            self.bars.return_value = candles(DAY, 6)
            rows = self.rt._read(DAY, self.rt.cfg.symbols, self.rt._generation)
            self.now = opening(DAY) + timedelta(minutes=32, seconds=1)
            with self.assertRaisesRegex(ValueError, '错过行情'):
                self.rt._received(DAY, rows, self.now)
            self.assertFalse(self.rt.signals)
            self.assertIsNone(self.rt.engine.pending)
            self.action('pause')

    def test_save_failure_stops_paper_and_reports_local_storage_error(self):
        with self.rt.lock:
            self.action('play')
            self.now = opening(DAY) + BAR * 6 + timedelta(seconds=15)
            self.bars.return_value = candles(DAY, 6)
            self.enterContext(patch.object(self.rt, '_save', side_effect=OSError('disk full')))
        self.wait_stopped()
        error = self.rt.snapshot()['error']
        self.assertIn('存储', error)
        self.assertNotIn('授权失效', error)

    def test_zero_volume_in_completed_opening_or_entry_candle_fails_closed(self):
        with self.rt.lock:
            self.action('play')
            bad = candles(DAY, 6)
            bad[2][-1] = 0
            with self.assertRaises(ValueError):
                self.feed(6, custom=bad)
            self.assertFalse(self.rt.snapshot()['signals'])
            self.feed(6)
            self.feed(7)
            self.assertIsNotNone(self.rt.snapshot()['pending'])
            bad = candles(DAY, 8)
            bad[7][-1] = 0
            with self.assertRaises(ValueError):
                self.feed(8, custom=bad)
            self.assertFalse(self.rt.snapshot()['events'])
            self.assertIsNone(self.rt.snapshot()['position'])
            self.action('fault')

    def test_sleep_past_close_cancels_due_order_and_persists_same_account(self):
        with self.rt.lock:
            self.action('play')
            self.feed(6)
            self.rt._save()
            before = self.rt.snapshot()
            self.assertTrue(before['pending']['approved'])
            self.now = opening(DAY) + timedelta(hours=8)
        self.wait_stopped()
        snap = self.rt.snapshot()
        self.assertIsNone(snap['pending'])
        self.assertEqual(snap['session'], before['session'])
        self.assertFalse(snap['events'])
        self.assertNotEqual(snap['signals'][-1]['status'], '待成交')
        saved = json.loads((self.root / 'forward.json').read_text())
        self.assertIsNone(saved['engine']['pending'])
        self.assertEqual(saved['account']['signals'], snap['signals'])
        self.action('pause')

    def test_overnight_pnl_resets_before_first_quote_and_references_refresh(self):
        with self.rt.lock:
            self.action('play')
            for n in range(6, 10):
                self.feed(n)
            closed = self.rt.snapshot()['stats']
            self.assertGreater(closed['today'], 0)
            self.assertEqual(self.history.call_count, 1)
            self.now = opening(NEXT) - timedelta(minutes=15)
            preopen = self.rt.snapshot()['stats']
            self.assertEqual(preopen['today'], 0)
            self.assertEqual(preopen['pnl'], closed['pnl'])
            self.history.return_value = reference(400_000)
            for n in range(1, 7):
                self.feed(n, NEXT)
            self.assertEqual(self.history.call_count, 2)
            self.history.assert_called_with('AAPL', NEXT)
            current = self.rt.snapshot()
            self.assertAlmostEqual(current['books'][0]['rv'], 0.5)
            self.assertIsNone(current['pending'])
            self.assertEqual(len(current['signals']), 1)
            self.assertEqual(current['stats']['today'], 0)
            self.action('pause')

    def test_restart_discards_pending_and_refetches_history_without_replay(self):
        with self.rt.lock:
            self.action('play')
            self.feed(6)
            self.assertIsNotNone(self.rt.snapshot()['pending'])
            self.rt._save()
            self.rt.running = False  # Simulate process shutdown before the next clock read.
        self.rt.close()
        self.now = opening(DAY) + timedelta(minutes=39)
        self.boot()
        with self.rt.lock:
            self.assertFalse(self.rt.snapshot()['running'])
            self.assertIsNone(self.rt.snapshot()['pending'])
            self.history.return_value = reference(400_000)
            self.action('play')
            self.feed(9)
            self.assertEqual(self.history.call_count, 2)
            snap = self.rt.snapshot()
            self.assertAlmostEqual(snap['books'][0]['rv'], 0.5)
            self.assertFalse(snap['events'])
            self.assertEqual(len(snap['signals']), 1)
            self.action('pause')

    def test_partial_reference_for_second_symbol_stops_whole_session(self):
        self.reset(('AAPL', 'NVDA'))
        self.history.side_effect = [reference(100_000), reference(100_000)[:-1]]
        self.action('play')
        self.wait_stopped()
        snap = self.rt.snapshot()
        self.assertTrue(snap['error'])
        self.assertFalse(snap['signals'])
        self.assertFalse(snap['bars'])
        self.bars.assert_not_called()
        self.fusion.assert_not_called()

    def test_fusion_requires_every_broker_reference_before_quotes(self):
        self.action('reset', source='schwab', config={'symbols': ['AAPL', 'NVDA']})
        self.fusion.side_effect = [self.fusion.return_value, None]
        self.action('play')
        self.wait_stopped()
        snap = self.rt.snapshot()
        self.assertEqual(snap['model'], 'openingRangeFlow')
        self.assertTrue(snap['error'])
        self.assertEqual(snap['index'], 0)
        self.assertFalse(snap['signals'])
        self.assertEqual(self.fusion.call_count, 2)
        self.bars.assert_not_called()
        self.history.assert_not_called()

    def test_fusion_practice_and_broker_fill_identically_with_the_same_inputs(self):
        # A weak first bar disagrees with a +2% half-hour move. The original
        # opportunity remains eligible, but the budget must fall by half.
        config = dict(symbols=['AAPL'], short=True)
        self.action('reset', source='synthetic', config=config)
        ref = self.rt.engine.tape.refs(20)['AAPL']
        prices = [ref.previous_close * f for f in (1, 0.999, 1.003, 1.007, 1.011, 1.016, 1.02, 1.02, 1.02)]
        rows = []
        for i, (o, c) in enumerate(zip(prices, prices[1:])):
            stamp = forward._stamp(opening(DAY) + i * BAR, False)
            rows.append([stamp, o, max(o, c) + (o * 0.01 if i == 0 else 0.01), min(o, c) - 0.01, c, 200_000])
        with self.rt.lock:
            for i, row in enumerate(rows):
                end = forward._stamp(opening(DAY) + (i + 1) * BAR, False)
                self.rt._step_rows({'AAPL': row[1:]}, row[0], end, self.now)
            practice = self.rt.snapshot()['position']
            self.assertEqual(practice['extensionFactor'], 0.5)
            self.assertFalse(practice['openingConfirmed'])
            self.fusion.assert_not_called()
            self.bars.assert_not_called()
            self.action('reset', source='schwab', config=config)
            self.fusion.return_value = ref
            self.action('play')
            for n in (6, 7, 8):
                self.feed(n, custom=rows[:n])
            broker = self.rt.snapshot()['position']
            for k in (
                'qty',
                'riskBudget',
                'riskFactor',
                'openingBand',
                'openingConfirmed',
                'extensionFactor',
                'entry',
                'stop',
                'target',
                'opened',
            ):
                self.assertEqual(broker[k], practice[k], k)
            self.fusion.assert_called_once_with('AAPL', DAY)
            self.history.assert_not_called()
            self.action('fault')

    def test_fusion_refreshes_after_restart_and_day_change(self):
        self.now = opening(DAY) + timedelta(minutes=8)
        self.action('reset', source='schwab', config={'symbols': ['AAPL']})
        with self.rt.lock:
            self.action('play')
            self.feed(3)
            self.action('pause')
            self.fusion.assert_called_once_with('AAPL', DAY)
        self.rt.close()
        self.boot()
        with self.rt.lock:
            self.assertFalse(self.rt.engine.tape.refs(20))
            self.assertEqual(self.rt.engine.index, 3)
            self.action('play')
            self.feed(5)
            self.feed(6)
            self.assertEqual(self.fusion.call_count, 2)
            self.assertEqual(self.rt.engine.pending['model'], 'openingRangeFlow')
            self.action('pause')
            self.now = opening(NEXT)
            self.fusion.return_value = forward.flow.FusionReference(2_400_000, 400_000, 0.0, 101)
            self.action('play')
            for n in range(1, 7):
                self.feed(n, NEXT)
            self.assertEqual(self.fusion.call_count, 3)
            self.fusion.assert_called_with('AAPL', NEXT)
            self.assertEqual(self.rt.engine.tape.refs(20), {'AAPL': self.fusion.return_value})
            self.assertEqual(self.rt.snapshot()['books'][0]['rv'], 0.5)
            self.assertIsNone(self.rt.engine.pending)
            self.assertFalse(self.rt.events)
            self.assertEqual(len(self.rt.signals), 1)
            self.history.assert_not_called()
            self.action('pause')

    def test_slow_result_cannot_poison_new_generation(self):
        entered, release, current = Event(), Event(), Event()
        self.addCleanup(release.set)

        def delayed(symbol, day):
            self.assertTrue(self.mutex.locked())
            if not entered.is_set():
                entered.set()
                self.assertTrue(release.wait(3))
                return reference(100_000)
            return reference(400_000)

        def quotes(symbol, day):
            current.set()
            return candles(day, 4)

        self.history.side_effect = delayed
        self.bars.side_effect = quotes
        self.action('play')
        self.assertTrue(entered.wait(2))
        self.action('pause')
        self.reset()
        self.action('play')
        release.set()
        self.assertTrue(current.wait(2))
        with self.rt.lock:
            self.assertEqual(self.history.call_count, 2)
            self.assertEqual(self.rt._opening_cache[DAY, 'AAPL'], 2_400_000)
            self.assertFalse(self.rt.snapshot()['signals'])
            self.action('pause')
