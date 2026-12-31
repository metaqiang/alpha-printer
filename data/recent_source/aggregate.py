"""Build a 5m research panel from the specified 1m Alpaca SIP parquet snapshot.
Use an authorized local copy of the minutes. The app itself does not need pandas.
"""

import argparse
import csv
import hashlib
import json
from pathlib import Path
import pandas as pd

SYMBOLS = ('AAPL', 'MU', 'NVDA', 'TSLA')
BASE = 'https://huggingface.co/datasets/Liangzhi-Li/quant-papers-vs-baselines-data/tree/79458172fb5190d72ab539e658e428c6810772f7/r3_data/us_min'


def convert(src, dest, symbol, meta):
    path = src / (symbol + '.parquet')
    raw = path.read_bytes()
    if hashlib.md5(raw, usedforsecurity=False).hexdigest() != meta['md5'] or len(raw) != int(meta['bytes']):
        raise ValueError(f'{symbol} is not the specified source')
    df = pd.read_parquet(path)
    if len(df) != int(meta['rows']) or df.ts.duplicated().any() or not df.ts.is_monotonic_increasing:
        raise ValueError('Unexpected timestamp sequence')
    df.index = df.ts.dt.tz_convert('America/New_York')
    r = df.loc['2021-08-01':'2026-09-30'].between_time('09:30', '15:59')
    r = r[r.session == 'rth']  # early closes have postmarket rows before 16:00
    if r.empty or not (r.ts.dt.second == 0).all():
        raise ValueError('session')
    if (r.volume <= 0).any() or r[['open', 'high', 'low', 'close', 'volume']].isna().any().any():
        raise ValueError('prices')
    g = r.groupby(r.index.floor('5min'))
    bars = g.agg({'open': 'first', 'high': 'max', 'low': 'min', 'close': 'last', 'volume': 'sum'})
    if (g.size() > 5).any() or bars.volume.sum() != r.volume.sum():
        raise ValueError('aggregation')
    # Skip non-trade minutes. Never synthesize OHLC or fabricate volume.
    bars.index.name = 'timestamp'
    bars.to_csv(dest / (symbol + '.csv'), float_format='%.9g', lineterminator='\n')
    return dict(
        file=path.name,
        sha256=hashlib.sha256(raw).hexdigest(),
        source=BASE,
        minutes=len(r),
        five_minute_bars=len(bars),
        sparse_groups=int((g.size() < 5).sum()),
        first=str(bars.index[0]),
        last=str(bars.index[-1]),
        min_minutes=int(g.size().min()),
    )


if __name__ == '__main__':
    p = argparse.ArgumentParser()
    p.add_argument('source', type=Path)
    p.add_argument('target', type=Path)
    args = p.parse_args()
    args.target.mkdir(parents=True, exist_ok=False)
    manifest = (args.source / 'MANIFEST_1m.csv').read_bytes()
    if hashlib.md5(manifest, usedforsecurity=False).hexdigest() != 'a8df7bd535b8d84656bcbc92abbf124b':
        raise ValueError('source manifest')
    rows = {r['id']: r for r in csv.DictReader(manifest.decode().splitlines())}
    report = {}
    for s in SYMBOLS:
        report[s] = convert(args.source, args.target, s, rows[s])
        print(
            s, report[s]['minutes'], report[s]['five_minute_bars'], report[s]['sparse_groups'], flush=True
        )
    (args.target / 'minutes.json').write_text(json.dumps(report, indent=2) + '\n')
