"""HTTP integration over socketpair, without binding a port or contacting a broker."""

import json
import socket
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPConnection
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

import desk
import research
import server
from engine import BARS, WARM, Tape
from runtime import PaperRuntime
from test_engine import panel, trigger


class DeskHTTPTests(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        data = panel('MU', 'NVDA')
        tape = Tape(data)
        tape.fingerprint = 'http-fixture'
        self.start = tape.days[tape.split]
        self.end = tape.days[-1]
        for day in tape.days[WARM:]:
            trigger(data, day, 'MU', volume=3000)
            trigger(data, day, 'NVDA')
        folder = self.root / 'data'
        folder.mkdir()
        (folder / 'manifest.json').write_text(json.dumps({'symbols': tape.symbols}))
        self.mock(patch.object(desk, 'ROOT', self.root))
        self.mock(patch.object(desk, 'DATASETS', {'archive': ('test', folder, 'synthetic')}))
        for module in ('runtime', 'desk', 'research'):
            self.mock(patch(module + '.panel', return_value=tape))
        self.configured = self.mock(patch.object(server.schwab, 'configured', return_value=False))
        self.broker = self.mock(patch.object(server.schwab, 'read_day', side_effect=AssertionError))
        self.addCleanup(desk.individual.cache_clear)
        self.addCleanup(desk.preview.cache_clear)
        rt = PaperRuntime(self.root / '.state')
        self.addCleanup(rt.close)
        self.host = SimpleNamespace(server_port=8765, runtime=rt, token='local-test-token')
        self.host.monitor = server.Monitor()
        self.addCleanup(self.host.monitor.close)
        self.pool = ThreadPoolExecutor(max_workers=1)
        self.addCleanup(self.pool.shutdown)
        self.setup = self.http('/api/setup')
        self.session = self.state()['session']

    def mock(self, p):
        self.addCleanup(p.stop)
        return p.start()

    def http(self, path, payload=None, *, status=200, headers=None):
        # Each request has a new connection. Closing it simulates leaving a tab.
        body = json.dumps(payload).encode() if payload is not None else None
        hdr = {'Host': '127.0.0.1:8765', 'Sec-Fetch-Site': 'same-origin'}
        if body is not None:
            hdr.update({'Content-Type': 'application/json', 'X-Desk-Token': self.setup['token']})
        hdr.update(headers or {})
        client, peer = socket.socketpair()
        with client, peer:
            # The handler may send 413 after reading headers only. A macOS
            # socketpair defaults to 8 KiB, smaller than the rejected test body.
            client.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 65536)
            peer.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 65536)
            client.settimeout(5)
            task = self.pool.submit(server.Handler, peer, ('127.0.0.1', 1234), self.host)
            connection = HTTPConnection('127.0.0.1', 8765)
            connection.sock = client
            connection.request('POST' if body is not None else 'GET', path, body, hdr)
            with connection.getresponse() as response:
                data = response.read()
                task.result(timeout=5)
                self.assertEqual(response.status, status, (path, data[:320]))
                self.assertEqual(response.getheader('Cache-Control'), 'no-store')
                self.assertEqual(response.getheader('X-Frame-Options'), 'DENY')
                self.assertIn('application/json', response.getheader('Content-Type'))
                decoded = json.loads(data)
                if status >= 400:
                    self.assertIn('error', decoded)
                return decoded

    def state(self, query=''):
        return self.http('/api/state' + query)

    def send(self, action, status=200, **kwargs):
        req = dict(action=action, session=self.session, **kwargs)
        result = self.http('/api/paper', req, status=status)
        if status == 200:
            self.assertTrue(result['ok'])
            if action == 'reset':
                self.session = self.state()['session']

    def test_local_origin_token_and_command_validation(self):
        before = self.state()
        for headers in (
            {'Host': 'unrelated.invalid'},
            {'Origin': 'https://unrelated.invalid'},
            {'Sec-Fetch-Site': 'cross-site'},
        ):
            with self.subTest(headers=headers):
                self.http('/api/setup', status=403, headers=headers)
        cmd = dict(action='step', session=self.session)
        for headers in ({'X-Desk-Token': ''}, {'X-Desk-Token': 'stale'}, {'Content-Type': 'text/plain'}):
            with self.subTest(headers=headers):
                self.http('/api/paper', cmd, status=403, headers=headers)
        self.http('/api/paper', [], status=400)
        self.http('/api/paper', {'padding': 'x' * 8200}, status=413)
        self.http('/api/paper?action=play', status=404)
        self.send('not-a-command', status=400)
        self.assertEqual(before, self.state())
        self.send('reset')
        self.assertNotEqual(self.session, cmd['session'])
        self.http('/api/paper', cmd, status=400)
        self.assertEqual(self.state()['index'], 0)

    def test_preview_and_single_stock_study_never_advance_or_reveal_future_bars(self):
        preview = self.state()
        self.assertTrue(preview['preview'])
        self.assertEqual(preview['account'], self.setup['defaults']['capital'])
        self.assertEqual(preview['index'], 0)
        self.assertLess(preview['shownTime'], preview['start'])
        self.assertTrue(preview['events'])
        self.assertTrue(all(row['at'] < self.start for row in preview['events'] + preview['signals']))
        first = self.http('/api/study?symbol=NVDA&day=' + self.end)
        self.assertLess(first['until'], self.start)
        self.assertTrue(first['events'])
        self.assertEqual(preview, self.state())

        self.send('step')
        running = self.state('?symbol=NVDA&day=' + self.end)
        self.assertFalse(running['preview'])
        self.assertEqual(running['index'], 1)
        self.assertEqual(running['clock'], self.start + ' 09:35')
        self.assertEqual(running['events'] + running['signals'], [])
        self.assertEqual(running['days'], [self.start])
        self.assertEqual(running['points'][-1][0], running['clock'])
        self.assertTrue(all(b[0] < running['clock'] for b in running['bars']))
        for path in ('/api/state?symbol=NVDA', '/api/study?symbol=NVDA'):
            pinned = self.http(path + '&day=' + self.start)
            self.assertEqual([b[0] for b in pinned['bars']], [self.start + ' 09:30'])
            self.assertFalse(pinned['events'] or pinned['signals'])
        self.assertEqual(self.state()['index'], 1)

    def test_follow_confirm_exactly_once_and_close_at_next_open(self):
        self.send('reset', config={'symbols': ['MU']}, manual=True)
        self.send('next')
        review = self.state()
        self.assertTrue(review['waiting'])
        self.assertFalse(review['events'])
        signal = review['pending']['signal']
        self.assertEqual(signal, self.start + ' 10:05')
        self.send('accept', signal='stale', status=400)
        self.send('accept', signal=signal)
        self.send('accept', signal=signal, status=400)
        self.assertFalse(self.state()['events'])
        self.send('step')
        opened = self.state('?symbol=NVDA')
        self.assertEqual(opened['symbol'], 'NVDA')
        pos = opened['position']
        self.assertEqual((pos['symbol'], pos['opened']), ('MU', signal))
        self.assertEqual(len(opened['events']), 1)
        entry = opened['events'][0]
        self.assertEqual((entry['at'], entry['qty'], entry['price']), (signal, pos['qty'], pos['entry']))
        self.assertLess(opened['stats']['cash'], opened['account'])
        self.assertAlmostEqual(opened['account'], opened['stats']['cash'] + pos['mark'] * pos['qty'])
        self.send('flatten', symbol='NVDA', opened=signal, status=400)
        self.send('flatten', symbol='MU', opened=signal)
        self.assertEqual(len(self.state()['events']), 1)
        self.send('step')
        closed = self.state()
        self.assertIsNone(closed['position'])
        self.assertEqual([x['action'] for x in closed['events']], ['买入', '卖出'])
        self.assertEqual(closed['events'][-1]['at'], opened['clock'])
        self.assertAlmostEqual(closed['account'], closed['config']['capital'] + closed['events'][-1]['pnl'])

    def test_cursor_only_appends_marks_from_same_session(self):
        self.send('next')
        base = self.state('?period=all')
        cursor = f"?period=all&since={base['version']}&tail={self.session}.{base['index']}"
        self.assertEqual(self.state(cursor), {'unchanged': True})
        self.send('step')
        delta = self.state(cursor)
        self.assertEqual(delta['offset'], len(base['points']))
        self.assertEqual(base['points'] + delta['points'], self.state()['points'])
        self.send('reset')
        preview = self.state(cursor)
        self.assertTrue(preview['preview'])
        self.assertNotIn('offset', preview)
        self.send('next')
        self.assertNotIn('offset', self.state(cursor))

    def test_clock_survives_client_disconnect_and_view_changes(self):
        self.send('speed', speed=40)
        advanced = Event()
        rt = self.host.runtime
        save = rt._save

        def observe_checkpoint():
            save()
            if rt.engine.index >= 8:
                advanced.set()

        # Wait on the real worker checkpoint. No browser reads, timer calls or simulated ticks.
        with patch.object(rt, '_save', observe_checkpoint):
            self.send('play')
            self.assertTrue(advanced.wait(4))
        state = self.state('?symbol=MU')
        self.assertTrue(state['running'])
        self.assertGreaterEqual(state['index'], 8)
        self.assertEqual(state['events'][0]['action'], '买入')
        self.http('/api/study?symbol=NVDA')
        other = self.state('?symbol=NVDA&period=1')
        self.assertEqual(other['session'], state['session'])
        self.assertTrue(other['running'])
        self.assertGreaterEqual(other['index'], state['index'])
        self.send('pause')
        paused = self.state()
        self.assertFalse(paused['running'])
        self.assertEqual(paused['index'], self.state('?period=5')['index'])

    def test_schwab_is_read_only_and_separate_from_replay(self):
        state = self.state()
        request = dict(day=self.start, symbol='MU')
        self.assertFalse(self.setup['broker'])
        self.assertFalse(self.http('/api/schwab/watch', dict(action='status'))['active'])
        self.http('/api/schwab/watch', dict(action='start', symbols=['MU']), status=400)
        self.http('/api/schwab/watch', dict(action='submit'), status=400)
        self.http('/api/schwab/watch', dict(action='status'), headers={'X-Desk-Token': 'bad'}, status=403)
        self.http('/api/schwab/day', request, status=409)
        self.broker.assert_not_called()
        self.configured.return_value = True
        self.broker.side_effect = None
        self.broker.return_value = {'bars': [[self.start + ' 09:30', 100, 101, 99, 100, 1000]], 'fills': []}
        self.assertEqual(self.http('/api/schwab/day', request), self.broker.return_value)
        self.broker.assert_called_once_with('MU', self.start)
        self.broker.side_effect = RuntimeError('secret-test')
        error = self.http('/api/schwab/day', request, status=502)
        self.assertNotIn('secret-test', str(error))
        self.assertEqual(self.broker.call_count, 2, 'no automatic retry')
        self.http('/api/schwab/order', request, status=404)
        self.send('submit', status=400)
        self.assertEqual(state, self.state())

    def test_whitelist_and_report_fingerprint(self):
        before = self.state()
        self.http('/api/study?symbol=SOLX', status=400)
        self.http('/api/import', {'files': {'SOLX': 'invalid'}}, status=400)
        self.send('reset', config={'symbols': ['SOLX']}, status=400)
        self.assertNotIn('SOLX', self.setup['stocks'])
        # A stale UI selection resolves to the actual stock in this account.
        self.assertEqual(self.state('?symbol=SOLX')['symbol'], before['symbol'])
        self.assertEqual(self.state(), before)
        report = research.analyze('archive')
        folder = self.root / 'reports'
        folder.mkdir()
        file = folder / 'archive.json'
        file.write_text(json.dumps(report))
        result = self.http('/api/report?key=archive')
        self.assertEqual(result['scenarios'], report['scenarios'])
        self.assertEqual(len(result['daily']) * BARS, before['total'])
        self.assertEqual(result['approved'], [])
        report['fingerprint'] = 'outdated'
        file.write_text(json.dumps(report))
        self.http('/api/report?key=archive', status=400)
        self.assertEqual(before, self.state())
