"""Immutable, audited US-equity research panels from authorized 5-minute data.

Example: python3 history_import.py --csv AAPL.csv GOOG.csv QCOM.csv TSLA.csv
See docs/import5y.md for the read-only Alpaca option. No network on import.
"""

import argparse
import csv
from contextlib import ExitStack
from datetime import date, datetime, time, timedelta
from hashlib import sha256
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from time import sleep
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener

import marketdata as md
from engine import BARS, NAMES, WARM


DEST = md.DATA / 'fiveyear'
BARS_URL = 'https://data.alpaca.markets/v2/stocks/bars'
# NYSE full-day research calendar. Early closes are excluded consistently
# with backtests._NON_FULL. No network or exchange-open decisions here.
NON_FULL = {
    2020: '0101 0120 0217 0410 0525 0703 0907 1126 1127 1224 1225'.split(),
    2021: '0101 0118 0215 0402 0531 0705 0906 1125 1126 1224'.split(),
    2022: '0117 0221 0415 0530 0620 0704 0905 1124 1125 1226'.split(),
    2023: '0102 0116 0220 0407 0529 0619 0703 0704 0904 1123 1124 1225'.split(),
    **md.NON_FULL_DAYS,
}
DAY = timedelta(days=1)


def _full(d):
    if d.year not in NON_FULL:
        raise ValueError(f'{d.year} 年未收录交易日历，请先补充交易所公告')
    return d.weekday() < 5 and d.strftime('%m%d') not in NON_FULL[d.year]


def _latest():
    now = datetime.now(md.ET)
    # Includes a buffer for market data plans with a delay.
    d = now.date() if now.time() >= time(16, 15) else now.date() - DAY
    while not _full(d):
        d -= DAY
    return d


def _five_year_start(end):
    try:
        anniversary = end.replace(year=end.year - 5)
    except ValueError:  # 29 February
        anniversary = end.replace(year=end.year - 5, day=28)
    return anniversary + DAY


def _calendar(start, end):
    if start > end or end > _latest():
        raise ValueError('起止日期颠倒，或截止日超过最近可用的完整交易日')
    expected = []
    d = start
    while d <= end:
        if _full(d):
            expected.append(d.isoformat())
        d += DAY
    if not expected:
        raise ValueError('区间中没有完整交易日')
    warm = []
    d = start - DAY
    while len(warm) < WARM and d.year in NON_FULL:
        if _full(d):
            warm.append(d.isoformat())
        d -= DAY
    return warm[::-1], expected


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def _page(req):
    for attempt in range(4):
        try:
            with build_opener(_NoRedirect()).open(req, timeout=45) as response:
                raw = response.read(8 * 1024 * 1024 + 1)
            if len(raw) > 8 * 1024 * 1024:
                raise ValueError('行情返回过大')
            return json.loads(raw)
        except HTTPError as exc:
            code = exc.code
            exc.close()
            if code not in (429, 500, 502, 503, 504) or attempt == 3:
                raise ValueError(f'Alpaca 行情请求失败，HTTP {code}。请核对权限和参数') from None
            sleep(60 if code == 429 else 2**attempt)
        except (TimeoutError, URLError, OSError):
            if attempt == 3:
                raise ValueError('Alpaca 行情读取失败，请检查网络后重试') from None
            sleep(2**attempt)


def _download(symbols, first, last, folder, feed, adjustment):
    # Only explicitly requested network runs read these variables.
    headers = {
        'APCA-API-KEY-ID': os.environ.get('APCA_API_KEY_ID', ''),
        'APCA-API-SECRET-KEY': os.environ.get('APCA_API_SECRET_KEY', ''),
    }
    if not all(
        v and v.isascii() and v.isprintable() and not any(c.isspace() for c in v) for v in headers.values()
    ):
        raise ValueError('请在本机设置 APCA_API_KEY_ID 和 APCA_API_SECRET_KEY')
    params = dict(
        symbols=','.join(symbols),
        timeframe='5Min',
        feed=feed,
        sort='asc',
        adjustment=adjustment,
        limit=10000,
        asof=last,
        start=datetime.combine(date.fromisoformat(first), time(9, 30), md.ET).isoformat(),
        end=datetime.combine(date.fromisoformat(last), time(15, 55), md.ET).isoformat(),
    )
    seen = set()
    files = {s: folder / f'{s}.csv' for s in symbols}
    with ExitStack() as stack:
        writers = {}
        for symbol, path in files.items():
            stream = stack.enter_context(path.open('x', newline='', encoding='utf-8'))
            writers[symbol] = csv.writer(stream, lineterminator='\n')
            writers[symbol].writerow(md.FIELDS)
        while True:
            request = Request(BARS_URL + '?' + urlencode(params), headers=headers)
            page = _page(request)
            if not isinstance(page, dict) or not isinstance(page.get('bars'), dict):
                raise ValueError('行情响应缺少 bars')
            for symbol, bars in page['bars'].items():
                if symbol not in writers or not isinstance(bars, list):
                    raise ValueError('返回了未请求的股票或无效行情列表')
                for row in bars:
                    if (
                        not isinstance(row, dict)
                        or not isinstance(row.get('t'), str)
                        or any(type(row.get(k)) not in (int, float) for k in 'ohlcv')
                    ):
                        raise ValueError('行情缺少有效的时间、价格或成交量字段')
                    writers[symbol].writerow([row[k] for k in 'tohlcv'])
            token = page.get('next_page_token')
            if token is None:
                break
            if not isinstance(token, str) or not token or token in seen:
                raise ValueError('无效或重复的行情分页标记')
            seen.add(token)
            params['page_token'] = token
            sleep(0.35)
    return files


def _dump(obj):
    return (json.dumps(obj, sort_keys=True, ensure_ascii=False, indent=2, allow_nan=False) + '\n').encode()


def _normalize(path, symbol, stage, scope, source):
    sessions, origin = md._analyze(path.read_bytes(), symbol)
    if not sessions:
        raise ValueError(f'{symbol} 无有效完整交易日')
    excluded = {k: v for k, v in origin['excluded_days'].items() if scope[0] <= k <= scope[-1]}
    valid = {}
    for key, rows in sessions.items():
        if not scope[0] <= key <= scope[-1]:
            continue
        if not _full(date.fromisoformat(key)):
            excluded[key] = '非完整交易日'
        elif any(r[5] == 0 for r in rows):
            excluded[key] = '存在无成交量的五分钟线'
        else:
            valid[key] = rows
    if not valid:
        raise ValueError(f'{symbol} 在请求范围内无可用完整交易日')
    # Hash the original source separately from the exact CSV used for simulation.
    raw = md._encode(valid)
    (stage / f'{symbol}.csv').write_bytes(raw)
    values = list(valid.values())
    info = dict(
        source=source,
        source_sha256=origin['source_sha256'],
        sha256=sha256(raw).hexdigest(),
        first=next(iter(valid)),
        last=next(reversed(valid)),
        rows=BARS * len(valid),
        days=len(valid),
        excluded_days=excluded,
        ignored_extended_bars=origin['ignored_extended_bars'],
        fractional_volume_bars=sum(not r[5].is_integer() for bars in values for r in bars),
        zero_volume_bars=0,
        flat_overnight_opens=sum(a[-1][4] == b[0][1] for a, b in zip(values, values[1:])),
    )
    return set(valid), info


def create_history(
    *,
    csv_paths=(),
    alpaca=(),
    start=None,
    end=None,
    directory=DEST,
    feed='sip',
    adjustment='raw',
    source='本地授权 CSV',
    require_complete=False,
):
    """Publish one immutable snapshot after validating every stock and its joint coverage."""
    dest = Path(directory)
    if os.path.lexists(dest):
        raise ValueError('目标目录已存在，请选择新目录以保留原数据及其报告')
    if bool(csv_paths) == bool(alpaca):
        raise ValueError('请指定本地 CSV 或 Alpaca 股票列表')
    if feed not in ('sip', 'iex') or adjustment not in ('raw', 'split'):
        raise ValueError('不支持的市场或复权方式')
    paths = [Path(p) for p in csv_paths]
    symbols = [s.strip().upper() for s in (alpaca or [p.stem for p in paths])]
    if len(set(symbols)) != len(symbols) or not all(s in NAMES for s in symbols):
        raise ValueError('请勿重复指定代码，仅支持项目白名单内的美股普通股')
    end = end or _latest()
    start = start or _five_year_start(end)
    warm, expected = _calendar(start, end)
    scope = warm + expected
    dest.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=dest.parent) as tmp:
        folder = Path(tmp)
        stage = folder / 'panel'
        stage.mkdir(mode=0o700)
        if alpaca:
            source = f'Alpaca /v2/stocks/bars · {feed} · {adjustment} · 5Min · asof {expected[-1]}'
            files = _download(symbols, scope[0], scope[-1], folder, feed, adjustment)
        else:
            files = dict(zip(symbols, paths))
        manifest = md._manifest(stage)
        manifest['limitations'] = [
            '只保留 78 根齐全且成交量为正的常规交易日，未补缺。剔除整日、选股及复权可能引入偏差。',
            '日期按纽约时间，以 K 线开始时刻标注。完整日历仅覆盖 2020 至 2028 年。',
            '需核实证券身份、拆股、复权和行情授权。历史覆盖不构成未来盈利保证。',
        ]
        if alpaca and feed == 'iex':
            manifest['limitations'].append('IEX 为单一交易所，不代表全市场成交量。')
        common, missing = set(scope), {}
        for symbol, path in files.items():
            days, entry = _normalize(path, symbol, stage, scope, source)
            manifest['symbols'][symbol] = entry
            common.intersection_update(days)
            missing[symbol] = sorted(set(expected) - days)
        if len(common) < WARM + 5:
            raise ValueError(f'仅 {len(common)} 个共同完整交易日，至少需要 {WARM+5} 天')
        all_days = sorted(common)
        research_days = all_days[WARM:]
        missing_research = sorted(set(expected) - set(research_days))
        coverage = dict(
            requested_start=start.isoformat(),
            requested_end=end.isoformat(),
            expected_sessions=len(expected),
            common_first=all_days[0],
            common_last=all_days[-1],
            common_sessions=len(common),
            warmup_sessions=WARM,
            research_first=research_days[0],
            research_last=research_days[-1],
            research_sessions=len(research_days),
            research_ratio=len(research_days) / len(expected),
            missing_research=missing_research,
            missing_by_symbol=missing,
            complete=not missing_research,
            symbols=symbols,
            source=source,
        )
        if require_complete and missing_research:
            raise ValueError(f'预热后缺少 {len(missing_research)} 个共同交易日，未发布')
        report = _dump(coverage)
        manifest['coverage'] = {
            k: v for k, v in coverage.items() if k not in ('missing_research', 'missing_by_symbol')
        }
        manifest['coverage_sha256'] = sha256(report).hexdigest()
        (stage / 'coverage.json').write_bytes(report)
        (stage / 'manifest.json').write_bytes(_dump(manifest))
        md.check(stage)
        if os.path.lexists(dest):
            raise ValueError('目标目录已被创建，未覆盖任何数据')
        stage.rename(dest)
    return coverage


def main():
    parser = argparse.ArgumentParser(
        description='创建美股五分钟历史研究快照，默认申请近五年及 20 个预热交易日'
    )
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument('--csv', nargs='+', metavar='FILE', help='带时区的起点标记，每只股票一份，如 MU.csv')
    group.add_argument('--alpaca', nargs='+', metavar='SYMBOL', help='读取已授权的 Alpaca 历史行情')
    parser.add_argument('--start', type=date.fromisoformat, help='研究起点 YYYY-MM-DD，含当天')
    parser.add_argument('--end', type=date.fromisoformat, help='截止日期 YYYY-MM-DD，含当天')
    parser.add_argument('--directory', type=Path, default=DEST)
    parser.add_argument('--source', default='本地授权 CSV', help='本地 CSV 的来源和版本，不要填写凭据')
    parser.add_argument('--feed', choices=('sip', 'iex'), default='sip')
    parser.add_argument('--adjustment', choices=('raw', 'split'), default='raw')
    parser.add_argument('--require-complete', action='store_true', help='预热后任何缺日都拒绝发布')
    a = parser.parse_args()
    try:
        result = create_history(
            csv_paths=a.csv,
            alpaca=a.alpaca,
            start=a.start,
            end=a.end,
            directory=a.directory,
            source=a.source,
            feed=a.feed,
            adjustment=a.adjustment,
            require_complete=a.require_complete,
        )
    except (ValueError, csv.Error, OSError) as exc:
        parser.error(str(exc))
    print(f"请求区间 {result['requested_start']} 至 {result['requested_end']}")
    print(
        f"实际可回测 {result['research_first']} 至 {result['research_last']}，"
        f"{result['research_sessions']} / {result['expected_sessions']} 个完整交易日，"
        f"覆盖率 {result['research_ratio']:.2%}"
    )
    if not result['complete']:
        print('覆盖不完整，详见 coverage.json 中的缺失日期及各股明细。')
    print(f'已创建 {a.directory}')


if __name__ == '__main__':
    main()
