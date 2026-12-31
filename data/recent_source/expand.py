"""Rebuild the V5 13-stock panel from licensed copies of the fixed 1m files.

Run from the project root with pandas and pyarrow installed:
    python3 data/recent_source/expand.py /path/to/us_min /path/to/new-output

The source contains MANIFEST_1m.csv and <symbol>.parquet files, directly
or under 1m/. No network or account access. Output includes info.json and
one CSV per passing stock. Only the observed minutes are aggregated.
"""

from __future__ import annotations

import argparse
import csv
from datetime import date, datetime, time
import hashlib
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from engine import BARS, NAMES, WARM
from history_import import _calendar
from marketdata import BAR, ET, FIELDS

VERSION = '79458172fb5190d72ab539e658e428c6810772f7'
BASE = f'https://huggingface.co/datasets/Liangzhi-Li/quant-papers-vs-baselines-data/tree/{VERSION}/r3_data/us_min'
MANIFEST_SHA256 = '59a2bbb26fa65499a70efcb3370dca765bd0dbb61c07a381113ae345eca0d38a'
# Snapshot of the app whitelist intersected with the source catalog,
# keeping GOOG only for Alphabet. Future whitelist additions do not change V5.
CANDIDATES = tuple(
    'AAPL AMAT AMD AMZN AVGO COST GOOG INTC META MSFT MU NFLX NVDA PLTR QCOM TSLA WMT'.split()
)
REFERENCE = ROOT / 'data' / 'recent' / 'AAPL.csv'
START, END = date(2021, 10, 1), date(2026, 9, 30)
PRICES = ['open', 'high', 'low', 'close']


def _reference(reference):
    warm, research = _calendar(START, END)
    if (len(warm), len(research), WARM, BARS) != (20, 1244, 20, 78):
        raise ValueError('Unexpected exchange calendar or bar conventions')
    stamps = []
    for day in warm + research:
        start = datetime.combine(date.fromisoformat(day), time(9, 30), ET)
        stamps.extend((start + i * BAR).isoformat() for i in range(BARS))
    if reference is not None:
        with reference.open(encoding='utf-8-sig', newline='') as f:
            if [r['timestamp'] for r in csv.DictReader(f)] != stamps:
                raise ValueError('V5 calendar does not match the reference timestamps')
    return stamps, pd.DatetimeIndex(pd.to_datetime(stamps, utc=True))


def _write_csv(path, stamps, bars):
    # Match aggregate.py's 9 significant digits and marketdata._encode's
    # normalized representation. OHLC are actual trades, never imputed.
    with path.open('x', encoding='utf-8', newline='') as f:
        writer = csv.writer(f, lineterminator='\n')
        writer.writerow(FIELDS)
        for stamp, (o, h, low, c, volume) in zip(
            stamps, bars.itertuples(index=False, name=None), strict=True
        ):
            prices = [float('%.9g' % price) for price in (o, h, low, c)]
            writer.writerow([stamp, *prices, float(volume)])
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _convert(source, output, row, stamps, index):
    symbol = row['id']
    name = symbol + '.parquet'
    path = source / name
    if not path.is_file():
        path = source / '1m' / name
    raw = path.read_bytes()
    if len(raw) != int(row['bytes']) or hashlib.md5(raw, usedforsecurity=False).hexdigest() != row['md5']:
        raise ValueError(f'{name}: input bytes differ from the fixed snapshot')
    digest = hashlib.sha256(raw).hexdigest()
    del raw

    df = pd.read_parquet(path, columns=['ts', *PRICES, 'volume', 'session'])
    if (
        len(df) != int(row['rows'])
        or df.ts.dt.tz is None
        or df.ts.isna().any()
        or not df.ts.is_monotonic_increasing
        or df.ts.duplicated().any()
    ):
        raise ValueError(f'{name}: unexpected row count, timezone, duplicate or unordered timestamps')
    tx = df.ts.dt.tz_convert('UTC')
    # Map in UTC to keep the same exchange wall-clock session across DST.
    valid = (df.session == 'rth') & tx.dt.floor('5min').isin(index)
    data = df.loc[valid, [*PRICES, 'volume']].copy()
    data.index = pd.DatetimeIndex(tx[valid])
    del df, tx
    if data.empty or not data.index.equals(data.index.floor('min')):
        raise ValueError(f'{name}: no regular minutes or misaligned timestamps')
    if (
        not np.isfinite(data.to_numpy()).all()
        or (data.volume <= 0).any()
        or (data.low <= 0).any()
        or (data.low > data.open).any()
        or (data.low > data.close).any()
        or (data.high < data.open).any()
        or (data.high < data.close).any()
    ):
        raise ValueError(f'{name}: invalid minute OHLCV')

    grouped = data.groupby(data.index.floor('5min'), sort=True)
    counts = grouped.size()
    bars = grouped.agg(dict(open='first', high='max', low='min', close='last', volume='sum'))
    if int(bars.volume.sum()) != int(data.volume.sum()) or counts.max() > 5:
        raise ValueError(f'{name}: failed aggregation checks')
    missing = index.difference(bars.index).tz_convert(ET)
    dates = sorted(set(missing.strftime('%Y-%m-%d')))
    # A sparse group can start after the first minute or end before the
    # last. Count those cases separately, without manufacturing prices.
    first = data.index.minute % 5 == 0
    last = data.index.minute % 5 == 4
    result = dict(
        source_file=row['file'],
        source_sha256=digest,
        source_rows=int(row['rows']),
        minutes=len(data),
        five_minute_bars=len(bars),
        missing_bars=len(missing),
        missing_by_date=dates,
        missing_examples=[t.isoformat() for t in missing[:8]],
        sparse_groups=int((counts < 5).sum()),
        min_minutes=int(counts.min()),
        missing_minutes=len(index) * 5 - len(data),
        late_open_groups=len(bars) - int(first.sum()),
        early_close_groups=len(bars) - int(last.sum()),
        complete_sessions=1264 - len(dates),
        included=not len(missing),
    )
    if not len(missing):
        if list(bars.index) != list(index):
            raise ValueError(f'{name}: five-minute timestamps misaligned')
        result['sha256'] = _write_csv(output / (symbol + '.csv'), stamps, bars)
    return result


def build(source, target, reference=None):
    if os.path.lexists(target):
        raise ValueError('Choose an unused output directory')
    raw = (source / 'MANIFEST_1m.csv').read_bytes()
    if hashlib.sha256(raw).hexdigest() != MANIFEST_SHA256:
        raise ValueError('Source manifest differs from the fixed snapshot')
    rows = {r['id']: r for r in csv.DictReader(raw.decode().splitlines())}
    if not set(CANDIDATES) <= (set(rows) & set(NAMES)):
        raise ValueError('Candidate stocks are absent from the source or not permitted in the app')
    stamps, index = _reference(reference)
    target.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=target.parent) as folder:
        staged = Path(folder) / 'panel'
        staged.mkdir(mode=0o700)
        symbols = {}
        for symbol in CANDIDATES:
            result = _convert(source, staged, rows[symbol], stamps, index)
            symbols[symbol] = result
            print(
                symbol,
                'included' if result['included'] else 'excluded',
                'missing 5m',
                result['missing_bars'],
                'sparse 5m',
                result['sparse_groups'],
                flush=True,
            )
        selected = [s for s, data in symbols.items() if data['included']]
        report = dict(
            source=BASE,
            revision=VERSION,
            provider='Alpaca SIP · 1 minute · adjustment=all',
            source_manifest_sha256=MANIFEST_SHA256,
            candidates=list(CANDIDATES),
            included=selected,
            excluded=sorted(set(CANDIDATES) - set(selected)),
            selection='原白名单与行情目录的交集，Alphabet 仅保留 GOOG。缺任一整根五分钟柱则排除该股。',
            limitations=[
                '筛选需事后知道整段数据是否完整，固定股票池存在幸存者与完整性偏差。',
                '稀疏柱使用实际首末成交，不填充缺失分钟。分组起点无法保证该分钟正好有成交。',
                '日内成交价、借券、成交延迟和跳空均需独立核实。全复权价格会随公司行动变化。',
            ],
            timezone=ET.key,
            timestamp='bar_start',
            interval='5m',
            first=stamps[0],
            last=stamps[-1],
            research_first=START.isoformat(),
            research_last=END.isoformat(),
            warmup_sessions=WARM,
            common_sessions=len(index) // BARS,
            research_sessions=len(index) // BARS - WARM,
            rows_per_stock=len(index),
            total_rows=len(index) * len(selected),
            symbols=symbols,
        )
        (staged / 'info.json').write_text(
            json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False) + '\n', encoding='utf-8'
        )
        if os.path.lexists(target):
            raise ValueError('Output directory was created during processing')
        staged.rename(target)
    return report


if __name__ == '__main__':
    p = argparse.ArgumentParser(description='Rebuild the five-year equity panel using a local snapshot')
    p.add_argument('source', type=Path)
    p.add_argument('target', type=Path)
    p.add_argument('--reference', type=Path, default=REFERENCE if REFERENCE.is_file() else None)
    args = p.parse_args()
    result = build(args.source, args.target, args.reference)
    print('Accepted:', ', '.join(result['included']))
