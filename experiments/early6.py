"""Reconstruct fixed opening-study equities for an earlier period. No signal or P&L calculation.

Run with pandas, NumPy and pyarrow:
    python3 -B -m experiments.early6 /path/to/us_min --output /tmp/ap6early.npz

load(path) returns dates and OHLCV for sessions with every 5-minute bucket.
load(path, full_grid=True) retains all regular sessions including missing bars
as NaN. Use that grid when testing signals so an afternoon outage cannot
determine a morning decision. Both panels include the 20 initial warm-up days.
The NPZ also holds actual minute counts and the first/last minute flags per
5-minute bucket on the full calendar. No price or volume is interpolated.
"""

from __future__ import annotations

import argparse
import csv
from hashlib import md5, sha256
import json
from pathlib import Path

import numpy as np
import pandas as pd
import pyarrow.parquet as pq

from data.recent_source.expand import BASE, MANIFEST_SHA256, VERSION
from engine import BARS, WARM
from marketdata import ET


SYMBOLS = ('AAPL', 'AMD', 'INTC', 'MSFT', 'NVDA', 'TSLA')
FIELDS = ['open', 'high', 'low', 'close', 'volume']
START, END = '2016-01-04', '2021-09-30'
CALENDAR_HASH = 'f7f33b16e845734cb59befb3a0f32fa03d8c7558b9a306d6279bf62d68909739'


def _calendar(root):
    path = root / 'calendar.parquet'
    if sha256(path.read_bytes()).hexdigest() != CALENDAR_HASH:
        raise ValueError('Calendar differs from the recorded archive')
    frame = pd.read_parquet(path, columns=['date', 'rth_open', 'rth_close'])
    frame = frame.loc[frame.date.between(START, END)]
    if (
        frame.date.duplicated().any()
        or not frame.date.is_monotonic_increasing
        or not (frame.rth_open == '09:30').all()
        or not frame.rth_close.isin(['13:00', '16:00']).all()
        or (frame.date.dt.dayofweek >= 5).any()
    ):
        raise ValueError('Unexpected regular-session calendar')
    omitted = frame.loc[frame.rth_close != '16:00', 'date'].dt.strftime('%Y-%m-%d').tolist()
    full = frame.loc[frame.rth_close == '16:00', 'date']
    dates = np.array(full.dt.strftime('%Y-%m-%d').tolist())
    if len(full) <= WARM or (dates[0], dates[-1]) != (START, END):
        raise ValueError('Unexpected history bounds')
    opens = pd.DatetimeIndex(full + pd.Timedelta('9h30m')).tz_localize(ET).tz_convert('UTC')
    offsets = pd.to_timedelta(np.tile(np.arange(BARS) * 5, len(dates)), unit='min')
    return dates, opens.repeat(BARS) + offsets, omitted


def _stamp(index):
    return index.tz_convert(ET).strftime('%Y-%m-%d %H:%M').tolist()


def _aggregate(root, row, index):
    symbol = row['id']
    path = root / (symbol + '.parquet')
    if not path.is_file():
        path = root / '1m' / path.name
    raw = path.read_bytes()
    if len(raw) != int(row['bytes']) or md5(raw, usedforsecurity=False).hexdigest() != row['md5']:
        raise ValueError(f'{symbol} bytes fail the pinned source manifest')
    digest = sha256(raw).hexdigest()
    del raw
    if pq.ParquetFile(path).metadata.num_rows != int(row['rows']):
        raise ValueError(f'{symbol} parquet row count differs from manifest')
    frame = pd.read_parquet(
        path,
        columns=['ts', 'session', *FIELDS],
        filters=[
            ('ts', '>=', index[0]),
            ('ts', '<', index[-1] + pd.Timedelta(minutes=5)),
            ('session', '=', 'rth'),
        ],
    )
    ts = frame.ts
    if (
        ts.dt.tz is None
        or ts.isna().any()
        or ts.duplicated().any()
        or not ts.is_monotonic_increasing
        or not ts.eq(ts.dt.floor('min')).all()
    ):
        raise ValueError(f'{symbol} minute order or timezone invalid')
    ts = ts.dt.tz_convert('UTC')
    use = ts.dt.floor('5min').isin(index)
    data = frame.loc[use, FIELDS].copy()
    data.index = pd.DatetimeIndex(ts[use])
    if (
        data.empty
        or not np.isfinite(data.to_numpy()).all()
        or (data.volume <= 0).any()
        or (data.low <= 0).any()
        or (data.low > data.open).any()
        or (data.low > data.close).any()
        or (data.high < data.open).any()
        or (data.high < data.close).any()
    ):
        raise ValueError(f'{symbol} invalid OHLCV observations')
    groups = data.groupby(data.index.floor('5min'), sort=True)
    counts = groups.size().reindex(index, fill_value=0).to_numpy(dtype=np.uint8)
    candles = groups.agg(dict(open='first', high='max', low='min', close='last', volume='sum'))
    if counts.max() > 5 or counts.sum() != len(data) or int(candles.volume.sum()) != int(data.volume.sum()):
        raise ValueError(f'{symbol} aggregation mismatch')
    # Round observed prices exactly as in the newer study's source converter.
    prices = candles[FIELDS[:4]].to_numpy(dtype='float64')
    prices = np.fromiter((float('%.9g' % x) for x in prices.ravel()), dtype='float64').reshape(-1, 4)
    values = np.full((len(index), 5), np.nan)
    present = counts > 0
    if not (index[present] == candles.index).all():
        raise ValueError(f'{symbol} timestamp alignment mismatch')
    values[present, :4] = prices
    values[present, 4] = candles.volume.to_numpy()
    at_open = index.isin(data.index)
    at_final = (index + pd.Timedelta(minutes=4)).isin(data.index)
    absent = _stamp(index[~present])
    partial = present & (counts < 5)
    sparse_times = _stamp(index[partial])
    report = dict(
        source_file=row['file'],
        source_sha256=digest,
        source_rows=int(row['rows']),
        observed_minutes=len(data),
        missing_minutes=5 * len(index) - len(data),
        missing_bars=len(absent),
        missing_bar_times_et=absent,
        missing_by_date=sorted({stamp[:10] for stamp in absent}),
        sparse_bars=int(partial.sum()),
        sparse_bar_minute_counts_et=dict(zip(sparse_times, counts[partial].tolist())),
        late_starts=int((present & ~at_open).sum()),
        early_ends=int((present & ~at_final).sum()),
    )
    return (
        values.reshape(-1, BARS, 5),
        counts.reshape(-1, BARS),
        at_open.reshape(-1, BARS),
        at_final.reshape(-1, BARS),
        report,
    )


def build(source):
    root = Path(source)
    raw = (root / 'MANIFEST_1m.csv').read_bytes()
    if sha256(raw).hexdigest() != MANIFEST_SHA256:
        raise ValueError('Source manifest differs from the pinned snapshot')
    rows = {r['id']: r for r in csv.DictReader(raw.decode().splitlines())}
    dates, index, omitted = _calendar(root)
    values, sizes, starts, ends, info = zip(*(_aggregate(root, rows[s], index) for s in SYMBOLS))
    bars, counts, first, last = (np.stack(items, axis=1) for items in (values, sizes, starts, ends))
    if not np.array_equal(np.isnan(bars).all(axis=-1), counts == 0):
        raise ValueError('Missing bar mask mismatch')
    complete = (counts > 0).all(axis=(1, 2))
    if complete.sum() <= WARM:
        raise ValueError('Insufficient observed history')
    clean = dates[complete]
    sparse = np.any((counts > 0) & (counts < 5), axis=(1, 2))
    arrays = dict(
        dates=clean,
        bars=bars[complete],
        all_dates=dates,
        all_bars=bars,
        counts=counts,
        first_minute=first,
        last_minute=last,
        symbols=np.array(SYMBOLS),
        complete=complete,
    )
    report = dict(
        source=BASE,
        revision=VERSION,
        provider='Alpaca SIP, 1 minute, adjustment=all',
        manifest_sha256=MANIFEST_SHA256,
        calendar_sha256=CALENDAR_HASH,
        symbols=list(SYMBOLS),
        timezone=ET.key,
        bar_start='09:30',
        bar_interval_minutes=5,
        columns=FIELDS,
        first=START,
        last=END,
        warmup_sessions=WARM,
        omitted_short_days=omitted,
        calendar_sessions=len(dates),
        common_complete_sessions=len(clean),
        full_grid_first_post_warmup=str(dates[WARM]),
        common_first_post_warmup=str(clean[WARM]),
        absent_on_any_stock=dates[~complete].tolist(),
        days_with_sparse_groups=dates[sparse].tolist(),
        session_issue_count=int((~complete).sum()),
        missing_bars_total=int((counts == 0).sum()),
        sparse_bars_total=int(((counts > 0) & (counts < 5)).sum()),
        missing_minutes_total=int((5 - counts).sum()),
        by_symbol=dict(zip(SYMBOLS, info)),
        limitations=[
            'The input is retrospectively adjusted. The fixed six stocks were selected on later history.',
            'A sparse 5-minute bucket uses the first and last observed prints. No imputation.',
            'Choosing sessions from intraday completeness can leak later outages. Use all_dates and all_bars for causal decisions.',
            'Missing quotes while exposed make that path uncertain. Report any unresolved fills or holds separately.',
        ],
    )
    return arrays, report


def load(path, full_grid=False):
    """Return date strings and OHLCV (days, six stocks, 78 bars, five fields)."""
    path = Path(path)
    prefix = 'all_' if full_grid else ''
    if path.is_dir():
        arrays, _ = build(path)
        dates = arrays[prefix + 'dates'].tolist()
        bars = arrays[prefix + 'bars']
    else:
        with np.load(path, allow_pickle=False) as cached:
            if tuple(cached['symbols'].tolist()) != SYMBOLS:
                raise ValueError('Unexpected stock order')
            dates = cached[prefix + 'dates'].tolist()
            bars = cached[prefix + 'bars']
    if (
        len(dates) <= WARM
        or dates != sorted(set(dates))
        or dates[0] < START
        or dates[-1] > END
        or bars.shape != (len(dates), len(SYMBOLS), BARS, 5)
        or (not full_grid and not np.isfinite(bars).all())
    ):
        raise ValueError('Unexpected cached panel')
    return dates, bars


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description='Prepare the earlier six-stock regular-hours panel')
    parser.add_argument('source', type=Path)
    parser.add_argument('--output', type=Path, default=Path('/tmp/ap6early.npz'))
    args = parser.parse_args()
    if args.output.suffix != '.npz':
        parser.error('Use an .npz extension')
    arrays, report = build(args.source)
    np.savez_compressed(args.output, **arrays)
    for full in (True, False):
        dates, bars = load(args.output, full_grid=full)
        assert np.array_equal(bars, arrays['all_bars' if full else 'bars'], equal_nan=True)
    report['npz_sha256'] = sha256(args.output.read_bytes()).hexdigest()
    args.output.with_suffix('.json').write_text(
        json.dumps(report, indent=2, ensure_ascii=False, allow_nan=False) + '\n'
    )
    print({k: v for k, v in report.items() if k not in ('by_symbol', 'days_with_sparse_groups')})
