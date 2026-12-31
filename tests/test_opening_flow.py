"""Causality, execution, account isolation and reconciliation of the published rule."""

from datetime import datetime, timedelta
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
import json
import unittest

import backtests
from engine import BARS, ROOT, Settings, WARM
from marketdata import BAR, ET
import opening_flow as flow
from server import account_directory


def series(start, volume=125, side=1):
    out = []
    for i in range(BARS):
        o = 100 + side * 0.10 * min(i, 6)
        c = 100 + side * 0.10 * min(i + 1, 6)
        out.append((start + i * BAR, o, max(o, c) + 0.02, min(o, c) - 0.02, c, volume))
    return out


def simulation(direction=1, short=True, vol=125, symbols=('AAPL',)):
    start = datetime(2025, 1, 2, 9, 30, tzinfo=ET)
    dates = [start + timedelta(days=i) for i in range(25)]
    data = {}
    for s in ('AAPL', 'AMD', 'MSFT'):
        data[s] = {
            d.date().isoformat(): series(d, 100 if i < WARM else vol if s != 'MSFT' else 300, direction)
            for i, d in enumerate(dates)
        }
    tape = flow.OpeningPanel(data)
    return flow.make(flow.FUSION, tape, Settings(short=short, symbols=symbols, delay=1), WARM, WARM + 1)


def advance(engine, n):
    for _ in range(n):
        if not engine.step():
            raise AssertionError(engine.note)


class FlowTest(unittest.TestCase):
    def test_opening_threshold_and_next_eligible_bar(self):
        for side in (-1, 1):
            e = simulation(side)
            advance(e, 5)
            self.assertIsNone(e.pending)
            advance(e, 1)
            self.assertEqual(e.pending['side'], side)
            self.assertEqual(e.pending['rv'], 1.25)
            self.assertTrue(e.pending['signal'].endswith('10:00'))
            self.assertFalse(e.events)
            advance(e, 1)
            self.assertIsNone(e.position)
            advance(e, 1)
            p = e.position
            self.assertTrue(p['opened'].endswith('10:05'))
            self.assertAlmostEqual(p['target'], p['entry'] * (1 + side * 0.025))
            self.assertAlmostEqual(p['stop'], p['entry'] * (1 - side * 0.015))
            e.run()
            self.assertEqual(len(e.trades), 1)
            self.assertTrue(e.trades[0]['exited'].endswith('15:50'))
            self.assertIsNone(e.position)
            self.assertLess(e.nav, e.cfg.capital)
            self.assertGreater(e.fees, 0)
            self.assertGreater(e.slippage, 0)

    def test_disabled_shorts_insufficient_volume_freeze_and_manual_skip(self):
        a = simulation()
        a.frozen = True
        for e in (a, simulation(-1, False), simulation(vol=124)):
            e.run()
            self.assertFalse(e.events)
        m = simulation()
        m.manual = True
        advance(m, 6)
        self.assertTrue(m.waiting)
        self.assertFalse(m.step())
        m.decide(False)
        m.run()
        self.assertFalse(m.events)

    def test_no_use_of_future_bars_or_outside_symbols(self):
        e = simulation(symbols=('AMD', 'AAPL'))
        altered = simulation(symbols=('AMD', 'AAPL'))
        for s in altered.tape.symbols:
            bars = altered.tape.data[s][altered.day]
            for i in range(6, len(bars)):
                bars[i] = (bars[i][0], 115, 120, 112, 114, 999999)
        for x in (e, altered):
            advance(x, 6)
            self.assertEqual(x.pending['symbol'], 'AAPL')
        self.assertEqual(e.pending, altered.pending)
        altered.run()
        self.assertEqual(len(altered.rejections), 1)
        self.assertFalse(altered.trades)
        a = simulation(symbols=('AMD', 'MSFT'))
        advance(a, 6)
        self.assertEqual(a.pending['symbol'], 'MSFT')

    def test_same_bar_collision_uses_adverse_exit(self):
        for side in (-1, 1):
            e = simulation(side)
            rows = e.tape.data['AAPL'][e.day]
            stamp, o, _, _, c, v = rows[7]
            rows[7] = (stamp, o, 110, 90, c, v)
            advance(e, 8)
            self.assertEqual(e.trades[0]['reason'], '止损')
            self.assertLess(e.trades[0]['pnl'], 0)

    def test_window_excludes_current_and_uses_exactly_twenty_sessions(self):
        t = simulation().tape
        self.assertEqual(t.refs(WARM)['AAPL'], 600)
        self.assertEqual(t.refs(WARM + 1)['AAPL'], 607.5)
        for bad in ([[10] * 6] * 19, [[10] * 5] * 20, [[10] * 6] * 19 + [[1, 2, 3, 4, 5, 0]]):
            with self.assertRaises(ValueError):
                flow.reference(bad)

    def test_default_demo_is_archived_but_existing_account_is_preserved(self):
        with TemporaryDirectory() as name:
            root = Path(name)
            old = root / 'terminal'
            old.mkdir()
            f = old / 'forward.json'
            state = dict(
                model='volume15',
                speed=1,
                source='synthetic',
                engine={'nav': 50000},
                config=dict(
                    capital=50000,
                    slip=3,
                    commission=0,
                    risk=0.2,
                    short=True,
                    borrow=5,
                    delay=0,
                    symbols=['NVDA', 'MU', 'AAPL', 'TSLA'],
                ),
                account={'count': 1, 'events': []},
            )
            f.write_text(json.dumps(state))
            before = f.read_bytes()
            self.assertEqual(account_directory(root), root / 'terminal-v5')
            self.assertEqual(f.read_bytes(), before)
            state['account']['events'] = [{'qty': 1}]
            f.write_text(json.dumps(state))
            self.assertEqual(account_directory(root), old)

    @unittest.skipUnless(
        (flow.DIRECTORY / 'AAPL.csv').exists()
        and sha256((flow.DIRECTORY / 'manifest.json').read_bytes()).hexdigest() == flow.SNAPSHOT,
        'requires authorized local snapshot',
    )
    def test_shipped_confirmation_reproduces_locked_study(self):
        report = json.loads((ROOT / 'experiments/validated6.json').read_text())
        lock = ROOT / 'experiments/locked6.json'
        self.assertEqual(report['locked'], sha256(lock.read_bytes()).hexdigest())
        self.assertEqual(report['data'], flow.SNAPSHOT)
        self.assertEqual(flow.panel().fingerprint, flow.SNAPSHOT)
        opt = backtests.options(flow.KEY)
        self.assertEqual(opt['confirm'], report['testStart'])
        self.assertLess(json.loads(lock.read_text())['end'], opt['confirm'])
        result = backtests.replay_v6(
            dict(key=flow.KEY, start=opt['confirm'], end=opt['end'], config={'risk': 0.2}, stress=False)
        )
        expected = report['confirmation']['base']
        for k in ('total', 'mdd', 'trades', 'sharpe', 'pnl', 'fees', 'impact'):
            self.assertAlmostEqual(result['stats'][k], expected[k], places=8)
        self.assertEqual(result['weekly']['positive'], expected['weekly']['positive'])
        self.assertEqual(result['month']['positive'], expected['month']['positive'])
        self.assertEqual(len(result['days']), 249)
        self.assertTrue(all(d['trades'] <= 1 and d['closeQty'] == 0 for d in result['days']))
        self.assertEqual(result['config']['symbols'], list(flow.DEFAULT))
        for actual, study in zip(result['years'], expected['years'], strict=True):
            for k, value in actual.items():
                self.assertEqual(value, study[k])

    def test_dynamic_budget_uses_only_completed_prefix_and_never_increases_risk(self):
        e = simulation(vol=125)
        legacy = flow.make(flow.LEGACY, e.tape, e.cfg, WARM, WARM + 1)
        for run in [e, legacy]:
            advance(run, 6)
        self.assertLess(e.pending['qty'], legacy.pending['qty'])
        self.assertAlmostEqual(e.pending['riskFactor'], (0.625) ** 0.5)
        self.assertAlmostEqual(e.pending['riskBudget'], 100 * (0.625) ** 0.5)
        self.assertEqual(e.pending['symbol'], legacy.pending['symbol'])
        self.assertEqual(e.pending['due'], legacy.pending['due'])
        self.assertEqual(legacy.pending['riskFactor'], 1)
        prefix = e.history['AAPL']
        self.assertEqual(flow.risk_factor(prefix, 3)[0], 1)
        with self.assertRaises(ValueError):
            flow.risk_factor(prefix[:5], 2)
        with self.assertRaises(ValueError):
            flow.risk_factor(prefix + [prefix[-1]], 2)
        noisy = [(b[0], 100.0, 105.0, 95.0, 103.0 if i % 2 else 97.0, b[5]) for i, b in enumerate(prefix)]
        factor, sigma = flow.risk_factor(noisy, 2)
        self.assertGreater(sigma, 0.03)
        self.assertAlmostEqual(factor, 0.5**0.5)
        self.assertLess(factor, flow.risk_factor(prefix, 2)[0])

    def test_blended_budget_respects_drawdown_brake(self):
        e = simulation(vol=200)
        e.peak = e.nav / 0.95
        advance(e, 6)
        self.assertAlmostEqual(e.pending['riskBudget'], 50)
        self.assertAlmostEqual(e.pending['riskFactor'], 1)
