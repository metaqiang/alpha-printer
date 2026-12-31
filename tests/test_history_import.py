"""Offline checks for the immutable five-year importer. No provider credentials."""

from datetime import date, datetime, time, timezone
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import history_import as h
from engine import Tape


def bars(day):
    start = datetime.combine(date.fromisoformat(day), time(9, 30), h.md.ET)
    return [
        dict(
            t=(start + h.md.BAR * i).astimezone(timezone.utc).isoformat(),
            o=100,
            h=102,
            l=99,
            c=101,
            v=500 + i,
        )
        for i in range(78)
    ]


class HistoryImportTests(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.dest = self.root / 'snapshot'
        self.start, self.end = date(2025, 3, 3), date(2025, 3, 31)
        self.warm, self.expected = h._calendar(self.start, self.end)
        self.days = self.warm + self.expected

    def local(self, symbol, rows):
        path = self.root / (symbol + '.csv')
        path.write_text(
            ','.join(h.md.FIELDS)
            + '\n'
            + '\n'.join(','.join(str(r[k]) for k in 'tohlcv') for r in rows)
            + '\n'
        )
        return path

    def create(self, **kwargs):
        return h.create_history(start=self.start, end=self.end, directory=self.dest, **kwargs)

    def test_date_bounds_leap_calendar_and_unknown(self):
        self.assertEqual(h._five_year_start(date(2024, 2, 29)), date(2019, 3, 1))
        self.assertEqual(h._five_year_start(date(2025, 3, 1)), date(2020, 3, 2))
        self.assertFalse(h._full(date(2021, 11, 26)))
        self.assertFalse(h._full(date(2022, 6, 20)))
        self.assertFalse(h._full(date(2025, 1, 9)))
        with self.assertRaises(ValueError):
            h._full(date(2019, 1, 1))
        with self.assertRaises(ValueError):
            h._calendar(self.end, self.start)

    def test_coverage_gap_missing_across_panel_and_warmup(self):
        rows = [r for d in self.days if d != '2025-03-10' for r in bars(d)]
        a = self.local('AAPL', rows)
        b = self.local('MU', rows[78:])  # also short one warmup day
        with self.assertRaisesRegex(ValueError, '预热后缺少'):
            self.create(csv_paths=[a, b], require_complete=True)
        self.assertFalse(self.dest.exists())
        result = self.create(csv_paths=[a, b])
        self.assertFalse(result['complete'])
        self.assertEqual(result['missing_research'], ['2025-03-03', '2025-03-10'])
        self.assertEqual(result['missing_by_symbol']['AAPL'], ['2025-03-10'])
        manifest = json.loads((self.dest / 'manifest.json').read_text())
        report = (self.dest / 'coverage.json').read_bytes()
        self.assertEqual(h.sha256(report).hexdigest(), manifest['coverage_sha256'])
        self.assertEqual(json.loads(report), result)
        tape = Tape.load(self.dest)
        self.assertEqual(tape.days[h.WARM], result['research_first'])
        self.assertEqual(len(tape.days[h.WARM :]), result['research_sessions'])

    def test_custom_complete_tape_is_runnable_without_any_fixed_snapshot(self):
        import backtests
        import opening_flow as flow
        source = self.local('MU', [r for d in self.days for r in bars(d)])
        self.create(csv_paths=[source], require_complete=True)
        with patch.object(flow, 'DIRECTORY', self.dest):
            # Bypass the process-wide cache for the isolated temporary input.
            local = flow._load.__wrapped__()
            with patch.object(flow, 'panel', return_value=local):
                opts = backtests.options(flow.KEY)
                self.assertFalse(opts['published'])
                self.assertEqual(opts['defaults'], ['MU'])
                result = backtests.run({'key': flow.KEY, 'stress': False})
                self.assertEqual(result['config']['symbols'], ['MU'])
                self.assertEqual(result['stats']['days'], len(self.expected))
                self.assertFalse(result['trades'])
            with (self.dest / 'MU.csv').open('a') as csv:
                csv.write('unexpected')
            with self.assertRaisesRegex(ValueError, '校验失败'):
                flow._load.__wrapped__()

    def test_exclude_duplicates_misalignment_bad_ohlcv(self):
        rows = []
        for day in self.days:
            current = bars(day)
            if day == self.expected[0]:
                current.append(current[0])
            elif day == self.expected[1]:
                current[0]['t'] = current[0]['t'].replace(':30:00', ':31:00')
            elif day == self.expected[2]:
                current[3]['v'] = 0
            elif day == self.expected[3]:
                current[7]['o'] = 500
            elif day == self.expected[4]:
                del current[-1]
            elif day == self.expected[5]:
                current[1]['h'] = float('nan')
            rows.extend(current)
        result = self.create(csv_paths=[self.local('NVDA', reversed(rows))])
        self.assertEqual(result['missing_research'], self.expected[:6])
        self.assertEqual(len(h.md.check(self.dest)['NVDA']['excluded_days']), 6)

    def test_invalid_files_fail_without_overwrite(self):
        bad = self.local('TSLA', [dict(bars(self.days[0])[0], t='2025-03-04T09:30:00')])
        for names in ([bad], [bad, bad], [self.root / 'BTC.csv']):
            with self.assertRaises(ValueError):
                self.create(csv_paths=names)
            self.assertFalse(self.dest.exists())
        self.dest.mkdir()
        sentinel = self.dest / 'manifest.json'
        sentinel.write_text('original')
        with self.assertRaisesRegex(ValueError, '目录已存在'):
            self.create(csv_paths=[bad])
        self.assertEqual(sentinel.read_text(), 'original')

    def test_provider_pagination_and_dst(self):
        api_rows = [r for d in self.days for r in bars(d)]
        pages = [
            {'bars': {'GOOG': api_rows}, 'next_page_token': 'next/page+'},
            {'bars': {'TSLA': api_rows}, 'next_page_token': None},
        ]
        env = {'APCA_API_KEY_ID': 'mock-id', 'APCA_API_SECRET_KEY': 'never-written'}
        with patch.object(h.os, 'environ', env), patch.object(h, 'sleep'), patch.object(
            h, '_page', side_effect=pages
        ) as call:
            result = self.create(alpaca=['GOOG', 'TSLA'], require_complete=True)
        self.assertTrue(result['complete'])
        queries = []
        for invocation in call.call_args_list:
            req = invocation.args[0]
            url = urlsplit(req.full_url)
            self.assertEqual(req.get_method(), 'GET')
            self.assertEqual(
                (url.scheme, url.netloc, url.path), ('https', 'data.alpaca.markets', '/v2/stocks/bars')
            )
            self.assertNotIn('never-written', req.full_url)
            self.assertEqual(req.get_header('Apca-api-secret-key'), 'never-written')
            queries.append(parse_qs(url.query))
        self.assertEqual(len(queries), 2)
        self.assertNotIn('page_token', queries[0])
        self.assertEqual(queries[1]['page_token'], ['next/page+'])
        self.assertEqual(queries[0]['timeframe'], ['5Min'])
        self.assertEqual(queries[0]['adjustment'], ['raw'])
        self.assertTrue(queries[0]['start'][0].endswith('T09:30:00-05:00'))
        self.assertTrue(queries[0]['end'][0].endswith('T15:55:00-04:00'))
        self.assertTrue(all(b'never-written' not in p.read_bytes() for p in self.dest.iterdir()))

    def test_provider_wrong_symbol_repeating_token_and_missing_auth(self):
        with patch.object(h.os, 'environ', {}), patch.object(h, '_page') as page:
            with self.assertRaisesRegex(ValueError, 'APCA_API_KEY_ID'):
                self.create(alpaca=['MU'])
            page.assert_not_called()
        env = {'APCA_API_KEY_ID': 'id', 'APCA_API_SECRET_KEY': 'secret'}
        for bad in ({'bars': {'NVDA': []}}, {'bars': {'MU': [{}]}}, {'bars': {}, 'next_page_token': 'x'}):
            with patch.object(h.os, 'environ', env), patch.object(h, 'sleep'), patch.object(
                h, '_page', return_value=bad
            ):
                with self.assertRaises(ValueError):
                    self.create(alpaca=['MU'])
                self.assertFalse(self.dest.exists())
