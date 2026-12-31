"""Earlier-period stress test for the single locked V6 factor and the V5 baseline.

    python3 -B -m experiments.early6 /path/to/us_min --output /tmp/ap6early.npz
    python3 -B -m experiments.early_audit6 --cache /tmp/ap6early.npz

All full calendar sessions stay on the performance path, including holidays'
neighbouring days with feed outages. Missing opening data disqualify a signal
only when the six completed bars and 20 prior openings are checked at 10 ET.
Missing bars during a position are unresolved. Separate scenarios settle the
position against its previously committed stop and target levels, charging
the same slippage and fees. Neither reconstructs price bars or bounds gap risk.
"""

import argparse
from dataclasses import asdict
from datetime import datetime
from hashlib import sha256
import json
from math import isclose, isfinite
from pathlib import Path

import numpy as np

from engine import BARS, WARM, Settings, metrics
from experiments import early6
from experiments.fortnight import annual
from experiments.risk6 import BudgetExperiment, PrefixTape, SYMBOLS
from marketdata import BAR, ET
from strategies import weekly_stats

HERE = Path(__file__).resolve().parent
SCENARIOS = ('stop', 'target')


def grid(path):
    dates, bars = early6.load(path, full_grid=True)
    metadata = json.loads(path.with_suffix('.json').read_text())
    if (
        metadata['npz_sha256'] != sha256(path.read_bytes()).hexdigest()
        or metadata['manifest_sha256'] != early6.MANIFEST_SHA256
        or metadata['calendar_sha256'] != early6.CALENDAR_HASH
        or tuple(metadata['symbols']) != SYMBOLS
        or len(dates) != metadata['calendar_sessions']
        or (dates[0], dates[-1]) != (early6.START, early6.END)
    ):
        raise ValueError('Expected the pinned full six-stock grid from experiments.early6')
    with np.load(path, allow_pickle=False) as saved:
        counts = saved['counts']
        starts = saved['first_minute']
    if (
        counts.shape != bars.shape[:3]
        or not np.array_equal(np.isnan(bars).all(axis=-1), counts == 0)
        or not np.isfinite(bars[counts > 0]).all()
        or np.any(bars[:, :, :, 4][counts > 0] <= 0)
    ):
        raise ValueError('Unexpected missing or invalid observations')
    data = {s: {} for s in SYMBOLS}
    for i, day in enumerate(dates):
        opened = datetime.fromisoformat(day + 'T09:30').replace(tzinfo=ET)
        clock = [opened + k * BAR for k in range(BARS)]
        for j, symbol in enumerate(SYMBOLS):
            data[symbol][day] = [(stamp, *row) for stamp, row in zip(clock, bars[i, j].tolist())]
    tape = PrefixTape(data)
    assert tape.days == dates and not tape.excluded
    tape.counts = counts
    tape.starts = starts
    opening_missing = (counts[:, :, :6] == 0).any(axis=(1, 2))
    affected = [dates[d] for d in range(WARM, len(dates)) if opening_missing[d - WARM : d + 1].any()]
    audit = dict(
        source=metadata['source'],
        manifest=metadata['manifest_sha256'],
        calendar=metadata['calendar_sha256'],
        archiveHashes={s: metadata['by_symbol'][s]['source_sha256'] for s in SYMBOLS},
        gridDigest=sha256(bars.astype('<f8').tobytes()).hexdigest(),
        warmup=dates[:WARM],
        first=dates[WARM],
        last=dates[-1],
        days=len(dates) - WARM,
        excludedShortSessions=metadata['omitted_short_days'],
        daysWithMissingBuckets=metadata['absent_on_any_stock'],
        absentOpenings=np.array(dates)[opening_missing].tolist(),
        skippedAtSignal=len(affected),
        skippedDates=affected,
        missingBars=int((counts == 0).sum()),
        sparseBars=int(((counts > 0) & (counts < 5)).sum()),
        sparseOpeningBars=int(((counts[:, :, :6] > 0) & (counts[:, :, :6] < 5)).sum()),
    )
    return tape, audit


class EarlierRun(BudgetExperiment):
    """Exercise normal fills and risk logic; never trade an unavailable quote."""

    def __init__(self, tape, mode, slip, case):
        cfg = Settings(symbols=SYMBOLS, short=True, delay=1, slip=slip)
        super().__init__(tape, cfg, WARM, len(tape.days))
        self.mode = mode
        self.case = case
        self.skipped = []
        self.missing = []
        self.sparse = {}
        self.halt_day = None

    def _scan(self, i, refs):
        if i != 5:
            return
        if any(
            not isfinite(refs[s])
            or refs[s] <= 0
            or len(rows) != 6
            or any(not isfinite(row[5]) or row[5] <= 0 for row in rows)
            for s, rows in self.history.items()
        ):
            self.skipped.append(self.day)
            return
        super()._scan(i, refs)

    def _enter(self, order, quote, stamp):
        super()._enter(order, quote, stamp)
        if self.position:
            d, k = divmod(self.index, BARS)
            j = SYMBOLS.index(order['symbol'])
            if self.tape.counts[self.start + d, j, k] < 5:
                self.sparse[self.day] = self.sparse.get(self.day, 0) + 1

    def step(self):
        if self.done:
            return False
        d, k = divmod(self.index, BARS)
        d += self.start
        day = self.tape.days[d]
        if self.pending and self.index >= self.pending['due']:
            symbol = self.pending['symbol']
            if not self.tape.starts[d, SYMBOLS.index(symbol), k]:
                raise ValueError(f'{day} {symbol} unresolved entry, cannot infer an opening price')
        p = self.position
        if p is not None:
            j = SYMBOLS.index(p['symbol'])
            observed = self.tape.counts[d, j, k]
            if not observed:
                # A sensitivity debit/credit, not a backfilled quote. Never read
                # prices from later bars or claim an observed execution time.
                stamp = self.tape.data[p['symbol']][day][k][0]
                self.missing.append(
                    dict(
                        day=day,
                        symbol=p['symbol'],
                        side=p['side'],
                        opened=p['opened'],
                        gapStarts=stamp.strftime('%H:%M'),
                        settlement=self.case,
                    )
                )
                self._exit(p[self.case], day + ' unknown', 'Missing OHLCV: hypothetical ' + self.case)
            elif observed < 5:
                self.sparse[day] = self.sparse.get(day, 0) + 1
        advanced = super().step()
        if self.halted and self.halt_day is None:
            self.halt_day = day
        return advanced


def evaluate(tape, mode, slip, case, audit):
    e = EarlierRun(tape, mode, slip, case).run()
    assert e.done and not e.pending and not e.position and e.skipped == audit['skippedDates']
    assert len(e.daily) == audit['days'] and all(isfinite(r['ret']) for r in e.daily)
    skipped = set(e.skipped)
    assert all(r['ret'] == 0 for r in e.daily if r['day'] in skipped)
    assert all(
        t['signal'].endswith('10:00') and t['opened'].endswith('10:05') and t['signal'][:10] not in skipped
        for t in e.trades
    )
    result = metrics(e)
    assert isclose(result['pnl'], sum(t['pnl'] for t in e.trades), abs_tol=1e-5)
    # Describe outage lengths only after the entire run, never during trading.
    for missing in e.missing:
        s, day = missing['symbol'], missing['day']
        d, j = tape.days.index(day), SYMBOLS.index(s)
        row = tape.data[s][day]
        k = next(k for k, b in enumerate(row) if b[0].strftime('%H:%M') == missing['gapStarts'])
        while k < BARS and tape.counts[d, j, k] == 0:
            k += 1
        missing['firstObservedAgain'] = row[k][0].strftime('%H:%M') if k < BARS else None
    windows = weekly_stats(e.daily)
    years = [
        {k: r[k] for k in ('year', 'start', 'end', 'days', 'trades', 'total', 'sharpe', 'mdd')}
        for r in annual(e)
    ]
    assert sum(y['trades'] for y in years) == result['trades']
    assert isclose(np.prod([1 + y['total'] for y in years]) - 1, result['total'], abs_tol=1e-9)
    return dict(
        net=result['total'],
        pnl=result['pnl'],
        sharpe=result['sharpe'],
        mdd=result['mdd'],
        rate=windows['rate'],
        positive14=windows['positive'],
        windows14=windows['count'],
        count=result['trades'],
        shorts=sum(t['side'] < 0 for t in e.trades),
        fees=result['fees'],
        slippage=result['impact'],
        halted=result['halted'],
        firstHalt=e.halt_day,
        unknownEntry=[],
        unknownWhileHeld=e.missing,
        sparseDuringHold=e.sparse,
        years=years,
    )


def study(path):
    locked = (HERE / 'locked6.json').read_bytes()
    freeze = json.loads(locked)
    if (
        freeze['selected'] != 'volume_realized'
        or freeze['eligible'] != ['volume_realized']
        or tuple(freeze['symbols']) != SYMBOLS
    ):
        raise ValueError('The preselected volume_realized model and stock universe are required')
    tape, coverage = grid(path)
    rows = {}
    for mode in ('baseline', freeze['selected']):
        rows[mode] = {}
        for slip, label in ((3, 'base'), (6, 'double')):
            rows[mode][label] = {case: evaluate(tape, mode, slip, case, coverage) for case in SCENARIOS}
    return dict(
        locked=sha256(locked).hexdigest(),
        selected=freeze['selected'],
        liveApproved=False,
        assumptions=asdict(Settings(symbols=SYMBOLS, short=True, delay=1, slip=3)),
        doubleSlip=6,
        coverage=coverage,
        results=rows,
        limitations=[
            'Earlier-period stress only. These six stocks were selected with later history.',
            'Missing opening buckets in any of 21 openings block new orders. Such dates retain zero returns.',
            'Sparse nonempty five-minute groups use observed trades only. No minute prices are filled.',
            'A missing bucket during a position leaves the trade unobservable. Scenarios debit or credit the precommitted stop or target, with costs. Neither is an actual fill or a guaranteed bound.',
            'Returns and peaks reflect each continuous account, including the 6% trading halt. Annual peaks reset each January.',
        ],
    )


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description='Earlier six-stock stress audit')
    parser.add_argument('--cache', type=Path, default=Path('/tmp/ap6early.npz'))
    parser.add_argument('--output', type=Path, default=HERE / 'early6.json')
    args = parser.parse_args()
    result = study(args.cache)
    args.output.write_text(json.dumps(result, indent=2, ensure_ascii=False, allow_nan=False) + '\n')
    print(
        'Calendar and skipped sessions:', result['coverage']['days'], result['coverage']['skippedAtSignal']
    )
    for mode, scenarios in result['results'].items():
        for cost, cases in scenarios.items():
            for case, r in cases.items():
                print(
                    mode,
                    cost,
                    case,
                    *[round(r[k], 5) for k in ('net', 'sharpe', 'mdd', 'rate', 'count')],
                    r['firstHalt'],
                    r['unknownWhileHeld'],
                )
