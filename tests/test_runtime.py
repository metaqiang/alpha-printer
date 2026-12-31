"""Paper service tests with an artificial, always deterministic five-minute tape."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier, Thread
from time import monotonic, sleep
from unittest import TestCase
from unittest.mock import patch

from engine import Tape, Engine
from runtime import PaperRuntime
from test_engine import DAYS, panel, trigger


class RuntimeTests(TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.directory = Path(self.tmp.name)
        data = panel('MU')
        self.tape = Tape(data)
        for day in DAYS[self.tape.split : self.tape.split + 4]:
            trigger(data, day)
        self.tape.fingerprint = 'test-id'
        loader = patch('runtime.panel', return_value=self.tape)
        loader.start()
        self.addCleanup(loader.stop)
        self.start()

    def start(self):
        self.rt = PaperRuntime(self.directory)
        self.addCleanup(self.rt.close)

    def act(self, action, **options):
        self.rt.command(dict(session=self.rt.session, action=action, **options))

    def wait_until(self, predicate):
        end = monotonic() + 2
        while monotonic() < end:
            with self.rt.lock:
                if predicate():
                    return
            sleep(0.01)
        self.fail('paper service did not reach the expected state')

    def test_process_lock_and_autonomous_clock(self):
        with self.assertRaises(ValueError):
            PaperRuntime(self.directory)
        self.act('speed', speed=40)
        self.act('play')
        # No UI, read, refresh or request of any kind during this interval.
        sleep(0.35)
        self.act('pause')
        cursor = self.rt.engine.index
        self.assertGreaterEqual(cursor, 8)
        self.assertEqual(len(self.rt.engine.events), 1)
        sleep(0.06)
        self.assertEqual(cursor, self.rt.engine.index)
        before = self.rt.engine
        session = self.rt.session
        self.act('play')
        self.rt.close()
        self.start()
        self.assertFalse(self.rt.running)
        self.assertEqual(before.index, self.rt.engine.index)
        self.assertEqual(before.curve, self.rt.engine.curve)
        self.assertEqual(before.position, self.rt.engine.position)
        self.assertEqual(self.rt.speed, 40)
        with self.assertRaises(ValueError):
            self.rt.command(dict(session=session, action='play'))

    def test_manual_review_two_clients_exactly_once(self):
        self.act('reset', manual=True, speed=40, config=dict(symbols=['MU']))
        self.act('play')
        self.wait_until(lambda: self.rt.engine.waiting)
        self.assertFalse(self.rt.running)
        self.assertEqual(self.rt.engine.index, 7)
        with self.assertRaises(ValueError):
            self.act('accept', signal='stale')
        self.act('manual', manual=False)
        self.assertTrue(self.rt.engine.waiting, 'switching the next mode must not confirm a pending order')
        barrier, results = Barrier(2), []
        signal = self.rt.engine.pending['signal']

        def submit():
            barrier.wait()
            try:
                self.act('accept', signal=signal)
                results.append(True)
            except ValueError:
                results.append(False)

        clients = [Thread(target=submit) for _ in range(2)]
        for thread in clients:
            thread.start()
        for thread in clients:
            thread.join()
        self.assertCountEqual([True, False], results)
        self.wait_until(lambda: self.rt.engine.position)
        self.act('pause')
        self.assertEqual(len(self.rt.engine.events), 1)
        self.assertEqual(self.rt.signals[0]['status'], '已成交')
        signals = self.rt.signals
        self.rt.close()
        self.start()
        self.assertEqual(signals, self.rt.signals)
        self.assertEqual(len(self.rt.engine.events), 1)

    def test_fault_blocks_everything_through_restart(self):
        self.act('manual', manual=True)
        self.act('next')
        p = self.rt.engine.pending.copy()
        self.act('fault')
        self.rt.close()
        self.start()
        self.assertTrue(self.rt.blocked)
        self.assertFalse(self.rt.running)
        self.assertEqual(self.rt.engine.pending, p)
        for action in ('play', 'step', 'next', 'reset', 'unfreeze', 'accept', 'reconcile'):
            with self.subTest(action=action), self.assertRaises(ValueError):
                self.act(action, signal=p['signal'])
        self.act('reconcile', outcome='filled')
        self.assertFalse(self.rt.blocked)
        self.assertFalse(self.rt.running)
        self.assertTrue(self.rt.engine.frozen)
        self.assertIsNone(self.rt.engine.pending)
        self.assertEqual(self.rt.engine.events, [])
        self.act('next')
        self.assertEqual(self.rt.engine.index, 7 + 78)
        self.rt.close()
        self.start()
        self.assertFalse(self.rt.blocked)
        self.assertTrue(self.rt.engine.frozen)
        self.assertEqual(self.rt.engine.events, [])

    def test_manual_takeover_skip_freeze_and_flatten_restore(self):
        for _ in range(7):
            self.act('step')
        self.assertTrue(self.rt.engine.pending['approved'])
        self.act('manual', manual=True)
        self.assertTrue(self.rt.engine.waiting)
        self.act('skip', signal=self.rt.engine.pending['signal'])
        self.assertFalse(self.rt.running)
        self.act('next')
        self.act('accept', signal=self.rt.engine.pending['signal'])
        self.act('next')
        pos = self.rt.engine.position
        with self.assertRaises(ValueError):
            self.act('flatten', symbol=pos['symbol'], opened='stale')
        self.act('flatten', symbol=pos['symbol'], opened=pos['opened'])
        self.assertIsNotNone(self.rt.engine.position)
        with self.assertRaises(ValueError):
            self.act('unfreeze')
        self.act('step')
        self.assertEqual(self.rt.engine.events[-1]['reason'], '手动平仓')
        self.assertTrue(self.rt.engine.frozen)
        self.act('unfreeze')
        self.act('next')
        self.assertTrue(self.rt.engine.waiting)
        self.act('freeze')
        self.assertIsNone(self.rt.engine.pending)
        before, signals = self.rt.engine, self.rt.signals
        self.rt.close()
        self.start()
        self.assertEqual(self.rt.signals, signals)
        self.assertEqual([s['status'] for s in signals], ['已跳过', '已成交', '已取消'])
        self.assertEqual(self.rt.engine.curve, before.curve)
        self.assertEqual(self.rt.engine.events, before.events)
        self.assertEqual(self.rt.engine.trades, before.trades)
        self.assertEqual(self.rt.engine.frozen, before.frozen)
        self.assertEqual(self.rt.engine.decisions, before.decisions)

    def test_strict_whitelist_outside_known_windows_is_cash(self):
        path = self.directory / 'screen.json'
        days = self.tape.days
        start = self.tape.split
        day = days[start]
        report = dict(
            fingerprint='test-id',
            windows=[dict(history_end=days[start - 1], start=day, end=day, eligible=['MU'])],
        )

        def strict_run():
            path.write_text(json.dumps(dict(archive=report)))
            self.act('reset', strict=True)
            while not self.rt.engine.done:
                self.act('next')
            return self.rt.engine.trades

        with patch('runtime.SCREEN', path):
            self.assertEqual(len(strict_run()), 1)
            report['windows'][0]['history_end'] = day
            self.assertEqual(strict_run(), [])
            report['windows'][0]['history_end'] = days[start - 1]
            report['fingerprint'] = 'untrusted'
            self.assertEqual(strict_run(), [])

    def test_guard_bad_configuration_and_stale_reset(self):
        for kwargs in (
            dict(config=dict(short=1)),
            dict(config=dict(symbols=['SOLX'])),
            dict(config=dict(symbols='MU')),
            dict(config=dict(symbols=[{}])),
            dict(strict=1),
            dict(manual='yes'),
            dict(speed=True),
            dict(speed=0),
        ):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                self.act('reset', **kwargs)
        session = self.rt.session
        self.act('reset')
        with self.assertRaises(ValueError):
            self.rt.command(dict(session=session, action='reset'))
        self.act('play')
        with self.assertRaises(ValueError):
            self.act('reset')

    def test_auto_matches_engine_and_storage_failure_stops(self):
        full = Engine(self.tape).run()
        while not self.rt.engine.done:
            self.act('next')
        self.assertEqual(self.rt.engine.events, full.events)
        self.assertEqual(self.rt.engine.curve, full.curve)
        self.act('reset', speed=40)
        self.act('play')
        with patch.object(self.rt, '_save', side_effect=OSError('disk full')):
            self.wait_until(lambda: self.rt.error)
        self.assertFalse(self.rt.running)
        with self.assertRaises(ValueError):
            self.act('play')
        self.rt.close()
        self.tape.fingerprint = 'changed'
        with self.assertRaises(ValueError):
            PaperRuntime(self.directory)
