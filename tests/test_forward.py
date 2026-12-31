"""Offline forward-clock tests. Never contacts a broker or reads archive bars."""

from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Lock
from time import monotonic, sleep
from unittest import TestCase
from unittest.mock import patch
import json

import forward
from marketdata import ET, BAR
from strategies import MODELS


def bar(i):
    before = 100 + 0.03 * (i - 1) if i else 100
    if i >= 7:
        before = 101 + 0.03 * (i - 7)
    close = 100 + 0.03 * i if i < 6 else 101 + 0.03 * (i - 6)
    high = max(before, close) + 0.03 if i != 10 else 106
    return [before, high, min(before, close) - 0.03, close, 42000 if i == 6 else 10000]


class ForwardTest(TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.open = datetime(2026, 12, 30, 9, 30, tzinfo=ET)
        self.now = self.open + timedelta(minutes=20, seconds=42)
        self.enterContext(patch('forward._now', side_effect=lambda: self.now))
        self.authorized = self.enterContext(patch('forward.schwab.configured', return_value=False))
        self.broker = self.enterContext(
            patch('forward.schwab.read_bars', side_effect=AssertionError('market request not mocked'))
        )
        self.account = self.enterContext(
            patch('forward.schwab.read_day', side_effect=AssertionError('paper engine accessed account'))
        )
        self.addCleanup(self.account.assert_not_called)
        self.enterContext(patch('runtime.panel', side_effect=AssertionError('archive access')))
        self.start()

    def start(self):
        self.mutex = Lock()
        self.rt = forward.ForwardRuntime(self.root, self.mutex)
        self.addCleanup(self.rt.close)

    def action(self, name, **kwargs):
        self.rt.command(dict(session=self.rt.session, action=name, **kwargs))

    def configure(self, source='synthetic', manual=False, model='volume15'):
        self.action('reset', source=source, model=model, manual=manual, config={'symbols': ['MU']})

    def rows(self, length):
        return {'MU': [[forward._stamp(self.open + i * BAR, False), *bar(i)] for i in range(length)]}

    def practice(self, index):
        self.now += timedelta(seconds=self.rt.speed)
        with patch.object(self.rt, '_practice_prices', return_value={'MU': bar(index)}):
            self.rt._practice(self.now)

    def feed(self, length):
        self.now = self.open + length * BAR + timedelta(seconds=17)
        self.rt._received('2026-12-30', self.rows(length), self.now)

    def test_start_blank_time_and_inputs(self):
        before = self.rt.snapshot()
        self.assertEqual(before['clock'], '2026-12-30 09:50:42')
        for name in ('events', 'signals', 'bars', 'points'):
            self.assertFalse(before[name])
        self.assertIsNone(before['books'][0]['price'])
        self.assertFalse(before['preview'])
        self.assertEqual(before['model'], 'openingRangeFlow')
        self.assertEqual(before['config']['delay'], 1)
        self.assertEqual(before['config']['symbols'], ('AAPL', 'AMD', 'INTC', 'MSFT', 'NVDA', 'TSLA'))
        self.assertTrue(before['config']['short'])
        self.now += timedelta(days=2)
        self.assertEqual(self.rt.snapshot()['clock'], '2027-01-01 09:50:42')
        with self.assertRaises(ValueError):
            forward.ForwardRuntime(self.root)
        for req in (
            {'config': {'symbols': ['MU', 'MU']}},
            {'config': {'symbols': ['SOLX']}},
            {'config': {'symbols': list(forward.NAMES)[:14]}},
            {'source': 'schwab', 'model': 'baseline'},
            {'source': 'archive'},
            {'speed': 4},
            {'model': 'unknown'},
        ):
            with self.assertRaises(ValueError):
                self.action('reset', **req)
        self.configure('schwab')
        self.assertFalse(self.rt.snapshot()['config']['short'])
        with self.assertRaises(ValueError):
            self.action('play')
        with self.assertRaises(ValueError):
            self.action('speed', speed=1)
        self.broker.assert_not_called()

    def test_watch_free_synthetic_advances_and_saves(self):
        # The thread is the only caller of _practice in this test.
        with self.rt.lock:
            self.configure()
            self.action('play')
            self.now += timedelta(seconds=1)
        sleep(1.25)
        self.action('pause')
        first = self.rt.snapshot()
        self.assertEqual(first['index'], 1)
        self.assertEqual(first['bars'][0][0], first['started'])
        self.assertGreater(first['points'][1][0], first['bars'][0][0])
        self.rt.close()
        self.start()
        second = self.rt.snapshot()
        self.assertFalse(second['running'])
        self.assertEqual(first['bars'], second['bars'])
        self.assertNotEqual(first['session'], second['session'])
        self.broker.assert_not_called()

    def test_synthetic_order_timestamps_interlocks_recovery(self):
        with self.rt.lock:
            self.configure(manual=True)
            self.action('play')
            for i in range(7):
                self.practice(i)
            waiting = self.rt.snapshot()
            self.assertTrue(waiting['waiting'])
            self.assertEqual(waiting['pending']['signal'], '2026-12-30 09:50:49')
            self.assertEqual(waiting['signals'][0]['at'], waiting['lastBar'])
            self.assertFalse(waiting['events'])
            self.now += timedelta(seconds=30)
            self.action('accept', signal=waiting['pending']['signal'])
            with self.assertRaises(ValueError):
                self.action('accept', signal=waiting['pending']['signal'])
            self.practice(7)
            m = self.rt.snapshot()
            self.assertEqual(m['events'][0]['at'], '2026-12-30 09:51:19')
            self.assertEqual(m['events'][0]['at'], m['bars'][-1][0])
            self.assertEqual(m['position']['opened'], m['events'][0]['at'])
            self.assertGreater(m['position']['target'], m['position']['entry'])
            self.assertAlmostEqual(m['account'] - 50000, m['stats']['floating'])
            self.action('fault')
            with self.assertRaises(ValueError):
                self.action('play')
        self.rt.close()
        self.start()
        with self.rt.lock:
            restored = self.rt.snapshot()
            self.assertTrue(restored['blocked'])
            self.assertEqual(restored['position'], m['position'])
            self.action('reconcile', outcome='filled')
            self.assertTrue(self.rt.engine.frozen)
            with self.assertRaises(ValueError):
                self.action('flatten', symbol='MU', opened='old')
            self.action('flatten', symbol='MU', opened=m['position']['opened'])
            self.action('play')
            self.practice(8)
            final = self.rt.snapshot()
            self.assertIsNone(final['position'])
            self.assertEqual([x['action'] for x in final['events']], ['买入', '卖出'])
            self.assertAlmostEqual(final['stats']['pnl'], final['events'][-1]['pnl'])
            self.assertAlmostEqual(final['stats']['realized'], final['stats']['pnl'])

    def test_all_models_stream_multiple_sessions_without_historical_times(self):
        with self.rt.lock:
            for model in (*MODELS, *forward.flow.FAMILY):
                self.configure(model=model)
                self.rt._random.seed(82)
                self.action('play')
                for _ in range(160):
                    self.now += timedelta(seconds=1)
                    self.rt._practice(self.now)
                live = self.rt.snapshot()
                self.assertEqual(live['index'], 160)
                self.assertEqual(len(live['points']), 161)
                self.assertEqual(len(live['bars']), 156)
                self.assertTrue(all(live['started'] <= f['at'] <= live['clock'] for f in live['events']))
                self.assertTrue(all(live['started'] <= x['at'] <= live['clock'] for x in live['signals']))
                self.assertAlmostEqual(live['stats']['pnl'], sum(b['pnl'] for b in live['books']))
                self.assertNotIn('回放完成', live['note'])
                self.action('pause')
        self.broker.assert_not_called()

    def test_live_preload_no_historical_signals_or_backdated_fills(self):
        with self.rt.lock:
            self.authorized.return_value = True
            self.configure('schwab')
            self.action('play')
            self.rt._received('2026-12-30', self.rows(4), self.now)
            pre = self.rt.snapshot()
            self.assertFalse(pre['bars'])
            self.assertFalse(pre['signals'])
            self.assertFalse(pre['events'])
            self.feed(6)
            self.assertEqual(self.rt.snapshot()['bars'][0][0], '2026-12-30 09:55')
            self.feed(7)
            waiting = self.rt.snapshot()
            self.assertEqual(waiting['pending']['signal'], '2026-12-30 10:05')
            self.assertFalse(waiting['events'])
            received = self.now
            self.feed(8)
            self.assertFalse(self.rt.snapshot()['events'])
            self.feed(9)
            opened = self.rt.snapshot()
            self.assertEqual(opened['events'][0]['at'], '2026-12-30 10:10')
            self.assertGreater(opened['events'][0]['at'], forward._stamp(received))
            self.assertEqual(opened['events'][0]['at'], opened['bars'][-1][0])
            with self.assertRaises(ValueError):
                self.action('pause')
            self.action('flatten', symbol='MU', opened=opened['position']['opened'])
            self.feed(10)
            self.assertIsNotNone(self.rt.snapshot()['position'])
            self.feed(11)
            flat = self.rt.snapshot()
            self.assertEqual(flat['events'][-1]['at'], '2026-12-30 10:20')
            self.assertEqual(flat['events'][-1]['reason'], '手动平仓')
            self.assertFalse(flat['position'])
            self.action('pause')

    def test_pause_restart_uses_only_future_bars_and_never_replays_pending(self):
        with self.rt.lock:
            self.authorized.return_value = True
            for after_signal in (False, True):
                self.now = self.open + timedelta(minutes=20, seconds=42)
                self.configure('schwab')
                self.action('play')
                self.feed(6)
                if after_signal:
                    self.feed(7)
                    self.assertIsNotNone(self.rt.snapshot()['pending'])
                self.action('pause')
                self.assertIsNone(self.rt.snapshot()['pending'])
                self.now = self.open + timedelta(minutes=38)
                self.action('play')
                self.feed(9)
                snapshot = self.rt.snapshot()
                self.assertEqual(len(snapshot['bars']), 2 + int(after_signal))
                self.assertFalse(snapshot['events'])
                self.assertIsNone(snapshot['position'])
                self.assertEqual(snapshot['bars'][-1][0], '2026-12-30 10:10')
                self.assertEqual(len(snapshot['signals']), int(after_signal))
                self.action('pause')

    def test_live_no_retroactive_cancel_or_expired_manual_acceptance(self):
        with self.rt.lock:
            self.authorized.return_value = True
            self.configure('schwab', manual=True)
            self.action('play')
            self.feed(6)
            self.feed(7)
            s = self.rt.snapshot()
            self.assertTrue(s['waiting'])
            self.assertEqual(s['pending']['scheduled'], '2026-12-30 10:10')
            self.now = self.open + 8 * BAR + timedelta(seconds=1)
            with self.assertRaises(ValueError):
                self.action('accept', signal=s['pending']['signal'])
            self.action('skip', signal=s['pending']['signal'])
            self.action('pause')
            self.now = self.open + timedelta(minutes=20, seconds=42)
            self.configure('schwab')
            self.action('play')
            self.feed(6)
            self.feed(7)
            self.now = self.open + 8 * BAR + timedelta(seconds=1)
            for action in ('manual', 'freeze', 'pause'):
                with self.assertRaises(ValueError):
                    self.action(action, manual=True)
            self.feed(8)
            self.feed(9)
            self.assertIsNotNone(self.rt.snapshot()['position'])
            self.action('fault')

    def test_off_hours_wait_and_no_requests(self):
        self.now = self.open - timedelta(hours=3)
        self.authorized.return_value = True
        self.configure('schwab')
        self.action('play')
        start = monotonic()
        while '非完整交易时段' not in self.rt.snapshot()['note'] and monotonic() - start < 2:
            sleep(0.01)
        s = self.rt.snapshot()
        self.assertIn('非完整交易时段', s['note'])
        self.assertTrue(s['running'])
        self.assertFalse(s['events'])
        self.assertFalse(s['bars'])
        self.broker.assert_not_called()

    def test_live_no_trade_on_already_completed_signal_and_stale_price(self):
        with self.rt.lock:
            self.authorized.return_value = True
            self.configure('schwab')
            self.now = self.open + timedelta(minutes=38)
            self.action('play')
            self.feed(9)
            m = self.rt.snapshot()
            self.assertFalse(m['signals'])
            self.assertFalse(m['events'])
            self.assertEqual(len(m['bars']), 1)
            with self.assertRaises(ValueError):
                self.feed(11)
            self.assertEqual(self.rt.snapshot()['index'], 1)
            self.action('pause')

    def test_missing_or_revised_data_stop_before_new_signal(self):
        with self.rt.lock:
            self.authorized.return_value = True
            self.configure('schwab')
            self.action('play')
            self.feed(6)
            rows = self.rows(7)
            rows['MU'][1][1] += 1
            with self.assertRaises(ValueError):
                self.rt._received('2026-12-30', rows, self.now + BAR)
            with self.assertRaises(ValueError):
                self.rt._received('2026-12-30', {'MU': self.rows(7)['MU'][1:]}, self.now + BAR)
            self.assertEqual(self.rt.snapshot()['index'], 1)
            self.action('pause')

    def test_live_provider_guard_and_no_transaction_leak(self):
        self.authorized.return_value = True
        entered = Event()

        def result(s, day):
            self.assertTrue(self.mutex.locked())
            entered.set()
            return self.rows(4)[s]

        self.broker.side_effect = result
        self.configure('schwab')
        self.action('play')
        self.assertTrue(entered.wait(2))
        self.action('pause')
        self.assertFalse(self.rt.snapshot()['events'])
        self.assertFalse(json.loads((self.root / 'forward.json').read_text())['account']['events'])
        self.broker.assert_called_once_with('MU', '2026-12-30')
        self.account.assert_not_called()

    def test_live_error_redaction_and_no_synthetic_fallback(self):
        self.authorized.return_value = True
        self.configure('schwab')
        self.broker.side_effect = RuntimeError('fake-secret')
        self.action('play')
        start = monotonic()
        while self.rt.running and monotonic() - start < 2:
            sleep(0.01)
        s = self.rt.snapshot()
        self.assertIn('行情', s['error'])
        self.assertNotIn('fake-secret', json.dumps(s))
        self.assertEqual(s['source'], 'schwab')
        self.assertFalse(s['running'])
        self.assertFalse(s['bars'])
        self.assertEqual(self.broker.call_count, 1)
