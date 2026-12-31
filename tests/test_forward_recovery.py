"""Isolated forward-account tests for the loss breaker, restarts and manual interlocks."""

from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
import json
from unittest import TestCase
from unittest.mock import patch

from forward import ForwardRuntime
from marketdata import ET
from opening_flow import RELATIVE as MODEL, FlowSettings, FusionReference


class PaperRecoveryTest(TestCase):
    def setUp(self):
        work = TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.folder = Path(work.name)
        self.now = datetime(2026, 12, 30, 9, 30, tzinfo=ET)
        self.enterContext(patch('forward._now', side_effect=lambda: self.now))
        self.enterContext(patch('forward.schwab.read_bars', side_effect=AssertionError('paper only')))
        self.boot()
        self.action('reset', model=MODEL, config={'symbols': ['NVDA']})

    def boot(self):
        self.rt = ForwardRuntime(self.folder)
        self.addCleanup(self.rt.close)

    def restart(self):
        self.rt.close()
        self.boot()
        self.assertFalse(self.rt.running)

    def action(self, action, **kwargs):
        self.rt.command(dict(session=self.rt.session, action=action, **kwargs))

    def bars(self, count):
        with self.rt.lock:
            for _ in range(count):
                i = self.rt.engine.index
                px = 100 + min(i, 6) * 0.1
                close = 100 + min(i + 1, 6) * 0.1
                row = {'NVDA': [px, close + 0.02, px - 0.02, close, 200000]}
                self.now += timedelta(seconds=1)
                self.rt._step_rows(row, str(self.now - timedelta(seconds=1)), str(self.now), self.now)
            self.rt._save()

    def test_pause_survives_restart_and_manual_release(self):
        self.assertEqual(self.rt.cfg.risk, 0.9)
        for bad in (1.0, 0.91, True, None):
            with self.assertRaises(ValueError):
                FlowSettings(risk=bad)
        e = self.rt.engine
        e.peak = 57000
        self.bars(1)
        self.assertEqual(self.rt.snapshot()['recovery']['cooldown'], 5)
        self.action('freeze')
        self.bars(5)
        self.restart()
        self.assertTrue(self.rt.engine.frozen)
        self.assertEqual(self.rt.engine.cooldown, 5)
        self.action('unfreeze')
        self.assertFalse(self.rt.engine.frozen)
        self.assertTrue(self.rt.engine.halted)
        self.assertEqual(self.rt.engine.peak, 57000)
        self.bars(72)
        for r in range(4, -1, -1):
            self.rt._reset_day(self.now.date().isoformat())
            self.bars(78)
            self.assertEqual(self.rt.snapshot()['recovery']['cooldown'], r)
            self.assertFalse(self.rt.signals)
        self.restart()
        self.rt._reset_day(self.now.date().isoformat())
        self.bars(6)
        self.assertTrue(self.rt.engine.probing)
        self.assertEqual(self.rt.engine.pending['probeScale'], 0.02)
        self.restart()
        self.bars(2)
        self.assertEqual(self.rt.engine.probes, 1)
        self.assertTrue(self.rt.engine.position)
        self.restart()
        self.assertEqual(self.rt.engine.probes, 1)
        self.assertTrue(self.rt.engine.probing)
        self.assertEqual(self.rt.engine.pauses, 1)
        self.bars(70)
        self.assertIsNone(self.rt.engine.position)
        self.assertEqual(self.rt.engine.pauses, 2)
        self.assertTrue(self.rt.engine.halted)
        self.assertFalse(self.rt.engine.probing)
        self.assertEqual(self.rt.engine.peak, 57000)

    def test_unresolved_order_keeps_lock_after_restart(self):
        e = self.rt.engine
        e.peak = 56300
        e.halted = True
        e.pauses = 1
        self.bars(6)
        self.assertTrue(e.probing)
        self.action('fault')
        self.restart()
        self.assertTrue(self.rt.blocked)
        for action in ('play', 'unfreeze', 'reset'):
            with self.assertRaises(ValueError):
                self.action(action)
        self.action('reconcile', outcome='canceled')
        self.assertTrue(self.rt.engine.frozen)
        self.assertTrue(self.rt.engine.halted)
        self.assertIsNone(self.rt.engine.pending)
        self.assertFalse(self.rt.engine.probing)
        self.assertFalse(self.rt.events)
        self.assertEqual(self.rt.engine.probes, 0)
        self.action('unfreeze')
        self.assertTrue(self.rt.engine.halted)

    def test_legacy_paused_file_and_invalid_checkpoint(self):
        self.action('reset', model=MODEL, config={'symbols': ['NVDA'], 'risk': 0.20})
        self.rt.close()
        path = self.folder / 'forward.json'
        saved = json.loads(path.read_text())
        del saved['recovery']
        saved['engine']['halted'] = True
        path.write_text(json.dumps(saved))
        self.boot()
        self.assertEqual(self.rt.engine.cooldown, 5)
        self.assertEqual(self.rt.engine.cap, 0.2)
        self.assertEqual(self.rt.cfg.risk, 0.2)
        self.rt.close()
        saved['recovery'] = dict(cooldown=-1, pauses=1, probes=0, probing=False)
        path.write_text(json.dumps(saved))
        with self.assertRaises(ValueError):
            ForwardRuntime(self.folder)

    def test_legacy_positions_keep_model_budget_and_opening_baseline(self):
        for model, risk in [
            ('openingFlowFusion', 0.90),
            ('openingFlowAdaptive', 0.90),
            ('openingFlowAdaptive', 0.20),
            ('openingFlow', 0.20),
        ]:
            with self.subTest(model=model, risk=risk):
                self.action('reset', model=model, config={'symbols': ['NVDA'], 'risk': risk})
                self.bars(8)
                before = self.rt.snapshot()
                self.assertEqual(before['position']['model'], model)
                self.restart()
                after = self.rt.snapshot()
                self.assertEqual(after['model'], model)
                self.assertEqual(after['config'], before['config'])
                self.assertEqual(after['config']['risk'], risk)
                self.assertEqual(after['position'], before['position'])
                self.assertEqual(after['recovery'], before['recovery'])
                if model == 'openingFlowFusion':
                    self.assertIsInstance(self.rt.engine.tape.refs(20)['NVDA'], FusionReference)
                    self.assertAlmostEqual(after['position']['target'], after['position']['entry'] * 1.025)
                else:
                    self.assertEqual(self.rt.engine.tape.refs(20), {'NVDA': 600_000})
                self.bars(70)
                self.assertEqual(self.rt.snapshot()['stats']['trades'], 1)

    def test_practice_reference_skips_current_round_after_restart(self):
        def current():
            return self.rt.engine.tape.refs(20)['NVDA']

        original = current()
        self.assertIsInstance(original, FusionReference)
        self.assertEqual(
            (original.volume, original.first_volume, original.width), (600_000, 100_000, 0.008)
        )
        self.bars(5)
        self.restart()
        self.assertEqual(current(), original)
        self.bars(73)
        self.rt._reset_day(self.now.date().isoformat())
        self.assertEqual(current().previous_close, 100.6)
        self.bars(4)
        self.assertNotEqual(self.rt.bars['NVDA'][-1][4], current().previous_close)
        self.restart()
        self.assertEqual(current().previous_close, 100.6)
        self.bars(2)
        self.assertEqual(self.rt.engine.pending['model'], MODEL)
