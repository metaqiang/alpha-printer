"""Offline tests for real-time manual copy-trade optimal position advisor & HTTP API."""

from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from http.client import HTTPConnection
import json
from pathlib import Path
import socket
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

import advisor
import backtests
from engine import BARS, WARM
import livefeed
from marketdata import BAR, ET
import opening_flow as flow
import server


def _make_day_bars(day: date, *, open_px=100.0, side=1, first_range=0.012, vol=100_000, entry_open=None, target_hit=False):
    start = datetime(day.year, day.month, day.day, 9, 30, tzinfo=ET)
    rows = []
    for i in range(BARS):
        if i < 6:
            o = open_px + side * 0.20 * i
            c = open_px + side * 0.20 * (i + 1)
            if i == 0:
                hi = max(o, c) + open_px * first_range
                lo = min(o, c)
            else:
                hi = max(o, c) + 0.05
                lo = min(o, c) - 0.05
            v = vol
        else:
            base = entry_open if (i == 7 and entry_open is not None) else (open_px + side * 1.2)
            o = base
            c = base + (side * 6.0 if target_hit and i == 10 else 0.0)
            hi = max(o, c) + (6.5 if target_hit and side > 0 and i == 10 else 0.05)
            lo = min(o, c) - (6.5 if target_hit and side < 0 and i == 10 else 0.05)
            v = 80_000
        rows.append((start + i * BAR, o, hi, lo, c, float(v)))
    return rows


def _make_bundle(now: datetime, *, symbols=('AAPL', 'NVDA'), trigger_sym='NVDA', trigger_side=1, today_count=10, entry_open=None):
    prior25 = livefeed.recent_full_days(now.date(), 25)
    history = {s: {} for s in symbols}
    for d in prior25:
        for s in symbols:
            history[s][d.isoformat()] = _make_day_bars(d, open_px=100.0, side=1, first_range=0.005, vol=100_000)
    today_bars = {}
    quotes = {}
    for s in symbols:
        is_hit = s == trigger_sym
        full_today = _make_day_bars(
            now.date(),
            open_px=100.0,
            side=trigger_side if is_hit else 1,
            first_range=0.015 if is_hit else 0.004,
            vol=180_000 if is_hit else 90_000,
            entry_open=entry_open if is_hit else None,
            target_hit=is_hit,
        )
        today_bars[s] = full_today[:today_count]
        last_px = today_bars[s][-1][4] if today_bars[s] else 100.0
        quotes[s] = dict(
            symbol=s,
            price=last_px,
            open=100.0,
            previousClose=100.0,
            change=last_px - 100.0,
            changePct=last_px / 100.0 - 1.0,
            volume=1_500_000.0,
            marketState='REG_MKT',
            quoteTime=now.strftime('%Y-%m-%d %H:%M:%S'),
            exchange='NASDAQ',
            source='CNBC 实时美股行情',
        )
    return dict(
        fetchedAt=now.strftime('%Y-%m-%d %H:%M:%S'),
        today=now.date().isoformat(),
        todayIsFullDay=True,
        todayComplete=today_count == BARS,
        symbols=tuple(symbols),
        quotes=quotes,
        history=history,
        commonPriorDays=[d.isoformat() for d in prior25],
        todayBars=today_bars,
        formingBars={s: None for s in symbols},
        source='CNBC 实时美股行情',
    )


class AdvisorMathTests(TestCase):
    def test_exact_parity_with_rangeflow_across_drawdown_tiers_and_caps(self):
        now = datetime(2026, 12, 30, 10, 2, 0, tzinfo=ET)
        bundle = _make_bundle(now, today_count=6)
        refs = advisor._build_fusion_refs(bundle['symbols'], bundle['history'], bundle['commonPriorDays'])

        for risk_pct, nav, peak, expected_scale in (
            (0.90, 50_000.0, 50_000.0, 1.0),
            (0.90, 48_000.0, 50_000.0, 0.5),   # 4% DD -> half
            (0.90, 47_000.0, 50_000.0, 0.25),  # 6% DD -> quarter
            (0.25, 50_000.0, 50_000.0, 1.0),   # 20% notional cap
        ):
            cfg = flow.FlowSettings(capital=nav, risk=risk_pct, short=True, delay=1, symbols=bundle['symbols'])
            res = advisor.evaluate_completed_opening(
                day=bundle['today'],
                symbols=bundle['symbols'],
                session_bars=bundle['todayBars'],
                refs=refs,
                nav=nav,
                peak=peak,
                daily_open_nav=nav,
                frozen=False,
                cfg=cfg,
            )
            opt = res['optimal']
            self.assertEqual(opt['action'], 'BUY')
            self.assertEqual(opt['symbol'], 'NVDA')
            self.assertAlmostEqual(opt['sizing']['drawdownScale'], expected_scale)
            self.assertGreater(opt['sizing']['qty'], 0)
            self.assertEqual(len(opt['tiers']), 3)
            if risk_pct == 0.25:
                self.assertEqual(opt['sizing']['capPct'], 20.0)
                self.assertLessEqual(opt['sizing']['weight'], 0.201)

    def test_cash_when_no_symbol_qualifies_or_short_disabled_or_frozen(self):
        now = datetime(2026, 12, 30, 10, 2, 0, tzinfo=ET)
        # Quiet day: no symbol triggers.
        quiet = _make_bundle(now, trigger_sym=None, today_count=6)
        refs = advisor._build_fusion_refs(quiet['symbols'], quiet['history'], quiet['commonPriorDays'])
        cfg = flow.FlowSettings(capital=50_000, risk=0.90, short=True, delay=1, symbols=quiet['symbols'])
        res = advisor.evaluate_completed_opening(
            day=quiet['today'],
            symbols=quiet['symbols'],
            session_bars=quiet['todayBars'],
            refs=refs,
            nav=50_000,
            peak=50_000,
            daily_open_nav=50_000,
            frozen=False,
            cfg=cfg,
        )
        self.assertEqual(res['optimal']['action'], 'CASH')
        self.assertEqual(res['optimal']['sizing']['qty'], 0)

        # Short signal disappears when shorting is disabled (cash account).
        short_bundle = _make_bundle(now, trigger_sym='NVDA', trigger_side=-1, today_count=6)
        srefs = advisor._build_fusion_refs(short_bundle['symbols'], short_bundle['history'], short_bundle['commonPriorDays'])
        long_only = flow.FlowSettings(capital=50_000, risk=0.90, short=False, delay=1, symbols=short_bundle['symbols'])
        res_long_only = advisor.evaluate_completed_opening(
            day=short_bundle['today'],
            symbols=short_bundle['symbols'],
            session_bars=short_bundle['todayBars'],
            refs=srefs,
            nav=50_000,
            peak=50_000,
            daily_open_nav=50_000,
            frozen=False,
            cfg=long_only,
        )
        self.assertEqual(res_long_only['optimal']['action'], 'CASH')

        # Frozen blocks entries even when signal exists.
        long_bundle = _make_bundle(now, trigger_sym='NVDA', trigger_side=1, today_count=6)
        lrefs = advisor._build_fusion_refs(long_bundle['symbols'], long_bundle['history'], long_bundle['commonPriorDays'])
        res_frozen = advisor.evaluate_completed_opening(
            day=long_bundle['today'],
            symbols=long_bundle['symbols'],
            session_bars=long_bundle['todayBars'],
            refs=lrefs,
            nav=50_000,
            peak=50_000,
            daily_open_nav=50_000,
            frozen=True,
            cfg=cfg,
        )
        self.assertEqual(res_frozen['optimal']['action'], 'CASH')

    def test_scheduled_entry_limit_rejection_and_opening_in_progress(self):
        now = datetime(2026, 12, 30, 10, 25, 0, tzinfo=ET)
        bundle = _make_bundle(now, trigger_sym='NVDA', trigger_side=1, today_count=12, entry_open=105.0)
        refs = advisor._build_fusion_refs(bundle['symbols'], bundle['history'], bundle['commonPriorDays'])
        cfg = flow.FlowSettings(capital=50_000, risk=0.90, short=True, delay=1, symbols=bundle['symbols'])
        res = advisor.evaluate_completed_opening(
            day=bundle['today'],
            symbols=bundle['symbols'],
            session_bars=bundle['todayBars'],
            refs=refs,
            nav=50_000,
            peak=50_000,
            daily_open_nav=50_000,
            frozen=False,
            cfg=cfg,
        )
        sched = res['optimal']['scheduledCheck']
        self.assertIsNotNone(sched)
        self.assertFalse(sched['fillable'])
        self.assertEqual(sched['status'], '超限放弃')

        # Opening scan before 10:00 ET returns provisional preview.
        early_now = datetime(2026, 12, 30, 9, 45, 0, tzinfo=ET)
        early = _make_bundle(early_now, trigger_sym='NVDA', trigger_side=1, today_count=3)
        ev_early = advisor.evaluate_opening_in_progress(
            day=early['today'],
            symbols=early['symbols'],
            session_bars=early['todayBars'],
            forming_bars=early['formingBars'],
            quotes=early['quotes'],
            refs=refs,
            nav=50_000,
            peak=50_000,
            cfg=cfg,
        )
        self.assertFalse(ev_early['completed'])
        self.assertTrue(ev_early['optimal']['provisional'])
        self.assertEqual(ev_early['optimal']['symbol'], 'NVDA')


class LiveServerHTTPTests(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.now = datetime(2026, 12, 30, 10, 2, 0, tzinfo=ET)
        self.bundle = _make_bundle(self.now, symbols=('AAPL', 'AMD', 'INTC', 'MSFT', 'NVDA', 'TSLA'), today_count=6)
        self.enterContext(patch('advisor._now', side_effect=lambda: self.now))
        self.enterContext(patch('advisor.livefeed.fetch_market_bundle', side_effect=self._fake_bundle))
        self.enterContext(patch('schwab.configured', return_value=False))
        self.rt = advisor.DeskAdvisor(self.root / '.state', auto_start=False)
        self.addCleanup(self.rt.close)
        self.rt.refresh()
        self.host = SimpleNamespace(server_port=8768, runtime=self.rt, token='live-token')
        self.host.monitor = server.Monitor()
        self.addCleanup(self.host.monitor.close)
        self.pool = ThreadPoolExecutor(max_workers=1)
        self.addCleanup(self.pool.shutdown)

    def _fake_bundle(self, symbols, **kwargs):
        return _make_bundle(self.now, symbols=tuple(symbols), today_count=6)

    def http(self, path, payload=None, *, status=200):
        body = json.dumps(payload).encode() if payload is not None else None
        hdr = {'Host': '127.0.0.1:8768', 'Sec-Fetch-Site': 'same-origin'}
        if body is not None:
            hdr.update({'Content-Type': 'application/json', 'X-Desk-Token': 'live-token'})
        client, peer = socket.socketpair()
        with client, peer:
            client.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 65536)
            peer.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 65536)
            client.settimeout(5)
            task = self.pool.submit(server.Handler, peer, ('127.0.0.1', 1234), self.host)
            conn = HTTPConnection('127.0.0.1', 8768)
            conn.sock = client
            conn.request('POST' if body is not None else 'GET', path, body, hdr)
            with conn.getresponse() as resp:
                raw = resp.read()
                task.result(timeout=5)
                self.assertEqual(resp.status, status, (path, raw[:320]))
                return json.loads(raw)

    def test_live_desk_config_fill_and_zero_synthetic(self):
        setup = self.http('/api/setup')
        self.assertTrue(setup['liveDesk'])
        self.assertEqual([x['key'] for x in setup['backtestKeys']], ['market', 'live'])

        snap = self.http('/api/live/desk')
        self.assertTrue(snap['ready'])
        self.assertEqual(snap['source'], 'live')
        self.assertEqual(snap['phase'], 'entry_window')
        self.assertEqual(snap['optimal']['symbol'], 'NVDA')
        self.assertGreater(snap['optimal']['sizing']['qty'], 0)
        self.assertTrue(snap['optimal']['liveCheck']['withinLimit'])
        self.assertEqual(len(snap['recentDays']), 5)

        # Reject synthetic source cleanly.
        self.http('/api/live/config', {'source': 'synthetic'}, status=400)

        # Updating NAV & drawdown immediately recalculates optimal shares.
        updated = self.http('/api/live/config', {'nav': 96_000, 'peak': 100_000})
        self.assertAlmostEqual(updated['account']['dd'], 0.04)
        self.assertAlmostEqual(updated['optimal']['sizing']['drawdownScale'], 0.5)

        # Recording a manual fill tracks live P&L and exact stop/target.
        filled = self.http(
            '/api/live/fill',
            {'action': 'record', 'symbol': 'NVDA', 'side': 1, 'qty': 100, 'price': 100.0},
        )
        self.assertEqual(filled['manualFill']['symbol'], 'NVDA')
        self.assertAlmostEqual(filled['manualFill']['stopPrice'], 98.5)
        self.assertAlmostEqual(filled['manualFill']['targetPrice'], 105.0)
        cleared = self.http('/api/live/fill', {'action': 'clear'})
        self.assertIsNone(cleared['manualFill'])

    def test_live_backtest_endpoint_uses_real_panel(self):
        panel = flow.OpeningPanel(self.bundle['history'])
        panel.default_symbols = self.bundle['symbols']
        panel.fingerprint = 'live-test-fp'
        with patch.object(livefeed, 'load_recent_panel', return_value=panel):
            opts = self.http('/api/backtest/options?key=live')
            self.assertTrue(opts['syncable'])
            self.assertEqual(len(opts['days']), 5)
            res = self.http(
                '/api/backtest',
                {
                    'key': 'live',
                    'model': flow.MODEL,
                    'start': opts['days'][0],
                    'end': opts['end'],
                    'config': {'symbols': list(self.bundle['symbols']), 'short': True, 'delay': 1},
                    'stress': False,
                },
            )
            self.assertEqual(res['key'], 'live')
            self.assertEqual(len(res['days']), 5)
