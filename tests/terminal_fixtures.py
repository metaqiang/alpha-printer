"""Emit offline HTTP fixtures for check_terminal.js (real-time live desk + real-data backtest)."""

from contextlib import closing
from datetime import date, datetime, timedelta
from io import BytesIO
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import urlencode

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import advisor
import backtests
from engine import BARS
import livefeed
from marketdata import BAR, ET
import opening_flow as flow
import server


class LocalRequest(server.Handler):
    """Use the production HTTP handler with two in-memory streams."""

    def setup(self):
        self.rfile, self.wfile = self.request

    def finish(self):
        pass


def _bars_for_day(day: date, *, open_px=100.0, side=1, first_range=0.014, vol=100_000, hit_target=False):
    start = datetime(day.year, day.month, day.day, 9, 30, tzinfo=ET)
    rows = []
    for i in range(BARS):
        if i < 6:
            o = open_px + side * 0.20 * i
            c = open_px + side * 0.20 * (i + 1)
            hi = max(o, c) + (open_px * first_range if i == 0 else 0.05)
            lo = min(o, c) - (0.0 if i == 0 else 0.05)
            v = vol
        else:
            o = open_px + side * 1.20
            c = o + (side * 5.8 if hit_target and i == 10 else 0.05 * side)
            hi = max(o, c) + (6.0 if hit_target and side > 0 and i == 10 else 0.05)
            lo = min(o, c) - (6.0 if hit_target and side < 0 and i == 10 else 0.05)
            v = 90_000
        rows.append((start + i * BAR, o, hi, lo, c, float(v)))
    return rows


def _bundle(now: datetime, symbols, *, trigger_sym='NVDA', today_count=6):
    prior25 = livefeed.recent_full_days(now.date(), 25)
    history = {s: {} for s in symbols}
    for idx, d in enumerate(prior25):
        for s in symbols:
            hit_hist = idx == len(prior25) - 2 and s == 'NVDA'
            history[s][d.isoformat()] = _bars_for_day(
                d,
                open_px=140.0 if s == 'NVDA' else 200.0,
                side=1,
                first_range=0.015 if hit_hist else 0.005,
                vol=180_000 if hit_hist else 100_000,
                hit_target=hit_hist,
            )
    today_bars = {}
    quotes = {}
    for s in symbols:
        is_hit = s == trigger_sym
        base_px = 140.0 if s == 'NVDA' else 200.0
        full_today = _bars_for_day(
            now.date(),
            open_px=base_px,
            side=1,
            first_range=0.016 if is_hit else 0.005,
            vol=190_000 if is_hit else 90_000,
            hit_target=is_hit,
        )
        today_bars[s] = full_today[:today_count]
        px = today_bars[s][-1][4] if today_bars[s] else base_px
        quotes[s] = dict(
            symbol=s,
            price=px,
            open=base_px,
            previousClose=base_px,
            change=px - base_px,
            changePct=px / base_px - 1.0,
            volume=2_000_000.0,
            marketState='REG_MKT',
            quoteTime=now.strftime('%Y-%m-%d %H:%M:%S'),
            exchange='NASDAQ',
            source='CNBC 实时美股行情',
        )
    return dict(
        fetchedAt=now.strftime('%Y-%m-%d %H:%M:%S'),
        today=now.date().isoformat(),
        todayIsFullDay=True,
        todayComplete=False,
        symbols=tuple(symbols),
        quotes=quotes,
        history=history,
        commonPriorDays=[d.isoformat() for d in prior25],
        todayBars=today_bars,
        formingBars={s: None for s in symbols},
        source='CNBC 实时美股行情',
    )


def fixtures(root: Path):
    now = datetime(2026, 12, 30, 10, 2, 0, tzinfo=ET)
    mode = {'trigger': 'NVDA'}

    def fake_bundle(symbols, **kwargs):
        return _bundle(now, tuple(symbols), trigger_sym=mode['trigger'], today_count=6)

    live_panel_bundle = _bundle(now, flow.DEFAULT, trigger_sym='NVDA', today_count=6)
    live_panel = flow.OpeningPanel(live_panel_bundle['history'])
    live_panel.default_symbols = flow.DEFAULT
    live_panel.fingerprint = 'offline-live-panel'

    with (
        patch('advisor._now', side_effect=lambda: now),
        patch('advisor.livefeed.fetch_market_bundle', side_effect=fake_bundle),
        patch('livefeed.load_recent_panel', return_value=live_panel),
        patch('schwab.configured', return_value=False),
        closing(advisor.DeskAdvisor(root, auto_start=False)) as rt,
    ):
        rt.refresh()
        app = SimpleNamespace(runtime=rt, token='offline', server_port=8766)

        def send(path, params=None, expected=200):
            method = 'GET' if params is None else 'POST'
            body = b'' if params is None else json.dumps(params).encode()
            headers = (
                f'{method} /api/{path} HTTP/1.0\r\nHost: 127.0.0.1:{app.server_port}\r\n'
                f'Content-Type: application/json\r\nX-Desk-Token: {app.token}\r\n'
                f'Content-Length: {len(body)}\r\n\r\n'
            )
            output = BytesIO()
            LocalRequest((BytesIO(headers.encode() + body), output), ('127.0.0.1', 1), app)
            status, data = output.getvalue().split(b'\r\n\r\n', 1)
            assert int(status.split()[1]) == expected, (status, data[:300])
            return json.loads(data)

        setup = send('setup')
        states = {}

        def snap(tag):
            states[tag] = {s: send('live/desk?symbol=' + s) for s in ('', *rt.cfg.symbols)}

        snap('signal')
        send('live/config', {'nav': 96000, 'peak': 100000, 'dailyOpenNav': 96000, 'config': {**rt.snapshot()['config'], 'capital': 96000, 'risk': 0.9, 'short': True}})
        snap('drawdown')
        send('live/fill', {'action': 'record', 'symbol': 'NVDA', 'side': 1, 'qty': 100, 'price': 141.2})
        snap('filled')
        send('live/fill', {'action': 'clear'})
        mode['trigger'] = None
        rt.refresh()
        snap('cash')

        live_options = send('backtest/options?key=live')
        live_run_params = dict(
            key='live',
            model=flow.MODEL,
            start=live_options['days'][0],
            end=live_options['end'],
            stress=False,
            config=dict(
                capital=50000,
                slip=3,
                risk=0.9,
                commission=0,
                delay=1,
                borrow=5,
                short=True,
                symbols=list(flow.DEFAULT),
            ),
        )
        live_run = send('backtest', live_run_params)

        out = dict(
            setup=setup,
            states=states,
            liveOptions=live_options,
            liveRun=dict(params=live_run_params, data=live_run),
        )
        if (flow.DIRECTORY / 'manifest.json').is_file():
            options = send('backtest/options?key=market')
            market_params = dict(
                key='market',
                model=flow.MODEL,
                start=options['days'][0],
                end=options['end'],
                stress=False,
                config=dict(
                    capital=50000,
                    slip=3,
                    risk=0.9,
                    commission=0,
                    delay=1,
                    borrow=5,
                    short=True,
                    symbols=list(flow.DEFAULT),
                ),
            )
            market_run = send('backtest', market_params)
            trade = market_run['trades'][-1]
            key = dict(key='market', symbol=trade['symbol'], day=trade['opened'][:10])
            bars = send('backtest/bars?' + urlencode(key))
            out.update(
                options=options,
                marketRun=dict(params=market_params, data=market_run),
                key=key,
                bars=bars,
            )
        return out


if __name__ == '__main__':
    with TemporaryDirectory() as folder:
        json.dump(
            fixtures(Path(folder)), sys.stdout, ensure_ascii=False, allow_nan=False, separators=(',', ':')
        )
