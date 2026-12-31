"""Alpha Printer localhost HTTP API. Run python3 server.py --open."""

import argparse
import csv
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import secrets
import os
import sys
from urllib.parse import urlsplit, parse_qsl
import webbrowser
from threading import Lock, Thread
from datetime import datetime
from zoneinfo import ZoneInfo

from engine import ROOT, NAMES, Settings
from marketdata import ET
from runtime import PaperRuntime
from forward import ForwardRuntime
from advisor import DeskAdvisor
import livefeed
import strategies
import opening_flow as flow
import backtests
from dataclasses import asdict
import desk
import schwab
from brokerfeed import Monitor

BROKER_CONTROL = Lock()
BROKER_READ = Lock()


def consumes_quotes(rt):
    if type(rt) is PaperRuntime:
        return False
    if isinstance(rt, DeskAdvisor):
        with rt.lock:
            return rt.source == 'schwab' and rt.auto_refresh
    with rt.lock:
        return rt.source == 'schwab' and (rt.running or rt.waiting)


STATIC = {
    '/': ('index.html', 'text/html'),
    '/lab.js': ('lab.js', 'text/javascript'),
    '/app.js': ('app.js', 'text/javascript'),
    '/charts.js': ('charts.js', 'text/javascript'),
    '/desk.css': ('desk.css', 'text/css'),
    '/mark.svg': ('mark.svg', 'image/svg+xml'),
}
REVIEW = ROOT / 'output/pdf/Alpha-Printer-Strategy-9.pdf'


def prime_research():
    # Cache the default chart without starting or writing to any account.
    try:
        preset = flow.preset()
        opts = backtests.options(preset['key'])
        backtests.run(
            dict(
                key=preset['key'],
                model=preset['model'],
                start=opts['days'][0],
                end=opts['end'],
                config=dict(short=preset['short'], delay=preset['delay'], symbols=opts['defaults']),
                stress=False,
            )
        )
    except Exception as e:
        print('后台预载回测未完成', type(e).__name__, flush=True)


class Handler(BaseHTTPRequestHandler):
    server_version = 'AlphaPrinter/9'
    sys_version = ''

    def setup(self):
        super().setup()
        self.connection.settimeout(20)

    def log_message(self, *args):
        pass  # No request body, portfolio, user agent, or symbol in logs.

    def respond(self, payload, code=200, mime='application/json'):
        raw = (
            payload
            if isinstance(payload, bytes)
            else json.dumps(payload, ensure_ascii=False, separators=(',', ':'), allow_nan=False).encode()
        )
        self.send_response(code)
        self.send_header('Content-Type', mime if mime == 'application/pdf' else mime + '; charset=utf-8')
        self.send_header('Content-Length', str(len(raw)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('X-Frame-Options', 'DENY')
        self.send_header('Referrer-Policy', 'no-referrer')
        self.send_header('Cross-Origin-Resource-Policy', 'same-origin')
        self.send_header(
            'Content-Security-Policy',
            "default-src 'self'; object-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'",
        )
        self.end_headers()
        self.wfile.write(raw)

    def dispatch(self):
        host = self.headers.get('Host', '')
        if (
            host not in (f'127.0.0.1:{self.server.server_port}', f'localhost:{self.server.server_port}')
            or len(self.headers.get_all('Host', [])) != 1
            or self.headers.get('Origin', 'http://' + host) != 'http://' + host
            or self.headers.get('Sec-Fetch-Site', 'none') not in ('same-origin', 'none')
        ):
            return self.respond({'error': '仅接受本机同源访问'}, 403)
        url = urlsplit(self.path)
        path = url.path
        if url.netloc or url.scheme:
            return self.respond({'error': '仅支持相对路径'}, 400)
        query = dict(parse_qsl(url.query, max_num_fields=6))
        rt = self.server.runtime
        token = self.server.token
        if self.command == 'GET':
            if path == '/strategy.pdf' and REVIEW.is_file():
                return self.respond(REVIEW.read_bytes(), mime='application/pdf')
            if path in STATIC:
                name, mime = STATIC[path]
                return self.respond((ROOT / 'terminal' / name).read_bytes(), mime=mime)
            if path == '/api/setup':
                models = {flow.MODEL: flow.NAME}
                legacy = getattr(rt, 'model', None)
                if legacy in flow.FAMILY:
                    models[legacy] = flow.NAMES_BY_MODEL[legacy]
                if legacy in strategies.MODELS:
                    models[legacy] = strategies.MODELS[legacy]
                return self.respond(
                    dict(
                        token=token,
                        research=flow.preset(),
                        review=REVIEW.is_file(),
                        stocks=NAMES,
                        watch=True,
                        models=models,
                        selected=flow.MODEL,
                        defaults=asdict(flow.FlowSettings()),
                        broker=schwab.configured(),
                        today=datetime.now(ET).date().isoformat(),
                        liveDesk=isinstance(rt, DeskAdvisor),
                        backtestKeys=[
                            dict(key=flow.KEY, label='历史十年真实行情 · Alpaca SIP'),
                            dict(key=backtests.LIVE_KEY, label='近期实时真实行情 · 同步至最新收盘日'),
                        ],
                    )
                )
            if path == '/api/live/desk' and isinstance(rt, DeskAdvisor):
                snap = rt.snapshot(
                    query.get('symbol', ''),
                    force_refresh=query.get('refresh') == '1',
                )
                return self.respond(snap)
            if path in ('/api/backtest/options', '/api/backtest/bars'):
                bkey = query.get('key', flow.KEY)
                if bkey not in (flow.KEY, backtests.LIVE_KEY):
                    raise ValueError('行情范围无效')
                if path.endswith('/options'):
                    return self.respond(backtests.options(bkey))
                return self.respond(backtests.bars(bkey, query.get('symbol', ''), query.get('day', '')))
            if path == '/api/state' and isinstance(rt, DeskAdvisor):
                return self.respond({'error': '交易台已升级为实时最优仓位版，请刷新页面'}, 409)
            if path == '/api/state' and isinstance(rt, ForwardRuntime):
                snap = rt.snapshot(query.get('symbol', ''))
                snap['beijing'] = datetime.now(ZoneInfo('Asia/Shanghai')).strftime('%m-%d %H:%M:%S')
                if query.get('since') == str(snap['version']):
                    return self.respond(dict(unchanged=True))
                return self.respond(snap)
            # Compatibility for historical replay harnesses. main() never wires one to the desk.
            if path == '/api/state' and type(rt) is PaperRuntime:
                with rt.lock:
                    version = f'{rt.session}.{rt.revision}'
                    if query.get('since') == version:
                        result = dict(unchanged=True)
                    else:
                        result = desk.snapshot(
                            rt, query.get('symbol', ''), query.get('day', ''), query.get('period')
                        )
                        result['version'] = version
                        # Historical marks are append-only within a single session. Reuse
                        # them on the client without sending 21,450 points on every tick.
                        session, _, cursor = query.get('tail', '').partition('.')
                        if (
                            query.get('period') == 'all'
                            and session == rt.session
                            and cursor.isascii()
                            and cursor.isdigit()
                            and len(cursor) <= 8
                            and 0 < int(cursor) <= result['index']
                            and not result['preview']
                        ):
                            result['offset'] = int(cursor) + 1
                            result['points'] = result['points'][result['offset'] :]
                return self.respond(result)
            if path == '/api/study' and type(rt) is PaperRuntime:
                return self.respond(desk.study(rt, query.get('symbol', ''), query.get('day', '')))
            if path == '/api/report' and type(rt) is PaperRuntime:
                return self.respond(desk.report(query.get('key', 'archive')))
        if self.command == 'POST':
            if not (
                self.headers.get_content_type() == 'application/json'
                and hmac.compare_digest(self.headers.get('X-Desk-Token', '').encode(), token.encode())
                and len(self.headers.get_all('Content-Length', [])) == 1
                and 'Transfer-Encoding' not in self.headers
            ):
                return self.respond({'error': '本地会话已刷新，请重新加载页面'}, 403)
            n = int(self.headers['Content-Length'])
            if not 0 < n <= (34 * 1024 * 1024 if path == '/api/import' else 8192):
                return self.respond({'error': '请求过大或为空'}, 413)
            payload = json.loads(self.rfile.read(n))
            if not isinstance(payload, dict):
                return self.respond({'error': '请发送对象'}, 400)
            if path == '/api/backtest':
                if payload.get('key') not in (flow.KEY, backtests.LIVE_KEY) or payload.get('model') != flow.MODEL:
                    raise ValueError('回测参数无效')
                return self.respond(backtests.run(payload))
            if path == '/api/backtest/sync':
                backtests.sync_live()
                return self.respond(backtests.options(backtests.LIVE_KEY))
            if path == '/api/live/config' and isinstance(rt, DeskAdvisor):
                return self.respond(rt.update_config(payload))
            if path == '/api/live/fill' and isinstance(rt, DeskAdvisor):
                return self.respond(rt.record_fill(payload))
            if path == '/api/live/refresh' and isinstance(rt, DeskAdvisor):
                rt.refresh(force_history=bool(payload.get('history')))
                return self.respond(rt.snapshot(payload.get('symbol', '')))
            if path == '/api/paper':
                if (
                    isinstance(rt, ForwardRuntime)
                    and payload.get('action') == 'reset'
                    and payload.get('model', flow.MODEL) != flow.MODEL
                ):
                    raise ValueError('当前账户只能重设为现行策略')
                if payload.get('action') == 'play' and getattr(rt, 'source', None) == 'schwab':
                    with BROKER_CONTROL:
                        if self.server.monitor.command({'action': 'status'})['active']:
                            return self.respond({'error': '请先停止嘉信成交页的只读跟踪。'}, 409)
                        rt.command(payload)
                else:
                    rt.command(payload)
                return self.respond(dict(ok=True))
            if path == '/api/import' and type(rt) is PaperRuntime:
                return self.respond(desk.add_data(payload.get('files')))
            if path == '/api/schwab/watch':
                if payload.get('action') == 'status':
                    return self.respond(self.server.monitor.command(payload))
                with BROKER_CONTROL:
                    if payload.get('action') == 'start' and consumes_quotes(rt):
                        return self.respond(
                            {'error': '嘉信行情正在驱动前向模拟，不能同时启动独立跟踪。'}, 409
                        )
                    result = self.server.monitor.command(payload)
                return self.respond(result)
            if path == '/api/schwab/day':
                if not schwab.configured():
                    return self.respond({'error': '嘉信未配置，只读查询不可用'}, 409)
                try:
                    with BROKER_CONTROL:
                        if (
                            consumes_quotes(rt)
                            or self.server.monitor.command({'action': 'status'})['active']
                        ):
                            return self.respond(
                                {'error': '请先停止嘉信行情模拟或盘中跟踪再查询历史成交。'}, 409
                            )
                        result = schwab.read_day(payload.get('symbol'), payload.get('day'))
                except Exception:
                    return self.respond(
                        {'error': '嘉信只读查询未完成，请检查授权、代码、交易日与数据权限。'}, 502
                    )
                return self.respond(result)
        self.respond({'error': '没有这个接口'}, 404)

    def do_GET(self):
        try:
            self.dispatch()
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            return
        except (ValueError, csv.Error) as exc:
            self.respond({'error': str(exc)[:240]}, 400)
        except livefeed.LiveFeedError as exc:
            self.respond({'error': str(exc)[:240]}, 502)
        except Exception as exc:
            print('请求失败', type(exc).__name__, file=sys.stderr)
            self.respond({'error': '服务无法完成请求，请检查数据与本地进程'}, 500)

    do_POST = do_GET


def account_directory(root):
    """Keep funded, configured or previously traded paper sessions on their original account."""
    original = root / 'terminal'
    current = root / 'terminal-v5'
    if (current / 'forward.json').exists() or not (original / 'forward.json').exists():
        return current
    state = json.loads((original / 'forward.json').read_bytes())
    account, engine = state['account'], state['engine']
    # A pristine demo that never issued an order can stay intact as a V4 archive.
    demo = asdict(Settings(short=True))
    demo['symbols'] = ['NVDA', 'MU', 'AAPL', 'TSLA']
    untouched = (
        state.get('model') == 'volume15'
        and state.get('source') == 'synthetic'
        and state.get('config') == demo
        and state.get('speed') == 1
        and not any(account.get(k) for k in ('signals', 'events', 'rejections', 'blocked', 'deferred'))
        and not any(
            engine.get(k)
            for k in ('pending', 'position', 'exit_next', 'manual', 'halted', 'daily_halt', 'frozen')
        )
        and account.get('count', 6) < 6
        and engine.get('nav') == demo['capital']
    )
    return current if untouched else original


def main():
    # Darwin stat()s the system zone on each strftime if TZ is unset. All
    # exchange times are explicitly zoned. This variable is process-local.
    if sys.platform == 'darwin':
        os.environ.setdefault('TZ', 'UTC0')
    parser = argparse.ArgumentParser()
    parser.add_argument('--port', type=int, default=8767, choices=range(1024, 65536), metavar='PORT')
    parser.add_argument('--open', action='store_true')
    args = parser.parse_args()
    with ThreadingHTTPServer(('127.0.0.1', args.port), Handler) as server:
        server.token = secrets.token_urlsafe(32)
        print('正在连接实时美股行情与跟单仓位引擎…', flush=True)
        server.runtime = DeskAdvisor(account_directory(ROOT / '.state'), broker_lock=BROKER_READ)
        server.monitor = Monitor()
        try:
            url = f'http://127.0.0.1:{server.server_port}/'
            print(
                'Alpha Printer  '
                + url
                + '\n保持此进程运行。按 Ctrl+C 保存并停止服务。',
                flush=True,
            )
            if args.open and not any(k.startswith('SCHWAB_') for k in os.environ):
                webbrowser.open(url)
            Thread(target=prime_research, daemon=True, name='research-warmup').start()
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            server.runtime.close()
            server.monitor.close()


if __name__ == '__main__':
    try:
        main()
    except (ValueError, OSError) as exc:
        sys.exit(f'启动失败 · {exc}')
